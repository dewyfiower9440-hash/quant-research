"""tradepath2a: tools/export_universe_symbols.py on a temp catalog (no network, no real data)."""

from __future__ import annotations

import contextlib
import io
import json
import runpy
import types
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog, Instrument
from quant_research.catalog.universe_load import PIT_RULE_V1, PIT_RULE_V2

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "export_universe_symbols.py"))
OUT = Path("run") / "universe-symbols.json"


def _ns(year: int, month: int, day: int = 1) -> int:
    return int(datetime(year, month, day, tzinfo=UTC).timestamp()) * 10**9


def _main(*argv: str) -> tuple[int, dict[str, object]]:
    main = TOOL["main"]
    assert isinstance(main, types.FunctionType)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cast("int", main(list(argv)))
    return code, cast("dict[str, object]", json.loads(out.getvalue().strip().splitlines()[-1]))


def _catalog(root: Path, rows: list[tuple[str, str, int, int | None]]) -> Path:
    (root / "meta").mkdir(parents=True)
    catalog = Catalog.open(root / "meta" / "catalog.db")
    bootstrap(catalog)
    ids: dict[str, int] = {}
    for symbol, rule, start, end in rows:
        if symbol not in ids:
            ids[symbol] = catalog.add_instrument(Instrument("binance", symbol, symbol[:-4], "USDT", "usdm_perp"))
        catalog.add_membership(ids[symbol], rule, from_ns=start, to_ns=end)
    catalog.close()
    return root


def test_open_spans_are_the_members_and_other_rules_are_not_read(tmp_path: Path) -> None:
    root = _catalog(
        tmp_path,
        [
            ("AUSDT", PIT_RULE_V2, _ns(2026, 1), None),
            ("BUSDT", PIT_RULE_V2, _ns(2026, 1), _ns(2026, 6)),  # left: not a member any more
            ("CUSDT", PIT_RULE_V2, _ns(2026, 6), None),
            ("DUSDT", PIT_RULE_V1, _ns(2026, 1), None),  # v1 only (a product v2 cut)
        ],
    )
    code, got = _main("--root", str(root), "--write", "--now", "2026-06-20T00:00:00+00:00")
    assert code == 0
    assert got["symbols"] == ["AUSDT", "CUSDT"] and got["count"] == 2
    assert got["rule"] == PIT_RULE_V2 and got["as_of_month"] == "2026-06" and got["stale"] is False
    written = json.loads((root / OUT).read_text(encoding="utf-8"))
    assert written == got
    assert written["exported_at"] == "2026-06-20T00:00:00+00:00"


def test_a_universe_whose_spans_all_ended_gives_the_members_of_its_last_month(tmp_path: Path) -> None:
    root = _catalog(
        tmp_path,
        [
            ("AUSDT", PIT_RULE_V2, _ns(2026, 1), _ns(2026, 7)),
            ("BUSDT", PIT_RULE_V2, _ns(2026, 1), _ns(2026, 6)),
            ("CUSDT", PIT_RULE_V2, _ns(2026, 6), _ns(2026, 7)),
        ],
    )
    code, got = _main("--root", str(root), "--now", "2026-12-28T00:00:00+00:00")
    assert code == 0
    assert got["symbols"] == ["AUSDT", "CUSDT"]
    assert got["as_of_month"] == "2026-06"  # the last month the catalog covers
    assert got["stale"] is True  # more than a month behind `--now`: said, not refused
    assert not (root / OUT).exists()  # a dry run writes nothing


def test_a_second_write_replaces_the_file_whole_and_leaves_no_temp_file(tmp_path: Path) -> None:
    root = _catalog(tmp_path, [("AUSDT", PIT_RULE_V2, _ns(2026, 1), None)])
    (root / "run").mkdir()
    (root / OUT).write_text('{"symbols": ["OLDUSDT"]}', encoding="utf-8")
    code, got = _main("--root", str(root), "--write", "--now", "2026-01-15T00:00:00+00:00")
    assert code == 0 and got["symbols"] == ["AUSDT"]
    assert json.loads((root / OUT).read_text(encoding="utf-8"))["symbols"] == ["AUSDT"]
    assert [p.name for p in (root / "run").iterdir()] == ["universe-symbols.json"]


def test_a_planted_link_at_a_temp_name_is_not_followed(tmp_path: Path) -> None:
    root = _catalog(tmp_path, [("AUSDT", PIT_RULE_V2, _ns(2026, 1), None)])
    (root / "run").mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    (root / "run" / "universe-symbols.json.new").symlink_to(victim)
    code, _ = _main("--root", str(root), "--write", "--now", "2026-01-15T00:00:00+00:00")
    assert code == 0 and victim.read_text(encoding="utf-8") == "keep"
    assert json.loads((root / OUT).read_text(encoding="utf-8"))["symbols"] == ["AUSDT"]
    assert (root / OUT).stat().st_mode & 0o777 == 0o644  # the collectors' other tools may read it


def test_a_root_with_uri_characters_is_still_opened_read_only_as_that_path(tmp_path: Path) -> None:
    """`?` and `#` in the path must not become sqlite URI options (security audit: `mode=rwc` was accepted)."""
    root = _catalog(tmp_path / "a?mode=rwc#x", [("AUSDT", PIT_RULE_V2, _ns(2026, 1), None)])
    code, got = _main("--root", str(root), "--now", "2026-01-15T00:00:00+00:00")
    assert code == 0 and got["symbols"] == ["AUSDT"]
    assert not (tmp_path / "a").exists()


def test_no_catalog_or_no_member_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    code, got = _main("--root", str(tmp_path / "nowhere"), "--write")
    assert code == 3 and "no catalog" in str(got["refused"])
    root = _catalog(tmp_path / "empty", [("DUSDT", PIT_RULE_V1, _ns(2026, 1), None)])
    code, got = _main("--root", str(root), "--write")
    assert code == 3 and PIT_RULE_V2 in str(got["refused"])
    assert not (root / OUT).exists()


def test_the_catalog_is_opened_read_only(tmp_path: Path) -> None:
    root = _catalog(tmp_path, [("AUSDT", PIT_RULE_V2, _ns(2026, 1), None)])
    db = root / "meta" / "catalog.db"
    before = db.read_bytes()
    db.chmod(0o444)  # a writer would fail here (the WAL side files of a read-only reader are not the database)
    assert _main("--root", str(root), "--write")[0] == 0
    assert db.read_bytes() == before
