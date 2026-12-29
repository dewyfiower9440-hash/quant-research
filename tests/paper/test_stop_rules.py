"""The paper process's stop rules (tradepath2d, ADR-092) held to `backtest.engines.run_event`: a replay that
walks one symbol through `paper.rules` (the block, the time stop, the ATR stop) must stop and enter exactly where
the engine does, on the same desires, prices and ranges."""

from __future__ import annotations

import math

import numpy as np
import pytest

from quant_research.backtest.costs import CostModel
from quant_research.backtest.engines import rebalance_schedule, run_event
from quant_research.backtest.market import Market, Targets
from quant_research.paper.rules import Entry, atr_stop_hit, entries, stop_price, time_stop_due, unblock

NAN = math.nan
COST = CostModel(fee=0.0005, half_spread=0.0003)


def _market(price: np.ndarray, low: np.ndarray, high: np.ndarray, atr: np.ndarray) -> Market:
    shape = price.shape
    return Market(
        decisions=np.arange(shape[0], dtype=np.int64),
        symbols=["S0"],
        price=price,
        tradable=np.ones(shape, dtype=bool),
        high=high,
        low=low,
        mark_high=price * 1.0001,  # the mark never reaches a liquidation price: the stops alone are compared
        mark_low=price * 0.9999,
        atr=atr,
        funding=np.zeros(shape),
        funding_events={},
        sigma_daily=np.full(shape, NAN),
        adv=np.full(shape, NAN),
        funding_known=False,
    )


def _replay(
    desire: np.ndarray, m: Market, *, time_stop: int | None, atr_k: float | None, every: int
) -> tuple[int, int, list[int]]:
    """(stops, entries, the side held after each decision) by the paper rules, fills taken at the decision price."""
    schedule = rebalance_schedule(m.decisions, every)
    side, entry_t, stop, blocked = 0, -1, None, 0
    stops = entered = 0
    path: list[int] = []
    for t in range(len(desire) - 1):
        d = int(desire[t])
        blocked = unblock(blocked, [d])
        if blocked and d == blocked:
            d = 0
        if time_stop_due(t, entry_t, 1, time_stop, desire=d, side=side, on_schedule=bool(schedule[t])):
            blocked, side, stop = side, 0, None
            stops += 1
        elif schedule[t]:
            a = float(m.atr[t, 0])
            if d != side and d != 0 and atr_k is not None and math.isnan(a):
                d = 0
            if d != side:
                side, entry_t = d, t
                stop = stop_price(float(m.price[t, 0]), d, atr_k, a) if d != 0 else None
                entered += int(d != 0)
        if side != 0 and atr_stop_hit(side, stop, [float(m.low[t, 0])], [float(m.high[t, 0])]):
            blocked, side, stop = side, 0, None
            stops += 1
        path.append(side)
    return stops, entered, path


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize(("time_stop", "atr_k", "every"), [(3, None, 1), (2, None, 4), (None, 1.5, 1), (4, 2.0, 2)])
def test_the_rules_stop_and_enter_where_the_event_engine_does(
    seed: int, time_stop: int | None, atr_k: float | None, every: int
) -> None:
    rng = np.random.default_rng(seed)
    n = 60
    price = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, n))).reshape(n, 1)
    low = price * (1.0 - np.abs(rng.normal(0.0, 0.02, (n, 1))))
    high = price * (1.0 + np.abs(rng.normal(0.0, 0.02, (n, 1))))
    atr = np.full((n, 1), 2.0)
    atr[rng.random((n, 1)) < 0.1] = NAN  # some decisions have no estimate: no new position there
    # desires that stay for a while, so positions get old enough for the time stop
    desire = (
        np.repeat(rng.choice([-1, 0, 1], size=n // 4 + 1, p=[0.35, 0.2, 0.45]), 4)[:n].astype(np.int8).reshape(n, 1)
    )
    m = _market(price, low, high, atr)
    res = run_event(
        m,
        Targets(weight=(desire * 0.5).astype(np.float64), desire=desire),
        COST,
        capital=10_000.0,
        fidelity="L1",
        n_universe=1,
        time_stop_bars=time_stop,
        stop_loss_atr=atr_k,
        rebalance_bars=every,
    )
    stops, entered, _path = _replay(desire[:, 0], m, time_stop=time_stop, atr_k=atr_k, every=every)
    assert res.liquidations == 0
    assert (stops, entered) == (res.stops, res.entries)


def test_the_replay_meets_stops_blocks_and_reentries() -> None:
    """The comparison above is not empty: over its cases both kinds of stop and a re-entry after a block occur."""
    n = 12
    price = np.full((n, 1), 100.0)
    desire = np.array([1, 1, 1, 1, 0, 1, 1, 1, 1, 1, 1, 1], dtype=np.int8)
    m = _market(price, price * 0.999, price * 1.001, np.full((n, 1), 2.0))
    stops, entered, path = _replay(desire, m, time_stop=2, atr_k=None, every=1)
    # entry t0, time stop t2 (held 2 bars), blocked at t3, lifted by the 0 at t4, re-entry t5, time stop t7, ...
    assert path[:8] == [1, 1, 0, 0, 0, 1, 1, 0] and stops >= 2 and entered >= 2


@pytest.mark.parametrize(
    ("blocked", "desires", "want"),
    [
        (1, [1, 1, 1], 1),  # the same desire keeps the block
        (1, [1, 0, 1], 0),  # a decision without the desire lifts it
        (1, [-1], 0),  # the other side lifts it
        (-1, [-1, -1], -1),
        (-1, [1], 0),
        (0, [1, -1, 0], 0),  # nothing blocked stays so
        (1, [], 1),  # no decision the engine acts on: unchanged
    ],
)
def test_unblock(blocked: int, desires: list[int], want: int) -> None:
    assert unblock(blocked, desires) == want


@pytest.mark.parametrize(
    ("held", "desire", "on_schedule", "want"),
    [
        (2, 1, True, False),  # one bar short
        (3, 1, True, True),  # the boundary: held exactly `time_stop_bars`
        (9, 1, True, True),
        (3, 0, True, False),  # a rebalance bar whose signal has gone: the ordinary exit, no stop
        (3, -1, True, False),  # ... or the ordinary flip
        (3, 0, False, True),  # between rebalance bars the stop acts whatever the signal says
        (3, -1, False, True),
    ],
)
def test_time_stop_due(held: int, desire: int, on_schedule: bool, want: bool) -> None:
    h = 3_600_000_000_000
    got = time_stop_due(1000 * h + held * h, 1000 * h, h, 3, desire=desire, side=1, on_schedule=on_schedule)
    assert got is want


def test_time_stop_needs_a_rule_and_a_position() -> None:
    assert not time_stop_due(10, 0, 1, None, desire=1, side=1, on_schedule=True)
    assert not time_stop_due(10, 0, 1, 3, desire=0, side=0, on_schedule=False)


def test_stop_price_is_entry_minus_side_times_k_atr() -> None:
    assert stop_price(100.0, 1, 1.5, 2.0) == 97.0
    assert stop_price(100.0, -1, 1.5, 2.0) == 103.0
    assert stop_price(100.0, 1, None, 2.0) is None
    assert stop_price(100.0, 1, 1.5, NAN) is None and stop_price(100.0, 1, 1.5, None) is None


@pytest.mark.parametrize(
    ("side", "lows", "highs", "want"),
    [
        (1, [97.01, 98.0], [120.0, 120.0], False),
        (1, [99.0, 97.0], [100.0, 100.0], True),  # touching the stop is a hit (`<=`)
        (-1, [1.0, 1.0], [96.99, 96.0], False),
        (-1, [1.0, 1.0], [96.0, 97.0], True),  # `>=`
        (1, [], [], False),
    ],
)
def test_atr_stop_hit(side: int, lows: list[float], highs: list[float], want: bool) -> None:
    assert atr_stop_hit(side, 97.0, lows, highs) is want


def test_atr_stop_without_a_price_is_never_hit() -> None:
    assert not atr_stop_hit(1, None, [0.0], [0.0]) and not atr_stop_hit(1, NAN, [0.0], [0.0])
    assert not atr_stop_hit(0, 97.0, [0.0], [1e9])


def test_entries_read_the_entry_from_the_fills() -> None:
    fills = [
        ("A", 2.0, 100.0, 10, "a1"),  # entry order a1 at decision 10, two fills
        ("A", 2.0, 102.0, 10, "a1"),
        ("A", 1.0, 110.0, 20, "a2"),  # a same-side rebalance: the entry stays
        ("B", -3.0, 50.0, 10, "b1"),
        ("B", 3.0, 49.0, 30, "b2"),  # closed: no entry
        ("C", 1.0, 10.0, 10, "c1"),
        ("C", -4.0, 12.0, 40, "c2"),  # flipped by c2: the entry is c2's decision and price
    ]
    assert entries(fills) == {"A": Entry(1, 10, 101.0), "C": Entry(-1, 40, 12.0)}


def test_entries_after_a_close_and_a_new_entry_take_the_new_one() -> None:
    fills = [("A", 2.0, 100.0, 10, "a1"), ("A", -2.0, 101.0, 20, "a2"), ("A", 1.0, 90.0, 30, "a3")]
    assert entries(fills) == {"A": Entry(1, 30, 90.0)}
    assert entries([]) == {}
