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
from typing import cast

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


def settings_v2() -> dict[str, object]:
    """The harness v2 settings (ADR-070..077 with the user decisions of 2026-12-06), registered by `digest_v2()`
    (pinned in tests/validator/test_funnel_m1.py) before M4-0 runs. The numbers are read from the code that
    judges, so changing one changes the hash. `settings()` and its registered hash (ADR-067 / ADR-068) are
    unchanged. The M2 regression tolerance is not a number here: by decision it is registered later, before the
    baseline M2, and the rule that says so is hashed."""
    from quant_research.brain.power_statement import MIN_ADOPT_AT_GAIN, NULL_RATES, SWITCH_GAINS
    from quant_research.search.pipeline import point_json
    from quant_research.strategy.space import space_of
    from quant_research.validator.funnel_power import (
        BUDGET_PROBE_EVERY,
        BUDGET_PROBE_S1,
        CALIBRATION_CHECK_DRAWS,
        HARNESS_V2,
        LAG_STRESSES,
        LAG_TIE,
        LOOKAHEAD_EXTENSION,
        M1_REPS,
        M2_SEED_HISTORY,
        M2_TOLERANCE,
        M4_ZERO_HISTORY,
        M4B_JUDGED_Z,
        M4B_KEEP,
        M4B_MARGIN,
        M4B_NULL_MAX,
        M4B_PROXY_RHO,
        M4B_REPORT_Z,
        M4B_REPS,
        M4B_SPARSE_FAMILY,
        M4B_SPARSE_MAX,
        OVERFIT_EXTENSION,
        PROBE_MARGIN,
        PROBE_REPS,
        PROBE_SIZING,
        PROBE_VARIANTS,
        REPEAT_MARKETS,
        REPEAT_SEEDS,
        REPEAT_Z,
        RHO_UPPER_COVERAGE_OK,
        RHO_UPPER_METHOD,
        RHO_UPPER_STOP,
        S1_EXPOSURE_BAR,
        SOURCE_NAMES,
        STRENGTH_ZERO_ALPHAS,
        STRENGTH_ZERO_DRAWS,
        V2_CALIBRATION_DRAWS,
        V2_COST,
        V2_SEEDS,
        grid_centre,
        m4b_pair_keys,
        repeat_cells,
    )
    from quant_research.validator.null_pipeline import STRENGTH_ZERO_LIMIT, STRENGTH_ZERO_Q, WINSOR
    from quant_research.validator.verdict import DecisionRule

    rule = DecisionRule()  # the validator's registered rule: its hash is part of what a v2 run is judged by
    harness = runpy.run_path(str(Path(__file__).with_name("measure_funnel_power.py")))  # main() is not run
    campaign = runpy.run_path(str(Path(__file__).with_name("run_campaign.py")))
    return {
        "v1": digest(),  # the M1 / M2 settings the v2 runs still read (cells, the calibration set)
        "harness": HARNESS_V2,
        # M4 66 (62 and 65 failed M4-0), the M2 after the validator change 68 (63 and 67 finished), the probe 64
        "seeds": dict(V2_SEEDS),
        "source": {  # ADR-071
            "name": SOURCE_NAMES["neutral"],
            "winsor": WINSOR,
            "sign_unit": "day-common",
            "block_days": harness["BLOCK_DAYS"],
            "nulls": sorted(SOURCE_NAMES.values()),  # both run; judged by the larger of each gate number
            "strength_zero": {
                "alphas": list(STRENGTH_ZERO_ALPHAS),
                "draws": STRENGTH_ZERO_DRAWS,
                "limit": STRENGTH_ZERO_LIMIT,
                # ADR-071 addendum 4 (harness v2.1): the 99 % interval of the mean inside the limit; the rule was
                # changed after two failed M4-0 (seeds 62, 65): one run on the new seed, then the source is fixed
                "interval": 0.99,
                "q": STRENGTH_ZERO_Q,
                "history": dict(M4_ZERO_HISTORY),
            },
        },
        # user decision 2026-12-06 (m4zero-v21, 3): strengths fitted on 32 markets, measured again on 500
        "calibration": {
            "draws": V2_CALIBRATION_DRAWS,
            "check_draws": CALIBRATION_CHECK_DRAWS,
            "check": "recorded, not a gate",
        },
        "cost": {"calibration": V2_COST, "s1": "calibrated"},  # ADR-077 decision 8, user decisions (3) and (6)
        "s1_exposure": {  # ADR-070
            "bar": S1_EXPOSURE_BAR,
            "budget_probe": {"s1_count": BUDGET_PROBE_S1, "every": BUDGET_PROBE_EVERY},
            # ADR-070 decision 4 as `m4b_judgment` computes it (user decision 2026-12-06: rule cells only; the model
            # cells are reported apart; the null gate keeps its 888 batches under both nulls, the larger of each)
            "adoption": {
                # (c) and (d) read the 258 judged batches: the z 4 rule cells x 129 replications (ADR-075)
                "pairs": {"reps": M4B_REPS, "count": len(m4b_pair_keys()), "z": M4B_JUDGED_Z},
                "sparse": {
                    "family": M4B_SPARSE_FAMILY,
                    "max": M4B_SPARSE_MAX,
                    "of": M1_REPS,  # the first 43 replications
                    "z": M4B_JUDGED_Z,
                    "counted": "cause sparse, or no point finished S2",
                },
                "null_max": {"candidates": M4B_NULL_MAX[0], "final": M4B_NULL_MAX[1], "nulls": "both, the larger"},
                "noninferiority": {"margin": M4B_MARGIN, "z": M4B_JUDGED_Z, "bound": "paired Wald, one-sided 95 %"},
                "reported_z": M4B_REPORT_Z,
                "proxy_rank_correlation": {
                    "min": M4B_PROXY_RHO,
                    "over": "the S2 points of the off run's judged batches",
                },
                "cells": "rule cells only; model cells reported apart",
                "keep_assumptions": list(M4B_KEEP),
            },
        },
        "closing": {  # ADR-072
            "n_cap": 1000,
            "family_budget": 1.5,
            "max_undetermined_share": campaign["MAX_UNDETERMINED_SHARE"],
            "min_power": campaign["MIN_ABSENCE_POWER"],
            "repetition": {
                "markets": REPEAT_MARKETS,
                "seeds": REPEAT_SEEDS,
                "z": REPEAT_Z,
                "rho_upper_stop": RHO_UPPER_STOP,
                "cell": repeat_cells(),  # the family that expresses each repeated alpha
                # user decision 2026-12-06 (1): Searle's exact F bound; usable for an absence with power only with
                # a simulated coverage >= 0.95 (docs/measurements/2026-12-06-rho-rep-coverage.md: not reached)
                "upper_method": RHO_UPPER_METHOD,
                "upper_usable_for_absence": RHO_UPPER_COVERAGE_OK,
            },
        },
        "probe": {  # ADR-074
            "reps": PROBE_REPS,
            "margin": PROBE_MARGIN,
            "variants": list(PROBE_VARIANTS),
            # user decision 2026-12-06 (6): the centre of the low_vol v5 grid (lower middle), sizing equal_capped
            "point": point_json(grid_centre(space_of("low_vol@1d/v5"), sizing=PROBE_SIZING)),
            "overlap_priority": "above_zero",  # user decision 2026-12-06 (2): > 0 wins over equivalent to 0
        },
        "switch_power": {  # ADR-075
            "gains": list(SWITCH_GAINS),
            "null_rates": list(NULL_RATES),
            "min_adopt_at_gain_0_10": MIN_ADOPT_AT_GAIN,
        },
        "lag_rule": {  # ADR-076
            "stresses": list(LAG_STRESSES),
            "tie": LAG_TIE,
            "loss_denominator": "every planted batch of the precise set",
            # user decision 2026-12-06 (4): no leaked batch at the validator -> the lookahead reps are doubled once
            # (pre-registered); still none -> option B (the stricter) is applied by default
            "no_leaked_candidate": {"extend_lookahead_reps_once": LOOKAHEAD_EXTENSION, "then": "B"},
            # ADR-076 addendum 2 (2026-12-07): the registered rule chose B on the M2 re-run of seed 63. Addendum 3
            # (user decision 2026-12-07, after the results: adr076rev): the validator applies C4(0.25) instead, each
            # lag stress significant at 0.05 (`sr_test`: p < alpha) and keeping a quarter of the holdout SR.
            "applied": {
                "option": "C4(0.25)",
                "replaces": "B",
                "lag_stress_alpha": rule.lag_stress_alpha,
                "lag_retention": rule.lag_retention,
                "stress_version": rule.stress_version,
                "compare": "p < alpha and SR_lag >= r x SR_holdout",
                "rule_changed_after_results": True,
                "rule_hash": rule.hash(),
            },
        },
        # ADR-076 addendum 2 (user decisions 2026-12-07): the M2 after the validator change, its validity rule for
        # a defect that never reaches the validator, and the tolerance registered before its rows exist
        "m2_feedback": {
            "baseline": "the first valid M2 after the validator change",
            "seed_history": dict(M2_SEED_HISTORY),
            "tolerance": {
                "max_recovery_drop": M2_TOLERANCE.max_recovery_drop,
                "max_false_candidate_rise": M2_TOLERANCE.max_false_candidate_rise,
                "max_failed_share": M2_TOLERANCE.max_failed_share,
                "min_defect_candidate_share": M2_TOLERANCE.min_defect_candidate_share,
            },
            "validity": {
                "missed_defect": "invalid",
                "no_overfit_at_validator": {"extend_overfit_reps_once": OVERFIT_EXTENSION, "then": "unconfirmed"},
                "judged_by": "every other defect, each with at least one batch at the validator",
                "direct_injection_test": "tests/validator/test_null_pipeline.py",
            },
        },
    }


def digest_v2() -> str:
    """The registered hash of the harness v2 settings (ADR-070..077, decisions of 2026-12-06)."""
    return hashlib.sha256(
        json.dumps(settings_v2(), sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def unregistered_v2() -> list[str]:
    """The places of `settings_v2` still to be fixed (dotted paths); the v2 hash is registered when this is empty."""

    def walk(node: object, path: str) -> list[str]:
        if node is None:
            return [path]
        if isinstance(node, dict):
            items = cast(dict[str, object], node).items()
            return [p for k, v in items for p in walk(v, f"{path}.{k}" if path else k)]
        return []

    return walk(settings_v2(), "")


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
