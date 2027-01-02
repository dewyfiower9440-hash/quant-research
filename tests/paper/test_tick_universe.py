"""The paper tick's universe (tradepath2b): the catalog's v3 member spans (v2 before univ3b),
members without klines, and the
lake feed's own reads of the catalog and of D0's kline files."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from quant_research.catalog import universe_v3
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog, Instrument
from quant_research.catalog.universe_load import PIT_RULE_V1, PIT_RULE_V2, PIT_RULE_V3, load_universe_v3
from quant_research.d0 import store
from quant_research.paper.feed import SYMBOLS_FILE, FeedWindow, LakeFeed, symbols_rule_problem, universe_stale_problem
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


def test_the_lake_feed_reads_universe_v3_spans_from_the_catalog_and_none_without_one(tmp_path: Path) -> None:
    assert LakeFeed(tmp_path).members() is None
    (tmp_path / "meta").mkdir()
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    a = catalog.add_instrument(Instrument("binance", "AUSDT", "A", "USDT", "usdm_perp"))
    b = catalog.add_instrument(Instrument("binance", "BUSDT", "B", "USDT", "usdm_perp"))
    catalog.add_membership(a, PIT_RULE_V3, from_ns=10, to_ns=None)
    catalog.add_membership(b, PIT_RULE_V3, from_ns=20, to_ns=30)
    catalog.add_membership(b, PIT_RULE_V1, from_ns=1, to_ns=None)  # another rule's span is not read
    catalog.add_membership(a, PIT_RULE_V2, from_ns=2, to_ns=None)  # v2's neither, since univ3b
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


# --- univ3b (ADR-096): rule v3, and no decision on rows that are not the rule's, too old or not collected ---


def _day_ns(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp()) * 10**9


@pytest.mark.parametrize(
    ("as_of", "now", "stale"),
    [
        ("2026-12-31", "2027-01-02", False),  # last month's end
        ("2026-12-31", "2027-01-31T23:59:59", False),
        ("2026-12-31", "2027-02-10T23:59:59", False),  # through the 10th the month before is enough
        ("2026-12-31", "2027-02-11", True),
        ("2026-12-30", "2027-01-11", True),  # a day short of the month's end
        ("2026-11-30", "2027-01-10", False),
        ("2026-11-30", "2027-01-11", True),
        ("2027-01-31", "2027-03-05", False),  # February's end is not needed before the 11th
        ("2027-02-27", "2027-03-11", True),
        ("2027-02-28", "2027-03-11", False),
    ],
)
def test_a_v3_load_is_stale_when_it_does_not_reach_last_months_end(as_of: str, now: str, stale: bool) -> None:
    problem = universe_stale_problem(as_of, _day_ns(now))
    assert (problem is not None) is stale
    if problem is not None:
        assert as_of in problem and "tools/universe_v3.py" in problem


def test_an_as_of_that_is_no_day_is_stale_not_a_crash() -> None:
    assert "not a day" in str(universe_stale_problem("None", _day_ns("2027-01-02")))


def test_the_collectors_symbols_file_must_name_rule_v3(tmp_path: Path) -> None:
    path = tmp_path / "universe-symbols.json"
    assert "cannot be read" in str(symbols_rule_problem(path))
    path.write_text("{not json", encoding="utf-8")
    assert "cannot be read" in str(symbols_rule_problem(path))
    path.write_text(json.dumps({"rule": PIT_RULE_V2, "symbols": ["AUSDT"]}), encoding="utf-8")
    assert PIT_RULE_V2 in str(symbols_rule_problem(path))
    path.write_text(json.dumps(["AUSDT"]), encoding="utf-8")
    assert "None" in str(symbols_rule_problem(path))
    path.write_text(json.dumps({"rule": PIT_RULE_V3, "symbols": ["AUSDT"]}), encoding="utf-8")
    assert symbols_rule_problem(path) is None


def _v3_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, as_of: str = "2026-12-31") -> Path:
    """A data root whose catalog holds v3 rows a load recorded, pinned as the rule's past, and a v3 symbols file."""
    (tmp_path / "meta").mkdir()
    (tmp_path / "run").mkdir()
    spans: dict[str, list[universe_v3.Span]] = {"AUSDT": [(10, None)], "BUSDT": [(20, 30)]}
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    load_universe_v3(catalog, spans, loaded_until_ns=None)
    b = catalog.conn.execute("select instrument_id from instrument where venue_symbol = 'BUSDT'").fetchone()[0]
    catalog.add_membership(int(b), PIT_RULE_V2, from_ns=1, to_ns=None)  # another rule's span is not read
    catalog.conn.commit()
    catalog.close()
    record = {
        "as_of": as_of,
        "exclusions_sha256": universe_v3.EXCLUSIONS_SHA256_V3,
        "rows_sha256": universe_v3.rows_sha256(spans),
    }
    (tmp_path / universe_v3.LOADED_FILE).write_text(json.dumps(record), encoding="utf-8")
    (tmp_path / SYMBOLS_FILE).write_text(json.dumps({"rule": PIT_RULE_V3, "symbols": ["AUSDT"]}), encoding="utf-8")
    monkeypatch.setattr(
        universe_v3, "V3_PAST_SHA256", universe_v3.past_rows_sha256(spans, universe_v3.V3_PAST_UNTIL_NS)
    )
    return tmp_path


def test_the_lake_feed_reads_universe_v3_spans_and_finds_nothing_wrong_with_a_recorded_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert LakeFeed(tmp_path).universe_problems(_day_ns("2027-01-02")) == {}  # no catalog: the tick says no_universe
    root = _v3_root(tmp_path, monkeypatch)
    spans = LakeFeed(root).members()
    assert spans is not None and sorted(spans.rows()) == [("AUSDT", 10, None), ("BUSDT", 20, 30)]
    assert LakeFeed(root).universe_problems(_day_ns("2027-01-02")) == {}


def test_the_lake_feed_names_a_stale_load_and_another_rules_symbols_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _v3_root(tmp_path, monkeypatch)
    late = LakeFeed(root).universe_problems(_day_ns("2027-02-11"))
    assert list(late) == ["universe_stale"] and "2026-12-31" in late["universe_stale"]
    (root / SYMBOLS_FILE).write_text(json.dumps({"rule": PIT_RULE_V2, "symbols": ["AUSDT"]}), encoding="utf-8")
    both = LakeFeed(root).universe_problems(_day_ns("2027-02-11"))
    assert sorted(both) == ["universe_stale", "universe_symbols_mismatch"]
    (root / SYMBOLS_FILE).unlink()
    assert list(LakeFeed(root).universe_problems(_day_ns("2027-01-02"))) == ["universe_symbols_mismatch"]


def test_the_lake_feed_refuses_rows_that_are_not_the_pinned_past_or_the_recorded_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _v3_root(tmp_path, monkeypatch)
    now = _day_ns("2027-01-02")
    monkeypatch.setattr(universe_v3, "V3_PAST_SHA256", "0" * 64)
    assert "not the pinned ones" in LakeFeed(root).universe_problems(now)["universe_invalid"]
    monkeypatch.undo()
    root2 = tmp_path / "second"
    root2.mkdir()
    root2 = _v3_root(root2, monkeypatch)
    (root2 / universe_v3.LOADED_FILE).unlink()
    invalid = LakeFeed(root2).universe_problems(now)
    assert list(invalid) == ["universe_invalid"] and "no readable record" in invalid["universe_invalid"]


@pytest.mark.parametrize("key", ["universe_invalid", "universe_stale", "universe_symbols_mismatch"])
def test_the_tick_decides_nothing_while_the_universe_is_held_and_says_why(tmp_path: Path, key: str) -> None:
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    feed = _MemberFeed(q, visible_until=NOW)
    feed.spans = _spans([(s, T0 - D, None) for s in SYMBOLS])
    feed.universe_hold = {key: "why"}
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[strat], feed=feed)
    assert out[key] == "why" and out["submitted"] == 0 and ledger.open_orders() == []
    assert "capital_each" not in out and "equity" not in out
    # rows that are not the rule's stop every step; a universe only too old still walks the strategy for the rules
    # of what it holds (nothing here), and says so (`tests/paper/test_tick_stops.py` holds the held case)
    assert ("decisions" in out, out.get("universe_held")) == (
        (False, None) if key == "universe_invalid" else (True, [strat.spec_hash])
    )
    feed.universe_hold = None  # the same tick without the hold orders: the hold is what stopped it
    again = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=None, strategies=[strat], feed=feed)
    assert key not in again and int(str(again["submitted"])) >= 1 and ledger.open_orders()
    ledger.close()


# --- univ3b security audit: files under the data root are read bounded, and never crash the tick ---


@pytest.mark.parametrize("body", ["[" * 200_000, '{"rule": "' + "x" * 2_000_000 + '"}'])
def test_a_symbols_file_that_is_too_deep_or_too_large_is_a_mismatch_not_a_crash(tmp_path: Path, body: str) -> None:
    path = tmp_path / "universe-symbols.json"
    path.write_text(body, encoding="utf-8")
    assert "cannot be read" in str(symbols_rule_problem(path))


def test_the_mismatch_message_does_not_echo_a_long_rule_name(tmp_path: Path) -> None:
    path = tmp_path / "universe-symbols.json"
    path.write_text(json.dumps({"rule": "r" * 5_000}), encoding="utf-8")
    assert len(str(symbols_rule_problem(path))) < 300


def test_a_load_record_swapped_between_the_check_and_the_read_is_invalid_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The feed reads the record's as-of day after `v3_load_problem` read the file: a file replaced in between
    (unreadable, or no record at all) must hold the universe, not raise out of the tick."""
    from quant_research.paper import feed as feed_module

    root = _v3_root(tmp_path, monkeypatch)

    def swapped(_catalog: object, data_root: Path) -> str | None:
        (data_root / universe_v3.LOADED_FILE).write_text("[1]", encoding="utf-8")
        return None  # the check saw a good file; the one read next is another

    monkeypatch.setattr(feed_module, "v3_load_problem", swapped)
    out = LakeFeed(root).universe_problems(_day_ns("2027-01-02"))
    assert list(out) == ["universe_invalid"] and "record" in out["universe_invalid"]
