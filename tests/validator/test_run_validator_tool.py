"""ADR-077 decision 6 (task valcal): tools/run_validator.py judges only with the pinned cost table and refuses to run
without it (no silent fall-back to the priors)."""

from __future__ import annotations

import json
import runpy
import sqlite3
from pathlib import Path

import pytest

from quant_research.backtest.cost_calibration import CostCalibration, to_json
from quant_research.catalog import universe_v3
from quant_research.catalog.universe_load import month_start_ns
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

    _add_v3_rows(root, monkeypatch)
    _approve(root, _submit(root, 1))  # the judging is entered only for an approved pending request (P1a)
    monkeypatch.setattr(process, "process_pending", fake_pending)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 0 and json.loads(out.splitlines()[-1])["processed"] == 0
    assert len(seen) == 1 and seen[0] is not None and seen[0].version_id == table.version_id


V3_RULE = "binance.um.pit_top100.v3"
V3_SPANS: dict[str, list[tuple[int, int | None]]] = {"BTCUSDT": [(month_start_ns("2023-01"), None)]}


def _write_v3_record(root: Path, spans: dict[str, list[tuple[int, int | None]]], **changes: object) -> Path:
    """The record `tools/universe_v3.py load-catalog --apply` leaves: the pinned exclusion list and the rows' digest."""
    record: dict[str, object] = {
        "exclusions_sha256": universe_v3.EXCLUSIONS_SHA256_V3,
        "rows_sha256": universe_v3.rows_sha256(spans),
    }
    path = root / universe_v3.LOADED_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record | changes), encoding="utf-8")
    return path


def _load_v3(root: Path, spans: dict[str, list[tuple[int, int | None]]], *, loaded_until_ns: int | None) -> None:
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import load_universe_v3

    c = Catalog.open(root / "meta" / "catalog.db")
    try:
        load_universe_v3(c, spans, loaded_until_ns=loaded_until_ns)
    finally:
        c.close()


def _pin_v3_past(monkeypatch: pytest.MonkeyPatch, spans: dict[str, list[tuple[int, int | None]]]) -> str:
    """The code's pinned digest names the real catalog's past: a test pins the past of its own rows."""
    sha = universe_v3.past_rows_sha256(spans, universe_v3.V3_PAST_UNTIL_NS)
    monkeypatch.setattr(universe_v3, "V3_PAST_SHA256", sha)
    return sha


def _add_v3_rows(root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The catalog's v3 rows (BTC, open), the record of the load that wrote them and their past pinned as the
    code pins the real one. Returns the pinned past digest."""
    assert universe_v3.EXCLUSIONS_SHA256_V3 is not None  # the real pinned list: the record is written under it
    _load_v3(root, V3_SPANS, loaded_until_ns=None)
    _write_v3_record(root, V3_SPANS)
    return _pin_v3_past(monkeypatch, V3_SPANS)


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


def test_validator_refuses_without_v3_rows(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """univ3b: the holdout universe is rule v3; without its rows the validator does not fall back to v2 or v1,
    even when a load record and v2 rows are there."""
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import PIT_RULE_V2, load_universe, load_universe_v2, rule_rows
    from quant_research.catalog.universe_v2 import EXCLUSIONS_FILE, EXCLUSIONS_SHA256, load_exclusions

    _ready(root, monkeypatch)
    frozen = load_exclusions((TOOL.parents[1] / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256)
    c = Catalog.open(root / "meta" / "catalog.db")
    try:
        load_universe(c, [], {"BTCUSDT": [["2023-01", None]]}, [], [])
        load_universe_v2(c, frozen)
        assert rule_rows(c, PIT_RULE_V2)  # what the validator judged on before: not enough now
    finally:
        c.close()
    _write_v3_record(root, V3_SPANS)
    _pin_v3_past(monkeypatch, V3_SPANS)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3
    assert f"has no {V3_RULE} rows" in _refusal(out)
    assert not (root / "meta" / "validator.db").exists()  # refused before the validator's own database
    _load_v3(root, V3_SPANS, loaded_until_ns=None)
    code, _ = _run(monkeypatch, capsys, [])
    assert code == 0  # the refusal released run/validator.lock


def test_validator_refuses_v3_rows_whose_past_is_not_the_pinned_one(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """univ3b: a membership that changed before the first load's horizon (every holdout day lies there) stops the
    run, also when a record written afterwards vouches for the changed rows: no file under the data root can."""
    from quant_research.catalog.store import Catalog

    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
    ended = month_start_ns("2026-06")
    c = Catalog.open(root / "meta" / "catalog.db")
    try:
        with c.transaction():
            c.conn.execute("update universe_membership set to_ns = ? where rule_version = ?", (ended, V3_RULE))
    finally:
        c.close()
    _write_v3_record(root, {"BTCUSDT": [(month_start_ns("2023-01"), ended)]})  # the record follows the changed rows
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "are not the pinned ones" in _refusal(out) and V3_RULE in _refusal(out)
    assert not (root / "meta" / "validator.db").exists() and _lock_is_free(root)


def test_validator_refuses_when_the_past_of_v3_is_not_pinned_in_the_code(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
    monkeypatch.setattr(universe_v3, "V3_PAST_SHA256", None)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "is not pinned in the code" in _refusal(out)
    assert not (root / "meta" / "validator.db").exists() and _lock_is_free(root)


def test_validator_refuses_v3_rows_the_last_load_did_not_write(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The tail after the pinned horizon is held to the load record: a member added there without a new record
    leaves the pinned past as it was and is still refused; the record of that load lets the run through."""
    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
    horizon = universe_v3.V3_PAST_UNTIL_NS
    later: dict[str, list[tuple[int, int | None]]] = {**V3_SPANS, "ETHUSDT": [(month_start_ns("2027-02"), None)]}
    _load_v3(root, later, loaded_until_ns=horizon)
    assert universe_v3.past_rows_sha256(later, horizon) == universe_v3.V3_PAST_SHA256  # the past did not move
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "rows the last load did not write" in _refusal(out)
    assert not (root / "meta" / "validator.db").exists() and _lock_is_free(root)
    _write_v3_record(root, later)
    code, _ = _run(monkeypatch, capsys, [])
    assert code == 0


@pytest.mark.parametrize(
    ("damage", "why"),
    [
        ("missing", "no readable record of a v3 load (run/universe-v3-loaded.json)"),
        ("no json", "no readable record of a v3 load (run/universe-v3-loaded.json)"),
        ("a list", "run/universe-v3-loaded.json is not a load record"),
        ("another list", "was not written under the pinned v3 exclusion list"),
        ("no list", "was not written under the pinned v3 exclusion list"),
    ],
)
def test_validator_refuses_a_missing_or_foreign_v3_load_record(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], damage: str, why: str
) -> None:
    """univ3b: the load record missing, unreadable or written under another exclusion list is a refusal (exit 3),
    not a traceback; the lock is released and validator.db is not created."""
    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
    record = root / universe_v3.LOADED_FILE
    if damage == "missing":
        record.unlink()
    elif damage == "no json":
        record.write_text("{not json", encoding="utf-8")
    elif damage == "a list":
        record.write_text("[]", encoding="utf-8")
    elif damage == "another list":
        _write_v3_record(root, V3_SPANS, exclusions_sha256="0" * 64)
    else:
        record.write_text(json.dumps({"rows_sha256": universe_v3.rows_sha256(V3_SPANS)}), encoding="utf-8")
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and why in _refusal(out)
    assert not (root / "meta" / "validator.db").exists() and _lock_is_free(root)


def test_validator_logs_universe_exclusion_sha_and_pinned_past(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """User addition 1 (c3reg), univ3b: every run names its universe, the frozen exclusion list and the pinned
    digest of the rows' past, in the run summary and as the structlog event `validator.universe` (stderr); the
    rule hash and validator.db are unchanged."""
    _ready(root, monkeypatch)
    past = _add_v3_rows(root, monkeypatch)
    named = {
        "universe": "v3",
        "rule": V3_RULE,
        "exclusions_sha256": "9adea4c27f739a4fc5bde3b6b1f9439cf5ac271aaf852840ff077b2acac81b27",
        "past_rows_sha256": past,
    }
    assert named["exclusions_sha256"] == universe_v3.EXCLUSIONS_SHA256_V3
    monkeypatch.setattr("sys.argv", [str(TOOL)])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(TOOL), run_name="__main__")
    captured = capsys.readouterr()
    summary = json.loads(captured.out.splitlines()[-1])
    assert int(done.value.code or 0) == 0
    assert {k: summary[k] for k in named} == named
    events = [json.loads(line) for line in captured.err.splitlines() if line.startswith("{")]
    logged = [e for e in events if e.get("event") == "validator.universe"]
    assert len(logged) == 1 and {k: logged[0][k] for k in named} == named and logged[0]["rows"] == 1


def test_check_universe_prints_the_checked_rows_and_opens_no_research_or_validator_db(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """univ3b: `--check-universe` runs the startup check alone. No research.db exists here (a judging run would
    fail to open it), none is created, validator.db neither, and no approval is needed."""
    _pin(root, monkeypatch)
    past = _add_v3_rows(root, monkeypatch)
    code, out = _run(monkeypatch, capsys, ["--check-universe"])
    assert code == 0
    assert json.loads(out.splitlines()[-1]) == {
        "universe": "v3",
        "rule": V3_RULE,
        "exclusions_sha256": universe_v3.EXCLUSIONS_SHA256_V3,
        "past_rows_sha256": past,
        "rows": 1,
    }
    assert sorted(p.name for p in (root / "meta").iterdir() if not p.name.startswith("catalog.db")) == []
    assert _lock_is_free(root)


def test_check_universe_with_pending_requests_judges_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = _gate(root, monkeypatch, 2)  # pending and unapproved: a judging run would be refused at the gate
    code, out = _run(monkeypatch, capsys, ["--check-universe"])
    assert code == 0 and json.loads(out.splitlines()[-1])["rows"] == 1
    assert runs == [] and _validator_files(root) == [] and _lock_is_free(root)


@pytest.mark.parametrize("damage", ["past", "no rows", "no record"])
def test_check_universe_refuses_rows_that_are_not_the_pinned_ones(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], damage: str
) -> None:
    from quant_research.catalog.store import Catalog

    _pin(root, monkeypatch)
    if damage == "no rows":
        Catalog.open(root / "meta" / "catalog.db").close()
        _write_v3_record(root, V3_SPANS)
        _pin_v3_past(monkeypatch, V3_SPANS)
        why = f"has no {V3_RULE} rows"
    else:
        _add_v3_rows(root, monkeypatch)
        if damage == "past":
            monkeypatch.setattr(universe_v3, "V3_PAST_SHA256", "0" * 64)
            why = "are not the pinned ones"
        else:
            (root / universe_v3.LOADED_FILE).unlink()
            why = "no readable record of a v3 load"
    code, out = _run(monkeypatch, capsys, ["--check-universe"])
    assert code == 3 and why in _refusal(out)
    assert sorted(p.name for p in (root / "meta").iterdir() if not p.name.startswith("catalog.db")) == []
    assert _lock_is_free(root)


def test_a_judging_run_tells_process_pending_the_universe_it_judges_on(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """univ3b (ADR-096): the tool builds its holdout panels on v3 and says so to `process_pending`, which refuses a
    request searched on another universe (tests/validator/test_request_universe.py)."""
    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
    _approve(root, _submit(root, 1))
    seen: list[object] = []

    def fake_pending(
        *_a: object, store: ValidatorStore, rule: DecisionRule, universe: str | None = None, **_k: object
    ) -> list[process.Outcome]:
        store.ensure_budget(process.EPOCH, rule.k, rule_hash=rule.hash())
        seen.append(universe)
        return []

    monkeypatch.setattr(process, "process_pending", fake_pending)
    code, _out = _run(monkeypatch, capsys, [])
    assert code == 0 and seen == ["v3"] and process.VALIDATOR_UNIVERSE == "v3"


def test_the_real_judging_refuses_a_request_searched_on_another_universe(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """univ3b, through the REAL `process_pending` (the second line: the tool's own gate is switched off here): an
    approved request whose experiment names no universe (a v1 search) ends the run with exit 3 before the budget
    row, any submission and any holdout access."""
    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
    _submit(root, 1, config="{}")
    monkeypatch.setattr(process, "process_pending", REAL_PROCESS_PENDING)

    def gate_off(*_a: object) -> list[str]:
        return []

    monkeypatch.setattr(process, "gate_universe_problems", gate_off)
    _approve(root, [1])
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3
    assert "request 1 (trial 1) was searched on universe v1, the validator judges on v3" in _refusal(out)
    assert _counts(root) == {"submission": 0, "holdout_access_log": 0, "query_budget": 0, "verdict": 0}
    assert _lock_is_free(root)


@pytest.mark.parametrize("argv", [[], ["--approval-template"]])
def test_requests_searched_on_other_members_are_all_named_before_any_approval_is_asked(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    """univ3b: the tool's gate. No approval file exists and none is asked for; the frame is not printed either;
    validator.db is not created and the judging is never entered."""
    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
    runs = _judging(monkeypatch)
    _submit(root, 1)
    _submit(root, 1, first=2, config="{}")
    _submit(root, 1, first=3, config='{"universe": "v2"}')
    _submit(root, 1, first=4, config="{not json")
    code, out = _run(monkeypatch, capsys, argv)
    said = _refusal(out)
    assert code == 3 and "request 1 " not in said
    assert "request 2 was searched on universe v1, the validator judges on v3" in said
    assert "request 3 was searched on universe v2" in said
    assert "request 4 was searched on an unreadable experiment config" in said
    assert runs == [] and not (root / "meta" / "validator.db").exists() and _lock_is_free(root)


def test_validator_refuses_an_outbox_without_the_request_kind(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """P14 = B: research.db before migration 0005 cannot say which request is a cell: exit 3 before validator.db."""
    import sqlite3

    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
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
    _add_v3_rows(root, monkeypatch)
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
    """P14 = B: the tool's holdout provider loads the v3 panel with the cell's top_m (research's top_m_by_month path)
    and keeps panels of different top_m apart."""
    from types import SimpleNamespace

    from quant_research.backtest import panel as panel_module
    from quant_research.backtest import panel_store
    from quant_research.strategy.spec import StrategySpec
    from quant_research.strategy.templates import build

    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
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
    assert loads == [(30, V3_RULE), (None, V3_RULE)] and V3_RULE == "binance.um.pit_top100.v3"


def test_rows_changed_after_the_start_check_build_no_holdout_panel(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Security audit of univ3b (M2): the start check ran once and the rows were read again for every panel, hours
    later. Each panel build checks the pinned past again; rows that moved build nothing."""
    import sqlite3
    from types import SimpleNamespace

    from quant_research.backtest import panel as panel_module
    from quant_research.backtest import panel_store
    from quant_research.strategy.spec import StrategySpec
    from quant_research.strategy.templates import build

    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
    _approve(root, _submit(root, 1))
    loads: list[int | None] = []

    def fake_load(*_a: object, top_m: int | None, **_k: object) -> SimpleNamespace:
        loads.append(top_m)
        return SimpleNamespace(panel=object(), missing=())

    def fake_slice(panel: object, *_a: object, **_k: object) -> object:
        return panel

    monkeypatch.setattr(panel_store, "load_universe_panel", fake_load)
    monkeypatch.setattr(panel_module, "slice_panel", fake_slice)
    spec = StrategySpec.model_validate(
        build("momentum", {"lookback": 24, "quantile": 0.6}, n=2).model_dump(mode="json")
    )

    def pending(
        *_a: object, store: ValidatorStore, rule: DecisionRule, holdout: process.HoldoutProvider, **_k: object
    ) -> list[process.Outcome]:
        store.ensure_budget(process.EPOCH, rule.k, rule_hash=rule.hash())
        holdout(spec, "hist", 0, 30)
        with sqlite3.connect(root / "meta" / "catalog.db") as conn:  # the research side moves a member away
            conn.execute("update instrument set venue = 'upbit' where venue_symbol = 'BTCUSDT'")
        holdout(spec, "hist", 0, None)
        return []

    monkeypatch.setattr(process, "process_pending", pending)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "not a binance instrument" in _refusal(out)
    assert loads == [30]  # the second panel was never built


@pytest.mark.parametrize("pinned", ["0" * 64, None])
def test_validator_refuses_rows_loaded_under_another_exclusion_list_than_the_code_pins(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], pinned: str | None
) -> None:
    """User item 6 (c3reg), univ3b: the code pinning another v3 exclusion list than the load was made under (a
    new rule version), or none, is a refusal (exit 3), not a traceback; the lock is released."""
    _ready(root, monkeypatch)
    _add_v3_rows(root, monkeypatch)
    monkeypatch.setattr(universe_v3, "EXCLUSIONS_SHA256_V3", pinned)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 3 and "was not written under the pinned v3 exclusion list" in _refusal(out)
    assert not (root / "meta" / "validator.db").exists() and _lock_is_free(root)


def test_validator_rule_hash_unchanged() -> None:
    assert DecisionRule().hash() == "cd87ba40a31843a377ddbf6f5e52a1e9328f82e0b83b42b24b04071bdecfce09"


# ---- ADR-084 code bundle A (P1a, item A): the query gate. Pending requests are judged only under an approval file
# bound to their (request id, spec hash) pairs in submission order and to the current rule hash; a refusal at the
# gate comes before validator.db is created or written, and the judging compares the outbox with the approval again.

REAL_PROCESS_PENDING = process.process_pending  # taken at import, before any test replaces it
V3_CONFIG = '{"universe": "v3"}'  # what `backtest/run.py` writes for a v3 search; "{}" names none and reads as v1
APPROVED_AT = "2026-12-01T00:00:00+00:00"  # after the test requests were submitted, before any test runs


def _submit(root: Path, count: int, *, first: int = 1, config: str = V3_CONFIG) -> list[int]:
    """`count` pending requests in the outbox (rows only: the gate reads ids, specs, times and the universe)."""
    import sqlite3

    ids = list(range(first, first + count))
    conn = sqlite3.connect(root / "meta" / "research.db")
    try:
        for i in ids:
            conn.execute(
                "insert into experiment(experiment_key, spec_hash, spec_json, config_json, created_ns) "
                "values (?,?,?,?,?)",
                (f"key-{i}", f"spec-{i}", "{}", config, i),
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
    _add_v3_rows(root, monkeypatch)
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
    assert summary["universe"] == "v3" and "approval_sha256" not in summary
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
