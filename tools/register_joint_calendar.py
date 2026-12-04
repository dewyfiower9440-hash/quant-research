"""D2 (ADR-065): register the joint calendar in the operational catalog. Dry run unless --apply; one time.

    uv run python tools/register_joint_calendar.py                                   # dry run: read-only
    uv run python tools/register_joint_calendar.py --apply --downloads-stopped       # the one registration

The dry run opens catalog.db read-only and prints the rows it would append (bulk epoch 3, T0 epoch 2), the block
table, the holdout query counts (must be zero), the digest of the existing seal rows and what other writers did
lately. --apply (only after the user approved the dry run and stopped the downloads, so that restoring the backup
cannot drop their rows) checks the queries again, backs the catalog up (online backup, sha256), appends, and
verifies: existing-row digest unchanged, +29 / +690 rows, research windows of epoch 2 kept, still zero queries.
Exit 0 only when every check passed. Opening a WAL database even read-only creates catalog.db-wal / -shm when
they are missing, so `activity.wal_mtime_utc` can be this tool's own open: judge other writers by
`bulk_file_last_fetch_utc` / `gap_last_recorded_utc`. --apply does not migrate (a schema other than this code's
is refused) and prints the backup to stderr before the first write."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path


def _utc(ns: int) -> str:
    return datetime.fromtimestamp(ns // 10**9, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> int:
    from quant_research.catalog import calendar as cal
    from quant_research.catalog.epochs import EPOCH2_WINDOWS
    from quant_research.catalog.store import Catalog
    from quant_research.config import load_settings

    root = load_settings().data_root
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--downloads-stopped", action="store_true", help="required with --apply (user confirmation)")
    ap.add_argument("--catalog", type=Path, default=root / "meta" / "catalog.db")
    ap.add_argument("--validator-db", type=Path, default=root / "meta" / "validator.db")
    ap.add_argument("--backup-dir", type=Path, default=root / "backup")
    a = ap.parse_args()
    if a.apply and not a.downloads_stopped:
        ap.error("--apply needs --downloads-stopped: stop the download tasks first (a restore would drop their rows)")
    if not a.catalog.exists():
        ap.error(f"catalog not found: {a.catalog}")

    blocks = cal.joint_blocks()
    block_table = [{"role": b.role, "from": _utc(b.from_ns), "to": _utc(b.to_ns)} for b in blocks]
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup_path = a.backup_dir / f"catalog-pre-d2-{stamp}.db"
    queries = cal.holdout_query_counts(a.validator_db)

    if not a.apply:
        conn = sqlite3.connect(f"file:{a.catalog.as_posix()}?mode=ro", uri=True)
        catalog = Catalog(conn)
        try:
            regs = cal.plan_registration(catalog)
            keys = cal.existing_keys(catalog)
            report = {
                "applied": False,
                "queries": queries,
                "existing_rows": cal.seal_row_counts(catalog),
                "existing_digest": cal.seal_rows_digest(catalog, keys),
                "would_append": cal.row_counts(regs),
                "bulk_epoch3": sorted(r.epoch.dataset_id for r in regs if r.epoch.rationale == cal.BULK_RATIONALE),
                "t0_epoch2": sorted(r.epoch.dataset_id for r in regs if r.epoch.rationale == cal.T0_RATIONALE),
                "research_until": _utc(max((r.epoch.research_until_ns for r in regs), default=0)),
                "holdout_until": _utc(max((r.epoch.holdout_until_ns for r in regs), default=0)),
                "holdout_days": cal.holdout_days(blocks),
                "holdout_600_reached": _utc(cal.holdout_reached_ns(blocks, cal.TARGET_HOLDOUT_DAYS)),
                "blocks": block_table,
                "backup_would_be": str(backup_path),
                "activity": cal.catalog_activity(catalog, a.catalog),
            }
        finally:
            catalog.close()
        print(json.dumps(report, indent=1))
        return 0

    cal.require_no_queries(queries)
    catalog = cal.open_for_registration(a.catalog)  # no migration before the backup
    try:
        activity = cal.catalog_activity(catalog, a.catalog)
        keys = cal.existing_keys(catalog)
        digest = cal.seal_rows_digest(catalog, keys)
        before = cal.seal_row_counts(catalog)
        regs = cal.plan_registration(catalog)
        add = cal.row_counts(regs)
        epoch2_research = [(w.from_ns, w.to_ns) for w in EPOCH2_WINDOWS if w.role == "research"]
        backup = cal.backup_catalog(catalog, backup_path)
        backup_info = {"path": str(backup.path), "size": backup.size, "sha256": backup.sha256}
        # Before the first write: if a dataset's transaction fails below, this names the copy to restore from.
        print(json.dumps({"backup": backup_info}), file=sys.stderr, flush=True)
        try:
            moved = cal.apply_registration(catalog, regs)
        except Exception:
            print(json.dumps({"failed_rows_now": cal.seal_row_counts(catalog)}), file=sys.stderr, flush=True)
            raise
        after = cal.seal_row_counts(catalog)
        queries_after = cal.holdout_query_counts(a.validator_db)
        bulk = [r.epoch.dataset_id for r in regs if r.epoch.rationale == cal.BULK_RATIONALE]
        checks = {
            "existing_rows_unchanged": cal.seal_rows_digest(catalog, keys) == digest,
            "rows_added": (after[0] - before[0], after[1] - before[1]) == add,
            "all_moved": len(moved) == len(regs),
            "epoch2_research_kept": all(catalog.research_windows(ds)[:2] == epoch2_research for ds in bulk),
            "still_no_queries": all(v == 0 for v in queries_after.values()),
        }
        report = {
            "applied": True,
            "activity_before": activity,
            "backup": backup_info,
            "existing_digest": digest,
            "rows_before": before,
            "rows_after": after,
            "moved": moved,
            "queries_after": queries_after,
            "checks": checks,
        }
    finally:
        catalog.close()
    print(json.dumps(report, indent=1))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
