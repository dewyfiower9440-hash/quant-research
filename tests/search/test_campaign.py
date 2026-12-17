"""v2.2 B7 (D8): the autonomous campaign's pure core: cells, failure causes, transition rules, state and resume."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from quant_research.search.bandit import BanditPrior, FamilyBandit
from quant_research.search.campaign import (
    BatchSummary,
    CampaignState,
    Cell,
    below_bar_reason,
    classify,
    negative_report,
    next_round,
    preregistered_groups,
    relabel,
    summary_from_json,
    transitions,
)

MIN_EXPOSURE = 0.05


BASE = BatchSummary(
    s1_scored=30,
    s1_finite=20,
    s2_done=5,
    s2_exposed=3,
    best_sr_net=0.08,
    best_total_return=0.10,
    best_cost_fraction=0.02,
    best_gross_exposure=0.6,
    s3_sr=0.05,
    data_missing=(),
    cross_sr=0.04,  # ADR-049 decision 3: the same spec on the other window's confirmation split
    pooled_sr=0.045,
    pooled_threshold=0.03,
)


def _summary(**changes: object) -> BatchSummary:
    return replace(BASE, **changes)


def test_a_cell_key_round_trips_and_names_its_v2_space() -> None:
    cell = Cell("momentum", "4h", 100, "w1")
    assert cell.key == "momentum@4h|top100|w1" and cell.space == "momentum@4h"
    assert Cell.parse(cell.key) == cell
    with pytest.raises(ValueError, match="cell"):
        Cell.parse("momentum|top100")
    with pytest.raises(ValueError, match="timeframe"):
        Cell("momentum", "5m", 100, "w1")


CAUSE_TABLE: list[tuple[dict[str, object], str]] = [
    ({}, "candidate"),
    ({"data_missing": ("binance.um.bulk.funding",)}, "data_missing"),
    ({"s1_finite": 0}, "no_signal"),
    ({"s2_done": 0, "best_sr_net": None, "s3_sr": None}, "no_signal"),
    ({"s2_exposed": 0, "best_sr_net": None}, "sparse"),
    ({"error": "ValueError: boom"}, "error"),
    ({"s3_threshold": 0.08}, "candidate"),  # ADR-049: the own-window bar is reported, the pooled bar decides
    ({"pooled_threshold": 0.05}, "below_bar"),  # pooled SR 0.045 below the best-of-N null of both splits
    ({"pooled_threshold": 0.045}, "below_bar"),  # the bar itself is not passed (strictly above)
    ({"cross_sr": -0.01}, "below_bar"),  # signs disagree between the two windows
    ({"cross_sr": 0.0}, "below_bar"),
    ({"cross_sr": None, "pooled_sr": None}, "below_bar"),  # the cross run did not happen
    ({"s3_sr": 0.0}, "unstable"),
    ({"best_sr_net": -0.02, "best_total_return": -0.01, "best_cost_fraction": 0.05}, "cost_dominated"),
    ({"best_sr_net": -0.02, "best_total_return": -0.06, "best_cost_fraction": 0.05}, "no_signal"),
    ({"s3_sr": -0.01}, "unstable"),
    ({"s3_sr": None}, "unstable"),
]


@pytest.mark.parametrize(("changes", "cause"), CAUSE_TABLE)
def test_every_batch_is_given_exactly_one_cause(changes: dict[str, object], cause: str) -> None:
    assert classify(_summary(**changes), min_exposure=MIN_EXPOSURE) == cause


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"cross_sr": None, "pooled_sr": None}, "no_cross"),
        ({"cross_sr": -0.01}, "sign_mismatch"),
        ({"pooled_threshold": 0.05}, "pooled_below"),
        ({}, None),  # a candidate is not below the bar
        ({"s3_sr": -0.01}, None),  # unstable: the own confirmation split already failed
    ],
)
def test_below_bar_names_why_the_combined_confirmation_failed(changes: dict[str, object], reason: str | None) -> None:
    """ADR-050: a positive confirmation SR that is not a candidate used to be `unstable` like a negative one."""
    assert below_bar_reason(_summary(**changes)) == reason


def test_a_summary_round_trips_through_its_json_and_old_files_still_load() -> None:
    state = CampaignState.new("j", [Cell("trend", "4h", 100, "w2")])
    state.record(Cell("trend", "4h", 100, "w2"), "candidate", BASE, reward=0.1)
    stored = json.loads(json.dumps(state.history[0]["summary"]))
    assert summary_from_json(stored) == BASE
    for field in ("cross_sr", "pooled_sr", "pooled_threshold", "cross_trial_id"):  # a c1 file from before ADR-049
        del stored[field]
    old = summary_from_json(stored)
    assert old.cross_sr is None and old.pooled_threshold == 0.0 and old.s3_sr == BASE.s3_sr
    with pytest.raises(ValueError, match="s1_scored"):
        summary_from_json({"s2_done": 1})


def test_relabelling_a_history_keeps_every_batch_and_counts_the_judged_s3() -> None:
    """ADR-050 / v2.3 section 2.2: c1 had 78 S3 verdicts and 59 `unstable` batches: S3 also ran under earlier causes."""
    cell = Cell("trend", "4h", 100, "w2")
    state = CampaignState.new("r", [cell], max_pulls=9)
    old_rule = replace(BASE, cross_sr=None, pooled_sr=None, pooled_threshold=0.0)  # before the cross step existed
    state.record(cell, "unstable", old_rule, reward=0.0)  # S3 > 0, under the old single-window bar
    state.record(cell, "unstable", replace(old_rule, s3_sr=-0.02), reward=0.0)
    state.record(cell, "no_signal", replace(old_rule, best_sr_net=-0.01, best_total_return=-0.05), reward=0.0)
    state.record(cell, "sparse", replace(old_rule, s2_exposed=0, best_sr_net=None, s3_sr=None), reward=0.0)
    table = relabel(state.history, min_exposure=MIN_EXPOSURE)
    assert [(r.old, r.new, r.s3_judged) for r in table] == [
        ("unstable", "below_bar", True),
        ("unstable", "unstable", True),
        ("no_signal", "no_signal", True),  # the confirmation ran although selection was not positive
        ("sparse", "sparse", False),
    ]
    assert table[0].reason == "no_cross" and table[0].cell == cell.key and table[0].s3_sr == BASE.s3_sr
    assert len(table) == len(state.history)


def test_transitions_turn_a_cause_into_the_next_experiment() -> None:
    cell = Cell("trend", "1h", 30, "w2")
    assert transitions(cell, "cost_dominated") == [Cell("trend", "4h", 30, "w2")]  # slower bars, fewer trades
    assert transitions(Cell("trend", "1d", 30, "w2"), "cost_dominated") == []  # nothing slower
    assert transitions(cell, "sparse") == [Cell("trend", "1h", 100, "w2")]  # a wider universe
    assert transitions(cell, "unstable") == [Cell("trend", "1h", 30, "w1")]  # the other research window
    # ADR-050 is a relabel: a positive own S3 that misses the combined bar still asks for the other window
    assert transitions(cell, "below_bar") == [Cell("trend", "1h", 30, "w1")]
    assert transitions(cell, "infeasible") == []
    assert transitions(cell, "no_signal") == [] and transitions(cell, "data_missing") == []
    assert transitions(cell, "candidate") == []


def test_the_state_runs_queued_transitions_first_then_the_bandit_and_retires_cells() -> None:
    cells = [Cell("trend", "1h", 30, "w2"), Cell("momentum", "1h", 30, "w2")]
    state = CampaignState.new("run", cells, max_pulls=2)
    bandit = FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0))
    first = state.next_cell(bandit, seed=1, seq=0)
    assert first in cells
    state.record(first, "cost_dominated", _summary(best_sr_net=-0.1), reward=0.0)
    slower = Cell(first.family, "4h", 30, "w2")
    assert state.next_cell(bandit, seed=1, seq=1) == slower  # the transition target goes first
    state.record(slower, "no_signal", _summary(s1_finite=0), reward=0.0)
    state.record(slower, "no_signal", _summary(s1_finite=0), reward=0.0)
    assert slower.key in state.retired  # two pulls (max_pulls) -> retired
    state.record(first, "data_missing", _summary(data_missing=("binance.um.bulk.funding",)), reward=0.0)
    assert "binance.um.bulk.funding" in state.data_requests
    assert first.key in state.retired  # data missing: the same cell would fail the same way again


def test_a_candidate_cell_is_retired_after_its_submission_and_listed() -> None:
    cell = Cell("low_vol", "1d", 100, "w1")
    state = CampaignState.new("run", [cell], max_pulls=5)
    state.record(cell, "candidate", _summary(), reward=0.3)
    assert state.candidates == [cell.key] and cell.key in state.retired
    bandit = FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0))
    assert state.next_cell(bandit, seed=1, seq=0) is None  # nothing left: the campaign ends, it does not loop


def test_the_state_survives_a_restart_and_makes_the_same_next_decision() -> None:
    cells = [Cell(f, "1h", 30, "w2") for f in ("trend", "momentum", "low_vol")]
    state = CampaignState.new("run", cells, max_pulls=3)
    bandit = FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0))
    c0 = state.next_cell(bandit, seed=7, seq=0)
    assert c0 is not None
    state.record(c0, "sparse", _summary(s2_exposed=0, best_sr_net=None), reward=0.0)
    bandit.update(c0.key, 0.0)
    restored = CampaignState.from_json(json.loads(json.dumps(state.to_json())))
    rebandit = FamilyBandit.restore(
        tuple(c.key for c in restored.all_cells()),
        BanditPrior(min_pulls=0.0),
        json.loads(json.dumps(bandit.snapshot())),
    )
    assert restored.next_cell(rebandit, seed=7, seq=1) == state.next_cell(bandit, seed=7, seq=1)
    assert restored.history == state.history and restored.queue == state.queue


def test_an_exhausted_campaign_reports_a_negative_result_and_the_next_data_tiers() -> None:
    cells = [Cell("trend", "1h", 30, "w2"), Cell("funding_carry", "1h", 30, "w2")]
    state = CampaignState.new("run", cells, max_pulls=1)
    state.record(cells[0], "no_signal", _summary(s1_finite=0), reward=0.0)
    state.record(cells[1], "data_missing", _summary(data_missing=("binance.um.bulk.funding",)), reward=0.0)
    report = negative_report(state)
    assert report["candidates"] == [] and report["batches"] == 2
    assert report["causes"] == {"no_signal": 1, "data_missing": 1}
    tiers = report["next_data"]
    assert isinstance(tiers, list) and tiers[0] == "binance.um.bulk.funding"  # what the cells asked for first


def test_every_cell_a_record_can_add_is_a_bandit_arm_including_mixed_transition_paths() -> None:
    """B7 review 1: the closure was built per cause, so sparse -> unstable (4h top30 w2 -> 4h top100 w2 -> 4h top100
    w1) was not an arm and `bandit.update` raised KeyError mid-campaign."""
    state = CampaignState.new("run", [Cell("trend", "4h", 30, "w2")], max_pulls=9)
    arms = {c.key for c in state.all_cells()}
    for cell in list(state.all_cells()):
        for cause in ("cost_dominated", "sparse", "unstable"):
            assert {t.key for t in transitions(cell, cause)} <= arms
    assert "trend@4h|top100|w1" in arms and "trend@1d|top100|w1" in arms
    bandit = FamilyBandit(tuple(arms), BanditPrior(min_pulls=0.0))
    state.record(Cell("trend", "4h", 30, "w2"), "sparse", _summary(s2_exposed=0, best_sr_net=None), reward=0.0)
    wider = state.next_cell(bandit, seed=1, seq=1)
    assert wider == Cell("trend", "4h", 100, "w2") and wider is not None
    state.record(wider, "unstable", _summary(s3_sr=-0.1), reward=0.0)
    other = state.next_cell(bandit, seed=1, seq=2)
    assert other == Cell("trend", "4h", 100, "w1") and other is not None
    bandit.update(other.key, 0.0)  # no KeyError


FUNDING = "binance.um.bulk.funding"
METRICS = "binance.um.bulk.metrics_5m"


def _retire_all(state: CampaignState, cells: list[Cell]) -> None:
    for c in cells:
        for _ in range(state.max_pulls):
            if c.key in state.retired:
                break
            state.record(c, "no_signal", _summary(s1_finite=0), reward=0.0)


def test_the_preregistered_grid_comes_in_groups_w2_then_w1_then_1h_then_top30() -> None:
    groups = preregistered_groups(("trend", "funding_carry"))
    assert [len(g) for g in groups] == [4, 4, 4, 12]
    assert {c.key for c in groups[0]} == {
        f"{f}@{tf}|top100|w2" for f in ("trend", "funding_carry") for tf in ("4h", "1d")
    }
    assert {c.window for c in groups[1]} == {"w1"} and {c.timeframe for c in groups[1]} == {"4h", "1d"}
    assert {c.timeframe for c in groups[2]} == {"1h"} and {c.top_m for c in groups[2]} == {100}
    assert {c.top_m for c in groups[3]} == {30} and {c.window for c in groups[3]} == {"w1", "w2"}


def test_a_round_reopens_only_the_cells_whose_missing_data_arrived_and_renews_their_pulls() -> None:
    groups = preregistered_groups(("trend", "funding_carry"))
    state = CampaignState.new("run", groups[0], max_pulls=2)
    funding_cell = Cell("funding_carry", "4h", 100, "w2")
    state.record(funding_cell, "data_missing", _summary(data_missing=(FUNDING,)), reward=0.0)
    _retire_all(state, [c for c in groups[0] if c != funding_cell])
    plan = next_round(state, {"w2": {FUNDING: "v1"}}, groups)
    assert plan.reopened == (funding_cell.key,)  # the others retired by pulls: never reopened
    state.start_round(plan, {"w2": {FUNDING: "v1"}})
    assert state.round == 2 and funding_cell.key in state.eligible()
    state.record(funding_cell, "no_signal", _summary(s1_finite=0), reward=0.0)
    assert funding_cell.key not in state.retired  # a reopened cell gets max_pulls new batches
    state.record(funding_cell, "no_signal", _summary(s1_finite=0), reward=0.0)
    assert funding_cell.key in state.retired


def test_a_round_does_not_reopen_a_cell_for_data_of_another_window_or_the_same_version() -> None:
    groups = preregistered_groups(("funding_carry",))
    cell = Cell("funding_carry", "4h", 100, "w2")
    state = CampaignState.new("run", [cell], max_pulls=2)
    state.record(cell, "data_missing", _summary(data_missing=(FUNDING,)), reward=0.0)
    assert cell.key not in next_round(state, {"w1": {FUNDING: "v1"}}, groups).reopened  # w1 rows only
    plan = next_round(state, {"w2": {FUNDING: "v1"}}, groups)
    state.start_round(plan, {"w2": {FUNDING: "v1"}})
    state.record(cell, "data_missing", _summary(data_missing=(FUNDING,)), reward=0.0)  # still no rows in the panel
    assert cell.key not in next_round(state, {"w2": {FUNDING: "v1"}}, groups).reopened  # same data, same failure
    assert cell.key in next_round(state, {"w2": {FUNDING: "v2"}}, groups).reopened  # a new data version


def test_a_round_adds_the_next_grid_group_once_and_skips_cells_already_in_the_campaign() -> None:
    groups = preregistered_groups(("trend",))
    state = CampaignState.new("run", groups[0], max_pulls=1)
    state.record(Cell("trend", "4h", 100, "w2"), "unstable", _summary(s3_sr=-0.1), reward=0.0)  # queues w1 4h
    _retire_all(state, groups[0])
    plan = next_round(state, {}, groups)
    assert set(plan.added) == {"trend@1d|top100|w1"}  # trend@4h|top100|w1 came in by the transition
    state.start_round(plan, {})
    assert state.cells.count("trend@1d|top100|w1") == 1 and state.round == 2
    _retire_all(state, [Cell.parse(k) for k in state.cells])
    nxt = next_round(state, {}, groups)
    assert {Cell.parse(k).timeframe for k in nxt.added} == {"1h"}  # group 3, not group 4


def test_a_round_with_nothing_to_open_waits_for_the_outstanding_data() -> None:
    groups = preregistered_groups(("trend", "oi_like"))
    state = CampaignState.new("run", [c for g in groups for c in g], max_pulls=1)
    for key in list(state.cells):
        cell = Cell.parse(key)
        if cell.family == "oi_like":
            state.record(cell, "data_missing", _summary(data_missing=(METRICS,)), reward=0.0)
        else:
            state.record(cell, "no_signal", _summary(s1_finite=0), reward=0.0)
    plan = next_round(state, {"w1": {FUNDING: "v1"}, "w2": {FUNDING: "v1"}}, groups)
    assert plan.empty and plan.waiting == (METRICS,)


def test_cells_a_round_adds_become_bandit_arms_so_the_next_pick_works() -> None:
    """Review (step 2) 1: no transition reaches 1h or top30, so a G3 round left the bandit without arms for its cells
    and `next_cell` raised 'no eligible family' in the same process."""
    groups = preregistered_groups(("trend",))
    state = CampaignState.new("run", groups[0], max_pulls=1)
    bandit = FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0))
    for _ in range(3):  # G2, then G3, then G4
        _retire_all(state, [Cell.parse(k) for k in state.cells])
        plan = next_round(state, {}, groups)
        assert plan.added
        state.start_round(plan, {})
        bandit.add_arms(c.key for c in state.all_cells())
        pick = state.next_cell(bandit, seed=3, seq=len(state.history))
        assert pick is not None and pick.key in plan.added
        bandit.update(pick.key, 0.0)  # no KeyError


def test_a_cell_is_not_reopened_by_alternating_reports_over_unchanged_data() -> None:
    """Review (step 2) 2: only the last report's versions were kept, so {A} / {B} reports reopened it forever."""
    groups = preregistered_groups(("funding_carry",))
    cell = Cell("funding_carry", "4h", 100, "w2")
    avail = {"w2": {FUNDING: "v1", METRICS: "v1"}}
    state = CampaignState.new("run", [cell], max_pulls=1)
    reopened = 0
    for needs in ((FUNDING,), (METRICS,), (FUNDING,), (METRICS,)):
        state.record(cell, "data_missing", _summary(data_missing=needs), reward=0.0)
        plan = next_round(state, avail, groups)
        if cell.key in plan.reopened:
            reopened += 1
            state.start_round(plan, avail)
    assert reopened == 2  # once per dataset version, then never again on the same data


def test_a_state_after_a_round_round_trips_through_json() -> None:
    groups = preregistered_groups(("funding_carry",))
    cell = Cell("funding_carry", "4h", 100, "w2")
    state = CampaignState.new("run", [cell], max_pulls=1)
    state.record(cell, "data_missing", _summary(data_missing=(FUNDING,)), reward=0.0)
    state.start_round(next_round(state, {"w2": {FUNDING: "v1"}}, groups), {"w2": {FUNDING: "v1"}})
    assert state.pull_base and state.data_versions
    again = CampaignState.from_json(json.loads(json.dumps(state.to_json())))
    assert again.to_json() == state.to_json() and again.data_versions == {cell.key: {FUNDING: "v1"}}


def test_a_state_saved_before_rounds_existed_restores_as_round_one() -> None:
    cell = Cell("trend", "4h", 100, "w2")
    state = CampaignState.new("run", [cell], max_pulls=3)
    state.record(cell, "no_signal", _summary(s1_finite=0), reward=0.0)
    raw = state.to_json()
    for key in ("round", "pull_base", "data_versions"):
        raw.pop(key)
    restored = CampaignState.from_json(json.loads(json.dumps(raw)))
    assert restored.round == 1 and restored.pull_base == {} and restored.pulls == {cell.key: 1}
    again = CampaignState.from_json(json.loads(json.dumps(state.to_json())))
    assert again.to_json() == state.to_json()


def test_an_error_retires_the_cell_and_records_the_message() -> None:
    cell = Cell("trend", "1h", 30, "w2")
    state = CampaignState.new("run", [cell], max_pulls=3)
    state.record(cell, "error", _summary(error="ValueError: selection too short"), reward=0.0)
    assert cell.key in state.retired
    summary = state.history[-1]["summary"]
    assert isinstance(summary, dict) and summary["error"] == "ValueError: selection too short"


def test_a_cell_closed_while_its_tier_downloads_reopens_when_the_tier_is_done() -> None:
    """v2.3 step 11 review 4: hidden coverage -> the cell waits; once the tier is done the same catalog version is
    new to the cell (it was never opened with it), so it reopens with a fresh pull budget."""
    from quant_research.bulk.tiers import visible_coverage

    cell = Cell("taker_like", "4h", 100, "w2")
    state = CampaignState.new("run", [cell], max_pulls=3)
    state.record(cell, "no_signal", _summary(s1_finite=0), reward=0.0)  # the pull spent on partial data
    state.record(cell, "data_missing", _summary(data_missing=(METRICS,)), reward=0.0)  # tier unready: column absent
    found = {"w2": {METRICS: "905:1"}}
    hidden = next_round(state, visible_coverage(found, frozenset({METRICS})), [[cell]])
    assert hidden.reopened == () and hidden.waiting == (METRICS,)
    plan = next_round(state, visible_coverage(found, frozenset()), [[cell]])
    assert plan.reopened == (cell.key,)
    state.start_round(plan, visible_coverage(found, frozenset()))
    assert state.pull_base[cell.key] == 2 and cell.key in state.eligible()  # three new pulls on the full data


def test_first_pull_all_gives_every_cell_one_batch_before_any_second_one() -> None:
    """v2.5 N06: c2 pulled 11 of 26 cells. A discounted `min_pulls` does not fix it (every update discounts the
    pulls below 1 again), so the rule counts the undiscounted pulls of the round."""
    cells = [Cell(f, "1d", 100, "w2") for f in ("trend", "momentum", "low_vol", "mean_reversion")]
    state = CampaignState.new("run", cells, max_pulls=3)
    bandit = FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0))
    favourite = cells[0].key
    for _ in range(20):  # the bandit has learnt to prefer one cell
        bandit.update(favourite, 1.0)
    picked: list[str] = []
    for seq in range(len(cells)):
        cell = state.next_cell(bandit, seed=3, seq=seq, first_pull_all=True)
        assert cell is not None
        picked.append(cell.key)
        state.record(cell, "sparse", _summary(s2_exposed=0, best_sr_net=None), reward=0.0)
    assert sorted(picked) == sorted(c.key for c in cells)  # each once, the favourite included
    plain = CampaignState.new("run", cells, max_pulls=3)
    first = plain.next_cell(bandit, seed=3, seq=0)
    plain.record(first or cells[0], "sparse", _summary(s2_exposed=0, best_sr_net=None), reward=0.0)
    again = [plain.next_cell(bandit, seed=3, seq=s) for s in range(1, 6)]
    assert any(c is not None and c.key == favourite for c in again)  # without the rule the bandit may repeat


# P1a item E (2026-12-17): the below_bar sub-reason and the structural no_cross are recorded beside the cause;
# no cause code is added and no cause changes

SUMMARY_KEYS = (
    "s1_scored",
    "s1_finite",
    "s2_done",
    "s2_exposed",
    "best_sr_net",
    "best_total_return",
    "best_cost_fraction",
    "best_gross_exposure",
    "s3_sr",
    "data_missing",
    "s3_threshold",
    "s3_trial_id",
    "error",
    "cross_sr",
    "pooled_sr",
    "pooled_threshold",
    "cross_trial_id",
    "infeasible",
    "best_funding_fraction",
)
NO_CROSS = replace(BASE, cross_sr=None, pooled_sr=None)


def test_a_below_bar_batch_records_its_sub_reason_in_the_history() -> None:
    cell = Cell("trend", "4h", 100, "w2")
    state = CampaignState.new("e", [cell], max_pulls=9)
    state.record(cell, "below_bar", NO_CROSS, reward=0.0)
    state.record(cell, "below_bar", _summary(cross_sr=-0.01), reward=0.0)
    state.record(cell, "below_bar", _summary(pooled_threshold=0.05), reward=0.0)
    state.record(cell, "unstable", _summary(s3_sr=-0.01), reward=0.0)
    state.record(cell, "candidate", BASE, reward=0.1)
    assert [h.get("below_bar_reason") for h in state.history] == [
        "no_cross",
        "sign_mismatch",
        "pooled_below",
        None,
        None,
    ]
    assert all("below_bar_reason" not in h for h in state.history[3:])  # only a below_bar entry has the key
    assert [h["cause"] for h in state.history] == ["below_bar"] * 3 + ["unstable", "candidate"]
    restored = CampaignState.from_json(json.loads(json.dumps(state.to_json())))
    assert restored.history == state.history


def test_old_histories_without_the_key_still_report_sub_reasons() -> None:
    """c1 / c2 / c3 were saved before the key existed: the sub-reason is computed from the stored summary."""
    from quant_research.search.campaign import recorded_reason

    cell = Cell("trend", "4h", 100, "w2")
    state = CampaignState.new("e", [cell], max_pulls=9)
    state.record(cell, "below_bar", NO_CROSS, reward=0.0)
    state.record(cell, "below_bar", replace(NO_CROSS, cross_missing=("binance.um.bulk.funding",)), reward=0.0)
    state.record(cell, "below_bar", _summary(cross_sr=-0.01), reward=0.0)
    state.record(cell, "no_signal", _summary(s1_finite=0), reward=0.0)
    new = negative_report(state)
    for h in state.history:
        h.pop("below_bar_reason", None)
    assert all("below_bar_reason" not in h for h in state.history)
    old = negative_report(state)
    assert old["below_bar_reasons"] == new["below_bar_reasons"] == {"no_cross": 2, "sign_mismatch": 1}
    assert old["no_cross_structural"] == new["no_cross_structural"] == 1
    assert old["causes"] == new["causes"] == {"below_bar": 3, "no_signal": 1}
    assert [recorded_reason(h) for h in state.history] == ["no_cross", "no_cross", "sign_mismatch", None]
    empty = negative_report(CampaignState.new("none", [cell]))
    assert empty["below_bar_reasons"] == {} and empty["no_cross_structural"] == 0


@pytest.mark.parametrize(("changes", "cause"), CAUSE_TABLE)
def test_the_cause_of_a_batch_is_unchanged_by_the_new_fields(changes: dict[str, object], cause: str) -> None:
    """The whole cause table of `test_every_batch_is_given_exactly_one_cause`, with and without `cross_missing`:
    the same cause, the same sub-reason, the same next experiment and retirement."""
    plain = _summary(**changes)
    marked = replace(plain, cross_missing=("binance.um.bulk.funding",))
    judged = classify(plain, min_exposure=MIN_EXPOSURE)
    assert classify(marked, min_exposure=MIN_EXPOSURE) == judged == cause
    assert below_bar_reason(marked) == below_bar_reason(plain)
    cell = Cell("trend", "1h", 30, "w2")
    a, b = CampaignState.new("a", [cell]), CampaignState.new("a", [cell])
    a.record(cell, judged, plain, reward=0.0)
    b.record(cell, judged, marked, reward=0.0)
    assert (a.queue, a.retired, a.candidates, a.pulls, a.cells) == (b.queue, b.retired, b.candidates, b.pulls, b.cells)
    assert a.history[0]["cause"] == b.history[0]["cause"] == cause
    assert a.history[0].get("below_bar_reason") == b.history[0].get("below_bar_reason")


def test_a_summary_with_cross_missing_round_trips_and_old_files_keep_their_shape() -> None:
    cell = Cell("trend", "4h", 100, "w2")
    marked = replace(NO_CROSS, cross_missing=("binance.um.bulk.funding", "binance.um.bulk.metrics_5m"))
    state = CampaignState.new("e", [cell], max_pulls=9)
    state.record(cell, "below_bar", NO_CROSS, reward=0.0)
    state.record(cell, "below_bar", marked, reward=0.0)
    old_shape, new_shape = (json.loads(json.dumps(h["summary"])) for h in state.history)
    assert tuple(old_shape) == SUMMARY_KEYS  # nothing is written while the field is empty
    assert tuple(new_shape) == (*SUMMARY_KEYS, "cross_missing")
    assert new_shape["cross_missing"] == ["binance.um.bulk.funding", "binance.um.bulk.metrics_5m"]
    assert summary_from_json(old_shape) == NO_CROSS and summary_from_json(old_shape).cross_missing == ()
    assert summary_from_json(new_shape) == marked
    with pytest.raises(ValueError, match="cross_missing"):
        summary_from_json(new_shape | {"cross_missing": "binance.um.bulk.funding"})
