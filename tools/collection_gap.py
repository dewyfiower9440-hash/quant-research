"""The collection gap of each dataset between the last data the Windows collectors wrote (the copied files) and the
first data the Linux collectors wrote (migrate M2). Read-only: lists file names and times, opens no file.

    uv run python tools/collection_gap.py --root /home/csh/dev/qr-data --cutover 2026-12-20T16:30:00+09:00

A raw segment (`<dataset>_<YYYYMMDDTHH>_<start ns>.jsonl.gz`) and a D0 part (`<start ns>-<pid>.jsonl.gz`) carry the
UTC instant their first record was taken in their name. A file whose start is at or after the cutover was written
on Linux. The end of a file before the cutover is an UPPER BOUND of its last record: its modification time, and for
a raw segment no later than the end of its hour (capture/compress.py writes the .gz after the hour, so the mtime of
a compressed segment is the compression time). Per dataset (`raw/<name>`, `d0/<name>`): that bound before the
cutover, the first start after it, and the seconds in between (a LOWER bound of the gap). Prints one JSON line per
dataset.

D0 parts live in `_parts/<UTC day>/` only until the next 1d run (09:17:15 KST) compacts finished days into daily
files, which carry no start instant and are skipped: measure before the first 1d run after the cutover. A dataset
without parts says so in `note`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path

_START = re.compile(r"(?:^|_)(\d{18,20})(?:-\d+)?\.jsonl(?:\.gz)?$")
_HOUR = re.compile(r"_(\d{8}T\d{2})_\d{18,20}\.jsonl(?:\.gz)?$")
HOUR_NS = 3_600 * 10**9
NO_FILES = "no segment or part files: D0 parts are compacted by the 1d job; measure before its first run"


def start_ns(name: str) -> int | None:
    """The start instant in a segment or part file name, None for any other file."""
    found = _START.search(name)
    return int(found.group(1)) if found else None


def end_ns(name: str, mtime_ns: int) -> int:
    """An upper bound of a file's last record: its mtime, for a raw segment capped at the end of its UTC hour."""
    found = _HOUR.search(name)
    if found is None:
        return mtime_ns
    hour = datetime.strptime(found.group(1), "%Y%m%dT%H").replace(tzinfo=UTC)
    return min(mtime_ns, int(hour.timestamp()) * 10**9 + HOUR_NS)


def gap(files: Iterable[tuple[int, int]], cutover_ns: int) -> dict[str, int | float | None]:
    """`files` = (start ns, end bound ns). Before the cutover: the latest end bound; after: the earliest start."""
    pairs = list(files)
    before = [end for start, end in pairs if start < cutover_ns]
    after = [start for start, _ in pairs if start >= cutover_ns]
    last = max(before) if before else None
    first = min(after) if after else None
    seconds = (first - last) / 1e9 if last is not None and first is not None else None
    return {"last_before_ns": last, "first_after_ns": first, "gap_s": seconds}


def dataset_files(folder: Path) -> list[tuple[int, int]]:
    found: list[tuple[int, int]] = []
    for path in folder.rglob("*.jsonl*"):
        start = start_ns(path.name)
        if start is not None:
            found.append((start, end_ns(path.name, path.stat().st_mtime_ns)))
    return found


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument("--root", type=Path, required=True, help="the data root (qr-data)")
    when = ap.add_mutually_exclusive_group(required=True)
    when.add_argument("--cutover", help="ISO time with an offset: the Linux collectors' start")
    when.add_argument("--cutover-ns", type=int, help="the same as UTC nanoseconds")
    a = ap.parse_args(argv)
    if a.cutover_ns is not None:
        cutover = int(a.cutover_ns)
    else:
        moment = datetime.fromisoformat(a.cutover)
        if moment.tzinfo is None:
            ap.error("--cutover needs an offset (e.g. +09:00)")
        cutover = int(moment.timestamp()) * 10**9
    for top in ("raw", "d0"):
        base = a.root / top
        if not base.is_dir():
            continue
        for folder in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith("_")):
            files = dataset_files(folder)
            row = {
                "dataset": f"{top}/{folder.name}",
                "files": len(files),
                **gap(files, cutover),
                "note": None if files else NO_FILES,
            }
            sys.stdout.write(json.dumps(row) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
