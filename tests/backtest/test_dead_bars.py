"""ADR-087 (btfix): dead bars, zero-volatility names and the real-panel switch in `prepare`.

A dead bar is a bar that traded nothing (quote volume 0): on a real panel it is not tradable and carries no target.
A name without a positive, finite volatility estimate gets no weight under any sizing (all panels)."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.market import Market, Targets, prepare
from quant_research.backtest.panel import PanelConfig, select_top_liquidity
from quant_research.strategy.compile import compile_spec
from quant_research.strategy.space import SPACES_V5, build_point, signal_grid
from quant_research.strategy.spec import StrategySpec

D = 86_400 * 10**9
T0 = 1_767_225_600 * 10**9  # 2026-01-01
CONFIG = PanelConfig(D)
DAYS, NAMES, DEAD_FROM, FROZEN_FROM = 150, 24, 90, 60
DEAD, FROZEN = "S01", "S02"


def _decision(day: int) -> int:
    return T0 + (day + 1) * D + CONFIG.decision_delay_ns


def _frame(*, null_volume: tuple[str, int] | None = None) -> pl.DataFrame:
    """Daily bars in the cached panel's form. S01 stops trading at DEAD_FROM (zero volume, fixed price); S02's price
    is fixed from FROZEN_FROM but it keeps trading (volume > 0): no volatility, not dead."""
    rows: list[dict[str, object]] = []
    for i in range(NAMES):
        symbol = f"S{i:02d}"
        price = 100.0 + i
        for day in range(DAYS):
            dead = symbol == DEAD and day >= DEAD_FROM
            frozen = symbol == FROZEN and day >= FROZEN_FROM
            if not dead and not frozen:
                price *= 1.0 + 0.01 * (((day * (i + 3)) % 7) - 3) / 3.0 + 0.0005 * i
            volume: float | None = 0.0 if dead else 1e6 * (NAMES - i)
            if null_volume == (symbol, day):
                volume = None
            rows.append(
                {
                    "decision_ns": _decision(day),
                    "symbol": symbol,
                    "bar_start_ns": T0 + day * D,
                    "open": price,
                    "high": price * 1.01,
                    "low": price * 0.99,
                    "close": price,
                    "quote_volume": volume,
                    "exec_open": price,
                    "exec_high": price * 1.01,
                    "exec_low": price * 0.99,
                    "mark_exec_high": price * 1.01,
                    "mark_exec_low": price * 0.99,
                    "exec_minutes": 1440,
                    "complete": True,
                    "member": True,
                }
            )
    return pl.DataFrame(rows, schema_overrides={"quote_volume": pl.Float64})


def _spec(method: str) -> StrategySpec:
    space = SPACES_V5["low_vol@1d/v5"]
    spec = build_point(space, signal_grid(space, sizing="equal_capped")[0])
    return spec.model_copy(update={"sizing": spec.sizing.model_copy(update={"method": method})})


def _prepare(method: str, frame: pl.DataFrame, *, dead_bars: bool) -> tuple[Market, Targets]:
    spec = _spec(method)
    if spec.universe.selector == "pit_top_liquidity":
        frame = select_top_liquidity(frame, spec.universe.n)
    return prepare(spec, compile_spec(spec, frame), frame, pl.DataFrame(), fidelity="L1", dead_bars=dead_bars)


def _col(market: Market, symbol: str) -> int:
    return market.symbols.index(symbol)


def test_without_the_switch_a_zero_volume_bar_stays_tradable_and_the_market_has_no_dead_matrix() -> None:
    """The rule before ADR-087, which a synthetic market keeps: nothing reads the volume."""
    market, targets = _prepare("equal_capped", _frame(), dead_bars=False)
    i = _col(market, DEAD)
    assert market.dead is None
    assert market.tradable[DEAD_FROM:, i].all()
    assert np.count_nonzero(targets.weight[DEAD_FROM : DEAD_FROM + 20, i]) > 0  # held although it trades nothing


def test_with_the_switch_a_dead_bar_is_not_tradable_and_carries_no_target() -> None:
    old_market, old = _prepare("equal_capped", _frame(), dead_bars=False)
    market, targets = _prepare("equal_capped", _frame(), dead_bars=True)
    i = _col(market, DEAD)
    assert market.dead is not None
    expected = np.zeros(market.price.shape, dtype=np.bool_)
    expected[DEAD_FROM:, i] = True
    assert (market.dead == expected).all()  # exactly S01's zero-volume bars
    assert not market.tradable[DEAD_FROM:, i].any()
    assert market.tradable[:DEAD_FROM, i].all()
    assert not targets.weight[DEAD_FROM:, i].any() and not targets.desire[DEAD_FROM:, i].any()
    others = [k for k in range(len(market.symbols)) if k != i]
    assert np.array_equal(targets.weight[:, others], old.weight[:, others])  # nobody else's target moves
    assert np.array_equal(targets.weight[:DEAD_FROM, i], old.weight[:DEAD_FROM, i])
    assert np.array_equal(market.price, old_market.price, equal_nan=True)  # the carried price is what it was


def test_a_bar_without_a_volume_is_not_a_dead_bar() -> None:
    """ADR-087 addendum 1: dead = the bar exists and traded nothing. A missing value is a gap, not a delisting."""
    market, _ = _prepare("equal_capped", _frame(null_volume=("S05", 100)), dead_bars=True)
    assert market.dead is not None
    assert not market.dead[100, _col(market, "S05")]
    assert market.tradable[100, _col(market, "S05")]


def test_portfolio_sizing_shares_the_target_among_the_names_that_are_not_dead() -> None:
    old_market, old = _prepare("portfolio_vol_target", _frame(), dead_bars=False)
    market, targets = _prepare("portfolio_vol_target", _frame(), dead_bars=True)
    i = _col(market, DEAD)
    assert np.count_nonzero(old.weight[DEAD_FROM : DEAD_FROM + 20, i]) > 0  # precondition: it was held
    assert not targets.weight[DEAD_FROM:, i].any()
    assert np.array_equal(targets.weight[:DEAD_FROM], old.weight[:DEAD_FROM])
    assert old_market.dead is None


@pytest.mark.parametrize("method", ["vol_target", "equal", "equal_capped"])
def test_a_name_without_a_positive_volatility_estimate_gets_no_weight_under_any_sizing(method: str) -> None:
    """Decision 3, on every panel (no switch): `vol_target` gave such a name the per-name maximum (target / 0),
    `equal` and `equal_capped` held it."""
    market, targets = _prepare(method, _frame(), dead_bars=False)
    i = _col(market, FROZEN)
    zero = market.sigma_daily == 0.0
    assert (
        zero[:, i].any()
        and not zero[:, [k for k in range(len(market.symbols)) if k not in (i, _col(market, DEAD))]].any()
    )
    usable = np.isfinite(market.sigma_daily) & (market.sigma_daily > 0)
    assert not targets.weight[~usable].any()
    assert not targets.desire[~usable].any()
    assert np.count_nonzero(targets.weight[usable]) > 0  # the rest of the book is still there


def _stale_at(frame: pl.DataFrame, symbol: str, day: int, *, volume: float) -> pl.DataFrame:
    """The row carries the bar before its own (as `assemble` marks it), with that bar's volume."""
    hit = (pl.col("symbol") == symbol) & (pl.col("decision_ns") == _decision(day))
    return frame.with_columns(
        pl.when(hit).then(True).otherwise(False).alias("bar_stale"),
        pl.when(hit).then(pl.col("bar_start_ns") - D).otherwise(pl.col("bar_start_ns")).alias("bar_start_ns"),
        pl.when(hit).then(volume).otherwise(pl.col("quote_volume")).alias("quote_volume"),
    )


def test_a_stale_row_is_not_tradable_on_a_real_panel_and_never_a_dead_bar() -> None:
    """ADR-087 addenda 1 and 2: a carried bar is a data gap. No order goes out, the position is held, and a carried
    zero volume is not read as a delisting (no forced exit)."""
    market, _ = _prepare("equal_capped", _stale_at(_frame(), "S05", 100, volume=0.0), dead_bars=True)
    i = _col(market, "S05")
    assert market.dead is not None
    assert not market.dead[100, i]
    assert not market.tradable[100, i]
    assert market.tradable[99, i] and market.tradable[101, i]


def test_without_the_switch_the_stale_mark_changes_nothing() -> None:
    """A synthetic market keeps its rule: the mark is read only on a real panel."""
    plain_market, plain = _prepare("equal_capped", _frame(), dead_bars=False)
    market, targets = _prepare("equal_capped", _stale_at(_frame(), "S05", 100, volume=1e6), dead_bars=False)
    assert market.tradable[100, _col(market, "S05")]
    assert np.array_equal(market.tradable, plain_market.tradable)
    assert np.array_equal(targets.weight, plain.weight)
