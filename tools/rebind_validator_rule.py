"""Bind the validator's epoch budget to the current decision rule, once per rule change (ADR-076 addenda 2, 3).

The validator's rule changed before the first holdout query, so its hash changed, and `validator.db` holds the
epoch's budget under the old hash: the validator would refuse to start
(`ValidatorStore.ensure_budget`). This tool moves the budget to the new rule. It is run by the user, by hand.

- A dry run by default: it prints the budget row, what would change and why it may not; it opens the database
  read-only and changes nothing in it (sqlite may leave the `-wal` / `-shm` side files of a WAL database beside
  it: they hold no change). `--apply` makes the change.
- Allowed only while the epoch is untouched: no query spent, no submission, no verdict, and the stored rule is the
  one this tool moves from (`OLD_RULE_HASH`). Anything else is refused: a rule never changes under a submission.
- History: 2026-12-07 the epoch moved from the rule of ADR-042 (`9755de81…`) to option B of addendum 2
  (`6f442c6d…`, docs/measurements/2026-12-07-validator-rule-rebind.md). Addendum 3 (C4(0.25)) moves it from B to
  the current rule (`DecisionRule().hash()`); a budget still on the ADR-042 rule is refused.
- `--apply` first copies the database to `<data root>/backups/validator/validator-<UTC>-pre-rebind.db` (sqlite's
  backup API), checks the copy (integrity, the budget row's stored rule hash), and only then changes the rule. No
  backup, no change. It holds `run/validator.lock`, so a running validator keeps the rule it started with. The
  database itself keeps no record of the move: the backup and this tool's JSON line are the record (keep both).
- A validation request that research queued under the old rule is refused by the validator afterwards (its rule
  is not the epoch's): look for waiting requests first and submit them again under the new rule.

Exit code 0: the dry run found nothing in the way, the change was made, or there was nothing to do. 2: refused.
One JSON line on stdout."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

# option B of ADR-076 addendum 2 (stress version 3: a lag stress must reject H0 at alpha / k): what the epoch is bound
# to since the first re-binding (from 9755de81…, the rule of ADR-042)
OLD_RULE_HASH = "6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f"


def backup_database(source: Path, folder: Path, *, stamp: str, epoch: int, expected_rule: str) -> Path:
    """A checked copy of `source` in `folder`; raises OSError / sqlite3.Error / ValueError when it cannot be made or
    is not what the source held."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"validator-{stamp}-pre-rebind.db"
    partial = target.with_name(target.name + ".partial")  # only a checked copy gets the backup's name
    if target.exists() or partial.exists():
        raise FileExistsError(f"{target} (or its .partial) exists already")
    read_only = f"file:{source.as_posix()}?mode=ro"
    try:
        with closing(sqlite3.connect(read_only, uri=True)) as src, closing(sqlite3.connect(partial)) as dst:
            src.backup(dst)
            dst.execute("pragma journal_mode = delete")  # one file: a WAL copy grows -wal / -shm files when read
        with closing(sqlite3.connect(f"file:{partial.as_posix()}?mode=ro", uri=True)) as copy:
            ok = copy.execute("pragma integrity_check").fetchone()
            row = copy.execute("select rule_hash from query_budget where epoch = ?", (epoch,)).fetchone()
        if ok is None or ok[0] != "ok" or row is None or row[0] != expected_rule:
            raise ValueError(f"{partial} is not a sound copy of the database")
        partial.replace(target)
    except (OSError, sqlite3.Error, ValueError):
        partial.unlink(missing_ok=True)  # a copy that failed must not be taken for a backup later
        raise
    return target


def main() -> int:
    from quant_research.capture.lock import AlreadyRunningError, InstanceLock
    from quant_research.config import load_settings
    from quant_research.validator.process import EPOCH
    from quant_research.validator.store import (
        ValidatorError,
        ValidatorStore,
        open_readonly,
        rebind_problem,
        rebind_state,
    )
    from quant_research.validator.verdict import DecisionRule

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--epoch", type=int, default=EPOCH, help=f"the seal epoch whose budget moves (default {EPOCH})")
    ap.add_argument("--apply", action="store_true", help="make the change (default: a dry run that writes nothing)")
    a = ap.parse_args()
    root = load_settings().data_root
    db = root / "meta" / "validator.db"
    new = DecisionRule().hash()
    out: dict[str, object] = {
        "db": str(db),
        "epoch": a.epoch,
        "expected_old": OLD_RULE_HASH,
        "new": new,
        "state": None,
        "would_change": False,
        "problem": None,
        "applied": False,
        "backup": None,
    }

    def done(code: int) -> int:
        print(json.dumps(out))
        return code

    if not db.exists():
        out["problem"] = f"no validator.db at {db}"
        return done(2)
    try:
        with closing(open_readonly(db)) as conn:
            state = rebind_state(conn, a.epoch)
    except sqlite3.Error as e:
        out["problem"] = f"cannot read {db}: {e}"
        return done(2)
    out["state"] = asdict(state)
    out["problem"] = rebind_problem(state, expected_old=OLD_RULE_HASH, new=new)
    if out["problem"] is not None:
        return done(2)
    out["would_change"] = state.rule_hash != new
    if not a.apply or not out["would_change"]:
        return done(0)
    try:
        lock = InstanceLock(root / "run" / "validator.lock").__enter__()
    except AlreadyRunningError as e:
        out["problem"] = f"a validator holds run/validator.lock: {e}"
        return done(2)
    try:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        try:
            folder = root / "backups" / "validator"
            backup = backup_database(db, folder, stamp=stamp, epoch=a.epoch, expected_rule=OLD_RULE_HASH)
        except (OSError, sqlite3.Error, ValueError) as e:
            out["problem"] = f"no backup, no change: {e}"
            return done(2)
        out["backup"] = str(backup)
        try:  # the conditions are judged again inside the store's own transaction
            store = ValidatorStore.open(db)
            try:
                out["applied"] = store.rebind_rule(a.epoch, expected_old=OLD_RULE_HASH, new=new)
                out["state"] = asdict(rebind_state(store.conn, a.epoch))
            finally:
                store.close()
        except (ValidatorError, sqlite3.Error) as e:  # e.g. another process holds the database: refused, not a crash
            out["problem"] = f"not changed: {e}"
            return done(2)
    finally:
        lock.__exit__(None, None, None)
    return done(0)


if __name__ == "__main__":
    sys.exit(main())
