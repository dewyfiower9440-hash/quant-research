"""perf1: `prepare` keeps its outputs bit for bit. The pivot, the carry-forward loop and the settlement loop it had
before the speed-up live here as the reference; every array is compared with `array_equal` (NaN in the same places),
never with a tolerance."""

import math
from collections.abc import Callable
from typing import cast

import numpy as np
import polars as pl
import pytest

from quant_research.backtest import market as market_module
from quant_research.backtest.market import Fidelity, Market, prepare
from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlement_prices, settlements
from quant_research.strategy.compile import compile_spec
from quant_research.strategy.spec import StrategySpec
from quant_research.strategy.templates import templates

M = 60 * 10**9
H = 60 * M
T0 = 1_767_225_600 * 10**9  # 2026-01-01
DAYS = 8
SYMS = ["AAA", "BBB", "CCC", "DDD"]
MatrixFn = Callable[[pl.DataFrame, str, list[int], list[str]], np.ndarray]
_matrix = cast(MatrixFn, vars(market_module)["_matrix"])  # the module's own helper, compared with the reference


def _minutes(symbol: str, k: int) -> pl.DataFrame:
    n = DAYS * 1_440
    i = np.arange(n)
    price = 100.0 * (1 + 0.02 * np.sin(i / (300 + 50 * k)) + 0.00001 * (k - 1) * i)
    return pl.DataFrame(
        {
            "symbol": [symbol] * n,
            "event_ns": T0 + i * M,
            "open": price,
            "high": price * 1.001,
            "low": price * 0.999,
            "close": price * (1 + 0.0002 * np.cos(i)),
            "volume": np.full(n, 10.0),
            "quote_volume": np.full(n, 1_000.0 * (k + 1)),
            "available_ns": T0 + i * M + 2 * M,
        }
    )


def _funding(offset_ns: int = 0) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": [s for s in SYMS for _ in range(DAYS * 3)],
            "event_ns": [T0 + j * 8 * H + offset_ns for _ in SYMS for j in range(DAYS * 3)],
            "last_funding_rate": [0.0001 * (k + 1) * (1 + j % 5) for k, _ in enumerate(SYMS) for j in range(DAYS * 3)],
        }
    ).with_columns((pl.col("event_ns") + M).alias("available_ns"))


@pytest.fixture(scope="module")
def panel() -> Panel:
    minutes = pl.concat([_minutes(s, k) for k, s in enumerate(SYMS)])
    cfg = PanelConfig(H)
    decisions = decision_grid(T0, T0 + (DAYS * 24 - 2) * H, cfg)
    funding = _funding()
    mark = minutes.select("symbol", "event_ns", "open", "high", "low", "close", "available_ns")
    members = pl.DataFrame(
        {"symbol": SYMS, "from_ns": [T0] * len(SYMS), "to_ns": [None] * len(SYMS)},
        schema_overrides={"to_ns": pl.Int64},
    )
    frame = assemble(decisions, SYMS, minutes, cfg, mark=mark, funding=funding, members=members)
    return Panel(frame, settlement_prices(funding, mark, None, minutes), [("lake/x.parquet", 1)], cfg)


def _spec(method: str = "vol_target") -> StrategySpec:
    body = templates()["trend"].model_dump(mode="json")
    body["universe"] = {"selector": "fixed", "n": len(SYMS), "rebalance": "1d", "symbols": SYMS}
    body["sizing"] = {**body["sizing"], "method": method, "vol_window": 24}
    return StrategySpec.model_validate(body)


# ---- the implementation before perf1, kept as the reference


def ref_matrix(frame: pl.DataFrame, column: str, decisions: list[int], symbols: list[str]) -> np.ndarray:
    wide = (
        frame.select("decision_ns", "symbol", pl.col(column).cast(pl.Float64))
        .pivot(on="symbol", index="decision_ns", values=column)
        .sort("decision_ns")
    )
    for s in symbols:
        if s not in wide.columns:
            wide = wide.with_columns(pl.lit(None, dtype=pl.Float64).alias(s))
    out = wide.select(symbols).to_numpy().astype(np.float64)
    assert out.shape[0] == len(decisions)
    return out


def ref_carry(raw_price: np.ndarray) -> np.ndarray:
    price = raw_price.copy()
    for i in range(price.shape[1]):
        last = math.nan
        for t in range(price.shape[0]):
            if np.isnan(price[t, i]):
                price[t, i] = last
            else:
                last = price[t, i]
    return price


def ref_funding(
    funding_events: pl.DataFrame, decisions: list[int], symbols: list[str], price: np.ndarray, latency_ns: int
) -> tuple[np.ndarray, dict[tuple[int, int], list[tuple[float, float]]], int, int, dict[str, int]]:
    fund = np.zeros(price.shape)
    events: dict[tuple[int, int], list[tuple[float, float]]] = {}
    funding_input = funding_applied = 0
    funding_sources: dict[str, int] = {}
    starts = np.array(decisions, dtype=np.int64) + latency_ns
    col = {s: i for i, s in enumerate(symbols)}
    sourced = "price_source" in funding_events.columns
    source_col = pl.col("price_source") if sourced else pl.lit(None, dtype=pl.String).alias("price_source")
    for sym, event_ns, rate, mark, source in funding_events.select(
        "symbol", "event_ns", "rate", "mark", source_col
    ).iter_rows():
        if sym not in col:
            continue
        t = int(np.searchsorted(starts, int(event_ns), side="right")) - 1
        if t < 0 or t >= len(decisions) - 1:
            continue
        funding_input += 1
        if rate is None or mark is None:
            continue
        funding_applied += 1
        if source is not None:
            funding_sources[str(source)] = funding_sources.get(str(source), 0) + 1
        i = col[sym]
        events.setdefault((t, i), []).append((float(rate), float(mark)))
        if not np.isnan(price[t, i]):
            fund[t, i] += float(rate) * float(mark) / price[t, i]
    return fund, events, funding_input, funding_applied, funding_sources


def _same(a: np.ndarray, b: np.ndarray) -> bool:
    """Same values AND the same memory layout: numpy sums a column-major array in another order than a row-major
    one, so equal values in another layout moved the last digits of every SR downstream (perf1, found on the trial
    rows)."""
    layout = (a.flags.c_contiguous, a.flags.f_contiguous) == (b.flags.c_contiguous, b.flags.f_contiguous)
    return a.shape == b.shape and a.dtype == b.dtype and layout and bool(np.array_equal(a, b, equal_nan=True))


def check_against_reference(
    spec: StrategySpec, frame: pl.DataFrame, funding: pl.DataFrame, fidelity: Fidelity, latency_ns: int = 0
) -> Market:
    market, _ = prepare(
        spec, compile_spec(spec, frame), frame, funding, fidelity=fidelity, config_latency_ns=latency_ns
    )
    ordered = frame.sort(["decision_ns", "symbol"])
    symbols = sorted(set(frame["symbol"].to_list()))
    decisions = sorted(set(frame["decision_ns"].to_list()))
    assert market.symbols == symbols and market.decisions.tolist() == decisions
    raw = ref_matrix(ordered, "close" if fidelity == "L0" else "exec_open", decisions, symbols)
    price = ref_carry(raw)
    assert _same(market.price, price)
    complete = ref_matrix(ordered.with_columns(pl.col("complete").cast(pl.Float64)), "complete", decisions, symbols)
    assert _same(market.tradable, ~np.isnan(raw) & ((complete == 1.0) if fidelity == "L1" else True))
    for name, column in (
        ("high", "exec_high"),
        ("low", "exec_low"),
        ("mark_high", "mark_exec_high"),
        ("mark_low", "mark_exec_low"),
    ):
        assert _same(getattr(market, name), ref_matrix(ordered, column, decisions, symbols)), name
    if fidelity == "L1" and funding.height > 0:
        fund, events, n_in, n_applied, sources = ref_funding(funding, decisions, symbols, price, latency_ns)
    else:
        fund, events, n_in, n_applied, sources = np.zeros(price.shape), {}, 0, 0, {}
    assert _same(market.funding, fund)
    assert market.funding_events == events
    assert list(market.funding_events) == list(events)  # the same insertion order too
    assert (market.funding_input, market.funding_applied) == (n_in, n_applied)
    assert market.funding_sources == sources and list(market.funding_sources) == list(sources)
    return market


def _holes(frame: pl.DataFrame) -> pl.DataFrame:
    """Missing fill prices at the start, in the middle and at the end of a symbol's rows, and one whole column."""
    decisions = sorted(set(frame["decision_ns"].to_list()))
    first, mid, last = set(decisions[:5]), set(decisions[40:47]), set(decisions[-3:])
    gone = (
        (pl.col("symbol") == "AAA") & pl.col("decision_ns").is_in(first)
        | (pl.col("symbol") == "BBB") & pl.col("decision_ns").is_in(mid)
        | (pl.col("symbol") == "CCC") & pl.col("decision_ns").is_in(last)
        | (pl.col("symbol") == "DDD")
    )
    return frame.with_columns(
        pl.when(gone).then(None).otherwise(pl.col(c)).alias(c) for c in ("exec_open", "exec_high", "close")
    )


@pytest.mark.parametrize("fidelity", ["L0", "L1"])
@pytest.mark.parametrize("method", ["vol_target", "equal_capped", "portfolio_vol_target"])
def test_prepare_on_a_full_grid_equals_the_reference(panel: Panel, fidelity: Fidelity, method: str) -> None:
    market = check_against_reference(_spec(method), panel.frame, panel.funding, fidelity)
    if fidelity == "L1":
        assert market.funding_applied > 0 and market.funding_sources  # precondition: settlements are paid here


@pytest.mark.parametrize("fidelity", ["L0", "L1"])
def test_prepare_with_missing_prices_equals_the_reference(panel: Panel, fidelity: Fidelity) -> None:
    frame = _holes(panel.frame)
    market = check_against_reference(_spec(), frame, panel.funding, fidelity)
    i = market.symbols.index("AAA")
    assert np.isnan(market.price[:5, i]).all() and not np.isnan(market.price[5:, i]).any()  # a leading gap stays NaN
    assert np.isnan(market.price[:, market.symbols.index("DDD")]).all()


def test_prepare_on_a_grid_with_missing_rows_equals_the_reference(panel: Panel) -> None:
    decisions = sorted(set(panel.frame["decision_ns"].to_list()))
    frame = panel.frame.filter(
        ~((pl.col("symbol") == "BBB") & pl.col("decision_ns").is_in(set(decisions[10:20])))
        & ~((pl.col("symbol") == "AAA") & (pl.col("decision_ns") == decisions[-1]))
    )
    assert frame.height < len(decisions) * len(SYMS)  # precondition: not a full grid
    check_against_reference(_spec(), frame, panel.funding, "L1")


def test_prepare_on_an_unsorted_frame_equals_the_reference(panel: Panel) -> None:
    check_against_reference(_spec(), panel.frame.sample(fraction=1.0, shuffle=True, seed=3), panel.funding, "L1")


def _events(panel: Panel) -> pl.DataFrame:
    """Settlements off the minute, two in one interval, unpaid ones, another symbol, outside the simulated span."""
    base = panel.funding
    decisions = sorted(set(panel.frame["decision_ns"].to_list()))
    extra = pl.DataFrame(
        {
            "symbol": ["AAA", "AAA", "BBB", "BBB", "ZZZ", "CCC", "CCC", "AAA", "BBB"],
            "event_ns": [
                decisions[30] + 123_000_000,  # milliseconds past the bar
                decisions[30] + 20 * M,  # a second one in the same interval
                decisions[31] + 5 * M,  # no rate
                decisions[32] + 5 * M,  # no mark
                decisions[33],  # a symbol the panel does not hold
                decisions[0] - M,  # before the first interval
                decisions[-1] + M,  # after the last interval
                decisions[-1],  # exactly the last decision: no interval follows it
                decisions[34] - 1,  # one nanosecond before a boundary
            ],
            "rate": [0.0003, -0.0002, None, 0.0001, 0.0001, 0.0001, 0.0001, 0.0001, 0.00025],
            "mark": [101.0, 99.5, 100.0, None, 100.0, 100.0, 100.0, 100.0, 100.25],
        }
    )
    if "price_source" in base.columns:
        extra = extra.with_columns(pl.lit("index").alias("price_source"))
    return pl.concat([base.select(extra.columns), extra], how="vertical_relaxed")


@pytest.mark.parametrize("latency_ns", [0, 90 * 10**9])
def test_prepare_with_awkward_settlements_equals_the_reference(panel: Panel, latency_ns: int) -> None:
    events = _events(panel)
    market = check_against_reference(_spec(), _holes(panel.frame), events, "L1", latency_ns)
    assert market.funding_input > market.funding_applied > 0  # precondition: unpaid settlements are in the input
    assert any(len(v) >= 2 for v in market.funding_events.values())  # precondition: several in one interval
    assert set(market.funding_sources) == {"mark", "index"}


def test_prepare_with_unsourced_settlements_equals_the_reference(panel: Panel) -> None:
    """The synthetic markets' settlements carry no price source."""
    funding = _funding(offset_ns=7 * 10**6)
    minutes = pl.concat([_minutes(s, k) for k, s in enumerate(SYMS)])
    mark = minutes.select("symbol", "event_ns", "open", "high", "low", "close", "available_ns")
    plain = settlements(funding, mark)
    assert "price_source" not in plain.columns  # precondition
    market = check_against_reference(_spec(), panel.frame, plain, "L1")
    assert market.funding_sources == {}


def test_prepare_without_settlements_equals_the_reference(panel: Panel) -> None:
    market = check_against_reference(_spec(), panel.frame, panel.funding.clear(), "L1")
    assert not market.funding_known and market.funding_input == 0


def _random_frame(seed: int, *, full: bool) -> tuple[pl.DataFrame, list[int], list[str]]:
    rng = np.random.default_rng(seed)
    symbols = [f"S{i:02d}" for i in range(int(rng.integers(1, 7)))]
    decisions = [int(d) for d in np.sort(rng.choice(10_000, size=int(rng.integers(1, 40)), replace=False))]
    rows = [(d, s) for d in decisions for s in symbols]
    values: list[float | None] = [
        None if rng.random() < 0.1 else (math.nan if rng.random() < 0.1 else float(rng.normal())) for _ in rows
    ]
    frame = pl.DataFrame(
        {"decision_ns": [r[0] for r in rows], "symbol": [r[1] for r in rows], "x": values},
        schema={"decision_ns": pl.Int64, "symbol": pl.String, "x": pl.Float64},
    )
    if not full and frame.height > 2:
        keep = rng.random(frame.height) > 0.2
        keep[0] = True
        frame = frame.filter(pl.Series(keep))
        decisions = sorted(set(frame["decision_ns"].to_list()))
    return frame, decisions, symbols


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("full", [True, False])
def test_matrix_equals_the_pivot_reference(seed: int, full: bool) -> None:
    frame, decisions, symbols = _random_frame(seed, full=full)
    for ordered in (frame.sort(["decision_ns", "symbol"]), frame.sample(fraction=1.0, shuffle=True, seed=seed)):
        assert _same(_matrix(ordered, "x", decisions, symbols), ref_matrix(ordered, "x", decisions, symbols))


def test_matrix_gives_a_symbol_without_rows_a_nan_column() -> None:
    frame = pl.DataFrame({"decision_ns": [1, 2], "symbol": ["A", "A"], "x": [1.0, 2.0]})
    out = _matrix(frame, "x", [1, 2], ["A", "B"])
    assert _same(out, ref_matrix(frame, "x", [1, 2], ["A", "B"]))
    assert np.isnan(out[:, 1]).all()


def test_matrix_casts_a_boolean_column_like_the_reference() -> None:
    frame = pl.DataFrame({"decision_ns": [1, 1, 2, 2], "symbol": ["A", "B", "A", "B"], "x": [True, None, False, True]})
    floats = frame.with_columns(pl.col("x").cast(pl.Float64))
    assert _same(_matrix(floats, "x", [1, 2], ["A", "B"]), ref_matrix(floats, "x", [1, 2], ["A", "B"]))


def test_prepare_refuses_a_settlement_without_a_time(panel: Panel) -> None:
    """Review of perf1: the row loop stopped on a missing settlement time; one search over the whole column would
    turn the column into floats and move the other settlements by up to 256 ns instead."""
    decisions = sorted(set(panel.frame["decision_ns"].to_list()))
    extra = pl.DataFrame(
        {
            "symbol": ["AAA", "BBB"],
            "event_ns": [None, decisions[34] - 1],
            "rate": [0.0001, 0.0002],
            "mark": [100.0, 100.0],
        },
        schema_overrides={"event_ns": pl.Int64},
    )
    events = pl.concat([panel.funding.select(extra.columns), extra], how="vertical_relaxed")
    spec = _spec()
    with pytest.raises(ValueError, match="settlement without a time"):
        prepare(spec, compile_spec(spec, panel.frame), panel.frame, events, fidelity="L1")
    outside = extra.with_columns(pl.lit("ZZZ").alias("symbol"))  # a symbol the panel does not hold is never read
    check_against_reference(spec, panel.frame, pl.concat([panel.funding.select(extra.columns), outside]), "L1")
