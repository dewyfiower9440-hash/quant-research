"""ADR-077 decision 6 (task valcal): tools/run_validator.py judges only with the pinned cost table and refuses to run
without it (no silent fall-back to the priors)."""

from __future__ import annotations

import json
import runpy
import sqlite3
from pathlib import Path

import pytest

from quant_research.backtest.cost_calibration import CostCalibration, to_json
from quant_research.validator import process
from quant_research.validator.store import ValidatorStore
from quant_research.validator.verdict import DecisionRule

TOOL = Path(__file__).resolve().parents[2] / "tools" / "run_validator.py"


def _run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str]) -> tuple[int, str]:
    monkeypatch.setattr("sys.argv", [str(TOOL), *args])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(TOOL), run_name="__main__")
    return int(done.value.code or 0), capsys.readouterr().out


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    (tmp_path / "meta").mkdir()
    return tmp_path


def _pin(root: Path, monkeypatch: pytest.MonkeyPatch) -> CostCalibration:
    table = CostCalibration({"AAAUSDT": 0.0001, "BBBUSDT": 0.0002}, {"AAAUSDT|3": 0.0001}, {}, (), ())
    folder = root / "run" / "cost-calibration"
    folder.mkdir(parents=True)
    (folder / f"{table.version_id.replace(':', '-')}.json").write_bytes(to_json(table).encode("utf-8"))
    monkeypatch.setattr(process, "VALIDATOR_CALIBRATION", table.version_id)
    return table


def test_check_calibration_reports_the_pinned_table_and_opens_no_database(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    table = _pin(root, monkeypatch)
    code, out = _run(monkeypatch, capsys, ["--check-calibration"])
    assert code == 0
    assert json.loads(out) == {"calibration": table.version_id, "symbols": 2, "cells": 1, "impact_k": 0}
    assert list((root / "meta").iterdir()) == [] and not (root / "run" / "validator.lock").exists()


@pytest.mark.parametrize("args", [[], ["--check-calibration"]])
def test_without_the_pinned_table_the_validator_refuses_before_any_database(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    monkeypatch.setattr(process, "VALIDATOR_CALIBRATION", "cost-cal-v1:000000000000")
    code, out = _run(monkeypatch, capsys, args)
    assert code == 3
    assert "cost-cal-v1-000000000000.json" in json.loads(out)["refused"]
    assert list((root / "meta").iterdir()) == [] and not (root / "run" / "validator.lock").exists()


def test_a_judging_run_hands_the_pinned_table_to_process_pending(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The real run: catalog, stores and lock open; process_pending receives the loaded table (stand-in: no
    pending request, no holdout read)."""
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog
    from quant_research.research.store import ResearchStore

    table = _pin(root, monkeypatch)
    c = Catalog.open(root / "meta" / "catalog.db")
    bootstrap(c)
    c.close()
    ResearchStore.open(root / "meta" / "research.db").close()
    seen: list[CostCalibration | None] = []

    def fake_pending(
        *_a: object,
        store: ValidatorStore,
        rule: DecisionRule,
        calibration: CostCalibration | None = None,
        **_k: object,
    ) -> list[process.Outcome]:
        store.ensure_budget(process.EPOCH, rule.k, rule_hash=rule.hash())  # the real function's first step
        seen.append(calibration)
        return []

    _add_v2_row(root)
    _approve(root, _submit(root, 1))  # the judging is entered only for an approved pending request (P1a)
    monkeypatch.setattr(process, "process_pending", fake_pending)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 0 and json.loads(out.splitlines()[-1])["processed"] == 0
    assert len(seen) == 1 and seen[0] is not None and seen[0].version_id == table.version_id


def _add_v2_row(root: Path) -> None:
    """A v1 universe and the v2 rows the frozen exclusion list derives from it (BTC: not excluded)."""
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import load_universe, load_universe_v2
    from quant_research.catalog.universe_v2 import EXCLUSIONS_FILE, EXCLUSIONS_SHA256, load_exclusions

    frozen = load_exclusions((TOOL.parents[1] / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256)
    c = Catalog.open(root / "meta" / "catalog.db")
    try:
        load_universe(c, [], {"BTCUSDT": [["2023-01", None]]}, [], [])
        load_universe_v2(c, frozen)
    finally:
        c.close()


def _ready(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog
    from quant_research.research.store import ResearchStore

    _pin(root, monkeypatch)
    c = Catalog.open(root / "meta" / "catalog.db")
    bootstrap(c)
    c.close()
    ResearchStore.open(root / "meta" / "research.db").close()

    def no_pending(*_a: object, store: ValidatorStore, rule: DecisionRule, **_k: object) -> list[process.Outcome]:
        store.ensure_budget(process.EPOCH, rule.k, rule_hash=rule.hash())
        return []

    monkeypatch.setattr(process, "process_pending", no_pending)


def test_validator_refuses_without_v2_rows(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """c3reg: the holdout universe is rule v2; without its rows the validator does not fall back to v1."""
    _ready(root, monkeypatch)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3
    assert "has no binance.um.pit_top100.v2" in json.loads(out.splitlines()[-1])["refused"]
    assert not (root / "meta" / "validator.db").exists()  # refused before the validator's own database
    _add_v2_row(root)
    code, _ = _run(monkeypatch, capsys, [])
    assert code == 0  # the refusal released run/validator.lock


def test_validator_refuses_stale_v2_rows_after_a_v1_reload(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A v1 reload (a new member) without reloading v2 leaves v2 behind: the validator stops instead of judging on
    the smaller universe."""
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import load_universe

    _ready(root, monkeypatch)
    _add_v2_row(root)
    c = Catalog.open(root / "meta" / "catalog.db")
    try:
        load_universe(c, [], {"ETHUSDT": [["2024-01", None]]}, [], [])
    finally:
        c.close()
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "holds stale" in json.loads(out.splitlines()[-1])["refused"]


def test_validator_logs_universe_and_exclusion_sha(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """User addition 1 (c3reg): every run names its universe and the frozen exclusion list, in the run summary and
    as the structlog event `validator.universe` (stderr); the rule hash and validator.db are unchanged."""
    from quant_research.catalog.universe_v2 import EXCLUSIONS_SHA256

    _ready(root, monkeypatch)
    _add_v2_row(root)
    monkeypatch.setattr("sys.argv", [str(TOOL)])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(TOOL), run_name="__main__")
    captured = capsys.readouterr()
    summary = json.loads(captured.out.splitlines()[-1])
    assert int(done.value.code or 0) == 0 and summary["universe"] == "v2"
    assert summary["rule"] == "binance.um.pit_top100.v2" and summary["exclusions_sha256"] == EXCLUSIONS_SHA256
    events = [json.loads(line) for line in captured.err.splitlines() if line.startswith("{")]
    logged = [e for e in events if e.get("event") == "validator.universe"]
    assert logged and logged[0]["universe"] == "v2" and logged[0]["rule"] == "binance.um.pit_top100.v2"
    assert logged[0]["exclusions_sha256"] == EXCLUSIONS_SHA256


def test_validator_refuses_an_outbox_without_the_request_kind(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """P14 = B: research.db before migration 0005 cannot say which request is a cell: exit 3 before validator.db."""
    import sqlite3

    _ready(root, monkeypatch)
    _add_v2_row(root)
    conn = sqlite3.connect(root / "meta" / "research.db")
    try:
        conn.execute("alter table validation_request drop column kind")
    finally:
        conn.close()
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "validation_request.kind" in json.loads(out.splitlines()[-1])["refused"]
    assert not (root / "meta" / "validator.db").exists()
    assert _lock_is_free(root)


def _lock_is_free(root: Path) -> bool:
    from quant_research.capture.lock import InstanceLock

    with InstanceLock(root / "run" / "validator.lock"):
        return True


def test_validator_refuses_when_a_request_names_no_holdout_universe(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """P14 = B: process_pending's refusal (a cell request whose fold names no cell) ends the run with exit 3 and
    the lock released, never a run on the whole universe."""
    from quant_research.validator.store import ValidatorError

    _ready(root, monkeypatch)
    _add_v2_row(root)
    _approve(root, _submit(root, 1))  # the judging is entered only for an approved pending request (P1a)

    def refusing(*_a: object, **_k: object) -> list[process.Outcome]:
        raise ValidatorError("request 1: cell request fold 'f48' names no cell")

    monkeypatch.setattr(process, "process_pending", refusing)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "names no cell" in json.loads(out.splitlines()[-1])["refused"]
    assert _lock_is_free(root)


def test_the_holdout_panel_is_built_on_the_request_s_top_m(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """P14 = B: the tool's holdout provider loads the v2 panel with the cell's top_m (research's top_m_by_month path)
    and keeps panels of different top_m apart."""
    from types import SimpleNamespace

    from quant_research.backtest import panel as panel_module
    from quant_research.backtest import panel_store
    from quant_research.strategy.spec import StrategySpec
    from quant_research.strategy.templates import build

    _ready(root, monkeypatch)
    _add_v2_row(root)
    _approve(root, _submit(root, 1))  # the judging is entered only for an approved pending request (P1a)
    loads: list[tuple[int | None, str]] = []

    def fake_load(*_a: object, top_m: int | None, rule: str, **_k: object) -> SimpleNamespace:
        loads.append((top_m, rule))
        return SimpleNamespace(panel=object(), missing=())

    monkeypatch.setattr(panel_store, "load_universe_panel", fake_load)

    def fake_slice(panel: object, *_a: object, **_k: object) -> object:
        return panel

    monkeypatch.setattr(panel_module, "slice_panel", fake_slice)
    spec = StrategySpec.model_validate(
        build("momentum", {"lookback": 24, "quantile": 0.6}, n=2).model_dump(mode="json")
    )

    def pending(
        *_a: object, store: ValidatorStore, rule: DecisionRule, holdout: process.HoldoutProvider, **_k: object
    ) -> list[process.Outcome]:
        store.ensure_budget(process.EPOCH, rule.k, rule_hash=rule.hash())
        thirty = holdout(spec, "hist", 0, 30)
        assert holdout(spec, "hist", 0, 30) is thirty  # cached
        holdout(spec, "hist", 0, None)
        return []

    monkeypatch.setattr(process, "process_pending", pending)
    code, _out = _run(monkeypatch, capsys, [])
    assert code == 0
    assert loads == [(30, "binance.um.pit_top100.v2"), (None, "binance.um.pit_top100.v2")]


@pytest.mark.parametrize("damage", ["missing", "sha"])
def test_validator_refuses_a_missing_or_changed_exclusion_list(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], damage: str
) -> None:
    """User item 6 (c3reg): the frozen list missing or not matching its pinned sha is a refusal (exit 3), not a
    traceback; the lock is released."""
    from quant_research.catalog import universe_v2

    _ready(root, monkeypatch)
    _add_v2_row(root)
    if damage == "missing":
        monkeypatch.setattr(universe_v2, "EXCLUSIONS_FILE", "docs/universe/no-such-file.json")
    else:
        monkeypatch.setattr(universe_v2, "EXCLUSIONS_SHA256", "0" * 64)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "exclusion" in json.loads(out.splitlines()[-1])["refused"]
    assert not (root / "meta" / "validator.db").exists() and _lock_is_free(root)


def test_validator_rule_hash_unchanged() -> None:
    assert DecisionRule().hash() == "cd87ba40a31843a377ddbf6f5e52a1e9328f82e0b83b42b24b04071bdecfce09"


# ---- ADR-084 code bundle A (P1a, item A): the query gate. Pending requests are judged only under an approval file
# bound to their (request id, spec hash) pairs in submission order and to the current rule hash; a refusal at the
# gate comes before validator.db is created or written, and the judging compares the outbox with the approval again.

REAL_PROCESS_PENDING = process.process_pending  # taken at import, before any test replaces it
APPROVED_AT = "2026-12-01T00:00:00+00:00"  # after the test requests were submitted, before any test runs


def _submit(root: Path, count: int, *, first: int = 1) -> list[int]:
    """`count` pending requests in the outbox (rows only: the gate reads ids, specs and times)."""
    import sqlite3

    ids = list(range(first, first + count))
    conn = sqlite3.connect(root / "meta" / "research.db")
    try:
        for i in ids:
            conn.execute(
                "insert into experiment(experiment_key, spec_hash, spec_json, config_json, created_ns) "
                "values (?,?,?,?,?)",
                (f"key-{i}", f"spec-{i}", "{}", "{}", i),
            )
            conn.execute(
                "insert into trial(trial_id, experiment_key, spec_hash, stage, fold, status, metrics_json, env_id, "
                "code_sha, started_ns, finished_ns) values (?,?,?,'S3',?,'done','{}','ENV-T','abc',?,?)",
                (i, f"key-{i}", f"spec-{i}", "t:momentum@1h|top100|w2:1", i, i + 1),
            )
            conn.execute(
                "insert into validation_request(request_id, trial_id, spec_hash, experiment_key, in_sample_sr, "
                "rule_hash, created_ns, kind) values (?,?,?,?,?,?,?,'precheck')",
                (i, i, f"spec-{i}", f"key-{i}", 0.1, DecisionRule().hash(), i),
            )
        conn.commit()
    finally:
        conn.close()
    return ids


def _body(ids: list[int], **changes: object) -> dict[str, object]:
    body: dict[str, object] = {
        "rule_hash": DecisionRule().hash(),
        "requests": [{"request_id": i, "spec_hash": f"spec-{i}"} for i in ids],
        "decision": "ADR-082 decision 2 (test)",
        "approved_by": "user",
        "approved_at": APPROVED_AT,
    }
    return body | changes


def _approve(root: Path, ids: list[int], **changes: object) -> Path:
    path = root / "run" / "validator-approval.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(_body(ids, **changes)).encode("utf-8"))
    return path


def _judging(monkeypatch: pytest.MonkeyPatch) -> list[list[int]]:
    """Stand-in for the judging: records the request ids each run was let through with."""
    runs: list[list[int]] = []

    def judge(
        *_a: object, store: ValidatorStore, rule: DecisionRule, approved: list[tuple[int, str]], **_k: object
    ) -> list[process.Outcome]:
        store.ensure_budget(process.EPOCH, rule.k, rule_hash=rule.hash())
        runs.append([rid for rid, _ in approved])
        return [process.Outcome(rid, "judged", True) for rid, _ in approved]

    monkeypatch.setattr(process, "process_pending", judge)
    return runs


def _gate(root: Path, monkeypatch: pytest.MonkeyPatch, pending: int) -> list[list[int]]:
    _ready(root, monkeypatch)
    _add_v2_row(root)
    runs = _judging(monkeypatch)
    _submit(root, pending)
    return runs


def _refusal(out: str) -> str:
    return str(json.loads(out.splitlines()[-1])["refused"])


def _validator_files(root: Path) -> list[str]:
    """Every file of the validator's own databases, side files included."""
    return sorted(p.name for p in (root / "meta").glob("validator*"))


def _counts(root: Path) -> dict[str, int]:
    import sqlite3

    conn = sqlite3.connect(root / "meta" / "validator.db")
    try:
        row = conn.execute(
            "select (select count(*) from submission), (select count(*) from holdout_access_log), "
            "(select count(*) from query_budget), (select count(*) from verdict)"
        ).fetchone()
        tables = ("submission", "holdout_access_log", "query_budget", "verdict")
        return {t: int(n) for t, n in zip(tables, row, strict=True)}
    finally:
        conn.close()


def _existing_validator_db(root: Path, *, registered: list[int], refused: list[int]) -> None:
    """A validator.db of earlier runs: `registered` were left unfinished, `refused` are closed."""
    from quant_research.validator.store import Submission

    store = ValidatorStore.open(root / "meta" / "validator.db")
    try:
        rule = DecisionRule()
        store.ensure_budget(process.EPOCH, rule.k, rule_hash=rule.hash())
        for i in registered:
            store.register(Submission(i, f"spec-{i}", rule.hash(), f"key-{i}", 0.1, (), process.EPOCH))
        for i in refused:
            store.record_refused(Submission(i, f"spec-{i}", rule.hash(), f"key-{i}", 0.1, (), process.EPOCH), "test")
    finally:
        store.close()


def test_pending_requests_without_an_approval_file_are_refused_before_validator_db(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = _gate(root, monkeypatch, 2)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3
    assert "2 pending request(s) and no approval" in _refusal(out) and "validator-approval.json" in _refusal(out)
    assert runs == []  # nothing judged: no submission, no access
    assert _validator_files(root) == [] and _lock_is_free(root)


@pytest.mark.parametrize(
    ("named", "why"),
    [
        ([1], "names 1 request(s), 2 are pending; pending request 2 is not named"),
        ([1, 2, 3], "request 3 is not pending"),
        ([2, 1], "position 1 names request 2, the pending one there is 1"),
        ([1, 3], "request 3 is not pending"),
    ],
    ids=["one fewer", "one more", "another order", "another id"],
)
def test_an_approval_naming_other_request_ids_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], named: list[int], why: str
) -> None:
    runs = _gate(root, monkeypatch, 2)
    _approve(root, named)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and why in _refusal(out)
    assert runs == [] and _validator_files(root) == [] and _lock_is_free(root)


def test_an_approval_naming_another_spec_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """M-1: a request id is a plain integer key (reusable after a restore); the approval is bound to the spec too."""
    runs = _gate(root, monkeypatch, 2)
    requests = [{"request_id": 1, "spec_hash": "spec-1"}, {"request_id": 2, "spec_hash": "spec-other"}]
    _approve(root, [1, 2], requests=requests)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3
    assert "request 2 is approved with spec spec-other, its submitted spec is spec-2" in _refusal(out)
    assert runs == [] and _validator_files(root) == []


def test_an_approval_with_another_rule_hash_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = _gate(root, monkeypatch, 2)
    older = "6f442c6d" + "0" * 56  # an approval given under an older rule
    _approve(root, [1, 2], rule_hash=older)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and f"approves rule {older}, not the current rule {DecisionRule().hash()}" in _refusal(out)
    assert runs == [] and _validator_files(root) == [] and _lock_is_free(root)


@pytest.mark.parametrize(
    ("content", "why"),
    [
        (b"{not json", "is not JSON"),
        (b"[1, 2]", "is not a JSON object"),
        (b'{"requests": []}', "has no rule_hash, decision, approved_by, approved_at"),
        (json.dumps({"rule_hash": "0" * 64}).encode("utf-16"), "save the file as UTF-8"),
        (b"{" + b" " * 70_000 + b"}", "is larger than 65536 bytes"),
    ],
    ids=["no json", "no object", "keys missing", "utf-16", "oversized"],
)
def test_an_unreadable_or_incomplete_approval_file_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], content: bytes, why: str
) -> None:
    runs = _gate(root, monkeypatch, 2)
    _approve(root, [1, 2]).write_bytes(content)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and why in _refusal(out) and "run/validator-approval.json" in _refusal(out)
    assert runs == [] and _validator_files(root) == [] and _lock_is_free(root)


def test_a_folder_in_place_of_the_approval_file_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = _gate(root, monkeypatch, 2)
    (root / "run" / "validator-approval.json").mkdir(parents=True)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "cannot be read" in _refusal(out) and "must be a readable file" in _refusal(out)
    assert runs == [] and _validator_files(root) == [] and _lock_is_free(root)


def test_an_approval_file_with_a_byte_order_mark_is_accepted(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = _gate(root, monkeypatch, 2)
    path = _approve(root, [1, 2])
    path.write_bytes(json.dumps(_body([1, 2])).encode("utf-8-sig"))
    assert path.read_bytes()[:3] == bytes([0xEF, 0xBB, 0xBF])
    code, _out = _run(monkeypatch, capsys, [])
    assert code == 0 and runs == [[1, 2]]


def test_an_empty_outbox_needs_no_approval(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """H-1: with nothing pending the run ends at the gate. validator.db is not opened, so a request that arrives
    right after the gate cannot be judged by this run (the judging is never entered)."""
    runs = _gate(root, monkeypatch, 0)
    code, out = _run(monkeypatch, capsys, [])
    summary = json.loads(out.splitlines()[-1])
    assert code == 0 and summary["processed"] == 0 and summary["k"] == DecisionRule().k and summary["used"] == 0
    assert summary["universe"] == "v2" and "approval_sha256" not in summary
    assert runs == [] and _validator_files(root) == [] and _lock_is_free(root)
    assert not (root / "run" / "validator-approval.json").exists()


def test_check_calibration_needs_no_approval(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR-082 decision 2, condition 6: the calibration check runs while the query gate is closed."""
    _gate(root, monkeypatch, 2)  # pending and unapproved
    code, out = _run(monkeypatch, capsys, ["--check-calibration"])
    assert code == 0 and "calibration" in json.loads(out)
    assert _validator_files(root) == [] and not (root / "run" / "validator.lock").exists()


def test_the_approval_template_prints_pending_ids_and_the_rule_hash_and_writes_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """ "Writes nothing" = no validator database or side file (`meta/validator*`), no approval file, no database
    file beside the two that were there (research.db is read read-only; its own -shm / -wal may appear)."""
    runs = _gate(root, monkeypatch, 2)
    before = sorted(p.name for p in (root / "meta").glob("*.db"))
    code, out = _run(monkeypatch, capsys, ["--approval-template"])
    assert code == 0
    assert json.loads(out.splitlines()[-1]) == {
        "rule_hash": DecisionRule().hash(),
        "requests": [{"request_id": 1, "spec_hash": "spec-1"}, {"request_id": 2, "spec_hash": "spec-2"}],
        "retry_registered": [],
        "decision": "",
        "approved_by": "",
        "approved_at": "",
    }
    assert runs == [] and sorted(p.name for p in (root / "meta").glob("*.db")) == before
    assert _validator_files(root) == []
    assert not (root / "run" / "validator-approval.json").exists() and _lock_is_free(root)
    # the printed frame is not an approval until the user fills it in
    (root / "run" / "validator-approval.json").write_bytes(out.splitlines()[-1].encode("utf-8"))
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "decision must be a non-empty string" in _refusal(out)
    assert runs == [] and _validator_files(root) == []


def test_the_approval_template_of_an_empty_outbox_names_no_request(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _gate(root, monkeypatch, 0)
    code, out = _run(monkeypatch, capsys, ["--approval-template"])
    frame = json.loads(out.splitlines()[-1])
    assert code == 0 and frame["requests"] == [] and frame["retry_registered"] == []
    assert _validator_files(root) == []


def test_a_matching_approval_lets_the_run_judge(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """M-2: the run names the approval it ran under (sha256 of the file, the ids, who and when) in the event
    `validator.approval` and in its summary line; nothing of it goes into validator.db."""
    import hashlib

    runs = _gate(root, monkeypatch, 2)
    approval = _approve(root, [1, 2])
    kept = approval.read_bytes()
    monkeypatch.setattr("sys.argv", [str(TOOL)])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(TOOL), run_name="__main__")
    captured = capsys.readouterr()
    assert int(done.value.code or 0) == 0 and runs == [[1, 2]]
    lines = [json.loads(line) for line in captured.out.splitlines()]
    assert lines[:2] == [
        {"request_id": 1, "ack": True, "retry": False},
        {"request_id": 2, "ack": True, "retry": False},
    ]
    sha = hashlib.sha256(kept).hexdigest()
    assert lines[-1]["processed"] == 2 and (root / "meta" / "validator.db").exists()
    assert lines[-1]["approval_sha256"] == sha and lines[-1]["approved_requests"] == [1, 2]
    events = [json.loads(line) for line in captured.err.splitlines() if line.startswith("{")]
    logged = [e for e in events if e.get("event") == "validator.approval"]
    assert len(logged) == 1
    assert {k: logged[0][k] for k in ("sha256", "request_ids", "approved_by", "approved_at", "decision")} == {
        "sha256": sha,
        "request_ids": [1, 2],
        "approved_by": "user",
        "approved_at": APPROVED_AT,
        "decision": "ADR-082 decision 2 (test)",
    }
    assert approval.read_bytes() == kept  # the tool neither rewrites nor removes the user's file


def test_a_request_submitted_after_the_gate_stops_the_real_judging_with_nothing_registered(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """H-1, through the REAL `process_pending`: the gate passes for requests 1 and 2, request 3 arrives just before
    validator.db is opened, and the judging refuses the whole run before the budget row, any submission and any
    holdout access (validator.db itself exists by then)."""
    _gate(root, monkeypatch, 2)
    monkeypatch.setattr(process, "process_pending", REAL_PROCESS_PENDING)
    _approve(root, [1, 2])
    real_open = ValidatorStore.open

    def late(path: Path) -> ValidatorStore:
        _submit(root, 1, first=3)
        return real_open(path)

    monkeypatch.setattr(ValidatorStore, "open", late)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3
    assert "the pending requests changed after the query gate" in _refusal(out)
    assert "pending request 3 is not named" in _refusal(out)
    assert _counts(root) == {"submission": 0, "holdout_access_log": 0, "query_budget": 0, "verdict": 0}
    assert _lock_is_free(root)


def test_a_refusal_leaves_an_existing_validator_db_as_it_was(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-2: with a validator.db of earlier runs, a refusal at the gate changes no row count."""
    runs = _gate(root, monkeypatch, 3)
    _existing_validator_db(root, registered=[], refused=[1])
    before = _counts(root)
    assert before == {"submission": 1, "holdout_access_log": 0, "query_budget": 1, "verdict": 0}
    code, out = _run(monkeypatch, capsys, [])  # requests 2 and 3 pending, no approval
    assert code == 3 and "2 pending request(s) and no approval" in _refusal(out)
    _approve(root, [2])
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "pending request 3 is not named" in _refusal(out)
    assert runs == [] and _counts(root) == before and _lock_is_free(root)


def test_an_approval_is_used_up_by_the_requests_it_named(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Strict on purpose: after a run closed some of the approved requests the pending list is another one, and the
    old file is refused with what to do; a new approval naming the remaining requests lets them through."""
    runs = _gate(root, monkeypatch, 2)
    _approve(root, [1, 2])
    _existing_validator_db(root, registered=[], refused=[1])  # request 1 closed by an earlier run, 2 still pending
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and runs == []
    assert "request 1 is not pending" in _refusal(out)
    assert "names requests that are no longer pending; write a new approval for the remaining ones" in _refusal(out)
    _approve(root, [2])
    code, _out = _run(monkeypatch, capsys, [])
    assert code == 0 and runs == [[2]]


def test_a_request_left_registered_is_judged_again_only_when_the_approval_says_so(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """M-3: a run that registered its requests and failed leaves the pending list unchanged; the same approval must
    not read the holdout again on every run. The approval has to name those requests in `retry_registered`."""
    runs = _gate(root, monkeypatch, 2)
    _approve(root, [1, 2])
    _existing_validator_db(root, registered=[2], refused=[])
    before = _counts(root)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and 'the approval must carry "retry_registered": [2]' in _refusal(out)
    assert "request(s) [2] were registered by an earlier run" in _refusal(out)
    code, out = _run(monkeypatch, capsys, ["--approval-template"])
    assert code == 0 and json.loads(out.splitlines()[-1])["retry_registered"] == [2]
    _approve(root, [1, 2], retry_registered=[1, 2])
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and 'must carry "retry_registered": [2]' in _refusal(out)
    assert runs == [] and _counts(root) == before
    _approve(root, [1, 2], retry_registered=[2])
    code, _out = _run(monkeypatch, capsys, [])
    assert code == 0 and runs == [[1, 2]]


@pytest.mark.parametrize("content", [b"", b"this is no database, whatever its name says" * 40])
def test_an_unreadable_validator_db_is_refused_and_named(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    """L-2: an empty or foreign validator.db is not replaced and not judged over: exit 3 names the file to check."""
    runs = _gate(root, monkeypatch, 1)
    _approve(root, [1])
    path = root / "meta" / "validator.db"
    path.write_bytes(content)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "validator.db exists and cannot be read for the query gate" in _refusal(out)
    assert path.as_posix() in _refusal(out)
    # re-review (low): a file that was never filled has no backup to restore; the message says what the user can do
    assert ("it is empty (0 bytes)" in _refusal(out)) is (content == b"")
    assert runs == [] and path.read_bytes() == content and _lock_is_free(root)


def test_an_empty_run_still_refuses_a_budget_bound_to_another_rule(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Re-review (low): with nothing pending the run no longer goes through `ensure_budget`, so a budget row bound
    to another rule (a rule change without the re-binding) would stay silent until a request and its approval exist.
    The empty run reads the stored rule hash read-only and refuses it as before; the same rule keeps exit 0."""
    runs = _gate(root, monkeypatch, 0)
    _existing_validator_db(root, registered=[], refused=[])
    before = _counts(root)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 0 and json.loads(out.splitlines()[-1])["processed"] == 0
    conn = sqlite3.connect(root / "meta" / "validator.db")
    try:
        conn.execute("update query_budget set rule_hash = ?", ("0" * 64,))
        conn.commit()
    finally:
        conn.close()
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "budget is pre-registered under rule" in _refusal(out)
    assert "tools/rebind_validator_rule.py" in _refusal(out)
    assert runs == [] and _counts(root) == before and _lock_is_free(root)


def test_a_mismatch_midway_still_prints_the_acks_of_the_requests_already_judged(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """P1a leftover: a spec body that changed while the run judged stops the run at that request; the requests judged
    before it are in validator.db by then, so their ack lines are printed before the refusal, which counts them."""
    _gate(root, monkeypatch, 3)
    _approve(root, [1, 2, 3])

    def stops(*_a: object, store: ValidatorStore, rule: DecisionRule, **_k: object) -> list[process.Outcome]:
        store.ensure_budget(process.EPOCH, rule.k, rule_hash=rule.hash())
        raise process.ApprovalMismatch(
            "request 3: the stored spec hashes to x, which is not the approved spec spec-3",
            outcomes=[process.Outcome(1, "judged", True), process.Outcome(2, "error", None)],
        )

    monkeypatch.setattr(process, "process_pending", stops)
    code, out = _run(monkeypatch, capsys, [])
    lines = [json.loads(line) for line in out.splitlines()]
    assert code == 3
    assert lines[:-1] == [
        {"request_id": 1, "ack": True, "retry": False},
        {"request_id": 2, "ack": None, "retry": True},
    ]
    assert "request 3" in _refusal(out) and "is not the approved spec" in _refusal(out)
    assert "1 earlier request(s) of this run were judged before the stop, 2 processed" in _refusal(out)
    assert _lock_is_free(root)


def test_a_mismatch_before_any_judgment_prints_no_ack_and_the_plain_refusal(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _gate(root, monkeypatch, 2)
    _approve(root, [1, 2])

    def stops(*_a: object, **_k: object) -> list[process.Outcome]:
        raise process.ApprovalMismatch("request 1: not the approved spec")

    monkeypatch.setattr(process, "process_pending", stops)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and [json.loads(line) for line in out.splitlines()] == [
        {"refused": "request 1: not the approved spec"}
    ]
