"""Forced exits of the paper process (tradepath2c, ADR-091): a position that must be closed (its newest bar is
dead, or its symbol left the universe) and that no quote can fill is closed in the ledger at the last close the
window holds, for the backtest's forced-exit cost, and marked `forced`. Quotes come first: a forced exit is the
last resort. Also the ledger migration that adds the mark."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import polars as pl
import pytest

from quant_research.adapters.sqlite import connect, migrate, migrations, split_sql
from quant_research.backtest.costs import CostModel
from quant_research.backtest.engines import forced_exit_rate
from quant_research.config import Settings
from quant_research.paper.feed import FeedWindow
from quant_research.paper.ledger import OrderIntent, PaperLedger
from quant_research.paper.run import PaperConfig, Strategy, tick
from quant_research.risk.policy import PolicyStore

from .test_feed_run import SYMBOLS, T0, H, M, _paper_setup, _quotes  # pyright: ignore[reportPrivateUsage]
from .test_tick_review import GONE, _ReviewFeed, _wide  # pyright: ignore[reportPrivateUsage]
from .test_tick_universe import _spans  # pyright: ignore[reportPrivateUsage]

D = 24 * H
ENTER = T0 + 99 * H + 30 * M  # the strategy enters here, its orders fill by ENTER + 20 min
GONE_AT = T0 + 100 * H  # from here on GONE has no bar (or a dead bar) and, in the tests that say so, no quote
BACK = T0 + 101 * H + 3 * M  # the first decision after that


class _DeadFeed(_ReviewFeed):
    dead: tuple[str, int] | None = None  # (symbol, the hour from which its bars traded nothing)
    no_quotes: tuple[str, int] | None = None  # (symbol, the time from which the fill engine sees no quote of it)

    def klines(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        out = super().klines(symbols, window)
        if self.dead is not None:
            hit = (pl.col("symbol") == self.dead[0]) & (pl.col("event_ns") >= self.dead[1])
            out = out.with_columns(
                [
                    pl.when(hit).then(0.0).otherwise(pl.col(c)).alias(c)
                    for c in ("volume", "quote_volume", "taker_buy_quote_volume")
                ]
            )
        return out

    def quotes(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        out = super().quotes(symbols, window)
        if self.no_quotes is not None:
            out = out.filter(~((pl.col("symbol") == self.no_quotes[0]) & (pl.col("received_ns") >= self.no_quotes[1])))
        return out


@dataclass
class _Paper:
    settings: Settings
    ledger: PaperLedger
    policy: PolicyStore
    strategy: Strategy
    cfg: PaperConfig
    feed: _DeadFeed
    clock: dict[str, int]

    def run(self, now: int) -> dict[str, object]:
        self.clock["t"], self.feed.visible_until = now, now
        return tick(
            self.settings,
            self.cfg,
            self.ledger,
            self.policy,
            now_ns=now,
            symbols=None,
            strategies=[self.strategy],
            feed=self.feed,
        )

    def gone_fills(self) -> list[tuple[float, float, float, int, str]]:
        """(qty, price, fee, forced, side) of GONE's fills, oldest first."""
        return [
            (float(q), float(p), float(fee), int(forced), str(side))
            for q, p, fee, forced, side in self.ledger.conn.execute(
                "select f.qty, f.price, f.fee, f.forced, o.side from fill f join order_ o using (client_id) "
                "where o.symbol = ? order by f.fill_id",
                (GONE,),
            )
        ]

    def holds_gone(self) -> bool:
        return (self.strategy.spec_hash, GONE) in self.ledger.strategy_positions()

    def open_gone(self) -> int:
        return len([o for o in self.ledger.open_orders() if o.symbol == GONE])


def _holding(tmp_path: Path) -> _Paper:
    """A strategy that holds GONE at ENTER + 20 min, on 103 hours of quotes."""
    settings, ledger, policy, strat, cfg, _q, clock = _paper_setup(tmp_path)
    feed = _DeadFeed(_quotes(SYMBOLS, hours=103, seed=3), visible_until=ENTER)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    paper = _Paper(settings, ledger, policy, _wide(strat), cfg, feed, clock)
    paper.run(ENTER)
    paper.run(ENTER + 20 * M)
    assert paper.holds_gone() and ledger.open_orders() == []  # the precondition of every test below
    return paper


def _leaves(feed: _DeadFeed) -> None:
    """GONE is no member from GONE_AT on and D0 collects no bar of it any more."""
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS if s != GONE] + [(GONE, T0 - D, GONE_AT)])
    feed.ends = (GONE, GONE_AT)


def test_a_symbol_that_left_the_universe_is_closed_at_quotes_when_it_has_them(tmp_path: Path) -> None:
    paper = _holding(tmp_path)
    _leaves(paper.feed)
    first = paper.run(BACK)
    assert "held_without_price" not in first  # priced at the last close the window holds
    assert paper.open_gone() == 1  # an ordinary reduce-only order: quotes come first
    later = paper.run(BACK + 20 * M)
    assert "forced_exits" not in first and "forced_exits" not in later
    assert not paper.holds_gone()
    assert all(forced == 0 for _q, _p, _fee, forced, _side in paper.gone_fills())
    paper.ledger.close()


def test_a_symbol_that_left_the_universe_without_quotes_is_closed_at_its_last_close(tmp_path: Path) -> None:
    paper = _holding(tmp_path)
    held = paper.ledger.strategy_positions()[(paper.strategy.spec_hash, GONE)]
    _leaves(paper.feed)
    paper.feed.no_quotes = (GONE, GONE_AT)
    first = paper.run(BACK)
    assert "forced_exits" not in first and paper.open_gone() == 1  # quotes are tried first
    second = paper.run(BACK + 20 * M)  # the order's whole window passed without a quote: canceled, then forced
    assert second["forced_exits"] == 1 and not paper.holds_gone() and paper.open_gone() == 0
    qty, price, fee, forced, side = paper.gone_fills()[-1]
    bars = paper.feed.klines([GONE], FeedWindow(T0, BACK + 20 * M)).sort("event_ns")
    assert forced == 1 and side == ("sell" if held > 0 else "buy") and qty == pytest.approx(abs(held), rel=1e-12)
    assert price == float(bars["close"][-1])  # the last close the window holds, carried
    assert fee == pytest.approx(qty * price * forced_exit_rate(CostModel(), "L1"), rel=1e-12)
    assert paper.ledger.verify_chain() == (True, "ok") and paper.ledger.reconcile() == []
    third = paper.run(BACK + 21 * M)
    assert "forced_exits" not in third and "held_without_price" not in third  # closed once: nothing left to close
    assert len([f for f in paper.gone_fills() if f[3] == 1]) == 1
    paper.ledger.close()


def test_a_dead_bar_without_quotes_is_closed_at_the_carried_close(tmp_path: Path) -> None:
    """GONE stays a member and its bars go on, but they trade nothing and no quote fills its closing order."""
    paper = _holding(tmp_path)
    paper.feed.dead = (GONE, GONE_AT)
    paper.feed.no_quotes = (GONE, GONE_AT)
    first = paper.run(BACK)
    assert paper.open_gone() == 1 and "forced_exits" not in first  # target 0 on a dead bar: an order, quotes first
    second = paper.run(BACK + 20 * M)
    assert second["forced_exits"] == 1 and not paper.holds_gone()
    _qty, _price, fee, forced, _side = paper.gone_fills()[-1]
    assert forced == 1 and fee > 0
    paper.ledger.close()


def test_a_dead_bar_with_quotes_is_closed_at_them(tmp_path: Path) -> None:
    paper = _holding(tmp_path)
    paper.feed.dead = (GONE, GONE_AT)
    paper.run(BACK)
    assert paper.open_gone() == 1
    later = paper.run(BACK + 20 * M)
    assert "forced_exits" not in later and not paper.holds_gone()
    assert all(forced == 0 for _q, _p, _fee, forced, _side in paper.gone_fills())
    paper.ledger.close()


def test_a_held_symbol_without_any_bar_stays_and_is_named(tmp_path: Path) -> None:
    """No close in the window at all: nothing to close it at. It is named, and its strategy sizes nothing."""
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    wide = _wide(strat)
    ledger.submit(OrderIntent("seed", "run", wide.spec_hash, "binance", "SEEDUSDT", "buy", 1.0, None, False, ENTER))
    ledger.ack("seed", "seed")
    ledger.fill("seed", 1.0, 50.0, fee=0.0, liquidity="taker", at_ns=ENTER - H)
    feed = _DeadFeed(q, visible_until=ENTER)
    out = tick(settings, cfg, ledger, policy, now_ns=ENTER, symbols=SYMBOLS, strategies=[wide], feed=feed)
    assert out["held_without_price"] == ["SEEDUSDT"] and out["equity_unknown"] == [wide.spec_hash]
    assert "forced_exits" not in out and (wide.spec_hash, "SEEDUSDT") in ledger.strategy_positions()
    assert not any(o.symbol == "SEEDUSDT" for o in ledger.open_orders())
    ledger.close()


def test_the_ledger_marks_a_forced_fill_and_leaves_an_ordinary_one_as_it_was(tmp_path: Path) -> None:
    ledger = PaperLedger.open(tmp_path / "l.db", now_ns=lambda: T0)
    for cid, forced in (("a", False), ("b", True)):
        ledger.submit(OrderIntent(cid, "run", "h", "binance", "AAAUSDT", "buy", 1.0, None, False, T0))
        ledger.ack(cid, cid)
        ledger.fill(cid, 1.0, 10.0, fee=0.0, liquidity="taker", at_ns=T0, forced=forced)
    assert [int(f) for (f,) in ledger.conn.execute("select forced from fill order by fill_id")] == [0, 1]
    payloads = [json.loads(p) for (p,) in ledger.conn.execute("select payload_json from journal where kind = 'fill'")]
    assert "forced" not in payloads[0]  # an ordinary fill's journal entry (and so its hash) is what it always was
    assert payloads[1]["forced"] is True
    assert ledger.verify_chain() == (True, "ok")
    ledger.close()


def test_the_migration_adds_the_mark_to_a_ledger_that_has_fills(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = connect(path)
    first = dict(migrations("quant_research.paper"))[1]
    for statement in split_sql(first):
        conn.execute(statement)
    conn.execute("pragma user_version = 1")
    conn.execute(
        "insert into order_(client_id, run_id, spec_hash, venue, symbol, side, qty, state, filled_qty, decision_ns, "
        "created_ns, updated_ns) values ('a', 'run', 'h', 'binance', 'AAAUSDT', 'buy', 1.0, 'FILLED', 1.0, 0, 0, 0)"
    )
    conn.execute(
        "insert into fill(client_id, qty, price, fee, at_ns, liquidity) values ('a', 1.0, 10.0, 0.0, 0, 'taker')"
    )
    conn.commit()

    migrate(conn, "quant_research.paper")

    assert int(conn.execute("pragma user_version").fetchone()[0]) >= 2
    assert [int(f) for (f,) in conn.execute("select forced from fill")] == [0]  # an old fill was never forced
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("update fill set forced = 1")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "insert into fill(client_id, qty, price, fee, at_ns, liquidity, forced) "
            "values ('a', 1.0, 1.0, 0.0, 0, 'taker', 2)"
        )
    conn.close()
    ledger = PaperLedger.open(path, now_ns=lambda: T0)  # the migrated ledger opens and its chain holds
    assert ledger.verify_chain() == (True, "ok")
    ledger.close()
