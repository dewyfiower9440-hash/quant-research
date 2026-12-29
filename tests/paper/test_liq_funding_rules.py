"""tradepath3a (ADR-093): the paper process's liquidation and funding rules held to
`backtest.engines.run_event`. A replay that walks one symbol through `paper.rules` must liquidate, stop, enter and
hold exactly where the engine does; a held position's funding cash flow must be the engine's."""

from __future__ import annotations

import math

import numpy as np
import pytest

from quant_research.backtest.costs import CostModel
from quant_research.backtest.engines import rebalance_schedule, run_event
from quant_research.backtest.market import Market, Targets
from quant_research.paper.rules import (
    atr_stop_hit,
    funding_cash,
    liq_price,
    liquidated,
    liquidation_fee,
    stop_price,
    strategy_equity,
    time_stop_due,
    unblock,
)

NAN = math.nan
COST = CostModel()  # the paper rules use the default model's maintenance margin and liquidation fee


def _market(
    price: np.ndarray,
    low: np.ndarray,
    high: np.ndarray,
    mark_low: np.ndarray,
    mark_high: np.ndarray,
    atr: np.ndarray,
    events: dict[tuple[int, int], list[tuple[float, float]]] | None = None,
) -> Market:
    shape = price.shape
    return Market(
        decisions=np.arange(shape[0], dtype=np.int64),
        symbols=["S0"],
        price=price,
        tradable=np.ones(shape, dtype=bool),
        high=high,
        low=low,
        mark_high=mark_high,
        mark_low=mark_low,
        atr=atr,
        funding=np.zeros(shape),
        funding_events=events or {},
        sigma_daily=np.full(shape, NAN),
        adv=np.full(shape, NAN),
        funding_known=bool(events),
    )


def _replay(
    desire: np.ndarray, weight: np.ndarray, m: Market, *, n_universe: int, time_stop: int | None, atr_k: float | None
) -> tuple[int, int, int, int]:
    """(liquidations, stops, entries, position bars) by the paper rules, fills taken at the decision price."""
    schedule = rebalance_schedule(m.decisions, 1)
    side, entry_t, stop, liq, blocked = 0, -1, None, NAN, 0
    liqs = stops = entered = bars = 0
    for t in range(len(desire) - 1):
        d = int(desire[t])
        blocked = unblock(blocked, [d])
        if blocked and d == blocked:
            d = 0
        if time_stop_due(t, entry_t, 1, time_stop, desire=d, side=side, on_schedule=bool(schedule[t])):
            blocked, side, stop, liq = side, 0, None, NAN
            stops += 1
        else:
            a = float(m.atr[t, 0])
            if d != side and d != 0 and atr_k is not None and math.isnan(a):
                d = 0
            if d != side:
                side, entry_t = d, t
                stop = stop_price(float(m.price[t, 0]), d, atr_k, a) if d != 0 else None
                liq = liq_price(float(m.price[t, 0]), d, float(weight[t]), n_universe) if d != 0 else NAN
                entered += int(d != 0)
        if side == 0:
            continue
        bars += 1
        # the engine's order inside an interval: the liquidation first, and then no ATR stop on that bar
        if liquidated(side, liq, [float(m.mark_low[t, 0])], [float(m.mark_high[t, 0])]):
            blocked, side, stop, liq = side, 0, None, NAN
            liqs += 1
        elif atr_stop_hit(side, stop, [float(m.low[t, 0])], [float(m.high[t, 0])]):
            blocked, side, stop, liq = side, 0, None, NAN
            stops += 1
    return liqs, stops, entered, bars


def _random_case(seed: int, run: int) -> tuple[np.ndarray, np.ndarray, Market]:
    rng = np.random.default_rng(seed)
    n = 80
    price = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, n))).reshape(n, 1)
    low = price * (1.0 - np.abs(rng.normal(0.0, 0.02, (n, 1))))
    high = price * (1.0 + np.abs(rng.normal(0.0, 0.02, (n, 1))))
    # the mark's range is wider than the trade range now and then, and missing on some bars (no liquidation there)
    mark_low = price * (1.0 - np.abs(rng.normal(0.0, 0.035, (n, 1))))
    mark_high = price * (1.0 + np.abs(rng.normal(0.0, 0.035, (n, 1))))
    gone = rng.random((n, 1)) < 0.05
    mark_low[gone], mark_high[gone] = NAN, NAN
    atr = np.full((n, 1), 2.0)
    atr[rng.random((n, 1)) < 0.1] = NAN
    desire = np.repeat(rng.choice([-1, 0, 1], size=n // run + 1, p=[0.35, 0.2, 0.45]), run)[:n].astype(np.int8)
    weight = rng.choice([0.2, 0.5, 1.0], size=n) * desire
    return desire, weight, _market(price, low, high, mark_low, mark_high, atr)


CASES = [(None, None, 20), (3, None, 12), (None, 3.0, 20), (4, 4.0, 30), (None, None, 1)]


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("run", [4, 1])
@pytest.mark.parametrize(("time_stop", "atr_k", "n_universe"), CASES)
def test_the_rules_liquidate_stop_and_enter_where_the_event_engine_does(
    seed: int, run: int, time_stop: int | None, atr_k: float | None, n_universe: int
) -> None:
    desire, weight, m = _random_case(seed, run)
    res = run_event(
        m,
        Targets(weight=weight.reshape(-1, 1).astype(np.float64), desire=desire.reshape(-1, 1)),
        COST,
        capital=10_000.0,
        fidelity="L1",
        n_universe=n_universe,
        time_stop_bars=time_stop,
        stop_loss_atr=atr_k,
    )
    got = _replay(desire, weight, m, n_universe=n_universe, time_stop=time_stop, atr_k=atr_k)
    assert got == (res.liquidations, res.stops, res.entries, res.position_bars)


def test_the_comparison_meets_liquidations_and_stops() -> None:
    """The comparison above is not empty: its cases hold liquidations, both kinds of stop, and (with leverage 1
    at most) none at all."""
    seen = {case: [0, 0] for case in CASES}
    for case in CASES:
        time_stop, atr_k, n_universe = case
        for seed in range(40):
            for run in (4, 1):
                desire, weight, m = _random_case(seed, run)
                liqs, stops, _e, _b = _replay(
                    desire, weight, m, n_universe=n_universe, time_stop=time_stop, atr_k=atr_k
                )
                seen[case][0] += liqs
                seen[case][1] += stops
    assert all(seen[c][0] > 50 for c in CASES[:4])
    assert seen[CASES[1]][1] > 50 and seen[CASES[2]][1] > 50 and seen[CASES[3]][1] > 50
    assert seen[CASES[4]] == [0, 0]  # weight <= 1 of a universe of one: the mark never falls 99 %


def test_liq_price_is_the_engines_isolated_margin_price() -> None:
    # leverage = |weight| * n = 0.5 * 20 = 10: a long is liquidated 1 / 10 - 0.01 = 9 % below its entry
    assert liq_price(100.0, 1, 0.5, 20) == pytest.approx(91.0)
    assert liq_price(100.0, -1, -0.5, 20) == pytest.approx(109.0)
    assert liq_price(100.0, 1, 0.05, 20) == pytest.approx(100.0 * (1 - (1.0 - 0.01)))  # leverage 1
    assert liq_price(100.0, 1, 0.0, 20) < 0  # no weight: a price the mark cannot reach


@pytest.mark.parametrize(
    ("side", "liq", "lows", "highs", "want"),
    [
        (1, 91.0, [95.0, 91.0], [99.0, 96.0], True),  # touching counts
        (1, 91.0, [95.0, 91.01], [99.0, 96.0], False),
        (-1, 109.0, [95.0, 100.0], [108.9, 109.0], True),
        (-1, 109.0, [95.0, 100.0], [108.9, 108.99], False),
        (1, 91.0, [NAN, NAN], [NAN, NAN], False),  # no mark: no liquidation
        (1, NAN, [1.0], [2.0], False),  # no liquidation price: nothing to touch
        (0, 91.0, [1.0], [2.0], False),
        (1, 91.0, [], [], False),
    ],
)
def test_liquidated(side: int, liq: float, lows: list[float], highs: list[float], want: bool) -> None:
    assert liquidated(side, liq, lows, highs) is want


def test_liquidation_fee_is_the_cost_models_share_of_the_notional() -> None:
    assert liquidation_fee(-3.0, 91.0) == pytest.approx(0.005 * 3.0 * 91.0)


def test_funding_cash_is_the_engines_payment_on_the_quantity_held_at_the_settlement() -> None:
    fills = [
        (100, "A", 2.0, 50.0, 0.1),
        (200, "B", -1.0, 10.0, 0.1),
        (300, "A", 1.0, 52.0, 0.1),
        (500, "A", -3.0, 55.0, 0.1),
    ]
    # a long pays a positive rate, a short receives it; a fill AT the settlement's instant counts as held
    assert funding_cash(fills, "A", 250, price=51.0, rate=0.0001) == (2.0, pytest.approx(-2.0 * 51.0 * 0.0001))
    assert funding_cash(fills, "A", 300, price=51.0, rate=0.0001) == (3.0, pytest.approx(-3.0 * 51.0 * 0.0001))
    assert funding_cash(fills, "B", 250, price=10.0, rate=0.0002) == (-1.0, pytest.approx(1.0 * 10.0 * 0.0002))
    assert funding_cash(fills, "A", 250, price=51.0, rate=-0.0001)[1] == pytest.approx(2.0 * 51.0 * 0.0001)
    assert funding_cash(fills, "A", 50, price=51.0, rate=0.0001) == (0.0, 0.0)  # before the entry
    assert funding_cash(fills, "A", 500, price=51.0, rate=0.0001) == (0.0, 0.0)  # closed at that instant
    assert funding_cash(fills, "C", 250, price=1.0, rate=0.0001) == (0.0, 0.0)


def test_funding_cash_sums_to_the_event_engines_funding_for_a_held_position() -> None:
    n = 30
    price = np.linspace(100.0, 110.0, n).reshape(n, 1)
    events = {(3, 0): [(0.0001, 100.5)], (11, 0): [(-0.0003, 104.0), (0.0002, 104.1)], (19, 0): [(0.0005, 106.0)]}
    m = _market(price, price * 0.999, price * 1.001, price * 0.999, price * 1.001, np.full((n, 1), 2.0), events)
    desire = np.ones((n, 1), dtype=np.int8)
    # a band nothing gets out of: the quantity bought at the first decision is held to the end
    targets = Targets(weight=(desire * 0.5).astype(np.float64), desire=desire)
    res = run_event(m, targets, COST, capital=10_000.0, fidelity="L1", n_universe=1, min_trade_weight=0.99)
    q = 0.5 * 10_000.0 / 100.0
    fills = [(0, "S0", q, 100.0, 0.0)]
    total = 0.0
    for (t, _i), rows in events.items():
        for rate, mark in rows:
            held, amount = funding_cash(fills, "S0", t, price=mark, rate=rate)
            assert held == q
            total += amount
    assert res.entries == 1 and res.trades == 2 and total != 0.0
    assert total == pytest.approx(res.funding, rel=1e-12)


def test_strategy_equity_adds_the_funding_cash_flows() -> None:
    fills = [(1, "A", 2.0, 100.0, 0.1)]
    base = strategy_equity(1000.0, fills, {"A": 110.0})
    assert base is not None
    assert strategy_equity(1000.0, fills, {"A": 110.0}, funding=-1.25) == pytest.approx(base - 1.25)
    assert strategy_equity(1000.0, fills, {}, funding=3.0) is None  # a hole in the marks still sizes nothing
