"""tools/run_campaign.py: the c3 options of t1impl2 (ADR-072 N cap and area budget, ADR-077 costs)."""

from __future__ import annotations

import runpy
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import cast

import pytest

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "run_campaign.py"))
parse_recovery = cast(Callable[[str | None], tuple[int, int] | None], TOOL["parse_recovery"])
resumable = cast(Callable[[Mapping[str, object], Mapping[str, object], Sequence[str]], bool], TOOL["resumable"])


def test_the_harness_recovery_is_found_over_planted() -> None:
    assert parse_recovery(None) is None
    assert parse_recovery("30/258") == (30, 258)
    for bad in ("30", "a/b", "31/30", "0/0", "-1/5", "0/258"):
        with pytest.raises(ValueError, match="harness-recovery"):
            parse_recovery(bad)


def test_a_resume_must_keep_the_costs_and_a_campaign_without_them_resumes_as_before() -> None:
    """The cost table defines the evaluations (ADR-077): a campaign started on the priors (no `cost` key, as c1 and
    c2) resumes only without one, and one started with a table only with the same table and S1 setting."""
    grid = ["momentum@1h|top30|w2"]
    base: dict[str, object] = {"grid": grid, "grid_mode": "cli", "max_pulls": 3, "config": {"seed": 0}}
    priced = base | {"cost": {"calibration": "cost-cal-v1:ecb38effb8f1", "s1_calibrated": True}}
    other = base | {"cost": {"calibration": "cost-cal-v1:ecb38effb8f1", "s1_calibrated": False}}
    assert resumable(base, base, grid)
    assert resumable(priced, priced, grid)
    assert not resumable(base, priced, grid)
    assert not resumable(priced, base, grid)
    assert not resumable(priced, other, grid)


def test_the_tool_registers_the_adr_072_numbers_it_judges_by() -> None:
    assert (TOOL["MAX_UNDETERMINED_SHARE"], TOOL["MIN_ABSENCE_POWER"], TOOL["HOLDOUT_DAYS"]) == (0.3, 0.8, 700)
