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

    monkeypatch.setattr(process, "process_pending", fake_pending)
    code, out = _run(monkeypatch, capsys, [])
    assert code == 0 and json.loads(out.splitlines()[-1])["processed"] == 0
    assert len(seen) == 1 and seen[0] is not None and seen[0].version_id == table.version_id
