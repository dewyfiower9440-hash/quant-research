"""ADR-079 decision 5: seeds 69 / 70 are registered for the F1b confirmation measurement; registered seeds 56..70."""

from __future__ import annotations

import runpy
import sys
import types
from pathlib import Path

import pytest

from quant_research.validator.funnel_power import (
    F1B_SEEDS,
    M2_SEED_HISTORY,
    PROBE_SEED,
    REGISTERED_SEEDS,
    V2_SEEDS,
    f1b_seed_problem,
)

TOOL = Path(__file__).resolve().parents[2] / "tools" / "measure_funnel_power.py"


def test_registered_seeds_are_56_to_70_and_hold_every_named_seed() -> None:
    assert frozenset(range(56, 71)) == REGISTERED_SEEDS
    assert F1B_SEEDS == {"signal_neutral": 69, "bootstrap": 70}
    named = {*V2_SEEDS.values(), *M2_SEED_HISTORY.values(), PROBE_SEED, *F1B_SEEDS.values()}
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
