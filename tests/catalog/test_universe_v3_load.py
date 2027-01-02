"""Rule v3 (univ3): the catalog load whose past cannot change and whose tail can."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from quant_research.catalog import universe_v3
from quant_research.catalog.store import Catalog, CatalogError, Instrument
from quant_research.catalog.universe_load import (
    PIT_RULE_V1,
    PIT_RULE_V2,
    PIT_RULE_V3,
    UNIVERSE_RULES,
    load_universe_v3,
    month_start_ns,
    rule_rows,
    rule_spans,
    v3_load_problem,
    v3_past_problem,
    v3_pinned_problem,
)
from quant_research.catalog.universe_v3 import DAY_NS, Span, past_rows_sha256

M = month_start_ns


def _catalog(tmp_path: Path) -> Catalog:
    catalog = Catalog.open(tmp_path / "catalog.db")
    with catalog.transaction():
        for symbol in ("BTCUSDT", "OLDUSDT"):
            iid = catalog.add_instrument(
                Instrument("binance", symbol, symbol.removesuffix("USDT"), "USDT", "usdm_perp")
            )
            for rule in (PIT_RULE_V1, PIT_RULE_V2):
                catalog.add_membership(iid, rule, from_ns=M("2024-01"), to_ns=None)
    return catalog


def _other_rules(catalog: Catalog) -> list[tuple[object, ...]]:
    return catalog.conn.execute(
        "select * from universe_membership where rule_version != ? order by 1, 2, 3", (PIT_RULE_V3,)
    ).fetchall()


def test_the_rule_table_names_v3() -> None:
    assert UNIVERSE_RULES["v3"] == PIT_RULE_V3 == "binance.um.pit_top100.v3"
    assert UNIVERSE_RULES["v1"] == PIT_RULE_V1 and UNIVERSE_RULES["v2"] == PIT_RULE_V2


def test_the_first_load_inserts_the_rows_and_adds_an_instrument_it_does_not_know(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    try:
        before = _other_rules(catalog)
        spans: dict[str, list[Span]] = {
            "BTCUSDT": [(M("2024-01"), None)],
            "OLDUSDT": [(M("2024-01"), M("2024-03") + 4 * DAY_NS)],  # a day-level cut
            "NEWUSDT": [(M("2026-12"), None)],
        }
        got = load_universe_v3(catalog, spans, loaded_until_ns=None)
        assert (got.inserted, got.deleted, got.instruments) == (3, 0, 1)
        assert rule_spans(catalog, PIT_RULE_V3) == spans
        assert len(catalog.members(PIT_RULE_V3, at_ns=M("2024-03") + 3 * DAY_NS)) == 2
        assert len(catalog.members(PIT_RULE_V3, at_ns=M("2024-03") + 4 * DAY_NS)) == 1  # end exclusive
        assert _other_rules(catalog) == before
        again = load_universe_v3(catalog, spans, loaded_until_ns=M("2026-12"))
        assert (again.inserted, again.deleted, again.instruments) == (0, 0, 0)
    finally:
        catalog.close()


def test_a_later_load_changes_only_the_tail(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    try:
        first: dict[str, list[Span]] = {
            "BTCUSDT": [(M("2024-01"), None)],
            "OLDUSDT": [(M("2024-01"), M("2024-06")), (M("2026-10"), None)],
        }
        load_universe_v3(catalog, first, loaded_until_ns=None)
        second: dict[str, list[Span]] = {
            "BTCUSDT": [(M("2024-01"), None)],
            "OLDUSDT": [
                (M("2024-01"), M("2024-06")),
                (M("2026-10"), M("2026-12") + 9 * DAY_NS),
            ],  # the open span closed
            "NEWUSDT": [(M("2027-01"), None)],
        }
        got = load_universe_v3(catalog, second, loaded_until_ns=M("2026-12"))
        assert (got.inserted, got.deleted, got.instruments) == (2, 1, 1)
        assert rule_spans(catalog, PIT_RULE_V3) == second
    finally:
        catalog.close()


def test_a_load_that_would_change_the_past_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    try:
        first: dict[str, list[Span]] = {
            "BTCUSDT": [(M("2024-01"), None)],
            "OLDUSDT": [(M("2024-01"), M("2024-06"))],
        }
        load_universe_v3(catalog, first, loaded_until_ns=None)
        rows = rule_rows(catalog, PIT_RULE_V3)
        until = M("2026-12")
        moved = {**first, "OLDUSDT": [(M("2024-01"), M("2024-07"))]}
        with pytest.raises(CatalogError, match="OLDUSDT"):
            load_universe_v3(catalog, moved, loaded_until_ns=until)
        dropped = {"BTCUSDT": [(M("2024-01"), None)]}
        with pytest.raises(CatalogError, match="OLDUSDT"):
            load_universe_v3(catalog, dropped, loaded_until_ns=until)
        closed_in_the_past = {**first, "BTCUSDT": [(M("2024-01"), M("2026-03"))]}
        with pytest.raises(CatalogError, match="BTCUSDT"):
            load_universe_v3(catalog, closed_in_the_past, loaded_until_ns=until)
        added_in_the_past = {**first, "NEWUSDT": [(M("2025-01"), M("2025-02"))]}
        with pytest.raises(CatalogError, match="NEWUSDT"):
            load_universe_v3(catalog, added_in_the_past, loaded_until_ns=until)
        started_in_the_past = {**first, "NEWUSDT": [(M("2025-01"), None)]}
        with pytest.raises(CatalogError, match="NEWUSDT"):
            load_universe_v3(catalog, started_in_the_past, loaded_until_ns=until)
        assert rule_rows(catalog, PIT_RULE_V3) == rows
        assert catalog.conn.execute("select count(*) from instrument").fetchone()[0] == 2
    finally:
        catalog.close()


def test_rows_without_a_recorded_load_and_a_recorded_load_without_rows_are_refused(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    try:
        spans: dict[str, list[Span]] = {"BTCUSDT": [(M("2024-01"), None)]}
        with pytest.raises(CatalogError, match="no v3 rows"):
            load_universe_v3(catalog, spans, loaded_until_ns=M("2026-12"))
        load_universe_v3(catalog, spans, loaded_until_ns=None)
        with pytest.raises(CatalogError, match="no record"):
            load_universe_v3(catalog, spans, loaded_until_ns=None)
        with pytest.raises(CatalogError, match="nothing to load"):
            load_universe_v3(catalog, {}, loaded_until_ns=M("2026-12"))
    finally:
        catalog.close()


def test_the_past_digest_ignores_the_tail_and_sees_every_change_before_the_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """univ3b: the validator trusts a digest of the rows before the first load's horizon, pinned in the code. A
    monthly refresh (it may only change the tail) keeps it; one changed row of the past moves it."""
    edge = M("2027-01")
    first: dict[str, list[Span]] = {
        "BTCUSDT": [(M("2024-01"), None)],
        "OLDUSDT": [(M("2024-01"), M("2024-06")), (M("2026-10"), None)],
    }
    pinned = past_rows_sha256(first, edge)
    refreshed: dict[str, list[Span]] = {
        "BTCUSDT": [(M("2024-01"), None)],
        "OLDUSDT": [(M("2024-01"), M("2024-06")), (M("2026-10"), M("2027-01") + 9 * DAY_NS)],  # closed later
        "NEWUSDT": [(M("2027-01"), None)],  # starts at the edge: not the past
    }
    assert past_rows_sha256(refreshed, edge) == pinned
    leaves_at_the_edge = {**first, "OLDUSDT": [(M("2024-01"), M("2024-06")), (M("2026-10"), edge)]}
    assert past_rows_sha256(leaves_at_the_edge, edge) == pinned  # a member up to the edge either way
    for changed in (
        {**first, "OLDUSDT": [(M("2024-01"), M("2024-06") + DAY_NS), (M("2026-10"), None)]},  # a day longer
        {**first, "OLDUSDT": [(M("2024-01"), M("2024-06"))]},  # a span gone
        {**first, "OLDUSDT": [(M("2024-01"), M("2024-06")), (M("2026-10"), edge - DAY_NS)]},  # closed a day early
        {"BTCUSDT": first["BTCUSDT"]},  # a symbol gone
        {**first, "XUSDT": [(edge - DAY_NS, None)]},  # a member of the last day
    ):
        assert past_rows_sha256(changed, edge) != pinned

    catalog = _catalog(tmp_path)
    try:
        assert "no v3 rows" in str(v3_past_problem(catalog, until_ns=edge, sha256=pinned))
        load_universe_v3(catalog, first, loaded_until_ns=None)
        assert v3_past_problem(catalog, until_ns=edge, sha256=pinned) is None
        load_universe_v3(catalog, refreshed, loaded_until_ns=edge)
        assert v3_past_problem(catalog, until_ns=edge, sha256=pinned) is None
        problem = v3_past_problem(catalog, until_ns=edge, sha256="0" * 64)
        assert problem is not None and "not the pinned" in problem
        assert "not pinned" in str(v3_past_problem(catalog, until_ns=edge, sha256=None))
        # the pinned digest is read when asked, and it is the real catalog's, not this one's
        assert "not the pinned ones" in str(v3_pinned_problem(catalog))
        monkeypatch.setattr(universe_v3, "V3_PAST_SHA256", past_rows_sha256(refreshed, universe_v3.V3_PAST_UNTIL_NS))
        assert v3_pinned_problem(catalog) is None
    finally:
        catalog.close()


# --- univ3b security audit: the check must read the rows the panels read, and bounded files only ---


def _loaded_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, list[Span]]]:
    spans: dict[str, list[Span]] = {"AAAUSDT": [(10 * DAY_NS, None)], "BBBUSDT": [(10 * DAY_NS, 40 * DAY_NS)]}
    (tmp_path / "meta").mkdir()
    (tmp_path / "run").mkdir()
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    try:
        load_universe_v3(catalog, spans, loaded_until_ns=None)
    finally:
        catalog.close()
    record = {"exclusions_sha256": universe_v3.EXCLUSIONS_SHA256_V3, "rows_sha256": universe_v3.rows_sha256(spans)}
    (tmp_path / universe_v3.LOADED_FILE).write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(universe_v3, "V3_PAST_SHA256", past_rows_sha256(spans, universe_v3.V3_PAST_UNTIL_NS))
    return tmp_path, spans


def test_a_member_moved_to_another_venue_is_refused_although_the_digest_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1: the panels read `venue = 'binance'` rows only (`backtest.panel.membership_spans`), the digest hashes
    names and spans. A venue changed in the catalog dropped a member from every panel with both digests intact."""
    root, _spans = _loaded_root(tmp_path, monkeypatch)
    catalog = Catalog.open(root / "meta" / "catalog.db")
    try:
        assert v3_load_problem(catalog, root) is None
        with catalog.transaction():
            catalog.conn.execute("update instrument set venue = 'upbit' where venue_symbol = 'BBBUSDT'")
        assert "not a binance instrument" in str(v3_pinned_problem(catalog))
        assert "not a binance instrument" in str(v3_load_problem(catalog, root))
    finally:
        catalog.close()


@pytest.mark.parametrize("body", ["[" * 200_000, '{"exclusions_sha256": "' + "x" * 2_000_000 + '"}'])
def test_a_load_record_that_is_too_deep_or_too_large_is_refused_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    root, _spans = _loaded_root(tmp_path, monkeypatch)
    (root / universe_v3.LOADED_FILE).write_text(body, encoding="utf-8")
    catalog = Catalog.open(root / "meta" / "catalog.db")
    try:
        assert "no readable record" in str(v3_load_problem(catalog, root))
    finally:
        catalog.close()
