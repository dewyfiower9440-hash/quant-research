"""ADR-073 (t5impl): the ingredient pre-check and the combination gate on a small synthetic market."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from typing import cast

import numpy as np
import pytest
from search_fixtures import T0, D, H, funded_pair

from quant_research.backtest.panel import Panel
from quant_research.catalog.store import Catalog
from quant_research.data.access import PointInTime, SealViolationError
from quant_research.research.ledger import TrialLedger
from quant_research.search.campaign_runner import PRECHECK_PRIOR, STAGE1_FIXED_N, pooled_n
from quant_research.search.combine import Selection
from quant_research.search.multiplicity import expected_max_sr
from quant_research.search.precheck import (
    MAX_PRECHECK_TRIALS,
    ComboResult,
    Env,
    IngredientResult,
    PrecheckError,
    PrecheckList,
    Run,
    check_budget,
    check_confirmation,
    combo_area,
    eligibility,
    evaluate,
    evaluate_combinations,
    evaluate_ingredients,
    failures,
    judge,
    list_sha,
    missing_data,
    missing_predictions,
    parse_list,
    plan,
    planned_trials,
    prior_precheck_trials,
    run_precheck,
    stage1_bar,
)
from quant_research.strategy.ops import KLINES
from quant_research.strategy.space import space_of
from quant_research.strategy.spec import Combiner, combination
from quant_research.validator.process import H_HIST, submit_candidate
from quant_research.validator.store import ValidatorError
from quant_research.validator.verdict import DecisionRule

STRUCT: dict[str, object] = {"side": "long_short", "smooth": 0, "universe_n": 3, "sizing": "equal", "time_stop": 0}
BOUNDS = (T0 + 20 * D + H, T0 + 29 * D + 1)  # the confirmation split of the fixture pairs
Body = dict[str, object]


def momentum(id_: str, source: str, lookback: int, axes: tuple[str, ...] = ("lookback", "quantile")) -> Body:
    return {
        "id": id_,
        "source": source,
        "space": "momentum",
        "params": {"lookback": lookback, "quantile": 0.7},
        "struct": STRUCT,
        "axes": list(axes),
    }


def body(**changes: object) -> Body:
    out: Body = {
        "precheck_id": "t",
        "space_version": 1,
        "top_m": 30,
        "stage1_rule": "r0",
        "selection_sr": "raw",
        "cost_calibration": "",
        "correlation_limit": 1.0,
        "diluted_limit": 0.5,
        # t5fix1: the second ingredient stands for another source with a price spec; `event` is a source the list
        # declares (not checked), `flow` would need a flow column (`_source_problem`)
        "ingredients": [momentum("px-mom", "price", 48), momentum("fl-mom", "event", 96, ("lookback",))],
        "combiners": [{"kind": "equal"}, {"kind": "inv_vol", "lookback_days": 3}],
    }
    out.update(changes)
    return out


def listed(**changes: object) -> PrecheckList:
    return parse_list(json.dumps(body(**changes)))


@pytest.fixture(scope="module")
def pairs() -> dict[str, tuple[Panel, Panel]]:
    return {"w1": funded_pair(seed=8), "w2": funded_pair(seed=9)}


def make_env(env: tuple[Catalog, TrialLedger], pairs: Mapping[str, tuple[Panel, Panel]], split: int = 1) -> Env:
    catalog, ledger = env
    return Env(lambda w, _spec: pairs[w][split], {"w1": BOUNDS, "w2": BOUNDS}, catalog, ledger, None)


def rows(ledger: TrialLedger) -> list[tuple[str, str, str]]:
    found = ledger.store.conn.execute("select stage, fold, status from trial order by trial_id").fetchall()
    return [(str(r[0]), str(r[1]), str(r[2])) for r in found]


def section(result: Mapping[str, object], key: str) -> dict[str, object]:
    value = result[key]
    assert isinstance(value, dict)
    return cast(dict[str, object], value)


# --- the list ---


def test_a_list_states_every_number_and_keeps_equal_weights_first() -> None:
    plist = listed()
    assert plist.combiners[0] == Combiner(kind="equal") and plist.correlation_limit == 1.0
    for missing in ("correlation_limit", "diluted_limit", "stage1_rule", "selection_sr", "cost_calibration"):
        broken = body()
        del broken[missing]
        with pytest.raises(PrecheckError, match=missing):
            parse_list(json.dumps(broken))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"combiners": [{"kind": "inv_vol", "lookback_days": 3}, {"kind": "equal"}]}, "equal weights first"),
        ({"combiners": [{"kind": "equal"}, {"kind": "equal"}]}, "each kind once"),
        ({"combiners": [{"kind": "equal"}, {"kind": "ridge", "lookback_days": 30}]}, "alpha"),
        ({"combiners": []}, "combiners"),
        # ADR-085 A2's fixed weights are not a pre-check combiner: the list is refused as before the kind existed
        ({"combiners": [{"kind": "equal"}, {"kind": "fixed", "weights": [0.5, 0.5]}]}, "combiner: fixed"),
        ({"combiners": [{"kind": "equal", "weights": [0.5, 0.5]}]}, "takes no weights"),
        ({"ingredients": [momentum("a", "price", 48), momentum("a", "flow", 72)]}, "distinct"),
        ({"ingredients": [momentum(f"i{k}", "price", 48) for k in range(9)]}, "ingredients"),
        ({"ingredients": [momentum("a", "price", 48, ("lookback", "quantile", "lookback"))]}, "axes"),
        ({"ingredients": [momentum("a", "weather", 48)]}, "source"),
        ({"stage1_rule": "r9"}, "stage1_rule"),
        ({"unknown_field": 1}, "unknown_field"),
    ],
)
def test_a_malformed_list_is_refused_with_the_reason(changes: dict[str, object], message: str) -> None:
    with pytest.raises(PrecheckError, match=message):
        listed(**changes)


def test_the_registration_identity_is_the_files_bytes_and_predictions_must_be_filled() -> None:
    raw = json.dumps(body()).encode()
    assert list_sha(raw) != list_sha(raw + b"\n") and len(list_sha(raw)) == 64
    assert missing_predictions(listed()) == [
        "ingredient px-mom: predicted_eligible",
        "ingredient fl-mom: predicted_eligible",
        "predicted_r0",
    ]
    filled = body(predicted_r0=0.1)
    for entry in cast(list[Body], filled["ingredients"]):
        entry["predicted_eligible"] = 0.5
    assert missing_predictions(parse_list(json.dumps(filled))) == []


# --- the plan and the trial cap ---


def test_an_ingredient_is_its_point_and_one_step_either_way_on_each_plateau_axis() -> None:
    first, second = plan(listed())
    assert [label for label, _ in first.neighbours] == ["lookback-1", "lookback+1", "quantile-1", "quantile+1"]
    assert first.trials == 5 and second.trials == 3
    assert planned_trials(listed(), [first, second]) == 5 + 3 + 2
    edge = plan(listed(ingredients=[momentum("px-mom", "price", 24)]))[0]  # lookback 24 is the first grid step
    assert [label for label, _ in edge.neighbours] == ["lookback+1", "quantile-1", "quantile+1"]
    assert edge.trials == 4 and "lookback-1" in edge.missing[0]  # a neighbour that does not exist is no trial


def test_a_source_that_contradicts_the_datasets_of_the_spec_is_refused() -> None:
    funding = {
        "id": "fb",
        "source": "price",
        "space": "funding_basis",
        "params": {"window": 20, "quantile": 0.7},
        "struct": STRUCT,
    }
    with pytest.raises(PrecheckError, match="source price, but the spec reads"):
        plan(listed(ingredients=[funding]))
    assert plan(listed(ingredients=[funding | {"source": "derivatives"}]))[0].entry.source == "derivatives"
    with pytest.raises(PrecheckError, match="prices only"):
        plan(listed(ingredients=[momentum("m", "derivatives", 48)]))


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (momentum("m", "price", 48) | {"space": "nowhere"}, "unknown space"),
        (momentum("m", "price", 50), "registered axis"),
        (momentum("m", "price", 48, ("side",)), "numeric axis"),
    ],
)
def test_an_ingredient_outside_the_registered_space_is_refused(entry: Body, message: str) -> None:
    with pytest.raises(PrecheckError, match=message):
        plan(listed(ingredients=[entry]))


def test_ingredients_of_different_timeframes_cannot_share_a_combination() -> None:
    space = space_of("momentum@4h")
    slow: Body = {
        "id": "slow",
        "source": "event",
        "space": "momentum@4h",
        "params": {a.name: a.values()[0] for a in space.params},
        "struct": {a.name: a.values()[0] for a in space.struct},
    }
    with pytest.raises(PrecheckError, match="timeframe"):
        plan(listed(ingredients=[momentum("fast", "price", 48), slow]))


def test_the_cap_is_forty_three_trials_and_the_n_cap_counts_the_prior() -> None:
    assert MAX_PRECHECK_TRIALS == 8 * 5 + 3  # ADR-073 decision 3
    full = [momentum(f"i{k}", "price", 48 + 24 * k) for k in range(8)]
    combiners = [
        {"kind": "equal"},
        {"kind": "inv_vol", "lookback_days": 3},
        {"kind": "ridge", "lookback_days": 3, "alpha": 1},
    ]
    plist = listed(ingredients=full, combiners=combiners, n_cap=1000)
    planned = plan(plist)
    assert check_budget(plist, planned, prior_n=957) == 43  # 957 + 43 = 1000: at the cap
    with pytest.raises(PrecheckError, match="N cap 1000"):
        check_budget(plist, planned, prior_n=958)
    over = plist.model_copy(update={"combiners": (*plist.combiners, Combiner(kind="equal"))})  # a 44th trial
    with pytest.raises(PrecheckError, match="at most 43"):
        check_budget(over, planned, prior_n=0)


# --- only confirmation splits ---


def test_a_selection_panel_and_a_panel_past_the_window_are_refused(pairs: dict[str, tuple[Panel, Panel]]) -> None:
    selection, confirmation = pairs["w2"]
    check_confirmation(confirmation, BOUNDS, "w2")
    with pytest.raises(PrecheckError, match="selection split"):
        check_confirmation(selection, BOUNDS, "w2")
    with pytest.raises(PrecheckError, match="past the end"):
        check_confirmation(confirmation, (BOUNDS[0], BOUNDS[1] - 2 * D), "w2")


def test_an_evaluation_on_a_selection_panel_makes_no_trial(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    wrong = make_env(env, pairs, split=0)  # the provider hands out the selection split
    spec = plan(listed())[0].spec
    with pytest.raises(PrecheckError, match="selection split"):
        evaluate(wrong, spec, "w2", stage="reference", fold="f")
    with pytest.raises(PrecheckError, match="unknown window"):
        evaluate(make_env(env, pairs), spec, "holdout", stage="reference", fold="f")
    assert rows(env[1]) == []


def test_research_reads_of_the_holdout_are_refused_by_the_loader_the_tool_uses(
    env: tuple[Catalog, TrialLedger],
) -> None:
    """The tool builds its panels through `PointInTime(catalog)` (role research): a span inside H_hist, or one
    that runs from a research window into it, raises before any row is read."""
    pit = PointInTime(env[0])
    with pytest.raises(SealViolationError):
        pit.check_span(KLINES, H_HIST.first_ns, H_HIST.first_ns + 30 * D)
    with pytest.raises(SealViolationError):
        pit.check_span(KLINES, H_HIST.first_ns - 30 * D, H_HIST.first_ns + D)


# --- eligibility (decision 2e) ---


def run_of(window: str, pnl: list[float], *, resid: list[float] | None = None, status: str = "done") -> Run:
    series = np.array(pnl, dtype=np.float64)
    other = series if resid is None else np.array(resid, dtype=np.float64)
    return Run(window, 1, status, None if status == "done" else "S0: refused", series, other, 0.0)


GOOD = [0.01, 0.02, -0.005, 0.015]
BAD = [-0.01, -0.02, 0.005, -0.015]
ZERO_MEAN = [0.01, -0.01, 0.02, -0.02]


def test_an_ingredient_qualifies_only_with_positive_srs_on_both_splits_and_every_neighbour() -> None:
    good = {"w1": run_of("w1", GOOD), "w2": run_of("w2", GOOD)}
    assert eligibility(good, [("a+1", good), ("a-1", good)]) == []
    one_bad = {"w1": run_of("w1", GOOD), "w2": run_of("w2", BAD)}
    assert any(r.startswith("w2: SR after costs") for r in eligibility(one_bad, []))
    residual_bad = {"w1": run_of("w1", GOOD, resid=BAD), "w2": run_of("w2", GOOD)}
    (only,) = eligibility(residual_bad, [])
    assert only.startswith("w1: residual SR -") and only.endswith("is not > 0")
    assert any("neighbour a+1" in r for r in eligibility(good, [("a+1", one_bad)]))


def test_an_sr_of_exactly_zero_an_undefined_sr_and_a_refused_run_do_not_qualify() -> None:
    good = run_of("w1", GOOD)
    assert eligibility({"w1": good, "w2": run_of("w2", ZERO_MEAN)}, []) != []  # SR = 0 is not > 0
    flat = eligibility({"w1": good, "w2": run_of("w2", [0.0, 0.0, 0.0])}, [])
    assert any("undefined" in r for r in flat)
    refused = eligibility({"w1": good, "w2": run_of("w2", [], status="rejected")}, [])
    assert refused == ["w2: not evaluated (S0: refused)"]


def test_the_report_numbers_of_a_run_follow_their_definitions() -> None:
    run = Run("w1", 1, "done", None, np.array([0.01, 0.0, 0.02, 0.0]), np.array([0.01, 0.0, 0.02, 0.0]), 0.01)
    assert run.off_share == 0.5  # the days with exactly no return
    assert run.sr_gross is not None and run.sr_net is not None and run.sr_gross > run.sr_net  # costs added back
    assert run.breakeven == pytest.approx(1.0 + 0.03 / 0.01)  # the cost multiple that takes the whole return
    assert run_of("w1", [], status="rejected").json()["sr_net"] is None


# --- the whole pre-check ---


def test_ingredients_are_reference_trials_and_only_the_judged_combination_is_an_s3_spec_on_both_splits(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    """t5fix1: every combiner is evaluated as a `reference` trial; only the judged one is evaluated again as S3
    (own and cross), so an unjudged combiner can never reach the validator's outbox."""
    result = run_precheck(make_env(env, pairs), listed(), prior_n=100, trial=False)
    ingredients = cast(list[dict[str, object]], result["ingredients"])
    assert [i["eligible"] for i in ingredients] == [True, True]  # the fixture's two momentum ingredients qualify
    assert section(result, "selection")["chosen"] == ["px-mom", "fl-mom"]
    trials = section(result, "trials")
    assert trials["spec_units"] == 5 + 3 + 2  # two ingredients with their neighbours, two combiners
    stored = rows(env[1])
    # every spec on both confirmation splits, plus the judged combination's S3 pair
    assert len(stored) == trials["ledger_rows"] == 2 * 10 + 2
    assert {s for s, f, _ in stored if ":combo:" not in f} == {"reference"}
    assert sorted(f for s, f, _ in stored if ":combo:" in f and s == "reference") == [
        "precheck:t:combo:equal",
        "precheck:t:combo:equal:x",
        "precheck:t:combo:inv_vol",
        "precheck:t:combo:inv_vol:x",
    ]
    kind = str(section(result, "judgement")["combiner"])
    assert sorted(f for s, f, _ in stored if s == "S3") == [f"precheck:t:combo:{kind}", f"precheck:t:combo:{kind}:x"]
    assert all(status == "done" for _, _, status in stored)
    assert result["area"] == combo_area(["price", "event"], kind)


def test_the_judged_combinations_s3_trials_repeat_its_reference_result(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    result = run_precheck(make_env(env, pairs), listed(), prior_n=100, trial=False)
    judgement = section(result, "judgement")
    combo = next(
        c
        for c in cast(list[dict[str, object]], result["combinations"])
        if cast(dict[str, object], c["combiner"])["kind"] == judgement["combiner"]
    )
    own, cross = cast(dict[str, object], combo["own"]), cast(dict[str, object], combo["cross"])
    conn = env[1].store.conn
    stage = {int(r[0]): str(r[1]) for r in conn.execute("select trial_id, stage from trial").fetchall()}
    assert stage[cast(int, own["trial_id"])] == stage[cast(int, cross["trial_id"])] == "reference"
    s3_own, s3_cross = judgement["s3_trial_id"], judgement["s3_cross_trial_id"]
    assert isinstance(s3_own, int) and isinstance(s3_cross, int)
    assert stage[s3_own] == stage[s3_cross] == "S3"
    sr = {
        int(r[0]): json.loads(str(r[1]))["sr_daily"]
        for r in conn.execute("select trial_id, metrics_json from trial").fetchall()
    }
    assert sr[s3_own] == sr[cast(int, own["trial_id"])] and sr[s3_cross] == sr[cast(int, cross["trial_id"])]


def test_the_combination_is_judged_against_every_trial_of_its_own_pre_check(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    """User decision 2026-12-07: the confirmation splits are used for eligibility, for the choice of the combiner
    and for the judgement; the pooled N of the judgement therefore holds the pre-check's own trials."""
    result = run_precheck(make_env(env, pairs), listed(), prior_n=100, trial=False)
    judgement, trials = section(result, "judgement"), section(result, "trials")
    assert trials == {
        "spec_units": 10,
        "ledger_rows": 22,  # 2 x 10 specs + the judged combination's S3 pair (same spec: no new spec unit)
        "prior_n": 100,
        "pooled_n": 110,
        "cap": 43,
        PRECHECK_PRIOR: 10,
    }
    assert judgement["pooled_n"] == 110  # prior 100 + ingredients and neighbours 8 + combinations 2
    days = judgement["pooled_days"]
    assert isinstance(days, int) and days > 0
    bar = judgement["bar"]
    assert isinstance(bar, float) and bar == expected_max_sr(110, 1.0 / days)
    assert bar > expected_max_sr(100, 1.0 / days)  # stricter than without its own trials
    # a later campaign's pooled bar counts them too
    assert pooled_n([], {"w1": 40, "w2": 60, PRECHECK_PRIOR: 10}) == pooled_n([], {"w1": 40, "w2": 60}) + 10


def test_a_re_run_evaluates_nothing_again_and_gives_the_same_record(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    first = run_precheck(make_env(env, pairs), listed(), prior_n=100, trial=False)
    count = len(rows(env[1]))
    again = run_precheck(make_env(env, pairs), listed(), prior_n=100, trial=False)
    assert len(rows(env[1])) == count
    assert json.dumps(again, sort_keys=True) == json.dumps(first, sort_keys=True)


def test_a_trial_run_never_joins_a_prior_n(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    result = run_precheck(make_env(env, pairs), listed(), prior_n=0, trial=True)
    assert result["trial"] is True and section(result, "trials")[PRECHECK_PRIOR] == 0
    registered = {"precheck_id": "a", "trials": {PRECHECK_PRIOR: 12}}
    assert prior_precheck_trials([result, registered]) == 12
    assert prior_precheck_trials([registered, registered | {"precheck_id": "b"}], own_id="b") == 12
    with pytest.raises(PrecheckError, match="trial count"):
        prior_precheck_trials([{"precheck_id": "broken"}])
    with pytest.raises(PrecheckError, match="bad trial count"):
        prior_precheck_trials([{"precheck_id": "broken", "trials": {PRECHECK_PRIOR: -1}}])


def test_only_the_combinations_own_s3_trial_can_reach_the_validators_outbox(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    result = run_precheck(make_env(env, pairs), listed(), prior_n=100, trial=False)
    rule = DecisionRule()
    ledger = env[1]
    first = cast(list[dict[str, object]], result["ingredients"])[0]
    windows = cast(dict[str, dict[str, object]], first["windows"])
    ingredient_trial = windows["w2"]["trial_id"]
    assert isinstance(ingredient_trial, int)
    with pytest.raises(ValidatorError, match="S3"):
        submit_candidate(ledger.store, ingredient_trial, rule=rule, kind="precheck", now_ns=1)
    own = section(result, "judgement")["s3_trial_id"]
    assert isinstance(own, int)
    assert (
        submit_candidate(ledger.store, own, rule=rule, kind="precheck", now_ns=2) > 0
    )  # the existing path takes it as it is


def test_correlated_ingredients_leave_no_combination_and_the_failure_is_recorded(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    result = run_precheck(make_env(env, pairs), listed(correlation_limit=0.2), prior_n=0, trial=False)
    correlation = cast(list[list[float]], section(result, "correlation")["matrix"])
    assert correlation[0][1] > 0.2  # the two momentum ingredients move together on this fixture
    selection = section(result, "selection")
    assert selection["chosen"] == ["px-mom"] and selection["correlated"] == ["fl-mom"]
    assert result["judgement"] is None and result["combinations"] == [] and result["area"] is None
    kinds = [f["type"] for f in cast(list[dict[str, object]], result["failures"])]
    assert kinds == ["combo_correlated"]
    assert section(result, "trials")["spec_units"] == 8  # no combination was evaluated: no trial for it
    assert all(":combo:" not in fold for _, fold, _ in rows(env[1]))


def test_two_ingredients_of_one_source_and_weak_ingredients_leave_no_combination(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    weak = {
        "id": "px-mr",
        "source": "price",
        "space": "mean_reversion",
        "params": {"window": 24, "threshold": 1.5},
        "struct": STRUCT,
        "axes": ["window"],
    }
    same_source = [momentum("px-mom", "price", 48), momentum("px-mom2", "price", 96, ("lookback",)), weak]
    result = run_precheck(make_env(env, pairs), listed(ingredients=same_source), prior_n=0, trial=False)
    selection = section(result, "selection")
    assert selection["chosen"] == ["px-mom"]  # one ingredient per information source
    assert selection["same_source"] == ["px-mom2"] and selection["ineligible"] == ["px-mr"]
    failures = cast(list[dict[str, object]], result["failures"])
    assert [f["type"] for f in failures] == ["weak_ingredient", "combo_weak_ingredient"]
    assert failures[0]["subject"] == "px-mr" and "is not > 0" in str(failures[0]["detail"])


# --- the judgement (decision 5) ---


def test_the_bar_follows_the_registered_rule() -> None:
    assert stage1_bar("r0", 469, 298) == expected_max_sr(469, 1.0 / 298)
    assert stage1_bar("r1", 469, 298) == expected_max_sr(STAGE1_FIXED_N["r1"], 1.0 / 298)  # R1 fixes the N
    assert stage1_bar("r2", 5000, 298) == expected_max_sr(STAGE1_FIXED_N["r2"], 1.0 / 298)
    assert stage1_bar("r0", 1000, 298) > stage1_bar("r0", 469, 298) > stage1_bar("r1", 469, 298)


def test_a_combination_passes_only_with_both_srs_positive_and_the_pooled_sr_above_the_bar(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    plist = listed()
    e = make_env(env, pairs)
    results = evaluate_ingredients(e, plist, plan(plist))
    combos = evaluate_combinations(e, plist, results)
    assert [c.combiner.kind for c in combos] == ["equal", "inv_vol"]
    judged = judge(plist, combos, pooled_n=2)
    own, cross, pooled, bar = (judged[k] for k in ("own_sr", "cross_sr", "pooled_sr", "bar"))
    assert isinstance(own, float) and isinstance(cross, float) and isinstance(pooled, float)
    assert isinstance(bar, float)
    assert own > 0 and cross > 0 and pooled > bar  # 18 days of a strong synthetic signal against N = 2
    assert judged["passed"] is True and judged["cause"] == "candidate"
    fixed = judge(listed(stage1_rule="r1"), combos, pooled_n=10**9)  # R1 does not read the pooled N
    assert fixed["bar"] == expected_max_sr(STAGE1_FIXED_N["r1"], 1.0 / cast(int, fixed["pooled_days"]))
    residual = judge(listed(selection_sr="residual"), combos, pooled_n=2)
    assert residual["pooled_sr"] == residual["pooled_sr_residual"] != residual["pooled_sr_raw"]
    assert judged["pooled_sr"] == judged["pooled_sr_raw"]


def crafted(
    own: list[float], cross: list[float], *, cross_status: str = "done", off: float | None = 0.0
) -> ComboResult:
    a, b = (p.spec for p in plan(listed()))
    spec = combination((a, b), Combiner(kind="equal"))
    return ComboResult(Combiner(kind="equal"), spec, run_of("w2", own), run_of("w1", cross, status=cross_status), off)


WEAK = [0.011, -0.01, 0.021, -0.02]  # a small positive SR


def test_each_way_a_combination_fails_the_gate_has_its_cause() -> None:
    plist = listed()
    assert judge(plist, [crafted(GOOD, GOOD)], pooled_n=2)["cause"] == "candidate"
    assert judge(plist, [crafted(BAD, GOOD)], pooled_n=2)["cause"] == "unstable"  # own SR not > 0
    assert judge(plist, [crafted(ZERO_MEAN, GOOD)], pooled_n=2)["cause"] == "unstable"  # exactly 0 is not > 0
    assert judge(plist, [crafted(GOOD, BAD)], pooled_n=2)["cause"] == "sign_mismatch"
    assert judge(plist, [crafted(GOOD, [], cross_status="rejected")], pooled_n=2)["cause"] == "no_cross"
    below = judge(plist, [crafted(WEAK, WEAK)], pooled_n=1000)  # both positive, far under the bar of N = 1000
    assert below["cause"] == "pooled_below" and below["passed"] is False
    own, pooled, bar = below["own_sr"], below["pooled_sr"], below["bar"]
    assert isinstance(own, float) and isinstance(pooled, float) and isinstance(bar, float)
    assert 0 < pooled <= bar and own > 0
    assert judge(plist, [crafted(WEAK, WEAK)], pooled_n=1)["cause"] == "candidate"  # N = 1: the bar is 0


def test_a_diluted_combination_is_recorded_only_when_it_failed_and_its_off_weight_is_above_the_limit() -> None:
    plist = listed()  # diluted_limit 0.5
    chosen = Selection(("px-mom", "fl-mom"), (), (), ())
    failed = judge(plist, [crafted(WEAK, WEAK, off=0.6)], pooled_n=1000)
    assert [f["type"] for f in failures(plist, [], chosen, failed)] == ["combo_diluted"]
    at_limit = judge(plist, [crafted(WEAK, WEAK, off=0.5)], pooled_n=1000)
    assert failures(plist, [], chosen, at_limit) == []  # at the limit is not above it
    passed = judge(plist, [crafted(GOOD, GOOD, off=0.9)], pooled_n=2)
    assert failures(plist, [], chosen, passed) == []  # a combination that passed is no failure


def test_another_combiner_is_judged_only_when_its_pooled_sr_beats_equal_weights(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    plist = listed()
    e = make_env(env, pairs)
    combos = evaluate_combinations(e, plist, evaluate_ingredients(e, plist, plan(plist)))
    pooled = {c.combiner.kind: c.pooled("raw")[0] for c in combos}
    equal, inv_vol = pooled["equal"], pooled["inv_vol"]
    assert equal is not None and inv_vol is not None and equal != inv_vol
    assert judge(plist, combos, pooled_n=2)["combiner"] == ("inv_vol" if inv_vol > equal else "equal")
    assert judge(plist, combos[:1], pooled_n=2)["combiner"] == "equal"


# --- closing a combination area (decision 6, ADR-072 exhausted rule) ---


def test_a_combination_area_is_its_sorted_sources_and_its_combiner() -> None:
    assert combo_area(["price", "flow"], "equal") == "t5:flow+price:equal"
    assert combo_area(["flow", "price", "flow"], "equal") == combo_area(["price", "flow"], "equal")
    assert combo_area(["price", "flow"], "ridge") != combo_area(["price", "flow"], "equal")
    assert combo_area(["price", "derivatives"], "equal") != combo_area(["price", "flow"], "equal")


def test_an_area_is_exhausted_by_its_registered_pre_checks_and_recorded_as_a_combination() -> None:
    from datetime import date

    from quant_research.brain import absence_ledger as al
    from quant_research.brain.decisions import ExhaustRule, area_state
    from quant_research.search.precheck import AreaNumbers, area_evidence

    area = combo_area(["price", "flow"], "equal")
    numbers = AreaNumbers(
        budget=2, p_lower=0.083, strength_z=4.0, holdout_days=700, max_undetermined_share=0.3, min_power=0.8
    )
    rule = ExhaustRule(numbers.max_undetermined_share, numbers.min_power, rho_bound_usable=False)

    def record(passed: bool, *, trial: bool = False, where: str = area) -> dict[str, object]:
        return {"area": where, "trial": trial, "judgement": {"passed": passed}}

    one = area_evidence([record(False)], area, numbers)
    assert (one.batches, one.budget, one.r0_candidates) == (1, 2, 0) and area_state(one, rule)[0] == "open"
    states = [record(False), record(False), record(False, trial=True), record(False, where="t5:other:equal")]
    spent = area_evidence(states, area, numbers)
    assert spent.batches == 2  # a trial run and another area's pre-check are not this area's batches
    assert area_state(spent, rule)[0] == "exhausted"
    found = area_evidence([record(False), record(True)], area, numbers)
    assert found.r0_candidates == 1 and area_state(found, rule)[0] == "open"
    versions = al.Versions({}, "harness-v2", "v5")
    ledger = al.record_exhausted(
        [],
        {area: spent},
        rule,
        strength_z=numbers.strength_z,
        holdout_days=numbers.holdout_days,
        tested="precheck t",
        recorded=date(2026, 12, 7),
        versions=versions,
        scope_kind="combination",
    )
    assert [(e.scope, e.scope_kind, e.status, e.k_batches) for e in ledger] == [(area, "combination", "exhausted", 2)]
    assert al.from_json(al.to_json(ledger)) == ledger  # the new scope kind survives the ledger file
    family = al.record_exhausted(
        [],
        {"momentum": spent},
        rule,
        strength_z=4.0,
        holdout_days=700,
        tested="c3",
        recorded=date(2026, 12, 7),
        versions=versions,
    )
    assert family[0].scope_kind == "family"  # a campaign's areas stay families


# --- review fixes (t5impl) ---


def test_a_trial_is_reused_only_for_the_same_experiment_another_panel_is_evaluated_again(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]]
) -> None:
    """A finished trial is found by its experiment key (spec, panel data, window, costs), not by its fold alone:
    the same list on other data must not come back with the earlier result."""
    first = run_precheck(make_env(env, pairs), listed(), prior_n=100, trial=False)
    count = len(rows(env[1]))
    # another market under another data identity (the fixture gives every seed the same file list; a real
    # re-download or another universe changes `Panel.files`, which is the experiment key's data version)
    other = {
        w: (sel, replace(conf, files=[(f"lake/other-{w}.parquet", 1)]))
        for w, (sel, conf) in {"w1": funded_pair(seed=11), "w2": funded_pair(seed=12)}.items()
    }
    second = run_precheck(make_env(env, other), listed(), prior_n=100, trial=False)
    assert len(rows(env[1])) > count  # evaluated again on the other market
    assert json.dumps(second, sort_keys=True) != json.dumps(first, sort_keys=True)
    again = run_precheck(make_env(env, pairs), listed(), prior_n=100, trial=False)
    assert json.dumps(again, sort_keys=True) == json.dumps(first, sort_keys=True)  # the first market's trials stand


def test_an_evaluation_on_a_panel_that_lacks_the_specs_inputs_is_refused(
    env: tuple[Catalog, TrialLedger], pairs: dict[str, tuple[Panel, Panel]], panels: tuple[Panel, Panel]
) -> None:
    """The campaigns' input rule: no judgement on a panel whose funding (ADR-052) or family inputs are missing.
    t5fix1: the evaluation is not an error any more but a `no_data` run without a trial."""
    catalog, ledger = env
    bare = {"w1": panels, "w2": panels}  # the plain walk: no premium, no funding
    spec = plan(listed())[0].spec
    strict = Env(lambda w, _s: bare[w][1], {"w1": BOUNDS, "w2": BOUNDS}, catalog, ledger, None, require_funding=True)
    run = evaluate(strict, spec, "w2", stage="reference", fold="f")
    assert (run.status, run.trial_id, run.done) == ("no_data", None, False)
    assert run.reason is not None and "does not cover" in run.reason
    assert run.json()["sr_net"] is None and run.off_share is None
    assert rows(ledger) == []
    assert missing_data(spec, bare["w2"][1], require_funding=False) == ()  # momentum itself reads prices only
    funded = pairs["w2"][1]
    assert missing_data(spec, funded, require_funding=True) == ()
    funding_spec = plan(
        listed(
            ingredients=[
                {
                    "id": "fb",
                    "source": "derivatives",
                    "space": "funding_basis",
                    "params": {"window": 20, "quantile": 0.7},
                    "struct": STRUCT,
                }
            ]
        )
    )[0].spec
    assert missing_data(funding_spec, bare["w2"][1], require_funding=False) != ()  # its own input is missing
    both = combination((spec, funding_spec), Combiner(kind="equal"))
    assert missing_data(both, bare["w2"][1], require_funding=False) != ()  # a combination needs every ingredient's


# --- t5fix1: an ingredient without data is recorded and the pre-check goes on ---


def test_an_ingredient_without_data_is_ineligible_and_the_pre_check_goes_on(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    catalog, ledger = env
    funding = {
        "id": "dv-fb",
        "source": "derivatives",
        "space": "funding_basis",
        "params": {"window": 20, "quantile": 0.7},
        "struct": STRUCT,
        "axes": ["window"],
    }
    plist = listed(ingredients=[funding, momentum("px-mom", "price", 48)])
    bare = Env(lambda _w, _s: panels[1], {"w1": BOUNDS, "w2": BOUNDS}, catalog, ledger, None)  # no funding column
    result = run_precheck(bare, plist, prior_n=0, trial=False)
    first, second = cast(list[dict[str, object]], result["ingredients"])
    assert first["eligible"] is False
    windows = cast(dict[str, dict[str, object]], first["windows"])
    assert {w: (r["status"], r["trial_id"]) for w, r in windows.items()} == {
        "w1": ("no_data", None),
        "w2": ("no_data", None),
    }
    assert all("not evaluated" in str(r) for r in cast(list[object], first["reasons"]))
    assert cast(dict[str, dict[str, object]], second["windows"])["w2"]["status"] == "done"  # the next one ran
    stored = rows(ledger)
    assert stored and all(":dv-fb:" not in fold for _, fold, _ in stored)  # no trial without data
    failures = cast(list[dict[str, object]], result["failures"])
    assert (failures[0]["type"], failures[0]["subject"]) == ("ingredient_no_data", "dv-fb")
    assert "weak_ingredient" not in [f["type"] for f in failures if f["subject"] == "dv-fb"]
    # the pooled N counts the planned specs, the ones without data too (conservative: N only grows)
    assert section(result, "trials")["spec_units"] == planned_trials(plist, plan(plist)) - len(plist.combiners)
    # review (t5fix1): the ledger rows are the trials written, not the planned ones
    assert section(result, "trials")["ledger_rows"] == len(stored)


def test_a_neighbour_without_data_takes_the_ingredients_eligibility() -> None:
    good = {"w1": run_of("w1", GOOD), "w2": run_of("w2", GOOD)}
    blank = Run("w1", None, "no_data", "w1: the panel does not cover ['x']", np.zeros(0), np.zeros(0), 0.0)
    reasons = eligibility(good, [("a+1", {"w1": blank, "w2": run_of("w2", GOOD)})])
    assert reasons == ["w1: neighbour a+1 not evaluated (w1: the panel does not cover ['x'])"]
    listed_ = listed()
    planned = plan(listed_)
    result = IngredientResult(planned[0], good, (("a+1", {"w1": blank, "w2": good["w2"]}),), False, tuple(reasons))
    found = failures(listed_, [result], Selection((), (), (), ()), None)
    assert found[0]["type"] == "ingredient_no_data"


# --- c3fix2: a registered re-run supersedes the pre-check it repeats (ADR-080 addendum 2) ---


def test_a_re_run_supersedes_the_pre_check_it_repeats() -> None:
    """The original record judged with the code before funding_rule 2: only the re-run counts in what is summed
    over records (area batches, calibration points); a trial record never supersedes anything."""
    from quant_research.search.precheck import superseded_by

    original = {"precheck_id": "t5-r1", "trial": False}
    rerun = {"precheck_id": "t5-r1b", "trial": False, "rerun_of": "t5-r1"}
    trial = {"precheck_id": "x", "trial": True, "rerun_of": "other"}
    assert superseded_by([original, rerun, trial]) == {"t5-r1": "t5-r1b"}
    assert superseded_by([original]) == {}
    with pytest.raises(PrecheckError, match="two re-runs"):
        superseded_by([original, rerun, {"precheck_id": "t5-r1c", "trial": False, "rerun_of": "t5-r1"}])
