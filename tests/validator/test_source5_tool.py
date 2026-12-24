"""powerplan P4b-2 step 5: tools/measure_source5.py (the source-5 recovery measurement; ADR-084 decision 3). Not
registered: every call is refused while `SPEC` is None (it is fixed since s5spec; the tests set it), every non-trial
call while the sha256 constants are empty.
The trials run on small synthetic inputs under an empty temporary data root, never on the real one."""

from __future__ import annotations

import json
import re
import runpy
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.validator import source5_recovery as s5
from quant_research.validator.paired_harness import ArmSpec, Inputs, seed_of
from quant_research.validator.source5_recovery import Source5Spec

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "measure_source5.py"))
NAMES = [f"G{k}USDT" for k in range(4)]
SPEC = Source5Spec(ArmSpec("rule", "funnel", "residual", "calibrated"))
TRIAL_DIR = "source5-recovery-trial"
SETUP = ["setup", "--draws", "2", "--iters", "4", "--zero-draws", "2"]
QUIET = re.compile(
    r"^((signal|null)\|\S+ [0-9.]+ s|note: dropped .*|\{\"written\": \d+, \"state\": .*\}|setup written: .*)$"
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
    base = Panel(frame, settlements(None, None), [("lake/s5-tool.parquet", 1)], cfg)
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


def _patch(mp: pytest.MonkeyPatch, root: Path, *, spec: Source5Spec | None = SPEC) -> None:
    """Synthetic inputs, plenty of memory, the empty data root as the default and (by default) the test spec."""
    mp.setitem(MAIN.__globals__, "DATA_ROOT", root)
    mp.setitem(MAIN.__globals__, "load_inputs", _load)
    mp.setitem(MAIN.__globals__, "free_mb", lambda: 10_000.0)
    mp.setitem(MAIN.__globals__, "peak_mb", lambda: 500.0)
    mp.setitem(MAIN.__globals__, "SPEC", spec)


def _register(mp: pytest.MonkeyPatch) -> None:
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
    """The trial setup and one z4 market (seed 9), shared by the tests that read them."""
    data = tmp_path_factory.mktemp("s5-trial")
    with pytest.MonkeyPatch.context() as mp:
        _patch(mp, data)
        assert MAIN([*SETUP, "--trial", "--small", "--root", str(data)]) == 0
        assert MAIN(["signal", "--condition", "z4", "--trial", "--small", "--limit", "1", "--root", str(data)]) == 0
        yield data


# ---- refusals


def test_an_unregistered_run_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, root, spec=None)
    assert MAIN.__globals__["REGISTRATION_SHA256"] is None and MAIN.__globals__["SETUP_SHA256"] is None
    # the harness setup E1 / E3 / E2 / E7 pin (task s5spec)
    assert (
        MAIN.__globals__["HARNESS_SETUP_SHA256"] == "70a0df42c08a617554c6feef3ed34552086e2c5086dfecd3acaf3bd0600833d4"
    )
    for argv in (
        ["--check-only"],
        SETUP,
        ["signal", "--condition", "z4"],
        ["null", "--kind", "neutral"],
        ["--report"],
    ):
        assert MAIN([*argv, "--root", str(root)]) == 3, argv
    out = capsys.readouterr().out
    assert "SPEC is not set" in out and "not registered yet" in out and "SETUP_SHA256" in out
    assert MAIN(["signal", "--condition", "z4", "--trial", "--small", "--limit", "1", "--root", str(root)]) == 3
    assert "SPEC" in capsys.readouterr().out  # a trial needs the spec too
    assert list(root.iterdir()) == []


def test_a_set_spec_alone_does_not_register_the_measurement(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, root)
    # with the pinned constant: a registered setup still needs the harness setup file itself, and writes nothing
    assert MAIN([*SETUP, "--root", str(root)]) == 3
    assert "refused" in capsys.readouterr().out and list(root.iterdir()) == []
    monkeypatch.setitem(MAIN.__globals__, "HARNESS_SETUP_SHA256", None)  # as before the spec commit pinned it
    for argv in (["--check-only"], ["signal", "--condition", "z4"], ["null", "--kind", "bootstrap"], ["--report"]):
        assert MAIN([*argv, "--root", str(root)]) == 3, argv
    out = capsys.readouterr().out
    assert "not registered yet" in out and "SETUP_SHA256" in out
    assert MAIN([*SETUP, "--root", str(root)]) == 3  # the registered setup needs the pinned harness setup
    assert "HARNESS_SETUP_SHA256" in capsys.readouterr().out
    _register(monkeypatch)
    assert MAIN(["--check-only", "--root", str(root)]) == 0
    assert "start checks passed" in capsys.readouterr().out
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("seed", ["56", "69", "79", "80", "90"])
def test_a_trial_may_not_use_a_registered_seed(seed: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, root)
    for argv in (["signal", "--condition", "z4"], ["null", "--kind", "neutral"], SETUP, ["--check-only"]):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--trial", "--seed", seed, "--small", "--limit", "1", "--root", str(root)])
        assert stop.value.code == 2
    assert list(root.iterdir()) == []


def test_the_trial_options_are_for_trials_only(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, root)
    for argv in (
        ["signal", "--condition", "z4", "--seed", "11"],
        ["signal", "--condition", "z4", "--small"],
        ["signal"],
        ["null"],
        ["signal", "--condition", "z5", "--trial"],
        ["null", "--kind", "block1", "--trial"],
        ["setup", "--trial", "--small"],  # the fit's numbers have no default
        ["--report", "--trial"],
    ):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--root", str(root)])
        assert stop.value.code == 2, argv
    assert list(root.iterdir()) == []


def test_the_memory_stop_exits_3_before_any_market(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, root)
    monkeypatch.setitem(MAIN.__globals__, "free_mb", lambda: 2_999.0)
    for argv in (["signal", "--condition", "z4"], ["null", "--kind", "neutral"]):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--trial", "--small", "--limit", "1", "--root", str(root)])
        assert stop.value.code == 3
    assert list(root.iterdir()) == []


def test_help_names_the_calls(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        MAIN(["--help"])
    assert stop.value.code == 0
    out = capsys.readouterr().out
    assert "NOT REGISTERED" in out and "--report" in out and "setup" in out and "signal" in out


def test_a_trial_without_a_limit_runs_20_rows_on_seed_9(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, root)
    seen: dict[str, object] = {}

    def fake_run(*_a: object, **kw: object) -> int:
        seen.update(kw)
        return 0

    monkeypatch.setitem(MAIN.__globals__, "null_run", fake_run)
    assert MAIN(["null", "--kind", "neutral", "--trial", "--small", "--root", str(root)]) == 0
    assert seen["limit"] == 20 and seen["base_seed"] == 9
    assert MAIN(["null", "--kind", "neutral", "--trial", "--small", "--limit", "3", "--root", str(root)]) == 0
    assert seen["limit"] == 3


# ---- the setup and the runs


def test_the_trial_setup_writes_its_own_file_and_never_overwrites_it(
    trial: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sd = trial / "run" / TRIAL_DIR
    setup = cast(dict[str, Any], json.loads((sd / "setup.json").read_bytes().decode("utf-8")))
    assert setup["trial"] is True and setup["spec_digest"] == s5.digest(SPEC) and setup["seed"] == 9
    assert set(setup["strengths"]) == {"z4", "z6"} and 0 < setup["strengths"]["z4"] < setup["strengths"]["z6"]
    assert set(setup["zero"]) == {"mean", "se", "draws"}
    _patch(monkeypatch, trial)
    before = (sd / "setup.json").read_bytes()
    assert MAIN([*SETUP, "--trial", "--small", "--root", str(trial)]) == 3
    assert "exists" in capsys.readouterr().out
    assert (sd / "setup.json").read_bytes() == before
    assert not (trial / "run" / "funnel-power-m4v21.setup.json").exists()


def test_a_trial_z4_row_carries_the_arm_and_the_same_bar_oracle(trial: Path) -> None:
    rows = _rows(trial / "run" / TRIAL_DIR / "signal-z4.jsonl")[:1]
    assert [r["key"] for r in rows] == [s5.signal_key("z4", 0)]
    r = rows[0]
    assert r["seed"] == seed_of(9, "signal", "z4", 0) and r["trial"] is True
    assert r["settings_digest"] == s5.digest(SPEC) and r["registration_sha256"] == ""
    assert r["plants"] == {"stable_beta": r["strength"]} and r["strength"] > 0
    assert isinstance(r["oracle_pass"], bool) and r["oracle_days"] > 0 and r["bar_days"] > 0
    assert r["oracle_bar"] > 0 and r["oracle_n"] > 0
    arm = r[s5.ARM_KEY]
    assert {"cause", "r0", "pooled_sr"} <= set(arm) and ("verdict" in arm) == (arm["r0"] is True)
    assert arm["arm_settings"] == SPEC.arm.settings() and arm["cause"] not in ("data_missing", "error")
    assert any("trial" in p for p in s5.report_problems(rows, SPEC, s5.digest(SPEC)))
    assert not (trial / "run" / TRIAL_DIR / "tmp").exists() or not list((trial / "run" / TRIAL_DIR / "tmp").iterdir())


def test_a_trial_prints_keys_and_seconds_only_and_resumes(
    trial: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, trial)
    sd = trial / "run" / TRIAL_DIR
    assert len(_rows(sd / "signal-z4.jsonl")) == 1  # precondition: the fixture's market only
    assert MAIN(["signal", "--condition", "z4", "--trial", "--small", "--limit", "1", "--root", str(trial)]) == 0
    _quiet(capsys.readouterr().out)
    assert [r["key"] for r in _rows(sd / "signal-z4.jsonl")] == [s5.signal_key("z4", k) for k in (0, 1)]
    assert MAIN(["null", "--kind", "bootstrap", "--trial", "--small", "--limit", "1", "--root", str(trial)]) == 0
    _quiet(capsys.readouterr().out)
    null = _rows(sd / "null-bootstrap.jsonl")
    assert [r["key"] for r in null] == [s5.null_key("bootstrap", 0)]
    assert null[0]["seed"] == seed_of(9, "null", "bootstrap", 0) and "oracle_pass" not in null[0]


def test_the_report_refuses_without_the_registration(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, root)
    _register(monkeypatch)
    assert MAIN(["--report", "--root", str(root)]) == 3  # no rows: the registered key set is not whole
    assert "no row yet" in capsys.readouterr().out
