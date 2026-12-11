"""ADR-077 decision 6 (task valcal): tools/run_validator.py judges only with the pinned cost table and refuses to run
without it (no silent fall-back to the priors)."""

from __future__ import annotations

import json
import runpy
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
