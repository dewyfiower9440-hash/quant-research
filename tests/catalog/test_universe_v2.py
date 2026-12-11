"""c3reg step c: the non-crypto exclusions of rule `binance.um.pit_top100.v2` (user decision 2026-12-11).

v2 = the v1 members minus the products the exchange classifies as TradFi or index, plus the gold tokens and the
stablecoin of a reviewed list, each cut only from its own onboard date on (a symbol that was a crypto token
before it was reused for an equity keeps its earlier membership). Vacated slots are not refilled.
"""

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from quant_research.backtest.panel_store import top_m_by_month
from quant_research.catalog.store import Catalog, CatalogError, Instrument
from quant_research.catalog.universe_load import (
    PIT_RULE_V1,
    PIT_RULE_V2,
    load_universe,
    load_universe_v2,
    month_start_ns,
    rule_rows,
)
from quant_research.catalog.universe_v2 import (
    EXCLUSIONS_FILE,
    EXCLUSIONS_SHA256,
    MANUAL_EXCLUSIONS,
    Exclusion,
    ManualExclusion,
    build_exclusions,
    classify,
    excluded_spans,
    exclusions_json,
    load_exclusions,
    v2_spans,
)

ROOT = Path(__file__).resolve().parents[2]
MS = 10**6
DAY_NS = 86_400 * 10**9


def sym(symbol: str, contract: str, underlying: str, onboard_ms: int) -> dict[str, object]:
    return {"symbol": symbol, "contractType": contract, "underlyingType": underlying, "onboardDate": onboard_ms}


SNAPSHOT: list[Mapping[str, object]] = [
    sym("BTCUSDT", "PERPETUAL", "COIN", 1_567_965_300_000),
    sym("XAUUSDT", "TRADIFI_PERPETUAL", "COMMODITY", 1_765_440_300_000),
    sym("TSLAUSDT", "TRADIFI_PERPETUAL", "EQUITY", 1_772_000_000_000),
    sym("DEFIUSDT", "PERPETUAL", "INDEX", 1_598_598_000_000),
    sym("ANTUSDT", "TRADIFI_PERPETUAL", "EQUITY", 1_794_895_200_000),  # a crypto token's ticker, reused
    sym("PAXGUSDT", "PERPETUAL", "COIN", 1_743_071_400_000),
    sym("BTCUSDT_261225", "CURRENT_QUARTER", "COIN", 1_750_000_000_000),
]


def test_classify_marks_tradifi_and_index_contracts() -> None:
    out = {e.symbol: e for e in classify(SNAPSHOT)}
    assert set(out) == {"XAUUSDT", "TSLAUSDT", "DEFIUSDT", "ANTUSDT"}
    assert out["XAUUSDT"].cls == "tradfi" and out["XAUUSDT"].detail == "COMMODITY"
    assert out["DEFIUSDT"].cls == "index"
    assert out["TSLAUSDT"].from_ns == 1_772_000_000_000 * MS
    assert all(e.source == "snapshot" for e in out.values())


def test_classify_keeps_a_reused_symbol_before_its_onboard_date() -> None:
    ant = next(e for e in classify(SNAPSHOT) if e.symbol == "ANTUSDT")
    member_2022 = [(1_640_995_200 * 10**9, 1_672_531_200 * 10**9)]  # 2022, when ANT was Aragon
    assert excluded_spans(member_2022, ant.from_ns) == member_2022


def test_excluded_spans_cut_only_after_onboard() -> None:
    onboard = 100 * DAY_NS
    spans = [(10 * DAY_NS, 50 * DAY_NS), (90 * DAY_NS, 130 * DAY_NS), (120 * DAY_NS, None), (200 * DAY_NS, None)]
    assert excluded_spans(spans, onboard) == [(10 * DAY_NS, 50 * DAY_NS), (90 * DAY_NS, 100 * DAY_NS)]
    assert excluded_spans([(5, None)], 0) == []  # excluded over its whole life


@pytest.mark.parametrize("onboard", [0, 50, 99, 100, 150, 10**12])
def test_excluded_spans_never_add_a_member(onboard: int) -> None:
    spans = [(0, 40), (60, 100), (120, None)]
    cut = excluded_spans(spans, onboard)
    for a, b in cut:
        assert any(a >= s and (e is None or (b is not None and b <= e)) for s, e in spans)
        assert b is not None and b <= onboard


def test_manual_entries_take_the_snapshot_onboard_or_cover_the_whole_life() -> None:
    manual = (
        ManualExclusion("PAXGUSDT", "gold_token", "RWA gold", "a gold token, not a crypto asset"),
        ManualExclusion("GONEUSDT", "index", "delisted index", "not in the snapshot"),
        ManualExclusion("XAUUSDT", "gold_token", "dup", "already classified"),
    )
    out = {e.symbol: e for e in build_exclusions(SNAPSHOT, manual)}
    assert out["PAXGUSDT"].from_ns == 1_743_071_400_000 * MS and out["PAXGUSDT"].source == "manual"
    assert out["GONEUSDT"].from_ns == 0
    assert out["XAUUSDT"].cls == "tradfi" and out["XAUUSDT"].source == "snapshot"  # the exchange's class wins


def test_v2_spans_drop_only_the_excluded_symbols() -> None:
    v1 = {"BTCUSDT": [(0, None)], "TSLAUSDT": [(0, None)], "ANTUSDT": [(0, 10)]}
    exclusions = [
        Exclusion("TSLAUSDT", "tradfi", "EQUITY", 5, "snapshot", ""),
        Exclusion("ANTUSDT", "tradfi", "EQUITY", 50, "snapshot", ""),
    ]
    assert v2_spans(v1, exclusions) == {"BTCUSDT": [(0, None)], "TSLAUSDT": [(0, 5)], "ANTUSDT": [(0, 10)]}


def test_json_round_trip_and_sha_refusal() -> None:
    exclusions = build_exclusions(SNAPSHOT, MANUAL_EXCLUSIONS)
    raw = exclusions_json(exclusions, snapshot="x.jsonl.gz")
    sha = hashlib.sha256(raw).hexdigest()
    assert load_exclusions(raw, sha256=sha) == exclusions
    with pytest.raises(ValueError, match="sha256"):
        load_exclusions(raw, sha256="0" * 64)
    assert raw.endswith(b"\n") and b"\r" not in raw
    assert json.loads(raw)["snapshot"] == "x.jsonl.gz"


def _catalog_with_v1(tmp_path: Path) -> Catalog:
    catalog = Catalog.open(tmp_path / "c.db")
    spans: dict[str, list[list[str | None]]] = {
        "BTCUSDT": [["2025-12", None]],
        "TSLAUSDT": [["2026-02", None]],
        "ANTUSDT": [["2022-01", "2023-01"]],
    }
    load_universe(catalog, [], spans, [], [])
    return catalog


V2_LIST = [
    Exclusion("TSLAUSDT", "tradfi", "EQUITY", month_start_ns("2026-03"), "snapshot", ""),
    Exclusion("ANTUSDT", "tradfi", "EQUITY", month_start_ns("2026-11"), "snapshot", ""),
]


def test_load_universe_v2_inserts_cut_rows_and_leaves_v1(tmp_path: Path) -> None:
    catalog = _catalog_with_v1(tmp_path)
    try:
        v1_before = catalog.conn.execute(
            "select * from universe_membership where rule_version = ? order by 1, 3", (PIT_RULE_V1,)
        ).fetchall()
        assert load_universe_v2(catalog, V2_LIST) == 3
        at = month_start_ns("2026-04")
        v1_ids = catalog.members(PIT_RULE_V1, at_ns=at)
        v2_ids = catalog.members(PIT_RULE_V2, at_ns=at)
        assert len(v1_ids) == 2 and len(v2_ids) == 1  # TSLA cut from March 2026, BTC kept
        assert len(catalog.members(PIT_RULE_V2, at_ns=month_start_ns("2026-02"))) == 2  # before TSLA's cut
        assert len(catalog.members(PIT_RULE_V2, at_ns=month_start_ns("2022-06"))) == 1  # ANT before its reuse
        assert load_universe_v2(catalog, V2_LIST) == 0  # idempotent
        v1_after = catalog.conn.execute(
            "select * from universe_membership where rule_version = ? order by 1, 3", (PIT_RULE_V1,)
        ).fetchall()
        assert v1_after == v1_before
        with pytest.raises(CatalogError, match="v1 or the exclusion list changed"):
            load_universe_v2(catalog, V2_LIST[1:])  # another list (TSLA kept) is another rule version
    finally:
        catalog.close()


def test_a_failure_mid_insert_leaves_no_v2_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = _catalog_with_v1(tmp_path)
    calls: list[int] = []
    real = Catalog.add_membership

    def flaky(self: Catalog, instrument_id: int, rule_version: str, *, from_ns: int, to_ns: int | None) -> None:
        calls.append(instrument_id)
        if len(calls) == 2:
            raise CatalogError("disk said no")
        real(self, instrument_id, rule_version, from_ns=from_ns, to_ns=to_ns)

    monkeypatch.setattr(Catalog, "add_membership", flaky)
    try:
        with pytest.raises(CatalogError, match="disk said no"):
            load_universe_v2(catalog, V2_LIST)
        assert rule_rows(catalog, PIT_RULE_V2) == []  # one transaction: the first insert was rolled back
    finally:
        catalog.close()


def test_a_symbol_under_two_v1_instruments_is_refused(tmp_path: Path) -> None:
    catalog = _catalog_with_v1(tmp_path)
    try:
        second = catalog.add_instrument(Instrument("binance", "BTCUSDT", "BTC", "USDT", "usdm_perp", onboard_ns=7))
        catalog.add_membership(second, PIT_RULE_V1, from_ns=month_start_ns("2019-01"), to_ns=month_start_ns("2019-02"))
        with pytest.raises(CatalogError, match="two instruments"):
            load_universe_v2(catalog, V2_LIST)
    finally:
        catalog.close()


def test_load_universe_v2_refuses_an_empty_v1(tmp_path: Path) -> None:
    catalog = Catalog.open(tmp_path / "empty.db")
    try:
        with pytest.raises(CatalogError, match="no rows"):
            load_universe_v2(catalog, V2_LIST)
    finally:
        catalog.close()


def test_top30_on_v2_refills_from_v2_members() -> None:
    qv = {s: {"2026-03": float(v)} for s, v in (("A", 9), ("X", 8), ("B", 7), ("C", 6))}
    v1 = {"2026-03": {"A", "X", "B", "C"}, "2026-04": {"A", "X", "B", "C"}}
    v2 = {m: s - {"X"} for m, s in v1.items()}  # X excluded
    assert top_m_by_month(qv, v1, ["2026-03", "2026-04"], m=2)["2026-04"] == {"A", "X"}
    assert top_m_by_month(qv, v2, ["2026-03", "2026-04"], m=2)["2026-04"] == {"A", "B"}  # B takes X's place


def test_top100_on_v2_keeps_the_excluded_slots_empty() -> None:
    qv = {s: {"2026-03": float(v)} for s, v in (("A", 9), ("X", 8), ("B", 7))}
    v1 = {"2026-04": {"A", "X", "B"}, "2026-03": {"A", "X", "B"}}  # v1 holds exactly its top-M (here M = 3)
    v2 = {m: s - {"X"} for m, s in v1.items()}
    top = top_m_by_month(qv, v2, ["2026-03", "2026-04"], m=3)["2026-04"]
    assert top == {"A", "B"}  # nothing outside v1 can fill X's slot


def test_exclusion_file_matches_pinned_sha() -> None:
    raw = (ROOT / EXCLUSIONS_FILE).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == EXCLUSIONS_SHA256
    loaded = {e.symbol for e in load_exclusions(raw, sha256=EXCLUSIONS_SHA256)}
    equities = ["XAU", "XAG", "TSLA", "MSTR", "CRCL", "NVDA", "MU", "QQQ", "MRVL", "SKHYNIX", "KORU", "GOOGL", "META"]
    equities += ["SAMSUNG", "SPY", "AAPL", "HOOD"]
    tradfi_index_like = ["CL", "BZ", "EWY", "NATGAS"]  # the audit's "index-type": TradFi commodities / ETF
    # The data audit's 22 (A-H1) less CHIPUSDT: the snapshot classes it as a coin (COIN, DeFi), so the rule keeps it
    assert {f"{s}USDT" for s in equities + tradfi_index_like} <= loaded
    assert "CHIPUSDT" not in loaded
    assert {"INTCUSDT", "SNDKUSDT", "PAXGUSDT", "XAUTUSDT", "USDCUSDT"} <= loaded
    assert "BTCUSDT" not in loaded
