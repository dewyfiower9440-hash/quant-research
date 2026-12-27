"""Phase 2 steps 6-7: reference cases (hand-computed, both engines) and the engine cross-check.

Design v2.1 §13 Phase 2 done-criteria: reference cases 100 %, engines agree."""

import math
from dataclasses import replace

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from quant_research.backtest.costs import CostModel
from quant_research.backtest.engines import EngineUnsupported, run_event, run_vector
from quant_research.backtest.market import Market, Targets

NAN = math.nan
C0 = 10_000.0
FEE, HALF = 0.0005, 0.0003
R = FEE + HALF  # trade cost rate without impact (no volume data -> impact not modelled)
COST = CostModel(fee=FEE, half_spread=HALF)


def market(
    prices: list[list[float]],
    *,
    tradable: list[list[bool]] | None = None,
    low: list[list[float]] | None = None,
    high: list[list[float]] | None = None,
    mark_low: list[list[float]] | None = None,
    atr: float = NAN,
    events: dict[tuple[int, int], list[tuple[float, float]]] | None = None,
) -> Market:
    p = np.array(prices, dtype=np.float64)
    shape = p.shape
    ev = events or {}
    fund = np.zeros(shape)
    for (t, i), items in ev.items():
        fund[t, i] = sum(rate * mark / p[t, i] for rate, mark in items)
    return Market(
        decisions=np.arange(shape[0], dtype=np.int64),
        symbols=[f"S{i}" for i in range(shape[1])],
        price=p,
        tradable=np.ones(shape, dtype=bool) if tradable is None else np.array(tradable),
        high=p * 1.001 if high is None else np.array(high, dtype=np.float64),
        low=p * 0.999 if low is None else np.array(low, dtype=np.float64),
        mark_high=p * 1.001,
        mark_low=p * 0.999 if mark_low is None else np.array(mark_low, dtype=np.float64),
        atr=np.full(shape, atr),
        funding=fund,
        funding_events=ev,
        sigma_daily=np.full(shape, NAN),
        adv=np.full(shape, NAN),
        funding_known=bool(ev),
    )


def targets(weights: list[list[float]]) -> Targets:
    w = np.array(weights, dtype=np.float64)
    return Targets(weight=w, desire=np.sign(w).astype(np.int8))


def both(m: Market, t: Targets, cost: CostModel = COST, fidelity: str = "L1") -> tuple[np.ndarray, np.ndarray]:
    fid = "L1" if fidelity == "L1" else "L0"
    ev = run_event(m, t, cost, capital=C0, fidelity=fid, n_universe=1)
    vec = run_vector(m, t, cost, capital=C0, fidelity=fid, n_universe=1, stateless=True)
    assert not vec.liquidation_unmodelled and ev.liquidations == 0
    return ev.equity, vec.equity


def test_reference_long_with_fees_spread_and_rebalancing() -> None:
    prices = [[100.0], [110.0], [99.0], [99.0]]
    m, t = market(prices), targets([[1.0], [1.0], [1.0], [1.0]])
    # hand computation (quantity view)
    q0 = C0 / 100.0
    cash = -q0 * 100.0 - R * q0 * 100.0 + C0  # buy 100 units: -8 cash
    e1 = cash + q0 * 110.0
    q1 = e1 / 110.0
    cash += -(q1 - q0) * 110.0 - R * abs(q1 - q0) * 110.0
    e2 = cash + q1 * 99.0
    q2 = e2 / 99.0
    cash += -(q2 - q1) * 99.0 - R * abs(q2 - q1) * 99.0
    e3 = cash + q2 * 99.0
    final = cash + q2 * 99.0 - R * q2 * 99.0  # closed at the last decision
    expected = [C0, e1, e2, final]
    assert e1 == pytest.approx(10_992.0) and e3 == pytest.approx(e2 - R * abs(q2 - q1) * 99.0)
    ev, vec = both(m, t)
    assert ev.tolist() == pytest.approx(expected, rel=1e-12)
    assert vec.tolist() == pytest.approx(expected, rel=1e-12)


def test_reference_funding_longs_pay_and_shorts_receive_at_settlement() -> None:
    events = {(0, 0): [(0.001, 100.0)]}  # one settlement in interval 0 at mark 100
    for side in (1.0, -1.0):
        m, t = market([[100.0], [100.0]], events=events), targets([[side], [side]])
        q = side * C0 / 100.0
        flow = -q * 100.0 * 0.001  # long pays 10, short receives 10
        cost_in, cost_out = R * C0, R * abs(q) * 100.0
        expected_final = C0 - cost_in + flow - cost_out
        ev, vec = both(m, t)
        assert ev[-1] == pytest.approx(expected_final, rel=1e-12)
        assert vec[-1] == pytest.approx(expected_final, rel=1e-12)
        assert (ev[-1] < C0 - cost_in - cost_out) == (side > 0)


def test_reference_funding_two_settlements_in_one_interval_are_both_paid() -> None:
    """v2.4 step 5 (design v2.3 section 4): a symbol whose funding interval changed (8 h -> 4 h) settles twice
    inside one bar; each settlement pays its own rate on its own mark."""
    events = {(0, 0): [(0.001, 100.0), (0.0005, 102.0)]}
    m, t = market([[100.0], [100.0]], events=events), targets([[1.0], [1.0]])
    q = C0 / 100.0
    flow = -q * 100.0 * 0.001 - q * 102.0 * 0.0005  # hand calculation: 10 + 5.1 paid by the long
    expected_final = C0 - R * C0 + flow - R * q * 100.0
    ev, vec = both(m, t)
    assert ev[-1] == pytest.approx(expected_final, rel=1e-12)
    assert vec[-1] == pytest.approx(expected_final, rel=1e-12)
    assert run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1).funding == pytest.approx(flow, rel=1e-12)


def test_reference_no_orders_on_missing_data_the_position_is_held() -> None:
    m = market([[100.0], [120.0], [120.0]], tradable=[[True], [False], [True]])
    t = targets([[1.0], [0.0], [0.0]])  # the exit signal at t=1 cannot be executed: data missing
    ev, vec = both(m, t)
    q = C0 / 100.0
    e1 = C0 - R * C0 + q * 20.0  # held through t=1 instead of exiting at 120
    final = e1 - R * q * 120.0  # exit at t=2
    assert ev.tolist() == pytest.approx([C0, e1, final], rel=1e-12)
    assert vec.tolist() == pytest.approx([C0, e1, final], rel=1e-12)
    worst = run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1).gap_loss
    assert worst.tolist() == pytest.approx([0.0, q * 120.0 * 0.002, 0.0])  # held 100 units at 120, range 0.2%


def test_reference_l0_has_no_costs_or_funding() -> None:
    m = market([[100.0], [110.0]], events={(0, 0): [(0.01, 100.0)]})
    ev, vec = both(m, targets([[1.0], [1.0]]), fidelity="L0")
    assert ev.tolist() == pytest.approx([C0, C0 * 1.1]) and vec.tolist() == pytest.approx([C0, C0 * 1.1])


def test_reference_time_stop_exits_and_blocks_reentry_until_the_signal_resets() -> None:
    prices = [[100.0]] * 7
    weights = [[1.0], [1.0], [1.0], [1.0], [0.0], [1.0], [1.0]]
    res = run_event(market(prices), targets(weights), COST, capital=C0, fidelity="L1", n_universe=1, time_stop_bars=2)
    assert res.stops == 1 and res.entries == 2  # exit at t=2 (held 2 bars), blocked at t=3, re-enter at t=5
    # entry (t0), rebalance to the target weight of the cost-reduced equity (t1), time-stop exit (t2),
    # re-entry (t5), final close (t6)
    assert res.trades == 5
    e1 = C0 - R * C0
    assert res.equity[1] == pytest.approx(e1) and res.equity[2] == pytest.approx(e1 - R * abs(e1 / 100 - 100) * 100)
    with pytest.raises(EngineUnsupported):
        run_vector(market(prices), targets(weights), COST, capital=C0, fidelity="L1", n_universe=1, stateless=False)


def test_reference_atr_stop_fills_at_the_stop_price() -> None:
    m = market([[100.0], [100.0], [100.0]], low=[[96.0], [99.0], [99.0]], atr=2.0)
    res = run_event(m, targets([[1.0], [1.0], [1.0]]), COST, capital=C0, fidelity="L1", n_universe=1, stop_loss_atr=1.5)
    q = C0 / 100.0
    after_stop = C0 - R * C0 + q * (97.0 - 100.0) - R * q * 97.0  # stop = 100 - 1.5 * 2 = 97
    assert res.stops == 1
    assert res.equity[1] == pytest.approx(after_stop, rel=1e-12)  # blocked at t=1 (same desire): stays flat
    no_atr = run_event(
        market([[100.0], [100.0]]),
        targets([[1.0], [1.0]]),
        COST,
        capital=C0,
        fidelity="L1",
        n_universe=1,
        stop_loss_atr=1.5,
    )
    assert no_atr.entries == 0 and no_atr.equity[-1] == C0  # cannot place the stop: no position


def test_reference_liquidation_on_the_interval_mark_low() -> None:
    cost = CostModel(fee=FEE, half_spread=HALF, maintenance_margin=0.01, liquidation_fee=0.005)
    m = market([[100.0], [60.0], [60.0]], mark_low=[[50.0], [59.0], [59.0]])
    res = run_event(m, targets([[2.0], [2.0], [2.0]]), cost, capital=C0, fidelity="L1", n_universe=1)
    q = 2.0 * C0 / 100.0
    liq = 100.0 * (1 - (1 / 2.0 - 0.01))  # 51
    after = C0 - R * 2 * C0 + q * (liq - 100.0) - 0.005 * q * liq
    assert res.liquidations == 1 and res.equity[1] == pytest.approx(after, rel=1e-12)
    vec = run_vector(m, targets([[2.0], [2.0], [2.0]]), cost, capital=C0, fidelity="L1", n_universe=1, stateless=True)
    assert vec.liquidation_unmodelled  # the vector engine says so instead of guessing


@st.composite
def scenarios(draw: st.DrawFn) -> tuple[Market, Targets]:
    t_len = draw(st.integers(2, 40))
    n = draw(st.integers(1, 4))
    steps = draw(st.lists(st.lists(st.floats(-0.1, 0.1), min_size=n, max_size=n), min_size=t_len, max_size=t_len))
    prices = [[100.0 * (1 + 0.0) for _ in range(n)]]
    for row in steps[1:]:
        prices.append([p * (1 + r) for p, r in zip(prices[-1], row, strict=True)])
    weights = draw(st.lists(st.lists(st.floats(-0.5, 0.5), min_size=n, max_size=n), min_size=t_len, max_size=t_len))
    weights = [[0.0 if abs(w) < 0.05 else w for w in row] for row in weights]
    tradable = draw(st.lists(st.lists(st.booleans(), min_size=n, max_size=n), min_size=t_len, max_size=t_len))
    events: dict[tuple[int, int], list[tuple[float, float]]] = {}
    for t in range(t_len - 1):
        for i in range(n):
            if draw(st.booleans()):
                events[(t, i)] = [(draw(st.floats(-0.003, 0.003)), prices[t][i] * draw(st.floats(0.98, 1.02)))]
    m = market(prices, tradable=tradable, events=events)
    return m, Targets(weight=np.array(weights), desire=np.sign(np.array(weights)).astype(np.int8))


@settings(max_examples=300, deadline=None)
@given(scenarios())
def test_engines_agree_on_every_stateless_scenario(case: tuple[Market, Targets]) -> None:
    m, t = case
    ev = run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1)
    vec = run_vector(m, t, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True)
    assert ev.liquidations == 0 and not vec.liquidation_unmodelled  # |w| <= 0.5: no liquidation possible
    np.testing.assert_allclose(ev.equity, vec.equity, rtol=1e-9, atol=1e-9)
    assert ev.costs == pytest.approx(vec.costs, rel=1e-9, abs=1e-9)
    assert ev.funding == pytest.approx(vec.funding, rel=1e-9, abs=1e-9)
    np.testing.assert_allclose(ev.gap_loss, vec.gap_loss, rtol=1e-9, atol=1e-9)


def test_reference_rebalance_every_k_bars_holds_the_drifted_position_in_between() -> None:
    """v2.2 B5 (D5): with rebalance_bars = 2 orders go out on bars 0 and 2 only; bar 1 holds what bar 0 bought
    (no drift-back trade) and its target change is ignored."""
    prices = [[100.0], [110.0], [99.0], [99.0]]
    m, t = market(prices), targets([[1.0], [0.5], [1.0], [1.0]])
    q0 = C0 / 100.0
    cash = C0 - q0 * 100.0 - R * q0 * 100.0
    e1 = cash + q0 * 110.0  # bar 1: no trade, the target 0.5 is ignored
    e2 = cash + q0 * 99.0
    q2 = e2 / 99.0  # bar 2: rebalance to weight 1
    cash += -(q2 - q0) * 99.0 - R * abs(q2 - q0) * 99.0
    final = cash + q2 * 99.0 - R * q2 * 99.0
    for engine in ("event", "vector"):
        if engine == "event":
            res = run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1, rebalance_bars=2)
        else:
            res = run_vector(m, t, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True, rebalance_bars=2)
        assert res.equity.tolist() == pytest.approx([C0, e1, e2, final], rel=1e-12)
        assert res.trades == 3  # buy, rebalance, close


def test_reference_a_same_side_resize_below_the_band_is_skipped() -> None:
    """v2.2 B5: min_trade_weight 0.2: the drift from 1.0 after +10 % is tiny next to the band, so bar 1 does not
    trade; a flip or an exit always trades."""
    prices = [[100.0], [110.0], [99.0], [99.0]]
    m, t = market(prices), targets([[1.0], [0.9], [-1.0], [-1.0]])  # the last bar closes everything
    for engine in ("event", "vector"):
        if engine == "event":
            res = run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1, min_trade_weight=0.2)
        else:
            res = run_vector(m, t, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True, min_trade_weight=0.2)
        assert res.trades == 3  # buy, (no resize at 0.9), flip to short, close
        q0 = C0 / 100.0
        assert res.equity[1] == pytest.approx(C0 - R * q0 * 100.0 + q0 * 10.0, rel=1e-12)


@settings(max_examples=300, deadline=None)
@given(scenarios(), st.integers(1, 5), st.sampled_from([0.0, 0.05, 0.2]))
def test_engines_agree_with_a_rebalance_schedule_and_a_no_trade_band(
    case: tuple[Market, Targets], every: int, band: float
) -> None:
    m, t = case
    ev = run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1, rebalance_bars=every, min_trade_weight=band)
    vec = run_vector(
        m, t, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True, rebalance_bars=every, min_trade_weight=band
    )
    np.testing.assert_allclose(ev.equity, vec.equity, rtol=1e-9, atol=1e-9)
    assert ev.costs == pytest.approx(vec.costs, rel=1e-9, abs=1e-9)
    assert ev.trades == vec.trades


def test_invalid_rebalance_settings_are_refused() -> None:
    m, t = market([[100.0], [101.0]]), targets([[1.0], [1.0]])
    with pytest.raises(ValueError, match="rebalance"):
        run_vector(m, t, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True, rebalance_bars=0)
    with pytest.raises(ValueError, match="band"):
        run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1, min_trade_weight=-0.1)


def test_a_time_stop_fires_between_rebalances_even_when_the_signal_has_changed() -> None:
    """B5 review 2: the time stop required desire == side; with k > 1 a signal that turned off on a
    non-rebalance bar skipped the stop and the position was held until the next rebalance."""
    prices = [[100.0]] * 7
    m = market(prices)
    w = [[1.0], [1.0], [0.0], [0.0], [0.0], [0.0], [0.0]]  # the signal turns off at bar 2
    res = run_event(m, targets(w), COST, capital=C0, fidelity="L1", n_universe=1, time_stop_bars=2, rebalance_bars=4)
    assert res.stops == 1 and res.position_bars == 2  # stopped at bar 2, not held to the bar-4 rebalance
    unchanged = run_event(
        m, targets([[1.0]] * 7), COST, capital=C0, fidelity="L1", n_universe=1, time_stop_bars=2, rebalance_bars=1
    )
    assert unchanged.stops >= 1 and unchanged.position_bars == 2  # k = 1 behaves as before


def test_the_rebalance_phase_is_anchored_to_absolute_time_not_to_the_first_row() -> None:
    """B5 review 3: `t % k` tied the schedule to the first row (warm-up included), so selection, confirmation,
    holdout slices and paper rebalanced on different bars. The phase is now (decision // bar) % k."""
    prices = [[100.0 + t] for t in range(8)]
    base = market(prices)
    shifted = replace(base, decisions=base.decisions + 1)  # the same bars, the panel starts one bar later
    w = targets([[1.0], [0.5], [1.0], [0.5], [1.0], [0.5], [1.0], [0.5]])
    a = run_vector(base, w, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True, rebalance_bars=2)
    b = run_vector(shifted, w, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True, rebalance_bars=2)
    assert a.trades != b.trades or not np.allclose(a.equity, b.equity)  # rows 0, 2, .. vs 1, 3, .. rebalance
    ev = run_event(shifted, w, COST, capital=C0, fidelity="L1", n_universe=1, rebalance_bars=2)
    np.testing.assert_allclose(ev.equity, b.equity, rtol=1e-12)  # both engines use the same anchor


# --- D4-1 (ADR-077): calibrated half spreads and impact k on the market ------------------------------------------


def test_a_calibrated_half_spread_per_bar_replaces_the_prior_in_both_engines() -> None:
    """Buy C0 at bar 0 (half spread 1 bp), sell it at bar 1 (7 bp); the fee stays the prior."""
    m = replace(market([[100.0], [100.0]]), half_spread=np.array([[0.0001], [0.0007]]))
    t = targets([[1.0], [0.0]])
    q0 = C0 / 100.0
    buy = (FEE + 0.0001) * q0 * 100.0
    sell = (FEE + 0.0007) * q0 * 100.0
    ev = run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1)
    vec = run_vector(m, t, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True)
    assert ev.costs == pytest.approx(buy + sell, rel=1e-12) and vec.costs == pytest.approx(buy + sell, rel=1e-12)
    np.testing.assert_allclose(ev.equity, vec.equity, rtol=1e-12)


def test_a_missing_calibrated_value_falls_back_to_the_prior_and_impact_k_scales_the_impact() -> None:
    prices = [[100.0], [100.0]]
    plain = market(prices)
    nan_spread = replace(plain, half_spread=np.array([[NAN], [NAN]]))
    t = targets([[1.0], [0.0]])
    a = run_event(plain, t, COST, capital=C0, fidelity="L1", n_universe=1)
    b = run_event(nan_spread, t, COST, capital=C0, fidelity="L1", n_universe=1)
    assert b.costs == a.costs  # NaN = no estimate: exactly the prior
    with_volume = replace(plain, sigma_daily=np.full((2, 1), 0.04), adv=np.full((2, 1), 1e8))
    k1 = run_event(with_volume, t, COST, capital=C0, fidelity="L1", n_universe=1)
    k2 = run_event(replace(with_volume, impact_k=np.array([2.0])), t, COST, capital=C0, fidelity="L1", n_universe=1)
    impact_k1 = COST.impact_y * 1.0 * 0.04 * math.sqrt(C0 / 1e8)
    assert k2.costs - k1.costs == pytest.approx(2 * impact_k1 * C0, rel=1e-6)  # buy and sell, k 2 vs k 1


def test_the_prior_floor_keeps_a_calibrated_spread_below_the_prior_at_the_prior() -> None:
    m = replace(market([[100.0], [100.0]]), half_spread=np.array([[0.0001], [0.0001]]))
    t = targets([[1.0], [0.0]])
    floored = run_event(m, t, replace(COST, prior_floor=True), capital=C0, fidelity="L1", n_universe=1)
    plain = run_event(market([[100.0], [100.0]]), t, COST, capital=C0, fidelity="L1", n_universe=1)
    assert floored.costs == pytest.approx(plain.costs, rel=1e-12)


# --- ADR-087 (btfix): a dead bar closes the position (forced exit) in both engines ---------------------------------


def _with_dead(m: Market, dead: list[list[bool]]) -> Market:
    return replace(m, dead=np.array(dead, dtype=np.bool_))


def test_a_held_name_is_closed_on_its_dead_bar_at_the_carried_price_for_the_prior_cost_in_both_engines() -> None:
    """Decisions 1 and 2: bar 2 traded nothing. The position is closed there although the bar is not tradable, at
    the carried price, for stress x (fee + the PRIOR half spread): the calibrated 100 bp spread and the impact are
    not charged (a dead bar has no quote and no volume)."""
    wide = FEE + 0.01
    base = market([[100.0], [100.0], [100.0], [100.0]], tradable=[[True], [True], [False], [False]])
    m = _with_dead(replace(base, half_spread=np.full((4, 1), 0.01)), [[False], [False], [True], [True]])
    t = targets([[1.0], [1.0], [0.0], [0.0]])
    q0 = C0 / 100.0
    cash = C0 - q0 * 100.0 - wide * q0 * 100.0
    e1 = cash + q0 * 100.0
    q1 = e1 / 100.0
    cash += -(q1 - q0) * 100.0 - wide * abs(q1 - q0) * 100.0
    e2 = cash + q1 * 100.0
    final = cash + q1 * 100.0 - R * q1 * 100.0  # the forced exit at bar 2
    expected = [C0, e1, e2, final]
    ev = run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1)
    vec = run_vector(m, t, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True)
    assert ev.equity.tolist() == pytest.approx(expected, rel=1e-12)
    assert vec.equity.tolist() == pytest.approx(expected, rel=1e-12)
    assert (ev.forced_exits, vec.forced_exits) == (1, 1)
    assert (ev.position_bars, vec.position_bars) == (2, 2)  # nothing is held over the dead bars
    assert ev.gap_loss.tolist() == [0.0] * 4 and vec.gap_loss.tolist() == [0.0] * 4


def test_without_a_dead_matrix_an_untradable_bar_still_holds_the_position() -> None:
    """Synthetic markets carry no `dead` matrix: the engines behave exactly as before (the position is held)."""
    m = market([[100.0], [100.0], [100.0], [100.0]], tradable=[[True], [True], [False], [False]])
    assert m.dead is None
    t = targets([[1.0], [1.0], [0.0], [0.0]])
    ev = run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1)
    vec = run_vector(m, t, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True)
    assert (ev.forced_exits, vec.forced_exits) == (0, 0)
    assert (ev.position_bars, vec.position_bars) == (3, 3)


def test_a_forced_exit_ignores_the_rebalance_schedule_and_a_target_that_still_wants_the_name() -> None:
    """Bar 1 is between rebalances (k = 2) and the target still holds the name on a bar marked tradable: the
    position goes anyway and does not come back while the bars stay dead."""
    m = _with_dead(market([[100.0], [100.0], [100.0], [100.0]]), [[False], [True], [True], [False]])
    t = targets([[1.0], [1.0], [1.0], [1.0]])
    for k in (1, 2):
        ev = run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1, rebalance_bars=k)
        vec = run_vector(m, t, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True, rebalance_bars=k)
        assert (ev.forced_exits, vec.forced_exits) == (1, 1)
        assert (ev.position_bars, vec.position_bars) == (1, 1)
        np.testing.assert_allclose(ev.equity, vec.equity, rtol=1e-12)
        assert ev.equity[2] == pytest.approx(C0 - 2 * R * C0, rel=1e-9)  # in at bar 0, out at bar 1


def test_a_forced_exit_costs_nothing_at_l0() -> None:
    m = _with_dead(market([[100.0], [100.0], [100.0]]), [[False], [True], [False]])
    t = targets([[1.0], [1.0], [0.0]])
    ev = run_event(m, t, COST, capital=C0, fidelity="L0", n_universe=1)
    vec = run_vector(m, t, COST, capital=C0, fidelity="L0", n_universe=1, stateless=True)
    assert ev.equity.tolist() == [C0, C0, C0] and vec.equity.tolist() == [C0, C0, C0]
    assert (ev.forced_exits, vec.forced_exits) == (1, 1)


def test_the_forced_exit_takes_the_stress_factor() -> None:
    m = _with_dead(market([[100.0], [100.0], [100.0]]), [[False], [True], [False]])
    t = targets([[1.0], [0.0], [0.0]])
    ev = run_event(m, t, COST.stressed(3.0), capital=C0, fidelity="L1", n_universe=1)
    q = C0 / 100.0
    assert ev.costs == pytest.approx(3 * R * C0 + 3 * R * q * 100.0, rel=1e-12)


@st.composite
def dead_scenarios(draw: st.DrawFn) -> tuple[Market, Targets]:
    m, t = draw(scenarios())
    shape = m.price.shape
    dead = np.array(
        draw(
            st.lists(
                st.lists(st.booleans(), min_size=shape[1], max_size=shape[1]), min_size=shape[0], max_size=shape[0]
            )
        )
    )
    return replace(m, dead=dead, tradable=m.tradable & ~dead), t


@settings(max_examples=300, deadline=None)
@given(dead_scenarios())
def test_engines_agree_on_every_stateless_scenario_with_dead_bars(case: tuple[Market, Targets]) -> None:
    m, t = case
    ev = run_event(m, t, COST, capital=C0, fidelity="L1", n_universe=1)
    vec = run_vector(m, t, COST, capital=C0, fidelity="L1", n_universe=1, stateless=True)
    assert ev.liquidations == 0 and not vec.liquidation_unmodelled
    np.testing.assert_allclose(ev.equity, vec.equity, rtol=1e-9, atol=1e-9)
    assert ev.costs == pytest.approx(vec.costs, rel=1e-9, abs=1e-9)
    assert ev.forced_exits == vec.forced_exits
    assert (ev.entries, ev.trades) == (vec.entries, vec.trades)  # a re-entry after a forced exit is one entry in both
    assert ev.position_bars == vec.position_bars
    np.testing.assert_allclose(ev.gap_loss, vec.gap_loss, rtol=1e-9, atol=1e-9)
