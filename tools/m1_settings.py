"""T1 M1 / M2: the registered settings as one canonical JSON and its sha256 (ADR-067 / ADR-068).

    uv run python tools/m1_settings.py          # prints the JSON and the hash

The market, run and calibration settings are read from the code that runs the measurement (funnel_power,
calibration_set, campaign_runner, and SHAPES / HOLDOUT_DAYS of tools/measure_funnel_power.py), so changing any
of them changes the hash the ADRs registered before the run (invariant 5). The adoption conditions are values
REGISTERED HERE: no code judges by them; the verdict is recounted by result-verifier against these numbers."""

from __future__ import annotations

import hashlib
import json
import runpy
from dataclasses import asdict
from pathlib import Path

ADOPTION: dict[str, object] = {
    "null_batches": 888,
    "max_null_candidates": 3,
    "max_null_final": 1,
    "candidate_wilson_upper": 0.01,
    "selection": "small-fish §5 + effective recovery (relaxed-only candidates x stage-2 power)",
    "stage2_power": 0.59,
    "tie_order": ["r0", "r1", "r2"],
    "confirm_x2": {"recovery_gain": 0.10, "paired_one_sided_p": 0.05, "z": 3.0},
    "residual": {"noninferiority_margin": -0.05, "z": 3.0},
    "model_cell": "on (improvement 3, not re-measured)",
    "boosting": "excluded until the package decision",
    "z_near_zero": "recorded as below the funnel's reach; no rule changes",
}


def settings() -> dict[str, object]:
    from quant_research.brain.calibration_set import PRECISE_SET
    from quant_research.search.campaign_runner import STAGE1_FIXED_N
    from quant_research.validator.funnel_power import (
        CRASH_QUANTILE,
        DEFECT_PLANS,
        M1_KINDS,
        M1_N_RULE,
        M1_NULL_REPS,
        M1_REPS,
        M1_RULES,
        M1_SEED,
        M1_SPACE_VERSION,
        M2_SEED,
        OVERFIT_Z,
        paired_conditions,
        paired_null_conditions,
    )

    harness = runpy.run_path(str(Path(__file__).with_name("measure_funnel_power.py")))  # main() is not run
    return {
        "m1": {
            "seed": M1_SEED,
            "space_version": M1_SPACE_VERSION,
            "n_rule": M1_N_RULE,
            "signal_reps": M1_REPS,
            "null_reps_per_family": M1_NULL_REPS,
            "null_families": [c.family for c in paired_null_conditions("v0p")],
            "signal_cells": sorted({(c.alpha, c.family, c.role) for c in paired_conditions("v0p", (3.0,))}),
            "kinds": {k: asdict(v) for k, v in M1_KINDS.items()},
            "rules": list(M1_RULES),
            "fixed_n": STAGE1_FIXED_N,
            "shapes": {w: list(v) for w, v in harness["SHAPES"].items()},
            "holdout_days": harness["HOLDOUT_DAYS"],
            "warmup_days": harness["WARMUP_DAYS"],
            "crash_quantile": CRASH_QUANTILE,
        },
        "adoption": ADOPTION,
        "m2": {
            "seed": M2_SEED,
            "set": PRECISE_SET.version,
            "cases": {
                c.id: {
                    "alpha": c.alpha,
                    "z": c.z,
                    "family": c.family,
                    "role": c.role,
                    "reps": c.reps,
                    "defect": None if c.defect is None else c.defect.id,
                    "expected": None if c.defect is None else c.defect.expected,
                }
                for c in PRECISE_SET.cases
            },
            "defects": {k: asdict(v) for k, v in DEFECT_PLANS.items()},
            "overfit_z": OVERFIT_Z,
        },
    }


def canonical() -> str:
    return json.dumps(settings(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest() -> str:
    """The registered hash (ADR-067 / ADR-068); the test reads this, not a copy of the serialization."""
    return hashlib.sha256(canonical().encode("utf-8")).hexdigest()


def main() -> int:
    print(canonical())
    print("sha256", digest())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
