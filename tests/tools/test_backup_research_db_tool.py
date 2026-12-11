"""H6 (c3reg step h): tools/backup_research_db.py makes a checked one-file copy and never overwrites one."""

import hashlib
import json
import runpy
import sqlite3
import types
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, cast

import pytest

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "backup_research_db.py"))


def _fn(name: str) -> Callable[..., Any]:
    f = TOOL[name]
    assert isinstance(f, types.FunctionType)
    return cast(Callable[..., Any], f)


def _source(path: Path, trials: int) -> Path:
    """A WAL database with a `trial` table (what the tool counts), like research.db."""
    with closing(sqlite3.connect(path)) as c:
        c.execute("pragma journal_mode = wal")
        c.execute("create table trial (trial_id integer primary key, note text)")
        c.executemany("insert into trial (note) values (?)", [(f"t{i}",) for i in range(trials)])
        c.commit()
    return path


def _count(path: Path) -> int:
    with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as c:
        return int(c.execute("select count(*) from trial").fetchone()[0])


def test_the_backup_is_one_checked_file_with_the_sources_rows(tmp_path: Path) -> None:
    source = _source(tmp_path / "research.db", 7)
    target = tmp_path / "backups" / "research-x.db"
    out = _fn("backup_research")(source, target)
    assert out["trials"] == 7 == _count(target) == _count(source)
    assert out["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest() and out["size"] == target.stat().st_size
    assert not target.with_name(target.name + ".partial").exists()
    with closing(sqlite3.connect(f"file:{target.as_posix()}?mode=ro", uri=True)) as c:
        assert c.execute("pragma journal_mode").fetchone()[0] == "delete"  # one file, no -wal / -shm


def test_an_existing_backup_or_partial_is_never_overwritten(tmp_path: Path) -> None:
    source = _source(tmp_path / "research.db", 2)
    target = tmp_path / "research-x.db"
    target.write_bytes(b"older backup")
    with pytest.raises(FileExistsError):
        _fn("backup_research")(source, target)
    assert target.read_bytes() == b"older backup"
    other = tmp_path / "research-y.db"
    other.with_name(other.name + ".partial").write_bytes(b"left over")
    with pytest.raises(FileExistsError):
        _fn("backup_research")(source, other)
    assert not other.exists()


def test_the_weekly_run_logs_to_its_log_file(tmp_path: Path) -> None:
    """User decision 2026-12-11: the weekly task runs the backup under pythonw, so its result lands in --log-file."""
    import sys

    source = _source(tmp_path / "research.db", 3)
    target, log = tmp_path / "b" / "research-w.db", tmp_path / "logs" / "research-backup.log"
    stdout, stderr = sys.stdout, sys.stderr
    try:
        code = _fn("main")(["--source", str(source), "--out", str(target), "--log-file", str(log)])
    finally:
        sink = sys.stdout
        sys.stdout, sys.stderr = stdout, stderr
        if sink is not stdout:
            sink.close()
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert code == 0 and "start" in lines[0] and lines[-1]["trials"] == 3 and target.exists()


def test_a_failed_copy_leaves_no_partial_and_the_cli_refuses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    no_trials = tmp_path / "other.db"
    with closing(sqlite3.connect(no_trials)) as c:
        c.execute("create table something (x integer)")
        c.commit()
    target = tmp_path / "research-z.db"
    assert _fn("main")(["--source", str(no_trials), "--out", str(target)]) == 3
    assert "refused" in json.loads(capsys.readouterr().out)
    assert not target.exists() and not target.with_name(target.name + ".partial").exists()
