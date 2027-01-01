"""srcloop1: tools/source_inventory.py on a temp root. Every lake file is EMPTY (not a parquet file), so a tool
that opened one would fail: the inventory reads names only."""

from __future__ import annotations

import contextlib
import io
import json
import re
import runpy
import types
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog, Instrument
from quant_research.catalog.universe_load import PIT_RULE_V2, PIT_RULE_V3

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "source_inventory.py"))
KLINES = "binance.um.bulk.klines_1m"
FNG = "alternative.fng_1d"
UNKNOWN = "some.unregistered_1d"
CAPTURE = "binance.um.book_ticker"


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


def _ns(year: int, month: int) -> int:
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9


def _touch(root: Path, dataset: str, symbol: str, month: str) -> None:
    folder = root / "lake" / dataset / month
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{symbol}-{month}-20260101T000000000Z.parquet").touch()


def _root(tmp_path: Path) -> Path:
    (tmp_path / "meta").mkdir()
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    a = catalog.add_instrument(Instrument("binance", "AUSDT", "A", "USDT", "usdm_perp"))
    b = catalog.add_instrument(Instrument("binance", "BUSDT", "B", "USDT", "usdm_perp"))
    catalog.add_membership(a, PIT_RULE_V2, from_ns=_ns(2022, 11), to_ns=_ns(2023, 2))
    catalog.add_membership(b, PIT_RULE_V2, from_ns=_ns(2022, 12), to_ns=_ns(2023, 1))
    catalog.close()
    for month in ("2022-11", "2022-12", "2023-01"):
        _touch(tmp_path, KLINES, "AUSDT", month)
    _touch(tmp_path, FNG, "FNG", "2022-12")
    _touch(tmp_path, FNG, "FNG", "2025-01")
    _touch(tmp_path, UNKNOWN, "X", "2022-12")
    day = tmp_path / "lake" / CAPTURE / "2026-11-09"
    day.mkdir(parents=True)
    (day / "part-0.parquet").touch()
    (tmp_path / "lake" / KLINES / "2022-12" / "stray.txt").touch()
    (tmp_path / "lake" / KLINES / "tmp").mkdir()
    return tmp_path


def _rows(root: Path) -> dict[str, dict[str, object]]:
    rows = cast("list[dict[str, object]]", _fn("run")(root))
    return {str(r["dataset"]): r for r in rows}


def _main(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cast("int", _fn("main")(list(argv)))
    return code, out.getvalue()


def test_a_contract_keyed_dataset_counts_months_coverage_and_the_holdout_month(tmp_path: Path) -> None:
    row = _rows(_root(tmp_path))[KLINES]
    w1 = cast("dict[str, dict[str, object]]", row["windows"])["w1"]
    # member months inside w1: A 2022-11, 2022-12 and B 2022-12; B has no file
    assert (w1["with_files"], w1["member_months"], w1["covered"], w1["symbols"]) == (2, 3, 2, 1)
    assert w1["coverage"] == 2 / 3
    assert row["outside"] == {"before": 0, "between": 1, "after": 0}
    assert (row["months"], row["first"], row["last"], row["symbols"]) == (3, "2022-11", "2023-01", 1)
    assert (row["registered"], row["lake_folder"]) == (True, True)
    assert row["unplaced"] == 2  # the stray file and the folder of another shape are counted, not dropped


def test_a_dataset_under_another_name_covers_no_member_month_but_has_its_months(tmp_path: Path) -> None:
    row = _rows(_root(tmp_path))[FNG]
    windows = cast("dict[str, dict[str, object]]", row["windows"])
    assert (windows["w1"]["with_files"], windows["w1"]["covered"]) == (1, 0)
    assert (windows["w2"]["with_files"], windows["w2"]["symbols"]) == (1, 1)
    assert row["symbol_sample"] == ["FNG"]
    assert isinstance(row["lag_ns"], int)


def test_a_folder_the_catalog_does_not_name_is_listed_as_unregistered_and_unreadable(tmp_path: Path) -> None:
    row = _rows(_root(tmp_path))[UNKNOWN]
    assert (row["registered"], row["readable_months"], row["lag_ns"], row["months"]) == (False, None, None, 1)


def test_a_registered_dataset_without_a_lake_folder_is_a_row_of_zero_not_missing(tmp_path: Path) -> None:
    rows = _rows(_root(tmp_path))
    row = rows["binance.um.bulk.funding"]
    assert (row["lake_folder"], row["months"], row["first"], row["symbols"]) == (False, 0, None, 0)


def test_a_capture_dataset_stored_by_day_counts_its_days_and_month_without_symbols(tmp_path: Path) -> None:
    row = _rows(_root(tmp_path))[CAPTURE]
    assert (row["days"], row["first_day"], row["last_day"]) == (1, "2026-11-09", "2026-11-09")
    assert (row["months"], row["symbols"], row["symbol_sample"]) == (1, 0, [])
    assert row["outside"] == {"before": 0, "between": 0, "after": 1}


def test_main_prints_a_table_and_writes_rows_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _root(tmp_path)
    monkeypatch.setitem(_fn("main").__globals__, "stamp", lambda: "20270101T000000Z")
    code, text = _main("--root", str(root), "--write")
    assert code == 0
    assert text.splitlines()[0].startswith("dataset | ")
    assert any(
        line.startswith(f"{KLINES} | 3 2022-11..2023-01 | 1 | 2/0.667 | 0/- | 1 | 0 | ") for line in text.splitlines()
    )
    lines = {line.split(" | ")[0]: line for line in text.splitlines()}
    assert lines[KLINES].endswith(" | yes | 0 | 2")  # folder, capture days, unplaced names
    assert lines[CAPTURE].endswith(" | yes | 1 | 0")
    assert lines["binance.um.bulk.funding"].endswith(" | no | 0 | 0")
    path = root / "run" / "source-inventory" / "rows-20270101T000000Z.jsonl"
    saved = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert {r["dataset"] for r in saved} >= {KLINES, FNG, UNKNOWN, CAPTURE}
    before = path.read_bytes()
    code, text = _main("--root", str(root), "--write")  # the same second: the name exists
    assert code == 3
    assert "never overwrites" in json.loads(text)["refused"]
    assert path.read_bytes() == before
    # a later run is a new file beside the first (srcloop1b: the inventory is taken again after each fetch)
    monkeypatch.setitem(_fn("main").__globals__, "stamp", lambda: "20270102T000000Z")
    assert _main("--root", str(root), "--write")[0] == 0
    assert [p.name for p in sorted(path.parent.iterdir())] == [
        "rows-20270101T000000Z.jsonl",
        "rows-20270102T000000Z.jsonl",
    ]
    assert path.read_bytes() == before


def test_stamp_is_a_utc_second() -> None:
    assert re.fullmatch(r"\d{8}T\d{6}Z", cast("str", _fn("stamp")()))


def test_main_without_write_saves_nothing(tmp_path: Path) -> None:
    root = _root(tmp_path)
    assert _main("--root", str(root))[0] == 0
    assert not (root / "run").exists()


def test_main_refuses_a_root_without_a_catalog_or_a_lake(tmp_path: Path) -> None:
    code, text = _main("--root", str(tmp_path))
    assert (code, "no catalog" in json.loads(text)["refused"]) == (3, True)
    (tmp_path / "meta").mkdir()
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    catalog.close()
    code, text = _main("--root", str(tmp_path), "--write")
    assert (code, "no lake folder" in json.loads(text)["refused"]) == (3, True)
    assert not (tmp_path / "run").exists()


def test_a_folder_of_another_shape_is_told_apart_from_no_folder_in_the_table(tmp_path: Path) -> None:
    """Review: a dataset stored under folders the inventory cannot place printed like one without a folder."""
    root = _root(tmp_path)
    odd = root / "lake" / "upbit.candles_1m" / "KRW-BTC"
    odd.mkdir(parents=True)
    (odd / "KRW-BTC-1-2.parquet").touch()
    day = root / "lake" / CAPTURE / "2026-11-10"
    day.mkdir()
    (day / "notes.txt").touch()  # a capture day without a parquet file is not a day, its file is unplaced
    code, text = _main("--root", str(root))
    lines = {line.split(" | ")[0]: line for line in text.splitlines()}
    assert code == 0
    assert lines["upbit.candles_1m"].endswith(" | yes | 0 | 1")
    assert lines[CAPTURE].endswith(" | yes | 1 | 1")
    w2 = cast("dict[str, dict[str, object]]", _rows(root)[CAPTURE]["windows"])["w2"]
    assert w2["symbols"] == 0


# --- univ3: `--rule v2|v3` ---------------------------------------------------------------------------------------


def _root_v3(tmp_path: Path) -> Path:
    """`_root` plus rule v3: AUSDT alone, 2022-11 .. 2022-12 (v3 cut BUSDT, which has no file)."""
    root = _root(tmp_path)
    catalog = Catalog.open(root / "meta" / "catalog.db")
    row = catalog.conn.execute("select instrument_id from instrument where venue_symbol = 'AUSDT'").fetchone()
    catalog.add_membership(int(row[0]), PIT_RULE_V3, from_ns=_ns(2022, 11), to_ns=_ns(2023, 1))
    catalog.close()
    return root


def _w1(rows: object) -> dict[str, object]:
    row = next(r for r in cast("list[dict[str, object]]", rows) if r["dataset"] == KLINES)
    return cast("dict[str, dict[str, object]]", row["windows"])["w1"]


def test_rule_v3_counts_coverage_against_the_v3_member_months_and_the_default_stays_v2(tmp_path: Path) -> None:
    root = _root_v3(tmp_path)
    v2, v3 = _w1(_fn("run")(root)), _w1(_fn("run")(root, rule=PIT_RULE_V3))
    assert (v2["member_months"], v2["covered"], v2["coverage"]) == (3, 2, 2 / 3)
    assert (v3["member_months"], v3["covered"], v3["coverage"]) == (2, 2, 1.0)


def test_rule_v3_saves_under_its_own_folder_and_leaves_the_v2_rows_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root_v3(tmp_path)
    monkeypatch.setitem(_fn("main").__globals__, "stamp", lambda: "20270101T000000Z")
    code, text = _main("--root", str(root), "--write")  # the default: v2, the old folder
    assert code == 0 and f"{KLINES} | 3 2022-11..2023-01 | 1 | 2/0.667 | " in text
    old = root / "run" / "source-inventory" / "rows-20270101T000000Z.jsonl"
    before = old.read_bytes()
    code, text = _main("--root", str(root), "--write", "--rule", "v3")  # the same second, another folder: no clash
    assert code == 0 and f"{KLINES} | 3 2022-11..2023-01 | 1 | 2/1.000 | " in text
    own = root / "run" / "source-inventory-v3" / "rows-20270101T000000Z.jsonl"
    assert _w1([json.loads(line) for line in own.read_text(encoding="utf-8").splitlines()])["member_months"] == 2
    assert old.read_bytes() == before
    assert [p.name for p in old.parent.iterdir()] == [old.name]
