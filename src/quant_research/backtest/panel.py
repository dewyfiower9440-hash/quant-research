"""Point-in-time decision panel (Phase 2 step 3; design v2.1 §5.4, §9).

Decisions happen on a regular grid: d_k = bar_start_k + timeframe + decision_delay. For every decision
and symbol the panel holds
- feature inputs: the newest timeframe bar of each dataset whose `available_ns` (from the versioned lag
  policy, via `PointInTime.rows_visible`) is <= d_k (backward as-of; a late bar simply is not seen yet);
- the execution interval [d_k + latency, d_{k+1} + latency): first 1m open (L1 fill price), high / low /
  close, mark high / low (liquidation check, §9) and the number of 1m bars in it (missing data);
- universe membership at d_k (point-in-time rule) and, optionally, the daily top-n liquidity selection.
Funding settlements are returned separately: they are cash flows, not information.
"""

from __future__ import annotations

import weakref
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

import polars as pl

from quant_research.catalog.universe_load import PIT_RULE_V1, split_multiplier
from quant_research.data.access import PointInTime
from quant_research.data.lake import bulk_files, load_bulk
from quant_research.strategy.ops import (
    AGG_FLOW,
    BYBIT_FLOW,
    CM_KLINES,
    COINBASE,
    COINMETRICS,
    DERIBIT_FUNDING,
    DERIBIT_TRADES,
    DVOL,
    FNG,
    FUNDING,
    KLINES,
    MARK,
    METRICS,
    PREMIUM,
    SPOT,
    STABLECOINS,
    TAKER_BUY_QUOTE,
)

MINUTE_NS = 60 * 10**9
DAY_NS = 86_400 * 10**9


@dataclass(frozen=True, slots=True)
class MarketSource:
    """A market-level dataset (P4b-2, ADR-084 decision 3): one series for the whole market, stored under one lake
    symbol, attached to every row of a decision by the decision time alone. A row older than `max_age_ns` at a
    decision is a gap (null), not a stale value."""

    lake_symbol: str
    columns: tuple[tuple[str, str], ...]  # (lake column, panel column)
    max_age_ns: int
    # srcloop1b: further lake symbols of the same dataset (BTC and ETH of one source), each with its own columns
    more: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()

    @property
    def series(self) -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
        """Every (lake symbol, its (lake column, panel column) pairs) of the dataset, the first one first."""
        return ((self.lake_symbol, self.columns), *self.more)


HOUR_NS = 60 * MINUTE_NS


def _per_asset(columns: tuple[tuple[str, str], ...], max_age_ns: int, suffix: str = "") -> MarketSource:
    """One series per asset, BTC then ETH: lake symbol `<ASSET><suffix>`, panel column `<name>_<asset>`."""
    btc, eth = (tuple((lake, f"{panel}_{asset}") for lake, panel in columns) for asset in ("btc", "eth"))
    return MarketSource(f"BTC{suffix}", btc, max_age_ns, ((f"ETH{suffix}", eth),))


# The list is fixed in docs/measurements/2026-12-30-source-columns.md (table 1). A daily series may be a day old, an
# hourly one two hours; older is a gap (null)
MARKET_DATASETS: dict[str, MarketSource] = {
    # DefiLlama's all-chain total (`tools/fetch_external.py` writes it as `ALL`); the USD-pegged supply only
    STABLECOINS: MarketSource("ALL", (("pegged_usd", "stable_usd"),), DAY_NS),
    FNG: MarketSource("MARKET", (("value", "fng"),), DAY_NS),
    COINMETRICS: _per_asset((("CapMVRVCur", "cm_mvrv"), ("AdrActCnt", "cm_addr"), ("TxCnt", "cm_tx")), DAY_NS),
    DVOL: _per_asset((("close", "dvol"),), 2 * HOUR_NS),
    DERIBIT_FUNDING: _per_asset((("interest_8h", "deribit_funding"),), 2 * HOUR_NS),
    DERIBIT_TRADES: _per_asset(
        (("call_notional_usd", "deribit_opt_call"), ("put_notional_usd", "deribit_opt_put")), 2 * HOUR_NS, "-OPTION"
    ),
}

Gather = Literal["close", "sum"]


@dataclass(frozen=True, slots=True)
class SymbolSource:
    """A per-symbol dataset of 1m rows joined to the contract's own rows (srcloop1b step 7). `pattern` is the lake
    name the contract's data is stored under ("" = the contract's own name; `{base}` = its base asset without the
    1000-style prefix). `columns`: (lake column, panel column, how the decision's bar gathers the minutes: the last
    `close`, or the `sum`). `scaled`: a price, multiplied by the contract's prefix (1000SHIB: x 1000)."""

    pattern: str
    columns: tuple[tuple[str, str, Gather], ...]
    scaled: bool = False


# The list is fixed in docs/measurements/2026-12-30-source-columns.md (table 2)
SYMBOL_DATASETS: dict[str, SymbolSource] = {
    CM_KLINES: SymbolSource("{base}USD_PERP", (("close", "cm_close", "close"),), scaled=True),
    AGG_FLOW: SymbolSource(
        "",
        (
            ("buy_quote", "flow_buy_quote", "sum"),
            ("sell_quote", "flow_sell_quote", "sum"),
            ("large_buy_quote", "flow_large_buy_quote", "sum"),
            ("large_sell_quote", "flow_large_sell_quote", "sum"),
        ),
    ),
    COINBASE: SymbolSource("{base}-USD", (("close", "coinbase_close", "close"),), scaled=True),
    BYBIT_FLOW: SymbolSource("", (("buy_quote", "bybit_buy_quote", "sum"), ("sell_quote", "bybit_sell_quote", "sum"))),
}


@dataclass(frozen=True, slots=True)
class PanelConfig:
    timeframe_ns: int
    decision_delay_ns: int = MINUTE_NS  # a 1m bar becomes available open + 1m + 1m lag: last minute of the bar
    latency_ns: int = 0  # decision -> order; L1 fills at the 1m open at d + latency

    def __post_init__(self) -> None:
        if self.timeframe_ns % MINUTE_NS or self.timeframe_ns <= 0:
            raise ValueError(f"timeframe must be a positive whole number of minutes, got {self.timeframe_ns} ns")
        if self.latency_ns % MINUTE_NS or self.latency_ns < 0 or self.decision_delay_ns < 0:
            raise ValueError("latency must be whole minutes >= 0 and the decision delay >= 0")


@dataclass(frozen=True, slots=True)
class Panel:
    frame: pl.DataFrame  # one row per (decision_ns, symbol), sorted
    funding: pl.DataFrame  # symbol, event_ns, rate, mark (settlement price)
    files: list[tuple[str, int]]  # lake files read (path, size): the data version
    config: PanelConfig
    evaluate_from_ns: int | None = None  # rows before it are warm-up only (features, no trading, no metrics)
    universe: str | None = None  # c3reg: the universe rule of `load_universe_panel` (the experiment key names v2)


def bars(minutes: pl.DataFrame, timeframe_ns: int, *, offset_ns: int = 0, prefix: str = "") -> pl.DataFrame:
    """1m rows (symbol, event_ns, open, high, low, close[, volume, quote_volume][, available_ns]) -> bars of
    `timeframe_ns` starting at offset_ns (mod timeframe). `available_ns` of a bar = its last minute's."""
    start = ((pl.col("event_ns") - offset_ns) // timeframe_ns) * timeframe_ns + offset_ns
    aggs: list[pl.Expr] = [
        pl.col("open").first().alias(f"{prefix}open"),
        pl.col("high").max().alias(f"{prefix}high"),
        pl.col("low").min().alias(f"{prefix}low"),
        pl.col("close").last().alias(f"{prefix}close"),
        pl.len().cast(pl.Int64).alias(f"{prefix}minutes"),
    ]
    for extra in ("volume", "quote_volume"):
        if extra in minutes.columns:
            aggs.append(pl.col(extra).sum().alias(f"{prefix}{extra}"))
    if TAKER_BUY_QUOTE in minutes.columns:  # t5fix1: the klines' taker buy notional (flow family `taker_share`)
        # a bar whose minutes carry no value stays null: polars sums an all-null group to 0, which the input rule
        # (`pipeline.missing_inputs`) would count as data
        taker = pl.col(TAKER_BUY_QUOTE)
        aggs.append(
            pl.when(taker.is_not_null().any()).then(taker.sum()).otherwise(None).alias(f"{prefix}{TAKER_BUY_QUOTE}")
        )
    if "available_ns" in minutes.columns:
        aggs.append(pl.col("available_ns").max().alias(f"{prefix}available_ns"))
    return (
        minutes.sort(["symbol", "event_ns"])
        .group_by("symbol", start.alias("start_ns"), maintain_order=True)
        .agg(aggs)
        .sort(["symbol", "start_ns"])
    )


def decision_grid(first_bar_ns: int, last_bar_ns: int, config: PanelConfig) -> pl.Series:
    """Decision times for the bars starting in [first_bar_ns, last_bar_ns] (both aligned to the timeframe)."""
    tf = config.timeframe_ns
    first = first_bar_ns // tf * tf
    count = (last_bar_ns // tf * tf - first) // tf + 1
    return pl.Series("decision_ns", [first + k * tf + tf + config.decision_delay_ns for k in range(max(0, count))])


def _asof(left: pl.DataFrame, right: pl.DataFrame, available: str) -> pl.DataFrame:
    right = right.sort(["symbol", available])
    return left.sort(["symbol", "decision_ns"]).join_asof(
        right,
        left_on="decision_ns",
        right_on=available,
        by="symbol",
        strategy="backward",
        check_sortedness=False,  # sorted by (symbol, key) just above; Polars cannot verify inside `by` groups
    )


def assemble(
    decisions: pl.Series,
    symbols: Sequence[str],
    klines: pl.DataFrame,
    config: PanelConfig,
    *,
    mark: pl.DataFrame | None = None,
    premium: pl.DataFrame | None = None,
    funding: pl.DataFrame | None = None,
    members: pl.DataFrame | None = None,
    metrics: pl.DataFrame | None = None,
    spot: pl.DataFrame | None = None,
    spot_multiplier: float = 1.0,
    market: Mapping[str, pl.DataFrame] | None = None,
    extras: Mapping[str, pl.DataFrame] | None = None,
    mark_stale: bool = False,
) -> pl.DataFrame:
    """Pure assembly from 1m frames that already carry `available_ns` (PointInTime.rows_visible). `metrics` /
    `spot` (v2.3 step 7) add their columns only when given (an empty frame: asked for but no rows -> null columns),
    so the panels of families that do not read them stay as they were. `market` (P4b-2): the visible rows of each
    market dataset asked for (`MARKET_DATASETS`), keyed by dataset id, under the same rule. `mark_stale` (ADR-087
    addendum 2, `load_panel` only): adds `bar_stale`, true where the row carries a bar other than the one its
    decision reads (the carried values are kept). `extras` (srcloop1b): the visible 1m rows of each per-symbol
    source asked for (`SYMBOL_DATASETS`), under the contract's name; a scaled one is multiplied by
    `spot_multiplier`, the contract's price prefix."""
    tf = config.timeframe_ns
    grid = pl.DataFrame({"symbol": list(symbols)}).join(decisions.to_frame(), how="cross")
    feature = bars(klines, tf).rename({"start_ns": "bar_start_ns"})
    out = _asof(grid, feature, "available_ns").drop("available_ns")
    # ADR-087 addendum 2: the as-of join has no tolerance, so a decision whose own bar is missing (no minute rows,
    # or not available yet) carries the bar before it. The values stay; the row says that they are carried
    # (`mark_stale`: `load_panel` only, so real panels; every other caller's frame keeps the columns it had)
    if mark_stale:
        own_bar = pl.col("decision_ns") - config.decision_delay_ns - tf
        out = out.with_columns(
            (pl.col("bar_start_ns").is_not_null() & (pl.col("bar_start_ns") != own_bar)).alias("bar_stale")
        )
    for frame, prefix in ((mark, "mark_"), (premium, "premium_")):
        if frame is not None and frame.height:
            extra = bars(
                frame.select("symbol", "event_ns", "open", "high", "low", "close", "available_ns"), tf, prefix=prefix
            )
            extra = extra.select("symbol", f"{prefix}close", f"{prefix}available_ns")
            out = _asof(out, extra, f"{prefix}available_ns").drop(f"{prefix}available_ns")
        else:
            out = out.with_columns(pl.lit(None, dtype=pl.Float64).alias(f"{prefix}close"))
    if funding is not None and funding.height:
        out = _asof(out, funding_feature(funding), "available_ns").drop("available_ns")
    else:
        out = out.with_columns(pl.lit(None, dtype=pl.Float64).alias("funding_rate"))
    out = _join_metrics(out, metrics)
    out = _join_spot(out, spot, tf, spot_multiplier)
    out = _join_market(out, market)
    out = _join_symbol_sources(out, extras, config, spot_multiplier)
    # execution interval [d + latency, next d + latency) as 1m aggregates
    offset = (config.decision_delay_ns + config.latency_ns) % tf
    ex = bars(klines.drop("available_ns", strict=False), tf, offset_ns=offset, prefix="exec_")
    ex = ex.select(
        "symbol",
        (pl.col("start_ns") - config.latency_ns).alias("decision_ns"),
        "exec_open",
        "exec_high",
        "exec_low",
        "exec_close",
        "exec_minutes",
    )
    out = out.join(ex, on=["symbol", "decision_ns"], how="left")
    if mark is not None and mark.height:
        mx = bars(mark.drop("available_ns", strict=False), tf, offset_ns=offset, prefix="mark_exec_")
        mx = mx.select(
            "symbol", (pl.col("start_ns") - config.latency_ns).alias("decision_ns"), "mark_exec_high", "mark_exec_low"
        )
        out = out.join(mx, on=["symbol", "decision_ns"], how="left")
    else:
        out = out.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("mark_exec_high"),
            pl.lit(None, dtype=pl.Float64).alias("mark_exec_low"),
        )
    out = out.with_columns(
        (pl.col("exec_minutes").fill_null(0) == tf // MINUTE_NS).alias("complete"),
        pl.col("exec_minutes").fill_null(0),
    )
    if members is None:
        out = out.with_columns(pl.lit(True).alias("member"))
    else:
        spans = members.select("symbol", "from_ns", "to_ns")
        hit = (
            out.select("symbol", "decision_ns")
            .join(spans, on="symbol", how="inner")
            .filter(
                (pl.col("decision_ns") >= pl.col("from_ns"))
                & (pl.col("to_ns").is_null() | (pl.col("decision_ns") < pl.col("to_ns")))
            )
            .select("symbol", "decision_ns")
            .unique()
            .with_columns(pl.lit(True).alias("member"))
        )
        out = out.join(hit, on=["symbol", "decision_ns"], how="left").with_columns(pl.col("member").fill_null(False))
    return out.sort(["decision_ns", "symbol"])


METRIC_COLUMNS = {  # bulk metrics_5m column -> panel column
    "sum_open_interest_value": "oi_value",
    "sum_toptrader_long_short_ratio": "toptrader_ls",
    "sum_taker_long_short_vol_ratio": "taker_ls",
}


def _join_metrics(out: pl.DataFrame, metrics: pl.DataFrame | None) -> pl.DataFrame:
    """The newest metrics snapshot available at each decision (backward as-of on `available_ns`)."""
    if metrics is None:
        return out
    if not metrics.height:
        return out.with_columns(pl.lit(None, dtype=pl.Float64).alias(c) for c in METRIC_COLUMNS.values())
    snap = metrics.select("symbol", *(pl.col(k).alias(v) for k, v in METRIC_COLUMNS.items()), "available_ns")
    return _asof(out, snap, "available_ns").drop("available_ns")


def _join_spot(out: pl.DataFrame, spot: pl.DataFrame | None, tf: int, multiplier: float) -> pl.DataFrame:
    """The spot pair's bar close at the contract's price level (1000SHIB: SHIB x 1000), as of the decision."""
    if spot is None:
        return out
    if not spot.height:
        return out.with_columns(pl.lit(None, dtype=pl.Float64).alias("spot_close"))
    b = bars(spot.select("symbol", "event_ns", "open", "high", "low", "close", "available_ns"), tf, prefix="spot_")
    b = b.select("symbol", (pl.col("spot_close") * multiplier).alias("spot_close"), "spot_available_ns")
    return _asof(out, b, "spot_available_ns").drop("spot_available_ns")


def _join_symbol_sources(
    out: pl.DataFrame, extras: Mapping[str, pl.DataFrame] | None, config: PanelConfig, multiplier: float
) -> pl.DataFrame:
    """srcloop1b step 7: the per-symbol sources asked for (`SYMBOL_DATASETS`), gathered into the DECISION'S OWN bar.
    A bar is used only when its last stored minute is known at the decision; a bar without minutes, or not known
    yet, is null: a sum of an earlier bar is never carried (unlike the spot close) and nothing is filled with 0."""
    if not extras:
        return out
    tf = config.timeframe_ns
    for dataset_id, source in SYMBOL_DATASETS.items():
        if dataset_id not in extras:
            continue
        rows = extras[dataset_id]
        names = [panel for _lake, panel, _how in source.columns]
        if not rows.height:
            out = out.with_columns(pl.lit(None, dtype=pl.Float64).alias(panel) for panel in names)
            continue
        scale = multiplier if source.scaled else 1.0
        aggs: list[pl.Expr] = []
        for lake, panel, how in source.columns:
            value = pl.col(lake).cast(pl.Float64)
            if how == "close":
                aggs.append((value.last() * scale).alias(panel))
            else:  # an all-null group sums to 0 in polars: keep it null
                aggs.append(pl.when(value.is_not_null().any()).then(value.sum()).otherwise(None).alias(panel))
        gathered = (
            rows.sort(["symbol", "event_ns"])
            .group_by("symbol", ((pl.col("event_ns") // tf) * tf).alias("_src_start_ns"), maintain_order=True)
            .agg(*aggs, pl.col("available_ns").max().alias("_src_available_ns"))
        )
        own_bar = pl.col("decision_ns") - config.decision_delay_ns - tf
        out = (
            out.with_columns(own_bar.alias("_src_start_ns"))
            .join(gathered, on=["symbol", "_src_start_ns"], how="left")
            .with_columns(
                pl.when(pl.col("_src_available_ns") <= pl.col("decision_ns")).then(pl.col(panel)).otherwise(None)
                for panel in names
            )
            .drop("_src_start_ns", "_src_available_ns")
        )
    return out


def _join_market(out: pl.DataFrame, market: Mapping[str, pl.DataFrame] | None) -> pl.DataFrame:
    """The newest row of each market dataset available at the decision (backward as-of on `available_ns` WITHOUT
    a symbol key: every row of a decision gets the same value), null once that row is older than the source's
    `max_age_ns` (a gap in the series)."""
    if market is None:
        return out
    if unknown := sorted(set(market) - set(MARKET_DATASETS)):
        raise ValueError(f"{unknown[0]} is not a market dataset ({', '.join(MARKET_DATASETS)})")
    for dataset_id, source in MARKET_DATASETS.items():
        if dataset_id not in market:
            continue
        frame = market[dataset_id]
        if frame.height and len(source.series) > 1 and "symbol" not in frame.columns:
            raise ValueError(f"{dataset_id} holds {len(source.series)} series: its rows need a symbol column")
        for lake_symbol, columns in source.series:
            # srcloop1b: each lake symbol of the dataset is its own series (the lake files carry `symbol`)
            rows = frame.filter(pl.col("symbol") == lake_symbol) if "symbol" in frame.columns else frame
            if not rows.height:
                out = out.with_columns(pl.lit(None, dtype=pl.Float64).alias(panel) for _lake, panel in columns)
                continue
            right = rows.select(
                *(pl.col(lake).cast(pl.Float64).alias(panel) for lake, panel in columns),
                pl.col("available_ns").cast(pl.Int64).alias("_market_available_ns"),
            ).sort("_market_available_ns")
            out = (
                out.sort("decision_ns")
                .join_asof(
                    right,
                    left_on="decision_ns",
                    right_on="_market_available_ns",
                    strategy="backward",
                    tolerance=source.max_age_ns,
                )
                .drop("_market_available_ns")
            )
    return out


SELECTION_CACHE_SIZE = 4  # a batch reads one or two panel frames with one or two n; each entry holds a frame copy


@dataclass(frozen=True, slots=True)
class SelectionCacheInfo:
    hits: int
    misses: int
    size: int


# (id(frame), n, window_days) -> (a WEAK reference to the frame, its selection), oldest first. The entry never keeps
# a frame alive: when the last holder lets go of it (a campaign keeps one panel in memory at a time), the reference's
# callback drops the entry and the selection (a full copy of the frame) with it. A hit is checked with `is`, so an id
# reused by a later frame cannot be mistaken for the old one.
_selection_cache: OrderedDict[tuple[int, int, int], tuple[weakref.ref[pl.DataFrame], pl.DataFrame]] = OrderedDict()
_selection_counts = {"hits": 0, "misses": 0}


def selection_cache_info() -> SelectionCacheInfo:
    return SelectionCacheInfo(_selection_counts["hits"], _selection_counts["misses"], len(_selection_cache))


def select_top_liquidity(frame: pl.DataFrame, n: int, *, window_days: int = 30) -> pl.DataFrame:
    """`compute_top_liquidity`, computed once per frame OBJECT, n and window (perf1: a batch asked for the same
    selection of the same panel frame 170 times, 12 % of its time). The key is the frame's identity, never its
    content: an equal frame that is another object is computed again. Frames are never changed in place in this
    code base, so the shared result is safe to hand out; the cache keeps the last `SELECTION_CACHE_SIZE` entries
    and none of a frame that is no longer held anywhere else."""
    key = (id(frame), n, window_days)
    held = _selection_cache.get(key)
    if held is not None and held[0]() is frame:
        _selection_counts["hits"] += 1
        _selection_cache.move_to_end(key)
        return held[1]
    _selection_counts["misses"] += 1
    out = compute_top_liquidity(frame, n, window_days=window_days)

    def forget(dead: weakref.ref[pl.DataFrame]) -> None:
        entry = _selection_cache.get(key)
        if entry is not None and entry[0] is dead:  # not the entry of a later frame that got the same id
            del _selection_cache[key]

    _selection_cache[key] = (weakref.ref(frame, forget), out)
    _selection_cache.move_to_end(key)
    while len(_selection_cache) > SELECTION_CACHE_SIZE:
        _selection_cache.popitem(last=False)
    return out


def compute_top_liquidity(frame: pl.DataFrame, n: int, *, window_days: int = 30) -> pl.DataFrame:
    """Daily point-in-time selection: at the first decision of each UTC day, the n members with the largest
    quote volume over the previous `window_days` days of AVAILABLE bars; held for that day."""
    with_day = frame.sort(["symbol", "decision_ns"]).with_columns(
        (pl.col("decision_ns") // DAY_NS).alias("_day"),
        # a NaN / inf volume would poison every later cumulative sum of the symbol (review): it counts as 0
        pl.when(pl.col("quote_volume").is_finite()).then(pl.col("quote_volume")).otherwise(0.0).alias("_qv"),
    )
    # quote volume of the as-of bars, counted once per bar (consecutive decisions may see the same bar)
    per_bar = with_day.unique(subset=["symbol", "bar_start_ns"], keep="first", maintain_order=True)
    # trailing sum over bar days in [day - window, day - 1] as a difference of cumulative sums (as-of joins): the
    # earlier (symbol, day) x (symbol, bar day) join was quadratic in days (4.4 GB on a 36-month 1d panel)
    daily = (
        per_bar.drop_nulls("bar_start_ns")
        .group_by("symbol", (pl.col("bar_start_ns") // DAY_NS).alias("_bar_day"))
        .agg(pl.col("_qv").sum())
        .sort(["symbol", "_bar_day"])
        .with_columns(
            pl.col("_qv").cum_sum().over("symbol").alias("_cum"),
            pl.int_range(1, pl.len() + 1).over("symbol").alias("_cnt"),
        )
        .select("symbol", "_bar_day", "_cum", "_cnt")
    )
    days = (
        with_day.select("symbol", "_day")
        .unique()
        .with_columns((pl.col("_day") - 1).alias("_hi"), (pl.col("_day") - window_days - 1).alias("_lo"))
    )

    def upto(key: str, suffix: str) -> pl.DataFrame:
        return (
            days.sort(["symbol", key])
            .join_asof(
                daily, left_on=key, right_on="_bar_day", by="symbol", strategy="backward", check_sortedness=False
            )
            .select("symbol", "_day", pl.col("_cum").alias(f"_cum{suffix}"), pl.col("_cnt").alias(f"_cnt{suffix}"))
        )

    trailing = (
        upto("_hi", "_hi")
        .join(upto("_lo", "_lo"), on=["symbol", "_day"], how="left")
        .filter((pl.col("_cnt_hi").fill_null(0) - pl.col("_cnt_lo").fill_null(0)) > 0)  # at least one bar day
        .select("symbol", "_day", (pl.col("_cum_hi") - pl.col("_cum_lo").fill_null(0.0)).alias("_trailing"))
    )
    first = with_day.filter(pl.col("decision_ns") == pl.col("decision_ns").min().over("_day"))
    ranked = (
        first.join(trailing, on=["symbol", "_day"], how="left")
        .filter(pl.col("member") & pl.col("_trailing").is_not_null())
        .with_columns(pl.col("_trailing").rank("ordinal", descending=True).over("_day").alias("_rank"))
        .filter(pl.col("_rank") <= n)
        .select("symbol", "_day", pl.lit(True).alias("selected"))
    )
    return (
        with_day.join(ranked, on=["symbol", "_day"], how="left")
        .with_columns((pl.col("selected").fill_null(False) & pl.col("member")).alias("selected"))
        .drop("_day", "_qv")
        .sort(["decision_ns", "symbol"])
    )


def bulk_source(symbol: str, dataset_id: str) -> tuple[str, float]:
    """(lake symbol, price multiplier) a contract's rows of `dataset_id` are stored under: the spot pair has its own
    name (1000SHIBUSDT -> SHIBUSDT, x 1000), every futures dataset the contract's. One mapping for the loader and
    the shard key (review v2.3 step 7). Known limit: a spot pair that keeps the prefix (1000SATS) is not found.
    A market dataset (P4b-2) is stored under its lake symbols whatever the contract: this gives the FIRST one
    (`ALL`); a dataset with several series is listed whole by `lake_symbols`, which the loader and the shard key
    use."""
    if dataset_id in MARKET_DATASETS:
        return MARKET_DATASETS[dataset_id].lake_symbol, 1.0
    if dataset_id in SYMBOL_DATASETS and SYMBOL_DATASETS[dataset_id].pattern:
        source = SYMBOL_DATASETS[dataset_id]  # srcloop1b: COIN-M `BTCUSD_PERP`, Coinbase `BTC-USD`
        base, multiplier = split_multiplier(symbol.removesuffix("USDT"))
        return source.pattern.format(base=base), multiplier if source.scaled else 1.0
    if dataset_id != SPOT:
        return symbol, 1.0
    base, multiplier = split_multiplier(symbol.removesuffix("USDT"))
    return f"{base}USDT", multiplier


def lake_symbols(symbol: str, dataset_id: str) -> list[str]:
    """Every lake symbol a contract's panel reads of `dataset_id`: all series of a market dataset (srcloop1b), else
    the one of `bulk_source`. The loader and the shard key list their files through it, so both name the same."""
    if dataset_id in MARKET_DATASETS:
        return [lake_symbol for lake_symbol, _columns in MARKET_DATASETS[dataset_id].series]
    return [bulk_source(symbol, dataset_id)[0]]


def months_between(start_ns: int, end_ns: int) -> list[str]:
    out: list[str] = []
    day = datetime.fromtimestamp(start_ns / 1e9, UTC).replace(day=1)
    end = datetime.fromtimestamp(end_ns / 1e9, UTC)
    while day <= end:
        out.append(day.strftime("%Y-%m"))
        day = day.replace(year=day.year + (day.month == 12), month=day.month % 12 + 1)
    return out


# P4b-2 review: a market row is visible days after its event (DefiLlama: a one-day interval and a two-day lag, D+3),
# so the first decisions of a window read rows of the month before it; a week covers that lag and `max_age_ns`
MARKET_LEAD_NS = 7 * DAY_NS


def read_months(dataset_id: str, first_ns: int, end_ns: int) -> list[str]:
    """The lake months a panel from `first_ns` reads of `dataset_id` (`months_between(first_ns, end_ns)`); a market
    dataset starts MARKET_LEAD_NS earlier. The loader and the shard key list the same files through it."""
    start = first_ns - MARKET_LEAD_NS if dataset_id in MARKET_DATASETS else first_ns
    return months_between(start, end_ns)


def load_panel(
    pit: PointInTime,
    data_root: Path,
    symbols: Sequence[str],
    *,
    first_bar_ns: int,
    last_bar_ns: int,
    config: PanelConfig,
    rule: str | None = PIT_RULE_V1,
    datasets: Sequence[str] = (KLINES, MARK, PREMIUM, FUNDING),
) -> Panel:
    """Read only the needed lake files, apply the point-in-time rules, assemble. Research role: every
    decision must be before the seal boundary of every dataset read. Symbols are processed one at a time
    (1m frames of one symbol in memory, then its panel rows), which bounds the peak memory."""
    if KLINES not in datasets:
        raise ValueError(f"{KLINES} is required (prices)")
    decisions = decision_grid(first_bar_ns, last_bar_ns, config)
    months_end = last_bar_ns + config.timeframe_ns + DAY_NS
    months = months_between(first_bar_ns, months_end)
    if decisions.is_empty():
        raise ValueError(f"no decisions between {first_bar_ns} and {last_bar_ns}")
    latest = int(cast(int, decisions.max()))

    def readable(dataset_id: str, source: str | Sequence[str], asked: Sequence[str]) -> list[str]:
        """The months of `asked` this role opens (value audit F2). A month left out that HAS files is what the loader
        used to read before it checked the span: the span is checked here instead, without opening them, so a span
        outside the dataset's research windows is refused as before and never read as missing data (ADR-040). The
        month after a window's end is left out too, and a span inside the window passes that check."""
        kept = pit.readable_months(dataset_id, asked)
        left_out = [m for m in asked if m not in kept]
        sources = [source] if isinstance(source, str) else list(source)
        if left_out and bulk_files(data_root, dataset_id, sources, left_out):
            pit.check_span(dataset_id, first_bar_ns, latest)
        return kept

    members = membership_spans(pit, rule)
    files: list[tuple[str, int]] = []
    parts: list[pl.DataFrame] = []
    funding_parts: list[pl.DataFrame] = []
    # P4b-2: a market dataset is one series for every symbol, read once through the same point-in-time path
    market: dict[str, pl.DataFrame] = {}
    for dataset_id in (d for d in datasets if d in MARKET_DATASETS):
        series = lake_symbols("", dataset_id)  # every series of the dataset, whatever the contract
        read = load_bulk(
            data_root,
            dataset_id,
            series,
            readable(dataset_id, series, read_months(dataset_id, first_bar_ns, months_end)),
        )
        files += read.files
        market[dataset_id] = pl.DataFrame()
        if read.frame.height:
            pit.check_span(dataset_id, first_bar_ns, latest)
            market[dataset_id] = pit.rows_visible(read.frame, dataset_id)
    for symbol in symbols:
        frames: dict[str, pl.DataFrame] = {}
        multiplier = bulk_source(symbol, SPOT)[1]
        for dataset_id in (d for d in datasets if d not in MARKET_DATASETS):
            source = bulk_source(symbol, dataset_id)[0]  # the spot pair is stored under its own name
            read = load_bulk(data_root, dataset_id, [source], readable(dataset_id, source, months))
            files += read.files
            if read.frame.height:
                pit.check_span(dataset_id, first_bar_ns, latest)  # warm-up included (ADR-040)
                visible = pit.rows_visible(read.frame, dataset_id)
                frames[dataset_id] = (
                    visible.with_columns(pl.lit(symbol).alias("symbol")) if source != symbol else visible
                )
        if KLINES not in frames:
            raise FileNotFoundError(f"no {KLINES} lake files for {symbol} in {months[0]}..{months[-1]}")
        parts.append(
            assemble(
                decisions,
                [symbol],
                frames[KLINES],
                config,
                mark=frames.get(MARK),
                premium=frames.get(PREMIUM),
                funding=frames.get(FUNDING),
                members=members,
                metrics=frames.get(METRICS, pl.DataFrame()) if METRICS in datasets else None,
                spot=frames.get(SPOT, pl.DataFrame()) if SPOT in datasets else None,
                mark_stale=True,
                spot_multiplier=multiplier,
                market=market or None,
                extras={d: frames.get(d, pl.DataFrame()) for d in datasets if d in SYMBOL_DATASETS} or None,
            )
        )
        priced = settlement_prices(frames.get(FUNDING), frames.get(MARK), None, frames[KLINES])
        index_files = funding_index_files(data_root, symbol, pit.readable_months(INDEX, months), datasets)
        # ADR-080 addendum: a funded symbol's index files are part of its data version (and of the panel store's
        # key, `price_datasets`), read or not, so both paths name the same files (review finding)
        files += index_files
        needs_index = (
            INDEX not in datasets and FUNDING in frames and bool(priced["price_source"].is_in(["last", "none"]).any())
        )
        if needs_index:
            # a settlement minute without a mark is priced by the index first; the index is read only for such a
            # symbol, its 1m rows kept only for those minutes. `readable` runs even when no index month is left,
            # so an index whose windows miss the span is refused, not replaced by the futures open
            index_months = readable(INDEX, symbol, months)
            read = load_bulk(data_root, INDEX, [symbol], index_months) if index_files else None
            if read is not None and read.frame.height:
                pit.check_span(INDEX, first_bar_ns, latest)
                needed = priced.filter(pl.col("price_source") != "mark").select(
                    (pl.col("event_ns") // MINUTE_NS * MINUTE_NS).alias("event_ns")
                )
                index = pit.rows_visible(read.frame, INDEX).join(needed.unique(), on="event_ns", how="semi")
                priced = settlement_prices(
                    frames.get(FUNDING),
                    frames.get(MARK),
                    index.with_columns(pl.lit(symbol).alias("symbol")),
                    frames[KLINES],
                )
        funding_parts.append(priced)
        del frames
    frame = pl.concat(parts, how="diagonal_relaxed").sort(["decision_ns", "symbol"])
    # c3reg review: the panel names its rule, so a direct v2 load gets the v2 experiment key (v1 adds nothing)
    return Panel(frame, pl.concat(funding_parts, how="diagonal_relaxed"), files, config, universe=rule)


def membership_spans(pit: PointInTime, rule: str | None) -> pl.DataFrame | None:
    members = None
    if rule is not None:
        rows = pit.catalog.conn.execute(
            "select i.venue_symbol, m.from_ns, m.to_ns from universe_membership m join instrument i "
            "using (instrument_id) where m.rule_version = ? and i.venue = 'binance'",
            (rule,),
        ).fetchall()
        members = pl.DataFrame(
            {"symbol": [r[0] for r in rows], "from_ns": [r[1] for r in rows], "to_ns": [r[2] for r in rows]},
            schema={"symbol": pl.String, "from_ns": pl.Int64, "to_ns": pl.Int64},
        )
    return members


def funding_feature(funding: pl.DataFrame) -> pl.DataFrame:
    """(symbol, funding_rate, available_ns): the 8h-equivalent rate of every settlement row, so 1 h, 4 h and 8 h
    payers rank alike (B6 review). The rate accrued over the time since the symbol's previous settlement, capped at
    the stated interval (c3prep H3-b option 2, user decision 2026-12-10): the first row after an interval change
    (1 h -> 4 h after 2 h, 4 h -> 8 h after 4 h) is not shrunk by the new, longer interval. Times are compared by
    the minute (calc_time carries milliseconds); the second row of a same-minute pair is measured from the previous
    minute with a settlement. A first row, or a gap longer than the interval (a missing settlement), uses the
    interval. Rows without `funding_interval_hours` keep the rate as it is."""
    if "funding_interval_hours" not in funding.columns:
        return funding.select("symbol", pl.col("last_funding_rate").alias("funding_rate"), "available_ns")
    minute = pl.col("event_ns").cast(pl.Int64) // MINUTE_NS * MINUTE_NS
    interval = pl.col("funding_interval_hours").cast(pl.Float64)
    ordered = funding.with_columns(minute.alias("_minute")).sort(["symbol", "event_ns"])
    previous = pl.col("_minute").shift(1).over("symbol")
    ordered = ordered.with_columns(
        pl.when(previous == pl.col("_minute")).then(None).otherwise(previous).alias("_prev")
    ).with_columns(
        # a same-minute row takes the earlier row's previous minute; the first row of a symbol stays null
        pl.when(pl.col("_minute").shift(1).over("symbol") == pl.col("_minute"))
        .then(pl.col("_prev").shift(1).over("symbol"))
        .otherwise(pl.col("_prev"))
        .alias("_prev")
    )
    observed = ((pl.col("_minute") - pl.col("_prev")).cast(pl.Float64) / HOUR_NS).fill_null(interval)
    hours = pl.min_horizontal(observed, interval)
    return ordered.select("symbol", (pl.col("last_funding_rate") * 8.0 / hours).alias("funding_rate"), "available_ns")


def settlements(funding: pl.DataFrame | None, mark: pl.DataFrame | None) -> pl.DataFrame:
    """Funding events with the mark price at settlement: the open of the 1m mark bar of the settlement's minute (§9).
    ADR-080 / F-027: Binance calc_time carries milliseconds past the settlement, so the bar is found by the minute
    the settlement falls in (never a later minute: no look-ahead); a minute without a mark bar leaves the event
    unmarked. Two rows inside one minute (the 2026 equity perps) are two settlements: the Binance monthly file and
    REST /fapi/v1/fundingRate both list them as separate funding records, so both are paid (ADR-080)."""
    schema = {"symbol": pl.String, "event_ns": pl.Int64, "rate": pl.Float64, "mark": pl.Float64}
    if funding is None or not funding.height:
        return pl.DataFrame(schema=schema)
    minute = (pl.col("event_ns") // MINUTE_NS * MINUTE_NS).alias("_minute")
    events = funding.select(
        "symbol", pl.col("event_ns").cast(pl.Int64), pl.col("last_funding_rate").alias("rate")
    ).with_columns(minute)
    if mark is None or not mark.height:
        return events.drop("_minute").with_columns(pl.lit(None, dtype=pl.Float64).alias("mark"))
    prices = mark.select(
        "symbol", pl.col("event_ns").cast(pl.Int64).alias("_minute"), pl.col("open").alias("mark")
    ).unique(subset=["symbol", "_minute"], keep="first", maintain_order=True)
    return (
        events.join(prices, on=["symbol", "_minute"], how="left")
        .drop("_minute")
        .select("symbol", "event_ns", "rate", "mark")
        .sort(["symbol", "event_ns"])
    )


INDEX = "binance.um.bulk.index_klines_1m"  # read by the loader only to price a settlement without a mark
PRICE_SOURCES = ("mark", "index", "last")  # ADR-080 addendum: the order a settlement's price is taken in


def price_datasets(datasets: Sequence[str]) -> list[str]:
    """The datasets a panel of `datasets` may read: with funding also the index klines (the second settlement price,
    ADR-080 addendum 1). The panel store keys a shard by the files of all of them."""
    extra = [INDEX] if FUNDING in datasets and INDEX not in datasets else []
    return [*datasets, *extra]


def funding_index_files(
    data_root: Path, symbol: str, months: Sequence[str], datasets: Sequence[str]
) -> list[tuple[str, int]]:
    """(path, size) of the symbol's index files a funded panel depends on (empty without funding)."""
    if INDEX not in price_datasets(datasets) or INDEX in datasets:
        return []
    return [
        (f.relative_to(data_root).as_posix(), f.stat().st_size) for f in bulk_files(data_root, INDEX, [symbol], months)
    ]


def _minute_open(frame: pl.DataFrame | None, name: str) -> pl.DataFrame:
    schema = {"symbol": pl.String, "_minute": pl.Int64, name: pl.Float64}
    if frame is None or not frame.height:
        return pl.DataFrame(schema=schema)
    return (
        frame.select("symbol", pl.col("event_ns").cast(pl.Int64).alias("_minute"), pl.col("open").cast(pl.Float64))
        .rename({"open": name})
        .unique(subset=["symbol", "_minute"], keep="first", maintain_order=True)
    )


def settlement_prices(
    funding: pl.DataFrame | None,
    mark: pl.DataFrame | None,
    index: pl.DataFrame | None,
    last: pl.DataFrame | None,
) -> pl.DataFrame:
    """Real-data settlements (ADR-080 and its addendum, user decision 2026-12-11): (symbol, event_ns, rate, mark,
    price_source). The price is the open of the settlement's own minute (`event_ns` floored to the minute, never a
    later or an earlier minute) from the mark klines, else the index klines, else the futures (last) klines; the
    `mark` column holds the price used and `price_source` names it ("mark" | "index" | "last"), "none" when no
    source has a bar in that minute (then the settlement is not paid and counts as dropped). Both rows of a
    same-minute pair are settled (ADR-080 decision 2). The synthetic markets use `settlements` (no source column)."""
    schema = {
        "symbol": pl.String,
        "event_ns": pl.Int64,
        "rate": pl.Float64,
        "mark": pl.Float64,
        "price_source": pl.String,
    }
    if funding is None or not funding.height:
        return pl.DataFrame(schema=schema)
    out = funding.select(
        "symbol", pl.col("event_ns").cast(pl.Int64), pl.col("last_funding_rate").cast(pl.Float64).alias("rate")
    ).with_columns((pl.col("event_ns") // MINUTE_NS * MINUTE_NS).alias("_minute"))
    for name, frame in zip(PRICE_SOURCES, (mark, index, last), strict=True):
        out = out.join(_minute_open(frame, f"_{name}"), on=["symbol", "_minute"], how="left")
    source = pl.when(pl.col("_mark").is_not_null()).then(pl.lit("mark"))
    source = source.when(pl.col("_index").is_not_null()).then(pl.lit("index"))
    source = source.when(pl.col("_last").is_not_null()).then(pl.lit("last")).otherwise(pl.lit("none"))
    return (
        out.with_columns(pl.coalesce("_mark", "_index", "_last").alias("mark"), source.alias("price_source"))
        .select(list(schema))
        .sort(["symbol", "event_ns"])
    )


def slice_panel(panel: Panel, first_decision_ns: int, last_decision_ns: int, *, warmup_ns: int = 0) -> Panel:
    """The decisions in [first, last] (research splits: selection / confirmation, design §8), preceded by
    `warmup_ns` of earlier decisions so features have their lookback. Warm-up rows are marked not complete
    (no orders) and are excluded from the metrics (`evaluate_from_ns`). Funding settlements are kept up to
    one bar after the last decision (the last interval's cash flows)."""
    lo = first_decision_ns - warmup_ns
    frame = panel.frame.filter(pl.col("decision_ns").is_between(lo, last_decision_ns)).with_columns(
        (pl.col("complete") & (pl.col("decision_ns") >= first_decision_ns)).alias("complete")
    )
    funding = panel.funding.filter(
        pl.col("event_ns").is_between(first_decision_ns, last_decision_ns + panel.config.timeframe_ns)
    )
    return Panel(
        frame,
        funding,
        panel.files,
        panel.config,
        evaluate_from_ns=first_decision_ns if warmup_ns else None,
        universe=panel.universe,
    )
