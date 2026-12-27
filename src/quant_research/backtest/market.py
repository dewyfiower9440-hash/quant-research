"""Engine inputs shared by both engines (Phase 2 steps 6-7): price / range / funding matrices and the
point-in-time target weights. The two engines differ in ACCOUNTING only (event: quantities and cash;
vector: weights), which is what the cross-check compares.

Fidelity (§9-5):
- L0: fills at the as-of bar close, no costs, no funding (research upper bound, never for adoption);
- L1: fills at the execution interval's first 1m open, fee + half spread + impact, funding at settlement,
  liquidation on the interval's mark high / low (event engine);
- L2: needs aggTrades (not collected) -> refused.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import numpy.typing as npt
import polars as pl

from quant_research.backtest.cost_calibration import CostCalibration, calibration_arrays
from quant_research.backtest.costs import CostModel
from quant_research.errors import AppError
from quant_research.strategy.compile import Compiled
from quant_research.strategy.spec import TIMEFRAME_NS, StrategySpec

Fidelity = Literal["L0", "L1", "L2"]
YEAR_NS = 365 * 86_400 * 10**9
DAY_NS = 86_400 * 10**9
ATR_WINDOW = 14
ADV_DAYS = 30
F64 = npt.NDArray[np.float64]


class FidelityUnavailable(AppError):
    """The requested fidelity needs data that is not collected (L2: aggTrades)."""


@dataclass(frozen=True, slots=True)
class Market:
    decisions: npt.NDArray[np.int64]  # (T,)
    symbols: list[str]  # (N,)
    price: F64  # (T, N) fill price at decision t (carried forward over missing data)
    # (T, N) fill price observed and (L1) interval complete; on a real panel (ADR-087) also no dead and no stale bar
    tradable: npt.NDArray[np.bool_]
    high: F64  # (T, N) interval high / low (NaN if missing)
    low: F64
    mark_high: F64
    mark_low: F64
    atr: F64  # (T, N) point-in-time ATR(ATR_WINDOW) of the as-of bars
    funding: F64  # (T, N) sum over settlements in interval t of rate * mark / price[t]
    funding_events: dict[tuple[int, int], list[tuple[float, float]]]  # (t, i) -> [(rate, mark)]
    sigma_daily: F64  # (T, N) for impact
    adv: F64  # (T, N) average daily quote volume (impact)
    funding_known: bool  # False: no funding data loaded (perps: funding not modelled)
    # D4-1 (ADR-077): calibrated half spread per decision and symbol (T, N) and impact k per symbol (N); NaN or
    # None = the cost model's prior
    half_spread: F64 | None = None
    impact_k: F64 | None = None
    # ADR-080 recurrence check: settlements of the panel's symbols inside the simulated intervals, and those of them
    # that carry a rate and a mark (the ones the engines pay)
    funding_input: int = 0
    funding_applied: int = 0
    # ADR-080 addendum: the paid settlements by price source ("mark" | "index" | "last"); empty for synthetic markets
    funding_sources: dict[str, int] = field(default_factory=dict[str, int])
    # ADR-087: (T, N) the bar the decision reads traded nothing (quote volume 0); real panels only, None for a
    # synthetic market. A dead bar is never tradable, its target is 0 and the engines close a position held there
    dead: npt.NDArray[np.bool_] | None = None


@dataclass(frozen=True, slots=True)
class Targets:
    weight: F64  # (T, N) signed target weight (fraction of equity), 0 = flat
    desire: npt.NDArray[np.int8]  # (T, N) +1 / -1 / 0 from the entry conditions (eligible only)


# ADR-059 (pre-registered): the constants of `portfolio_vol_target`. They are not spec fields, so the hash of every
# earlier spec is unchanged; changing one of them takes a new sizing method name, never the same name.
NAME_CAP = 0.10  # per-name weight, the hard limit D-09 of live trading applied to the backtest
RHO_MAX = 0.95  # the average pairwise correlation is clipped to [0, RHO_MAX]


def rho_min_bars(window: int) -> int:
    """Bars with a cross-section the correlation estimate needs inside its window."""
    return max(5, window // 4)


def portfolio_warmup_bars(vol_window: int) -> int:
    """Bars `portfolio_vol_target` needs before its first weight: the volatility window, then the correlation's."""
    return vol_window + rho_min_bars(vol_window)


def mean_pairwise_correlation(x: F64, member: npt.NDArray[np.bool_], window: int) -> F64:
    """ADR-059 decision 1, steps 2-3. `x` (T, N): each bar's return over its trailing volatility. Per bar the mean
    of x_i * x_j over the pairs of members with a finite x; then the mean of those over the last `window` bars
    (this one included), clipped to [0, RHO_MAX]. NaN where fewer than `rho_min_bars(window)` bars had a
    cross-section. Row t uses rows <= t only."""
    ok = member & np.isfinite(x)
    xz: F64 = np.asarray(np.where(ok, x, 0.0), dtype=np.float64)
    m: F64 = np.asarray(np.count_nonzero(ok, axis=1), dtype=np.float64)
    total = xz.sum(axis=1)
    squares = (xz * xz).sum(axis=1)
    has = m >= 2
    pairs: F64 = np.asarray(np.where(has, m * (m - 1.0), 1.0), dtype=np.float64)
    c: F64 = np.asarray(np.where(has, (total * total - squares) / pairs, 0.0), dtype=np.float64)
    run_c = np.concatenate([np.zeros(1), np.cumsum(c)])
    run_n = np.concatenate([np.zeros(1), np.cumsum(has.astype(np.float64))])
    t: npt.NDArray[np.int64] = np.arange(x.shape[0], dtype=np.int64)
    lo: npt.NDArray[np.int64] = np.asarray(np.maximum(t + 1 - window, 0), dtype=np.int64)
    count = run_n[t + 1] - run_n[lo]
    enough = count >= rho_min_bars(window)
    mean: F64 = np.asarray(
        np.where(enough, (run_c[t + 1] - run_c[lo]) / np.maximum(count, 1.0), np.nan), dtype=np.float64
    )
    return np.asarray(np.clip(mean, 0.0, RHO_MAX), dtype=np.float64)


def portfolio_weights(
    desire: npt.NDArray[np.int8], sigma_ann: F64, rho: F64, *, target: float, max_leverage: float
) -> F64:
    """ADR-059 decision 1, steps 4-5: the names with a signal are unit-risk legs (sign / annual volatility) scaled
    so that the book's volatility is `target` under one pairwise correlation `rho[t]`; then the per-name cap, then
    the gross cap (the whole row scaled down). No weight on a bar without a correlation estimate or for a name
    without a volatility estimate."""
    with np.errstate(divide="ignore", invalid="ignore"):
        live = (desire != 0) & np.isfinite(sigma_ann) & (sigma_ann > 0)
        d: F64 = np.asarray(np.where(live, desire, 0), dtype=np.float64)
        k = np.abs(d).sum(axis=1)
        net = d.sum(axis=1)
        variance = np.maximum(k + rho * (net * net - k), k * (1.0 - RHO_MAX))
        usable = (k > 0) & np.isfinite(rho)
        v: F64 = np.asarray(np.where(usable, np.sqrt(np.where(usable, variance, 1.0)), np.nan), dtype=np.float64)
        raw: F64 = np.asarray(d * target / (sigma_ann * v[:, None]), dtype=np.float64)
    w: F64 = np.asarray(np.where(np.isfinite(raw), np.clip(raw, -NAME_CAP, NAME_CAP), 0.0), dtype=np.float64)
    gross = np.abs(w).sum(axis=1)
    scale: F64 = np.asarray(
        np.where(gross > max_leverage, max_leverage / np.maximum(gross, 1e-300), 1.0), dtype=np.float64
    )
    return w * scale[:, None]


def _is_grid(frame: pl.DataFrame, decisions: list[int], symbols: list[str]) -> bool:
    """True when the rows of `frame` are exactly the decisions x symbols grid in (decision, symbol) order: every
    decision of the increasing `decisions` with every symbol of `symbols`, once each, in that order."""
    t, n = len(decisions), len(symbols)
    if t == 0 or n == 0 or frame.height != t * n or frame["decision_ns"].null_count() > 0:
        return False
    wanted = np.array(decisions, dtype=np.int64)
    if t > 1 and not bool(np.all(wanted[1:] > wanted[:-1])):
        return False
    got = frame["decision_ns"].cast(pl.Int64).to_numpy()
    return bool(np.array_equal(got, np.repeat(wanted, n))) and frame["symbol"].to_list() == symbols * t


def _matrix(
    frame: pl.DataFrame, column: str, decisions: list[int], symbols: list[str], *, grid: bool | None = None
) -> F64:
    """`column` as a (decision, symbol) matrix, NaN where there is no row or no value. `grid` says whether the rows
    are already the full grid in order (`_is_grid`; None = check here): then the column is the matrix read row by
    row, the same values the pivot gives (perf1: 14 pivots per backtest were a third of `prepare`)."""
    if _is_grid(frame, decisions, symbols) if grid is None else grid:
        flat = frame[column].cast(pl.Float64).to_numpy()
        # column-major, as the pivot's `to_numpy` is: numpy sums a row-major array in another order, and the last
        # digits of every SR moved (1e-13 relative) when this returned the same values row-major
        return np.array(flat.reshape(len(decisions), len(symbols)), dtype=np.float64, order="F")
    wide = (
        frame.select("decision_ns", "symbol", pl.col(column).cast(pl.Float64))
        .pivot(on="symbol", index="decision_ns", values=column)
        .sort("decision_ns")
    )
    for s in symbols:
        if s not in wide.columns:
            wide = wide.with_columns(pl.lit(None, dtype=pl.Float64).alias(s))
    out = wide.select(symbols).to_numpy().astype(np.float64)
    if out.shape[0] != len(decisions):
        raise ValueError("panel is not a full decision x symbol grid")
    return out


def prepare(
    spec: StrategySpec,
    compiled: Compiled,
    panel: pl.DataFrame,
    funding_events: pl.DataFrame,
    *,
    fidelity: Fidelity,
    config_latency_ns: int = 0,
    calibration: CostCalibration | None = None,
    settle_funding: bool = True,
    dead_bars: bool = False,
) -> tuple[Market, Targets]:
    """`dead_bars` (ADR-087, real panels only: `backtest.run.real_panel`): a bar that traded nothing (quote volume
    0) is not tradable, carries no target and is reported as `Market.dead`, so the engines close what is held
    there. Off (a synthetic market), nothing reads the volume and `Market.dead` is None."""
    if fidelity == "L2":
        raise FidelityUnavailable("L2 fidelity needs aggTrades replay; aggTrades are not collected (T2)")
    frame = panel.join(compiled.frame, on=["symbol", "decision_ns"], how="left").sort(["decision_ns", "symbol"])
    symbols = sorted(set(frame["symbol"].to_list()))
    decisions = sorted(set(frame["decision_ns"].to_list()))
    tf = TIMEFRAME_NS[spec.timeframe]
    bars_per_year = YEAR_NS / tf
    bars_per_day = DAY_NS / tf
    # point-in-time inputs computed per symbol on the as-of bars (no future rows involved)
    frame = frame.sort(["symbol", "decision_ns"]).with_columns(
        (pl.col("close") / pl.col("close").shift(1).over("symbol")).log().alias("_lr"),
    )
    frame = frame.with_columns(
        pl.col("_lr")
        .rolling_std(spec.sizing.vol_window, min_samples=spec.sizing.vol_window)
        .over("symbol")
        .alias("_sd"),
        pl.max_horizontal(
            pl.col("high") - pl.col("low"),
            (pl.col("high") - pl.col("close").shift(1).over("symbol")).abs(),
            (pl.col("low") - pl.col("close").shift(1).over("symbol")).abs(),
        )
        .rolling_mean(ATR_WINDOW, min_samples=ATR_WINDOW)
        .over("symbol")
        .alias("_atr"),
        (
            pl.col("quote_volume").rolling_mean(int(ADV_DAYS * bars_per_day), min_samples=1).over("symbol")
            * bars_per_day
        ).alias("_adv"),
    ).sort(["decision_ns", "symbol"])
    grid = _is_grid(frame, decisions, symbols)  # once: every matrix below reads the same rows in the same order
    price_col = "close" if fidelity == "L0" else "exec_open"
    raw_price = _matrix(frame, price_col, decisions, symbols, grid=grid)
    observed = ~np.isnan(raw_price)
    complete = (
        _matrix(frame.with_columns(pl.col("complete").cast(pl.Float64)), "complete", decisions, symbols, grid=grid)
        == 1.0
    )
    tradable = observed & (complete if fidelity == "L1" else True)
    dead: npt.NDArray[np.bool_] | None = None
    if dead_bars:  # a missing volume (no bar, a gap) is NaN here and so never dead (ADR-087 addendum 1)
        gone: npt.NDArray[np.bool_] = np.asarray(
            _matrix(frame, "quote_volume", decisions, symbols, grid=grid) <= 0.0, dtype=np.bool_
        )
        if "bar_stale" in frame.columns:  # addendum 2: a carried bar is a gap: no order, and never a dead bar
            stale = (
                _matrix(
                    frame.with_columns(pl.col("bar_stale").cast(pl.Float64)), "bar_stale", decisions, symbols, grid=grid
                )
                == 1.0
            )
            gone = gone & ~stale
            tradable = tradable & ~stale
        tradable = tradable & ~gone
        dead = gone
    # carry the last observed price over missing data (no trading there); NaN until a symbol's first price
    rows: npt.NDArray[np.int64] = np.arange(raw_price.shape[0], dtype=np.int64)
    cols: npt.NDArray[np.int64] = np.arange(raw_price.shape[1], dtype=np.int64)
    seen: npt.NDArray[np.int64] = np.maximum.accumulate(
        np.asarray(np.where(observed, rows[:, None], -1), dtype=np.int64), axis=0
    )
    price: F64 = np.array(  # row-major, as the copy this replaced was (the layout decides numpy's summing order)
        np.where(seen >= 0, raw_price[np.maximum(seen, 0), cols[None, :]], np.nan), dtype=np.float64, order="C"
    )
    sd = _matrix(frame, "_sd", decisions, symbols, grid=grid)
    sigma_daily = sd * math.sqrt(bars_per_day)
    sigma_ann = sd * math.sqrt(bars_per_year)
    # desire: long wins only when short is not also true; eligibility from the universe
    long_ = _matrix(frame.with_columns(pl.col("long").cast(pl.Float64)), "long", decisions, symbols, grid=grid) == 1.0
    short_ = (
        _matrix(frame.with_columns(pl.col("short").cast(pl.Float64)), "short", decisions, symbols, grid=grid) == 1.0
    )
    eligible_col = (
        "selected" if spec.universe.selector == "pit_top_liquidity" and "selected" in frame.columns else "member"
    )
    eligible = (
        _matrix(frame.with_columns(pl.col(eligible_col).cast(pl.Float64)), eligible_col, decisions, symbols, grid=grid)
        == 1.0
    )
    if spec.universe.selector == "fixed":
        eligible &= np.array([s in spec.universe.symbols for s in symbols])[None, :]
    desire = np.where(long_ & ~short_, 1, np.where(short_ & ~long_, -1, 0)).astype(np.int8)
    desire = np.where(eligible, desire, 0).astype(np.int8)
    if dead is not None:  # no target on a dead bar; under the portfolio sizing the others share the target
        desire = np.where(dead, 0, desire).astype(np.int8)
    lev, n = spec.sizing.max_leverage, spec.universe.n
    if spec.sizing.method == "portfolio_vol_target":  # ADR-059: the names with a signal share the target
        with np.errstate(divide="ignore", invalid="ignore"):
            standardised = _matrix(frame, "_lr", decisions, symbols, grid=grid) / sd
        if "member" in frame.columns:
            member = (
                _matrix(frame.with_columns(pl.col("member").cast(pl.Float64)), "member", decisions, symbols, grid=grid)
                == 1.0
            )
        else:
            member = np.ones(price.shape, dtype=np.bool_)
        rho = mean_pairwise_correlation(standardised, member, spec.sizing.vol_window)
        weight = portfolio_weights(desire, sigma_ann, rho, target=spec.sizing.target_ann_vol, max_leverage=lev)
        desire = np.where(weight != 0, desire, 0).astype(np.int8)  # no estimate yet: no position
    else:
        if spec.sizing.method == "equal":
            size = np.full(price.shape, lev / n)
        elif spec.sizing.method == "equal_capped":  # ADR-061 decision 3: `equal` under the per-name cap (D-09)
            size = np.full(price.shape, min(lev / n, NAME_CAP))
        else:
            with np.errstate(divide="ignore", invalid="ignore"):
                size = np.minimum(spec.sizing.target_ann_vol / sigma_ann, lev) / n
        # ADR-087 decision 3: no weight without a positive, finite volatility estimate (target / 0 was the
        # per-name maximum, and the equal sizings never looked at the estimate)
        size = np.where(np.isfinite(size) & (size > 0) & np.isfinite(sigma_ann) & (sigma_ann > 0), size, 0.0)
        desire = np.where(size > 0, desire, 0).astype(np.int8)  # no volatility estimate yet: no position
        weight = (desire * size).astype(np.float64)
    # funding settlements inside [d_t + latency, d_{t+1} + latency)
    fund = np.zeros(price.shape)
    events: dict[tuple[int, int], list[tuple[float, float]]] = {}
    funding_known = funding_events.height > 0
    funding_input = funding_applied = 0
    funding_sources: dict[str, int] = {}
    if fidelity == "L1" and funding_known:
        starts = np.array(decisions, dtype=np.int64) + config_latency_ns
        col = {s: i for i, s in enumerate(symbols)}
        sourced = "price_source" in funding_events.columns  # real data only (ADR-080 addendum)
        source_col = pl.col("price_source") if sourced else pl.lit(None, dtype=pl.String).alias("price_source")
        held = funding_events.select("symbol", "event_ns", "rate", "mark", source_col).filter(
            pl.col("symbol").is_in(symbols)
        )
        if held["event_ns"].null_count() > 0:  # the row loop stopped here too; as floats the search would be wrong
            raise ValueError(f"funding: {held['event_ns'].null_count()} settlement without a time")
        # the interval of every settlement in one search (perf1: one search per row was 1.1 million calls a pair);
        # the rows keep their order, so each cell's sum adds its settlements in the order it always did
        interval: npt.NDArray[np.int64] = np.asarray(
            np.searchsorted(starts, held["event_ns"].cast(pl.Int64).to_numpy(), side="right") - 1, dtype=np.int64
        )
        inside = (interval >= 0) & (interval < len(decisions) - 1)  # not before the first or after the last interval
        funding_input = int(np.count_nonzero(inside))
        paid = held.filter(pl.Series(inside)).with_columns(pl.Series("_t", interval[inside], dtype=pl.Int64))
        for sym, _, rate, mark, source, t in paid.iter_rows():
            if rate is None or mark is None:
                continue  # unpaid: counted by the recurrence check (ADR-080)
            if not settle_funding:  # fimpl: the funding-omission defect of a harness arm; counted in, never paid
                continue
            funding_applied += 1
            if source is not None:
                funding_sources[str(source)] = funding_sources.get(str(source), 0) + 1
            i = col[sym]
            events.setdefault((t, i), []).append((float(rate), float(mark)))
            if not np.isnan(price[t, i]):
                fund[t, i] += float(rate) * float(mark) / price[t, i]
    adv = _matrix(frame, "_adv", decisions, symbols, grid=grid)
    half_spread: F64 | None = None
    impact_k: F64 | None = None
    if calibration is not None:  # D4-1: the table's value per decision and symbol (NaN = the prior)
        half_spread, impact_k = calibration_arrays(
            calibration, symbols, np.array(decisions, dtype=np.int64), sigma_daily, adv
        )
    market = Market(
        decisions=np.array(decisions, dtype=np.int64),
        symbols=symbols,
        price=price,
        tradable=tradable,
        high=_matrix(frame, "exec_high", decisions, symbols, grid=grid),
        low=_matrix(frame, "exec_low", decisions, symbols, grid=grid),
        mark_high=_matrix(frame, "mark_exec_high", decisions, symbols, grid=grid),
        mark_low=_matrix(frame, "mark_exec_low", decisions, symbols, grid=grid),
        atr=_matrix(frame, "_atr", decisions, symbols, grid=grid),
        funding=fund,
        funding_events=events,
        sigma_daily=sigma_daily,
        adv=adv,
        funding_known=funding_known,
        half_spread=half_spread,
        impact_k=impact_k,
        funding_input=funding_input,
        funding_applied=funding_applied,
        funding_sources=funding_sources,
        dead=dead,
    )
    return market, Targets(weight=weight, desire=desire)


def trade_rate(
    cost: CostModel,
    notional: float,
    sigma_daily: float,
    adv: float,
    fidelity: Fidelity,
    *,
    half_spread: float | None = None,
    impact_k: float | None = None,
) -> float:
    if fidelity == "L0":
        return 0.0
    return cost.rate(
        notional,
        None if math.isnan(sigma_daily) else sigma_daily,
        None if math.isnan(adv) else adv,
        half_spread=half_spread,
        impact_k=impact_k,
    )
