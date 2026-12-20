"""migrate M2: tools/collection_gap.py (the collection gap between the last data written on Windows and the first
written on Linux). Pure rules on file names and times; the walk reads a temporary tree only."""

from __future__ import annotations

import json
import os
import runpy
import types
from pathlib import Path
from typing import Any, cast

import pytest

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "collection_gap.py"))
NS = 10**9
CUT = 1_797_800_000 * NS  # the Linux start (cutover)


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


START_NS = _fn("start_ns")
GAP = _fn("gap")
END_NS = _fn("end_ns")
MAIN = _fn("main")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("binance.um.basis_20261219T23_1797723446651850300.jsonl.gz", 1797723446651850300),
        ("1797703269130815700-13272.jsonl.gz", 1797703269130815700),
        ("2026-12-18.jsonl.gz", None),  # a daily compacted file: no start instant in the name
        ("notes.txt", None),
    ],
)
def test_start_ns_reads_the_segment_start_from_the_name(name: str, expected: int | None) -> None:
    assert START_NS(name) == expected


def test_gap_runs_from_the_last_write_before_the_cutover_to_the_first_start_after_it() -> None:
    files = [(CUT - 7_200 * NS, CUT - 3_700 * NS), (CUT - 3_600 * NS, CUT - 100 * NS), (CUT + 50 * NS, CUT + 99 * NS)]
    result = cast(dict[str, Any], GAP(files, CUT))
    assert result == {"last_before_ns": CUT - 100 * NS, "first_after_ns": CUT + 50 * NS, "gap_s": 150.0}


def test_gap_without_new_files_has_no_end() -> None:
    result = cast(dict[str, Any], GAP([(CUT - 10 * NS, CUT - 5 * NS)], CUT))
    assert result == {"last_before_ns": CUT - 5 * NS, "first_after_ns": None, "gap_s": None}


def test_gap_without_old_files_has_no_start() -> None:
    result = cast(dict[str, Any], GAP([(CUT + 10 * NS, CUT + 20 * NS)], CUT))
    assert result == {"last_before_ns": None, "first_after_ns": CUT + 10 * NS, "gap_s": None}


def test_a_raw_segment_ends_no_later_than_its_hour_whatever_its_mtime() -> None:
    """capture/compress.py writes the .gz after the hour, so its mtime is the compression time, not the last record."""
    hour_end = 1_797_724_800 * NS  # 2026-12-20T00:00Z, the end of the T23 hour of 2026-12-19
    name = "binance.um.basis_20261219T23_1797723446651850300.jsonl.gz"
    assert END_NS(name, hour_end + 660 * NS) == hour_end  # compressed 11 minutes later
    assert END_NS(name, hour_end - 60 * NS) == hour_end - 60 * NS  # an open segment: its last write
    assert END_NS("1797703269130815700-13272.jsonl.gz", 5 * NS) == 5 * NS  # a D0 part: its mtime


def test_main_says_why_a_dataset_has_no_files(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "d0" / "binance.premium_index" / "2026-12-19.jsonl.gz").parent.mkdir(parents=True)
    (tmp_path / "d0" / "binance.premium_index" / "2026-12-19.jsonl.gz").write_bytes(b"")
    assert MAIN(["--root", str(tmp_path), "--cutover-ns", str(CUT)]) == 0
    row = json.loads(capsys.readouterr().out.splitlines()[0])
    assert row["files"] == 0 and "compacted" in row["note"]


def test_main_reports_each_dataset_of_raw_and_d0(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    old = (
        tmp_path / "raw" / "binance.um.basis" / "2026-12-19" / f"binance.um.basis_20261220T20_{CUT - 600 * NS}.jsonl.gz"
    )
    new = (
        tmp_path / "raw" / "binance.um.basis" / "2026-12-20" / f"binance.um.basis_20261220T20_{CUT + 30 * NS}.jsonl.gz"
    )
    part = tmp_path / "d0" / "binance.premium_index" / "_parts" / "2026-12-19" / f"{CUT - 600 * NS}-42.jsonl.gz"
    for path, mtime_ns in ((old, CUT - 20 * NS), (new, CUT + 60 * NS), (part, CUT - 500 * NS)):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"")
        os.utime(path, ns=(mtime_ns, mtime_ns))
    assert MAIN(["--root", str(tmp_path), "--cutover-ns", str(CUT)]) == 0
    rows = {r["dataset"]: r for r in (json.loads(line) for line in capsys.readouterr().out.splitlines())}
    assert rows["raw/binance.um.basis"]["gap_s"] == 50.0
    assert rows["d0/binance.premium_index"] == {
        "dataset": "d0/binance.premium_index",
        "files": 1,
        "last_before_ns": CUT - 500 * NS,
        "first_after_ns": None,
        "gap_s": None,
        "note": None,
    }
