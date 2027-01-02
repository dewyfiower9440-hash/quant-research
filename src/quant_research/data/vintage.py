"""The record that pins the file versions research reads (task `vintage`, ADR-097). The record logic is pure;
the last section lists the lake (file names, sizes and bytes, never a value).

A source written by `bulk.external.write_monthly` stamps a version with its fetch time and revises old days.
`data.lake.bulk_files` gives a reader the version this record pins for a (dataset, symbol, month), and the newest
one for a month that is not pinned. An entry is added once, when the caller's `eligible` says the month is whole and
settled, with the newest version of that moment; it is never replaced. An entry whose file is gone or has other
bytes is a problem the caller refuses on."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from quant_research.data.lake import VINTAGE_FORMAT, VINTAGE_RECORD, VintageError, is_fetch_stamp, parse_pins

RECORD_NAME = VINTAGE_RECORD  # under <data root>/run/
_NAME = re.compile(r"(?P<symbol>.+)-(?P<month>\d{4}-\d{2})-(?P<version>[^-]+)\.parquet")
_MONTH = re.compile(r"\d{4}-\d{2}")

Key = tuple[str, str, str]
Eligible = Callable[[str, str, str], bool]  # (dataset, symbol, month) -> whole and settled


@dataclass(frozen=True, slots=True)
class Entry:
    """One pinned file. `sha256` is "" when the caller did not hash the file."""

    dataset: str
    symbol: str
    month: str
    version: str
    size: int
    sha256: str

    @property
    def key(self) -> Key:
        return (self.dataset, self.symbol, self.month)

    def path(self, data_root: Path) -> Path:
        name = f"{self.symbol}-{self.month}-{self.version}.parquet"
        return data_root / "lake" / self.dataset / self.month / name


def entry_of(dataset: str, name: str, size: int, sha256: str) -> Entry:
    """The entry of the lake file `<symbol>-<YYYY-MM>-<version>.parquet` of `dataset`."""
    m = _NAME.fullmatch(name)
    if m is None:
        raise VintageError(f"{dataset}/{name} is not a versioned month file")
    return Entry(dataset, m["symbol"], m["month"], m["version"], size, sha256)


def _by_key(entries: Iterable[Entry], what: str) -> dict[Key, Entry]:
    out: dict[Key, Entry] = {}
    for e in entries:
        if e.key in out:
            raise VintageError(f"{what} names {e.dataset} {e.symbol} {e.month} twice")
        out[e.key] = e
    return out


def add_pins(recorded: Sequence[Entry], candidates: Sequence[Entry]) -> tuple[list[Entry], list[Entry]]:
    """(the record with the candidates of new keys added, those added). A key the record already holds keeps its
    entry whatever the candidate says: a pin is never moved."""
    old = _by_key(recorded, "the record")
    added = [e for key, e in sorted(_by_key(candidates, "the lake listing").items()) if key not in old]
    return sorted([*old.values(), *added], key=lambda e: e.key), added


def render_record(entries: Sequence[Entry]) -> str:
    """The record file's text: sorted entries as arrays, one per line, so a diff of two records reads."""
    rows = [
        json.dumps([e.dataset, e.symbol, e.month, e.version, e.size, e.sha256], ensure_ascii=False)
        for e in sorted(_by_key(entries, "the record").values(), key=lambda e: e.key)
    ]
    body = (",\n  ".join(rows)).join(["\n  ", "\n"]) if rows else ""
    return f'{{"format": {VINTAGE_FORMAT}, "entries": [{body}]}}\n'


def parse_record(text: str) -> list[Entry]:
    """The entries of a record file's text (the parser is the readers' own: `data.lake.parse_pins`)."""
    return sorted((Entry(*row) for row in parse_pins(text)), key=lambda e: e.key)


# ---- the lake side (file names, sizes and bytes; never a value) ----


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_record(data_root: Path) -> list[Entry]:
    """The record under `data_root`; no file is an empty record (nothing is pinned yet)."""
    path = data_root / "run" / RECORD_NAME
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as e:
        raise VintageError(f"the vintage record {path} cannot be read: {e}") from e
    return parse_record(text)


def recorded_problems(data_root: Path, recorded: Sequence[Entry], *, hashed: bool = True) -> list[str]:
    """Why the lake no longer holds what the record pins: a pinned file that is gone, has another size or (with
    `hashed`) other bytes."""
    problems: list[str] = []
    for e in sorted(recorded, key=lambda e: e.key):
        where = f"{e.dataset} {e.symbol} {e.month}"
        path = e.path(data_root)
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            problems.append(f"{where}: the pinned version {e.version} is no longer there")
            continue
        if size != e.size:
            problems.append(f"{where}: version {e.version} had size {e.size}, now {size}")
        elif hashed and file_sha256(path) != e.sha256:
            problems.append(f"{where}: version {e.version} has another sha256 than the recorded one")
    return problems


def newest_stamped(
    data_root: Path, datasets: Iterable[str] | None = None, months: Iterable[str] | None = None
) -> list[Entry]:
    """The newest version (size filled, not hashed) of every (dataset, symbol, month) whose versions are all fetch
    stamps: what a reader gets of a month that is not pinned, and what a pin would name. `datasets` / `months`
    narrow the listing (default: every dataset folder and month of the lake). A source-stamped month (Binance
    bulk) is never listed."""
    lake_dir = data_root / "lake"
    if datasets is None:
        folders = sorted(p for p in lake_dir.iterdir() if p.is_dir()) if lake_dir.is_dir() else []
    else:
        folders = [lake_dir / d for d in sorted(set(datasets)) if (lake_dir / d).is_dir()]
    wanted = None if months is None else set(months)
    out: list[Entry] = []
    for folder in folders:
        for month_dir in sorted(m for m in folder.iterdir() if m.is_dir() and _MONTH.fullmatch(m.name)):
            if wanted is not None and month_dir.name not in wanted:
                continue
            by_key: dict[str, dict[str, Path]] = {}
            for f in month_dir.glob(f"*-{month_dir.name}-*.parquet"):
                key, _, version = f.stem.rpartition("-")
                by_key.setdefault(key, {})[version] = f
            for _, versions in sorted(by_key.items()):
                if all(is_fetch_stamp(v) for v in versions):
                    newest = versions[max(versions)]
                    out.append(entry_of(folder.name, newest.name, newest.stat().st_size, ""))
    return out


@dataclass(frozen=True, slots=True)
class PinPlan:
    """What one pass over the lake found. `added` is hashed; `waiting` are the files of months that are not pinned
    and not eligible yet (a reader gets their newest version, which may still move)."""

    record: list[Entry]
    added: list[Entry]
    waiting: list[Entry]
    problems: list[str]


def plan_pins(data_root: Path, recorded: Sequence[Entry], eligible: Eligible) -> PinPlan:
    """The record after pinning every month that is eligible now. With any problem of the recorded entries nothing
    is added: the record is returned as it was."""
    problems = recorded_problems(data_root, recorded)
    held = _by_key(recorded, "the record")
    candidates: list[Entry] = []
    waiting: list[Entry] = []
    for found in newest_stamped(data_root):
        if found.key not in held:
            (candidates if eligible(*found.key) else waiting).append(found)
    if problems:
        return PinPlan(sorted(held.values(), key=lambda e: e.key), [], waiting, problems)
    hashed = [
        Entry(e.dataset, e.symbol, e.month, e.version, e.size, file_sha256(e.path(data_root))) for e in candidates
    ]
    record, added = add_pins(recorded, hashed)
    return PinPlan(record, added, waiting, [])


def campaign_problem(data_root: Path, reads: Mapping[str, Collection[str] | None], months: Iterable[str]) -> str | None:
    """Why a campaign that reads `reads` (dataset -> its lake symbols, None = every symbol) over `months` must not
    start, or None: the record cannot be read, a pinned file is gone or has another size (the tool
    `research_vintage.py` compares the bytes), or a fetch-stamped file it reads is not pinned yet (its values
    could still move under the campaign). A series of the same dataset that no panel reads never stops it."""
    try:
        recorded = read_record(data_root)
    except VintageError as e:
        return f"no readable vintage record ({RECORD_NAME}): {e}"
    problems = recorded_problems(data_root, recorded, hashed=False)
    if problems:
        return f"{len(problems)} pinned file(s) changed, first: {problems[0]}"
    held = {e.key for e in recorded}
    loose = [
        e
        for e in newest_stamped(data_root, reads, months)
        if e.key not in held and ((symbols := reads[e.dataset]) is None or e.symbol in symbols)
    ]
    if loose:
        first = loose[0]
        name = f"{first.dataset} {first.symbol} {first.month}"
        return f"{len(loose)} file(s) the campaign reads are not pinned yet, first: {name}"
    return None
