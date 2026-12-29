"""The paper process's execution rules (tradepath2c), held to the backtest engines' own: the rebalance schedule is
the engines' function, the band and the equity are their expressions (`backtest/engines.py` `run_event`)."""

from __future__ import annotations

import numpy as np
import pytest

from quant_research.backtest.engines import rebalance_schedule
from quant_research.paper.rules import band_holds, on_schedule, strategy_equity

H = 3_600_000_000_000
M = 60_000_000_000
T0 = 1_782_864_000_000_000_000  # 2026-07-01 00:00 UTC


def _decisions(tf: int, n: int, start_bar: int = 0) -> np.ndarray:
    return np.asarray([T0 + (start_bar + i + 1) * tf + M for i in range(n)], dtype=np.int64)


@pytest.mark.parametrize("tf", [H, 4 * H, 24 * H])
@pytest.mark.parametrize("k", [1, 2, 6, 24])
def test_the_newest_decision_is_on_schedule_exactly_when_the_engines_say_so(tf: int, k: int) -> None:
    seen: set[bool] = set()
    for n in range(2, 60):
        decisions = _decisions(tf, n)
        want = bool(rebalance_schedule(decisions, k)[-1])
        assert on_schedule(decisions, k) is want
        seen.add(want)
    assert seen == ({True} if k == 1 else {True, False})  # both answers were met: the test is not empty


def test_the_schedule_does_not_depend_on_where_the_panel_starts() -> None:
    """Anchored to absolute time: the same decision gets the same answer from a longer and a shorter panel."""
    long = _decisions(H, 48)
    for cut in (0, 1, 7, 30):
        assert on_schedule(long[cut:], 6) is on_schedule(long, 6)


def test_a_panel_without_a_decision_is_never_on_schedule() -> None:
    assert on_schedule(np.asarray([], dtype=np.int64), 1) is False


def test_equity_without_fills_is_the_starting_capital() -> None:
    assert strategy_equity(1000.0, [], {}) == 1000.0


def test_equity_marks_the_open_position_and_pays_the_fees() -> None:
    fills = [(1, "A", 2.0, 100.0, 0.1)]  # bought 2 at 100, fee 0.1
    assert strategy_equity(1000.0, fills, {"A": 110.0}) == pytest.approx(1000.0 - 200.0 - 0.1 + 220.0)
    assert strategy_equity(1000.0, fills, {"A": 90.0}) == pytest.approx(1000.0 - 200.0 - 0.1 + 180.0)


def test_equity_of_a_closed_round_trip_needs_no_mark() -> None:
    fills = [(1, "A", 2.0, 100.0, 0.1), (2, "A", -2.0, 120.0, 0.12)]
    assert strategy_equity(1000.0, fills, {}) == pytest.approx(1000.0 + 40.0 - 0.22)


def test_equity_of_a_short_position() -> None:
    fills = [(1, "A", -3.0, 50.0, 0.0)]
    assert strategy_equity(1000.0, fills, {"A": 40.0}) == pytest.approx(1000.0 + 150.0 - 120.0)


def test_equity_is_unknown_when_a_held_symbol_has_no_mark() -> None:
    fills = [(1, "A", 2.0, 100.0, 0.0), (2, "B", 1.0, 10.0, 0.0)]
    assert strategy_equity(1000.0, fills, {"A": 100.0}) is None


@pytest.mark.parametrize(
    ("weight", "qty", "holds"),
    [
        (0.10, 10.0, True),  # the weight it holds already: no difference is inside any positive band
        (0.14, 10.0, True),  # same side, 0.04 inside the band 0.05
        (0.16, 10.0, False),  # same side, 0.06 outside
        (0.06, 10.0, True),  # shrinking inside the band
        (0.0, 10.0, False),  # an exit ignores the band
        (-0.10, 10.0, False),  # a flip ignores the band
        (0.02, 0.0, False),  # an entry ignores the band
        (-0.12, -10.0, True),  # short side, inside
        (-0.16, -10.0, False),  # short side, outside
    ],
)
def test_the_band_holds_only_a_same_side_change_smaller_than_it(weight: float, qty: float, holds: bool) -> None:
    # price 10, equity 1000: 10 units are a weight of 0.10
    assert band_holds(weight, qty, 10.0, 1000.0, 0.05) is holds
    # the engines' own condition (`run_event`): same side and abs(w - q * price / equity) >= band trades
    same_side = weight != 0 and qty != 0 and (weight > 0) == (qty > 0)
    assert holds is (same_side and not abs(weight - qty * 10.0 / 1000.0) >= 0.05)


def test_a_change_of_exactly_the_band_trades() -> None:
    """The engines trade at `>=` (values exact in binary: held 0.25, target 0.5, band 0.25)."""
    assert band_holds(0.5, 0.25, 1.0, 1.0, 0.25) is False
    assert band_holds(0.5, 0.25, 1.0, 1.0, 0.26) is True


def test_a_band_of_zero_holds_nothing() -> None:
    assert band_holds(0.10, 10.0, 10.0, 1000.0, 0.0) is False


def test_no_band_on_an_equity_that_is_gone() -> None:
    assert band_holds(0.10, 10.0, 10.0, 0.0, 0.05) is False
