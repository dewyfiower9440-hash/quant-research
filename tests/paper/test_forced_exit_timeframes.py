"""Forced exits of 4h and 1d strategies (tradepath2d; the tradepath2c tests were hourly only): the dead bar is
the strategy's OWN bar, and "the decision before" is one bar of ITS timeframe back."""

from __future__ import annotations

from pathlib import Path

import pytest

from quant_research.paper.feed import FeedWindow
from quant_research.paper.run import PaperConfig, Strategy
from quant_research.strategy.spec import StrategySpec

from .test_feed_run import SYMBOLS, T0, H, M, _paper_setup, _quotes  # pyright: ignore[reportPrivateUsage]
from .test_forced_exit import _DeadFeed, _Paper  # pyright: ignore[reportPrivateUsage]
from .test_tick_review import GONE, _wide  # pyright: ignore[reportPrivateUsage]
from .test_tick_universe import _spans  # pyright: ignore[reportPrivateUsage]

D = 24 * H
ENTER = T0 + 168 * H + 30 * M  # the decision at 168:01 is one of every timeframe (a UTC midnight)
GONE_AT = T0 + 168 * H


class _LateFeed(_DeadFeed):
    lag = 0

    def covers(self, window: FeedWindow) -> bool:
        return self.visible_until is not None and self.visible_until - self.lag >= window.last_ns


def _holding(tmp_path: Path, timeframe: str) -> _Paper:
    settings, ledger, policy, strat, cfg, _q, clock = _paper_setup(tmp_path)
    body = _wide(strat).spec.model_dump(mode="json")
    body["timeframe"] = timeframe
    body["features"]["z"]["window"] = 3  # warm inside the 8-day window, also on daily bars
    body["sizing"] = {**body["sizing"], "vol_window": 3}
    strategy = Strategy(f"h-{timeframe}", StrategySpec.model_validate(body), "Paper")
    cfg = PaperConfig(cfg.run_id, capital=cfg.capital, lookback_days=8, latency_ns=cfg.latency_ns, max_wait_ns=5 * M)
    feed = _LateFeed(_quotes(SYMBOLS, hours=200, seed=3), visible_until=ENTER)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    paper = _Paper(settings, ledger, policy, strategy, cfg, feed, clock)
    paper.run(ENTER)
    paper.run(ENTER + 20 * M)
    assert paper.holds_gone() and ledger.open_orders() == []
    return paper


@pytest.mark.parametrize(("timeframe", "bar"), [("4h", 4 * H), ("1d", D)])
def test_a_dead_bar_of_a_longer_timeframe_is_forced_at_its_own_decision(
    tmp_path: Path, timeframe: str, bar: int
) -> None:
    paper = _holding(tmp_path, timeframe)
    paper.feed.dead = (GONE, GONE_AT)
    paper.feed.no_quotes = (GONE, GONE_AT)
    early = paper.run(GONE_AT + H + 3 * M)  # the strategy's bar is not closed yet: no new decision, nothing to do
    assert "forced_exits" not in early and paper.open_gone() == 0 and paper.holds_gone()
    back = GONE_AT + bar + 3 * M
    first = paper.run(back)
    assert paper.open_gone() == 1 and "forced_exits" not in first  # quotes first
    assert first["must_close_pending"] == {paper.strategy.spec_hash: [GONE]}
    second = paper.run(back + 20 * M)
    assert second["forced_exits"] == 1 and not paper.holds_gone()
    assert paper.gone_fills()[-1][3] == 1
    paper.ledger.close()


@pytest.mark.parametrize(("timeframe", "bar"), [("4h", 4 * H)])
def test_the_decision_before_is_one_bar_of_the_strategys_timeframe_back(
    tmp_path: Path, timeframe: str, bar: int
) -> None:
    """A lake more than three hours late: the close of decision D is canceled inside decision D + 4h. For an
    hourly strategy that is too late to count; for this one it is the decision before, and the exit is forced."""
    paper = _holding(tmp_path, timeframe)
    assert isinstance(paper.feed, _LateFeed)
    paper.feed.lag = 200 * M
    paper.feed.dead = (GONE, GONE_AT)
    paper.feed.no_quotes = (GONE, GONE_AT)
    back = GONE_AT + bar + 3 * M
    first = paper.run(back)
    assert paper.open_gone() == 1
    waiting = paper.run(back + 60 * M)  # the lake does not cover the order's window yet
    assert "forced_exits" not in waiting and paper.open_gone() == 1 and "forced_exits" not in first
    later = paper.run(back + bar)  # the next decision of the strategy: the cancel is seen now
    assert later["forced_exits"] == 1 and not paper.holds_gone() and "must_close_pending" not in later
    paper.ledger.close()
