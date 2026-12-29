"""The paper tick on D0's klines, the cases the tradepath2b review found (2026-12-29): a symbol that left the
universe, what the reader left out, a missing universe, short hours, a strategy laid down while a member has no
klines, a top-M strategy and a daily strategy through the whole tick."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from quant_research.paper.feed import FeedWindow, LakeFeed
from quant_research.paper.klines import KlineReport
from quant_research.paper.ledger import OrderIntent, PaperLedger, Side
from quant_research.paper.monitor import StrategyFill, daily_returns_from_fills
from quant_research.paper.run import Strategy, health_symbols, tick, universe_as_of
from quant_research.strategy.spec import StrategySpec

from .test_feed_run import NOW, SYMBOLS, T0, H, M, _FrameFeed, _paper_setup  # pyright: ignore[reportPrivateUsage]
from .test_tick_universe import _spans  # pyright: ignore[reportPrivateUsage]

D = 24 * H
GONE = SYMBOLS[2]


class _ReviewFeed(_FrameFeed):
    spans: pl.DataFrame | None = None
    ends: tuple[str, int] | None = None  # (symbol, the hour its klines end before)
    short: tuple[str, int, int] | None = None  # (symbol, hour, the minutes that hour holds)
    report: KlineReport = KlineReport()

    def members(self) -> pl.DataFrame | None:
        return self.spans

    def kline_report(self) -> KlineReport:
        return self.report

    def klines(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        out = super().klines(symbols, window)
        if self.ends is not None:
            out = out.filter(~((pl.col("symbol") == self.ends[0]) & (pl.col("event_ns") >= self.ends[1])))
        if self.short is not None:
            hit = (pl.col("symbol") == self.short[0]) & (pl.col("event_ns") == self.short[1])
            out = out.with_columns(pl.when(hit).then(self.short[2]).otherwise(pl.col("minutes")).alias("minutes"))
        return out


def _wide(strat: Strategy, name: str = "h-wide", **changes: object) -> Strategy:
    body = strat.spec.model_dump(mode="json")
    body["universe"] = {"selector": "pit_top_liquidity", "n": 3, "rebalance": "1d"}
    body["entry"]["long"]["args"][1], body["entry"]["short"]["args"][1] = -0.01, 0.01  # nearly every row has a view
    body.update(changes)
    return Strategy(name, StrategySpec.model_validate(body), "Paper")


def test_a_symbol_that_left_the_universe_does_not_delay_the_decision(tmp_path: Path) -> None:
    """Review finding 2: D0 stops collecting a symbol that left the universe, its old bars stay. The tick waited
    `settle_ns` for it at EVERY decision; only today's members are waited for."""
    settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path)
    wide = _wide(strat)
    feed = _ReviewFeed(q)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS[:2]] + [(GONE, T0 - D, T0 + 50 * H)])
    feed.ends = (GONE, T0 + 50 * H)
    decision = T0 + 99 * H + M
    now = decision + 2 * M  # inside the settle time
    clock["t"], feed.visible_until = now, now
    out = tick(settings, cfg, ledger, policy, now_ns=now, symbols=None, strategies=[wide], feed=feed)
    assert "waiting_bars" not in out and "stale" not in out
    assert out["decisions"] == {"h-wide": decision} and int(str(out["submitted"])) >= 1
    assert GONE not in {o.symbol for o in ledger.open_orders()}
    ledger.close()


def test_a_member_whose_bar_is_late_is_still_waited_for(tmp_path: Path) -> None:
    """The control of the test above: the same late bars of a symbol that IS a member today."""
    settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path)
    feed = _ReviewFeed(q)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    feed.ends = (GONE, T0 + 98 * H)
    now = T0 + 99 * H + 3 * M
    clock["t"], feed.visible_until = now, now
    out = tick(settings, cfg, ledger, policy, now_ns=now, symbols=None, strategies=[_wide(strat)], feed=feed)
    assert out["waiting_bars"] == 1 and out["stale"] == [GONE] and out["submitted"] == 0
    ledger.close()


def test_without_a_universe_the_tick_says_so(tmp_path: Path) -> None:
    """Review finding 6: no catalog (or no v2 span) and no symbol list was a tick that did nothing, in silence."""
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    feed = _ReviewFeed(q, visible_until=NOW)
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[strat], feed=feed)
    assert out["no_universe"] is True and out["submitted"] == 0 and "decisions" not in out
    feed.spans = _spans([])
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[strat], feed=feed)
    assert out["no_universe"] is True and "universe_as_of" not in out
    ledger.close()


def test_a_kline_file_that_could_not_be_read_stops_the_decision_and_is_named(tmp_path: Path) -> None:
    """Review finding 3 / audit M1: a truncated day file is a day of bars missing; the tick decided on."""
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    feed = _ReviewFeed(q, visible_until=NOW)
    feed.report = KlineReport(unreadable=("2026-01-03.jsonl.gz",), dropped=4, duplicates=2)
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[strat], feed=feed)
    assert out["klines_unreadable"] == ["2026-01-03.jsonl.gz"]
    assert (out["klines_dropped"], out["klines_duplicates"]) == (4, 2)
    assert out["submitted"] == 0 and "decisions" not in out and ledger.open_orders() == []
    ledger.close()


def test_dropped_rows_and_duplicates_are_reported_and_do_not_stop_the_decision(tmp_path: Path) -> None:
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    feed = _ReviewFeed(q, visible_until=NOW)
    feed.report = KlineReport(dropped=1, duplicates=60)
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[strat], feed=feed)
    assert (out["klines_dropped"], out["klines_duplicates"]) == (1, 60) and "klines_unreadable" not in out
    assert int(str(out["submitted"])) >= 1
    clean = _ReviewFeed(q, visible_until=NOW)
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[strat], feed=clean)
    assert not [k for k in out if k.startswith("klines_")]
    ledger.close()


def test_a_newest_hour_with_minutes_missing_is_named(tmp_path: Path) -> None:
    """Audit M1: an hour is fresh once its last minute is in; minutes missing inside it are said, not hidden."""
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    feed = _ReviewFeed(q, visible_until=NOW)
    feed.short = (GONE, T0 + 98 * H, 41)
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[strat], feed=feed)
    assert out["klines_short_hours"] == {GONE: 41}
    feed.short = (GONE, T0 + 90 * H, 41)  # an older hour: counted by nothing here
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[strat], feed=feed)
    assert "klines_short_hours" not in out
    ledger.close()


def test_the_summary_names_the_universes_newest_change() -> None:
    spans = _spans([("A", T0 - 40 * D, None), ("B", T0 - 40 * D, T0 - 9 * D), ("C", T0 - 9 * D, None)])
    assert universe_as_of(spans) == "2025-12-23"
    assert universe_as_of(_spans([])) is None and universe_as_of(None) is None


def test_the_tick_carries_the_universes_date(tmp_path: Path) -> None:
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    feed = _ReviewFeed(q, visible_until=NOW)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[strat], feed=feed)
    assert out["universe_as_of"] == "2025-12-31" and int(str(out["submitted"])) >= 1
    ledger.close()


def test_a_member_without_klines_stops_the_decisions_not_the_closing_of_a_laid_down_strategy(tmp_path: Path) -> None:
    """Review finding 8 (the plan: a member without data skips the DECISIONS): the position of a strategy that is
    no longer approved is still closed; the approved one is not decided and its position is left alone."""
    settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path)
    other = _wide(strat, "h-other")
    feed = _ReviewFeed(q, visible_until=NOW)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[strat, other], feed=feed)
    later = NOW + 20 * M
    clock["t"], feed.visible_until = later, later
    tick(settings, cfg, ledger, policy, now_ns=later, symbols=None, strategies=[strat, other], feed=feed)
    held = ledger.strategy_positions()
    mine = {s: qty for (h, s), qty in held.items() if h == strat.spec_hash and abs(qty) > 1e-12}
    theirs = {s for (h, s), qty in held.items() if h == "h-other" and abs(qty) > 1e-12}
    assert mine and theirs and ledger.open_orders() == []  # the precondition: both hold, nothing open

    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS] + [("NEWUSDT", T0 + 90 * H, None)])
    after = T0 + 100 * H + 3 * M  # the next hourly decision: a closing order of its own (a new client id)
    clock["t"], feed.visible_until = after, after
    out = tick(settings, cfg, ledger, policy, now_ns=after, symbols=None, strategies=[other], feed=feed)

    assert out["no_data"] == ["NEWUSDT"] and "decisions" not in out
    closing = {(o.symbol, o.qty if o.side == "buy" else -o.qty) for o in ledger.open_orders()}
    assert {s for s, _q in closing} == set(mine)  # only the laid-down strategy's symbols, each closed
    assert dict(closing) == pytest.approx({s: -qty for s, qty in mine.items()})
    ledger.close()


def test_a_top_30_strategy_holds_nothing_in_the_panels_first_month(tmp_path: Path) -> None:
    """The tick's top-M path with the catalog's spans (`apply_top_m`): the fixture's four days lie in one month,
    which has no earlier month to rank on, so the strategy is decided and holds nothing (the validator's panel
    rule); the same strategy judged on all members orders."""
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    feed = _ReviewFeed(q, visible_until=NOW)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    top = Strategy("h-top30", strat.spec, "Paper", top_m=30)
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[top], feed=feed)
    assert out["decisions"] == {"h-top30": T0 + 99 * H + M} and out["submitted"] == 0
    every = Strategy("h-all", strat.spec, "Paper")
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[every], feed=feed)
    assert int(str(out["submitted"])) >= 1
    ledger.close()


def test_a_daily_strategy_is_decided_at_the_days_end(tmp_path: Path) -> None:
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    body = strat.spec.model_dump(mode="json")
    body["timeframe"] = "1d"
    body["features"]["z"]["window"] = 2
    body["entry"]["long"]["args"][1], body["entry"]["short"]["args"][1] = -0.01, 0.01
    body["sizing"]["vol_window"] = 2
    daily = Strategy("h-1d", StrategySpec.model_validate(body), "Paper")
    feed = _ReviewFeed(q, visible_until=NOW)
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[daily], feed=feed)
    assert "unsupported" not in out
    assert out["decisions"] == {"h-1d": T0 + 4 * D + M}  # NOW = day 4, 03:30: the newest closed day is day 3
    assert int(str(out["submitted"])) >= 1 and ledger.open_orders()
    ledger.close()


def test_the_lake_feed_reports_what_its_reader_left_out(tmp_path: Path) -> None:
    feed = LakeFeed(tmp_path)
    assert feed.kline_report() == KlineReport()
    feed.klines(["AUSDT"], FeedWindow(T0, T0 + H))
    assert feed.kline_report() == KlineReport()


def test_a_held_symbol_that_left_the_universe_gets_a_closing_order_at_its_last_close(tmp_path: Path) -> None:
    """Re-review finding 2 (tradepath2b): a position in a symbol that is no member any more and has no fresh bar
    got no order (no price to size it with) and nothing named it; it was then named in `held_without_price`.
    Since tradepath2c it is closed: the order is sized at the last close the window holds for it
    (`tests/paper/test_forced_exit.py` follows that order to its fill, or to a forced exit)."""
    settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path)
    wide = _wide(strat)
    feed = _ReviewFeed(q, visible_until=NOW)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[wide], feed=feed)
    later = NOW + 20 * M
    clock["t"], feed.visible_until = later, later
    tick(settings, cfg, ledger, policy, now_ns=later, symbols=None, strategies=[wide], feed=feed)
    assert (wide.spec_hash, GONE) in ledger.strategy_positions() and ledger.open_orders() == []  # the precondition

    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS if s != GONE] + [(GONE, T0 - D, T0 + 99 * H)])
    feed.ends = (GONE, T0 + 99 * H)
    after = T0 + 100 * H + 3 * M
    clock["t"], feed.visible_until = after, after
    out = tick(settings, cfg, ledger, policy, now_ns=after, symbols=None, strategies=[wide], feed=feed)

    assert "held_without_price" not in out and "stale" not in out and "waiting_bars" not in out
    closing = [o for o in ledger.open_orders() if o.symbol == GONE]
    held = ledger.strategy_positions()[(wide.spec_hash, GONE)]
    assert len(closing) == 1 and closing[0].side == ("sell" if held > 0 else "buy")
    assert closing[0].qty == pytest.approx(abs(held), abs=1e-6)  # the whole position, to the quantity step
    ledger.close()


def test_the_health_check_reads_the_closes_of_every_symbol_a_traded_strategy_filled(tmp_path: Path) -> None:
    """Re-review finding 1: the daily check took the closes of the symbols HELD now, so a position opened and
    closed inside the window lost its holding P&L (`daily_returns_from_fills` skips a symbol without closes)."""
    day = 24 * H
    ledger = PaperLedger.open(tmp_path / "l.db", now_ns=lambda: T0)
    fills_in: list[tuple[str, str, str, Side, float, int]] = [
        ("a", "h", "GONEUSDT", "buy", 100.0, T0 + 12 * H),
        ("b", "h", "GONEUSDT", "sell", 50.0, T0 + 2 * day + 12 * H),
        ("c", "h", "KEPTUSDT", "buy", 10.0, T0 + 12 * H),
        ("d", "h-untraded", "ELSEUSDT", "buy", 10.0, T0 + 12 * H),
    ]
    for cid, spec_hash, symbol, side, price, at in fills_in:
        ledger.submit(OrderIntent(cid, "run", spec_hash, "binance", symbol, side, 10.0, None, False, at))
        ledger.ack(cid, cid)
        ledger.fill(cid, 10.0, price, fee=0.0, liquidity="taker", at_ns=at)
    assert {s for _h, s in ledger.strategy_positions()} == {"KEPTUSDT", "ELSEUSDT"}  # GONEUSDT is flat now

    names = health_symbols(ledger, ["h"])

    assert names == ["GONEUSDT", "KEPTUSDT"]
    closes = {
        T0: {"GONEUSDT": 100.0, "KEPTUSDT": 10.0},
        T0 + day: {"GONEUSDT": 60.0, "KEPTUSDT": 10.0},
        T0 + 2 * day: {"GONEUSDT": 50.0, "KEPTUSDT": 10.0},
    }
    fills = [StrategyFill(*f) for f in ledger.strategy_fills("h")]
    seen = {d: {s: c for s, c in row.items() if s in names} for d, row in closes.items()}
    assert daily_returns_from_fills(fills, seen, capital=1_000.0) == pytest.approx([-0.4, -0.1])
    ledger.close()
