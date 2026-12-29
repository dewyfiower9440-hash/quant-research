"""Review findings on the forced exit and on the positions that must be closed (tradepath2c, ADR-091).

1. A forced exit read "the newest order was reduce-only and canceled unfilled": an old canceled PARTIAL reduction
   made the next must-close skip the quotes. It must be the closing order of this decision or the one before.
2. A strategy between its rebalance bars, or one whose equity is unknown, kept a symbol that left the universe
   (when D0 still had bars of it) and, with unknown equity, a dead-bar position too."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from quant_research.backtest.panel import PanelConfig
from quant_research.paper.feed import FeedWindow, newest_bar
from quant_research.paper.ledger import OrderIntent
from quant_research.paper.run import tick

from .test_feed_run import SYMBOLS, T0, H, M  # pyright: ignore[reportPrivateUsage]
from .test_forced_exit import BACK, ENTER, GONE_AT, D, _DeadFeed, _holding, _Paper  # pyright: ignore[reportPrivateUsage]
from .test_tick_review import GONE, _wide  # pyright: ignore[reportPrivateUsage]
from .test_tick_rules import _with_execution  # pyright: ignore[reportPrivateUsage]
from .test_tick_universe import _spans  # pyright: ignore[reportPrivateUsage]


def _decision_1h(now_ns: int) -> int:
    hourly = PanelConfig(H)
    return newest_bar(now_ns, hourly) + H + hourly.decision_delay_ns


def _canceled_reduction(paper: _Paper, share: float, decision_ns: int) -> None:
    """A reduce-only order of `share` of the GONE position, acknowledged and canceled without a fill."""
    held = paper.ledger.strategy_positions()[(paper.strategy.spec_hash, GONE)]
    side = "sell" if held > 0 else "buy"
    intent = OrderIntent(
        "old-cut", "run", paper.strategy.spec_hash, "binance", GONE, side, abs(held) * share, None, True, decision_ns
    )
    paper.ledger.submit(intent)
    paper.ledger.ack("old-cut", "old-cut")
    paper.ledger.cancel("old-cut", "test: no fill")


def test_an_old_canceled_partial_reduction_does_not_skip_the_quotes(tmp_path: Path) -> None:
    paper = _holding(tmp_path)
    _canceled_reduction(paper, 0.1, _decision_1h(BACK - H))  # the decision before: recent, but not a close
    paper.feed.dead = (GONE, GONE_AT)
    out = paper.run(BACK)
    assert "forced_exits" not in out and paper.open_gone() == 1 and paper.holds_gone()  # quotes first
    later = paper.run(BACK + 20 * M)
    assert "forced_exits" not in later and not paper.holds_gone()
    assert all(forced == 0 for _q, _p, _fee, forced, _side in paper.gone_fills())
    paper.ledger.close()


def test_an_old_canceled_full_close_does_not_skip_the_quotes(tmp_path: Path) -> None:
    paper = _holding(tmp_path)
    _canceled_reduction(paper, 1.0, _decision_1h(ENTER))  # a whole close, but of two decisions ago
    assert _decision_1h(ENTER) < _decision_1h(BACK) - H
    paper.feed.dead = (GONE, GONE_AT)
    out = paper.run(BACK)
    assert "forced_exits" not in out and paper.open_gone() == 1 and paper.holds_gone()
    paper.ledger.close()


def test_a_strategy_no_longer_approved_is_closed_and_forced_where_no_quote_fills(tmp_path: Path) -> None:
    paper = _holding(tmp_path)
    dropped = paper.strategy.spec_hash
    paper.strategy = _wide(paper.strategy, name="h-other")  # the holder is no longer among the approved
    paper.feed.no_quotes = (GONE, GONE_AT)
    first = paper.run(BACK)
    assert "forced_exits" not in first and paper.open_gone() >= 1  # its closing orders go to the quotes first
    second = paper.run(BACK + 20 * M)
    assert second["forced_exits"] == 1 and (dropped, GONE) not in paper.ledger.strategy_positions()
    assert [f[3] for f in paper.gone_fills()][-1] == 1
    assert paper.ledger.verify_chain() == (True, "ok") and paper.ledger.reconcile() == []
    paper.ledger.close()


def _off_schedule(paper: _Paper) -> None:
    """The holder gets a rebalance schedule on which BACK's decision is no rebalance bar."""
    bar = _decision_1h(BACK) // H
    k = 2 if bar % 2 else 3
    assert bar % k != 0
    paper.strategy = _with_execution(paper.strategy, paper.strategy.spec_hash, rebalance_bars=k)


def test_between_rebalance_bars_a_dead_bar_is_still_closed(tmp_path: Path) -> None:
    paper = _holding(tmp_path)
    _off_schedule(paper)
    paper.feed.dead = (GONE, GONE_AT)
    out = paper.run(BACK)
    assert out["off_schedule"] == [paper.strategy.spec_hash]
    assert [o.symbol for o in paper.ledger.open_orders()] == [GONE]  # the dead bar only: nothing else moves
    paper.ledger.close()


def test_between_rebalance_bars_a_symbol_that_left_is_closed_also_while_its_bars_go_on(tmp_path: Path) -> None:
    paper = _holding(tmp_path)
    _off_schedule(paper)
    # no member from GONE_AT on, but D0 still has bars of it (the symbol file is renewed later)
    paper.feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS if s != GONE] + [(GONE, T0 - D, GONE_AT)])
    out = paper.run(BACK)
    assert out["off_schedule"] == [paper.strategy.spec_hash]
    assert [o.symbol for o in paper.ledger.open_orders()] == [GONE]
    paper.ledger.close()


def test_a_strategy_with_unknown_equity_still_closes_a_dead_bar(tmp_path: Path) -> None:
    paper = _holding(tmp_path)
    h = paper.strategy.spec_hash
    paper.ledger.submit(OrderIntent("seed", "run", h, "binance", "SEEDUSDT", "buy", 1.0, None, False, ENTER))
    paper.ledger.ack("seed", "seed")
    paper.ledger.fill("seed", 1.0, 50.0, fee=0.0, liquidity="taker", at_ns=ENTER + 21 * M)
    paper.feed.dead = (GONE, GONE_AT)
    out = paper.run(BACK)
    assert out["equity_unknown"] == [h] and out["held_without_price"] == ["SEEDUSDT"]
    assert [o.symbol for o in paper.ledger.open_orders()] == [GONE]  # sized nothing, closed what must be closed
    paper.ledger.close()


def test_a_tick_that_decides_nothing_forces_nothing(tmp_path: Path) -> None:
    paper = _holding(tmp_path)
    paper.feed.dead = (GONE, GONE_AT)
    paper.feed.no_quotes = (GONE, GONE_AT)
    paper.run(BACK)
    assert paper.open_gone() == 1
    # a member without any kline: no strategy is decided at this tick, and its positions are left as they are
    paper.feed.spans = _spans([(s, T0 - D, None) for s in [*SYMBOLS, "NEWUSDT"]])
    out = paper.run(BACK + 20 * M)
    assert out["no_data"] == ["NEWUSDT"] and "forced_exits" not in out
    assert paper.holds_gone() and paper.open_gone() == 0  # the close was canceled; the forced exit waits
    paper.feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    assert paper.run(BACK + 21 * M)["forced_exits"] == 1 and not paper.holds_gone()
    paper.ledger.close()


def test_the_starting_capital_of_each_strategy_is_in_the_summary(tmp_path: Path) -> None:
    """It is `capital / strategies`: a change of the number of strategies moves every strategy's equity (ADR-091,
    a known difference), so every deciding tick says what it used."""
    paper = _holding(tmp_path)
    one = paper.run(BACK)
    other = _wide(paper.strategy, name="h-other")
    paper.clock["t"] = BACK + M
    two = tick(
        paper.settings,
        paper.cfg,
        paper.ledger,
        paper.policy,
        now_ns=BACK + M,
        symbols=None,
        strategies=[paper.strategy, other],
        feed=paper.feed,
    )
    assert one["capital_each"] == paper.cfg.capital and two["capital_each"] == paper.cfg.capital / 2
    paper.ledger.close()


class _LaggingFeed(_DeadFeed):
    """The lake shows quotes `lag` late, as in operation (about 61 to 71 minutes)."""

    lag = 65 * M

    def covers(self, window: FeedWindow) -> bool:
        return self.visible_until is not None and self.visible_until - self.lag >= window.last_ns


def test_a_cancel_seen_at_the_next_decision_still_forces_the_exit(tmp_path: Path) -> None:
    """Re-review: in operation the close of decision D is canceled only once the lake covers its fill window,
    which is inside decision D + 1h. The order of the decision before must count."""
    paper = _holding(tmp_path)
    paper.feed.__class__ = _LaggingFeed
    paper.feed.dead = (GONE, GONE_AT)
    paper.feed.no_quotes = (GONE, GONE_AT)
    first = paper.run(BACK)
    assert paper.open_gone() == 1 and first["must_close_pending"] == {paper.strategy.spec_hash: [GONE]}
    assert _decision_1h(BACK + 80 * M) == _decision_1h(BACK) + H  # the next decision
    later = paper.run(BACK + 80 * M)
    assert later["forced_exits"] == 1 and not paper.holds_gone() and "must_close_pending" not in later
    paper.ledger.close()


def test_a_position_that_must_be_closed_and_is_not_is_named_at_every_tick(tmp_path: Path) -> None:
    """Re-review: with a lake more than a decision late the close is canceled too late to count, and a new close
    goes out instead of the forced exit, again and again. Nothing showed that: now the summary names it."""
    paper = _holding(tmp_path)
    paper.feed.__class__ = _LaggingFeed
    _LaggingFeed.lag = 110 * M
    try:
        paper.feed.dead = (GONE, GONE_AT)
        paper.feed.no_quotes = (GONE, GONE_AT)
        for minutes in (0, 60, 120):
            out = paper.run(BACK + minutes * M)
            assert "forced_exits" not in out and paper.holds_gone()
            assert out["must_close_pending"] == {paper.strategy.spec_hash: [GONE]}
    finally:
        _LaggingFeed.lag = 65 * M
    paper.ledger.close()


def test_a_must_close_position_under_the_smallest_order_is_named(tmp_path: Path) -> None:
    """Re-review: below `min_notional` no order is planned, so no close is ever canceled and nothing is forced."""
    paper = _holding(tmp_path)
    paper.cfg = replace(paper.cfg, min_notional=1e12)
    paper.feed.dead = (GONE, GONE_AT)
    out = paper.run(BACK)
    assert paper.open_gone() == 0 and paper.holds_gone()
    assert out["must_close_pending"] == {paper.strategy.spec_hash: [GONE]}
    paper.ledger.close()
