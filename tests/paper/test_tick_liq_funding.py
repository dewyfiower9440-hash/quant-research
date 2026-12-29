"""The paper tick under the event engine's liquidation and funding rules (tradepath3a, ADR-093): a liquidation
price for every position, a liquidation booked in the ledger when a mark minute reaches it, funding cash flows
booked once per settlement and counted in the strategy's equity."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import polars as pl
import pytest

from quant_research.paper.klines import MARK_SCHEMA, SETTLEMENT_SCHEMA
from quant_research.paper.ledger import PaperLedger
from quant_research.paper.rules import liq_price
from quant_research.paper.run import FUNDING_LATE_NS, MARK_LATE_NS

from .test_feed_run import T0, H, M
from .test_forced_exit import _Paper  # pyright: ignore[reportPrivateUsage]
from .test_tick_stops import _open, _paper, _positions, _spec  # pyright: ignore[reportPrivateUsage]

ENTER = T0 + 98 * H + 30 * M
ENTRY_DECISION = T0 + 98 * H + M
N_UNIVERSE = 3  # `_wide`: pit_top_liquidity n = 3


def _plain(tmp_path: Path) -> _Paper:
    """A strategy WITHOUT a stop rule that holds positions entered at the 98:01 decision."""
    return _paper(tmp_path, lambda s: _spec(s), ENTER)


def _marks(rows: list[tuple[str, int, float, float, float, int]]) -> pl.DataFrame:
    """(symbol, minute open, open, high, low, received)."""
    return pl.DataFrame(
        {
            "symbol": [r[0] for r in rows],
            "event_ns": [r[1] for r in rows],
            "open": [r[2] for r in rows],
            "high": [r[3] for r in rows],
            "low": [r[4] for r in rows],
            "recv_ns": [r[5] for r in rows],
        },
        schema=MARK_SCHEMA,
    )


def _settlements(rows: list[tuple[str, int, float, float | None, int]]) -> pl.DataFrame:
    """(symbol, funding time, rate, the record's mark price, received)."""
    return pl.DataFrame(
        {
            "symbol": [r[0] for r in rows],
            "event_ns": [r[1] for r in rows],
            "rate": [r[2] for r in rows],
            "mark_price": [r[3] for r in rows],
            "recv_ns": [r[4] for r in rows],
        },
        schema=SETTLEMENT_SCHEMA,
    )


def _touch(paper: _Paper, symbol: str, at_ns: int, recv_ns: int) -> tuple[float, float]:
    """One mark minute that reaches `symbol`'s liquidation price; (the price, the quantity held)."""
    state = paper.ledger.stop_states(paper.strategy.spec_hash)[symbol]
    liq = state.liq_price
    assert liq is not None and liq > 0
    low, high = (liq * 0.999, liq * 1.05) if state.side > 0 else (liq * 0.95, liq * 1.001)
    paper.feed.marks = _marks([(symbol, at_ns, liq, high, low, recv_ns)])
    return liq, _positions(paper)[symbol]


def _last_fill(paper: _Paper, symbol: str) -> tuple[float, float, float, int, int, str, int]:
    row = paper.ledger.conn.execute(
        "select f.qty, f.price, f.fee, f.liquidated, f.forced, o.side, o.reduce_only from fill f "
        "join order_ o using (client_id) where o.symbol = ? order by f.fill_id desc limit 1",
        (symbol,),
    ).fetchone()
    return (float(row[0]), float(row[1]), float(row[2]), int(row[3]), int(row[4]), str(row[5]), int(row[6]))


def test_every_position_gets_the_engines_liquidation_price_also_without_a_stop_rule(tmp_path: Path) -> None:
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    states = paper.ledger.stop_states(h)
    assert set(states) == set(held)
    # the entry ORDER's quantity (a fill can be partial): what the decision's weight was sized into
    ordered = {
        str(s): float(q)
        for s, q in paper.ledger.conn.execute("select symbol, qty from order_ where decision_ns = ?", (ENTRY_DECISION,))
    }
    assert set(ordered) == set(held)
    weights = {s: ordered[s] * x.entry_price / 10_000.0 for s, x in states.items() if x.entry_price is not None}
    for s, x in states.items():
        assert x.entry_price is not None and x.liq_price is not None and x.stop_price is None
        assert x.entry_decision_ns == ENTRY_DECISION and x.liq_evaluated_ns == ENTRY_DECISION - 1
        assert (x.liq_price < x.entry_price) == (x.side > 0)
        # the weight the order was sized on (equity = the starting capital) gives nearly the same price; the
        # state's own is computed from the decision row's target weight
        near = liq_price(x.entry_price, x.side, weights[s], N_UNIVERSE)
        assert x.liq_price == pytest.approx(near, abs=0.005 * x.entry_price)  # leverage 1: 1 % of the entry
    out = paper.run(ENTER + 30 * M)
    assert "liq_unplaced" not in out and "liquidations" not in out and "stop_unevaluated" not in out


def test_a_mark_minute_that_reaches_the_price_liquidates_in_the_ledger_and_blocks_the_side(tmp_path: Path) -> None:
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    symbol = sorted(held)[0]
    liq, qty = _touch(paper, symbol, ENTER + 22 * M, ENTER + 24 * M)

    out = paper.run(ENTER + 30 * M)  # no new decision: the liquidation is judged at every tick
    assert out["liquidations"] == {h: [symbol]}
    assert symbol not in _positions(paper) and set(_positions(paper)) == set(held) - {symbol}
    q, price, fee, liquidated, forced, side, reduce_only = _last_fill(paper, symbol)
    assert (q, price) == (pytest.approx(abs(qty)), pytest.approx(liq)) and (liquidated, forced, reduce_only) == (
        1,
        0,
        1,
    )
    assert fee == pytest.approx(0.005 * abs(qty) * liq) and side == ("sell" if qty > 0 else "buy")
    state = paper.ledger.stop_states(h)[symbol]
    assert (state.side, state.blocked, state.liq_price) == (0, 1 if qty > 0 else -1, None)
    assert symbol not in _open(paper)  # never a quote order
    again = paper.run(ENTER + 31 * M)
    assert "liquidations" not in again and paper.ledger.liquidations(h) == 1

    paper.ledger.close()
    paper.ledger = PaperLedger.open(tmp_path / "ledger.db", now_ns=lambda: paper.clock["t"])  # a new process
    nxt = paper.run(T0 + 99 * H + 3 * M)  # the next decision: the liquidated side is not entered again
    blocked = nxt.get("blocked")
    assert isinstance(blocked, dict) and symbol in blocked[h]
    orders = _open(paper)
    assert symbol not in orders or orders[symbol][0] != ("buy" if qty > 0 else "sell")
    assert paper.ledger.liquidations(h) == 1
    assert paper.ledger.verify_chain() == (True, "ok") and paper.ledger.reconcile() == []


def test_a_mark_minute_that_arrives_late_is_still_read_and_one_before_the_entry_is_not(tmp_path: Path) -> None:
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    symbol = sorted(_positions(paper))[0]
    _touch(paper, symbol, ENTRY_DECISION - M, ENTER + 21 * M)  # before the entry decision: not this position's
    assert "liquidations" not in paper.run(ENTER + 30 * M)
    _touch(paper, symbol, ENTER + 22 * M, ENTER + 50 * M)  # collected only at 50
    assert "liquidations" not in paper.run(ENTER + 40 * M)
    assert symbol in _positions(paper)
    assert paper.run(ENTER + 51 * M)["liquidations"] == {h: [symbol]}


def test_a_range_that_stays_inside_moves_the_cursor_and_no_marks_at_all_are_named(tmp_path: Path) -> None:
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = sorted(_positions(paper))
    symbol = held[0]
    state = paper.ledger.stop_states(h)[symbol]
    assert state.entry_price is not None
    px = state.entry_price
    paper.feed.marks = _marks([(symbol, ENTER + 22 * M, px, px * 1.001, px * 0.999, ENTER + 24 * M)])
    out = paper.run(ENTER + 30 * M)
    assert "liquidations" not in out and "liq_unevaluated" not in out
    assert paper.ledger.stop_states(h)[symbol].liq_evaluated_ns == ENTER + 22 * M
    assert _positions(paper)[symbol] != 0.0
    # past the time a mark minute must have come: every held position without one is named, none is liquidated
    late = paper.run(ENTRY_DECISION + MARK_LATE_NS + 23 * M)
    unevaluated = cast(dict[str, list[str]], late["liq_unevaluated"])
    assert set(unevaluated[h]) >= set(held) - {symbol}
    assert paper.ledger.liquidations(h) == 0


def test_a_settlement_is_booked_once_at_the_mark_open_of_its_minute_on_the_quantity_held(tmp_path: Path) -> None:
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    symbol, other = sorted(held)[0], sorted(held)[1]
    event = ENTER + 22 * M + 1_000_000  # a millisecond past the minute, as the exchange gives it
    paper.feed.funding = _settlements(
        [
            (symbol, event, 0.0002, 77.0, ENTER + 25 * M),
            (other, event, -0.0001, 55.0, ENTER + 25 * M),  # no mark minute: the record's own price
            (symbol, ENTRY_DECISION - 8 * H, 0.01, 77.0, ENTER + 25 * M),  # before the position: nothing held
            ("ZZZUSDT", event, 0.01, 1.0, ENTER + 25 * M),  # never traded
        ]
    )
    paper.feed.marks = _marks([(symbol, ENTER + 22 * M, 80.0, 80.5, 79.5, ENTER + 24 * M)])
    out = paper.run(ENTER + 30 * M)
    want = {symbol: -held[symbol] * 80.0 * 0.0002, other: -held[other] * 55.0 * -0.0001}
    funding = out["funding"]
    assert isinstance(funding, dict) and funding[h] == pytest.approx(want[symbol] + want[other])
    rows = paper.ledger.conn.execute(
        "select symbol, event_ns, rate, price, price_source, qty, amount from funding_payment order by symbol"
    ).fetchall()
    assert [(r[0], r[1], r[4]) for r in rows] == sorted([(symbol, event, "mark"), (other, event, "record")])
    for r in rows:
        assert r[5] == pytest.approx(held[r[0]]) and r[6] == pytest.approx(want[r[0]])
    assert paper.ledger.funding_total(h) == pytest.approx(want[symbol] + want[other])
    again = paper.run(ENTER + 31 * M)
    assert "funding" not in again and len(paper.ledger.funding_booked(h)) == 2
    assert paper.ledger.verify_chain() == (True, "ok")


def test_a_settlement_without_any_price_waits_and_is_booked_when_the_mark_minute_comes(tmp_path: Path) -> None:
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    symbol = sorted(_positions(paper))[0]
    event = ENTER + 22 * M
    paper.feed.funding = _settlements([(symbol, event, 0.0002, None, ENTER + 25 * M)])
    out = paper.run(ENTER + 30 * M)
    assert out["funding_unpriced"] == {h: [symbol]} and "funding" not in out
    assert paper.ledger.funding_booked(h) == set()
    paper.feed.marks = _marks([(symbol, event, 80.0, 80.5, 79.5, ENTER + 35 * M)])
    later = paper.run(ENTER + 36 * M)
    assert "funding_unpriced" not in later and paper.ledger.funding_booked(h) == {(symbol, event)}


def test_funding_counts_in_the_equity_the_next_decision_sizes_on(tmp_path: Path) -> None:
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    symbol = sorted(held)[0]
    # a payment larger than the whole capital: the strategy has nothing left to size on
    rate = (1 if held[symbol] > 0 else -1) * 20_000.0 / (abs(held[symbol]) * 80.0)
    paper.feed.funding = _settlements([(symbol, ENTER + 22 * M, rate, 80.0, ENTER + 25 * M)])
    out = paper.run(T0 + 99 * H + 3 * M)
    funding = out["funding"]
    assert isinstance(funding, dict) and funding[h] == pytest.approx(-20_000.0)
    assert out["equity_exhausted"] == [h]
    equity = out["equity"]
    assert isinstance(equity, dict) and equity[h] < -9_000.0


def test_a_held_symbol_without_a_settlement_record_for_too_long_is_named(tmp_path: Path) -> None:
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    assert "funding_missing" not in paper.run(ENTER + 30 * M)  # held for minutes: nothing is due yet
    out = paper.run(ENTRY_DECISION + FUNDING_LATE_NS + 2 * H + 3 * M)
    missing = cast(dict[str, list[str]], out["funding_missing"])
    held = _positions(paper)
    assert set(missing[h]) >= set(held) and held


# ------------------------------------------------- the composition against the engine, liquidations included


Counts = tuple[int, int, int, int]


def _walk(tmp_path: Path, seed: int, run: int, time_stop: int | None, atr_k: float | None) -> tuple[Counts, Counts]:
    """`stop_step` (the state, the liquidation price from the entry row's weight, the block) walked decision by
    decision beside `run_event`, with the liquidation applied between decisions as the tick applies it (the
    position gone, its side blocked, before the stop rules read that bar). Returns (liquidations, stops,
    entries, held intervals) of the walk and of the engine; `run` 1 draws a new desire at every decision."""
    import math

    import numpy as np

    from quant_research.backtest.costs import CostModel
    from quant_research.backtest.engines import run_event
    from quant_research.backtest.market import Targets
    from quant_research.paper.ledger import StopState
    from quant_research.paper.rules import Entry, liquidated
    from quant_research.paper.run import Decision, stop_step, stop_weights

    from .test_feed_run import _paper_setup  # pyright: ignore[reportPrivateUsage]
    from .test_liq_funding_rules import _market  # pyright: ignore[reportPrivateUsage]
    from .test_tick_stops import BASE  # pyright: ignore[reportPrivateUsage]

    _settings, ledger, _policy, strat, _cfg, _q, _clock = _paper_setup(tmp_path)
    ledger.close()
    s = _spec(strat, time_stop=time_stop, atr=atr_k)
    n_universe = s.spec.universe.n
    rng = np.random.default_rng(seed)
    n = 70
    price = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, n))).reshape(n, 1)
    low = price * (1.0 - np.abs(rng.normal(0.0, 0.02, (n, 1))))
    high = price * (1.0 + np.abs(rng.normal(0.0, 0.02, (n, 1))))
    mark_low = price * (1.0 - np.abs(rng.normal(0.0, 0.04, (n, 1))))
    mark_high = price * (1.0 + np.abs(rng.normal(0.0, 0.04, (n, 1))))
    gone = rng.random((n, 1)) < 0.05
    mark_low[gone], mark_high[gone] = math.nan, math.nan  # no mark on that interval: no liquidation there
    atr = np.full((n, 1), 2.0)
    atr[rng.random((n, 1)) < 0.1] = math.nan
    desire = (
        np.repeat(rng.choice([-1, 0, 1], size=n // run + 1, p=[0.35, 0.2, 0.45]), run)[:n].astype(np.int8).reshape(n, 1)
    )
    size = rng.choice([1.5, 3.0, 4.5], size=(n, 1))  # leverage 4.5 to 13.5 on a universe of three
    weight = (size * desire).astype(np.float64)
    m = _market(price, low, high, mark_low, mark_high, atr)
    res = run_event(
        m,
        Targets(weight=weight, desire=desire),
        CostModel(),
        capital=10_000.0,
        fidelity="L1",
        n_universe=n_universe,
        time_stop_bars=time_stop,
        stop_loss_atr=atr_k,
    )
    ns = [BASE + k * H for k in range(n)]
    frame = pl.DataFrame(
        {
            "symbol": ["A"] * n,
            "decision_ns": ns,
            "close": [float(v) for v in price[:, 0]],
            "low": [float(price[0, 0])] + [float(v) for v in low[:-1, 0]],
            "high": [float(price[0, 0])] + [float(v) for v in high[:-1, 0]],
            "bar_stale": [False] * n,
        }
    )

    def decide(t: int) -> Decision:
        d = int(desire[t, 0])
        return Decision(
            {"A": float(weight[t, 0])} if d else {},
            True,
            frozenset(),
            np.asarray(ns[: t + 1], dtype=np.int64),
            ("A",),
            desire[: t + 1],
            atr[: t + 1],
            None,
            weight[: t + 1],
        )

    states: dict[str, StopState] = {}
    held: dict[str, Entry] = {}
    liqs = stops = entered = position_bars = 0
    for t in range(n - 1):
        decision = decide(t)
        step = stop_step(s.spec, decision, frame.head(t + 1), states, held, decision_ns=ns[t], bar_ns=H, live_now={"A"})
        states = step.states
        stops += len(step.fired)
        side = held["A"].side if "A" in held else 0
        w = stop_weights(s.spec, decision, states).get("A", 0.0)
        want = 1 if w > 0 else (-1 if w < 0 else 0)
        if want != side:
            held = {"A": Entry(want, ns[t], float(price[t, 0]))} if want else {}
            entered += int(want != 0)
            # the tick after the fill sees the new position at the same decision and places its price
            again = stop_step(
                s.spec, decision, frame.head(t + 1), states, held, decision_ns=ns[t], bar_ns=H, live_now={"A"}
            )
            assert again.fired == {} and again.liq_unplaced == []
            states = again.states
        if want == 0:
            continue
        position_bars += 1
        state = states["A"]
        assert state.liq_price is not None and state.liq_evaluated_ns == held["A"].decision_ns - 1
        if liquidated(state.side, state.liq_price, [float(mark_low[t, 0])], [float(mark_high[t, 0])]):
            # what `liquidate_positions` writes: the position gone, its side blocked, the stop cursor untouched
            states = {"A": StopState(0, None, None, None, False, state.side, state.evaluated_ns)}
            held = {}
            liqs += 1
    final = Decision({}, False, frozenset(), np.asarray(ns, dtype=np.int64), ("A",), desire, atr, None, weight)
    end = stop_step(s.spec, final, frame, states, held, decision_ns=ns[-1], bar_ns=H, live_now={"A"})
    stops += sum(1 for kind in end.fired.values() if kind == "atr")
    return (liqs, stops, entered, position_bars), (res.liquidations, res.stops, res.entries, res.position_bars)


WALKS = [(None, None), (3, None), (None, 3.0), (4, 4.0)]


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("run", [4, 1])
@pytest.mark.parametrize(("time_stop", "atr_k"), WALKS)
def test_stop_step_places_the_liquidation_price_the_event_engine_liquidates_at(
    tmp_path: Path, seed: int, run: int, time_stop: int | None, atr_k: float | None
) -> None:
    got, want = _walk(tmp_path, seed, run, time_stop, atr_k)
    assert got == want


def test_the_walk_meets_liquidations_and_stops(tmp_path: Path) -> None:
    """The comparison above is not empty: over a few seeds every rule set liquidates, and those with a stop
    rule stop too."""
    for time_stop, atr_k in WALKS:
        liqs = stops = 0
        for seed in range(6):
            for run in (4, 1):
                folder = tmp_path / f"{time_stop}-{atr_k}-{seed}-{run}"
                folder.mkdir()
                _got, want = _walk(folder, seed, run, time_stop, atr_k)
                liqs, stops = liqs + want[0], stops + want[1]
        assert liqs >= 10, (time_stop, atr_k, liqs)
        assert (stops >= 10) == (time_stop is not None or atr_k is not None), (time_stop, atr_k, stops)


# ------------------------------------------------------------- the liquidation price inside the stop step


def _weighted(weights: list[float]):
    """One symbol "A" over hourly decisions from BASE with these target weights (the desire is their sign)."""
    import numpy as np

    from quant_research.paper.run import Decision

    from .test_tick_stops import BASE  # pyright: ignore[reportPrivateUsage]

    n = len(weights)
    w = np.asarray(weights, dtype=np.float64).reshape(n, 1)
    desire = np.sign(w).astype(np.int8)
    decision = Decision(
        {"A": weights[-1]} if weights[-1] else {},
        True,
        frozenset(),
        np.asarray([BASE + k * H for k in range(n)], dtype=np.int64),
        ("A",),
        desire,
        np.full((n, 1), 2.0),
        None,
        w,
    )
    frame = pl.DataFrame(
        {
            "symbol": ["A"] * n,
            "decision_ns": [BASE + k * H for k in range(n)],
            "close": [100.0] * n,
            "low": [99.5] * n,
            "high": [100.5] * n,
            "bar_stale": [False] * n,
        }
    )
    return decision, frame, BASE


def test_the_liquidation_price_reads_the_weight_of_the_entry_decisions_row(tmp_path: Path) -> None:
    from quant_research.paper.rules import Entry
    from quant_research.paper.run import stop_step

    from .test_feed_run import _paper_setup  # pyright: ignore[reportPrivateUsage]

    _settings, ledger, _policy, strat, _cfg, _q, _clock = _paper_setup(tmp_path)
    ledger.close()
    spec = _spec(strat).spec
    n = spec.universe.n
    decision, frame, base = _weighted([0.0, 1.5, 3.0, 4.5])  # the position was entered at the SECOND decision
    held = {"A": Entry(1, base + H, 100.0)}
    step = stop_step(spec, decision, frame, {}, held, decision_ns=base + 3 * H, bar_ns=H, live_now={"A"})
    state = step.states["A"]
    assert state.liq_price == pytest.approx(liq_price(100.0, 1, 1.5, n)) and step.liq_unplaced == []
    assert state.liq_price != pytest.approx(liq_price(100.0, 1, 4.5, n))  # not the newest row's weight
    assert state.liq_evaluated_ns == base + H - 1  # the mark minutes from the entry decision on are read

    # a same-side rebalance leaves it; the entry ORDER filled further moves it with the entry price
    same = stop_step(spec, decision, frame, step.states, held, decision_ns=base + 3 * H, bar_ns=H, live_now={"A"})
    assert same.states["A"].liq_price == state.liq_price
    moved = {"A": Entry(1, base + H, 102.0)}
    later = stop_step(spec, decision, frame, step.states, moved, decision_ns=base + 3 * H, bar_ns=H, live_now={"A"})
    assert later.states["A"].liq_price == pytest.approx(liq_price(102.0, 1, 1.5, n))
    assert later.states["A"].liq_evaluated_ns == state.liq_evaluated_ns

    # a flip is a new position: a new price from ITS entry row, and the minutes are read from there again
    short_decision, short_frame, _ = _weighted([0.0, 1.5, -3.0, -3.0])
    flipped = {"A": Entry(-1, base + 2 * H, 101.0)}
    flip = stop_step(
        spec, short_decision, short_frame, step.states, flipped, decision_ns=base + 3 * H, bar_ns=H, live_now={"A"}
    )
    assert flip.states["A"].liq_price == pytest.approx(liq_price(101.0, -1, -3.0, n))
    assert flip.states["A"].liq_evaluated_ns == base + 2 * H - 1

    # closed: nothing left of it
    gone = stop_step(spec, decision, frame, step.states, {}, decision_ns=base + 3 * H, bar_ns=H, live_now={"A"})
    assert gone.states["A"].liq_price is None and gone.states["A"].liq_evaluated_ns is None


def test_a_position_whose_entry_row_is_not_in_the_window_has_no_price_and_is_named(tmp_path: Path) -> None:
    from quant_research.paper.rules import Entry
    from quant_research.paper.run import stop_step

    from .test_feed_run import _paper_setup  # pyright: ignore[reportPrivateUsage]

    _settings, ledger, _policy, strat, _cfg, _q, _clock = _paper_setup(tmp_path)
    ledger.close()
    spec = _spec(strat).spec
    decision, frame, base = _weighted([1.5, 1.5, 1.5])
    old = {"A": Entry(1, base - 5 * H, 100.0)}  # entered before the window began
    step = stop_step(spec, decision, frame, {}, old, decision_ns=base + 2 * H, bar_ns=H, live_now={"A"})
    assert step.liq_unplaced == ["A"] and step.states["A"].liq_price is None
    no_view, frame0, _ = _weighted([0.0, 1.5, 1.5])  # its entry row carries no weight now (the panel moved)
    at_zero = {"A": Entry(1, base, 100.0)}
    step = stop_step(spec, no_view, frame0, {}, at_zero, decision_ns=base + 2 * H, bar_ns=H, live_now={"A"})
    assert step.liq_unplaced == ["A"] and step.states["A"].liq_price is None


# --------------------------------------------------------------------- review findings (tradepath3a, step 8)


def _order(paper: _Paper, symbol: str, side: str, qty: float, decision_ns: int, suffix: int = 7) -> str:
    """An acked reduce-only order of the strategy, as a decision would have left it."""
    from quant_research.paper.engine import client_id
    from quant_research.paper.ledger import OrderIntent, Side

    h = paper.strategy.spec_hash
    cid = client_id(paper.cfg.run_id, h, symbol, decision_ns, suffix)
    typed: Side = "buy" if side == "buy" else "sell"
    intent = OrderIntent(cid, paper.cfg.run_id, h, paper.cfg.venue, symbol, typed, qty, None, True, decision_ns)
    paper.ledger.submit(intent)
    paper.ledger.ack(cid, f"paper-{cid[:8]}")
    return cid


def test_a_settlement_waits_for_an_open_order_decided_before_it(tmp_path: Path) -> None:
    """Review finding 1: fills are written later with their own, earlier times. A settlement booked while a
    closing order was still open charged a position that the order had already closed, for good."""
    from quant_research.paper.run import book_funding_payments

    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    symbol, other = sorted(held)[0], sorted(held)[1]
    event = ENTER + 40 * M
    now = ENTER + 60 * M
    paper.clock["t"], paper.feed.visible_until = now, now
    paper.feed.funding = _settlements(
        [(symbol, event, 0.0002, 80.0, ENTER + 50 * M), (other, event, 0.0002, 55.0, ENTER + 50 * M)]
    )
    closing = _order(paper, symbol, "sell" if held[symbol] > 0 else "buy", abs(held[symbol]), ENTER + 31 * M)
    paid, _unpriced, _missing, waiting, _lapsing = book_funding_payments(paper.ledger, paper.feed, now_ns=now)
    assert waiting == {h: [symbol]} and set(paper.ledger.funding_booked(h)) == {(other, event)}
    assert paid[h] == pytest.approx(-held[other] * 55.0 * 0.0002)  # the symbol without an open order is not held up
    # the order turns out to have closed the position BEFORE the settlement: nothing is owed
    paper.ledger.fill(closing, abs(held[symbol]), 80.0, fee=0.0, liquidity="taker", at_ns=ENTER + 33 * M)
    paid, _unpriced, _missing, waiting, _lapsing = book_funding_payments(paper.ledger, paper.feed, now_ns=now)
    assert (paid, waiting) == ({}, {}) and paper.ledger.funding_booked(h) == {(other, event)}


def test_a_settlement_is_booked_once_the_open_order_is_gone_and_a_later_order_never_holds_it_up(
    tmp_path: Path,
) -> None:
    from quant_research.paper.run import book_funding_payments

    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    symbol = sorted(held)[0]
    event = ENTER + 40 * M
    now = ENTER + 60 * M
    paper.clock["t"], paper.feed.visible_until = now, now
    paper.feed.funding = _settlements([(symbol, event, 0.0002, 80.0, ENTER + 50 * M)])
    side = "sell" if held[symbol] > 0 else "buy"
    early = _order(paper, symbol, side, abs(held[symbol]), event)  # decided AT the settlement: may still fill there
    _order(paper, symbol, side, abs(held[symbol]), event + M, suffix=8)  # decided after it: cannot change it
    assert book_funding_payments(paper.ledger, paper.feed, now_ns=now)[3] == {h: [symbol]}
    paper.ledger.cancel(early, "test: no fill")
    paid, _unpriced, _missing, waiting, _lapsing = book_funding_payments(paper.ledger, paper.feed, now_ns=now)
    assert waiting == {} and paid[h] == pytest.approx(-held[symbol] * 80.0 * 0.0002)


def test_a_liquidation_that_dies_before_its_fill_leaves_nothing_and_the_next_tick_liquidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding 2: order, fill and state were separate transactions; a process that died between them
    left an open liquidation order that the next tick canceled and reported as a liquidation."""
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    symbol = sorted(_positions(paper))[0]
    liq, qty = _touch(paper, symbol, ENTER + 22 * M, ENTER + 24 * M)
    resting = _order(paper, symbol, "sell" if qty > 0 else "buy", abs(qty) / 2, ENTER + 29 * M)
    orders_before = paper.ledger.conn.execute("select count(*) from order_").fetchone()[0]
    journal_before = paper.ledger.conn.execute("select count(*) from journal").fetchone()[0]
    real = PaperLedger.ack

    def dies(self: PaperLedger, client_id: str, venue_order_id: str) -> object:
        if venue_order_id.startswith("paper-liq-"):
            raise KeyboardInterrupt  # the process is stopped between the liquidation's order and its fill
        return real(self, client_id, venue_order_id)

    monkeypatch.setattr(PaperLedger, "ack", dies)
    with pytest.raises(KeyboardInterrupt):
        paper.run(ENTER + 30 * M)
    monkeypatch.setattr(PaperLedger, "ack", real)
    assert paper.ledger.conn.execute("select count(*) from order_").fetchone()[0] == orders_before
    assert paper.ledger.conn.execute("select count(*) from journal").fetchone()[0] == journal_before
    assert resting in {cid for cid, _d in paper.ledger.open_orders_of(h, symbol)}  # not canceled either
    assert _positions(paper)[symbol] == pytest.approx(qty) and paper.ledger.liquidations(h) == 0

    out = paper.run(ENTER + 31 * M)
    assert out["liquidations"] == {h: [symbol]} and symbol not in _positions(paper)
    q, price, _fee, liquidated, _forced, _side, _reduce = _last_fill(paper, symbol)
    assert (q, price, liquidated) == (pytest.approx(abs(qty)), pytest.approx(liq), 1)
    assert paper.ledger.open_orders_of(h, symbol) == []  # decision 5: the symbol's open orders are canceled
    at = paper.ledger.conn.execute("select at_ns from fill where liquidated = 1").fetchone()[0]
    assert at == ENTER + 31 * M  # booked at the tick that saw it, never dated back to the minute
    assert paper.ledger.verify_chain() == (True, "ok") and paper.ledger.reconcile() == []


def test_a_position_that_flipped_since_its_state_was_written_is_not_liquidated_at_the_old_price(
    tmp_path: Path,
) -> None:
    from quant_research.paper.run import liquidate_positions

    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    symbol = sorted(_positions(paper))[0]
    _liq, qty = _touch(paper, symbol, ENTER + 22 * M, ENTER + 24 * M)
    flip = _order(paper, symbol, "sell" if qty > 0 else "buy", 2 * abs(qty), ENTER + 5 * M)
    paper.ledger.fill(flip, 2 * abs(qty), 100.0, fee=0.0, liquidity="taker", at_ns=ENTER + 6 * M)
    assert _positions(paper)[symbol] == pytest.approx(-qty)  # the state still describes the old side
    now = ENTER + 30 * M
    paper.clock["t"], paper.feed.visible_until = now, now
    done, _late = liquidate_positions(paper.cfg, paper.ledger, paper.feed, now_ns=now)
    assert done == {} and paper.ledger.liquidations(h) == 0


def test_a_position_whose_newest_mark_minute_is_old_is_named_also_when_minutes_were_read(tmp_path: Path) -> None:
    from quant_research.paper.run import liquidate_positions

    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    symbol = sorted(_positions(paper))[0]
    state = paper.ledger.stop_states(h)[symbol]
    assert state.entry_price is not None
    px = state.entry_price
    minute = ENTER + 22 * M
    paper.feed.marks = _marks([(symbol, minute, px, px * 1.001, px * 0.999, ENTER + 24 * M)])
    now = minute + MARK_LATE_NS + M  # this tick reads that minute, and it is already too old
    paper.clock["t"], paper.feed.visible_until = now, now
    done, late = liquidate_positions(paper.cfg, paper.ledger, paper.feed, now_ns=now)
    assert done == {} and symbol in late[h]
    assert paper.ledger.stop_states(h)[symbol].liq_evaluated_ns == minute
    fresh = minute + MARK_LATE_NS - M
    paper.feed.marks = _marks([(symbol, fresh, px, px * 1.001, px * 0.999, fresh + M)])
    _done, late = liquidate_positions(paper.cfg, paper.ledger, paper.feed, now_ns=now)
    assert symbol not in late.get(h, [])


def test_a_held_symbol_with_a_recent_settlement_record_is_not_named_missing(tmp_path: Path) -> None:
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = sorted(_positions(paper))
    symbol = held[0]
    now = ENTRY_DECISION + FUNDING_LATE_NS + 2 * H + 3 * M
    paper.feed.funding = _settlements([(symbol, now - H, 0.0, 80.0, now - 30 * M)])
    out = paper.run(now)
    missing = cast(dict[str, list[str]], out["funding_missing"])
    assert symbol not in missing[h] and set(missing[h]) >= set(_positions(paper)) - {symbol}
    assert set(_positions(paper)) - {symbol}


# ---------------------------------------------------------------------------- re-review (tradepath3a, step 8)


def test_the_tick_names_a_settlement_that_waits_for_an_open_order(tmp_path: Path) -> None:
    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    symbol = sorted(held)[0]
    now = ENTER + 30 * M
    paper.clock["t"] = now - 2 * M
    # its fill window ends after `now`: the tick cannot settle it yet and leaves it open
    _order(paper, symbol, "sell" if held[symbol] > 0 else "buy", abs(held[symbol]) / 4, now - 2 * M)
    paper.feed.funding = _settlements([(symbol, now - M, 0.0002, 80.0, now - M)])
    out = paper.run(now)
    assert paper.ledger.open_orders_of(h, symbol)  # the precondition: still open after the tick's settle step
    assert out["funding_waiting"] == {h: [symbol]} and "funding" not in out and "funding_lapsing" not in out
    assert paper.ledger.funding_booked(h) == set()


def test_a_settlement_still_waiting_near_the_end_of_the_window_is_named_before_it_is_lost(tmp_path: Path) -> None:
    """Re-review finding 1: a settlement that waits (an order that stays open, no price) past the 7-day window
    was dropped without a word. It is not booked on a guess; it is named from a day before the window ends."""
    from quant_research.paper.run import FUNDING_LAPSE_NS, FUNDING_WINDOW_NS, book_funding_payments

    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    symbol, other = sorted(held)[0], sorted(held)[1]
    event = ENTER + 12 * H
    paper.feed.funding = _settlements(
        [(symbol, event, 0.0002, 80.0, event + M), (other, event, 0.0002, None, event + M)]
    )
    _order(paper, symbol, "sell" if held[symbol] > 0 else "buy", abs(held[symbol]), event - H)
    for now, lapses in ((event + FUNDING_LAPSE_NS, False), (event + FUNDING_LAPSE_NS + M, True)):
        paper.clock["t"], paper.feed.visible_until = now, now
        paid, unpriced, _missing, waiting, lapsing = book_funding_payments(paper.ledger, paper.feed, now_ns=now)
        assert (paid, waiting, unpriced) == ({}, {h: [symbol]}, {h: [other]})
        assert lapsing == ({h: [symbol, other]} if lapses else {})  # the waiting one and the unpriced one
    gone = event + FUNDING_WINDOW_NS + M  # outside the window: nothing reads it any more
    paper.clock["t"], paper.feed.visible_until = gone, gone
    assert book_funding_payments(paper.ledger, paper.feed, now_ns=gone)[3:] == ({}, {})
    assert paper.ledger.funding_booked(h) == set()

    out = paper.run(event + FUNDING_LAPSE_NS + 2 * M)  # the tick carries it into the summary
    assert symbol in cast(dict[str, list[str]], out["funding_lapsing"])[h]


def test_an_order_of_the_liquidations_id_beside_a_held_position_changes_nothing_and_is_named(
    tmp_path: Path,
) -> None:
    from quant_research.paper.run import liquidate_positions

    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    symbol = sorted(_positions(paper))[0]
    minute = ENTER + 22 * M
    _liq, qty = _touch(paper, symbol, minute, ENTER + 24 * M)
    stray = _order(paper, symbol, "sell" if qty > 0 else "buy", abs(qty), minute, suffix=2)  # the liquidation's id
    paper.ledger.cancel(stray, "test: a state the code never writes")
    state = paper.ledger.stop_states(h)[symbol]
    now = ENTER + 30 * M
    paper.clock["t"], paper.feed.visible_until = now, now
    done, late = liquidate_positions(paper.cfg, paper.ledger, paper.feed, now_ns=now)
    assert done == {} and late == {h: [symbol]}
    assert _positions(paper)[symbol] == pytest.approx(qty) and paper.ledger.liquidations(h) == 0
    assert paper.ledger.stop_states(h)[symbol] == state


def test_a_mark_minute_without_a_low_or_a_high_decides_nothing_and_one_without_an_open_prices_nothing(
    tmp_path: Path,
) -> None:
    from quant_research.paper.run import book_funding_payments, liquidate_positions

    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    symbol = sorted(held)[0]
    minute = ENTER + 22 * M
    paper.feed.marks = pl.DataFrame(
        {
            "symbol": [symbol],
            "event_ns": [minute],
            "open": [None],
            "high": [None],
            "low": [None],
            "recv_ns": [ENTER + 24 * M],
        },
        schema=MARK_SCHEMA,
    )
    paper.feed.funding = _settlements([(symbol, minute, 0.0002, 55.0, ENTER + 25 * M)])
    now = ENTER + 30 * M
    paper.clock["t"], paper.feed.visible_until = now, now
    done, late = liquidate_positions(paper.cfg, paper.ledger, paper.feed, now_ns=now)
    assert (done, late) == ({}, {}) and paper.ledger.stop_states(h)[symbol].liq_evaluated_ns == minute
    paid = book_funding_payments(paper.ledger, paper.feed, now_ns=now)[0]
    assert paid[h] == pytest.approx(-held[symbol] * 55.0 * 0.0002)  # the record's price, not the empty open
    source = paper.ledger.conn.execute("select price_source from funding_payment").fetchone()[0]
    assert source == "record"


def test_a_settlement_behind_an_open_entry_order_without_a_fill_is_named_and_named_as_lapsing(
    tmp_path: Path,
) -> None:
    """Third review: with no fill yet the known quantity at the settlement is 0, and the settlement was named
    neither as waiting nor as lapsing; the order's fill, written later with an earlier time, then met a
    settlement that had left the window. Also for a symbol the strategy never traded."""
    from quant_research.paper.run import FUNDING_LAPSE_NS, book_funding_payments

    paper = _plain(tmp_path)
    h = paper.strategy.spec_hash
    event = ENTER + 12 * H
    new = "NEWUSDT"  # never traded by the strategy: only the open entry order names it
    paper.feed.funding = _settlements([(new, event, 0.0002, 80.0, event + M)])
    entry = _order(paper, new, "buy", 3.0, event - H)
    now = event + 2 * H
    paper.clock["t"], paper.feed.visible_until = now, now
    paid, _unpriced, _missing, waiting, lapsing = book_funding_payments(paper.ledger, paper.feed, now_ns=now)
    assert (paid, waiting, lapsing) == ({}, {h: [new]}, {})
    late = event + FUNDING_LAPSE_NS + M
    paper.clock["t"], paper.feed.visible_until = late, late
    assert book_funding_payments(paper.ledger, paper.feed, now_ns=late)[3:] == ({h: [new]}, {h: [new]})
    # the fill arrives with its own, earlier time: the settlement is booked on the quantity held then
    paper.ledger.fill(entry, 3.0, 80.0, fee=0.0, liquidity="taker", at_ns=event - 30 * M)
    paid, _unpriced, _missing, waiting, lapsing = book_funding_payments(paper.ledger, paper.feed, now_ns=late)
    assert (waiting, lapsing) == ({}, {}) and paid[h] == pytest.approx(-3.0 * 80.0 * 0.0002)
    assert (new, event) in paper.ledger.funding_booked(h)


def test_a_strategy_without_any_fill_has_its_held_up_settlement_named_too(tmp_path: Path) -> None:
    """Fourth review (low): the test above uses a strategy that already has fills; a strategy whose only order
    is still open must be looked at as well."""
    from quant_research.paper.engine import client_id
    from quant_research.paper.ledger import OrderIntent
    from quant_research.paper.run import FUNDING_LAPSE_NS, book_funding_payments

    paper = _plain(tmp_path)
    other, new = "h-without-fills", "NEWUSDT"
    event = ENTER + 12 * H
    cid = client_id(paper.cfg.run_id, other, new, event - H, 0)
    paper.ledger.submit(
        OrderIntent(cid, paper.cfg.run_id, other, paper.cfg.venue, new, "buy", 2.0, None, False, event - H)
    )
    paper.ledger.ack(cid, f"paper-{cid[:8]}")
    assert other not in paper.ledger.strategies_with_fills()
    paper.feed.funding = _settlements([(new, event, 0.0002, 80.0, event + M)])
    late = event + FUNDING_LAPSE_NS + M
    paper.clock["t"], paper.feed.visible_until = late, late
    paid, _unpriced, _missing, waiting, lapsing = book_funding_payments(paper.ledger, paper.feed, now_ns=late)
    assert (paid, waiting, lapsing) == ({}, {other: [new]}, {other: [new]})
    paper.ledger.fill(cid, 2.0, 80.0, fee=0.0, liquidity="taker", at_ns=event - 30 * M)
    paid = book_funding_payments(paper.ledger, paper.feed, now_ns=late)[0]
    assert paid == {other: pytest.approx(-2.0 * 80.0 * 0.0002)}
