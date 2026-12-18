"""ADR-085 A3 (powerplan P4a): the ridge cell's settings are the campaign's. `CampaignConfig.ridge_alphas` (the
alphas whose points compete), `model_terms` (the feature subset) and `model_choice_n` ("candidates": a ridge batch
in which two or more points were compared at S2 adds that number to N, for its own bar and for every later one).
The defaults are every campaign before: the three alphas, the 13 terms, N from the judged S3 runs only."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Literal, cast

import pytest
from search_fixtures import T0, D, planted_full

from quant_research.backtest.panel import Panel, slice_panel
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.search.bandit import BanditPrior, FamilyBandit
from quant_research.search.campaign import BatchSummary, CampaignState, CauseCode, Cell, classify, summary_from_json
from quant_research.search.campaign_runner import (
    CampaignConfig,
    CampaignOutcome,
    CrossSpan,
    SelectionSR,
    guarded_cross,
    judged_s3_counts,
    pooled_n,
    pooled_null_threshold,
    run_batch,
    run_campaign,
    s3_null_threshold,
    stage1_bars,
)
from quant_research.search.model_cells import RIDGE_ALPHAS, model_points, ridge_points, term_names, training_rows
from quant_research.search.multiplicity import expected_max_sr
from quant_research.search.pipeline import split_for_reward
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.space import MODEL_SPACES, build_point
from quant_research.strategy.templates import AUX_TERMS, CONSTITUENTS

RIDGE_1H = MODEL_SPACES["ridge@1h/v3"]
RIDGE = Cell("ridge", "1h", 30, "w2")
COMBO = Cell("combo", "1h", 30, "w2")
PRIOR = {"w1": 220, "w2": 219}
N0 = 441  # the pooled N of the first batch under PRIOR: 220 + 219 and its own two
# computed on HEAD 6261fb1, before any A3 change (read-only): the default ridge points of the planted fit part,
# alpha 1 / 10 / 100, as `model_points` gives them (the registered embargo) and at an embargo of 24 bars
DEFAULT_HASHES = (
    "2c1316a84d512e88913d87f509790776a4ef790026fc234c75921a26225f0848",
    "f65a041508fe147e314ee7665e3ae62a6f9aacc6b6c65348dd092ac61f1fdf02",
    "f59986a3712da5f4ad5e858854e0d1bb1388bfc2babf67c5dc472ba6e04b56b8",
)
EMBARGO_24_HASHES = (
    "e9e1a6fc1adf3342beead787700e6352a62492c5e67fa41e89e6dc6445d25a2e",
    "8cfd2b820e76cb407c09ac0d325607157a9be750d4552e9dfa2fd2695501d512",
    "312370712fdde1320fef1bb4f835df2eddbf344c68cd573f80e17dfa3480ad54",
)
DEFAULT_IDENTITY: dict[str, object] = {
    "min_exposure": 0.05,
    "promote_rate": 0.05,
    "s1_count": 60,
    "s3_random_rate": 0.05,
    "s3_top": 1,
    "seed": 0,
    "top_k": 5,
}
ChoiceRule = Literal["s3", "candidates"]


@pytest.fixture(scope="module")
def planted() -> tuple[Panel, Panel]:
    """(selection, confirmation) of the 60-day planted walk, as the ridge cell's campaign test reads it."""
    full = planted_full(60)
    return (
        slice_panel(full, T0 + 16 * D, T0 + 45 * D, warmup_ns=16 * D),
        slice_panel(full, T0 + 45 * D, T0 + 59 * D, warmup_ns=16 * D),
    )


@pytest.fixture(scope="module")
def fit_part(planted: tuple[Panel, Panel]) -> Panel:
    return split_for_reward(planted[0], 0.25)[0]


def _config(
    *,
    ridge_alphas: tuple[float, ...] = RIDGE_ALPHAS,
    model_choice_n: ChoiceRule = "s3",
    model_terms: tuple[str, ...] | None = None,
    min_exposure: float = 0.0,
    selection_sr: SelectionSR = "raw",
    cross_span: CrossSpan = "confirmation",
    n_cap: int | None = None,
) -> CampaignConfig:
    return CampaignConfig(
        seed=2,
        s1_count=60,
        top_k=5,
        space_version=3,
        min_exposure=min_exposure,
        selection_sr=selection_sr,
        cross_span=cross_span,
        n_cap=n_cap,
        ridge_alphas=ridge_alphas,
        model_choice_n=model_choice_n,
        model_terms=model_terms,
    )


def _batch(
    env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel], config: CampaignConfig, cell: Cell = RIDGE
) -> tuple[CampaignState, CauseCode, BatchSummary]:
    catalog, ledger = env
    state = CampaignState.new("rg", [cell], max_pulls=1)
    cause, summary, reward = run_batch(
        state, cell, ledger=ledger, catalog=catalog, panels=lambda _c: planted, config=config, prior_s3=PRIOR
    )
    state.record(cell, cause, summary, reward=reward)
    return state, cause, summary


def _s0_hashes(ledger: TrialLedger) -> list[str]:
    rows = ledger.store.conn.execute("select spec_hash from trial where stage = 'S0' order by trial_id").fetchall()
    return [str(r[0]) for r in rows]


def _stored(state: CampaignState) -> Mapping[str, object]:
    return cast(Mapping[str, object], state.history[-1]["summary"])


# ---- the defaults are every campaign before


def test_ridge_alphas_default_keeps_the_identity_and_the_three_points(
    env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel], fit_part: Panel
) -> None:
    config = CampaignConfig()
    assert config.ridge_alphas == RIDGE_ALPHAS == (1.0, 10.0, 100.0)
    assert (config.model_choice_n, config.model_terms) == ("s3", None)
    assert config.identity() == DEFAULT_IDENTITY
    # the None-terms pin: the same specs as before the settings existed
    points, record = model_points(RIDGE_1H, fit_part)
    assert tuple(spec_hash(build_point(RIDGE_1H, p)) for p in points) == DEFAULT_HASHES
    assert set(record) == {"rows", "embargo_bars", "alphas"}  # the batch record keeps its shape
    assert list(cast(Mapping[str, object], record["alphas"])) == ["1", "10", "100"]
    wide, _ = ridge_points(RIDGE_1H, fit_part, horizon_bars=24, embargo_bars=24)
    assert tuple(spec_hash(build_point(RIDGE_1H, p)) for p in wide) == EMBARGO_24_HASHES
    # and the campaign's ridge batch draws exactly those three
    _state, _cause, summary = _batch(env, planted, _config())
    assert tuple(_s0_hashes(env[1])) == DEFAULT_HASHES and summary.s2_done == 3


def test_the_s3_rule_counts_as_before(env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel]) -> None:
    """The default rule: three compared points, N + 2 (the two judged S3 runs), no `choice_n` in the saved file.
    The numbers are those of the batch on HEAD 6261fb1."""
    state, cause, summary = _batch(env, planted, _config())
    assert summary.s2_done == 3 and summary.cross_trial_id is not None  # precondition: compared and crossed
    assert summary.choice_n == 0 and "choice_n" not in _stored(state)
    assert (summary.pooled_days, summary.pooled_threshold) == (28, expected_max_sr(N0, 1.0 / 28))
    assert summary.pooled_threshold == 0.5697017363334664 and summary.s3_threshold == 0.7756189170710852
    # the SRs are pinned to 1e-12: the pooled SR's last digits differ between platforms (Windows / Linux CI)
    assert cause == "below_bar"
    assert (summary.s3_sr, summary.pooled_sr) == pytest.approx((0.2994642290330314, 0.3051688221737268), rel=1e-12)
    assert pooled_n(state.history, PRIOR) == N0 + 2
    assert summary_from_json(_stored(state)) == summary


# ---- the alphas


def test_a_single_alpha_runs_one_point_and_adds_nothing_to_n(
    env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel]
) -> None:
    """One registered alpha is one test: nothing was chosen, so the candidates rule adds nothing."""
    state, _cause, summary = _batch(env, planted, _config(ridge_alphas=(10.0,), model_choice_n="candidates"))
    assert _s0_hashes(env[1]) == [DEFAULT_HASHES[1]]  # the alpha-10 point of the default three, nothing else
    assert (summary.s1_scored, summary.s2_done) == (1, 1)
    assert summary.s3_trial_id is not None and summary.cross_trial_id is not None  # precondition: both S3 judged
    assert summary.choice_n == 0 and "choice_n" not in _stored(state)
    assert summary.pooled_threshold == expected_max_sr(N0, 1.0 / cast(int, summary.pooled_days))
    assert pooled_n(state.history, PRIOR) == N0 + 2


def test_the_alphas_are_validated() -> None:
    for bad in ((), (0.0,), (-1.0, 1.0), (float("inf"),), (float("nan"),), (1.0, 1.0), (1.0, 10.0, 1.0)):
        with pytest.raises(ValueError, match="ridge_alphas"):
            CampaignConfig(ridge_alphas=bad)
    assert CampaignConfig(ridge_alphas=(3.0, 30.0)).ridge_alphas == (3.0, 30.0)
    # two alphas that print alike would share one key in the batch record (`model_cells`: f"{alpha:g}")
    for alike in ((1.0, 1.0000001), (100.0, 100.00001, 10.0)):
        with pytest.raises(ValueError, match="ridge_alphas"):
            CampaignConfig(ridge_alphas=alike)
    for not_numbers in (("a",), (1.0, None), (1.0, "ten"), (True, 2.0), "1,10"):
        with pytest.raises(ValueError, match="ridge_alphas"):
            CampaignConfig(ridge_alphas=cast(tuple[float, ...], not_numbers))
    # a list or integers (a JSON identity read back, a caller's literal) become the tuple of floats
    listed = CampaignConfig(ridge_alphas=cast(tuple[float, ...], [3, 30.0]))
    assert listed.ridge_alphas == (3.0, 30.0) and isinstance(listed.ridge_alphas, tuple)
    assert all(isinstance(a, float) for a in listed.ridge_alphas)
    assert listed == CampaignConfig(ridge_alphas=(3.0, 30.0)) and listed.identity()["ridge_alphas"] == [3.0, 30.0]
    assert "ridge_alphas" not in CampaignConfig(ridge_alphas=cast(tuple[float, ...], [1, 10, 100])).identity()


def test_other_alphas_give_other_points(fit_part: Panel) -> None:
    points, record = model_points(RIDGE_1H, fit_part, ridge_alphas=(100.0, 3.0))
    assert list(cast(Mapping[str, object], record["alphas"])) == ["100", "3"]  # in the order they were given
    hashes = [spec_hash(build_point(RIDGE_1H, p)) for p in points]
    assert hashes[0] == DEFAULT_HASHES[2] and len(hashes) == 2 and hashes[1] not in DEFAULT_HASHES


# ---- the N of a choice


def test_candidates_rule_adds_the_number_of_compared_points_to_n(
    env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel]
) -> None:
    """Three alphas compared at S2: N + 3 on top of the two judged S3 runs, in the batch's OWN bar (as its own two
    trials are) and in every later one."""
    state, cause, summary = _batch(env, planted, _config(model_choice_n="candidates"))
    assert summary.s2_done == 3 and summary.cross_trial_id is not None  # precondition: compared and crossed
    assert summary.choice_n == 3 and _stored(state)["choice_n"] == 3
    assert summary.pooled_days == 28
    assert summary.pooled_threshold == expected_max_sr(N0 + 3, 1.0 / 28)
    assert summary.pooled_threshold > 0.5697017363334664  # the s3 rule's bar of the same batch
    # the own-window report bar counts the choice with the window it was made in
    confirmation_days = 13  # as the runner counts them (`_days`): the s3 rule's bar of this batch is at 219 + 1
    assert expected_max_sr(PRIOR["w2"] + 1, 1.0 / confirmation_days) == 0.7756189170710852  # precondition
    assert summary.s3_threshold == expected_max_sr(PRIOR["w2"] + 1 + 3, 1.0 / confirmation_days)
    assert summary.s3_threshold > 0.7756189170710852
    # everything else is the batch of the s3 rule: the same runs, the same SRs, the same classification rule
    assert (summary.s3_sr, summary.cross_sr, summary.pooled_sr) == pytest.approx(
        (0.2994642290330314, 0.2994642290330314, 0.3051688221737268), rel=1e-12
    )
    assert cause == classify(summary, min_exposure=0.0) == "below_bar"
    # later batches: N carries the 2 judged S3 and the 3 compared points
    assert pooled_n(state.history, PRIOR) == N0 + 2 + 3
    assert pooled_null_threshold(state.history, PRIOR, 28) == expected_max_sr(N0 + 5, 1.0 / 28)
    assert stage1_bars(state.history, PRIOR, 28)["r0"] == expected_max_sr(N0 + 5, 1.0 / 28)
    assert s3_null_threshold(state.history, "w2", 14, prior=219) == expected_max_sr(219 + 1 + 3 + 1, 1.0 / 14)
    assert s3_null_threshold(state.history, "w1", 14, prior=220) == expected_max_sr(220 + 1 + 1, 1.0 / 14)
    assert judged_s3_counts([state.history]) == {"w1": 1, "w2": 4}  # what a later campaign carries over
    # the saved file round-trips
    assert summary_from_json(json.loads(json.dumps(_stored(state)))) == summary


def test_the_choice_count_is_read_from_a_history_whatever_the_batch_judged() -> None:
    """`choice_n` counts for the window of its cell, also when the batch's best point never reached an S3."""
    empty = BatchSummary(3, 3, 3, 0, None, None, None, None, None, ())
    chose = replace(empty, choice_n=3)

    def history(summary: BatchSummary, cell: str) -> list[dict[str, object]]:
        state = CampaignState.new("t", [Cell.parse(cell)])
        state.record(Cell.parse(cell), "sparse", summary, reward=0.0)
        return state.history

    assert pooled_n(history(empty, RIDGE.key), {}) == 2
    assert pooled_n(history(chose, RIDGE.key), {}) == 2 + 3
    assert judged_s3_counts([history(chose, RIDGE.key)]) == {"w2": 3}
    assert judged_s3_counts([history(chose, "ridge@1h|top30|w1")]) == {"w1": 3}
    stored = history(chose, RIDGE.key)[0]["summary"]
    assert summary_from_json(cast(Mapping[str, object], stored)) == chose
    for bad in (-1, True, 1.5, "3"):  # a damaged count is refused: read as 0 it would silently lower the bar
        damaged = [{"cell": RIDGE.key, "cause": "sparse", "summary": {"choice_n": bad}}]
        with pytest.raises(ValueError, match="choice_n"):
            pooled_n(damaged, {})
        with pytest.raises(ValueError, match="choice_n"):
            summary_from_json({**cast(Mapping[str, object], stored), "choice_n": bad})


def test_the_candidates_rule_is_the_ridge_cells_only(
    env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel]
) -> None:
    """The combination cell's two points (equal and IC weights) are ADR-053's and are not counted by this rule."""
    state, _cause, summary = _batch(env, planted, _config(model_choice_n="candidates"), COMBO)
    assert summary.error == "" and summary.s2_done >= 2  # precondition: the combination cell compared two points
    assert summary.choice_n == 0 and "choice_n" not in _stored(state)


def test_the_n_cap_counts_a_ridge_batchs_own_choice_points(
    env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel]
) -> None:
    """ADR-072 decision 1 with the candidates rule: a ridge batch is judged at N + (its compared points), so a cap
    that the next batch's N fits but that N would pass stops the campaign before the batch (the alphas are the
    upper bound of what it can compare). Nothing runs, nothing is written."""
    catalog, ledger = env

    def campaign(config: CampaignConfig) -> tuple[CampaignState, CampaignOutcome, list[int]]:
        state = CampaignState.new("rg", [RIDGE], max_pulls=1)
        saved: list[int] = []
        out = run_campaign(
            state,
            FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0)),
            ledger=ledger,
            catalog=catalog,
            panels=lambda _c: planted,
            config=replace(config, max_batches=1),
            gate=lambda: (True, ""),
            stop=lambda: False,
            persist=lambda s, _b: saved.append(len(s.history)),
            prior_s3=PRIOR,
        )
        return state, out, saved

    def trials() -> int:
        return int(ledger.store.conn.execute("select count(*) from trial").fetchone()[0])

    cap = N0 + 2  # the next batch's N (441) fits; with its three compared points (444) it does not
    state, out, saved = campaign(_config(model_choice_n="candidates", n_cap=cap))
    assert (out.status, out.batches) == ("n_cap", 0) and "444" in out.reason and str(cap) in out.reason
    assert state.history == [] and saved == [] and trials() == 0
    assert state.pulls == {} and state.retired == [] and state.eligible() == [RIDGE.key]  # the cell is untouched
    # a cap the judged N fits: the batch runs, at N + 3
    state, out, _saved = campaign(_config(model_choice_n="candidates", n_cap=N0 + 3))
    assert (out.status, out.batches) == ("budget", 1) and _stored(state)["choice_n"] == 3
    # one alpha compares nothing, and the s3 rule counts nothing: the same cap as the first lets the batch run
    for config in (
        _config(model_choice_n="candidates", ridge_alphas=(10.0,), n_cap=cap),
        _config(model_choice_n="s3", n_cap=cap),
    ):
        state, out, _saved = campaign(config)
        assert (out.status, out.batches) == ("budget", 1), config
        assert "choice_n" not in _stored(state)


def test_a_ridge_batch_that_never_reaches_the_cross_step_keeps_its_choice_count(
    env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel]
) -> None:
    """Three points compared at S2, none exposed enough for an S3: no S3, no cross run, no pooled bar, and the
    three still count (the choice was made), in the own-window report bar and in every later N."""
    state, cause, summary = _batch(env, planted, _config(model_choice_n="candidates", min_exposure=0.9))
    assert (summary.s2_done, summary.s2_exposed) == (3, 0)  # precondition: compared, nothing to send to S3
    assert summary.s3_sr is None and summary.cross_trial_id is None and cause == "sparse"
    assert summary.choice_n == 3 and _stored(state)["choice_n"] == 3
    assert (summary.pooled_threshold, summary.pooled_days, summary.pooled_sr) == (0.0, None, None)  # no pooled bar
    assert summary.s3_threshold == expected_max_sr(PRIOR["w2"] + 1 + 3, 1.0 / 13)
    assert pooled_n(state.history, PRIOR) == N0 + 3  # no judged S3, the three compared points


def test_the_candidates_rule_under_the_residual_selection_judges_both_causes_at_the_counted_bar(
    env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel]
) -> None:
    state, cause, summary = _batch(env, planted, _config(model_choice_n="candidates", selection_sr="residual"))
    assert summary.s2_done == 3 and summary.cross_trial_id is not None  # precondition: compared and crossed
    assert summary.choice_n == 3 and summary.pooled_days is not None
    bar = expected_max_sr(N0 + 3, 1.0 / summary.pooled_days)
    assert summary.pooled_threshold == bar and bar > expected_max_sr(N0, 1.0 / summary.pooled_days)
    assert summary.s3_sr_raw is not None and summary.pooled_sr_raw is not None  # the raw numbers beside
    assert cause == classify(summary, min_exposure=0.0)
    raw = replace(
        summary,
        best_sr_net=summary.best_sr_net_raw,
        s3_sr=summary.s3_sr_raw,
        cross_sr=summary.cross_sr_raw,
        pooled_sr=summary.pooled_sr_raw,
    )
    assert summary.cause_raw == classify(raw, min_exposure=0.0)  # the same bar: `pooled_threshold` is not replaced
    # a pooled SR between the two bars is a candidate at N and below the bar at N + 3, raw and residual alike
    between = (bar + expected_max_sr(N0, 1.0 / summary.pooled_days)) / 2
    passing = replace(summary, s3_sr=between, cross_sr=between, pooled_sr=between, best_sr_net=between)
    assert classify(passing, min_exposure=0.0) == "below_bar"
    uncounted = expected_max_sr(N0, 1.0 / summary.pooled_days)
    assert classify(replace(passing, pooled_threshold=uncounted), min_exposure=0.0) == "candidate"
    assert pooled_n(state.history, PRIOR) == N0 + 2 + 3


def test_the_candidates_rule_on_the_evaluation_span_counts_the_choice_in_the_wider_bar(
    env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel]
) -> None:
    catalog, ledger = env
    selection, _confirmation = planted
    state = CampaignState.new("rg", [RIDGE], max_pulls=1)
    cause, summary, reward = run_batch(
        state,
        RIDGE,
        ledger=ledger,
        catalog=catalog,
        panels=lambda _c: planted,
        cross_panels=lambda _c: selection,  # a longer panel of "the other window" than its confirmation split
        config=_config(model_choice_n="candidates", cross_span="evaluation"),
        prior_s3=PRIOR,
    )
    assert summary.s2_done == 3 and summary.cross_trial_id is not None  # precondition: compared and crossed
    assert summary.pooled_days is not None and summary.pooled_days > 28  # precondition: the span, not the split
    assert summary.choice_n == 3
    assert summary.pooled_threshold == expected_max_sr(N0 + 3, 1.0 / summary.pooled_days)
    state.record(RIDGE, cause, summary, reward=reward)
    assert pooled_n(state.history, PRIOR) == N0 + 2 + 3


def test_a_saved_state_keeps_the_counted_n(env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel]) -> None:
    state, _cause, summary = _batch(env, planted, _config(model_choice_n="candidates"))
    assert summary.choice_n == 3  # precondition
    back = CampaignState.from_json(json.loads(json.dumps(state.to_json())))
    assert back.history == state.history
    assert pooled_n(back.history, PRIOR) == pooled_n(state.history, PRIOR) == N0 + 2 + 3
    assert judged_s3_counts([back.history]) == {"w1": 1, "w2": 4}
    assert summary_from_json(cast(Mapping[str, object], back.history[0]["summary"])) == summary


def test_a_failed_cross_step_keeps_the_choice_count() -> None:
    """`guarded_cross` records a cross failure on the summary it was given: the compared points stay counted."""
    own = BatchSummary(3, 3, 3, 3, 0.2, 0.0, 0.0, 0.2, 0.1, (), s3_threshold=0.7, s3_trial_id=7, choice_n=3)

    def boom() -> BatchSummary:
        raise RuntimeError("the other window's panel broke")

    out = guarded_cross(own, boom, cell=RIDGE)
    assert out == replace(own, error="cross: RuntimeError: the other window's panel broke")
    assert out.choice_n == 3 and out.s3_threshold == 0.7 and out.pooled_days is None
    state = CampaignState.new("rg", [RIDGE])
    state.record(RIDGE, "error", out, reward=0.0)
    assert pooled_n(state.history, {}) == 2 + 1 + 3  # the next batch's two, the judged own S3, the three compared


def test_the_choice_rule_is_validated() -> None:
    with pytest.raises(ValueError, match="model_choice_n"):
        CampaignConfig(model_choice_n=cast(ChoiceRule, "points"))
    with pytest.raises(ValueError, match="model_choice_n"):  # the cell rule counts pairs: no place for a choice
        CampaignConfig(model_choice_n="candidates", n_rule="cell", space_version=4)


# ---- the terms


def test_model_terms_restricts_the_features_and_rejects_unknown_names(
    env: tuple[Catalog, TrialLedger], planted: tuple[Panel, Panel], fit_part: Panel
) -> None:
    subset = ("momentum", "liquidity", "ret1")
    names = term_names(RIDGE_1H)
    assert names == (*CONSTITUENTS, *AUX_TERMS) and len(names) == 13
    x_all, _ = training_rows(RIDGE_1H, fit_part, horizon_bars=24, embargo_bars=24)
    x_sub, _ = training_rows(RIDGE_1H, fit_part, horizon_bars=24, embargo_bars=24, terms=subset)
    assert x_all.shape[1] == 13 and x_sub.shape[1] == 3
    points, record = ridge_points(RIDGE_1H, fit_part, horizon_bars=24, embargo_bars=24, terms=subset)
    assert points and record["terms"] == list(subset)
    for point in points:
        weights = point.params_dict()
        assert {n for n in names if weights[f"w_{n}"] != 0.0} <= set(subset)
        assert sum(abs(weights[f"w_{n}"]) for n in subset) == pytest.approx(1.0, abs=2e-3)
        spec = build_point(RIDGE_1H, point)
        assert spec.family == "ridge" and spec_hash(spec) not in EMBARGO_24_HASHES
        text = spec.model_dump_json()
        assert "premium_close" not in text and "funding" not in text  # the left-out terms are not in the spec
    # the subset is a set: the registered order is used whatever order names it
    again, _ = ridge_points(
        RIDGE_1H, fit_part, horizon_bars=24, embargo_bars=24, terms=("ret1", "liquidity", "momentum")
    )
    assert again == points
    # None and the full list are the 13 of before
    full, full_record = ridge_points(RIDGE_1H, fit_part, horizon_bars=24, embargo_bars=24, terms=names)
    assert tuple(spec_hash(build_point(RIDGE_1H, p)) for p in full) == EMBARGO_24_HASHES
    assert "terms" not in ridge_points(RIDGE_1H, fit_part, horizon_bars=24, embargo_bars=24)[1]
    assert full_record["terms"] == list(names)
    for bad in (("momentum", "sentiment"), (), ("momentum", "momentum")):
        with pytest.raises(ValueError, match="terms"):
            ridge_points(RIDGE_1H, fit_part, horizon_bars=24, embargo_bars=24, terms=bad)
        with pytest.raises(ValueError, match="model_terms"):
            CampaignConfig(model_terms=bad)
    # through the campaign: the batch's points carry the subset only
    _state, _cause, summary = _batch(env, planted, _config(model_terms=subset))
    assert summary.error == "" and summary.s1_scored >= 1
    query = (
        "select e.spec_json from trial t join experiment e on e.experiment_key = t.experiment_key "
        "where t.stage = 'S0' order by t.trial_id"
    )
    specs = env[1].store.conn.execute(query).fetchall()
    assert specs and not set(_s0_hashes(env[1])) & set(DEFAULT_HASHES)
    for row in specs:
        assert "premium_close" not in str(row[0]) and "funding" not in str(row[0])


# ---- the identity


def test_the_three_settings_are_in_the_identity_only_when_set() -> None:
    base = CampaignConfig().identity()
    assert base == DEFAULT_IDENTITY
    for key in ("ridge_alphas", "model_choice_n", "model_terms"):
        assert key not in base
    alphas = CampaignConfig(ridge_alphas=(10.0,)).identity()
    assert alphas == base | {"ridge_alphas": [10.0]}
    assert CampaignConfig(ridge_alphas=(100.0, 10.0, 1.0)).identity() == base | {"ridge_alphas": [100.0, 10.0, 1.0]}
    choice = CampaignConfig(model_choice_n="candidates").identity()
    assert choice == base | {"model_choice_n": "candidates"}
    terms = CampaignConfig(model_terms=("ret1", "momentum")).identity()
    assert terms == base | {"model_terms": ["momentum", "ret1"]}  # the registered order: a set of features
    assert CampaignConfig(model_terms=("momentum", "ret1")).identity() == terms
    every = CampaignConfig(model_terms=(*CONSTITUENTS, *AUX_TERMS)).identity()
    assert every == base | {"model_terms": [*CONSTITUENTS, *AUX_TERMS]}  # named, so part of it (None is the default)
    for identity in (alphas, choice, terms):
        assert json.loads(json.dumps(identity)) == identity  # what a saved state reads back
