"""Rule v3 (univ3): the catalog load whose past cannot change and whose tail can."""

from __future__ import annotations

from pathlib import Path

import pytest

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
)
from quant_research.catalog.universe_v3 import DAY_NS, Span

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
