"""The paper tick under the event engine's stop rules (tradepath2d, ADR-092): the stop step as a pure function
(`stop_step`, `stop_weights`) and the tick that applies it: a time stop also between rebalance bars, an ATR stop
at the decision after the bar that touched it, the block, a stop order that no quote filled, a restart."""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from quant_research.paper.feed import FeedWindow
from quant_research.paper.ledger import PaperLedger, StopState
from quant_research.paper.rules import Entry
from quant_research.paper.run import Decision, Strategy, stop_step, stop_weights
from quant_research.strategy.spec import StrategySpec

from .test_feed_run import SYMBOLS, T0, H, M, _paper_setup, _quotes  # pyright: ignore[reportPrivateUsage]
from .test_forced_exit import _DeadFeed, _Paper  # pyright: ignore[reportPrivateUsage]
from .test_tick_review import _wide  # pyright: ignore[reportPrivateUsage]
from .test_tick_universe import _spans  # pyright: ignore[reportPrivateUsage]

D = 24 * H
NAN = math.nan
BASE = 1_000 * H + M  # the unit tests' first decision


def _spec(strat: Strategy, *, time_stop: int | None = None, atr: float | None = None, every: int = 1) -> Strategy:
    body = _wide(strat).spec.model_dump(mode="json")
    body["exit"] = {"time_stop_bars": time_stop, "stop_loss_atr": atr}
    body["execution"] = {**body["execution"], "rebalance_bars": every}
    return Strategy("h-stop", StrategySpec.model_validate(body), "Paper")


def _decision(
    desire: list[int],
    *,
    atr: list[float] | None = None,
    dead: list[bool] | None = None,
    on_schedule: bool = True,
    weight: float = 0.1,
) -> Decision:
    """One symbol "A" over len(desire) hourly decisions from BASE."""
    n = len(desire)
    d = np.asarray(desire, dtype=np.int8).reshape(n, 1)
    last = int(desire[-1])
    return Decision(
        {"A": weight * last} if last else {},
        on_schedule,
        frozenset({"A"}) if dead is not None and dead[-1] else frozenset(),
        np.asarray([BASE + k * H for k in range(n)], dtype=np.int64),
        ("A",),
        d,
        np.asarray(atr if atr is not None else [2.0] * n, dtype=np.float64).reshape(n, 1),
        None if dead is None else np.asarray(dead, dtype=np.bool_).reshape(n, 1),
    )


def _frame(
    n: int, *, low: list[float] | None = None, high: list[float] | None = None, stale: list[bool] | None = None
) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": ["A"] * n,
            "decision_ns": [BASE + k * H for k in range(n)],
            "close": [100.0] * n,
            "low": low if low is not None else [99.5] * n,
            "high": high if high is not None else [100.5] * n,
            "bar_stale": stale if stale is not None else [False] * n,
        }
    )


def _step(
    strat: Strategy,
    decision: Decision,
    frame: pl.DataFrame,
    old: dict[str, StopState],
    held: dict[str, Entry],
    *,
    live: bool = True,
) -> tuple[StopState, dict[str, str], list[str]]:
    at = int(decision.decisions[-1])
    out = stop_step(
        strat.spec, decision, frame, old, held, decision_ns=at, bar_ns=H, live_now={"A"} if live else set[str]()
    )
    return out.states["A"], out.fired, out.unplaced


@pytest.fixture
def strat(tmp_path: Path) -> Strategy:
    _settings, ledger, _policy, base, _cfg, _q, _clock = _paper_setup(tmp_path)
    ledger.close()
    return base


def test_a_new_position_gets_its_stop_from_the_atr_of_its_entry_decision(strat: Strategy) -> None:
    s = _spec(strat, atr=1.5)
    decision = _decision([1, 1, 1], atr=[9.0, 2.0, 7.0])
    state, fired, unplaced = _step(s, decision, _frame(3), {}, {"A": Entry(1, BASE + H, 100.0)})
    assert state == StopState(1, BASE + H, 100.0, 97.0, False, 0, BASE + 2 * H)  # 100 - 1.5 x the ATR of row 1
    assert fired == {} and unplaced == []
    short, _, _ = _step(s, _decision([-1, -1, -1]), _frame(3), {}, {"A": Entry(-1, BASE + H, 100.0)})
    assert short.stop_price == 103.0


def test_a_position_without_an_atr_at_its_entry_is_named_and_has_no_stop(strat: Strategy) -> None:
    s = _spec(strat, atr=1.5)
    state, fired, unplaced = _step(
        s, _decision([1, 1, 1], atr=[2.0, NAN, 2.0]), _frame(3, low=[1.0] * 3), {}, {"A": Entry(1, BASE + H, 100.0)}
    )
    assert state.stop_price is None and fired == {} and unplaced == ["A"]
    gone, _, unplaced = _step(s, _decision([1, 1]), _frame(2), {}, {"A": Entry(1, BASE - 5 * H, 100.0)})
    assert gone.stop_price is None and unplaced == ["A"]  # the entry decision is not in the window at all


def test_the_atr_stop_fires_when_a_bar_after_the_entry_touched_it(strat: Strategy) -> None:
    s = _spec(strat, atr=1.5)
    held = {"A": Entry(1, BASE + H, 100.0)}
    old = {"A": StopState(1, BASE + H, 100.0, 97.0, False, 0, BASE + H)}
    untouched, fired, _ = _step(s, _decision([1, 1, 1]), _frame(3, low=[90.0, 90.0, 97.01]), old, held)
    assert fired == {} and not untouched.stop_hit  # the bars at or before the entry decision do not count
    hit, fired, _ = _step(s, _decision([1, 1, 1]), _frame(3, low=[99.0, 99.0, 97.0]), old, held)
    assert fired == {"A": "atr"} and hit.stop_hit and hit.blocked == 1 and hit.side == 1
    short_old = {"A": StopState(-1, BASE + H, 100.0, 103.0, False, 0, BASE + H)}
    short, fired, _ = _step(
        s, _decision([-1, -1, -1]), _frame(3, high=[100.0, 100.0, 103.0]), short_old, {"A": Entry(-1, BASE + H, 100.0)}
    )
    assert fired == {"A": "atr"} and short.blocked == -1


def test_the_atr_stop_reads_every_bar_since_the_last_look_also_without_a_live_newest_bar(strat: Strategy) -> None:
    """The process was down for two decisions: the bar that touched the stop is found afterwards. A carried bar
    (stale) is no bar of that decision and is not read."""
    s = _spec(strat, atr=1.5)
    held = {"A": Entry(1, BASE, 100.0)}
    old = {"A": StopState(1, BASE, 100.0, 97.0, False, 0, BASE)}
    frame = _frame(4, low=[99.0, 96.0, 99.0, 99.0])
    hit, fired, _ = _step(s, _decision([1, 1, 1, 1]), frame, old, held, live=False)
    assert fired == {"A": "atr"} and hit.evaluated_ns == BASE + 2 * H  # the newest bar has no price yet
    carried = _frame(4, low=[99.0, 96.0, 99.0, 99.0], stale=[False, True, False, False])
    kept, fired, _ = _step(s, _decision([1, 1, 1, 1]), carried, old, held)
    assert fired == {} and not kept.stop_hit


@pytest.mark.parametrize(
    ("held_bars", "desire", "on_schedule", "want"),
    [(1, 1, True, False), (2, 1, True, True), (2, 0, True, False), (2, -1, True, False), (2, 0, False, True)],
)
def test_the_time_stop_fires_at_the_newest_decision_by_the_engines_condition(
    strat: Strategy, held_bars: int, desire: int, on_schedule: bool, want: bool
) -> None:
    s = _spec(strat, time_stop=2)
    n = held_bars + 1
    decision = _decision([1] * held_bars + [desire], on_schedule=on_schedule)
    old = {"A": StopState(1, BASE, 100.0, None, False, 0, BASE + (n - 2) * H)}
    state, fired, _ = _step(s, decision, _frame(n), old, {"A": Entry(1, BASE, 100.0)})
    assert (fired == {"A": "time"}) is want
    assert state.stop_hit is want and state.blocked == (1 if want else 0) and state.evaluated_ns == BASE + (n - 1) * H


def test_the_time_stop_waits_for_a_bar_the_engine_would_act_on(strat: Strategy) -> None:
    s = _spec(strat, time_stop=1)
    old = {"A": StopState(1, BASE, 100.0, None, False, 0, BASE)}
    held = {"A": Entry(1, BASE, 100.0)}
    for kwargs in ({"live": False},):  # the newest bar has not arrived
        state, fired, _ = _step(s, _decision([1, 1]), _frame(2), old, held, **kwargs)
        assert fired == {} and not state.stop_hit
    dead, fired, _ = _step(s, _decision([1, 0], dead=[False, True]), _frame(2), old, held)
    assert fired == {} and not dead.stop_hit  # a dead bar is closed by its own rule, not by the stop
    stale, fired, _ = _step(s, _decision([1, 1]), _frame(2, stale=[False, True]), old, held)
    assert fired == {} and not stale.stop_hit


def test_a_fired_stop_stays_until_the_position_is_gone_and_then_only_the_block_remains(strat: Strategy) -> None:
    s = _spec(strat, time_stop=2)
    fired_before = {"A": StopState(1, BASE, 100.0, None, True, 1, BASE + 2 * H)}
    still, fired, _ = _step(s, _decision([1, 1, 1, 1]), _frame(4), fired_before, {"A": Entry(1, BASE, 100.0)})
    assert still.stop_hit and still.blocked == 1 and fired == {}  # not fired again, still to be closed
    flat, fired, _ = _step(s, _decision([1, 1, 1, 1]), _frame(4), fired_before, {})
    assert flat == StopState(0, None, None, None, False, 1, BASE + 3 * H) and fired == {}


def test_the_block_is_lifted_by_the_first_decision_whose_desire_differs_also_one_missed_while_down(
    strat: Strategy,
) -> None:
    s = _spec(strat, time_stop=2)
    blocked = {"A": StopState(0, None, None, None, False, 1, BASE)}
    kept, _, _ = _step(s, _decision([1, 1, 1, 1]), _frame(4), blocked, {})
    assert kept.blocked == 1
    lifted, _, _ = _step(s, _decision([1, 1, 0, 1]), _frame(4), blocked, {})  # the 0 at a decision nobody ticked
    assert lifted.blocked == 0
    # a dead bar's desire is 0 by construction and a carried bar is no decision of its own: neither lifts it
    dead, _, _ = _step(s, _decision([1, 1, 0, 1], dead=[False, False, True, False]), _frame(4), blocked, {})
    assert dead.blocked == 1
    stale, _, _ = _step(s, _decision([1, 1, 0, 1]), _frame(4, stale=[False, False, True, False]), blocked, {})
    assert stale.blocked == 1
    waiting, _, _ = _step(s, _decision([1, 1, 1, 0]), _frame(4), blocked, {}, live=False)
    assert waiting.blocked == 1  # the newest bar has not arrived: its desire is not acted on yet


def test_a_decision_is_evaluated_once_and_a_rebalance_keeps_the_entry(strat: Strategy) -> None:
    s = _spec(strat, time_stop=2, atr=1.5)
    old = {"A": StopState(1, BASE, 100.0, 97.0, False, 0, BASE + 2 * H)}
    # the same decision again (the next 10-minute tick): nothing is evaluated, whatever the bars say
    again, fired, _ = _step(s, _decision([1, 1, 1]), _frame(3, low=[1.0] * 3), old, {"A": Entry(1, BASE, 100.0)})
    assert again == old["A"] and fired == {}
    # `entries` gives the same entry (decision and price) after a same-side rebalance fill: the state is kept
    same, _, _ = _step(s, _decision([1, 1, 1]), _frame(3), old, {"A": Entry(1, BASE, 100.0)})
    assert same.entry_price == 100.0 and same.stop_price == 97.0
    flipped, _, _ = _step(s, _decision([1, 1, -1]), _frame(3), old, {"A": Entry(-1, BASE + 2 * H, 100.0)})
    assert (flipped.side, flipped.entry_decision_ns, flipped.stop_price) == (-1, BASE + 2 * H, 103.0)


def test_stop_weights_drop_the_blocked_side_a_closing_position_and_an_entry_without_an_atr(strat: Strategy) -> None:
    timed, stopped = _spec(strat, time_stop=2), _spec(strat, atr=1.5)
    long = _decision([1, 1])
    flat_blocked = {"A": StopState(0, None, None, None, False, 1, BASE)}
    assert stop_weights(timed.spec, long, flat_blocked) == {}
    assert stop_weights(timed.spec, _decision([1, -1]), flat_blocked) == {"A": -0.1}  # the other side is free
    closing = {"A": StopState(1, BASE, 100.0, None, True, 0, BASE)}  # fired, the block already lifted, still held
    assert stop_weights(timed.spec, long, closing) == {}
    assert stop_weights(timed.spec, long, {}) == {"A": 0.1}
    no_atr = _decision([1, 1], atr=[2.0, NAN])
    assert stop_weights(stopped.spec, no_atr, {}) == {}  # a new position whose stop could not be placed
    assert stop_weights(timed.spec, no_atr, {}) == {"A": 0.1}  # no ATR rule: the ATR does not matter
    held = {"A": StopState(1, BASE, 100.0, 97.0, False, 0, BASE)}
    assert stop_weights(stopped.spec, no_atr, held) == {"A": 0.1}  # a held side needs no new stop
    assert stop_weights(stopped.spec, _decision([1, -1], atr=[2.0, NAN]), held) == {}  # a flip is a new position


# ---------------------------------------------------------------------------------------------- the tick


def _paper(tmp_path: Path, strategy_of: Callable[[Strategy], Strategy], enter: int) -> _Paper:
    """A stop strategy that holds positions entered at the decision before `enter`, on 103 hours of quotes."""
    settings, ledger, policy, strat, cfg, _q, clock = _paper_setup(tmp_path)
    feed = _DeadFeed(_quotes(SYMBOLS, hours=103, seed=3), visible_until=enter)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    paper = _Paper(settings, ledger, policy, strategy_of(strat), cfg, feed, clock)
    paper.run(enter)
    paper.run(enter + 20 * M)
    assert _positions(paper) and ledger.open_orders() == []  # the precondition of every test below
    return paper


def _positions(paper: _Paper) -> dict[str, float]:
    return {s: q for (h, s), q in paper.ledger.strategy_positions().items() if h == paper.strategy.spec_hash}


def _open(paper: _Paper) -> dict[str, tuple[str, float, bool]]:
    return {
        str(s): (str(side), float(q), bool(ro))
        for s, side, q, ro in paper.ledger.conn.execute(
            "select symbol, side, qty, reduce_only from order_ where state in ('PENDING_SUBMIT', 'ACKED')"
        )
    }


def test_a_time_stop_closes_between_rebalance_bars_blocks_the_side_and_survives_a_restart(tmp_path: Path) -> None:
    enter = T0 + 98 * H + 30 * M  # its decision (98:01) is a rebalance bar of `rebalance_bars` 2, the next is not
    paper = _paper(tmp_path, lambda s: _spec(s, time_stop=1, every=2), enter)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    states = paper.ledger.stop_states(h)
    assert {s: x.side for s, x in states.items()} == {s: (1 if q > 0 else -1) for s, q in held.items()}
    assert all(x.entry_decision_ns == T0 + 98 * H + M and not x.stop_hit and x.blocked == 0 for x in states.values())

    out = paper.run(T0 + 99 * H + 3 * M)  # held one bar; not a rebalance bar: only the stop acts
    assert out["off_schedule"] == [h] and "unsupported" not in out
    assert out["stops"] == {h: {s: "time" for s in sorted(held)}}
    assert out["blocked"] == {h: sorted(held)} and "stop_pending" not in out
    orders = _open(paper)
    assert set(orders) == set(held)
    for s, (side, qty, reduce_only) in orders.items():  # an ordinary reduce-only order at quotes for the position
        assert side == ("sell" if held[s] > 0 else "buy") and reduce_only
        assert qty == pytest.approx(abs(held[s]), abs=1e-6)
    again = paper.run(T0 + 99 * H + 13 * M)  # the same decision: not fired or ordered twice
    assert "stops" not in again and again["submitted"] == 0

    paper.run(T0 + 99 * H + 23 * M)
    assert _positions(paper) == {} and "forced_exits" not in out
    assert all(forced == 0 for (forced,) in paper.ledger.conn.execute("select forced from fill"))
    paper.ledger.close()
    paper.ledger = PaperLedger.open(tmp_path / "ledger.db", now_ns=lambda: paper.clock["t"])  # a new process
    after = paper.ledger.stop_states(h)
    assert {s: (x.side, x.blocked, x.stop_hit) for s, x in after.items()} == {
        s: (0, 1 if q > 0 else -1, False) for s, q in held.items()
    }

    paper.run(T0 + 100 * H + 3 * M)  # a rebalance bar: the blocked side is not entered again
    blocked_side = {s: ("buy" if q > 0 else "sell") for s, q in held.items()}
    for s, (side, _qty, _ro) in _open(paper).items():
        assert side != blocked_side[s]
    for s, x in paper.ledger.stop_states(h).items():
        assert x.blocked in (0, 1 if held[s] > 0 else -1)
    assert paper.ledger.verify_chain() == (True, "ok") and paper.ledger.reconcile() == []
    paper.ledger.close()


def test_a_stop_order_that_no_quote_filled_is_ordered_again_and_never_forced(tmp_path: Path) -> None:
    enter = T0 + 98 * H + 30 * M
    paper = _paper(tmp_path, lambda s: _spec(s, time_stop=1, every=2), enter)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    stuck = sorted(held)[0]
    paper.feed.no_quotes = (stuck, T0 + 99 * H)
    paper.run(T0 + 99 * H + 3 * M)
    assert stuck in _open(paper)
    second = paper.run(T0 + 99 * H + 23 * M)  # its whole fill window passed without a quote: canceled
    assert set(_positions(paper)) == {stuck} and "forced_exits" not in second
    third = paper.run(T0 + 100 * H + 3 * M)
    assert third["stop_pending"] == {h: [stuck]} and "stops" not in third and "forced_exits" not in third
    side, qty, _ro = _open(paper)[stuck]
    assert side == ("sell" if held[stuck] > 0 else "buy") and qty >= abs(held[stuck]) - 1e-6
    assert paper.ledger.stop_states(h)[stuck].stop_hit
    assert all(forced == 0 for (forced,) in paper.ledger.conn.execute("select forced from fill"))
    paper.ledger.close()


def test_an_atr_stop_closes_at_the_decision_after_the_bar_that_touched_it(tmp_path: Path) -> None:
    """A stop of a thousandth of an ATR under the fill: the hour that holds the fill touches it (a long is filled
    at the ask, the bar's low is at or under the mid)."""
    enter = T0 + 99 * H + 30 * M
    paper = _paper(tmp_path, lambda s: _spec(s, atr=0.001), enter)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    for s, x in paper.ledger.stop_states(h).items():
        assert x.stop_price is not None and x.entry_price is not None
        assert (x.stop_price < x.entry_price) is (held[s] > 0) and x.stop_price != x.entry_price
    out = paper.run(T0 + 100 * H + 3 * M)
    assert out["stops"] == {h: {s: "atr" for s in sorted(held)}} and "stop_unplaced" not in out
    orders = _open(paper)
    assert set(orders) == set(held)
    for s, (side, _qty, _ro) in orders.items():
        assert side == ("sell" if held[s] > 0 else "buy")
    paper.ledger.close()


def test_a_strategy_without_a_stop_keeps_a_state_without_a_stop_and_reports_none(tmp_path: Path) -> None:
    """Until tradepath3a such a strategy kept no state at all. Since then (ADR-093) every position has a state
    for its liquidation price; what a strategy without a stop rule must still never have is a stop."""
    paper = _paper(tmp_path, lambda s: _wide(s), T0 + 99 * H + 30 * M)
    out = paper.run(T0 + 100 * H + 3 * M)
    states = paper.ledger.stop_states(paper.strategy.spec_hash)
    assert states and set(states) >= set(_positions(paper))
    assert all(x.stop_price is None and not x.stop_hit and x.blocked == 0 for x in states.values())
    assert all(x.liq_price is not None for x in states.values() if x.side != 0)
    assert not ({"stops", "blocked", "stop_pending", "stop_unplaced", "stop_unevaluated"} & set(out))
    notes = [str(r[0]) for r in paper.ledger.conn.execute("select ref from journal where kind = 'note'")]
    assert notes and all(ref.startswith("stop:") for ref in notes)  # the states' own notes, nothing else
    paper.ledger.close()


# ------------------------------------------------------------------- review findings (tradepath2d, step 7)


def test_a_block_set_by_an_atr_stop_is_lifted_by_the_desire_of_the_decision_that_saw_it(strat: Strategy) -> None:
    """`run_event` sets the block inside the interval and reads the NEXT decision's desire against it: the
    decision whose bar touched the stop already lifts the block when its desire has left the side."""
    s = _spec(strat, atr=1.5)
    held = {"A": Entry(1, BASE, 100.0)}
    old = {"A": StopState(1, BASE, 100.0, 97.0, False, 0, BASE)}
    left, fired, _ = _step(s, _decision([1, 0]), _frame(2, low=[99.0, 96.0]), old, held)
    assert fired == {"A": "atr"} and left.stop_hit and left.blocked == 0
    flipped, fired, _ = _step(s, _decision([1, -1]), _frame(2, low=[99.0, 96.0]), old, held)
    assert fired == {"A": "atr"} and flipped.blocked == 0
    stays, fired, _ = _step(s, _decision([1, 1]), _frame(2, low=[99.0, 96.0]), old, held)
    assert fired == {"A": "atr"} and stays.blocked == 1
    # the position closed, the desire back: the engine enters again, so must the weights
    after = {"A": StopState(1, BASE, 100.0, 97.0, True, 0, BASE + H)}
    gone, _, _ = _step(s, _decision([1, 0, 1]), _frame(3), after, {})
    assert gone.blocked == 0 and stop_weights(s.spec, _decision([1, 0, 1]), {"A": gone}) == {"A": 0.1}


def test_a_bar_that_arrives_late_is_still_read_for_the_stop_and_the_block(strat: Strategy) -> None:
    s = _spec(strat, atr=1.5)
    held = {"A": Entry(1, BASE, 100.0)}
    old = {"A": StopState(1, BASE, 100.0, 97.0, False, 0, BASE)}
    # decision 1 is looked at while its bar is only a carried one: nothing is evaluated and the cursor stays
    waiting = stop_step(
        s.spec,
        _decision([1, 1]),
        _frame(2, low=[99.0, 99.0], stale=[False, True]),
        old,
        held,
        decision_ns=BASE + H,
        bar_ns=H,
        live_now=set[str](),
    )
    assert waiting.states["A"].evaluated_ns == BASE and waiting.fired == {} and waiting.unevaluated == ["A"]
    # at decision 2 the bar of decision 1 is there and touched the stop
    late, fired, _ = _step(s, _decision([1, 1, 1]), _frame(3, low=[99.0, 96.0, 99.0]), {"A": waiting.states["A"]}, held)
    assert fired == {"A": "atr"} and late.stop_hit and late.evaluated_ns == BASE + 2 * H
    # the block: the 0 of a decision whose bar came late lifts it
    blocked = {"A": StopState(0, None, None, None, False, 1, BASE)}
    first = stop_step(
        s.spec,
        _decision([1, 0]),
        _frame(2, stale=[False, True]),
        blocked,
        {},
        decision_ns=BASE + H,
        bar_ns=H,
        live_now=set[str](),
    )
    assert first.states["A"].blocked == 1 and first.states["A"].evaluated_ns == BASE and first.unevaluated == []
    lifted, _, _ = _step(s, _decision([1, 0, 1]), _frame(3), {"A": first.states["A"]}, {})
    assert lifted.blocked == 0
    # a bar missing BEFORE one that is there is a gap (the engine skips it too), not a late bar
    gap, fired, _ = _step(
        s, _decision([1, 1, 1]), _frame(3, low=[99.0, 96.0, 99.0], stale=[False, True, False]), old, held
    )
    assert fired == {} and gap.evaluated_ns == BASE + 2 * H


def test_a_newest_bar_without_a_price_is_evaluated_by_a_later_tick_of_the_same_decision(strat: Strategy) -> None:
    s = _spec(strat, time_stop=1)
    held = {"A": Entry(1, BASE, 100.0)}
    old = {"A": StopState(1, BASE, 100.0, None, False, 0, BASE)}
    first = stop_step(s.spec, _decision([1, 1]), _frame(2), old, held, decision_ns=BASE + H, bar_ns=H, live_now=set())
    assert first.fired == {} and first.states["A"].evaluated_ns == BASE and first.unevaluated == ["A"]
    second, fired, _ = _step(s, _decision([1, 1]), _frame(2), {"A": first.states["A"]}, held)
    assert fired == {"A": "time"} and second.evaluated_ns == BASE + H


def test_later_fills_of_the_entry_order_move_the_entry_price_and_the_stop_with_it(strat: Strategy) -> None:
    s = _spec(strat, atr=1.5)
    old = {"A": StopState(1, BASE, 100.0, 97.0, False, 0, BASE + 2 * H)}
    # the same decision, the entry order's second fill made its average 101 (`rules.entries`)
    more, _, _ = _step(s, _decision([1, 1, 1]), _frame(3), old, {"A": Entry(1, BASE, 101.0)})
    assert more.entry_price == 101.0 and more.stop_price == 98.0 and more.evaluated_ns == BASE + 2 * H
    fired = {"A": StopState(1, BASE, 100.0, 97.0, True, 1, BASE + 2 * H)}
    kept, _, _ = _step(s, _decision([1, 1, 1]), _frame(3), fired, {"A": Entry(1, BASE, 101.0)})
    assert kept.entry_price == 100.0 and kept.stop_price == 97.0  # a fired stop is not moved


def test_a_held_symbol_whose_stop_could_not_be_evaluated_is_named(strat: Strategy) -> None:
    s = _spec(strat, time_stop=1)
    held = {"B": Entry(1, BASE, 100.0)}  # not a column of the decision, no rows in the frame
    out = stop_step(s.spec, _decision([1, 1]), _frame(2), {}, held, decision_ns=BASE + H, bar_ns=H, live_now={"B"})
    assert out.unevaluated == ["B"] and out.states["B"].side == 1 and out.fired == {}
    shifted = _frame(2).with_columns(pl.col("decision_ns") + 1)  # rows that are not the decisions' rows
    held_a = {"A": Entry(1, BASE, 100.0)}
    out = stop_step(s.spec, _decision([1, 1]), shifted, {}, held_a, decision_ns=BASE + H, bar_ns=H, live_now={"A"})
    assert out.unevaluated == ["A"] and out.fired == {}


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("run", [4, 1])
@pytest.mark.parametrize(("time_stop", "atr_k", "every"), [(3, None, 1), (2, None, 4), (None, 1.5, 1), (4, 2.0, 2)])
def test_stop_step_and_stop_weights_follow_the_event_engine_decision_by_decision(
    strat: Strategy, seed: int, run: int, time_stop: int | None, atr_k: float | None, every: int
) -> None:
    """The composition itself (not only the pure rules) against `run_event`: one symbol walked decision by
    decision through `stop_step` / `stop_weights` with fills at the decision price. The engine closes an ATR stop
    inside the interval and paper at the next decision, so stops, entries and held intervals are the same.
    `run` is how many decisions a desire lasts: 4 lets positions get old enough for the time stop, 1 (a new draw
    at every decision) meets side -> other -> side at consecutive decisions and a desire that leaves the side
    between rebalance bars (with 4 alone a swapped ATR / unblock order went unnoticed: re-review)."""
    from quant_research.backtest.engines import rebalance_schedule, run_event
    from quant_research.backtest.market import Targets

    from .test_stop_rules import COST, _market  # pyright: ignore[reportPrivateUsage]

    rng = np.random.default_rng(seed)
    n = 60
    price = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, n))).reshape(n, 1)
    low = price * (1.0 - np.abs(rng.normal(0.0, 0.02, (n, 1))))
    high = price * (1.0 + np.abs(rng.normal(0.0, 0.02, (n, 1))))
    atr = np.full((n, 1), 2.0)
    atr[rng.random((n, 1)) < 0.1] = NAN
    desire = (
        np.repeat(rng.choice([-1, 0, 1], size=n // run + 1, p=[0.35, 0.2, 0.45]), run)[:n].astype(np.int8).reshape(n, 1)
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
    assert res.liquidations == 0
    s = _spec(strat, time_stop=time_stop, atr=atr_k, every=every)
    schedule = rebalance_schedule(m.decisions, every)
    ns = [BASE + k * H for k in range(n)]
    # the bar that ends at decision k is the engine's interval k - 1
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
    states: dict[str, StopState] = {}
    held: dict[str, Entry] = {}
    stops = entered = position_bars = 0
    for t in range(n - 1):
        d = int(desire[t, 0])
        decision = Decision(
            {"A": 0.5 * d} if d else {},
            bool(schedule[t]),
            frozenset(),
            np.asarray(ns[: t + 1], dtype=np.int64),
            ("A",),
            desire[: t + 1],
            atr[: t + 1],
            None,
        )
        step = stop_step(s.spec, decision, frame.head(t + 1), states, held, decision_ns=ns[t], bar_ns=H, live_now={"A"})
        assert step.unevaluated == []
        states = step.states
        stops += len(step.fired)
        side = held["A"].side if "A" in held else 0
        want = 0 if "A" in states and states["A"].stop_hit else side
        if schedule[t]:
            w = stop_weights(s.spec, decision, states).get("A", 0.0)
            want = 1 if w > 0 else (-1 if w < 0 else 0)
        if want != side:
            if want == 0:
                held = {}
            else:
                held = {"A": Entry(want, ns[t], float(price[t, 0]))}
                entered += 1
        position_bars += int(want != 0)
    # the engine's last interval (n - 2) is the bar that ends at the last decision: only its ATR stop counts
    final = Decision({}, False, frozenset(), np.asarray(ns, dtype=np.int64), ("A",), desire, atr, None)
    end = stop_step(s.spec, final, frame, states, held, decision_ns=ns[-1], bar_ns=H, live_now={"A"})
    stops += sum(1 for kind in end.fired.values() if kind == "atr")
    assert (stops, entered, position_bars) == (res.stops, res.entries, res.position_bars)


class _LateBarFeed(_DeadFeed):
    late: tuple[str, int, int] | None = None  # (symbol, the hour whose 1m bars are missing, until this time)

    def klines(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        out = super().klines(symbols, window)
        seen = self.visible_until
        if self.late is not None and seen is not None and seen < self.late[2]:
            symbol, hour, _until = self.late
            gone = (pl.col("symbol") == symbol) & (pl.col("event_ns") >= hour) & (pl.col("event_ns") < hour + H)
            out = out.filter(~gone)
        return out


def test_a_held_symbol_whose_bar_is_late_is_named_and_its_stop_fires_once_the_bar_is_there(tmp_path: Path) -> None:
    enter = T0 + 98 * H + 30 * M
    settings, ledger, policy, strat, cfg, _q, clock = _paper_setup(tmp_path)
    feed = _LateBarFeed(_quotes(SYMBOLS, hours=103, seed=3), visible_until=enter)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    paper = _Paper(settings, ledger, policy, _spec(strat, time_stop=1, every=2), cfg, feed, clock)
    paper.run(enter)
    paper.run(enter + 20 * M)
    held = _positions(paper)
    assert held and ledger.open_orders() == []
    h = paper.strategy.spec_hash
    late = sorted(held)[0]
    feed.late = (late, T0 + 98 * H, T0 + 100 * H)  # the bar that ends at 99:00 arrives an hour late
    out = paper.run(T0 + 99 * H + 13 * M)  # after the settle wait: decided without that bar
    assert out["stop_unevaluated"] == {h: [late]}
    assert out["stops"] == {h: {s: "time" for s in sorted(held) if s != late}}
    assert paper.ledger.stop_states(h)[late].evaluated_ns == T0 + 98 * H + M and late not in _open(paper)
    paper.run(T0 + 99 * H + 33 * M)
    back = paper.run(T0 + 100 * H + 3 * M)  # the late bar is in the window now: its decision is read after all
    assert back["stops"] == {h: {late: "time"}} and "stop_unevaluated" not in back
    assert paper.ledger.stop_states(h)[late].evaluated_ns == T0 + 100 * H + M
    paper.ledger.close()


# --- univ3b (ADR-096 decision 6): a held universe stops new decisions, never the rules of what is held ---


@pytest.mark.parametrize("key", ["universe_stale", "universe_symbols_mismatch"])
def test_a_stop_still_closes_its_position_while_the_universe_is_too_old_to_decide_on(tmp_path: Path, key: str) -> None:
    """Review of univ3b: with the hold the tick decided nothing AND skipped `stop_step` and the closes that must
    happen, so a stale universe (until the user refreshes it) kept positions the backtest would have closed."""
    enter = T0 + 98 * H + 30 * M
    paper = _paper(tmp_path, lambda s: _spec(s, time_stop=1), enter)
    h = paper.strategy.spec_hash
    held = _positions(paper)
    paper.feed.universe_hold = {key: "why"}

    out = paper.run(T0 + 99 * H + 3 * M)  # a rebalance bar, but nothing new may be decided
    assert out[key] == "why" and out["universe_held"] == [h]
    assert "capital_each" not in out and "equity" not in out and "off_schedule" not in out
    assert out["stops"] == {h: {s: "time" for s in sorted(held)}}
    orders = _open(paper)
    assert set(orders) == set(held)  # the closes of the stop, and nothing else
    for s, (side, qty, reduce_only) in orders.items():
        assert side == ("sell" if held[s] > 0 else "buy") and reduce_only
        assert qty == pytest.approx(abs(held[s]), abs=1e-6)
    paper.run(T0 + 99 * H + 23 * M)
    assert _positions(paper) == {}
    later = paper.run(T0 + 100 * H + 3 * M)  # flat and still held: no entry while the universe is not usable
    assert later[key] == "why" and later["submitted"] == 0 and _open(paper) == {} and _positions(paper) == {}
    paper.ledger.close()


def test_a_position_is_left_exactly_as_it_is_while_the_universe_is_held_and_no_rule_closes_it(tmp_path: Path) -> None:
    enter = T0 + 98 * H + 30 * M
    paper = _paper(tmp_path, lambda s: _spec(s), enter)
    held = _positions(paper)
    paper.feed.universe_hold = {"universe_stale": "why"}
    out = paper.run(T0 + 99 * H + 3 * M)
    assert out["universe_held"] == [paper.strategy.spec_hash] and out["submitted"] == 0
    assert _open(paper) == {} and _positions(paper) == held
    paper.ledger.close()


def test_rows_that_are_not_the_rules_stop_every_step_that_reads_them(tmp_path: Path) -> None:
    """`universe_invalid`: membership itself cannot be trusted, so neither "left the universe" nor a panel built on
    it is acted on (as with `no_data`); liquidation and funding, which read no membership, ran before."""
    enter = T0 + 98 * H + 30 * M
    paper = _paper(tmp_path, lambda s: _spec(s, time_stop=1), enter)
    held = _positions(paper)
    paper.feed.universe_hold = {"universe_invalid": "why"}
    out = paper.run(T0 + 99 * H + 3 * M)
    assert out["universe_invalid"] == "why" and "decisions" not in out and "stops" not in out
    assert "universe_held" not in out and out["submitted"] == 0 and _positions(paper) == held
    paper.ledger.close()
