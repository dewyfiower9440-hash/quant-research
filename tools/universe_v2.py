"""Rule `binance.um.pit_top100.v2` (c3reg): freeze the non-crypto exclusion list, then load v2 membership rows.

    uv run python tools/universe_v2.py exclusions                 # dry run: the list it would freeze, and its sha256
    uv run python tools/universe_v2.py exclusions --write         # writes docs/universe/pit_top100-v2-exclusions.json
    uv run python tools/universe_v2.py load-catalog               # dry run on a temporary copy: monthly v1 / v2 counts
    uv run python tools/universe_v2.py load-catalog --write       # backup, then INSERT the v2 rows (user-approved)

The list is built from ONE exchangeInfo snapshot (default: the last record of the 2026-12-10 folder) and the
reviewed manual entries (`catalog.universe_v2.MANUAL_EXCLUSIONS`). `exclusions --write` refuses to replace a
different file: a new list is a new rule version. `load-catalog` reads the frozen file (sha256 pinned); its dry run
only reads production (a temporary copy takes the insert), `--write` backs the catalog up first and never touches
the v1 rows.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from quant_research.catalog import calendar as cal
from quant_research.catalog.store import Catalog
from quant_research.catalog.universe_load import (
    PIT_RULE_V1,
    load_universe_v2,
    month_start_ns,
    rule_rows,
    v2_membership,
)
from quant_research.catalog.universe_v2 import (
    EXCLUSIONS_FILE,
    EXCLUSIONS_SHA256,
    Exclusion,
    build_exclusions,
    exclusions_json,
    load_exclusions,
)
from quant_research.config import load_settings
from quant_research.data.lake import SegmentStream

REPO = Path(__file__).resolve().parents[1]
SNAPSHOT_DAY = "2026-12-10"


def snapshot_symbols(path: Path) -> list[Mapping[str, object]]:
    last: object = None
    for rec in SegmentStream(path):
        last = rec.payload
    if not isinstance(last, dict) or "symbols" not in last:
        raise SystemExit(f"{path}: no exchangeInfo payload with symbols")
    return cast(list[Mapping[str, object]], cast(dict[str, object], last)["symbols"])


def default_snapshot(raw: Path) -> Path:
    folder = raw / "binance.um.exchange_info" / SNAPSHOT_DAY
    files = sorted(p for p in folder.glob("*.jsonl*") if not p.name.endswith(".tmp"))
    if not files:
        raise SystemExit(f"no exchangeInfo snapshot under {raw / 'binance.um.exchange_info' / SNAPSHOT_DAY}")
    return files[-1]


def _day(ns: int) -> str:
    return "whole life" if ns == 0 else datetime.fromtimestamp(ns // 10**9, UTC).strftime("%Y-%m-%d")


def cmd_exclusions(a: argparse.Namespace) -> int:
    snapshot = a.snapshot or default_snapshot(load_settings().data_root / "raw")
    exclusions = build_exclusions(snapshot_symbols(snapshot))
    raw = exclusions_json(exclusions, snapshot=snapshot.name)
    sha = hashlib.sha256(raw).hexdigest()
    for e in exclusions:
        print(json.dumps({"symbol": e.symbol, "class": e.cls, "detail": e.detail, "from": _day(e.from_ns),
                          "source": e.source, "reason": e.reason}, ensure_ascii=False))  # fmt: skip
    print(json.dumps({"snapshot": snapshot.name, "exclusions": len(exclusions), "sha256": sha, "write": a.write}))
    if a.write:
        out = REPO / EXCLUSIONS_FILE
        if out.exists() and out.read_bytes() != raw:
            print(json.dumps({"refused": f"{out} exists with other content: a new list is a new rule version"}))
            return 1
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
    return 0


def monthly_counts(
    v1: Sequence[tuple[int, int, int | None]], v2: Sequence[tuple[int, int, int | None]], months: Sequence[str]
) -> list[dict[str, object]]:
    """Members at each month start under v1 and v2. Top 30 takes the 30 largest v2 members by the previous month's
    volume (refilled, `top_m_by_month`), so it stays 30 while v2 holds 30; top 100 is v2 itself (no refill)."""
    out: list[dict[str, object]] = []
    for month in months:
        at = month_start_ns(month)
        n1 = sum(1 for _, a, b in v1 if a <= at and (b is None or b > at))
        n2 = sum(1 for _, a, b in v2 if a <= at and (b is None or b > at))
        out.append({"month": month, "v1": n1, "v2": n2, "excluded": n1 - n2, "top30_v2": min(30, n2), "top100_v2": n2})
    return out


def months_between(first: str, last: str) -> list[str]:
    y, m = (int(x) for x in first.split("-"))
    out: list[str] = []
    while f"{y:04d}-{m:02d}" <= last:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def load_frozen() -> list[Exclusion]:
    return load_exclusions((REPO / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256)


def cmd_load_catalog(a: argparse.Namespace) -> int:
    root = load_settings().data_root
    path = a.catalog or root / "meta" / "catalog.db"
    exclusions = load_frozen()
    months = months_between("2020-01", "2026-11")
    if not a.write:
        source = Catalog(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True))  # production only read
        try:
            with tempfile.TemporaryDirectory(prefix="qr-universe-v2-dry-") as tmp:
                cal.backup_catalog(source, Path(tmp) / "catalog.db")
                copy = cal.open_for_registration(Path(tmp) / "catalog.db")
                try:
                    v1 = [(i, s, e) for i, _, s, e in rule_rows(copy, PIT_RULE_V1)]
                    v2 = v2_membership(copy, exclusions)
                    inserted = load_universe_v2(copy, exclusions)
                finally:
                    copy.close()
        finally:
            source.close()
        for row in monthly_counts(v1, v2, months):
            print(json.dumps(row))
        summary: dict[str, object] = {"applied": False, "v1_rows": len(v1), "v2_rows": len(v2)}
        summary |= {"would_insert": inserted, "exclusions_sha256": EXCLUSIONS_SHA256}
        print(json.dumps(summary))
        return 0
    catalog = cal.open_for_registration(path)  # no migration before the backup
    try:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = cal.backup_catalog(catalog, a.backup or root / "backups" / f"catalog-before-universe-v2-{stamp}.db")
        print(json.dumps({"backup": str(backup.path), "size": backup.size, "sha256": backup.sha256}), flush=True)
        inserted = load_universe_v2(catalog, exclusions)
    finally:
        catalog.close()
    print(json.dumps({"applied": True, "v2_rows_inserted": inserted, "exclusions_sha256": EXCLUSIONS_SHA256}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("exclusions", help="build (and with --write freeze) the exclusion list")
    ex.add_argument("--snapshot", type=Path, default=None, help="an exchangeInfo segment file (default: 2026-12-10)")
    ex.add_argument("--write", action="store_true")
    ex.set_defaults(run=cmd_exclusions)
    lc = sub.add_parser("load-catalog", help="dry run on a copy (default) or, with --write, insert the v2 rows")
    lc.add_argument("--catalog", type=Path, default=None, help="default: <data root>/meta/catalog.db")
    lc.add_argument("--backup", type=Path, default=None, help="backup file (default: <data root>/backups/...)")
    lc.add_argument("--write", action="store_true", help="only after the user approved the dry run's table")
    lc.set_defaults(run=cmd_load_catalog)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    return int(a.run(a))


if __name__ == "__main__":
    raise SystemExit(main())
