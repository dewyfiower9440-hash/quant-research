"""The only module that reads or writes Parquet and raw segment bytes (design v2.1 §5.4; architecture test).

Layout: <data_root>/lake/<dataset>/<UTC day>/<segment stem>.parquet. Files are immutable and named after
the raw segment they came from, so a new compaction never touches a file a reader may hold open.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import polars as pl

from quant_research.errors import AppError
from quant_research.normalize.rows import VERSION_KEYS, RawRecord, Row


@dataclass(frozen=True, slots=True)
class SegmentContent:
    records: list[RawRecord]
    sha256: str
    skipped_bytes: int


def segment_stem(path: Path) -> str:
    name = path.name
    return name[: -len(".jsonl.gz")] if name.endswith(".jsonl.gz") else name[: -len(".jsonl")]


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class SegmentStream:
    """Records of a raw segment, read line by line in constant memory (review #1).

    Only the valid prefix is yielded: the first line that is not newline-terminated or not valid JSON
    ends the records, and it plus everything after it is counted in `skipped_bytes` (a torn tail).
    `records` and `skipped_bytes` are final once iteration is exhausted; `sha256` is of the file bytes.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.sha256 = _file_sha256(path)
        self.records = 0
        self.skipped_bytes = 0

    def __iter__(self) -> Iterator[RawRecord]:
        gz = self.path.name.endswith(".gz")
        with gzip.open(self.path, "rb") if gz else self.path.open("rb") as fh:
            torn = False
            for line in fh:
                if not torn and line.endswith(b"\n"):
                    try:
                        obj = cast(dict[str, object], json.loads(line))
                    except (ValueError, UnicodeDecodeError):
                        torn = True
                    else:
                        if "recv_ns" in obj:
                            self.records += 1
                            yield RawRecord(
                                recv_ns=int(cast(int, obj["recv_ns"])),
                                offset_ms=cast(float | None, obj.get("offset_ms")),
                                clock_suspect=bool(obj.get("clock_suspect", obj.get("offset_ms") is None)),
                                payload=obj.get("payload"),
                            )
                        continue
                torn = True
                self.skipped_bytes += len(line)


def read_segment(path: Path) -> SegmentContent:
    """All records of a raw segment at once (small segments, tests); compaction uses SegmentStream."""
    stream = SegmentStream(path)
    records = list(stream)
    return SegmentContent(records, stream.sha256, stream.skipped_bytes)


def lake_path(data_root: Path, dataset_id: str, stem: str, day: str) -> Path:
    return data_root / "lake" / dataset_id / day / f"{stem}.parquet"


def rows_frame(rows: list[Row]) -> pl.DataFrame:
    """One batch of normalized rows as a columnar frame (the dicts can be dropped right after)."""
    return pl.from_dicts(rows, infer_schema_length=None)


def write_rows(rows: list[Row], target: Path) -> None:
    """Write once: temporary name, then rename to a name nobody has opened yet."""
    write_frames([rows_frame(rows)], target)


def write_frames(frames: list[pl.DataFrame], target: Path) -> None:
    """Concatenate batch frames (a column that was all-null in one batch takes its type from the others)
    and write once: temporary name, then rename to a name nobody has opened yet."""
    target.parent.mkdir(parents=True, exist_ok=True)
    frame = frames[0] if len(frames) == 1 else pl.concat(frames, how="diagonal_relaxed")
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")  # unique per writer process
    frame.write_parquet(tmp, compression="zstd", statistics=True)
    os.replace(tmp, target)


def write_frame(frame: pl.DataFrame, target: Path, *, symbol: str | None = None) -> None:
    """Write a typed frame once (bulk files): temporary name, then rename to a fresh name."""
    target.parent.mkdir(parents=True, exist_ok=True)
    out = frame.with_columns(pl.lit(symbol).alias("symbol")) if symbol is not None else frame
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")  # unique per writer process
    out.write_parquet(tmp, compression="zstd", statistics=True)
    os.replace(tmp, target)


# datasets stored as <symbol>-<month>-<version>.parquet (bulk archives and the T7 external sources): readers get
# one version of each (symbol, month), the pinned one when the vintage record names the month, else the newest
# (below); every version stays on disk as history
VERSIONED_FILE_PREFIXES = ("binance.um.bulk.", "binance.spot.bulk.", "alternative.", "coinmetrics.", "deribit.")


# The vintage readers get (task `vintage`, ADR-097; the root fix of F-036). A source written by
# `bulk.external.write_monthly` stamps a version with its FETCH time, and such a source revises old days: read
# newest, a daily fetch silently changed research-window values. The record `<data root>/run/research-vintage.json`
# pins one version per (dataset, symbol, month), written once a month is known to be whole and settled
# (`tools/research_vintage.py`, `data/vintage.py`); a reader gets a pinned month at that version for good. A month
# that is not pinned, a version stamped by the source (Binance bulk) and a data root without a record read the
# newest version, as before.
VINTAGE_RECORD = "research-vintage.json"  # under <data root>/run/
VINTAGE_FORMAT = 2
_FETCH_STAMP_LENGTH = 24  # YYYYMMDDTHHMMSS + nine nanosecond digits; an upstream LastModified has 19 characters

Pins = dict[tuple[str, str, str], str]  # (dataset, symbol, month) -> the pinned version


class VintageError(AppError):
    """A vintage record that cannot be read, or a pinned file the lake no longer holds."""


def is_fetch_stamp(version: str) -> bool:
    """A version named by `write_monthly`'s fetch time (not by the source's LastModified)."""
    return len(version) == _FETCH_STAMP_LENGTH and version[8] == "T" and (version[:8] + version[9:]).isdigit()


def parse_pins(text: str) -> list[tuple[str, str, str, str, int, str]]:
    """The rows (dataset, symbol, month, version, size, sha256) of a vintage record's text; a key named twice or
    anything else than the format is an error (a reader never guesses which version was meant)."""
    try:
        raw = cast(object, json.loads(text))
    except (ValueError, RecursionError) as e:
        raise VintageError(f"the vintage record is not JSON: {e}") from e
    if not isinstance(raw, dict):
        raise VintageError("the vintage record is not an object")
    doc = cast(dict[str, object], raw)
    rows = doc.get("entries")
    if doc.get("format") != VINTAGE_FORMAT or not isinstance(rows, list):
        raise VintageError(f"the vintage record has no format {VINTAGE_FORMAT} and entries")
    out: list[tuple[str, str, str, str, int, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for row in cast(list[object], rows):
        if not isinstance(row, list) or len(cast(list[object], row)) != 6:
            raise VintageError("a vintage record entry is not [dataset, symbol, month, version, size, sha256]")
        dataset, symbol, month, version, size, sha256 = cast(list[object], row)
        texts = (dataset, symbol, month, version, sha256)
        if not all(isinstance(t, str) for t in texts) or not isinstance(size, int) or isinstance(size, bool):
            raise VintageError("a vintage record entry has a field of the wrong type")
        key = (str(dataset), str(symbol), str(month))
        if key in seen:
            raise VintageError(f"the vintage record names {' '.join(key)} twice")
        seen.add(key)
        out.append((*key, str(version), size, str(sha256)))
    return out


_pins_cache: dict[Path, tuple[tuple[int, int], Pins]] = {}


def pinned_versions(data_root: Path) -> Pins:
    """The pinned version of each (dataset, symbol, month) the record under `data_root` names; no record file = no
    pin. Read again only when the file's time or size changed. An unreadable record is an error, never "no pin":
    a reader would silently move to the newest versions."""
    path = data_root / "run" / VINTAGE_RECORD
    try:
        stat = path.stat()
    except FileNotFoundError:
        return {}
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached = _pins_cache.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise VintageError(f"the vintage record {path} cannot be read: {e}") from e
    pins: Pins = {(d, s, m): v for d, s, m, v, _, _ in parse_pins(text)}
    _pins_cache[path] = (stamp, pins)
    return pins


def picked_bulk_versions(files: list[Path], pins: Pins | None = None, dataset_id: str = "") -> list[Path]:
    """Bulk files are named <symbol>-<YYYY-MM>-<version>.parquet; every version stays on disk as history and a
    reader gets one per symbol and month: the pinned version of `dataset_id` when `pins` names the month (an
    error when that file is not among `files`), else the newest."""
    by_key: dict[str, dict[str, Path]] = {}
    for f in files:
        key, _, version = f.stem.rpartition("-")
        by_key.setdefault(key, {})[version] = f
    picked: list[Path] = []
    for key, versions in by_key.items():
        pinned = pins.get((dataset_id, key[:-8], key[-7:])) if pins else None
        if pinned is None:
            picked.append(versions[max(versions)])
        elif pinned in versions:
            picked.append(versions[pinned])
        else:
            raise VintageError(f"{dataset_id} {key}: the pinned version {pinned} is not in the lake")
    return sorted(picked)


def bulk_files(
    data_root: Path, dataset_id: str, symbols: Iterable[str], months: Iterable[str], *, newest: bool = False
) -> list[Path]:
    """The one version a reader gets of each requested (symbol, month) bulk lake file that exists; nothing else
    is read. A pinned month is read at its pinned version, and a pinned month without any file is an error (not
    "no data"). `newest=True` is the writer's view (`write_monthly` merges over the newest version, so the history
    stays whole): never a reader's."""
    pins = None if newest else pinned_versions(data_root)
    wanted: list[Path] = []
    for month in sorted(set(months)):
        folder = data_root / "lake" / dataset_id / month
        for symbol in sorted(set(symbols)):
            found = sorted(folder.glob(f"{symbol}-{month}-*.parquet"))
            if pins and not found and (dataset_id, symbol, month) in pins:
                raise VintageError(f"{dataset_id} {symbol}-{month}: the pinned file is not in the lake")
            wanted += found
    return picked_bulk_versions(wanted, pins, dataset_id)


def load_bulk(data_root: Path, dataset_id: str, symbols: Iterable[str], months: Iterable[str]) -> BulkRead:
    """Selected bulk files (research panels): rows plus the identity of what was read (path, size) so a
    backtest records exactly which file versions it used."""
    files = bulk_files(data_root, dataset_id, symbols, months)
    parts = [(f.relative_to(data_root).as_posix(), f.stat().st_size) for f in files]
    if not files:
        return BulkRead(pl.DataFrame(), parts)
    return BulkRead(pl.concat([pl.read_parquet(f) for f in files], how="diagonal_relaxed"), parts)


@dataclass(frozen=True, slots=True)
class BulkRead:
    frame: pl.DataFrame
    files: list[tuple[str, int]]


def load_events(
    data_root: Path,
    dataset_id: str,
    days: Iterable[str],
    *,
    symbols: Iterable[str] | None = None,
    columns: Sequence[str] | None = None,
) -> BulkRead:
    """Every lake file of the given UTC day folders (`lake/<dataset>/<YYYY-MM-DD>/*.parquet`, the compacted T0
    segments), only the asked symbols (pushed down to the scan). Research code reads through
    `PointInTime.load_events`, which adds the seal guard."""
    wanted = None if symbols is None else sorted(set(symbols))
    parts: list[tuple[str, int]] = []
    frames: list[pl.DataFrame] = []
    for day in sorted(set(days)):
        for f in sorted((data_root / "lake" / dataset_id / day).glob("*.parquet")):
            scan = pl.scan_parquet(f)
            if columns is not None:
                scan = scan.select(list(columns))
            if wanted is not None:
                scan = scan.filter(pl.col("symbol").is_in(wanted))
            frames.append(scan.collect())
            parts.append((f.relative_to(data_root).as_posix(), f.stat().st_size))
    if not frames:  # nothing read: the asked columns, no rows
        return BulkRead(pl.DataFrame({c: [] for c in columns or ()}), parts)
    return BulkRead(pl.concat(frames, how="diagonal_relaxed"), parts)


def read_lake_rows(path: Path, columns: Sequence[str], predicate: pl.Expr) -> pl.DataFrame:
    """Only the rows of one lake file that match `predicate` (pushed down to the Parquet scan, so a short
    window of a large file is read without materialising the whole file)."""
    return pl.scan_parquet(path).select(list(columns)).filter(predicate).collect()


def read_lake_file(path: Path, columns: Sequence[str] | None = None) -> pl.DataFrame:
    """One immutable lake file as written, for audits (bulk vs REST validation) and the paper feed (one
    file at a time, only the needed columns). Research code reads through the point-in-time API instead."""
    return pl.read_parquet(path, columns=list(columns) if columns is not None else None)


def read_derived_file(path: Path) -> pl.DataFrame:
    """A derived cache file (backtest/panel_store.py shards). Its content was built through the point-in-time
    API (`load_panel`) and its key binds the seal windows, so reading it back is not a raw lake read."""
    return pl.read_parquet(path)


def load_dataset(data_root: Path, dataset_id: str) -> pl.DataFrame:
    """All compacted rows of a dataset. Bitemporal datasets collapse identical repeats to their first
    receipt and keep changed values under the same key as later versions."""
    files = sorted((data_root / "lake" / dataset_id).glob("*/*.parquet"))
    if dataset_id.startswith(VERSIONED_FILE_PREFIXES):
        files = picked_bulk_versions(files, pinned_versions(data_root), dataset_id)
    if not files:
        return pl.DataFrame()
    frame = pl.concat([pl.read_parquet(f) for f in files], how="diagonal_relaxed")
    keys = VERSION_KEYS.get(dataset_id)
    if keys is None:
        return frame
    # live captures carry received_ns; REST backfills carry fetched_ns (they were not observed live)
    order = "received_ns" if "received_ns" in frame.columns else "fetched_ns"
    value_cols = [
        c for c in frame.columns if c not in {*keys, "received_ns", "fetched_ns", "offset_ms", "clock_suspect"}
    ]
    return frame.sort(order).unique(subset=[*keys, *value_cols], keep="first", maintain_order=True).sort([*keys, order])
