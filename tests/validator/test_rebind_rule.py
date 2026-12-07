"""ADR-076 addendum 2: the one-time re-binding of an epoch's query budget to the strengthened decision rule.
Allowed only while nothing was spent or submitted under the old rule; a dry run by default; a backup before the
change; run by the user (tools/rebind_validator_rule.py)."""

from __future__ import annotations

import json
import runpy
import sqlite3
from pathlib import Path

import pytest

from quant_research.capture.lock import InstanceLock
from quant_research.validator.store import Submission, ValidatorError, ValidatorStore, open_readonly
from quant_research.validator.verdict import DecisionRule

TOOL = Path(__file__).resolve().parents[2] / "tools" / "rebind_validator_rule.py"
# ADR-076 addendum 3: the epoch is bound to option B (addendum 2, stress version 3) since the first re-binding of
# 2026-12-07 (docs/measurements/2026-12-07-validator-rule-rebind.md); the tool now moves it from B to C4(0.25)
OLD = "6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f"
ADR042 = "9755de81269ab9340f2a49378b2700080cadb21e10b23b2f822f1a8bdc87ad5c"  # the rule before that (stress version 2)
NEW = DecisionRule().hash()
EPOCH, K = 2, 20


def _run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str]
) -> tuple[int, dict[str, object]]:
    monkeypatch.setattr("sys.argv", [str(TOOL), *args])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(TOOL), run_name="__main__")
    return int(done.value.code or 0), json.loads(capsys.readouterr().out)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    (tmp_path / "meta").mkdir()
    return tmp_path


def _db(root: Path, *, rule: str = OLD) -> Path:
    path = root / "meta" / "validator.db"
    store = ValidatorStore.open(path)
    try:
        store.ensure_budget(EPOCH, K, rule_hash=rule)
    finally:
        store.close()
    return path


def _bound(path: Path) -> tuple[int, int, str]:
    conn = open_readonly(path)
    try:
        k, used, rule = conn.execute("select k, used, rule_hash from query_budget where epoch = ?", (EPOCH,)).fetchone()
    finally:
        conn.close()
    return int(k), int(used), str(rule)


def _backups(root: Path) -> list[Path]:
    folder = root / "backups" / "validator"
    return sorted(folder.iterdir()) if folder.is_dir() else []


def test_the_new_rule_is_another_hash_than_the_registered_one() -> None:
    assert NEW != OLD and len(NEW) == 64


def test_the_store_rebinds_only_an_untouched_budget_of_the_expected_rule(tmp_path: Path) -> None:
    store = ValidatorStore.open(tmp_path / "v.db")
    try:
        with pytest.raises(ValidatorError, match="no query budget"):
            store.rebind_rule(EPOCH, expected_old=OLD, new=NEW)
        store.ensure_budget(EPOCH, K, rule_hash=OLD)
        with pytest.raises(ValidatorError, match="not the expected"):
            store.rebind_rule(EPOCH, expected_old="f" * 64, new=NEW)
        assert store.budget_rule(EPOCH) == OLD
        with pytest.raises(ValidatorError, match="64 lower-case hex"):
            store.rebind_rule(EPOCH, expected_old=OLD, new="not a hash")
        assert store.access_log() == []
        assert store.rebind_rule(EPOCH, expected_old=OLD, new=NEW) is True
        assert store.budget_rule(EPOCH) == NEW and store.budget(EPOCH) == (K, 0)
        # re-review: the move writes no access-log row (`catalog.calendar.holdout_query_counts` counts every row
        # of that log as a holdout query, and none was made)
        assert store.access_log() == []
        assert store.rebind_rule(EPOCH, expected_old=OLD, new=NEW) is False  # already bound: nothing to do
        store.ensure_budget(EPOCH, K, rule_hash=NEW)  # the validator's own first step now passes
        with pytest.raises(ValidatorError, match="pre-registered under rule"):
            store.ensure_budget(EPOCH, K, rule_hash=OLD)
    finally:
        store.close()


def test_the_store_refuses_once_something_was_submitted_or_spent(tmp_path: Path) -> None:
    store = ValidatorStore.open(tmp_path / "v.db")
    try:
        store.ensure_budget(EPOCH, K, rule_hash=OLD)
        store.register(Submission(1, "spec", OLD, "key", 0.1, ("d",), EPOCH))
        with pytest.raises(ValidatorError, match="1 submissions"):
            store.rebind_rule(EPOCH, expected_old=OLD, new=NEW)
        assert store.budget_rule(EPOCH) == OLD
    finally:
        store.close()
    spent = ValidatorStore.open(tmp_path / "w.db")
    try:
        spent.ensure_budget(EPOCH, K, rule_hash=OLD)
        spent.conn.execute("update query_budget set used = 1 where epoch = ?", (EPOCH,))
        with pytest.raises(ValidatorError, match="1 queries"):
            spent.rebind_rule(EPOCH, expected_old=OLD, new=NEW)
        assert spent.budget_rule(EPOCH) == OLD
    finally:
        spent.close()
    refused = ValidatorStore.open(tmp_path / "x.db")
    try:  # a request refused before registration is a submission of the epoch too
        refused.ensure_budget(EPOCH, K, rule_hash=OLD)
        refused.record_refused(Submission(7, "spec", "e" * 64, "key", 0.1, ("d",), EPOCH), "another rule")
        with pytest.raises(ValidatorError, match="1 submissions"):
            refused.rebind_rule(EPOCH, expected_old=OLD, new=NEW)
        assert refused.budget_rule(EPOCH) == OLD and refused.access_log() == []
    finally:
        refused.close()
    unbound = ValidatorStore.open(tmp_path / "y.db")
    try:  # a budget row from before the rule column: no rule to move from
        unbound.conn.execute("insert into query_budget(epoch, k, used) values (?, ?, 0)", (EPOCH, K))
        with pytest.raises(ValidatorError, match="not the expected"):
            unbound.rebind_rule(EPOCH, expected_old=OLD, new=NEW)
        assert unbound.conn.execute("select rule_hash from query_budget").fetchone()[0] is None
    finally:
        unbound.close()


def test_a_dry_run_reports_and_changes_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _db(root)
    before = path.read_bytes()
    code, out = _run(monkeypatch, capsys, [])
    assert code == 0
    assert out["applied"] is False and out["problem"] is None and out["would_change"] is True
    assert out["expected_old"] == OLD and out["new"] == NEW
    assert out["state"] == {"epoch": EPOCH, "k": K, "used": 0, "rule_hash": OLD, "submissions": 0, "verdicts": 0}
    assert path.read_bytes() == before and _backups(root) == []
    assert not (root / "run" / "validator.lock").exists()


def test_apply_backs_the_database_up_and_binds_the_new_rule(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _db(root)
    code, out = _run(monkeypatch, capsys, ["--apply"])
    assert code == 0 and out["applied"] is True and out["problem"] is None
    assert _bound(path) == (K, 0, NEW)
    (backup,) = _backups(root)
    assert (
        str(backup) == out["backup"] and backup.name.startswith("validator-") and backup.name.endswith("-pre-rebind.db")
    )
    assert _bound(backup) == (K, 0, OLD)  # what was there before the change
    code, again = _run(monkeypatch, capsys, ["--apply"])  # a second run has nothing to do and makes no backup
    assert code == 0 and again["applied"] is False and again["would_change"] is False
    assert len(_backups(root)) == 1 and _bound(path) == (K, 0, NEW)


@pytest.mark.parametrize("apply", [False, True])
def test_a_spent_or_submitted_budget_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], apply: bool
) -> None:
    path = _db(root)
    conn = sqlite3.connect(path)
    conn.execute("update query_budget set used = 3 where epoch = ?", (EPOCH,))
    conn.commit()
    conn.close()
    code, out = _run(monkeypatch, capsys, ["--apply"] if apply else [])
    assert code == 2 and out["applied"] is False and "3 queries" in str(out["problem"])
    assert _bound(path) == (K, 3, OLD) and _backups(root) == []


def test_another_registered_rule_a_missing_budget_and_a_missing_database_are_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _run(monkeypatch, capsys, ["--apply"])
    assert code == 2 and "no validator.db" in str(out["problem"])
    path = _db(root, rule="a" * 64)
    code, out = _run(monkeypatch, capsys, ["--apply"])
    assert code == 2 and "not the expected" in str(out["problem"]) and _bound(path)[2] == "a" * 64
    path.unlink()
    path = _db(root, rule=ADR042)  # a budget still on the rule of ADR-042 skipped option B: refused too
    code, out = _run(monkeypatch, capsys, ["--apply"])
    assert code == 2 and "not the expected" in str(out["problem"]) and _bound(path)[2] == ADR042
    assert NEW not in (OLD, ADR042)
    code, out = _run(monkeypatch, capsys, ["--apply", "--epoch", "3"])
    assert code == 2 and "no query budget" in str(out["problem"])
    assert _backups(root) == []


def test_without_a_backup_nothing_is_changed(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _db(root)
    (root / "backups").mkdir()
    (root / "backups" / "validator").write_bytes(b"in the way")  # the backup folder cannot be made
    code, out = _run(monkeypatch, capsys, ["--apply"])
    assert code == 2 and out["applied"] is False and "backup" in str(out["problem"])
    assert _bound(path) == (K, 0, OLD)


def test_a_copy_that_fails_its_check_is_removed_and_nothing_is_changed(tmp_path: Path) -> None:
    """Review: a failed copy must not be left under a backup's name."""
    source = tmp_path / "validator.db"
    store = ValidatorStore.open(source)
    store.ensure_budget(EPOCH, K, rule_hash=OLD)
    store.close()
    backup = runpy.run_path(str(TOOL))["backup_database"]
    folder = tmp_path / "backups"
    with pytest.raises(ValueError, match="not a sound copy"):  # the copy does not hold the rule it should
        backup(source, folder, stamp="20261207T000000Z", epoch=EPOCH, expected_rule="c" * 64)
    assert list(folder.iterdir()) == []
    made = backup(source, folder, stamp="20261207T000000Z", epoch=EPOCH, expected_rule=OLD)
    assert [p.name for p in folder.iterdir()] == ["validator-20261207T000000Z-pre-rebind.db"] and made.exists()
    with pytest.raises(FileExistsError):  # never over an existing backup
        backup(source, folder, stamp="20261207T000000Z", epoch=EPOCH, expected_rule=OLD)


def test_a_submission_in_the_operational_database_refuses_the_tool(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _db(root)
    store = ValidatorStore.open(path)
    store.register(Submission(1, "spec", OLD, "key", 0.1, ("d",), EPOCH))
    store.close()
    code, out = _run(monkeypatch, capsys, ["--apply"])
    assert code == 2 and "1 submissions" in str(out["problem"]) and out["applied"] is False
    assert _bound(path) == (K, 0, OLD) and _backups(root) == []


def test_a_running_validator_keeps_the_rule_it_started_with(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _db(root)
    with InstanceLock(root / "run" / "validator.lock"):
        code, out = _run(monkeypatch, capsys, ["--apply"])
    assert code == 2 and "validator.lock" in str(out["problem"])
    assert _bound(path) == (K, 0, OLD) and _backups(root) == []
