"""c3reg steps c-d: `tools/universe_v2.py` freezes the exclusion list once and loads rule v2 only after a dry run."""

import gzip
import json
import runpy
import types
from pathlib import Path
from typing import Any

import pytest

from quant_research.catalog.store import Catalog
from quant_research.catalog.universe_load import PIT_RULE_V1, PIT_RULE_V2, load_universe

ROOT = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(ROOT / "tools" / "universe_v2.py"))


def _main() -> types.FunctionType:
    main = TOOL["main"]
    assert isinstance(main, types.FunctionType)
    return main


def _snapshot(tmp_path: Path) -> Path:
    path = tmp_path / "info.jsonl.gz"
    payload = {
        "symbols": [
            {"symbol": "BTCUSDT", "contractType": "PERPETUAL", "underlyingType": "COIN", "onboardDate": 1},
            {"symbol": "TSLAUSDT", "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY", "onboardDate": 2},
        ]
    }
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.write(json.dumps({"recv_ns": 1, "offset_ms": 0, "clock_suspect": False, "payload": payload}) + "\n")
    return path


def test_exclusions_write_refuses_to_replace_a_different_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    main = _main()
    monkeypatch.setitem(main.__globals__, "REPO", tmp_path)
    frozen = tmp_path / "docs" / "universe" / "pit_top100-v2-exclusions.json"
    frozen.parent.mkdir(parents=True)
    frozen.write_bytes(b'{"other": "list"}\n')
    assert main(["exclusions", "--snapshot", str(_snapshot(tmp_path)), "--write"]) == 1
    assert frozen.read_bytes() == b'{"other": "list"}\n'
    assert "refused" in capsys.readouterr().out


def test_exclusions_write_creates_the_file_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    main = _main()
    monkeypatch.setitem(main.__globals__, "REPO", tmp_path)
    snap = _snapshot(tmp_path)
    assert main(["exclusions", "--snapshot", str(snap), "--write"]) == 0
    first = (tmp_path / "docs" / "universe" / "pit_top100-v2-exclusions.json").read_bytes()
    assert main(["exclusions", "--snapshot", str(snap), "--write"]) == 0  # same content: allowed
    symbols = {e["symbol"] for e in json.loads(first)["exclusions"]}
    assert "TSLAUSDT" in symbols and "BTCUSDT" not in symbols and "PAXGUSDT" in symbols  # manual entries join


def _v1_catalog(path: Path) -> None:
    catalog = Catalog.open(path)
    try:
        spans: dict[str, list[list[str | None]]] = {"BTCUSDT": [["2025-12", None]], "TSLAUSDT": [["2026-02", None]]}
        load_universe(catalog, [], spans, [], [])
    finally:
        catalog.close()


def _rows(path: Path, rule: str) -> int:
    catalog = Catalog.open(path)
    try:
        sql = "select count(*) from universe_membership where rule_version = ?"
        return int(catalog.conn.execute(sql, (rule,)).fetchone()[0])
    finally:
        catalog.close()


def test_load_catalog_dry_run_leaves_production_and_write_backs_up_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    main = _main()
    db = tmp_path / "catalog.db"
    _v1_catalog(db)
    from quant_research.catalog.universe_v2 import Exclusion

    frozen: list[Any] = [Exclusion("TSLAUSDT", "tradfi", "EQUITY", 0, "snapshot", "")]
    monkeypatch.setitem(main.__globals__, "load_frozen", lambda: frozen)
    assert main(["load-catalog", "--catalog", str(db)]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    summary = json.loads(out[-1])
    assert summary["applied"] is False and summary["v2_rows"] == 1 and summary["would_insert"] == 1
    feb = next(json.loads(r) for r in out if json.loads(r).get("month") == "2026-02")
    assert (feb["v1"], feb["v2"], feb["excluded"]) == (2, 1, 1)
    assert _rows(db, PIT_RULE_V2) == 0 and _rows(db, PIT_RULE_V1) == 2  # the dry run wrote nothing

    backup = tmp_path / "bk" / "before.db"
    assert main(["load-catalog", "--catalog", str(db), "--backup", str(backup), "--write"]) == 0
    assert backup.exists() and _rows(backup, PIT_RULE_V2) == 0  # the copy predates the insert
    assert _rows(db, PIT_RULE_V2) == 1 and _rows(db, PIT_RULE_V1) == 2
    with pytest.raises(Exception, match="overwrite"):
        main(["load-catalog", "--catalog", str(db), "--backup", str(backup), "--write"])
