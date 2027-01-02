"""Rule `binance.um.pit_top100.v3` (univ3, ADR-095): v2 without the contracts that stopped trading.

    uv run python tools/universe_v3.py exclusions [--write]      # the v2 list plus later non-crypto listings
    uv run python tools/universe_v3.py daily [--write]           # zero-volume and missing days of the 1d bars
    uv run python tools/universe_v3.py spans [--write]           # what v3 would hold: counts, nothing loaded
    uv run python tools/universe_v3.py load-catalog [--apply]    # dry run on a copy; --apply backs up, then loads

Always `--root <data root>` on Linux (default: the settings' data root). Everything is a dry run without its flag.

The base is the catalog's frozen v2 rows (or, after a first load, what that load recorded) plus the months after
them from the newest universe report; nothing before that edge is computed again, because a report built again
gives another past (F-039). `daily` reads the source's 1d klines (S3, monthly zips, daily zips for a month that
has no monthly file yet) and keeps dates only: the days whose bar has quote volume 0 and the member days without
a bar. Days an earlier days file already decided are not fetched again. `load-catalog` changes v3 rows only, and
only the tail (`catalog.universe_load.load_universe_v3`); it records what it loaded in
`run/universe-v3-loaded.json`.

Exit 0 done, 1 refused, 3 a check failed (nothing written), 4 the source refused (418 / 429).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import httpx

from quant_research.bulk.s3 import listing
from quant_research.catalog import calendar as cal
from quant_research.catalog.store import Catalog, CatalogError
from quant_research.catalog.universe_load import (
    PIT_RULE_V2,
    PIT_RULE_V3,
    load_universe_v3,
    month_start_ns,
    rule_spans,
)
from quant_research.catalog.universe_v2 import (
    EXCLUSIONS_FILE,
    EXCLUSIONS_SHA256,
    Exclusion,
    build_exclusions,
    load_exclusions,
    v2_spans,
)
from quant_research.catalog.universe_v3 import (
    DAY_NS,
    EXCLUSIONS_FILE_V3,
    EXCLUSIONS_SHA256_V3,
    LOADED_FILE,
    V2_FROZEN_EDGE,
    Span,
    base_problem,
    day_from_key,
    day_key,
    day_of,
    days_of_klines,
    dead_cut_all,
    exclusions_json_v3,
    exclusions_problem,
    extend_base,
    member_days,
    month_after,
    month_key,
    rows_sha256,
)
from quant_research.config import load_settings
from quant_research.data.lake import SegmentStream

REPO = Path(__file__).resolve().parents[1]
VISION = "https://data.binance.vision"
MONTHLY = "data/futures/um/monthly/klines/{symbol}/1d/"
DAILY = "data/futures/um/daily/klines/{symbol}/1d/"
WINDOWS = {"w1": ("2020-01-01", "2022-12-31"), "w2": ("2024-12-01", "2026-06-30")}  # research windows, inclusive
LOADED = LOADED_FILE
# never under bulk/: the bulk tools take the newest `bulk/universe-*.json` for the universe report (F-040)
DAYS_DIR = "run/universe-v3"
Spans = dict[str, list[Span]]


class SourceRefused(Exception):
    """The source answered 418 / 429: stop, never retry in this run."""


class CheckFailed(Exception):
    """A consistency check failed: nothing is written."""


# ----------------------------------------------------------------------------- small readers


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)


def _json(doc: object) -> bytes:
    return (json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8")


def _spans_of(doc: Mapping[str, Sequence[Sequence[int | None]]]) -> Spans:
    return {s: [(int(cast(int, a)), None if b is None else int(b)) for a, b in rows] for s, rows in doc.items()}


def _rows_sha(spans: Mapping[str, Sequence[Span]]) -> str:
    return rows_sha256(spans)


def newest_report(root: Path) -> Path:
    files = sorted(p for p in (root / "bulk").glob("universe-2*.json"))
    if not files:
        raise CheckFailed(f"no universe report under {root / 'bulk'}")
    return files[-1]


def report_spans(doc: Mapping[str, object]) -> Spans:
    raw = cast(Mapping[str, Sequence[Sequence[str | None]]], doc["spans"])
    return {
        s: [(month_start_ns(str(a)), None if b is None else month_start_ns(str(b))) for a, b in rows]
        for s, rows in raw.items()
    }


def frozen_exclusions() -> tuple[list[Exclusion], str, bool]:
    """(the v3 list, its sha256, pinned?). Before the list is pinned in code it is read as it is and named unpinned."""
    raw = (REPO / EXCLUSIONS_FILE_V3).read_bytes()
    sha = _sha(raw)
    pinned = EXCLUSIONS_SHA256_V3 is not None
    exclusions = load_exclusions(raw, sha256=EXCLUSIONS_SHA256_V3 or sha)
    v2 = load_exclusions((REPO / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256)
    problem = exclusions_problem(v2, exclusions)
    if problem:
        raise CheckFailed(f"the v3 exclusion list is not the v2 list plus later listings: {problem}")
    return exclusions, sha, pinned


def read_loaded(root: Path) -> dict[str, object] | None:
    path = root / LOADED
    return cast(dict[str, object], json.loads(path.read_text(encoding="utf-8"))) if path.exists() else None


# ----------------------------------------------------------------------------- the base and the cut


@dataclass(frozen=True, slots=True)
class Base:
    spans: Spans
    frozen: Spans
    edge_ns: int
    last_ns: int
    report: str
    report_sha: str
    exclusions_sha: str
    pinned: bool


def build_base(root: Path, catalog: Catalog, report: Path | None) -> Base:
    """The frozen spans (the last load's base, or the catalog's v2 rows before any load) plus the report's later
    months. The frozen part must come out unchanged."""
    path = report or newest_report(root)
    raw = path.read_bytes()
    doc = cast(Mapping[str, object], json.loads(raw))
    exclusions, ex_sha, pinned = frozen_exclusions()
    loaded = read_loaded(root)
    if loaded is None:
        frozen, edge_ns = rule_spans(catalog, PIT_RULE_V2), month_start_ns(V2_FROZEN_EDGE)
    else:
        frozen = _spans_of(cast(Mapping[str, Sequence[Sequence[int | None]]], loaded["base"]))
        edge_ns = month_start_ns(str(loaded["last_month"]))
    if not frozen:
        raise CheckFailed(f"the catalog has no rows of {PIT_RULE_V2} to start from")
    last_ns = month_start_ns(str(cast(Sequence[str], doc["months"])[-1]))
    spans = extend_base(frozen, v2_spans(report_spans(doc), exclusions), edge_ns=edge_ns, last_ns=last_ns)
    problem = base_problem(frozen, spans, edge_ns=edge_ns)
    if problem:
        raise CheckFailed(f"the frozen part of the base changed: {problem}")
    return Base(spans, frozen, edge_ns, last_ns, path.name, _sha(raw), ex_sha, pinned)


def default_as_of(base: Base, now_ns: int) -> int:
    """Two days before today (the source publishes a day's file about a day later), never past the base's last
    month."""

    return min(day_of(now_ns) - 2, day_of(month_after(base.last_ns) - 1))


def as_of_problem(base: Base, as_of_day: int) -> str | None:
    """A load fixes membership up to its as-of day. Past the base's last month that would fix the last month's
    members for days the next report decides, and every later refresh would be refused as a change of the past."""

    last_day = day_of(month_after(base.last_ns) - 1)
    if as_of_day > last_day:
        return (
            f"the as-of day {day_key(as_of_day)} is after {day_key(last_day)}, the end of the report's last month "
            f"{month_key(base.last_ns)}: wait for the next month's universe report"
        )
    return None


def newest_days(root: Path) -> Path | None:
    files = sorted((root / DAYS_DIR).glob("universe-v3-days-*.json"))
    return files[-1] if files else None


def read_days(path: Path) -> dict[str, object]:
    return cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))


# ----------------------------------------------------------------------------- daily: the source's 1d bars


def _get(client: httpx.Client, url: str) -> httpx.Response:
    r = client.get(url)
    if r.status_code in (418, 429):
        raise SourceRefused(f"{url}: HTTP {r.status_code}")
    return r


def _zip_text(blob: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        return z.read(z.namelist()[0]).decode("utf-8")


def _listing(client: httpx.Client, prefix: str) -> set[str]:
    try:
        return {key for key, _, _ in listing(client, prefix)}
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (418, 429):
            raise SourceRefused(str(e)) from e
        raise


def fetch_symbol_days(
    client: httpx.Client, symbol: str, days: AbstractSet[int], *, sleep: Callable[[float], None]
) -> tuple[set[int], set[int], int]:
    """(days with a bar, zero-volume days, requests) of `symbol` among `days`. A month without a monthly zip is
    read from the daily zips; a day with neither has no bar. A listing or a download that fails is an error, never
    "no bars"."""
    known: set[int] = set()
    zero: set[int] = set()
    if not days:
        return known, zero, 0
    requests = 1
    monthly = _listing(client, MONTHLY.format(symbol=symbol))
    daily: set[str] | None = None
    for month in sorted({month_key(day * DAY_NS) for day in days}):
        key = f"{MONTHLY.format(symbol=symbol)}{symbol}-1d-{month}.zip"
        texts: list[str] = []
        if key in monthly:
            r = _get(client, f"{VISION}/{key}")
            r.raise_for_status()
            requests += 1
            texts.append(_zip_text(r.content))
            sleep(0.05)
        else:
            if daily is None:
                daily = _listing(client, DAILY.format(symbol=symbol))
                requests += 1
            prefix = f"{DAILY.format(symbol=symbol)}{symbol}-1d-{month}-"
            for day_file in sorted(k for k in daily if k.startswith(prefix)):
                if day_from_key(day_file[len(prefix) - 8 : len(prefix) + 2]) not in days:
                    continue
                r = _get(client, f"{VISION}/{day_file}")
                r.raise_for_status()
                requests += 1
                texts.append(_zip_text(r.content))
                sleep(0.05)
        for text in texts:
            k, z = days_of_klines(text)
            known |= k & days
            zero |= z & days
    return known, zero, requests


def expected_days(spans: Sequence[Span], *, as_of_day: int) -> set[int]:
    """The days the dead cut looks at: every member day and the eve of each span."""
    days = member_days(spans, as_of_day=as_of_day)
    days |= {day_of(start) - 1 for start, _ in spans if day_of(start) - 1 <= as_of_day}
    return days


def _rows(spans: Sequence[Span]) -> list[list[int | None]]:
    return [[a, b] for a, b in spans]


def covered_days(entry: Mapping[str, object] | None) -> set[int]:
    """The days an entry of a days file already decided: what its own spans needed up to its own as-of day."""
    if entry is None:
        return set()
    spans = _spans_of({"s": cast(Sequence[Sequence[int | None]], entry["spans"])})["s"]
    return expected_days(spans, as_of_day=day_from_key(str(entry["until"])))


def entry_current(entry: Mapping[str, object] | None, spans: Sequence[Span], as_of_day: int) -> bool:
    return entry is not None and entry["until"] == day_key(as_of_day) and entry["spans"] == _rows(spans)


def cmd_daily(a: argparse.Namespace, client: httpx.Client | None, sleep: Callable[[float], None]) -> int:
    root = a.root
    catalog = _open_ro(root)
    try:
        base = build_base(root, catalog, a.report)
    finally:
        catalog.close()
    as_of_day = day_from_key(a.as_of) if a.as_of else default_as_of(base, time.time_ns())
    if (late := as_of_problem(base, as_of_day)) is not None:
        raise CheckFailed(late)
    out = root / DAYS_DIR / f"universe-v3-days-{day_key(as_of_day).replace('-', '')}.json"
    previous = newest_days(root)
    doc: dict[str, object]
    if out.exists():
        doc = read_days(out)  # resume this run
    else:
        doc = {"as_of": day_key(as_of_day), "complete": False, "symbols": {}, "previous": None}
        if previous is not None:
            old = read_days(previous)
            if not old.get("complete"):
                raise CheckFailed(
                    f"{previous.name} is not complete: finish it with --as-of {old['as_of']} or remove it first"
                )
            if day_from_key(str(old["as_of"])) >= as_of_day:
                raise CheckFailed(f"{previous.name} already reaches {old['as_of']}")
            doc |= {"previous": previous.name, "symbols": old["symbols"]}
    symbols = cast(dict[str, dict[str, object]], doc["symbols"])
    # a day is fetched once: what an entry's own spans needed up to its own as-of day stays as it was decided
    want = {
        s: expected_days(base.spans[s], as_of_day=as_of_day) - covered_days(symbols.get(s))
        for s in sorted(base.spans)
        if not entry_current(symbols.get(s), base.spans[s], as_of_day)
    }
    summary: dict[str, object] = {"as_of": day_key(as_of_day), "symbols": len(base.spans), "todo": len(want)}
    summary |= {"file": out.name, "previous": doc["previous"], "report": base.report, "write": bool(a.write)}
    if not a.write:
        months = sum(len({month_key(day * DAY_NS) for day in days}) for days in want.values())
        print(json.dumps(summary | {"months_upper_bound": months}))
        return 0
    own = client or httpx.Client(timeout=30.0, headers={"User-Agent": "universe-v3"})
    requests = 0
    lagging: list[str] = []
    done = False
    try:
        for i, (symbol, days) in enumerate(want.items()):
            # the day before the as-of day is read again, also when an earlier file decided it: it tells a day the
            # source has not published yet from a day without a bar
            probe = days | {as_of_day - 1} if as_of_day in days else days
            seen_days, zero, n = fetch_symbol_days(own, symbol, probe, sleep=sleep)
            known, zero = seen_days & days, zero & days
            requests += n
            if as_of_day in days and as_of_day not in known and as_of_day - 1 in seen_days:
                lagging.append(symbol)  # a bar yesterday, none on the as-of day: most likely not published yet
                continue
            entry = symbols.get(symbol, {"zero": [], "missing": []})
            old_zero = {day_from_key(str(k)) for k in cast(Sequence[str], entry["zero"])}
            old_missing = {day_from_key(str(k)) for k in cast(Sequence[str], entry["missing"])}
            symbols[symbol] = {
                "until": day_key(as_of_day),
                "spans": _rows(base.spans[symbol]),
                "zero": [day_key(day) for day in sorted(old_zero | zero)],
                "missing": [day_key(day) for day in sorted(old_missing | (days - known))],
            }
            if i % 20 == 19:
                _write(out, _json(doc))
                print(json.dumps({"done": i + 1, "of": len(want), "requests": requests}), flush=True)
        if lagging:
            raise CheckFailed(
                f"{len(lagging)} symbols have a bar the day before {day_key(as_of_day)} and none on it, e.g. "
                f"{lagging[:3]}: the source has most likely not published that day yet; run again later (same "
                "--as-of) or remove the file and choose an earlier day"
            )
        doc["complete"] = True
        doc |= {"report": base.report, "report_sha256": base.report_sha, "generated_utc": datetime.now(UTC).isoformat()}
        done = True
    except SourceRefused as e:
        print(json.dumps({"refused_by_source": str(e), "requests": requests}))
        return 4
    finally:
        if not done or doc["complete"]:
            _write(out, _json(doc))  # what was fetched is kept, also when a request failed
        if client is None:
            own.close()
    print(json.dumps(summary | {"requests": requests, "complete": True}))
    return 0


# ----------------------------------------------------------------------------- spans: what v3 would hold


@dataclass(frozen=True, slots=True)
class Result:
    base: Base
    spans: Spans
    as_of_day: int
    days_file: str
    days_sha: str
    summary: dict[str, object]


def compute(root: Path, catalog: Catalog, report: Path | None, days: Path | None) -> Result:
    base = build_base(root, catalog, report)
    path = days or newest_days(root)
    if path is None:
        raise CheckFailed("no days file: run `daily --write` first")
    raw = path.read_bytes()
    doc = cast(dict[str, object], json.loads(raw))
    if not doc.get("complete"):
        raise CheckFailed(f"{path.name} is not complete")
    as_of_day = day_from_key(str(doc["as_of"]))
    if (late := as_of_problem(base, as_of_day)) is not None:
        raise CheckFailed(f"{path.name}: {late}")
    entries = cast(dict[str, dict[str, Sequence[str]]], doc["symbols"])
    absent = sorted(set(base.spans) - set(entries))
    if absent:
        raise CheckFailed(f"{path.name} has no days for {len(absent)} base symbols, e.g. {absent[:3]}")
    stale = sorted(
        s for s in base.spans if not entry_current(cast(Mapping[str, object], entries[s]), base.spans[s], as_of_day)
    )
    if stale:  # made for another report: days this base needs may never have been fetched
        raise CheckFailed(
            f"{path.name} was made for other spans of {len(stale)} symbols, e.g. {stale[:3]}: run `daily --write`"
        )
    zero = {s: frozenset(day_from_key(k) for k in entries[s]["zero"]) for s in base.spans if entries[s]["zero"]}
    missing_days = {s: frozenset(day_from_key(k) for k in entries[s]["missing"]) for s in base.spans}
    spans = dead_cut_all(base.spans, zero, as_of_day=as_of_day, missing_days=missing_days)
    before = {s: member_days(rows, as_of_day=as_of_day) for s, rows in base.spans.items()}
    after = {s: member_days(spans.get(s, []), as_of_day=as_of_day) for s in base.spans}
    removed = {s: before[s] - after[s] for s in base.spans if before[s] - after[s]}
    added = sorted(s for s in base.spans if after[s] - before[s])
    if added:
        raise CheckFailed(f"the dead cut added member days for {added[:3]}")
    windows: dict[str, object] = {}
    for name, (first, last) in WINDOWS.items():
        lo, hi = day_from_key(first), day_from_key(last)
        per = {s: sum(1 for day in days_ if lo <= day <= hi) for s, days_ in removed.items()}
        windows[name] = {"member_days_removed": sum(per.values()), "symbols": sum(1 for n in per.values() if n)}
    edge_members = {s for s, rows in base.frozen.items() if rows and rows[-1][1] is None}
    tail_first = {
        s
        for s, rows in base.spans.items()
        if any(a <= month_after(base.edge_ns) and (b is None or b > month_after(base.edge_ns)) for a, b in rows)
    }
    missing = sum(1 for s in base.spans for k in entries[s]["missing"] if day_from_key(k) in before[s])
    summary: dict[str, object] = {
        "rule": PIT_RULE_V3,
        "as_of": day_key(as_of_day),
        "report": base.report,
        "days_file": path.name,
        "edge_month": month_key(base.edge_ns),
        "last_month": month_key(base.last_ns),
        "base_symbols": len(base.spans),
        "base_rows": sum(len(r) for r in base.spans.values()),
        "v3_symbols": len(spans),
        "v3_rows": sum(len(r) for r in spans.values()),
        "symbols_cut": len(removed),
        "symbols_dropped": len(base.spans) - len(spans),
        "member_days_removed": sum(len(v) for v in removed.values()),
        "windows": windows,
        "member_days_without_a_bar": missing,
        "tail_first_month_left": len(edge_members - tail_first),
        "tail_first_month_joined": len(tail_first - edge_members) if base.last_ns > base.edge_ns else 0,
        "exclusions_sha256": base.exclusions_sha,
        "exclusions_pinned": base.pinned,
    }
    return Result(base, spans, as_of_day, path.name, _sha(raw), summary)


def _open_ro(root: Path) -> Catalog:
    return Catalog(sqlite3.connect(f"file:{(root / 'meta' / 'catalog.db').as_posix()}?mode=ro", uri=True))


def cmd_spans(a: argparse.Namespace) -> int:
    catalog = _open_ro(a.root)
    try:
        result = compute(a.root, catalog, a.report, a.days)
    finally:
        catalog.close()
    print(json.dumps(result.summary))
    if a.write:
        base = result.base.spans
        cut = [
            {"symbol": s, "base": [[a_, b] for a_, b in base[s]], "v3": [[a_, b] for a_, b in result.spans.get(s, [])]}
            for s in sorted(base)
            if base[s] != result.spans.get(s, [])
        ]
        out = a.root / DAYS_DIR / f"spans-{day_key(result.as_of_day).replace('-', '')}.json"
        _write(out, _json({"summary": result.summary, "changed": cut}))
        print(json.dumps({"written": out.name, "changed_symbols": len(cut)}))
    return 0


# ----------------------------------------------------------------------------- load-catalog


def loaded_record(result: Result) -> dict[str, object]:
    return {
        "rule": PIT_RULE_V3,
        "as_of": day_key(result.as_of_day),
        "loaded_until_ns": (result.as_of_day + 1) * DAY_NS,
        "last_month": month_key(result.base.last_ns),
        "report": result.base.report,
        "report_sha256": result.base.report_sha,
        "days_file": result.days_file,
        "days_sha256": result.days_sha,
        "exclusions_sha256": result.base.exclusions_sha,
        "rows": sum(len(r) for r in result.spans.values()),
        "rows_sha256": _rows_sha(result.spans),
        "base": {s: [[a, b] for a, b in rows] for s, rows in sorted(result.base.spans.items())},
        "loaded_utc": datetime.now(UTC).isoformat(),
    }


def loaded_until(root: Path, catalog: Catalog) -> int | None:
    """The recorded load's horizon; the catalog's v3 rows must be the rows that load wrote."""
    loaded = read_loaded(root)
    if loaded is None:
        return None
    have = rule_spans(catalog, PIT_RULE_V3)
    if _rows_sha(have) != loaded["rows_sha256"]:
        raise CheckFailed(f"the catalog's {PIT_RULE_V3} rows are not the rows {LOADED} recorded")
    return int(cast(int, loaded["loaded_until_ns"]))


def cmd_load_catalog(a: argparse.Namespace) -> int:
    root = a.root
    path = root / "meta" / "catalog.db"
    if not a.apply:
        source = _open_ro(root)
        try:
            result = compute(root, source, a.report, a.days)
            until = loaded_until(root, source)
            with tempfile.TemporaryDirectory(prefix="qr-universe-v3-dry-") as tmp:
                cal.backup_catalog(source, Path(tmp) / "catalog.db")
                copy = cal.open_for_registration(Path(tmp) / "catalog.db")
                try:
                    others = _other_rules(copy)
                    got = load_universe_v3(copy, result.spans, loaded_until_ns=until)
                    if _other_rules(copy) != others:
                        raise CheckFailed("the load changed rows of another rule")
                finally:
                    copy.close()
        finally:
            source.close()
        print(json.dumps(result.summary))
        print(json.dumps({"applied": False, "would_insert": got.inserted, "would_delete": got.deleted,
                          "would_add_instruments": got.instruments}))  # fmt: skip
        return 0
    if EXCLUSIONS_SHA256_V3 is None:
        print(json.dumps({"refused": "the v3 exclusion list is not pinned in code (EXCLUSIONS_SHA256_V3)"}))
        return 1
    catalog = cal.open_for_registration(path)  # no migration before the backup
    try:
        result = compute(root, catalog, a.report, a.days)
        until = loaded_until(root, catalog)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = cal.backup_catalog(catalog, a.backup or root / "backups" / f"catalog-before-universe-v3-{stamp}.db")
        print(json.dumps({"backup": str(backup.path), "size": backup.size, "sha256": backup.sha256}), flush=True)
        others = _other_rules(catalog)
        got = load_universe_v3(catalog, result.spans, loaded_until_ns=until)
        if _other_rules(catalog) != others:  # cannot happen: the loader names v3 in every statement
            raise CheckFailed("the load changed rows of another rule: restore the backup")
        _write(root / LOADED, _json(loaded_record(result)))
    finally:
        catalog.close()
    print(json.dumps(result.summary))
    print(
        json.dumps({"applied": True, "inserted": got.inserted, "deleted": got.deleted, "instruments": got.instruments})
    )
    return 0


def _other_rules(catalog: Catalog) -> list[tuple[object, ...]]:
    return [
        tuple(row)
        for row in catalog.conn.execute(
            "select instrument_id, rule_version, from_ns, to_ns from universe_membership where rule_version != ? "
            "order by 1, 2, 3",
            (PIT_RULE_V3,),
        )
    ]


# ----------------------------------------------------------------------------- exclusions


def snapshot_symbols(path: Path) -> list[Mapping[str, object]]:
    last: object = None
    for rec in SegmentStream(path):
        last = rec.payload
    if not isinstance(last, dict) or "symbols" not in last:
        raise CheckFailed(f"{path}: no exchangeInfo payload with symbols")
    return cast(list[Mapping[str, object]], cast(dict[str, object], last)["symbols"])


def newest_snapshot(raw: Path) -> Path:
    folders = sorted(p for p in (raw / "binance.um.exchange_info").iterdir() if p.is_dir())
    for folder in reversed(folders):
        files = sorted(p for p in folder.glob("*.jsonl*") if not p.name.endswith(".tmp"))
        if files:
            return files[-1]
    raise CheckFailed(f"no exchangeInfo snapshot under {raw / 'binance.um.exchange_info'}")


def cmd_exclusions(a: argparse.Namespace) -> int:
    snapshot = a.snapshot or newest_snapshot(a.root / "raw")
    v2 = load_exclusions((REPO / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256)
    held = {e.symbol for e in v2}
    later = [e for e in build_exclusions(snapshot_symbols(snapshot)) if e.symbol not in held]
    v3 = sorted([*v2, *later], key=lambda e: e.symbol)
    problem = exclusions_problem(v2, v3)
    if problem:
        raise CheckFailed(problem)
    raw = exclusions_json_v3(v3, snapshot=f"{snapshot.parent.name}/{snapshot.name}")
    for e in later:
        at = "whole life" if e.from_ns == 0 else datetime.fromtimestamp(e.from_ns // 10**9, UTC).strftime("%Y-%m-%d")
        print(json.dumps({"added": e.symbol, "class": e.cls, "detail": e.detail, "from": at, "source": e.source}))
    print(json.dumps({"snapshot": f"{snapshot.parent.name}/{snapshot.name}", "v2": len(v2), "added": len(later),
                      "exclusions": len(v3), "sha256": _sha(raw), "write": bool(a.write)}))  # fmt: skip
    if a.write:
        out = REPO / EXCLUSIONS_FILE_V3
        if out.exists() and out.read_bytes() != raw:
            print(json.dumps({"refused": f"{out} exists with other content: a new list is a new rule version"}))
            return 1
        _write(out, raw)
    return 0


# ----------------------------------------------------------------------------- entry


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=None, help="data root (default: the settings' data root)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("exclusions")
    ex.add_argument("--snapshot", type=Path, default=None, help="an exchangeInfo segment file (default: the newest)")
    ex.add_argument("--write", action="store_true")
    da = sub.add_parser("daily")
    da.add_argument("--report", type=Path, default=None, help="universe report (default: the newest)")
    da.add_argument("--as-of", default=None, help="last UTC day to read, YYYY-MM-DD (default: two days ago)")
    da.add_argument("--write", action="store_true")
    for name in ("spans", "load-catalog"):
        p = sub.add_parser(name)
        p.add_argument("--report", type=Path, default=None)
        p.add_argument("--days", type=Path, default=None, help="days file (default: the newest)")
    sub.choices["spans"].add_argument("--write", action="store_true")
    sub.choices["load-catalog"].add_argument("--apply", action="store_true")
    sub.choices["load-catalog"].add_argument("--backup", type=Path, default=None)
    return ap


def main(
    argv: Sequence[str] | None = None,
    *,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    a = build_parser().parse_args(argv)
    a.root = a.root or load_settings().data_root
    try:
        if a.cmd == "exclusions":
            return cmd_exclusions(a)
        if a.cmd == "daily":
            return cmd_daily(a, client, sleep)
        if a.cmd == "spans":
            return cmd_spans(a)
        return cmd_load_catalog(a)
    except (CheckFailed, CatalogError, ValueError) as e:
        print(json.dumps({"check_failed": f"{type(e).__name__}: {e}"}))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
