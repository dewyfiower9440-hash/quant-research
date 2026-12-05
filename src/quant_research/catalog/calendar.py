"""D2 joint calendar (ADR-065): one block calendar for the bulk and the T0 datasets after the T0 epoch-1 boundaries.

Blocks: J0 = the T0 epoch-1 boundaries (research [T0, T0 + 60 d), holdout [T0 + 60 d, T0 + 90 d)), then R30 / H60
until the holdout days reach 600 (ADR-042 addendum, decision 4): ten more pairs, 630 holdout days, the 600th on
2029-06-25. The bulk datasets move from the ADR-040 epoch 2 to epoch 3 = the four epoch-2 windows unchanged + the
joint blocks (the embargo [2026-11-01, T0) gets no window, so research never reads it); the T0 datasets move from
the ADR-011 epoch 1 to epoch 2 = the joint blocks. Rows are only appended (the seal tables refuse UPDATE and
DELETE); a registration needs zero holdout queries, a backup and an unchanged digest of the existing rows.

The validator still holds its holdout as code constants (`validator/process.py`), so these blocks are a
reservation: the validator reads a J block only after the T1 change (ADR-065)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from quant_research.adapters.sqlite import connect, migrations
from quant_research.catalog.epochs import EPOCH2_WINDOWS
from quant_research.catalog.store import Catalog, CatalogError, SealEpoch, SealRole, SealWindow

DAY_NS = 86_400 * 10**9
# The T0 start (ADR-011): 2026-11-08 10:21:50Z, held equal to `bootstrap.T0_START_NS` by a test. Kept here so the
# bootstrap may import this module later (ADR-063 datasets) without an import cycle.
JOINT_T0_NS = 1_794_133_310_767_502_700
FIRST_RESEARCH_DAYS = 60  # T0 epoch 1 (ADR-011)
FIRST_HOLDOUT_DAYS = 30
RESEARCH_DAYS = 30  # decision 3 (2026-12-03): R30 / H60
HOLDOUT_DAYS = 60
TARGET_HOLDOUT_DAYS = 600  # ADR-042 addendum: the validator's minimum holdout days

BULK_RATIONALE = (
    "ADR-065 joint calendar: epoch-2 windows unchanged; embargo [2026-11-01, T0_START 2026-11-08 10:21:50Z) "
    "unregistered; J0 = T0 epoch-1 blocks, then R30/H60 until 600 holdout days (630, 2029-07-25)"
)
T0_RATIONALE = (
    "ADR-065 joint calendar: J0 = epoch-1 blocks (T0_START 2026-11-08 10:21:50Z), then R30/H60 until 600 holdout "
    "days (630, 2029-07-25)"
)


@dataclass(frozen=True, slots=True)
class Registration:
    epoch: SealEpoch
    windows: tuple[SealWindow, ...]


@dataclass(frozen=True, slots=True)
class BackupInfo:
    path: Path
    size: int
    sha256: str


def joint_blocks(
    t0_ns: int = JOINT_T0_NS,
    *,
    first_research_days: int = FIRST_RESEARCH_DAYS,
    first_holdout_days: int = FIRST_HOLDOUT_DAYS,
    research_days: int = RESEARCH_DAYS,
    holdout_days: int = HOLDOUT_DAYS,
    target_holdout_days: int = TARGET_HOLDOUT_DAYS,
) -> tuple[SealWindow, ...]:
    """Research / holdout_fwd pairs from `t0_ns`, contiguous, until the holdout days reach the target."""
    lengths = (first_research_days, first_holdout_days, research_days, holdout_days, target_holdout_days)
    if min(lengths) <= 0:
        raise CatalogError(f"calendar block lengths must be positive: {lengths}")
    blocks = [
        SealWindow("research", t0_ns, t0_ns + first_research_days * DAY_NS),
        SealWindow(
            "holdout_fwd",
            t0_ns + first_research_days * DAY_NS,
            t0_ns + (first_research_days + first_holdout_days) * DAY_NS,
        ),
    ]
    held = first_holdout_days
    start = blocks[-1].to_ns
    while held < target_holdout_days:
        blocks.append(SealWindow("research", start, start + research_days * DAY_NS))
        blocks.append(
            SealWindow("holdout_fwd", start + research_days * DAY_NS, start + (research_days + holdout_days) * DAY_NS)
        )
        held += holdout_days
        start = blocks[-1].to_ns
    return tuple(blocks)


def holdout_days(blocks: Sequence[SealWindow]) -> int:
    return sum((b.to_ns - b.from_ns) // DAY_NS for b in blocks if b.role == "holdout_fwd")


def holdout_reached_ns(blocks: Sequence[SealWindow], days: int) -> int:
    """The time at which the holdout blocks, summed in order, reach `days` days."""
    left = days * DAY_NS
    for b in blocks:
        if b.role != "holdout_fwd":
            continue
        if b.to_ns - b.from_ns >= left:
            return b.from_ns + left
        left -= b.to_ns - b.from_ns
    raise CatalogError(f"the blocks never reach {days} holdout days ({holdout_days(blocks)})")


def _epoch_of(dataset_id: str, epoch: int, windows: tuple[SealWindow, ...], rationale: str) -> Registration:
    research_until = max(w.to_ns for w in windows if w.role == "research")
    holdout_until = max(w.to_ns for w in windows)
    return Registration(SealEpoch(dataset_id, epoch, research_until, holdout_until, rationale), windows)


def _windows(catalog: Catalog, dataset_id: str, epoch: int) -> tuple[SealWindow, ...]:
    rows = catalog.conn.execute(
        "select role, from_ns, to_ns from seal_window where dataset_id = ? and epoch = ? order by from_ns",
        (dataset_id, epoch),
    ).fetchall()
    return tuple(SealWindow(_role(str(r[0])), int(r[1]), int(r[2])) for r in rows)


def _role(value: str) -> SealRole:
    roles: tuple[SealRole, ...] = ("research", "holdout_hist", "holdout_fwd")
    for role in roles:
        if value == role:
            return role
    raise CatalogError(f"unknown seal window role {value!r}")


def _shape(catalog: Catalog, dataset_id: str, blocks: tuple[SealWindow, ...]) -> str:
    """ "bulk" (ADR-040 epoch 2), "t0" (ADR-011 epoch 1 on the J0 boundaries), "done" (ADR-065) or "other"."""
    e = catalog.seal(dataset_id)
    if e.rationale.startswith("ADR-065"):
        return "done"
    if e.rationale.startswith("ADR-040") and _windows(catalog, dataset_id, e.epoch) == EPOCH2_WINDOWS:
        return "bulk"
    if (
        e.rationale.startswith("ADR-011")
        and not _windows(catalog, dataset_id, e.epoch)
        and (e.research_until_ns, e.holdout_until_ns) == (blocks[0].to_ns, blocks[1].to_ns)
    ):
        return "t0"
    return "other"


def plan_registration(catalog: Catalog, datasets: Sequence[str] | None = None) -> list[Registration]:
    """The epochs to append. Default: every sealed dataset whose latest epoch is the ADR-040 bulk epoch 2 or the
    ADR-011 T0 epoch 1 (other shapes are left alone). With `datasets` (e.g. the ADR-063 ones after their epoch 2),
    exactly those; one already on the calendar is skipped, any other shape is an error."""
    blocks = joint_blocks()
    if datasets is None:
        rows = catalog.conn.execute("select distinct dataset_id from seal_policy order by 1").fetchall()
        chosen, strict = [str(r[0]) for r in rows], False
    else:
        chosen, strict = list(datasets), True
    out: list[Registration] = []
    for ds in chosen:
        shape = _shape(catalog, ds, blocks)
        latest = catalog.seal(ds).epoch
        if shape == "bulk":
            out.append(_epoch_of(ds, latest + 1, (*EPOCH2_WINDOWS, *blocks), BULK_RATIONALE))
        elif shape == "t0":
            out.append(_epoch_of(ds, latest + 1, blocks, T0_RATIONALE))
        elif shape == "other" and strict:
            raise CatalogError(f"{ds} is neither on the ADR-040 epoch 2 nor on the ADR-011 epoch 1: not registered")
    return out


def row_counts(regs: Sequence[Registration]) -> tuple[int, int]:
    """(seal_policy rows, seal_window rows) the registrations add."""
    return len(regs), sum(len(r.windows) for r in regs)


def open_for_registration(path: Path) -> Catalog:
    """Open the catalog for the one registration without migrating it: `Catalog.open` would apply a newer
    migration before the backup is taken, so a schema behind (or ahead of) this code is refused instead."""
    conn = connect(path)
    current = int(conn.execute("pragma user_version").fetchone()[0])
    latest = max(n for n, _ in migrations("quant_research.catalog"))
    if current != latest:
        conn.close()
        raise CatalogError(f"catalog schema is version {current}, this code expects {latest}: {path}")
    return Catalog(conn)


def apply_registration(catalog: Catalog, regs: Sequence[Registration]) -> list[str]:
    """Append each epoch in its own transaction (`Catalog.add_seal_windows`). A dataset another process moved in
    the meantime is skipped only if that epoch now exists."""
    moved: list[str] = []
    for r in regs:
        try:
            catalog.add_seal_windows(r.epoch, r.windows)
        except CatalogError:
            if catalog.seal(r.epoch.dataset_id).epoch >= r.epoch.epoch:
                continue
            raise
        moved.append(r.epoch.dataset_id)
    return moved


def existing_keys(catalog: Catalog) -> frozenset[tuple[str, int]]:
    rows = catalog.conn.execute("select dataset_id, epoch from seal_policy").fetchall()
    return frozenset((str(r[0]), int(r[1])) for r in rows)


def seal_rows_digest(catalog: Catalog, keys: frozenset[tuple[str, int]]) -> str:
    """sha256 over every seal_policy and seal_window row of the given (dataset, epoch) keys, in key order."""
    policies = catalog.conn.execute(
        "select dataset_id, epoch, research_until_ns, holdout_until_ns, rationale, decided_ns from seal_policy "
        "order by dataset_id, epoch"
    ).fetchall()
    windows = catalog.conn.execute(
        "select dataset_id, epoch, role, from_ns, to_ns from seal_window order by dataset_id, epoch, from_ns"
    ).fetchall()
    payload = {
        "policy": [list(r) for r in policies if (str(r[0]), int(r[1])) in keys],
        "window": [list(r) for r in windows if (str(r[0]), int(r[1])) in keys],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def seal_row_counts(catalog: Catalog) -> tuple[int, int]:
    policies = int(catalog.conn.execute("select count(*) from seal_policy").fetchone()[0])
    windows = int(catalog.conn.execute("select count(*) from seal_window").fetchone()[0])
    return policies, windows


def holdout_query_counts(validator_db: Path) -> dict[str, int]:
    """Holdout queries so far, read-only: budget used (every epoch), access-log rows, verdicts. No file = none."""
    if not validator_db.exists():
        return {"used": 0, "access_log": 0, "verdicts": 0}
    conn = sqlite3.connect(f"file:{validator_db.as_posix()}?mode=ro", uri=True)
    try:
        return {
            "used": int(conn.execute("select coalesce(sum(used), 0) from query_budget").fetchone()[0]),
            "access_log": int(conn.execute("select count(*) from holdout_access_log").fetchone()[0]),
            "verdicts": int(conn.execute("select count(*) from verdict").fetchone()[0]),
        }
    finally:
        conn.close()


def require_no_queries(counts: dict[str, int]) -> None:
    if any(v != 0 for v in counts.values()):
        raise CatalogError(f"a holdout was already queried {counts}: the calendar may only be registered before")


# --- ADR-063: the data expansion datasets onto the joint calendar (one registration) ------------------------------
# `bootstrap` is imported inside the functions: the bootstrap may import this module (module docstring constants).

ROW_TABLES = ("dataset", "lag_policy", "seal_policy", "seal_window")
_COUNT_SQL = {
    "dataset": "select count(*) from dataset",
    "lag_policy": "select count(*) from lag_policy",
    "seal_policy": "select count(*) from seal_policy",
    "seal_window": "select count(*) from seal_window",
}


@dataclass(frozen=True, slots=True)
class ExpansionResult:
    datasets_added: int
    lag_policies_added: int
    seal_epochs_added: int  # epochs 1 (ADR-013) and 2 (ADR-040), from `bootstrap_expansion_1`
    moved_to_calendar: tuple[str, ...]  # epoch 3 (ADR-065)


def expansion_ids() -> list[str]:
    from quant_research.catalog.bootstrap import EXPANSION_1_DATASETS

    return [d.dataset_id for d in EXPANSION_1_DATASETS]


def pending_expansion(catalog: Catalog) -> list[str]:
    """The ADR-063 datasets the catalog does not know yet (no dataset row), in registration order."""
    known = {str(r[0]) for r in catalog.conn.execute("select dataset_id from dataset").fetchall()}
    return [ds for ds in expansion_ids() if ds not in known]


def catalog_row_counts(catalog: Catalog) -> dict[str, int]:
    return {t: int(catalog.conn.execute(_COUNT_SQL[t]).fetchone()[0]) for t in ROW_TABLES}


def expected_expansion_rows(n: int) -> dict[str, int]:
    """Rows a registration of `n` new datasets adds: a dataset and a lag row each, seal epochs 1 / 2 / 3, the four
    epoch-2 windows and the epoch-3 windows (the epoch-2 windows again + the joint blocks)."""
    per_epoch3 = len(EPOCH2_WINDOWS) + len(joint_blocks())
    return {"dataset": n, "lag_policy": n, "seal_policy": 3 * n, "seal_window": n * (len(EPOCH2_WINDOWS) + per_epoch3)}


def expansion_todo(catalog: Catalog) -> dict[str, int]:
    """Rows `register_expansion` will add from the catalog as it is now, dataset by dataset: a missing dataset or
    lag row, and every seal epoch (with its windows) still missing up to the joint calendar. Equals
    `expected_expansion_rows(22)` on a catalog without them and 0 after the registration; a registration cut off
    half way (its inserts commit one by one) is counted for what it still lacks."""
    epoch3 = len(EPOCH2_WINDOWS) + len(joint_blocks())
    out: dict[str, int] = {t: 0 for t in ROW_TABLES}
    for ds in expansion_ids():
        has_dataset = catalog.conn.execute("select 1 from dataset where dataset_id = ?", (ds,)).fetchone()
        has_lag = catalog.conn.execute("select 1 from lag_policy where dataset_id = ?", (ds,)).fetchone()
        row = catalog.conn.execute("select max(epoch) from seal_policy where dataset_id = ?", (ds,)).fetchone()
        latest = 0 if row is None or row[0] is None else int(row[0])
        out["dataset"] += has_dataset is None
        out["lag_policy"] += has_lag is None
        out["seal_policy"] += max(3 - latest, 0)
        out["seal_window"] += (len(EPOCH2_WINDOWS) if latest < 2 else 0) + (epoch3 if latest < 3 else 0)
    return out


def register_expansion(catalog: Catalog) -> ExpansionResult:
    """`bootstrap_expansion_1` (datasets, lag priors, epochs 1 -> 2), then the same joint-calendar step as every
    bulk dataset (epoch 2 -> 3). Idempotent: a second call adds nothing."""
    from quant_research.catalog.bootstrap import bootstrap_expansion_1

    boot = bootstrap_expansion_1(catalog)
    moved = apply_registration(catalog, plan_registration(catalog, expansion_ids()))
    return ExpansionResult(boot.datasets_added, boot.lag_policies_added, boot.seal_epochs_added, tuple(moved))


def expansion_checks(
    catalog: Catalog,
    *,
    keys: frozenset[tuple[str, int]],
    digest: str,
    before: dict[str, int],
    expected: dict[str, int],
    queries: dict[str, int],
) -> dict[str, bool]:
    """After `register_expansion`: the rows that existed are unchanged, exactly the `expected` rows were added
    (`expansion_todo` taken before), every ADR-063 dataset is on the joint calendar with the epoch-2 research
    windows kept, and the holdout was still never queried."""
    after = catalog_row_counts(catalog)
    research = [(w.from_ns, w.to_ns) for w in (*EPOCH2_WINDOWS, *joint_blocks()) if w.role == "research"]
    ids = expansion_ids()
    return {
        "existing_rows_unchanged": seal_rows_digest(catalog, keys) == digest,
        "rows_added": {t: after[t] - before[t] for t in ROW_TABLES} == expected,
        "all_on_calendar": all(catalog.seal(ds).rationale == BULK_RATIONALE for ds in ids),
        "research_windows": all(catalog.research_windows(ds) == research for ds in ids),
        "still_no_queries": all(v == 0 for v in queries.values()),
    }


def backup_catalog(catalog: Catalog, dest: Path) -> BackupInfo:
    """A consistent copy through the SQLite online backup API; never overwrites."""
    if dest.exists():
        raise CatalogError(f"backup {dest} exists: refusing to overwrite")
    dest.parent.mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(dest)
    try:
        catalog.conn.backup(target)
    finally:
        target.close()
    data = dest.read_bytes()
    return BackupInfo(dest, len(data), hashlib.sha256(data).hexdigest())


def _utc(ns: int | None) -> str | None:
    return None if ns is None else datetime.fromtimestamp(ns / 1e9, tz=UTC).isoformat(timespec="seconds")


def catalog_activity(catalog: Catalog, db_path: Path) -> dict[str, str | None]:
    """What other writers did lately, as far as the file and the rows tell: file times and the newest row stamps."""

    def mtime(p: Path) -> str | None:
        return _utc(p.stat().st_mtime_ns) if p.exists() else None

    def newest(sql: str) -> str | None:
        row = catalog.conn.execute(sql).fetchone()
        return None if row is None or row[0] is None else _utc(int(row[0]))

    return {
        "db_mtime_utc": mtime(db_path),
        "wal_mtime_utc": mtime(db_path.with_name(db_path.name + "-wal")),
        "bulk_file_last_fetch_utc": newest("select max(fetched_ns) from bulk_file"),
        "gap_last_recorded_utc": newest("select max(recorded_ns) from gap"),
    }
