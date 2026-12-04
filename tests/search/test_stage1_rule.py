"""T1-1 (T1 design §B): the stage-1 rule switch R0 / R1 / R2. R0 is the ADR-049 bar (N = judged S3 + 2), R1 and R2
fix N at 110 and 50 (v3.1 §5.1 improvement 1). The cross step records every rule's bar, the pooled days and the
normal-approximation p, and judges on the configured rule's bar; R0 stays exactly what it was."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from statistics import NormalDist
from typing import cast

import pytest

from quant_research.backtest.panel import Panel
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.search.campaign import BatchSummary, CampaignState, Cell, classify, summary_from_json
from quant_research.search.campaign_runner import (
    STAGE1_FIXED_N,
    CampaignConfig,
    Stage1Rule,
    pooled_null_threshold,
    stage1_bars,
    summarize,
    with_cross,
)
from quant_research.search.multiplicity import expected_max_sr
from quant_research.search.optimizers import RandomSearcher
from quant_research.search.pipeline import SearchBudget, run_family_search
from quant_research.search.s1 import S1Config
from quant_research.strategy.space import space_of


def test_the_fixed_n_of_r1_and_r2_are_the_registered_values() -> None:
    assert STAGE1_FIXED_N == {"r1": 110, "r2": 50}


def test_r0_is_the_adr_049_bar_and_r1_r2_use_their_fixed_n() -> None:
    prior = {"w1": 220, "w2": 219}  # N = 439 + 2 = 441, the c1 + c2 count of the T1 design
    bars = stage1_bars([], prior, 454)
    assert bars["r0"] == pooled_null_threshold([], prior, 454)
    assert bars["r1"] == pytest.approx(expected_max_sr(110, 1 / 454))
    assert bars["r2"] == pytest.approx(expected_max_sr(50, 1 / 454))
    assert bars["r2"] < bars["r1"] < bars["r0"]  # with N above 110 both fixed rules relax the bar
    assert bars["r0"] * 454**0.5 == pytest.approx(3.02, abs=0.01)  # z of the design's R0 at N 441, 454 days


def test_the_rule_is_part_of_a_campaigns_identity_only_when_it_is_not_r0() -> None:
    assert "stage1_rule" not in CampaignConfig().identity()  # c1, c2 and older files must still resume
    assert CampaignConfig(space_version=5, stage1_rule="r2").identity()["stage1_rule"] == "r2"
    from_a_file = json.loads('{"stage1_rule": "r3"}')  # R3 / R4 were left out by the design (§B.1)
    with pytest.raises(ValueError, match="stage1_rule"):
        CampaignConfig(stage1_rule=from_a_file["stage1_rule"])
    with pytest.raises(ValueError, match="cell"):
        CampaignConfig(n_rule="cell", stage1_rule="r1")  # a fixed N has no cell-level counterpart


def test_the_new_fields_round_trip_and_files_without_them_keep_their_shape() -> None:
    cell = Cell.parse("mean_reversion@1d|top100|w2")
    plain = BatchSummary(1, 1, 1, 1, 0.1, 0.1, 0.0, 0.5, 0.02, (), cross_sr=0.02, pooled_sr=0.2, pooled_threshold=0.1)
    ruled = replace(plain, pooled_days=454, pooled_p=0.01, bar_r1=0.09, bar_r2=0.08)
    state = CampaignState.new("c3", [cell])
    state.record(cell, "candidate", plain, reward=0.0)
    state.record(cell, "candidate", ruled, reward=0.0)
    stored = [cast(Mapping[str, object], h["summary"]) for h in CampaignState.from_json(state.to_json()).history]
    assert "pooled_days" not in stored[0] and "bar_r1" not in stored[0]
    assert summary_from_json(stored[0]) == plain and summary_from_json(stored[1]) == ruled


def test_the_cross_step_records_every_rule_and_judges_on_the_configured_one(
    env: tuple[Catalog, TrialLedger],
    panels: tuple[Panel, Panel],
) -> None:
    catalog, ledger = env
    selection, confirmation = panels
    result = run_family_search(
        ledger,
        "momentum@1h",
        RandomSearcher(space_of("momentum@1h"), 5),
        selection=selection,
        confirmation=confirmation,
        catalog=catalog,
        config={"t": 1},
        s1=S1Config(horizon_bars=24),
        budget=SearchBudget(s1_count=12, top_k=3, promote_rate=0.0, s3_top=1),
        seed=5,
        fold="t:c:0",
    )
    summary = summarize(result, min_exposure=0.0)
    assert summary.s3_trial_id is not None  # precondition: an S3 ran
    cell = Cell("momentum", "1h", 30, "w2")
    state = CampaignState.new("t", [cell])
    prior_s3 = {"w1": 220, "w2": 219}

    def cross(rule: Stage1Rule) -> BatchSummary:
        return with_cross(
            summary,
            result,
            state,
            cell,
            ledger=ledger,
            catalog=catalog,
            panels=lambda _c: (confirmation, selection),
            seed=5,
            fold="t:c:0",
            prior_s3=prior_s3,
            stage1_rule=rule,
        )

    r0 = cross("r0")
    assert r0.pooled_sr is not None and r0.pooled_days is not None  # precondition: the cross run was judged
    days = r0.pooled_days
    bars = stage1_bars([], prior_s3, days)
    assert r0.pooled_threshold == bars["r0"]  # R0 unchanged
    assert (r0.bar_r1, r0.bar_r2) == (bars["r1"], bars["r2"])
    assert r0.pooled_p == pytest.approx(1 - NormalDist().cdf(r0.pooled_sr * days**0.5))
    r2 = cross("r2")
    assert r2.pooled_threshold == bars["r2"] and r2.pooled_sr == r0.pooled_sr
    assert (r2.bar_r1, r2.bar_r2, r2.pooled_days) == (r0.bar_r1, r0.bar_r2, days)
    # the same batch can pass the relaxed bar and fail R0 (judged by the pooled SR alone here)
    between = replace(r0, s3_sr=0.01, cross_sr=0.01, pooled_sr=(bars["r2"] + bars["r0"]) / 2)
    assert classify(between, min_exposure=0.0) == "below_bar"
    assert classify(replace(between, pooled_threshold=bars["r2"]), min_exposure=0.0) == "candidate"


def test_first_pull_all_is_part_of_the_identity_only_when_set() -> None:
    assert "first_pull_all" not in CampaignConfig().identity()  # c1 and c2 must still resume unchanged
    assert CampaignConfig(space_version=5, first_pull_all=True).identity()["first_pull_all"] is True


def test_a_fixed_n_above_the_cumulative_n_makes_the_rule_stricter_than_r0() -> None:
    """Review of T1-1: R1 / R2 relax the bar only while the cumulative N (judged S3 + 2) exceeds 110 / 50; below
    that they are stricter (the cross step logs `campaign.stage1_rule_stricter_than_r0`). The harness and c3 start
    from the c1 + c2 count (N 441), where both relax."""
    small = stage1_bars([], {"w1": 20, "w2": 20}, 454)  # N = 42
    assert small["r1"] > small["r0"] and small["r2"] > small["r0"]
    middle = stage1_bars([], {"w1": 40, "w2": 40}, 454)  # N = 82
    assert middle["r2"] < middle["r0"] < middle["r1"]
