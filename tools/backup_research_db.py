"""H6 (c3reg): a checked copy of research.db before c3 (and whenever a backup is wanted).

    uv run python tools/backup_research_db.py            # -> <data root>/backups/research-<UTC>.db

The same procedure as `tools/rebind_validator_rule.py` `backup_database`: the source is opened read-only (the online
backup API takes a consistent snapshot while campaigns may write), the copy is written as `<name>.partial`, turned
into one file (journal_mode delete), checked (`integrity_check`, and the copy's trial count before and after the
one-file conversion; the copy is the snapshot, the live source is not counted again), and only then renamed. An
existing backup or `.partial` is never overwritten and nothing is ever deleted (the weekly task adds one file a week;
the backup taken before c3 is kept for good). Prints path, size, sha256.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path


def backup_research(source: Path, target: Path) -> dict[str, object]:
    """Copy `source` to `target` and check it; raises FileExistsError / OSError / sqlite3.Error / ValueError, and
    leaves no `.partial` behind when it fails."""
    partial = target.with_name(target.name + ".partial")
    if target.exists() or partial.exists():
        raise FileExistsError(f"{target} (or its .partial) exists already: a backup is never overwritten")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with (
            closing(sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(partial)) as dst,
        ):
            src.backup(dst)
            trials = int(dst.execute("select count(*) from trial").fetchone()[0])  # the snapshot's own count
            dst.execute("pragma journal_mode = delete")  # one file: a WAL copy grows -wal / -shm files when read
        with closing(sqlite3.connect(f"file:{partial.as_posix()}?mode=ro", uri=True)) as copy:
            ok = copy.execute("pragma integrity_check").fetchone()
            again = int(copy.execute("select count(*) from trial").fetchone()[0])
        if ok is None or ok[0] != "ok" or again != trials:
            raise ValueError(f"{partial} is not a sound copy of {source}")
        partial.replace(target)
    except (OSError, sqlite3.Error, ValueError):
        partial.unlink(missing_ok=True)  # a copy that failed must not be taken for a backup later
        raise
    data = target.read_bytes()
    return {"backup": str(target), "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "trials": trials}


def main(argv: Sequence[str] | None = None) -> int:
    from quant_research.config import load_settings

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", type=Path, default=None, help="default: <data root>/meta/research.db")
    ap.add_argument("--out", type=Path, default=None, help="default: <data root>/backups/research-<UTC>.db")
    ap.add_argument("--log-file", type=Path, default=None, help="append stdout and stderr here (pythonw has none)")
    a = ap.parse_args(argv)
    if a.log_file is not None:  # the weekly task runs it under pythonw (user decision 2026-12-11)
        a.log_file.parent.mkdir(parents=True, exist_ok=True)
        sink = a.log_file.open("a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = sink
        print(json.dumps({"start": datetime.now(UTC).isoformat(timespec="seconds")}))
    root = load_settings().data_root
    source = a.source or root / "meta" / "research.db"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = a.out or root / "backups" / f"research-{stamp}.db"
    try:
        print(json.dumps(backup_research(source, target)))
    except (OSError, sqlite3.Error, ValueError) as e:
        print(json.dumps({"refused": str(e)}))
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
