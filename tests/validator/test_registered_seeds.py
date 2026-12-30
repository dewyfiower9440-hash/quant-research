"""ADR-079 decision 5: seeds 69 / 70 are registered for the F1b confirmation measurement; registered seeds 56..92
(ADR-083 / ADR-084 reserve 71..90 for the power plan's measurements; P1a, item B; powerplan P4b-3 reserves 91 for
the cost-underestimate defect measurement and fimpl (2026-12-27) 92 for the funding-omission defect measurement, so
the failure path starts at 93)."""

from __future__ import annotations

import runpy
import sys
import types
from pathlib import Path

import pytest

from quant_research.validator.funnel_power import (
    DEFECT_COST_SEED,
    DEFECT_FUNDING_SEED,
    E1_SEEDS,
    F1B_SEEDS,
    M2_SEED_HISTORY,
    PROBE_SEED,
    REGISTERED_SEEDS,
    TRIAL_SEED,
    V2_SEEDS,
    f1b_seed_problem,
    registered_seed_problem,
    trial_seed_problem,
)

TOOL = Path(__file__).resolve().parents[2] / "tools" / "measure_funnel_power.py"


@pytest.fixture(autouse=True)
def empty_data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tool's main is called here: should a refusal ever be missing, the run finds an empty data root, not
    the real lake."""
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))


def test_registered_seeds_are_56_to_92() -> None:
    assert (
        frozenset(range(56, 93)) | frozenset(range(101, 113)) == REGISTERED_SEEDS
    )  # 101..112: srcloop2, the source cards
    assert F1B_SEEDS == {"signal_neutral": 69, "bootstrap": 70}
    assert E1_SEEDS == {"signal_neutral": 71, "bootstrap": 72}  # ADR-083 decision 2
    assert DEFECT_COST_SEED == 91  # powerplan P4b-3
    assert DEFECT_FUNDING_SEED == 92  # fimpl: the funding-omission defect
    named = {
        *V2_SEEDS.values(),
        *M2_SEED_HISTORY.values(),
        PROBE_SEED,
        *F1B_SEEDS.values(),
        *E1_SEEDS.values(),
        DEFECT_COST_SEED,
        DEFECT_FUNDING_SEED,
    }
    assert named <= REGISTERED_SEEDS
    assert 9 not in REGISTERED_SEEDS  # the trial seed


@pytest.mark.parametrize("seed", [69, 70])
def test_a_trial_may_not_use_an_f1b_seed(seed: int) -> None:
    why = f1b_seed_problem(seed, trial=True)
    assert why is not None and "ADR-079" in why
    assert f1b_seed_problem(seed, trial=False) is None  # the registered tool decides its own runs
    assert f1b_seed_problem(9, trial=True) is None
    assert f1b_seed_problem(68, trial=True) is None  # the older registered seeds keep their own rules


@pytest.mark.parametrize("seed", ["69", "70"])
def test_measure_funnel_power_refuses_a_trial_on_an_f1b_seed(seed: str, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = runpy.run_path(str(TOOL))
    main = tool["main"]
    assert isinstance(main, types.FunctionType)
    monkeypatch.setattr(sys, "argv", ["measure_funnel_power.py", "--trial", "--seed", seed, "--funnel", "v0p"])
    with pytest.raises(SystemExit) as stop:
        main()
    assert stop.value.code == 2  # argparse error, before anything is read or written


@pytest.mark.parametrize("seed", [56, 59, 62, 64, 66, 68, 69, 70, 71, 80, 81, 90, 91, 92])
def test_a_trial_may_not_use_any_registered_seed(seed: int) -> None:
    """Corrections addendum 5 (7) to ADR-070..078: no trial on a registered seed, not only on the F1b ones."""
    why = trial_seed_problem(seed, trial=True)
    assert why is not None and "registered" in why
    assert seed in F1B_SEEDS.values() or "56..92" in why  # the F1b seeds keep their own message (ADR-079)
    assert trial_seed_problem(seed, trial=False) is None  # a registered run checks its own seed elsewhere
    assert trial_seed_problem(TRIAL_SEED, trial=True) is None
    assert trial_seed_problem(55, trial=True) is None and trial_seed_problem(93, trial=True) is None


@pytest.mark.parametrize("seed", [56, 70, 71, 90, 91, 92])
def test_a_registered_seed_is_a_problem_whatever_the_mode(seed: int) -> None:
    """For the tools that have no registered mode (the null tools): 56..92 is always refused."""
    why = registered_seed_problem(seed)
    assert why is not None and "56..92" in why
    assert registered_seed_problem(55) is None and registered_seed_problem(93) is None
    assert registered_seed_problem(TRIAL_SEED) is None


@pytest.mark.parametrize("seed", ["56", "66", "68", "71", "90"])
def test_measure_funnel_power_refuses_a_trial_on_any_registered_seed(
    seed: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = runpy.run_path(str(TOOL))["main"]
    assert isinstance(main, types.FunctionType)
    monkeypatch.setattr(sys, "argv", ["measure_funnel_power.py", "--trial", "--seed", seed, "--funnel", "v0p"])
    with pytest.raises(SystemExit) as stop:
        main()
    assert stop.value.code == 2


def test_the_default_seed_is_the_trial_seed_for_a_trial_and_none_for_a_registered_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old default 56 was a registered seed: a trial without --seed now runs on the trial seed, and a registered
    run must name its seed (argparse error, before anything is read)."""
    tool = runpy.run_path(str(TOOL))
    resolve = tool["resolve_seed"]
    assert isinstance(resolve, types.FunctionType)
    assert resolve(None, trial=True) == TRIAL_SEED
    assert resolve(11, trial=True) == 11
    assert resolve(58, trial=False) == 58
    with pytest.raises(ValueError, match="--seed"):
        resolve(None, trial=False)
    main = tool["main"]
    assert isinstance(main, types.FunctionType)
    monkeypatch.setattr(sys, "argv", ["measure_funnel_power.py", "--funnel", "v0p"])
    with pytest.raises(SystemExit) as stop:
        main()
    assert stop.value.code == 2


def test_the_m4b_report_needs_no_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of c3prep: `--m4b-report` reads finished state files and uses no seed, so it must not stop at the seed
    rule (operations.md §24 gives it without --seed); it reaches its own argument check."""
    main = runpy.run_path(str(TOOL))["main"]
    assert isinstance(main, types.FunctionType)
    monkeypatch.setattr(sys, "argv", ["measure_funnel_power.py", "--m4b-report"])
    with pytest.raises(SystemExit) as stop:
        main()
    assert stop.value.code != 2 and "needs --off-state" in str(stop.value.code)
