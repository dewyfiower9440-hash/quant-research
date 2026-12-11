"""Research migration 0005 (P14 = B, c3reg): every validation request states its kind, 'cell' or 'precheck'."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from quant_research.research.store import ResearchStore

INSERT = (
    "insert into validation_request(trial_id, spec_hash, experiment_key, in_sample_sr, rule_hash, created_ns, "
    "kind) values (1, 'h', 'k', 0.1, 'r', 1, ?)"
)


def test_migration_0005_adds_the_request_kind_with_its_check(tmp_path: Path) -> None:
    store = ResearchStore.open(tmp_path / "r.db")
    try:
        conn = store.conn
        assert int(conn.execute("pragma user_version").fetchone()[0]) == 5
        columns = {str(r[1]): str(r[2]) for r in conn.execute("pragma table_info(validation_request)")}
        assert columns["kind"] == "TEXT"
        conn.execute("pragma foreign_keys = off")  # the column's check alone, without a trial behind the row
        for kind in ("cell", "precheck"):
            conn.execute(INSERT, (kind,))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute(INSERT, ("other",))
    finally:
        store.close()
