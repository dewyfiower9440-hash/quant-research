"""ADR-079 (F1b) in the campaign runner: `CampaignConfig.selection_rule = "f1b"` on a 1d rule cell."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from typing import cast

import pytest
from search_fixtures import T0, D, funding_frame, premium_frame, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements, slice_panel
from quant_research.brain.failure_types import classify_batch
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.search.campaign import BatchSummary, CampaignState, Cell, classify, summary_from_json
from quant_research.search.campaign_runner import CampaignConfig, SelectionRule, pooled_n, run_batch
from quant_research.search.f1b import F1B_TOP, member_order
from quant_research.search.pipeline import point_from_json, split_for_reward
from quant_research.strategy.space import signal_grid, space_of

NAMES = [f"F{k}USDT" for k in range(4)]
DAYS = 290
CELL = Cell.parse("low_vol@1d|top100|w2")
OTHER = Cell.parse("low_vol@1d|top100|w1")


@pytest.fixture(scope="module")
def daily() -> tuple[Panel, Panel]:
    """A funded 4-symbol walk on daily decisions: 100 warm-up days, selection 120, confirmation 60."""
    klines = walk_klines(NAMES, DAYS, seed=11)
    funding = funding_frame(NAMES, DAYS)
    cfg = PanelConfig(D)
    frame = assemble(
        decision_grid(T0, T0 + (DAYS - 2) * D, cfg), NAMES, klines, cfg, premium=premium_frame(klines), funding=funding
    )
    full = Panel(frame, settlements(funding, None), [("lake/f1b.parquet", 1)], cfg)
    sel = slice_panel(full, T0 + 100 * D, T0 + 219 * D, warmup_ns=100 * D)
    conf = slice_panel(full, T0 + 220 * D, T0 + 280 * D, warmup_ns=100 * D)
    return sel, conf


def _config(rule: SelectionRule = "f1b") -> CampaignConfig:
    return CampaignConfig(seed=3, space_version=5, stage1_rule="r1", s3_random_rate=0.0, selection_rule=rule)


def test_selection_rule_default_is_the_funnel_and_stays_out_of_the_identity() -> None:
    assert CampaignConfig().selection_rule == "funnel"
    assert "selection_rule" not in CampaignConfig().identity()
    assert CampaignConfig(selection_rule="f1b", space_version=5).identity()["selection_rule"] == "f1b"


def test_f1b_refuses_the_residual_selection_and_unknown_rules() -> None:
    with pytest.raises(ValueError, match="selection_rule"):
        CampaignConfig(selection_rule="f1b", space_version=5, selection_sr="residual")
    with pytest.raises(ValueError, match="selection_rule"):
        CampaignConfig(selection_rule=cast(SelectionRule, "best"))


def test_an_f1b_batch_combines_the_cells_grid_and_adds_two_to_n(
    env: tuple[Catalog, TrialLedger],
    daily: tuple[Panel, Panel],
) -> None:
    catalog, ledger = env
    sel, conf = daily
    state = CampaignState.new("f1b-t", [CELL, OTHER])
    prior = {"w1": 220, "w2": 219, "precheck": 13}
    n0 = pooled_n(state.history, prior)
    cause, summary, reward = run_batch(
        state, CELL, ledger=ledger, catalog=catalog, panels=lambda _c: (sel, conf), config=_config(), prior_s3=prior
    )
    assert summary.f1b_members is not None and 1 <= summary.f1b_members <= F1B_TOP
    assert summary.s2_done == 24  # the whole low_vol 1d grid reached S2
    assert summary.s3_trial_id is not None  # precondition: the combination's S3 ran
    assert reward >= 0.0
    s3 = ledger.store.conn.execute(
        "select stage, metrics_json from trial where trial_id = ?", (summary.s3_trial_id,)
    ).fetchone()
    tags = cast(Mapping[str, object], json.loads(str(s3[1])))
    assert s3[0] == "S3" and tags["selection_rule"] == "f1b"
    assert len(cast(list[object], tags["members"])) == summary.f1b_members
    spec_json = ledger.store.conn.execute(
        "select e.spec_json from trial t join experiment e on e.experiment_key = t.experiment_key where t.trial_id = ?",
        (summary.s3_trial_id,),
    ).fetchone()
    spec = cast(Mapping[str, object], json.loads(str(spec_json[0])))
    assert spec["family"] == "low_vol"  # ADR-079 decision 3: the cell's family, not t5
    if summary.f1b_members > 1:
        assert len(cast(list[object], spec["components"])) == summary.f1b_members
    # no leakage: every grid S2 ran on the fit part of selection only (the reward 25 % is the bandit's)
    fit, _val = split_for_reward(sel, 0.25)
    s2 = ledger.store.conn.execute(
        "select trial_id, metrics_json from trial where stage = 'S2' and status = 'done' and fold not like '%:val'"
    ).fetchall()
    assert len(s2) == 24
    grid = signal_grid(space_of("low_vol@1d/v5"))
    rows: list[tuple[int, float, float]] = []
    by_index: dict[int, int] = {}
    for tid, raw in s2:
        m = cast(Mapping[str, object], json.loads(str(raw)))
        assert m["rows"] == fit.frame.height
        i = grid.index(point_from_json(cast(Mapping[str, object], m["point"])))
        rows.append((i, float(cast(float, m["sr_daily"])), float(cast(float, m.get("gross_exposure") or 0.0))))
        by_index[i] = int(tid)
    # the members are the exposed top 5 by S2 SR, in that order
    want = [by_index[i] for i in member_order(rows, min_exposure=0.05)]
    assert tags["s2_trial_ids"] == want
    state.record(CELL, cause, summary, reward=reward)
    judged = (summary.s3_sr is not None) + (summary.cross_sr is not None)
    assert pooled_n(state.history, prior) - n0 == judged <= 2  # S1 / S2 of the 24 points are not in N
    s3_rows = ledger.store.conn.execute("select count(*) from trial where stage = 'S3'").fetchone()[0]
    assert s3_rows == judged  # one own S3 and at most one cross S3
    # a second batch would repeat the first (fixed grid, same panels): the cell retires after one F1b batch
    assert CELL.key in state.retired


def test_an_f1b_batch_has_no_choice_count_under_the_candidates_rule(
    env: tuple[Catalog, TrialLedger],
    daily: tuple[Panel, Panel],
) -> None:
    """ADR-085 A3: `model_choice_n="candidates"` counts the ridge cell's compared points only. An F1b batch (24
    grid points at S2) keeps its N: the judged S3 runs."""
    catalog, ledger = env
    state = CampaignState.new("f1b-t", [CELL, OTHER])
    config = replace(_config(), model_choice_n="candidates")
    cause, summary, reward = run_batch(
        state, CELL, ledger=ledger, catalog=catalog, panels=lambda _c: daily, config=config, prior_s3={}
    )
    assert summary.f1b_members is not None and summary.s2_done == 24  # precondition: an F1b batch over the grid
    assert summary.choice_n == 0
    state.record(CELL, cause, summary, reward=reward)
    assert "choice_n" not in cast(Mapping[str, object], state.history[0]["summary"])
    assert pooled_n(state.history, {}) - 2 == (summary.s3_sr is not None) + (summary.cross_sr is not None)


def test_f1b_needs_the_v5_spaces() -> None:
    for version in (2, 3, 4):
        with pytest.raises(ValueError, match="space_version 5"):
            CampaignConfig(selection_rule="f1b", space_version=version)
    assert CampaignConfig(selection_rule="f1b", space_version=5).selection_rule == "f1b"


def test_a_cell_outside_1d_keeps_the_funnel_under_f1b(
    env: tuple[Catalog, TrialLedger],
) -> None:
    from search_fixtures import funded_pair

    catalog, ledger = env
    sel, conf = funded_pair()
    cell = Cell.parse("momentum@1h|top30|w2")
    state = CampaignState.new("f1b-h", [cell])
    _cause, summary, _r = run_batch(
        state,
        cell,
        ledger=ledger,
        catalog=catalog,
        panels=lambda _c: (sel, conf),
        config=replace(_config(), s1_count=8),
    )
    assert summary.f1b_members is None  # not an F1b batch


def test_a_diluted_combination_is_sparse_with_the_combo_diluted_finding() -> None:
    plain = BatchSummary(24, 24, 24, 20, 0.1, 0.1, 0.0, 0.5, 0.05, (), s3_trial_id=7)
    f1b = replace(plain, f1b_members=5, combo_off_share=0.62, diluted=True)
    assert classify(replace(f1b, diluted=False), min_exposure=0.05) != "sparse"
    assert classify(f1b, min_exposure=0.05) == "sparse"
    state = CampaignState.new("j", [CELL])
    state.record(CELL, "sparse", f1b, reward=0.0)
    state.record(CELL, "unstable", plain, reward=0.0)
    stored = [cast(Mapping[str, object], h["summary"]) for h in CampaignState.from_json(state.to_json()).history]
    assert summary_from_json(stored[0]) == f1b
    assert "f1b_members" not in stored[1] and summary_from_json(stored[1]) == plain  # funnel files keep their shape
    findings = classify_batch("sparse", stored[0], direction_share_min=0.5)
    assert findings[0].fine == "combo_diluted"
    assert findings[0].evidence["off_share"] == pytest.approx(0.62)
