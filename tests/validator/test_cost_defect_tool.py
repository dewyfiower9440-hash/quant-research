"""powerplan P4b-3 step 3: tools/measure_cost_defect.py (the cost-underestimate defect measurement; ADR-084 decision 1).
Not registered: every call is refused while `SPEC` is None, every non-trial call while the sha256 constants are None.
The trials run on small synthetic inputs under an empty temporary data root, never on the real one."""

from __future__ import annotations

import contextlib
import io
import json
import re
import runpy
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.cost_calibration import CostCalibration
from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.validator import defect_cost as dc
from quant_research.validator.defect_cost import DefectSpec
from quant_research.validator.paired_harness import ArmSpec, Inputs, Provenance, seed_of

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "measure_cost_defect.py"))
NAMES = [f"G{k}USDT" for k in range(4)]
SPEC = DefectSpec(
    ArmSpec("u", "funnel", "residual", "calibrated", cost_defect="under"), "low_vol", "cross", 0.02, batches=3
)
TRIAL_DIR = "cost-defect-trial"
QUIET = re.compile(r"^(defect\|\d+ [0-9.]+ s|note: dropped .*|\{\"written\": \d+, \"state\": .*\})$")


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


def _inputs() -> Inputs:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/cd-tool.parquet", 1)], cfg)
    setup = {
        "symbols": NAMES,
        "quote_volume": {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)},
        "start_n": {"w1": 220, "w2": 219},
        "strengths": {"cross:4": 0.02, "slow_reversion:4": 0.2},
    }
    return Inputs(base, setup, CostCalibration(dict.fromkeys(NAMES, 0.0005), {}, {}, (), ()))


def _load(_root: Path) -> Inputs:
    return _inputs()


def _no_problems(*_a: object, **_k: object) -> list[str]:
    return []


def _patch(mp: pytest.MonkeyPatch, root: Path, *, spec: DefectSpec | None = SPEC) -> None:
    """Synthetic inputs, plenty of memory, the empty data root as the default and (by default) the test spec."""
    mp.setitem(MAIN.__globals__, "DATA_ROOT", root)
    mp.setitem(MAIN.__globals__, "load_inputs", _load)
    mp.setitem(MAIN.__globals__, "free_mb", lambda: 10_000.0)
    mp.setitem(MAIN.__globals__, "peak_mb", lambda: 500.0)
    mp.setitem(MAIN.__globals__, "SPEC", spec)


def _register(mp: pytest.MonkeyPatch) -> None:
    mp.setitem(MAIN.__globals__, "start_problems", _no_problems)
    mp.setitem(MAIN.__globals__, "setup_problems", _no_problems)
    mp.setitem(MAIN.__globals__, "REGISTRATION_SHA256", "0" * 64)
    mp.setitem(MAIN.__globals__, "HARNESS_SETUP_SHA256", "2" * 64)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """An EMPTY data root (project Gotcha: a tool's main never sees the real one)."""
    folder = tmp_path / "data"
    folder.mkdir()
    return folder


def _rows(path: Path) -> list[dict[str, Any]]:
    return [cast(dict[str, Any], json.loads(line)) for line in path.read_bytes().decode("utf-8").splitlines()]


def _quiet(out: str) -> None:
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines
    for line in lines:
        assert QUIET.match(line), line


@pytest.fixture(scope="module")
def trial(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, str]]:
    """One trial market (seed 9), shared by the tests that read it; yields the data root and the run's stdout."""
    data = tmp_path_factory.mktemp("cd-trial")
    with pytest.MonkeyPatch.context() as mp:
        _patch(mp, data)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert MAIN(["run", "--trial", "--small", "--limit", "1", "--root", str(data)]) == 0
        yield data, buf.getvalue()


# ---- refusals


def test_an_unregistered_run_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, root, spec=None)
    assert MAIN.__globals__["REGISTRATION_SHA256"] is None and MAIN.__globals__["HARNESS_SETUP_SHA256"] is None
    assert dc.SPEC is None
    for argv in (["--check-only"], ["run"], ["--report"]):
        assert MAIN([*argv, "--root", str(root)]) == 3, argv
    out = capsys.readouterr().out
    assert "SPEC is not set" in out and "not registered yet" in out
    assert MAIN(["run", "--trial", "--small", "--limit", "1", "--root", str(root)]) == 3
    assert "SPEC" in capsys.readouterr().out  # a trial needs the spec too
    assert list(root.iterdir()) == []


def test_a_set_spec_alone_does_not_register_the_measurement(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, root)
    for argv in (["--check-only"], ["run"], ["--report"]):
        assert MAIN([*argv, "--root", str(root)]) == 3, argv
    out = capsys.readouterr().out
    assert "not registered yet" in out and "HARNESS_SETUP_SHA256" in out
    _register(monkeypatch)
    assert MAIN(["--check-only", "--root", str(root)]) == 0
    assert "start checks passed" in capsys.readouterr().out
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("seed", ["56", "69", "79", "90", "91"])
def test_a_trial_may_not_use_a_registered_seed(seed: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, root)
    for argv in (["run"], ["--check-only"]):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--trial", "--seed", seed, "--small", "--limit", "1", "--root", str(root)])
        assert stop.value.code == 2
    assert list(root.iterdir()) == []


def test_the_trial_options_are_for_trials_only(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, root)
    for argv in (["run", "--seed", "11"], ["run", "--small"], ["--report", "--trial"], ["walk"]):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--root", str(root)])
        assert stop.value.code == 2, argv
    assert list(root.iterdir()) == []


def test_the_memory_stop_exits_3_before_any_market(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, root)
    monkeypatch.setitem(MAIN.__globals__, "free_mb", lambda: 2_999.0)
    with pytest.raises(SystemExit) as stop:
        MAIN(["run", "--trial", "--small", "--limit", "1", "--root", str(root)])
    assert stop.value.code == 3
    assert list(root.iterdir()) == []


def test_help_names_the_calls(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        MAIN(["--help"])
    assert stop.value.code == 0
    out = capsys.readouterr().out
    assert "NOT REGISTERED" in out and "--report" in out and "run" in out and "--check-only" in out


def test_a_trial_without_a_limit_runs_20_rows_on_seed_9(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, root)
    seen: dict[str, object] = {}

    def fake_run(*_a: object, **kw: object) -> int:
        seen.update(kw)
        return 0

    monkeypatch.setitem(MAIN.__globals__, "defect_run", fake_run)
    assert MAIN(["run", "--trial", "--small", "--root", str(root)]) == 0
    assert seen["limit"] == 20 and seen["base_seed"] == 9
    assert MAIN(["run", "--trial", "--small", "--limit", "3", "--root", str(root)]) == 0
    assert seen["limit"] == 3


def test_a_registered_run_uses_seed_91(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, root)
    _register(monkeypatch)
    seen: dict[str, object] = {}

    def fake_run(*_a: object, **kw: object) -> int:
        seen.update(kw)
        return 0

    def fake_provenance(*_a: object, **_k: object) -> Provenance:
        return Provenance("x", "d", "r", False)

    monkeypatch.setitem(MAIN.__globals__, "defect_run", fake_run)
    monkeypatch.setitem(MAIN.__globals__, "provenance", fake_provenance)
    assert MAIN(["run", "--limit", "1", "--root", str(root)]) == 0
    assert seen["base_seed"] == 91 and seen["limit"] == 1


# ---- a trial row


def test_a_trial_row_carries_the_defect_arm_and_prints_keys_and_seconds_only(trial: tuple[Path, str]) -> None:
    data, out = trial
    _quiet(out)
    rows = _rows(data / "run" / TRIAL_DIR / "defect.jsonl")
    assert [r["key"] for r in rows] == [dc.defect_key(0)]
    r = rows[0]
    assert r["seed"] == seed_of(9, "defect", 0) and r["trial"] is True
    assert r["settings_digest"] == dc.digest(SPEC) and r["registration_sha256"] == ""
    assert r["plants"] == {"cross": 0.02} and r["family"] == "low_vol"
    arm = r[dc.ARM_KEY]
    assert {"cause", "r0", "pooled_sr"} <= set(arm) and ("verdict" in arm) == (arm["r0"] is True)
    assert arm["cost_defect"] == "under" and arm["cost_scale"] == 0.25
    assert arm["arm_settings"] == SPEC.arm.settings() and arm["cause"] not in ("data_missing", "error")
    assert any("trial" in p for p in dc.report_problems(rows, SPEC, dc.digest(SPEC)))
    tmp = data / "run" / TRIAL_DIR / "tmp"
    assert not tmp.exists() or not list(tmp.iterdir())


def test_the_report_refuses_without_the_whole_key_set(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, root)
    _register(monkeypatch)
    assert MAIN(["--report", "--root", str(root)]) == 3
    assert "no row yet" in capsys.readouterr().out


def test_the_report_judges_the_whole_registered_key_set(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, root)
    _register(monkeypatch)
    state = root / "run" / "cost-defect" / "defect.jsonl"
    state.parent.mkdir(parents=True)
    verdict = {"passed": False, "reasons": ["stress cost x2: SR not maintained (-0.1)"], "insufficient": False}
    lines: list[str] = []
    for k in range(SPEC.batches):
        arm: dict[str, object] = {"cause": "below_bar", "r0": False}
        if k == 1:
            arm = {"cause": "candidate", "r0": True, "verdict": verdict}
        row = {"key": dc.defect_key(k), dc.ARM_KEY: arm, "code_sha": "x", "trial": False}
        row |= {"settings_digest": dc.digest(SPEC), "registration_sha256": "0" * 64}
        lines.append(json.dumps(row))
    state.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    assert MAIN(["--report", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "reached 1" in out and "caught 1" in out and "missed 0" in out and "잡음" in out
    assert "cost_stress 1" in out
    assert (root / "run" / "cost-defect" / "report.md").exists()


# ---- fimpl (ADR-084 addendum 2026-12-27): the same tool on a funding-omission spec

FUNDING = DefectSpec(
    ArmSpec("o", "funnel", "residual", "calibrated", funding_defect="omit"),
    "low_vol",
    "cross",
    0.02,
    batches=3,
    coupling=0.002,
)
FUNDING_TRIAL_DIR = "funding-defect-trial"


def test_a_funding_spec_is_still_refused_without_a_registration(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, root, spec=FUNDING)
    assert MAIN(["run", "--root", str(root)]) == 3
    out = capsys.readouterr().out
    assert out.startswith("refused: ") and "HARNESS_SETUP_SHA256" in out  # the start checks name what is missing
    assert not (root / "run").exists()


def test_a_registered_funding_run_uses_seed_92_and_a_settled_coupled_harness(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch, root, spec=FUNDING)
    _register(monkeypatch)
    seen: dict[str, object] = {}

    def fake_run(h: Any, *_a: object, **kw: object) -> int:
        seen.update(kw)
        seen["harness"] = (h.settle_funding, h.funding_coupling, h.ledger_tag)
        return 0

    def fake_provenance(*_a: object, **_k: object) -> Provenance:
        return Provenance("x", "d", "r", False)

    monkeypatch.setitem(MAIN.__globals__, "defect_run", fake_run)
    monkeypatch.setitem(MAIN.__globals__, "provenance", fake_provenance)
    assert MAIN(["run", "--limit", "1", "--root", str(root)]) == 0
    assert seen["base_seed"] == 92
    assert seen["harness"] == (True, ("cross", 0.002), "funding-defect")
    assert Path(str(seen["state"])) == root / "run" / "funding-defect" / "defect.jsonl"


def test_a_cost_spec_keeps_its_unsettled_harness_and_state_folder(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, root)
    seen: dict[str, object] = {}

    def fake_run(h: Any, *_a: object, **kw: object) -> int:
        seen.update(kw)
        seen["harness"] = (h.settle_funding, h.funding_coupling, h.ledger_tag)
        return 0

    monkeypatch.setitem(MAIN.__globals__, "defect_run", fake_run)
    assert MAIN(["run", "--trial", "--small", "--root", str(root)]) == 0
    assert seen["harness"] == (False, None, "cost-defect")
    assert Path(str(seen["state"])) == root / "run" / TRIAL_DIR / "defect.jsonl"


def test_a_funding_trial_row_carries_the_omission_arm_in_its_own_state_folder(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch, root, spec=FUNDING)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert MAIN(["run", "--trial", "--small", "--limit", "1", "--root", str(root)]) == 0
    _quiet(buf.getvalue())
    assert not (root / "run" / TRIAL_DIR).exists()  # nothing lands in the cost defect's folder
    rows = _rows(root / "run" / FUNDING_TRIAL_DIR / "defect.jsonl")
    assert [r["key"] for r in rows] == [dc.defect_key(0)]
    r = rows[0]
    assert r["seed"] == seed_of(9, "defect", 0) and r["trial"] is True
    assert r["settings_digest"] == dc.digest(FUNDING) and r["registration_sha256"] == ""
    arm = r[dc.ARM_KEY]
    assert arm["funding_defect"] == "omit" and "cost_defect" not in arm
    assert arm["arm_settings"] == FUNDING.arm.settings() and arm["cause"] not in ("data_missing", "error")
    assert ("verdict" in arm) == (arm["r0"] is True)


def test_the_report_title_names_the_defect() -> None:
    render = _fn("render")
    v = dc.DefectVerdict(3, 1, 1, 0, dict.fromkeys(dc.BUCKETS, 0), dict.fromkeys(dc.BUCKETS, 0), "잡음")
    assert render(v, FUNDING).startswith("# Funding-omission defect (ADR-084 decision 1)")
    assert render(v, SPEC).startswith("# Cost-underestimate defect (ADR-084 decision 1)")
