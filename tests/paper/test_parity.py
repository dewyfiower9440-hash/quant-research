"""tradepath2b's pass line: on the same traded 1m klines, the paper path's newest target weights are the backtest's.

The reference is the backtest's own chain on the MINUTES (`assemble` with stale bars marked, `select_top_liquidity`,
`compile_spec`, `prepare(..., dead_bars=True)`); the paper side reads the same minutes from D0 part files through
`paper.klines` (hourly bars) and `paper.feed.panel_from_klines`. Prices are equal bit for bit; a 4h / 1d volume is
the sum of hourly sums on the paper side, so volumes are compared to 1e-12 (the order of adding)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.market import prepare
from quant_research.backtest.panel import PanelConfig, assemble, decision_grid, select_top_liquidity
from quant_research.d0 import store
from quant_research.paper.feed import newest_bar, panel_from_klines
from quant_research.paper.klines import AVAILABLE_LAG_NS, FORWARD_SOURCE, KLINE_COLUMNS, KlineStore
from quant_research.paper.run import apply_top_m, target_weights
from quant_research.strategy.compile import compile_spec
from quant_research.strategy.spec import TIMEFRAME_NS, StrategySpec
from quant_research.strategy.templates import templates

MINUTE_NS = 60 * 10**9
HOUR_NS = 60 * MINUTE_NS
DAY_NS = 24 * HOUR_NS
T0_NS = 1_790_000_000 * 10**9 // DAY_NS * DAY_NS  # a UTC midnight
DAYS = 40
SYMBOLS = ["AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT", "EEEUSDT", "FFFUSDT"]
NOW_NS = T0_NS + DAYS * DAY_NS + 5 * MINUTE_NS  # every bar of the 40 days is closed and in
DEAD = "DDDUSDT"  # trades nothing on the last day (a delisted contract's fixed-price bars)
GONE = "FFFUSDT"  # its klines end a day early (a gap: the newest bars are carried)


def _minutes() -> pl.DataFrame:
    """Random-walk 1m bars with traded volume, as text the way the endpoint gives them, parsed back to floats so
    both sides start from the very same numbers."""
    rng = np.random.default_rng(11)
    n = DAYS * 1_440
    frames: list[pl.DataFrame] = []
    for k, symbol in enumerate(SYMBOLS):
        close = 50.0 * (k + 1) * np.exp(np.cumsum(0.0006 * rng.standard_normal(n)))
        open_ = np.concatenate([[close[0]], close[:-1]])
        spread = np.abs(0.0004 * rng.standard_normal(n)) * close
        quote = (1 + k) * 1_000.0 * np.exp(0.5 * rng.standard_normal(n))
        event = T0_NS + np.arange(n, dtype=np.int64) * MINUTE_NS
        frame = pl.DataFrame(
            {
                "symbol": [symbol] * n,
                "event_ns": event,
                "open": [float(f"{v:.6f}") for v in open_],
                "high": [float(f"{v:.6f}") for v in np.maximum(open_, close) + spread],
                "low": [float(f"{v:.6f}") for v in np.minimum(open_, close) - spread],
                "close": [float(f"{v:.6f}") for v in close],
                "volume": [float(f"{v:.3f}") for v in quote / close],
                "quote_volume": [float(f"{v:.4f}") for v in quote],
                "taker_buy_quote_volume": [float(f"{v:.4f}") for v in quote * 0.4],
            }
        )
        if symbol == DEAD:  # the last day: the price stands still and nothing trades
            last_day = pl.col("event_ns") >= T0_NS + (DAYS - 1) * DAY_NS
            still = float(frame.filter(~last_day)["close"][-1])
            frame = frame.with_columns(
                *[
                    pl.when(last_day).then(still).otherwise(pl.col(c)).alias(c)
                    for c in ("open", "high", "low", "close")
                ],
                *[
                    pl.when(last_day).then(0.0).otherwise(pl.col(c)).alias(c)
                    for c in ("volume", "quote_volume", "taker_buy_quote_volume")
                ],
            )
        if symbol == GONE:
            frame = frame.filter(pl.col("event_ns") < T0_NS + (DAYS - 1) * DAY_NS)
        frames.append(frame)
    return pl.concat(frames).with_columns((pl.col("event_ns") + AVAILABLE_LAG_NS).alias("available_ns"))


def _write_d0(root: Path, minutes: pl.DataFrame) -> None:
    """The minutes as D0 stores them: one record per symbol and day, one part per day, values as strings."""
    for day in range(DAYS):
        lo, hi = T0_NS + day * DAY_NS, T0_NS + (day + 1) * DAY_NS
        records: list[store.Record] = []
        for symbol in SYMBOLS:
            part = minutes.filter((pl.col("symbol") == symbol) & pl.col("event_ns").is_between(lo, hi, closed="left"))
            rows = [
                [
                    e // 10**6,
                    repr(o),
                    repr(h),
                    repr(lw),
                    repr(c),
                    repr(v),
                    e // 10**6 + 59_999,
                    repr(q),
                    3,
                    "1",
                    repr(t),
                    "0",
                ]
                for e, o, h, lw, c, v, q, t in part.select(
                    "event_ns", "open", "high", "low", "close", "volume", "quote_volume", "taker_buy_quote_volume"
                ).iter_rows()
            ]
            if rows:
                payload = {"symbol": symbol, "interval": "1m", "columns": list(KLINE_COLUMNS), "rows": rows}
                records.append(store.Record(hi + 80 * 10**9, 1.0, False, None, payload))  # type: ignore[arg-type]
        store.write_part(root, FORWARD_SOURCE, "test", records, now_ns=hi + 80 * 10**9)


@pytest.fixture(scope="module")
def minutes() -> pl.DataFrame:
    return _minutes()


@pytest.fixture(scope="module")
def hours(minutes: pl.DataFrame, tmp_path_factory: pytest.TempPathFactory) -> pl.DataFrame:
    root = tmp_path_factory.mktemp("d0")
    _write_d0(root, minutes)
    reader = KlineStore(root)
    out = reader.hours(SYMBOLS, T0_NS, NOW_NS, now_ns=NOW_NS)
    assert (reader.dropped, reader.duplicates, reader.unreadable) == (0, 0, [])
    return out


def _grid(timeframe: str) -> tuple[PanelConfig, int, int]:
    config = PanelConfig(TIMEFRAME_NS[timeframe])
    return config, T0_NS, newest_bar(NOW_NS, config)


def _reference_frame(minutes: pl.DataFrame, timeframe: str) -> pl.DataFrame:
    config, first, last = _grid(timeframe)
    return assemble(decision_grid(first, last, config), SYMBOLS, minutes, config, mark_stale=True)


def _paper_frame(hours: pl.DataFrame, timeframe: str) -> pl.DataFrame:
    config, first, last = _grid(timeframe)
    return panel_from_klines(hours, SYMBOLS, config, first_bar_ns=first, last_bar_ns=last).frame


def _reference_weights(spec: StrategySpec, frame: pl.DataFrame) -> dict[str, float]:
    if spec.universe.selector == "pit_top_liquidity":
        frame = select_top_liquidity(frame, spec.universe.n)
    empty = pl.DataFrame(schema={"symbol": pl.String, "event_ns": pl.Int64, "rate": pl.Float64, "mark": pl.Float64})
    market, targets = prepare(spec, compile_spec(spec, frame), frame, empty, fidelity="L1", dead_bars=True)
    return {
        s: float(w) for s, w in zip(market.symbols, targets.weight[-1], strict=True) if math.isfinite(w) and w != 0.0
    }


def _spec(family: str, timeframe: str, sizing: str, *, vol_window: int, n: int = 4) -> StrategySpec:
    body = templates()[family].model_dump(mode="json")
    body["timeframe"] = timeframe
    body["universe"] = {"selector": "pit_top_liquidity", "n": n, "rebalance": "1d"}
    body["sizing"] = {**body["sizing"], "method": sizing, "vol_window": vol_window}
    # windows that fit 40 days at every timeframe, and an entry the newest row can meet (the template's +-1.5 is
    # rarely met at one given row): the comparison must be of weights, not of two empty answers
    fast, slow, z = {"1h": (24, 96, 48), "4h": (12, 48, 24), "1d": (5, 15, 10)}[timeframe]
    if family == "trend":
        body["features"]["fast"]["window"], body["features"]["slow"]["window"] = fast, slow
    else:
        body["features"]["z"]["window"] = z
        body["entry"]["long"]["args"][1], body["entry"]["short"]["args"][1] = -0.2, 0.2
    return StrategySpec.model_validate(body)


@pytest.mark.parametrize("timeframe", ["1h", "4h", "1d"])
def test_the_panel_built_from_hourly_klines_carries_the_backtests_feature_bars(
    minutes: pl.DataFrame, hours: pl.DataFrame, timeframe: str
) -> None:
    ref, got = _reference_frame(minutes, timeframe), _paper_frame(hours, timeframe)
    tf = TIMEFRAME_NS[timeframe]
    assert got["decision_ns"].to_list() == ref["decision_ns"].to_list()
    assert got["decision_ns"].max() == newest_bar(NOW_NS, PanelConfig(tf)) + tf + MINUTE_NS  # bar end + 1 min
    for column in ("symbol", "bar_start_ns", "bar_stale", "member", "open", "high", "low", "close"):
        assert got[column].to_list() == ref[column].to_list(), column  # bit for bit
    for column in ("volume", "quote_volume", "taker_buy_quote_volume"):
        assert got[column].to_list() == pytest.approx(ref[column].to_list(), rel=1e-12, nan_ok=True), column
    newest = got.filter(pl.col("decision_ns") == got["decision_ns"].max())
    by = {str(r["symbol"]): r for r in newest.iter_rows(named=True)}
    assert by[GONE]["bar_stale"] is True and by["AAAUSDT"]["bar_stale"] is False
    assert by[DEAD]["quote_volume"] == 0.0 and by[DEAD]["bar_stale"] is False


CASES = [
    ("mean_reversion", "1h", "equal", 48),
    ("mean_reversion", "1h", "equal_capped", 48),
    ("mean_reversion", "1h", "vol_target", 96),
    ("mean_reversion", "1h", "portfolio_vol_target", 96),
    ("trend", "1h", "vol_target", 168),
    ("trend", "4h", "equal", 24),
    ("trend", "4h", "portfolio_vol_target", 42),
    ("mean_reversion", "4h", "vol_target", 12),
    ("trend", "1d", "equal_capped", 20),
    ("trend", "1d", "vol_target", 20),
    ("mean_reversion", "1d", "equal", 20),
]


@pytest.mark.parametrize(("family", "timeframe", "sizing", "vol_window"), CASES)
def test_papers_newest_target_weights_are_the_backtests(
    minutes: pl.DataFrame, hours: pl.DataFrame, family: str, timeframe: str, sizing: str, vol_window: int
) -> None:
    spec = _spec(family, timeframe, sizing, vol_window=vol_window)
    expected = _reference_weights(spec, _reference_frame(minutes, timeframe))
    got = target_weights(spec, _paper_frame(hours, timeframe), _grid(timeframe)[0])
    assert sorted(got) == sorted(expected)
    assert got == pytest.approx(expected, rel=1e-9)
    assert DEAD not in got  # ADR-087: a bar that traded nothing carries no target


def test_the_cases_are_not_all_empty(minutes: pl.DataFrame) -> None:
    """The comparison above means nothing if no case holds anything: most must."""
    held = 0
    for family, timeframe, sizing, vol_window in CASES:
        spec = _spec(family, timeframe, sizing, vol_window=vol_window)
        held += bool(_reference_weights(spec, _reference_frame(minutes, timeframe)))
    assert held >= len(CASES) - 2


def test_a_dead_symbol_is_held_by_the_same_spec_one_day_earlier(minutes: pl.DataFrame) -> None:
    """The dead-bar assertion above is not vacuous: without the dead day the symbol can carry a target."""
    live = minutes.filter(pl.col("event_ns") < T0_NS + (DAYS - 1) * DAY_NS)
    config = PanelConfig(HOUR_NS)
    last = T0_NS + (DAYS - 1) * DAY_NS - HOUR_NS
    seen = False
    for sizing in ("equal", "equal_capped"):
        spec = _spec("mean_reversion", "1h", sizing, vol_window=48, n=6)
        for back in range(48):  # some hour of the two days before it died
            frame = assemble(
                decision_grid(T0_NS, last - back * HOUR_NS, config), SYMBOLS, live, config, mark_stale=True
            )
            seen = seen or DEAD in _reference_weights(spec, frame)
            if seen:
                break
    assert seen


def test_the_top_m_universe_is_the_previous_months_top_by_quote_volume(hours: pl.DataFrame) -> None:
    """ADR-081 addendum 1: a top-30 cell's strategy trades its month's top-M (here M = 2 of 6), ranked as the
    validator's panel ranks (`rank_volumes`, `top_m_by_month`); the panel's first month is warm-up only."""
    frame = _paper_frame(hours, "1d")
    months = sorted(set(pl.from_epoch(frame["decision_ns"], time_unit="ns").dt.strftime("%Y-%m").to_list()))
    assert len(months) == 2
    out = apply_top_m(frame, None, 2)
    month = pl.from_epoch(pl.col("decision_ns"), time_unit="ns").dt.strftime("%Y-%m")
    first = out.filter(month == months[0])
    second = out.filter(month == months[1])
    assert not first["member"].any()
    assert sorted(set(second.filter(pl.col("member"))["symbol"].to_list())) == ["EEEUSDT", "FFFUSDT"]  # the largest
    untouched = out.drop("member").equals(frame.drop("member"))
    assert untouched and out.height == frame.height


def test_the_top_m_universe_counts_only_the_members_at_the_months_start(hours: pl.DataFrame) -> None:
    """With the catalog's spans (the tick's path): a symbol that is no member when the month starts is passed by,
    however much it traded, and the next one takes its place."""
    frame = _paper_frame(hours, "1d")
    months = sorted(set(pl.from_epoch(frame["decision_ns"], time_unit="ns").dt.strftime("%Y-%m").to_list()))
    month = pl.from_epoch(pl.col("decision_ns"), time_unit="ns").dt.strftime("%Y-%m")
    symbols = sorted(set(frame["symbol"].to_list()))
    start = int(frame.filter(month == months[1])["decision_ns"].min())  # pyright: ignore[reportArgumentType]
    rows = [(s, 0, None) for s in symbols if s != "FFFUSDT"] + [("FFFUSDT", start + 5 * 24 * 3_600 * 10**9, None)]
    spans = pl.DataFrame(
        {"symbol": [r[0] for r in rows], "from_ns": [r[1] for r in rows], "to_ns": [r[2] for r in rows]},
        schema={"symbol": pl.String, "from_ns": pl.Int64, "to_ns": pl.Int64},
    )
    out = apply_top_m(frame, spans, 2)
    chosen = sorted(set(out.filter((month == months[1]) & pl.col("member"))["symbol"].to_list()))
    everyone = sorted(set(apply_top_m(frame, None, 2).filter((month == months[1]) & pl.col("member"))["symbol"]))
    assert everyone == ["EEEUSDT", "FFFUSDT"]
    assert len(chosen) == 2 and "EEEUSDT" in chosen and "FFFUSDT" not in chosen
