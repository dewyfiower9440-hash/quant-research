"""The paper tick's universe (tradepath2b): the catalog's v2 member spans, members without klines, and the
lake feed's own reads of the catalog and of D0's kline files."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import polars as pl

from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog, Instrument
from quant_research.catalog.universe_load import PIT_RULE_V1, PIT_RULE_V2
from quant_research.d0 import store
from quant_research.paper.feed import FeedWindow, LakeFeed
from quant_research.paper.klines import FORWARD_SOURCE, KLINE_COLUMNS
from quant_research.paper.run import members_at, tick, universe_symbols

from .test_feed_run import NOW, SYMBOLS, T0, H, _FrameFeed, _paper_setup  # pyright: ignore[reportPrivateUsage]

D = 24 * H


def _spans(rows: Sequence[tuple[str, int, int | None]]) -> pl.DataFrame:
    return pl.DataFrame(
        {"symbol": [r[0] for r in rows], "from_ns": [r[1] for r in rows], "to_ns": [r[2] for r in rows]},
        schema={"symbol": pl.String, "from_ns": pl.Int64, "to_ns": pl.Int64},
    )


class _MemberFeed(_FrameFeed):
    spans: pl.DataFrame | None = None

    def members(self) -> pl.DataFrame | None:
        return self.spans


def test_universe_symbols_are_the_members_of_the_window_and_members_at_those_of_one_time() -> None:
    spans = _spans([("A", 0, None), ("B", 0, 10), ("C", 20, 30), ("D", 40, None), ("B", 25, None)])
    assert universe_symbols(spans, 12, 35) == ["A", "B", "C"]  # B again from 25; D only after the window
    assert universe_symbols(spans, 10, 19) == ["A"]  # a span ends AT its to_ns
    assert universe_symbols(None, 0, 10) == []
    assert (
        members_at(spans, 9) == {"A", "B"}
        and members_at(spans, 10) == {"A"}
        and members_at(spans, 40) == {"A", "B", "D"}
    )


def test_without_a_symbol_list_the_tick_trades_the_catalogs_members(tmp_path: Path) -> None:
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    feed = _MemberFeed(q, visible_until=NOW)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS] + [("OLDUSDT", T0 - 300 * D, T0 - 200 * D)])
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[strat], feed=feed)
    assert "no_data" not in out and int(str(out["submitted"])) >= 1
    assert {o.symbol for o in ledger.open_orders()} <= set(SYMBOLS)
    ledger.close()


def test_a_current_member_without_klines_stops_the_decision_and_is_named(tmp_path: Path) -> None:
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    feed = _MemberFeed(q, visible_until=NOW)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS] + [("NEWUSDT", T0 + 90 * H, None)])
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[strat], feed=feed)
    assert out["no_data"] == ["NEWUSDT"] and out["submitted"] == 0 and ledger.open_orders() == []
    ledger.close()


def test_a_past_member_without_klines_does_not_stop_the_decision(tmp_path: Path) -> None:
    """D0 collects today's members only: a symbol that left the universe inside the lookback has no klines. It is
    no member now, so nothing is waited for (its absence from the past rows is a disclosed difference)."""
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    feed = _MemberFeed(q, visible_until=NOW)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS] + [("GONEUSDT", T0 - D, T0 + 50 * H)])
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[strat], feed=feed)
    assert "no_data" not in out and int(str(out["submitted"])) >= 1
    ledger.close()


def test_a_symbol_outside_its_member_span_gets_no_weight(tmp_path: Path) -> None:
    """`assemble(..., members=)`: the top symbol by volume is no member at the newest decision, so the selection
    passes it by, exactly as the backtest's panel does."""
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    body = strat.spec.model_dump(mode="json")
    body["entry"]["long"]["args"][1], body["entry"]["short"]["args"][1] = -0.01, 0.01
    body["universe"] = {"selector": "pit_top_liquidity", "n": 3, "rebalance": "1d"}
    from quant_research.paper.run import Strategy
    from quant_research.strategy.spec import StrategySpec

    wide = Strategy("h-wide", StrategySpec.model_validate(body), "Paper")
    feed = _MemberFeed(q, visible_until=NOW)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS[:2]] + [(SYMBOLS[2], T0 - D, T0 + 97 * H)])
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[wide], feed=feed)
    assert int(str(out["submitted"])) >= 1
    assert SYMBOLS[2] not in {o.symbol for o in ledger.open_orders()}
    ledger.close()


def test_the_lake_feed_reads_universe_v2_spans_from_the_catalog_and_none_without_one(tmp_path: Path) -> None:
    assert LakeFeed(tmp_path).members() is None
    (tmp_path / "meta").mkdir()
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    a = catalog.add_instrument(Instrument("binance", "AUSDT", "A", "USDT", "usdm_perp"))
    b = catalog.add_instrument(Instrument("binance", "BUSDT", "B", "USDT", "usdm_perp"))
    catalog.add_membership(a, PIT_RULE_V2, from_ns=10, to_ns=None)
    catalog.add_membership(b, PIT_RULE_V2, from_ns=20, to_ns=30)
    catalog.add_membership(b, PIT_RULE_V1, from_ns=1, to_ns=None)  # another rule's span is not read
    catalog.conn.commit()
    catalog.close()
    spans = LakeFeed(tmp_path).members()
    assert spans is not None
    assert sorted(spans.rows()) == [("AUSDT", 10, None), ("BUSDT", 20, 30)]


def test_the_lake_feed_reads_hourly_klines_from_the_d0_folder_up_to_the_windows_end(tmp_path: Path) -> None:
    rows = [
        [(T0 + k * 60 * 10**9) // 10**6, "1.0", "2.0", "0.5", "1.5", "3.0", 0, "4.5", 1, "1.0", "2.0", "0"]
        for k in range(120)
    ]
    payload = {"symbol": "AUSDT", "interval": "1m", "columns": list(KLINE_COLUMNS), "rows": rows}
    record = store.Record(T0 + 2 * H + 80 * 10**9, 1.0, False, None, payload)  # type: ignore[arg-type]
    store.write_part(tmp_path / "d0", FORWARD_SOURCE, "test", [record], now_ns=T0 + 2 * H + 80 * 10**9)
    feed = LakeFeed(tmp_path)
    out = feed.klines(["AUSDT", "BUSDT"], FeedWindow(T0, T0 + 3 * H))
    assert out["event_ns"].to_list() == [T0, T0 + H] and out["minutes"].to_list() == [60, 60]
    assert out["quote_volume"].to_list() == [270.0, 270.0]
    assert feed.klines(["AUSDT"], FeedWindow(T0, T0 + 2 * H)).is_empty()  # received after this window's end
