"""The loop's daily health check as one function (tradepath2c): what it asks the feed for, when it runs, what it
returns. The wiring had no test (tradepath2b re-review): the loop called `health_symbols` inline."""

from __future__ import annotations

from pathlib import Path

import polars as pl

from quant_research.paper.feed import FeedWindow
from quant_research.paper.ledger import OrderIntent, PaperLedger
from quant_research.paper.run import DAY_NS, HEALTH_LOOKBACK_DAYS, PaperConfig, Strategy, daily_closes, run_health_check
from quant_research.strategy.spec import StrategySpec
from quant_research.strategy.templates import templates
from quant_research.validator.lifecycle import LifecycleLedger, Transition
from quant_research.validator.store import ValidatorStore

from .test_feed_run import T0, H, M, S, _FrameFeed, _quotes  # pyright: ignore[reportPrivateUsage]

DAYS = 12
NOW = T0 + DAYS * 24 * H + 70 * M  # 01:10 of day 12: the lake covers the whole of day 11


class _AskedFeed(_FrameFeed):
    """Records what the health check asks the bars for."""

    def __init__(self, quotes: pl.DataFrame) -> None:
        super().__init__(quotes, visible_until=None)
        self.asked: list[tuple[list[str], FeedWindow]] = []

    def bars(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        self.asked.append((list(symbols), window))
        return super().bars(symbols, window)


def test_the_health_check_asks_for_the_filled_symbols_runs_once_a_day_and_degrades_a_loser(tmp_path: Path) -> None:
    q = _quotes(["AAAUSDT", "BBBUSDT"], hours=24 * DAYS + 2, seed=8)
    q = q.filter(pl.col("received_ns") % (60 * S) == 0)  # one quote a minute is enough here
    feed = _AskedFeed(q)
    closes = daily_closes(feed.bars(["AAAUSDT"], FeedWindow(T0, NOW)), before_ns=T0 + DAYS * 24 * H)
    feed.asked.clear()
    clock = {"t": T0}
    ledger = PaperLedger.open(tmp_path / "l.db", now_ns=lambda: clock["t"])
    for d in range(DAYS - 1):  # every day: buy 5 % above the day's close, a steady loss the check must catch
        t = T0 + d * 24 * H + 12 * H
        clock["t"] = t
        for cid, spec_hash, symbol in ((f"a{d}", "h", "AAAUSDT"), (f"b{d}", "h-other", "BBBUSDT")):
            ledger.submit(OrderIntent(cid, "run", spec_hash, "binance", symbol, "buy", 1.0, None, False, t))
            ledger.ack(cid, cid)
            price = closes[T0 + d * 24 * H]["AAAUSDT"] * 1.05
            ledger.fill(cid, 1.0, price, fee=0.0, liquidity="taker", at_ns=t)
    store = ValidatorStore.open(tmp_path / "v.db")
    try:
        lifecycle = LifecycleLedger(store.conn, now_ns=lambda: 1)
        lifecycle.move(Transition("h", None, "Candidate", "s", "trial:1", "research"))
        lifecycle.move(Transition("h", "Candidate", "Validated", "v", "verdict:1", "validator"))
        lifecycle.move(Transition("h", "Validated", "Paper", "p", "paper:x", "paper"))
        spec = StrategySpec.model_validate(templates()["trend"].model_dump(mode="json"))
        traded = [Strategy("h", spec, "Paper", expected=(0.0005, 0.002))]
        cfg = PaperConfig("paper-test", capital=1_000.0)

        day = run_health_check(feed, ledger, lifecycle, traded, cfg, now_ns=NOW, last_day=None)

        assert day == NOW // DAY_NS and lifecycle.state("h") == "Degraded"
        # the closes of the symbols the CHECKED strategy filled, over the health window: not the other strategy's
        assert feed.asked == [(["AAAUSDT"], FeedWindow(NOW - HEALTH_LOOKBACK_DAYS * DAY_NS, NOW))]
        again = run_health_check(feed, ledger, lifecycle, traded, cfg, now_ns=NOW + M, last_day=day)
        assert again == day and len(feed.asked) == 1  # once a day: nothing is read again
    finally:
        store.close()
        ledger.close()


def test_the_health_check_waits_while_the_lake_does_not_cover_yesterday(tmp_path: Path) -> None:
    q = _quotes(["AAAUSDT"], hours=2, seed=8)  # the lake ends long before yesterday's last hour
    feed = _AskedFeed(q)
    ledger = PaperLedger.open(tmp_path / "l.db", now_ns=lambda: T0)
    store = ValidatorStore.open(tmp_path / "v.db")
    try:
        lifecycle = LifecycleLedger(store.conn, now_ns=lambda: 1)
        cfg = PaperConfig("paper-test")
        assert run_health_check(feed, ledger, lifecycle, [], cfg, now_ns=NOW, last_day=None) is None
        assert run_health_check(feed, ledger, lifecycle, [], cfg, now_ns=NOW, last_day=7) == 7  # kept as it was
        assert feed.asked == []
    finally:
        store.close()
        ledger.close()
