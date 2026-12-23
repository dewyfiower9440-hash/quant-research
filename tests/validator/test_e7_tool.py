"""Powerplan P5c step 4: tools/measure_e7.py (E7 = the realistic-size signal harness; ADR-085 decision 3). Not
registered: every non-trial call is refused, and a trial needs a spec (the tests set one). The trials run on small
synthetic inputs under an empty temporary data root, never on the real one."""

from __future__ import annotations

import hashlib
import json
import re
import runpy
import types
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.search.multiplicity import expected_max_sr
from quant_research.validator import e7_realistic as e7
from quant_research.validator.e2_effective_n import m_rho_bar
from quant_research.validator.e7_realistic import ArmPlan, E7Spec, PlantTarget
from quant_research.validator.null_pipeline import PlantFitError, SyntheticSpec
from quant_research.validator.paired_harness import SMALL_HOLDOUT, SMALL_SHAPES, ArmSpec, Inputs, seed_of

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "measure_e7.py"))
NAMES = [f"G{k}USDT" for k in range(4)]
BASE_FAMILIES = ("mean_reversion", "low_vol")
SPEC = E7Spec(
    plants=(PlantTarget("xs_momentum", 1.0), PlantTarget("cross", 1.0)),
    arms=(
        ArmPlan(ArmSpec("baseline", "funnel", "residual", "calibrated"), BASE_FAMILIES),
        ArmPlan(ArmSpec("c1", "funnel", "residual", "calibrated", cross_span="evaluation"), BASE_FAMILIES),
        ArmPlan(
            ArmSpec("c1_defect", "funnel", "residual", "calibrated", cross_span="evaluation", cross_defect="own_span"),
            BASE_FAMILIES,
        ),
    ),
    seeds={"weak-c0": 81, "weak-c0.5": 82, "z4": 83, "neutral": 84, "bootstrap": 85},
    signal_pairs=3,
    z4_pairs=2,
    # the fixtures fit on 2 small markets: the common multiplier, and tolerances no such fit can miss (the refusals
    # of a setup outside its tolerances have their own tests below)
    fit="scale",
    ratio_tolerance=1.0e6,
    zero_tolerance=1.0e6,
)
TRIAL_DIR = "e7-realistic-trial"
SETUP = ["setup", "--draws", "2", "--iters", "4", "--zero-draws", "2"]
# stdout of a run: keys with their seconds, notes about cut lines and the closing count; nothing else
QUIET = re.compile(
    r"^((signal|null|combined)\|\S+ [0-9.]+ s|note: dropped .*|\{\"written\": \d+, \"state\": .*\}|setup written: .*)$"
)


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


def _inputs() -> Inputs:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/e7-tool.parquet", 1)], cfg)
    setup = {
        "symbols": NAMES,
        "quote_volume": {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)},
        "start_n": {"w1": 220, "w2": 219},
        "strengths": {"cross:4": 0.02, "slow_reversion:4": 0.2},
    }
    return Inputs(base, setup, None)


def _load(_root: Path) -> Inputs:
    return _inputs()


def _no_problems(*_a: object, **_k: object) -> list[str]:
    return []


def _patch(mp: pytest.MonkeyPatch, *, spec: E7Spec | None = SPEC) -> None:
    """Synthetic inputs, plenty of memory and (by default) the test spec: nothing of a real data root is read."""
    mp.setitem(MAIN.__globals__, "load_inputs", _load)
    mp.setitem(MAIN.__globals__, "free_mb", lambda: 10_000.0)
    mp.setitem(MAIN.__globals__, "peak_mb", lambda: 500.0)
    mp.setitem(MAIN.__globals__, "SPEC", spec)


def _unregister(mp: pytest.MonkeyPatch) -> None:
    """The state before the registration commit (task e7reg, 2026-12-24): both registration constants empty."""
    mp.setitem(MAIN.__globals__, "REGISTRATION_SHA256", "")
    mp.setitem(MAIN.__globals__, "SETUP_SHA256", "")


def test_e7_is_registered_by_its_document_and_its_own_setup_file() -> None:
    """Task e7reg: the registration commit names the document and pins its sha256 and the fitted setup file's."""
    doc = e7.REGISTRATION_DOC
    assert doc == "docs/measurements/2026-12-24-e7-registration.md"
    assert hashlib.sha256((REPO / doc).read_bytes()).hexdigest() == MAIN.__globals__["REGISTRATION_SHA256"]
    assert MAIN.__globals__["SETUP_SHA256"] == "e3795d678ad11d7d304ee438743b6c4943c935d5e0ec78c7d4230c97499f01cd"
    assert e7.SPEC is not None and e7.digest(e7.SPEC).startswith("baea3c8f")


def _register(mp: pytest.MonkeyPatch) -> None:
    """Every registration constant set and every start check passing (as after a registration commit)."""
    mp.setitem(MAIN.__globals__, "start_problems", _no_problems)
    mp.setitem(MAIN.__globals__, "setup_problems", _no_problems)
    for name, value in (
        ("REGISTRATION_SHA256", "0" * 64),
        ("SETUP_SHA256", "1" * 64),
        ("HARNESS_SETUP_SHA256", "2" * 64),
    ):
        mp.setitem(MAIN.__globals__, name, value)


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
def trial(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """The trial setup and one weak-signal market (seed 9, every arm), shared by the tests that read them."""
    data = tmp_path_factory.mktemp("e7-trial")
    with pytest.MonkeyPatch.context() as mp:
        _patch(mp)
        assert MAIN([*SETUP, "--trial", "--small", "--root", str(data)]) == 0
        # --limit counts rows: one market of the spec's three arms
        argv = ["signal", "--condition", "weak-c0.5", "--trial", "--small", "--limit", "3", "--root", str(data)]
        assert MAIN(argv) == 0
        yield data


# ---- refusals


def test_an_unregistered_e7_run_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, spec=None)
    _unregister(monkeypatch)
    # the spec commit (task e7spec) pins the harness setup E1 / E3 / E2 read; the registration constants stay empty
    assert (
        MAIN.__globals__["HARNESS_SETUP_SHA256"] == "70a0df42c08a617554c6feef3ed34552086e2c5086dfecd3acaf3bd0600833d4"
    )
    for argv in (
        ["--check-only"],
        SETUP,
        ["signal", "--condition", "z4"],
        ["null", "--kind", "neutral"],
        ["combined", "--round", "1", "--arms", "c1"],
        ["--report"],
    ):
        assert MAIN([*argv, "--root", str(root)]) == 3, argv
    out = capsys.readouterr().out
    assert "SPEC is not set" in out and "not registered yet" in out and "SETUP_SHA256" in out
    assert MAIN(["signal", "--condition", "z4", "--trial", "--small", "--limit", "1", "--root", str(root)]) == 3
    assert "SPEC" in capsys.readouterr().out  # a trial runs a fixed spec too
    assert list(root.iterdir()) == []


def test_a_set_spec_alone_does_not_register_e7(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch)
    _unregister(monkeypatch)
    for argv in (["--check-only"], ["signal", "--condition", "z4"], ["null", "--kind", "bootstrap"]):
        assert MAIN([*argv, "--root", str(root)]) == 3
    assert "not registered yet" in capsys.readouterr().out
    assert MAIN([*SETUP, "--root", str(root)]) == 3  # the pinned harness setup file is not in this empty root
    assert "funnel-power-m4v21.setup.json is missing" in capsys.readouterr().out
    monkeypatch.setitem(MAIN.__globals__, "HARNESS_SETUP_SHA256", "")
    assert MAIN([*SETUP, "--root", str(root)]) == 3  # and an unpinned one is refused by name
    assert "HARNESS_SETUP_SHA256" in capsys.readouterr().out
    _register(monkeypatch)
    assert MAIN(["--check-only", "--root", str(root)]) == 0
    assert "start checks passed" in capsys.readouterr().out
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("seed", ["56", "71", "81", "85", "86", "90"])
def test_a_trial_may_not_use_a_registered_seed(seed: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    for argv in (["signal", "--condition", "z4"], ["null", "--kind", "neutral"], SETUP, ["--check-only"]):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--trial", "--seed", seed, "--small", "--limit", "1", "--root", str(root)])
        assert stop.value.code == 2
    assert list(root.iterdir()) == []


def test_the_trial_options_are_for_trials_only(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    for argv in (
        ["signal", "--condition", "z4", "--seed", "11"],
        ["signal", "--condition", "z4", "--small"],
        ["signal"],
        ["null"],
        ["signal", "--condition", "weak-c0.3", "--trial"],  # not a condition of the spec
        ["combined", "--trial"],
        ["combined", "--round", "1", "--trial"],
        ["combined", "--round", "1", "--arms", "c1_defect", "--trial", "--small"],  # never combined
        ["combined", "--round", "6", "--arms", "c1", "--trial", "--small"],  # five combined seeds
        ["setup", "--trial", "--small"],  # the fit's numbers have no default
        ["--report", "--trial"],
        ["null", "--kind", "block1", "--trial"],
    ):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--root", str(root)])
        assert stop.value.code == 2, argv
    assert list(root.iterdir()) == []


def test_the_memory_stop_exits_3_before_any_market(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    monkeypatch.setitem(MAIN.__globals__, "free_mb", lambda: 2_999.0)
    for argv in (
        ["signal", "--condition", "z4"],
        ["null", "--kind", "neutral"],
        ["combined", "--round", "1", "--arms", "c1"],
    ):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--trial", "--small", "--limit", "1", "--root", str(root)])
        assert stop.value.code == 3
    assert list(root.iterdir()) == []  # nothing was read or written


def test_help_names_the_calls(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        MAIN(["--help"])
    assert stop.value.code == 0
    out = capsys.readouterr().out
    assert "REGISTERED (task e7reg" in out and "combined" in out and "--report" in out and "setup" in out


def test_a_trial_without_a_limit_runs_the_20_batches_of_adr_085(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    seen: dict[str, object] = {}

    def fake_run(*_a: object, **kw: object) -> int:
        seen.update(kw)
        return 0

    monkeypatch.setitem(MAIN.__globals__, "signal_run", fake_run)
    assert MAIN(["signal", "--condition", "z4", "--trial", "--small", "--root", str(root)]) == 0
    assert seen["limit"] == 20 and seen["base_seed"] == 9
    assert MAIN(["signal", "--condition", "z4", "--trial", "--small", "--limit", "3", "--root", str(root)]) == 0
    assert seen["limit"] == 3


# ---- the setup


def test_the_trial_setup_writes_e7_s_own_file_and_never_the_harness_setup(
    trial: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sd = trial / "run" / TRIAL_DIR
    setup = cast(dict[str, Any], json.loads((sd / "setup.json").read_bytes().decode("utf-8")))
    assert setup["trial"] is True and setup["spec_digest"] == e7.digest(SPEC) and setup["seed"] == 9
    assert set(setup["conditions"]) == {"weak-c0", "weak-c0.5"}
    for cond in setup["conditions"].values():
        assert set(cond["strengths"]) == {"xs_momentum", "cross"} and cond["multiplier"] > 0
        assert set(cond["check"]["mean_z"]) == {"xs_momentum", "cross"}
    assert set(setup["alone"]) == {"xs_momentum", "cross"} and set(setup["zero"]) == {"xs_momentum", "cross"}
    _patch(monkeypatch)
    harness = trial / "run" / "funnel-power-m4v21.setup.json"
    harness.write_bytes(b'{"kept": true}\n')
    before = setup
    assert MAIN([*SETUP, "--trial", "--small", "--root", str(trial)]) == 3  # never overwritten
    assert "exists" in capsys.readouterr().out
    assert json.loads((sd / "setup.json").read_bytes().decode("utf-8")) == before
    assert harness.read_bytes() == b'{"kept": true}\n'
    harness.unlink()


def test_a_setup_outside_the_spec_s_tolerances_is_written_refused_and_never_read(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """What the first real trial setup lacked (2026-12-22): a fit far from its targets was only recorded."""
    tight = replace(SPEC, ratio_tolerance=1.0e-6, fit_tolerance=1.0e-6)  # no fit on 2 markets is that near
    _patch(monkeypatch, spec=tight)
    assert MAIN([*SETUP, "--trial", "--small", "--root", str(root)]) == 3
    out = capsys.readouterr().out
    assert "REFUSED" in out and "mean z / target z" in out
    path = root / "run" / TRIAL_DIR / "setup.json"
    setup = cast(dict[str, Any], json.loads(path.read_bytes().decode("utf-8")))
    assert setup["problems"] and setup["problems"] == e7.setup_fit_problems(tight, setup)
    assert all(
        c["fit"] == "scale" and set(c["over_alone"]) == {"xs_momentum", "cross"} for c in setup["conditions"].values()
    )
    argv = ["signal", "--condition", "weak-c0.5", "--trial", "--small", "--limit", "3", "--root", str(root)]
    with pytest.raises(SystemExit) as refused:
        MAIN(argv)
    assert refused.value.code == 3
    assert "outside the spec's tolerances" in capsys.readouterr().out
    assert sorted(p.name for p in path.parent.iterdir()) == ["setup.json"]  # no row was written
    # a file that hides its problems is recomputed, not believed
    path.write_bytes(json.dumps(setup | {"problems": []}).encode("utf-8"))
    with pytest.raises(SystemExit) as again:
        MAIN(argv)
    assert again.value.code == 3
    assert "outside the spec's tolerances" in capsys.readouterr().out


def test_a_fit_of_each_plant_that_cannot_be_made_writes_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    each = replace(SPEC, fit="each", fit_tolerance=1.0e-9, fit_steps=3)  # 3 steps on 2 markets never get that near
    _patch(monkeypatch, spec=each)
    assert MAIN([*SETUP, "--trial", "--small", "--root", str(root)]) == 3
    out = capsys.readouterr().out
    assert "setup failed, nothing written" in out and ("did not converge" in out or "cannot reach" in out)
    assert not (root / "run" / TRIAL_DIR / "setup.json").exists()


def test_a_setup_that_fits_each_plant_records_its_own_strengths(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    each = replace(SPEC, fit="each", fit_tolerance=0.2)
    _patch(monkeypatch, spec=each)
    argv = ["setup", "--draws", "24", "--iters", "12", "--zero-draws", "2", "--trial", "--small", "--root", str(root)]
    assert MAIN(argv) == 0, capsys.readouterr().out
    setup = cast(dict[str, Any], json.loads((root / "run" / TRIAL_DIR / "setup.json").read_bytes().decode("utf-8")))
    assert setup["problems"] == [] and setup["spec_digest"] == e7.digest(each)
    for cond in setup["conditions"].values():
        assert cond["fit"] == "each" and "multiplier" not in cond and 0 <= cond["iterations"] <= each.fit_steps
        # the path of the fit is in the file: one entry per evaluation, the last one the result
        assert [t["step"] for t in cond["trace"]] == list(range(cond["iterations"] + 1))
        assert cond["trace"][-1]["ratios"] == {s: cond["mean_z"][s] / cond["target_z"][s] for s in cond["mean_z"]}
        for shape in ("xs_momentum", "cross"):  # every plant near its OWN target on the fit's markets
            assert cond["mean_z"][shape] / cond["target_z"][shape] == pytest.approx(1.0, abs=0.2)
            assert cond["over_alone"][shape] == pytest.approx(cond["strengths"][shape] / setup["alone"][shape])


def test_the_setup_s_step_cap_is_the_spec_s_and_the_failure_prints_the_path(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    each = replace(SPEC, fit="each", fit_tolerance=1.0e-9, fit_steps=2)
    _patch(monkeypatch, spec=each)
    # --iters 12 is the bisections' number: the fit of each plant stops at the spec's 2 steps
    argv = ["setup", "--draws", "2", "--iters", "12", "--zero-draws", "2", "--trial", "--small", "--root", str(root)]
    assert MAIN(argv) == 3
    out = capsys.readouterr().out
    if "did not converge" in out:
        assert "did not converge in 2 steps" in out and "step 0:" in out and "step 2:" in out and "step 3:" not in out
    else:
        assert "cannot reach" in out and "step 0:" in out


def test_a_failed_fit_names_its_condition(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The second trial setup (2026-12-23) failed in the SECOND condition and its message did not say so: it was
    read as the first one's."""
    each = replace(SPEC, fit="each", fit_tolerance=1.0e-9, fit_steps=2)
    first, second = each.weak_conditions()
    _patch(monkeypatch, spec=each)
    argv = ["setup", "--draws", "2", "--iters", "12", "--zero-draws", "2", "--trial", "--small", "--root", str(root)]
    assert MAIN(argv) == 3
    out = capsys.readouterr().out
    assert f"setup failed, nothing written: condition {first} (plant_corr {each.corr_levels[0]:g}): " in out
    assert second not in out

    real = MAIN.__globals__["calibrate_plants_each"]

    def second_fails(spec: SyntheticSpec, *a: Any, **k: Any) -> Any:
        if spec.plant_corr > 0:
            raise PlantFitError("the fit of each plant did not converge in 1 steps", [])
        return real(spec, *a, **(k | {"tolerance": 0.2, "iters": 80}))

    monkeypatch.setitem(MAIN.__globals__, "calibrate_plants_each", second_fails)
    argv = ["setup", "--draws", "24", "--iters", "12", "--zero-draws", "2", "--trial", "--small", "--root", str(root)]
    assert MAIN(argv) == 3
    out = capsys.readouterr().out
    assert f"setup failed, nothing written: condition {second} (plant_corr {each.corr_levels[1]:g}): " in out
    assert f"condition {first} (" not in out
    assert not (root / "run" / TRIAL_DIR / "setup.json").exists()


def test_a_setup_error_that_is_not_a_failed_fit_is_not_reported_as_one(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review finding of 2026-12-23: every ValueError of the setup used to end as "setup failed" with exit 3."""
    _patch(monkeypatch, spec=replace(SPEC, fit="each"))

    def broken(*_a: object, **_k: object) -> None:
        raise ValueError("a bug somewhere else")

    monkeypatch.setitem(MAIN.__globals__, "planted_check", broken)
    with pytest.raises(ValueError, match="a bug somewhere else"):
        MAIN(
            ["setup", "--draws", "24", "--iters", "12", "--zero-draws", "2", "--trial", "--small", "--root", str(root)]
        )
    assert "setup failed" not in capsys.readouterr().out
    assert not (root / "run" / TRIAL_DIR / "setup.json").exists()


def test_a_pinned_setup_outside_the_tolerances_stops_every_registered_run(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review finding of 2026-12-23: only the weak signal runs read the strengths, so a refused setup file pinned by
    mistake would have let the null and z 4 runs go."""
    tight = replace(SPEC, ratio_tolerance=1.0e-6, fit_tolerance=1.0e-6)
    _patch(monkeypatch, spec=tight)
    assert MAIN([*SETUP, "--trial", "--small", "--root", str(root)]) == 3  # written with problems
    trial_file = root / "run" / TRIAL_DIR / "setup.json"
    pinned = root / "run" / MAIN.__globals__["SETUP_NAME"]
    pinned.write_bytes(trial_file.read_bytes())
    _register(monkeypatch)
    capsys.readouterr()
    problems = MAIN.__globals__["registered_call_problems"](root, tight)
    assert any("mean z / target z" in p and MAIN.__globals__["SETUP_NAME"] in p for p in problems)
    assert MAIN(["null", "--kind", "neutral", "--root", str(root)]) == 3
    assert "mean z / target z" in capsys.readouterr().out
    # the same file under tolerances it meets is no problem
    assert not [p for p in MAIN.__globals__["registered_call_problems"](root, SPEC) if "mean z" in p]


def test_a_pinned_setup_of_another_spec_or_of_a_trial_stops_every_registered_run(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Task e7reg: only `read_strengths` (the weak signal runs) looked at the file's spec digest and trial flag, so
    a pinned file fitted for another spec, or a trial's, would have let the null and z 4 runs go."""
    _patch(monkeypatch)
    assert MAIN([*SETUP, "--trial", "--small", "--root", str(root)]) == 0
    body = cast(dict[str, Any], json.loads((root / "run" / TRIAL_DIR / "setup.json").read_bytes().decode("utf-8")))
    pinned = root / "run" / MAIN.__globals__["SETUP_NAME"]
    _register(monkeypatch)
    problems = MAIN.__globals__["registered_call_problems"]

    def pin(**changes: object) -> list[str]:
        pinned.write_bytes(json.dumps(body | changes).encode("utf-8"))
        return [p for p in problems(root, SPEC) if MAIN.__globals__["SETUP_NAME"] in p]

    assert pin(trial=False) == []
    assert any("trial" in p for p in pin())  # the trial's own file
    assert any("another spec" in p for p in pin(trial=False, spec_digest="0" * 64))
    capsys.readouterr()
    assert MAIN(["null", "--kind", "neutral", "--root", str(root)]) == 3
    assert "another spec" in capsys.readouterr().out


# ---- trial runs


def test_one_weak_signal_market_runs_every_arm(trial: Path) -> None:
    sd = trial / "run" / TRIAL_DIR
    rows = _rows(sd / "signal-weak-c0.5.jsonl")[:3]  # the fixture's market (the resume test may add the next)
    assert [r["key"] for r in rows] == [e7.signal_key("weak-c0.5", a, 0) for a in ("baseline", "c1", "c1_defect")]
    seed = seed_of(9, "signal", "weak-c0.5", 0)
    for r in rows:
        assert r["seed"] == seed and r["trial"] is True and r["family"] == "mean_reversion"
        assert r["settings_digest"] == e7.digest(SPEC)
        assert r["registration_sha256"] == MAIN.__globals__["REGISTRATION_SHA256"]  # the tool's constant, also a trial
        assert r["plant_corr"] == 0.5 and set(r["plants"]) == {"xs_momentum", "cross"}
        arm = r[e7.ARM_KEY]
        assert {"cause", "r0", "pooled_sr"} <= set(arm)
        assert ("verdict" in arm) == (arm["r0"] is True)  # judged at R0
    assert [r[e7.ARM_KEY]["arm_settings"] for r in rows] == [p.arm.settings() for p in SPEC.arms]
    assert rows[2][e7.ARM_KEY]["cross_defect"] == "own_span"
    assert any("trial" in p for p in e7.report_problems(rows, SPEC, e7.digest(SPEC)))
    assert not (sd / "tmp").exists() or not list((sd / "tmp").iterdir())


def test_a_trial_prints_keys_and_seconds_only_and_resumes(
    trial: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch)
    sd = trial / "run" / TRIAL_DIR
    argv = ["signal", "--condition", "weak-c0.5", "--trial", "--small", "--limit", "3", "--root", str(trial)]
    before = len(_rows(sd / "signal-weak-c0.5.jsonl"))
    assert before == 3  # precondition: the fixture's market only
    assert MAIN(argv) == 0  # the finished market is skipped, the next one is written
    _quiet(capsys.readouterr().out)
    keys = [r["key"] for r in _rows(sd / "signal-weak-c0.5.jsonl")]
    assert keys[3:] == [e7.signal_key("weak-c0.5", a, 1) for a in ("baseline", "c1", "c1_defect")]
    assert len(keys) == len(set(keys)) == 6
    assert MAIN(["null", "--kind", "bootstrap", "--trial", "--small", "--limit", "6", "--root", str(trial)]) == 0
    _quiet(capsys.readouterr().out)
    null = _rows(sd / "null-bootstrap.jsonl")
    assert [r["key"] for r in null] == [
        e7.null_key("bootstrap", a, f, k) for a in ("baseline", "c1", "c1_defect") for k, f in enumerate(BASE_FAMILIES)
    ]  # null market 0 holds batches 0 and 1 of every two-family arm
    assert {r["seed"] for r in null} == {seed_of(9, "null", "bootstrap", 0)}


def test_a_trial_combined_round_measures_the_z4_condition_with_its_oracle(
    trial: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch)
    argv = ["combined", "--round", "1", "--arms", "c1", "--trial", "--small", "--limit", "1", "--root", str(trial)]
    assert MAIN(argv) == 0
    _quiet(capsys.readouterr().out)
    rows = _rows(trial / "run" / "e7-combined-1-trial" / "z4.jsonl")
    assert [r["key"] for r in rows] == [e7.combined_key(1, "z4", "mean_reversion", 0)]
    row = rows[0]
    assert row["alpha"] == "slow_reversion" and isinstance(row["oracle_pass"], bool) and row["arms"] == ["c1"]
    assert row["round"] == 1 and row["seed"] == seed_of(9, "combined", "z4", 0)
    assert row[e7.ARM_KEY]["arm_settings"]["cross_span"] == "evaluation"  # C1 on in the configuration
    # review fix 2: the oracle's bar is the C1 arm's: own confirmation + the other window's evaluation span
    (_sel_o, conf_o), (sel_x, conf_x) = SMALL_SHAPES["w2"], SMALL_SHAPES["w1"]
    assert row["bar_days"] == conf_o + sel_x + conf_x
    assert row["oracle_days"] <= row["bar_days"]  # the oracle's live pnl days (a dead tail is dropped)
    want = expected_max_sr(row["oracle_n"], 1.0 / row["bar_days"])
    assert row["oracle_bar"] == pytest.approx(want, rel=1e-12)
    arm = row[e7.ARM_KEY]
    assert isinstance(arm["pooled_days"], int)  # precondition: this market's batch reached the pooled comparison
    assert arm["pooled_days"] == row["bar_days"]  # the same days and bar as the C1 arm's R0
    assert arm["pooled_threshold"] == pytest.approx(row["oracle_bar"], rel=1e-12)


def test_the_z4_oracle_bar_is_the_bar_of_the_configuration_s_cross_span() -> None:
    """Review fix 2 on one small market: the oracle's pnl joins the days the arm's pooled S3 joins (confirmation
    or, C1 on, the other window's evaluation span) and its bar is `expected_max_sr` of the days the arm pools there,
    shrunk by M-rho."""
    h = TOOL["Harness"](_inputs(), Path("unused"), shapes=SMALL_SHAPES, holdout_days=SMALL_HOLDOUT)
    m = h.markets("slow_reversion", 0.2, 1234)
    plain = TOOL["z4_oracle"](h, m, "slow_reversion", 0.2, 1234, cross_span="confirmation", rho=0.0)
    c1 = TOOL["z4_oracle"](h, m, "slow_reversion", 0.2, 1234, cross_span="evaluation", rho=0.0)
    shrunk = TOOL["z4_oracle"](h, m, "slow_reversion", 0.2, 1234, cross_span="evaluation", rho=0.5)
    (_sel_o, conf_o), (sel_x, conf_x) = SMALL_SHAPES["w2"], SMALL_SHAPES["w1"]
    assert (plain["bar_days"], c1["bar_days"]) == (conf_o + conf_x, conf_o + sel_x + conf_x)
    assert plain["oracle_days"] <= plain["bar_days"] and c1["oracle_days"] <= c1["bar_days"]
    assert c1["oracle_days"] > plain["oracle_days"]  # the other window's selection days are in it
    n = h.pooled_n()
    for got in (plain, c1):
        assert got["oracle_n"] == n
        assert got["oracle_bar"] == pytest.approx(expected_max_sr(n, 1.0 / got["bar_days"]), rel=1e-12)
    assert (shrunk["oracle_days"], shrunk["bar_days"]) == (c1["oracle_days"], c1["bar_days"])
    assert shrunk["oracle_bar"] == pytest.approx(m_rho_bar(n, c1["bar_days"], 0.5), rel=1e-12)
    assert shrunk["oracle_bar"] < c1["oracle_bar"]


def test_a_trial_stops_at_its_limit_of_rows_inside_a_market(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review fix 5: the limit (a trial's 20 batches) counts rows, not markets: a market of three arms stops at 2."""
    _patch(monkeypatch)
    assert MAIN(["signal", "--condition", "z4", "--trial", "--small", "--limit", "2", "--root", str(root)]) == 0
    rows = _rows(root / "run" / TRIAL_DIR / "signal-z4.jsonl")
    assert [r["key"] for r in rows] == [e7.signal_key("z4", a, 0) for a in ("baseline", "c1")]


def test_an_m_rho_combined_batch_is_judged_at_e2_s_bar(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review fix 1: under stage1 "m_rho" a combined batch records what E2's rule reads and is judged exactly when
    it is a stage-1 candidate at rho_bar; the z4 oracle's bar is shrunk by the same rho."""
    spec = replace(SPEC, stage1="m_rho", rho_bar=0.5)
    _patch(monkeypatch, spec=spec)
    argv = ["combined", "--round", "1", "--arms", "c1", "--trial", "--small", "--limit", "2", "--root", str(root)]
    assert MAIN(argv) == 0
    rows = _rows(root / "run" / "e7-combined-1-trial" / "z4.jsonl")
    assert len(rows) == 2
    for row in rows:
        arm = row[e7.ARM_KEY]
        assert {"cross_sr", "not_cell_best", "pooled_n", e7.M_RHO_FLAG} <= set(arm)
        assert arm[e7.M_RHO_FLAG] == e7.stage1_candidate(arm, spec)
        assert ("verdict" in arm) == arm[e7.M_RHO_FLAG]
        assert row["oracle_bar"] == pytest.approx(m_rho_bar(row["oracle_n"], row["bar_days"], 0.5), rel=1e-12)
        assert isinstance(arm["pooled_days"], int)  # precondition: the batch reached the pooled comparison
        assert arm["bar_m_rho"] == pytest.approx(row["oracle_bar"], rel=1e-12)  # the arm's own days and N


# ---- the registered combined rule and the report


REG = "0" * 64  # the registration sha256 `_register` sets


def _prov(digest: str, reg: str) -> dict[str, object]:
    return {"code_sha": "c" * 40, "settings_digest": digest, "registration_sha256": reg, "trial": False}


def _arm_rows(c1_wins: bool, reg: str = REG, spec: E7Spec = SPEC) -> dict[str, list[dict[str, object]]]:
    """The whole arm-stage key set as the tool's state files, written under the registration `reg`; c1 passes every
    weak pair when `c1_wins`."""
    d = e7.digest(spec)
    files: dict[str, list[dict[str, object]]] = {}
    for key in sorted(e7.registered_keys(spec)):
        parts = key.split("|")
        name = f"signal-{parts[1]}" if parts[0] == "signal" else f"null-{parts[1]}"
        arm: dict[str, object] = {"cause": "sparse", "r0": False}
        if c1_wins and parts[0] == "signal" and parts[1] != "z4" and parts[2] == "c1":
            arm = {"cause": "candidate", "r0": True, "verdict": {"passed": True, "reasons": [], "insufficient": False}}
        files.setdefault(name, []).append({"key": key, e7.ARM_KEY: arm} | _prov(d, reg))
    return files


def _write(folder: Path, files: Mapping[str, list[dict[str, object]]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in files.items():
        (folder / f"{name}.jsonl").write_bytes("".join(json.dumps(r) + chr(10) for r in rows).encode("utf-8"))


def test_a_registered_combined_round_must_be_the_one_the_rule_gives(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch)
    _register(monkeypatch)
    sd = root / "run" / "e7-realistic"
    assert MAIN(["combined", "--round", "1", "--arms", "c1", "--root", str(root)]) == 3  # no arm rows yet
    assert "no row yet" in capsys.readouterr().out
    _write(sd, _arm_rows(c1_wins=True))
    assert MAIN(["combined", "--round", "2", "--arms", "c1", "--root", str(root)]) == 3
    assert "round 1 comes first" in capsys.readouterr().out
    _write(sd, _arm_rows(c1_wins=False))  # nothing adopted: nothing to combine
    assert MAIN(["combined", "--round", "1", "--arms", "c1", "--root", str(root)]) == 3
    assert "none adopted" in capsys.readouterr().out
    _write(sd, _arm_rows(c1_wins=True, reg="r" * 64))  # rows of another registration decide nothing
    assert MAIN(["combined", "--round", "1", "--arms", "c1", "--root", str(root)]) == 3
    assert "registration" in capsys.readouterr().out
    _write(sd, _arm_rows(c1_wins=True))
    assert MAIN(["combined", "--round", "1", "--arms", "c1", "--limit", "0", "--root", str(root)]) == 0
    assert not (root / "run" / "e7-combined-1").exists() or not list((root / "run" / "e7-combined-1").glob("*.jsonl"))


def test_a_registered_combined_round_refuses_its_own_rows_of_another_registration(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Round n's own state holding a row written under another registration sha stops the round before it runs."""
    _patch(monkeypatch)
    _register(monkeypatch)
    _write(root / "run" / "e7-realistic", _arm_rows(c1_wins=True))
    folder = root / "run" / "e7-combined-1"
    key = e7.combined_key(1, "z4", e7.z4_family(0), 0)
    row = {"key": key, "round": 1, "arms": ["c1"], e7.ARM_KEY: {"cause": "sparse", "r0": False}}
    row |= {"alpha": e7.z4_alpha(0), "oracle_pass": False} | _prov(e7.digest(SPEC), "r" * 64)
    _write(folder, {"z4": [row]})
    before = folder.joinpath("z4.jsonl").read_bytes()
    # --limit 0: a missing refusal returns at once instead of running the round
    assert MAIN(["combined", "--round", "1", "--arms", "c1", "--limit", "0", "--root", str(root)]) == 3
    assert "registration_sha256" in capsys.readouterr().out
    assert folder.joinpath("z4.jsonl").read_bytes() == before  # nothing ran
    _write(folder, {"z4": [row | {"registration_sha256": REG}]})  # the same row under this registration resumes
    assert MAIN(["combined", "--round", "1", "--arms", "c1", "--limit", "0", "--root", str(root)]) == 0


def test_the_report_refuses_without_the_registration_or_with_rows_of_another(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review fix 6: nothing is judged while REGISTRATION_SHA256 is empty, nor rows written under another one."""
    _patch(monkeypatch)
    sd = root / "run" / "e7-realistic"
    _write(sd, _arm_rows(c1_wins=True))
    _unregister(monkeypatch)
    assert MAIN(["--report", "--root", str(root)]) == 3
    assert "REGISTRATION_SHA256 is empty" in capsys.readouterr().out
    _register(monkeypatch)
    _write(sd, _arm_rows(c1_wins=True, reg="r" * 64))
    assert MAIN(["--report", "--root", str(root)]) == 3
    assert "registration_sha256" in capsys.readouterr().out
    assert not (sd / "report.md").exists()


def test_the_report_prints_both_readings_of_a_gain(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Task e7reg: with `gain_families` the second reading (here the odd pair of each condition) is printed too."""
    twice = replace(SPEC, gain_families=("low_vol",))
    _patch(monkeypatch, spec=twice)
    _register(monkeypatch)
    sd = root / "run" / "e7-realistic"
    _write(sd, _arm_rows(c1_wins=True, spec=twice))
    assert MAIN(["--report", "--root", str(root)]) == 0
    text = (sd / "report.md").read_bytes().decode("utf-8")
    assert "- 이득 ['weak-c0', 'weak-c0.5']: 짝 6, C4 통과 팔 6 / 기준(baseline) 0" in text
    assert "- 이득 ['weak-c0', 'weak-c0.5'], 기준 팔의 계열 ['low_vol']인 짝만: 짝 2, C4 통과 팔 2 / " in text
    # two pairs cannot reach the p limit (McNemar 2 / 0: p 0.25), so the second reading keeps c1 out
    assert "두 읽기 모두" in text and "- 팔 c1: 채택 후보 예" not in text
    capsys.readouterr()


def test_the_registered_report_needs_the_whole_design_and_names_every_count(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch)
    _register(monkeypatch)
    sd = root / "run" / "e7-realistic"
    files = _arm_rows(c1_wins=True)
    _write(sd, files | {"null-bootstrap": files["null-bootstrap"][:-1]})
    assert MAIN(["--report", "--root", str(root)]) == 3
    assert "1 registered keys have no row yet" in capsys.readouterr().out
    assert not (sd / "report.md").exists()
    _write(sd, files)
    assert MAIN(["--report", "--root", str(root)]) == 0
    text = (sd / "report.md").read_bytes().decode("utf-8")
    assert text.startswith("# E7 (현실 크기 신호 하네스) 측정 판정")
    assert "- 후보 팔 m = 1, 귀무별 합계 한도 3 + (m - 1) = 3" in text
    assert "- 팔 c1: 채택 후보 예" in text
    assert "짝 6, C4 통과 팔 6 / 기준(baseline) 0 (팔만 6, 기준만 0), 이득 +1.0000 (기준 >= 0.05)" in text
    assert "c1_defect: R0 후보 neutral 0 / bootstrap 0, 최종 통과 neutral 0 / bootstrap 0" in text
    assert "- 합성 관문: 대기 (다음 1차, 팔 ['c1'], 씨앗 86)" in text
    assert "| 0.0045 |" in text and chr(13) not in text
