"""ADR-063: register the data expansion 1 / 2 datasets in the operational catalog. Dry run unless --apply; one time.

    uv run python tools/register_expansion_1.py                                   # dry run: production untouched
    uv run python tools/register_expansion_1.py --apply --downloads-stopped       # the one registration

The dry run copies catalog.db (SQLite online backup, a temporary folder removed at the end), runs the very
registration on the copy (`calendar.register_expansion`: datasets, lag priors, seal epochs 1 -> 2 -> 3 on the joint
calendar) and prints what it added, the checks, every dataset's lag prior, final epoch and research windows, the
bulk files already downloaded for it and what other writers did lately. The production catalog is only read.
--apply (only after the user approved the dry run and stopped the downloads, so that restoring the backup cannot
drop their rows) checks the holdout queries (must be zero), backs the catalog up (online backup, sha256), registers
and verifies the same checks. Exit 0 only when every check passed. --apply does not migrate (a schema other than
this code's is refused) and prints the backup to stderr before the first write."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path


def _utc(ns: int) -> str:
    return datetime.fromtimestamp(ns // 10**9, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> int:
    from quant_research.catalog import calendar as cal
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
    queries = cal.holdout_query_counts(a.validator_db)

    def describe(catalog: Catalog) -> dict[str, dict[str, object]]:
        out: dict[str, dict[str, object]] = {}
        for ds in cal.expansion_ids():
            files = catalog.conn.execute("select count(*) from bulk_file where dataset_id = ?", (ds,)).fetchone()
            seal = catalog.seal(ds)
            out[ds] = {
                "lag_hours": catalog.lag_ns(ds) / 3.6e12,
                "epoch": seal.epoch,
                "research": [[_utc(f), _utc(t)] for f, t in catalog.research_windows(ds)],
                "bulk_files": int(files[0]),
            }
        return out

    def register(catalog: Catalog) -> tuple[dict[str, object], dict[str, bool]]:
        keys = cal.existing_keys(catalog)
        digest = cal.seal_rows_digest(catalog, keys)
        before = cal.catalog_row_counts(catalog)
        pending = cal.pending_expansion(catalog)
        expected = cal.expansion_todo(catalog)  # dataset by dataset, also after a registration cut off half way
        result = cal.register_expansion(catalog)
        after = cal.catalog_row_counts(catalog)
        checks = cal.expansion_checks(
            catalog,
            keys=keys,
            digest=digest,
            before=before,
            expected=expected,
            queries=cal.holdout_query_counts(a.validator_db),
        )
        return {
            "queries": queries,
            "pending": pending,
            "rows_before": before,
            "would_add": expected,
            "added": {t: after[t] - before[t] for t in cal.ROW_TABLES},
            "result": {
                "datasets_added": result.datasets_added,
                "lag_policies_added": result.lag_policies_added,
                "seal_epochs_added": result.seal_epochs_added,
                "moved_to_calendar": len(result.moved_to_calendar),
            },
            "checks": checks,
            "datasets": describe(catalog),
        }, checks

    if not a.apply:
        # production is only read; the copy is opened like --apply opens production (a schema other than this
        # code's is refused, never migrated), so the dry run fails where the registration would
        source = Catalog(sqlite3.connect(f"file:{a.catalog.as_posix()}?mode=ro", uri=True))
        try:
            activity = cal.catalog_activity(source, a.catalog)
            with tempfile.TemporaryDirectory(prefix="qr-adr063-dry-") as tmp:
                cal.backup_catalog(source, Path(tmp) / "catalog.db")
                copy = cal.open_for_registration(Path(tmp) / "catalog.db")
                try:
                    body, checks = register(copy)
                    report = {"applied": False, "activity": activity} | body
                finally:
                    copy.close()
        finally:
            source.close()
        print(json.dumps(report, indent=1))
        return 0 if all(checks.values()) else 1

    cal.require_no_queries(queries)
    catalog = cal.open_for_registration(a.catalog)  # no migration before the backup
    try:
        activity = cal.catalog_activity(catalog, a.catalog)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        backup = cal.backup_catalog(catalog, a.backup_dir / f"catalog-pre-adr063-{stamp}.db")
        backup_info = {"path": str(backup.path), "size": backup.size, "sha256": backup.sha256}
        # Before the first write: if the registration fails below, this names the copy to restore from.
        print(json.dumps({"backup": backup_info}), file=sys.stderr, flush=True)
        body, checks = register(catalog)
        report = {"applied": True, "activity_before": activity, "backup": backup_info} | body
    finally:
        catalog.close()
    print(json.dumps(report, indent=1))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
