"""tools/run_campaign.py: the c3 options of t1impl2 (ADR-072 N cap and area budget, ADR-077 costs)."""

from __future__ import annotations

import json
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


def test_the_trials_of_the_pre_checks_join_the_prior_n_and_an_unreadable_record_is_an_error(tmp_path: Path) -> None:
    """ADR-073 decision 3: `run/precheck-*.json` records count in every campaign's pooled N; trial runs count 0."""
    from quant_research.search.campaign_runner import PRECHECK_PRIOR, pooled_n
    from quant_research.search.precheck import PrecheckError

    precheck_prior = TOOL["precheck_prior"]
    assert precheck_prior(tmp_path) == 0  # no pre-check ran: the prior N is what it was
    assert pooled_n([], {"w1": 3, "w2": 4}) == 9
    (tmp_path / "precheck-a.json").write_text(json.dumps({"precheck_id": "a", "trials": {PRECHECK_PRIOR: 31}}))
    (tmp_path / "precheck-b.json").write_text(
        json.dumps({"precheck_id": "b", "trial": True, "trials": {PRECHECK_PRIOR: 0}})
    )
    (tmp_path / "precheck-a.md").write_text("the report of a, not a record")
    assert precheck_prior(tmp_path) == 31
    assert pooled_n([], {"w1": 3, "w2": 4, PRECHECK_PRIOR: 31}) == 9 + 31
    (tmp_path / "precheck-c.json").write_text("{not json")
    with pytest.raises(PrecheckError, match="unreadable pre-check file precheck-c"):
        precheck_prior(tmp_path)
    (tmp_path / "precheck-c.json").write_text(json.dumps({"precheck_id": "c"}))
    with pytest.raises(PrecheckError, match="no trial count"):
        precheck_prior(tmp_path)
