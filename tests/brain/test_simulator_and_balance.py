import dataclasses

import pytest

from quant_research.brain.balance import (
    FunnelFacts,
    IncompleteRun,
    OtherFacts,
    Side,
    funnel_facts,
    judge,
    table,
    to_markdown,
    wilson_upper,
)
from quant_research.brain.decisions import CloseRule
from quant_research.brain.simulator import (
    AllocationOutcome,
    Arm,
    CloseOutcome,
    FamilyWorld,
    World,
    compare_allocations,
    compare_closing,
    norm_cdf,
    norm_ppf,
    recommend_allocation,
    recommend_closing,
    simulate,
    simulate_closing,
    split_budget,
    threshold_rule,
    validator_pass_prob,
)

WORLD = World(
    candidates=60,
    alpha_share=0.1,
    alpha_sr=0.15,
    estimate_noise=0.04,
    selection_bias=0.03,
    holdout_days=700,
    alpha_over_k=0.0025,
)


def test_normal_helpers() -> None:
    assert norm_ppf(0.975) == pytest.approx(1.959964, abs=1e-5)
    assert norm_ppf(0.0025) == pytest.approx(-2.807034, abs=1e-5)
    assert norm_cdf(norm_ppf(0.3)) == pytest.approx(0.3, abs=1e-8)
    with pytest.raises(ValueError):
        norm_ppf(1.0)


def test_validator_power_matches_the_known_bar() -> None:
    # daily SR 0.106 on 700 days is about the 50 % point of a one-sided test at 0.0025 (diagnosis 2026-11-25)
    assert validator_pass_prob(0.106, WORLD) == pytest.approx(0.5, abs=0.02)
    assert validator_pass_prob(0.0, WORLD) == pytest.approx(0.0025, abs=1e-6)


def test_simulator_compares_rules_and_is_seeded() -> None:
    loose = simulate(WORLD, threshold_rule(0.0), queries=20, runs=200, seed=3)
    strict = simulate(WORLD, threshold_rule(0.15), queries=20, runs=200, seed=3)
    assert simulate(WORLD, threshold_rule(0.15), queries=20, runs=200, seed=3) == strict
    assert strict.queries_used < loose.queries_used
    assert strict.discoveries_per_query is not None and loose.discoveries_per_query is not None
    assert strict.discoveries_per_query > loose.discoveries_per_query
    nothing = World(60, 0.0, 0.15, 0.04, 0.03, 700, 0.0025)
    assert simulate(nothing, threshold_rule(0.0), queries=20, runs=50, seed=1).passed_true == 0


def rows(n_rep: int, fp_reps: set[int], complete_alpha: int) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for r in range(n_rep):
        out.append(
            {
                "alpha": "none",
                "rep": r,
                "stages": {"candidate": r in fp_reps, "validated": False},
                "role": "null",
                "z": 0.0,
            }
        )
    for r in range(10):
        out.append(
            {
                "alpha": "cross",
                "rep": r,
                "role": "expressible",
                "z": 6.0,
                "oracle_pass": True,
                "stages": {"candidate": r < 4, "validated": r < complete_alpha},
                "insufficient": r == 3,
            }
        )
    return out


def test_funnel_facts_refuses_incomplete_runs_and_reads_complete_ones() -> None:
    rs = rows(111, {4, 7}, 2)
    with pytest.raises(IncompleteRun):
        funnel_facts(rs, complete=False, expected_rows=len(rs))
    with pytest.raises(IncompleteRun):
        funnel_facts(rs[:-1], complete=True, expected_rows=len(rs))
    f = funnel_facts(rs, complete=True, expected_rows=len(rs))
    assert f.final_fp_upper == pytest.approx(wilson_upper(0, 111))
    assert f.candidate_fp_upper == pytest.approx(wilson_upper(2, 111))
    assert f.recovery_vs_oracle == pytest.approx(0.2)
    assert f.undetermined_share == pytest.approx(1 / 6)  # 4 planted + 2 null candidates, 1 undetermined


def test_wilson_reference_values() -> None:
    assert wilson_upper(0, 111) == pytest.approx(0.0335, abs=5e-4)
    assert wilson_upper(1, 111) == pytest.approx(0.0493, abs=5e-4)
    assert wilson_upper(0, 0) is None


def test_balance_table_statuses() -> None:
    f = FunnelFacts(final_fp_upper=0.03, candidate_fp_upper=0.2, recovery_vs_oracle=0.3, undetermined_share=0.1)
    limits = {"의심.weak": 0.95, "의심.strong": 0.5, "찾는 눈.weak": 0.8, "찾는 눈.strong": 0.1}
    t = {r.capability: r for r in table(f, OtherFacts(), limits)}
    assert t["의심"].status == "too_strong"  # 1 - recovery = 0.7 > 0.5: doubt throws real alphas away
    assert t["찾는 눈"].status == "too_weak"
    assert t["사고력"].status == "unmeasured"
    assert t["메타인지"].status == "no_limit"
    md = to_markdown(list(t.values()))
    assert "| 의심 |" in md and "과함" in md and "미측정" in md
    assert judge(Side("a", 0.5, 0.4), Side("b", 0.1, 0.2)) == "ok"


# ---------------------------------------------------------------- closing rules and budget allocation

FAMILIES = FamilyWorld(
    families=40,
    alpha_share=0.2,
    find_prob_alpha=0.15,
    false_candidate_prob=0.01,
    undetermined_prob=0.05,
    detectable_sr=0.1,
    power=0.8,
    max_batches=40,
)


def close_rule(min_batches: int, max_undetermined: float = 0.5) -> CloseRule:
    return CloseRule(
        min_batches=min_batches, min_power=0.8, max_detectable_sr=0.12, max_undetermined_share=max_undetermined
    )


def test_early_closing_saves_batches_but_throws_alphas_away() -> None:
    out = compare_closing(FAMILIES, {"early": close_rule(2), "late": close_rule(25)}, runs=30, seed=5)
    early, late = out["early"], out["late"]
    assert early.batches < late.batches
    assert early.lost_alpha_share is not None and late.lost_alpha_share is not None
    assert early.lost_alpha_share > late.lost_alpha_share
    assert early.null_closed > 0 and early.alpha_families == late.alpha_families  # same worlds for both rules
    assert compare_closing(FAMILIES, {"early": close_rule(2)}, runs=30, seed=5)["early"] == early
    # the recommendation respects the lost-alpha cap: early is faster per batch but loses too many
    assert recommend_closing(out, max_lost_alpha_share=late.lost_alpha_share) == "late"
    assert recommend_closing(out, max_lost_alpha_share=1.0) == max(
        out, key=lambda k: out[k].discoveries_per_100_batches or 0.0
    )
    assert recommend_closing(out, max_lost_alpha_share=-0.1) is None


def test_closing_never_fires_without_power_or_with_too_many_undetermined_batches() -> None:
    no_power = dataclasses.replace(FAMILIES, detectable_sr=None)
    assert simulate_closing(no_power, close_rule(2), runs=10, seed=1).alpha_closed == 0
    assert simulate_closing(no_power, close_rule(2), runs=10, seed=1).null_closed == 0
    foggy = dataclasses.replace(FAMILIES, undetermined_prob=1.0)  # no batch can be judged
    fog = simulate_closing(foggy, close_rule(2, max_undetermined=0.2), runs=10, seed=1)
    assert fog.null_closed == 0 and fog.alpha_closed == 0 and fog.alpha_found == 0
    assert fog.batches == 10 * 40 * 40  # every family runs to its time box


def test_split_budget_is_exact_and_validated() -> None:
    assert split_budget([1, 1, 1], 10) == [4, 3, 3]
    assert sum(split_budget([0.4, 0.35, 0.25], 97)) == 97
    assert split_budget([0, 1], 5) == [0, 5]
    with pytest.raises(ValueError):
        split_budget([0, 0], 5)
    with pytest.raises(ValueError):
        split_budget([1, -1], 5)


def test_allocation_comparison_prefers_the_arm_with_more_alpha() -> None:
    arms = [Arm("hypothesis", 0.3, 0.1), Arm("bandit", 0.05, 0.1)]
    out = compare_allocations(
        arms, {"hyp-heavy": [0.8, 0.2], "even": [0.5, 0.5], "bandit-heavy": [0.2, 0.8]}, budget=40, runs=400, seed=2
    )
    assert out["hyp-heavy"].batches == {"hypothesis": 32, "bandit": 8}
    assert out["hyp-heavy"].mean_discoveries > out["even"].mean_discoveries > out["bandit-heavy"].mean_discoveries
    assert recommend_allocation(out) == "hyp-heavy"
    assert recommend_allocation({}) is None
    with pytest.raises(ValueError):
        compare_allocations(arms, {"bad": [1.0]}, budget=40, runs=1, seed=0)


# ---------------------------------------------------------------- review follow-up: runs and ties


@pytest.mark.parametrize("runs", [0, -1])
def test_simulations_refuse_runs_below_one(runs: int) -> None:
    with pytest.raises(ValueError, match="runs"):
        simulate_closing(FAMILIES, close_rule(2), runs=runs, seed=0)
    with pytest.raises(ValueError, match="runs"):
        compare_closing(FAMILIES, {"a": close_rule(2)}, runs=runs, seed=0)
    with pytest.raises(ValueError, match="runs"):  # no rule to compare: compare_closing must check by itself
        compare_closing(FAMILIES, {}, runs=runs, seed=0)
    with pytest.raises(ValueError, match="runs"):
        compare_allocations([Arm("a", 0.5, 0.5)], {"x": [1.0]}, budget=10, runs=runs, seed=0)


def close_outcome(per_100: float, batches: int, lost: float = 0.0) -> CloseOutcome:
    return CloseOutcome(batches, 10, 1, 0, 0, 0, per_100, lost)


def test_recommend_closing_breaks_ties_by_batches_then_name() -> None:
    same_rate = {"b": close_outcome(2.0, 500), "a": close_outcome(2.0, 400), "c": close_outcome(1.0, 100)}
    assert recommend_closing(same_rate, max_lost_alpha_share=0.1) == "a"  # fewer batches at the same rate
    full_tie = {"zeta": close_outcome(2.0, 400), "alpha": close_outcome(2.0, 400)}
    assert recommend_closing(full_tie, max_lost_alpha_share=0.1) == "alpha"
    # the cap is inclusive and a faster rule over the cap is skipped
    capped = {"fast": close_outcome(9.0, 100, lost=0.2), "ok": close_outcome(1.0, 900, lost=0.1)}
    assert recommend_closing(capped, max_lost_alpha_share=0.1) == "ok"


def test_recommend_allocation_breaks_ties_by_name() -> None:
    def out(mean: float) -> AllocationOutcome:
        return AllocationOutcome({"x": 10}, mean, mean * 10)

    assert recommend_allocation({"b": out(1.5), "a": out(1.5), "c": out(1.0)}) == "a"
    assert recommend_allocation({"b": out(1.6), "a": out(1.5)}) == "b"
