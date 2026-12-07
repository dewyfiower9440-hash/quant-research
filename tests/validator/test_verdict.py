"""Phase 5 step 8: the holdout decision rule — bootstrap SE, H0 SR<=0 at alpha/k, c * SR_in floor, stress gates,
break-even cost multiple; null rejection rate ~ alpha; deterministic for a seed."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TypedDict

import numpy as np
import pytest

from quant_research.validator.verdict import (
    DecisionRule,
    bootstrap_sr,
    breakeven_cost_multiple,
    decide,
    sharpe,
    sr_test,
    stationary_bootstrap_indices,
)


class _Active(TypedDict):
    entries: float
    mean_exposure: float


ACTIVE: _Active = {"entries": 200, "mean_exposure": 0.5}  # a holdout run that clearly traded
# ADR-076: a lag stress must be significant too (addendum 3: p < 0.05); these are p-values that are
OK_P: dict[str, float | None] = {"lag+1": 0.0005, "lagx2": 0.0005}
OLD_RULE_HASH = "9755de81269ab9340f2a49378b2700080cadb21e10b23b2f822f1a8bdc87ad5c"  # ADR-042 v2 (sign only)
B_RULE_HASH = "6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f"  # ADR-076 addendum 2 (option B)


def series_with_sr(sr: float, n: int = 700, seed: int = 21) -> np.ndarray:
    """Daily pnl whose sample SR (ddof 1) is `sr` up to rounding: standardised noise, scaled and shifted."""
    z = np.random.default_rng(seed).standard_normal(n)
    z = (z - z.mean()) / z.std(ddof=1)
    return 0.01 * z + 0.01 * sr


def test_rule_is_hashed_and_validated() -> None:
    r = DecisionRule()
    assert r.alpha_per_query == pytest.approx(0.0025) and len(r.hash()) == 64
    assert DecisionRule(c=0.4).hash() != r.hash()
    with pytest.raises(ValueError):
        DecisionRule(k=0)


def test_stationary_bootstrap_blocks_wrap_and_are_deterministic() -> None:
    rng = np.random.default_rng(1)
    idx = stationary_bootstrap_indices(50, 5, 100, rng)
    assert idx.shape == (100, 50) and idx.min() >= 0 and idx.max() < 50
    # within a block the index advances by one (mod n)
    steps = (idx[:, 1:] - idx[:, :-1]) % 50
    assert np.mean(steps == 1) > 0.6  # mean block length 5 -> ~80 % continuations
    x = np.sin(np.arange(200) * 0.3) * 0.01 + 0.002
    a = bootstrap_sr(x, DecisionRule(bootstrap_reps=300, seed=3))
    b = bootstrap_sr(x, DecisionRule(bootstrap_reps=300, seed=3))
    assert np.array_equal(a, b) and a.shape == (300,)


def test_hand_cases_strong_signal_passes_and_noise_fails() -> None:
    rng = np.random.default_rng(2)
    strong = 0.01 + 0.01 * rng.standard_normal(700)  # SR ~ 1 per day: unambiguous
    noise = 0.01 * rng.standard_normal(700)
    rule = DecisionRule(bootstrap_reps=500)
    t_strong, t_noise = sr_test(strong, rule), sr_test(noise, rule)
    assert t_strong.reject and t_strong.p_value < rule.alpha_per_query and t_strong.se > 0
    assert not t_noise.reject
    stresses = {"cost x2": 0.5, "cost x3": 0.3, "lag+1": 0.6, "lagx2": 0.4}
    v = decide(strong, in_sample_sr=0.8, rule=rule, stressed_sr=stresses, stressed_p=OK_P, breakeven=7.5, **ACTIVE)
    assert v.passed and v.reasons == () and v.detail["breakeven_cost_multiple"] == 7.5
    assert v.detail["rule_hash"] == rule.hash() and v.detail["days"] == 700
    bad = decide(noise, in_sample_sr=0.8, rule=rule, stressed_sr=stresses, **ACTIVE)
    assert not bad.passed and any(r.startswith("H0") for r in bad.reasons)


def test_stressed_p_is_recorded_as_given_and_only_the_lag_stresses_are_judged_by_it() -> None:
    """ADR-076: the stress p-values go into the detail as given (decision 2). Since addendum 2 (option B) a lag
    stress must also reject H0 at alpha / k; a cost stress is still judged by its sign alone."""
    rng = np.random.default_rng(5)
    strong = 0.01 + 0.01 * rng.standard_normal(700)
    rule = DecisionRule(bootstrap_reps=400)
    ok = {"cost x2": 0.5, "cost x3": 0.3, "lag+1": 0.6, "lagx2": 0.4}
    ps: dict[str, float | None] = {"cost x2": 0.001, "cost x3": 0.9, **OK_P}
    v = decide(strong, in_sample_sr=0.1, rule=rule, stressed_sr=ok, stressed_p=ps, **ACTIVE)
    assert v.passed and v.reasons == ()  # cost x3 at p 0.9 decides nothing
    assert v.detail["stressed_p"] == ps and v.detail["stressed_p"] is not ps  # a copy
    plain = decide(strong, in_sample_sr=0.1, rule=rule, stressed_sr=ok, **ACTIVE)
    assert "stressed_p" not in plain.detail  # a caller that gives none keeps the detail's shape (and cannot pass)


def test_a_lag_stress_must_be_significant_at_its_own_level() -> None:
    """ADR-076 addendum 3 (C4(0.25), user decision 2026-12-07): each lag stress needs p < 0.05 (the comparison of
    `sr_test`). A positive stress SR is not enough; a p that is missing, not finite or not below 0.05 fails."""
    rng = np.random.default_rng(5)
    strong = 0.01 + 0.01 * rng.standard_normal(700)
    rule = DecisionRule(bootstrap_reps=400)
    a = rule.lag_stress_alpha
    assert a is not None and a == 0.05
    ok = {"cost x2": 0.5, "cost x3": 0.3, "lag+1": 0.6, "lagx2": 0.4}

    def run(ps: Mapping[str, float | None] | None, r: DecisionRule = rule) -> tuple[bool, tuple[str, ...]]:
        v = decide(strong, in_sample_sr=0.1, rule=r, stressed_sr=ok, stressed_p=ps, **ACTIVE)
        return v.passed, v.reasons

    assert run({"lag+1": math.nextafter(a, 0.0), "lagx2": 0.0005}) == (True, ())  # just below: passes
    assert run({"lag+1": 0.01, "lagx2": 0.04}) == (True, ())  # option B would fail both (p >= alpha / k)
    assert run({"lag+1": a, "lagx2": 0.0005}) == (  # equal is not below
        False,
        ("stress lag+1: SR not significant at alpha=0.05 (p=0.0500)",),
    )
    passed, reasons = run({"lag+1": 0.0005, "lagx2": 0.29})
    assert not passed and reasons == ("stress lagx2: SR not significant at alpha=0.05 (p=0.2900)",)
    # review: the brain reads validator reasons by their words; a batch failing only here is a lag-stress failure
    from quant_research.brain.failure_types import ExtraEvidence, classify_batch

    evidence = ExtraEvidence(validator_reasons=reasons, validated=False)
    found = classify_batch("candidate", {}, evidence, direction_share_min=0.5)
    assert [f.fine for f in found] == ["validator_lag_stress"]
    for missing in ({"lag+1": 0.0005}, {"lag+1": 0.0005, "lagx2": None}, {"lag+1": 0.0005, "lagx2": math.nan}, None):
        passed, reasons = run(missing)
        assert not passed and any(r.startswith("stress lagx2: SR not significant") for r in reasons), missing
    assert len(run(None)[1]) == 2  # no p at all: both lag stresses fail, each named once
    # a stress whose SR is not positive keeps the reason it always had, once
    weak = {**ok, "lag+1": -0.03}
    v = decide(strong, 0.1, rule, stressed_sr=weak, stressed_p={"lag+1": 0.78, "lagx2": 0.0005}, **ACTIVE)
    assert v.reasons == ("stress lag+1: SR not maintained (-0.03)",)
    # the rule of ADR-042 (sign only), for comparisons: another hash, never the validator's registered rule
    sign_only = DecisionRule(bootstrap_reps=400, lag_stress_alpha=None, lag_retention=0.0)
    assert run(None, sign_only) == (True, ()) and sign_only.hash() != rule.hash()
    # option B of addendum 2 is the same machinery at alpha / k and no retention: the short-lived signal fails it
    option_b = DecisionRule(bootstrap_reps=400, lag_stress_alpha=rule.alpha_per_query, lag_retention=0.0)
    assert run({"lag+1": 0.01, "lagx2": 0.04}, option_b)[0] is False


def test_a_lag_stress_must_keep_a_quarter_of_the_holdout_sr() -> None:
    """ADR-076 addendum 3: SR_lag >= 0.25 x SR_holdout (the base point estimate), on both lag stresses; equal
    passes. The base SR is the one `decide` computes, so the boundary is built from `sharpe` of the same pnl."""
    pnl = series_with_sr(0.2)
    rule = DecisionRule(bootstrap_reps=400)
    assert rule.lag_retention == 0.25
    edge = rule.lag_retention * sharpe(pnl)

    def run(lag1: float, lag2: float) -> tuple[bool, tuple[str, ...]]:
        stresses = {"cost x2": 0.1, "cost x3": 0.05, "lag+1": lag1, "lagx2": lag2}
        v = decide(pnl, 0.1, rule, stressed_sr=stresses, stressed_p=OK_P, **ACTIVE)
        return v.passed, v.reasons

    assert run(edge, edge) == (True, ())  # exactly a quarter: kept
    passed, reasons = run(edge, math.nextafter(edge, 0.0))
    assert not passed and len(reasons) == 1 and reasons[0].startswith("stress lagx2: SR ")
    assert "below 0.25 x the holdout SR" in reasons[0]
    from quant_research.brain.failure_types import ExtraEvidence, classify_batch

    evidence = ExtraEvidence(validator_reasons=reasons, validated=False)
    found = classify_batch("candidate", {}, evidence, direction_share_min=0.5)
    assert [f.fine for f in found] == ["validator_lag_stress"]
    no_ratio = DecisionRule(bootstrap_reps=400, lag_retention=0.0)  # off: only sign and significance
    tiny = {"cost x2": 0.1, "cost x3": 0.05, "lag+1": 0.001, "lagx2": 0.001}
    assert decide(pnl, 0.1, no_ratio, stressed_sr=tiny, stressed_p=OK_P, **ACTIVE).passed


def test_the_retention_needs_a_positive_holdout_sr() -> None:
    """A holdout SR that is not positive gives no ratio to keep: every lag stress fails (the base test fails too)."""
    pnl = series_with_sr(-0.05)
    v = decide(pnl, 0.1, DecisionRule(bootstrap_reps=400), stressed_sr=OK_STRESS, stressed_p=OK_P, **ACTIVE)
    lag = [r for r in v.reasons if r.startswith("stress lag")]
    assert not v.passed and len(lag) == 2 and all("holdout SR" in r for r in lag)


def test_the_one_bar_leak_that_passed_the_sign_rule_fails() -> None:
    """The v1 M2 lookahead case rep 0 (docs/measurements/2026-12-05-m1c-m2-verdict.md:106): leaked holdout SR 0.240,
    lag+1 +0.062, lag x2 +0.048. Its stress p-values were not recorded; these are the normal approximations
    (1 - Phi(SR sqrt(700))) used in the adr076rev review. The sign rule of ADR-042 passed it."""
    pnl = series_with_sr(0.24)
    stresses = {"cost x2": 0.22, "cost x3": 0.21, "lag+1": 0.062, "lagx2": 0.048}
    ps: dict[str, float | None] = {"cost x2": 0.0005, "cost x3": 0.0005, "lag+1": 0.0505, "lagx2": 0.102}
    rule = DecisionRule(bootstrap_reps=400)
    v = decide(pnl, 0.158, rule, stressed_sr=stresses, stressed_p=ps, **ACTIVE)
    assert not v.passed
    assert v.reasons == (
        "stress lag+1: SR not significant at alpha=0.05 (p=0.0505)",
        "stress lagx2: SR not significant at alpha=0.05 (p=0.1020)",
    )
    sign_only = DecisionRule(bootstrap_reps=400, lag_stress_alpha=None, lag_retention=0.0)
    assert decide(pnl, 0.158, sign_only, stressed_sr=stresses, stressed_p=ps, **ACTIVE).passed  # the old gap
    ratio_only = DecisionRule(bootstrap_reps=400, lag_stress_alpha=None)  # C3(0.25): caught by lag x2 alone
    caught = decide(pnl, 0.158, ratio_only, stressed_sr=stresses, stressed_p=ps, **ACTIVE)
    assert [r.split(":")[0] for r in caught.reasons] == ["stress lagx2"]


def test_a_short_lived_real_signal_passes() -> None:
    """A real alpha whose edge fades after a day or two (a 5-bar reversion): holdout SR 0.16, lag+1 0.10 (p 0.01),
    lag x2 0.06 (p 0.04). It keeps more than a quarter and stays significant at 0.05: it passes. Option B (p <
    alpha / k on both lags) failed such signals (32 -> 5 on the M4b-off rows, adr076rev)."""
    pnl = series_with_sr(0.16)
    stresses = {"cost x2": 0.13, "cost x3": 0.1, "lag+1": 0.10, "lagx2": 0.06}
    ps: dict[str, float | None] = {"cost x2": 0.0005, "cost x3": 0.004, "lag+1": 0.01, "lagx2": 0.04}
    v = decide(pnl, 0.2, DecisionRule(bootstrap_reps=400), stressed_sr=stresses, stressed_p=ps, **ACTIVE)
    assert v.passed and v.reasons == ()


def test_the_rule_hash_names_the_lag_stress_of_addendum_3() -> None:
    rule = DecisionRule()
    assert rule.stress_version == 4 and rule.lag_stress_alpha == 0.05 and rule.lag_retention == 0.25
    assert rule.hash() not in (OLD_RULE_HASH, B_RULE_HASH)  # the registered rule changed again (addendum 3)
    for old in (2, 3):
        with pytest.raises(ValueError, match="stress_version"):
            DecisionRule(stress_version=old)
    for alpha in (0.0, 1.0, -0.1):
        with pytest.raises(ValueError):
            DecisionRule(lag_stress_alpha=alpha)
    for r in (-0.01, 1.01, math.nan):
        with pytest.raises(ValueError):
            DecisionRule(lag_retention=r)


def test_shrinkage_floor_and_stress_gates_are_each_sufficient_to_fail() -> None:
    rng = np.random.default_rng(5)
    strong = 0.01 + 0.01 * rng.standard_normal(700)
    rule = DecisionRule(bootstrap_reps=400)
    sr = sharpe(strong)
    ok = {"cost x2": 0.5, "cost x3": 0.3, "lag+1": 0.6, "lagx2": 0.4}
    floor = decide(strong, in_sample_sr=sr / rule.c + 0.01, rule=rule, stressed_sr=ok, stressed_p=OK_P, **ACTIVE)
    assert floor.passed is False and len(floor.reasons) == 1  # the shrinkage floor alone
    missing_lag = {k: v for k, v in ok.items() if k != "lagx2"}
    v = decide(strong, in_sample_sr=sr, rule=rule, stressed_sr=missing_lag, stressed_p=OK_P, **ACTIVE)
    assert not v.passed and v.reasons == ("stress lagx2: SR not maintained (None)",)
    negative_cost = {**ok, "cost x3": -0.1}
    assert not decide(strong, in_sample_sr=sr, rule=rule, stressed_sr=negative_cost, stressed_p=OK_P, **ACTIVE).passed
    lenient = DecisionRule(bootstrap_reps=400, fail_on_cost_stress=False)
    assert decide(strong, in_sample_sr=sr, rule=lenient, stressed_sr=negative_cost, stressed_p=OK_P, **ACTIVE).passed


def test_null_rejection_rate_matches_alpha() -> None:
    rng = np.random.default_rng(11)
    rule = DecisionRule(alpha=0.05, k=1, bootstrap_reps=300, block_len=3)
    n_series = 300
    rejections = sum(sr_test(0.01 * rng.standard_normal(120), rule).reject for _ in range(n_series))
    rate = rejections / n_series
    half = 2.5 * math.sqrt(0.05 * 0.95 / n_series)  # ~0.031
    assert 0.05 - half <= rate <= 0.05 + half + 0.02  # one-sided bootstrap test: no gross anti-conservatism


def test_breakeven_cost_multiple_by_bisection() -> None:
    assert breakeven_cost_multiple(lambda m: 1.0 - 0.2 * m) == pytest.approx(5.0, abs=1e-6)
    assert breakeven_cost_multiple(lambda m: -1.0) is None  # already negative at 1x
    assert breakeven_cost_multiple(lambda m: 1.0) is None  # still positive at 50x: reported as > 50
    assert math.isnan(sharpe(np.array([1.0])))


OK_STRESS = {"cost x2": 0.5, "cost x3": 0.3, "lag+1": 0.6, "lagx2": 0.4}


@pytest.mark.parametrize(
    ("pnl_days", "active_days", "entries", "exposure", "why"),
    [
        (700, 10, 200, 0.5, "active pnl days"),  # 10 days with pnl: the sparse case that passed 33 % of nulls
        (700, 700, 12, 0.5, "entries"),
        (700, 700, 200, 0.01, "mean gross exposure"),
        (400, 400, 200, 0.5, "holdout days"),  # shorter than the calibrated 600 days (ADR-042 addendum)
    ],
)
def test_preconditions_make_a_verdict_insufficient_instead_of_a_spent_query(
    pnl_days: int, active_days: int, entries: int, exposure: float, why: str
) -> None:
    """ADR-042 (v2.2 A2): the SR test is anti-conservative on sparse or short pnl (measured 0.05-0.33 false
    positives at a nominal 0.0025); such a holdout gives no verdict and spends no query."""
    rng = np.random.default_rng(3)
    pnl = np.zeros(pnl_days)
    days = rng.choice(pnl_days, active_days, replace=False)
    pnl[days] = 0.02 + 0.01 * rng.standard_normal(active_days)  # strongly positive where active
    rule = DecisionRule(bootstrap_reps=300)
    v = decide(pnl, 0.1, rule, stressed_sr=OK_STRESS, entries=entries, mean_exposure=exposure)
    assert v.insufficient and not v.passed and any(why in r for r in v.reasons)
    assert v.detail["insufficient"] is True and v.detail["rule_hash"] == DecisionRule(bootstrap_reps=300).hash()


def test_unknown_trades_or_exposure_are_insufficient() -> None:
    pnl = 0.01 + 0.01 * np.random.default_rng(4).standard_normal(700)
    v = decide(pnl, 0.1, DecisionRule(bootstrap_reps=300), stressed_sr=OK_STRESS, entries=None, mean_exposure=None)
    assert v.insufficient and len(v.reasons) == 2


def test_psr_is_a_separate_gate_with_its_own_reason() -> None:
    """The skew/kurtosis-aware PSR must reject too (ADR-042). Measured: at these lengths the block bootstrap is
    almost always the stricter of the two (1 boundary case in 240 skewed series), so PSR is a second, independent
    guard; here both fail on noise and the PSR reason is reported separately."""
    noise = 0.01 * np.random.default_rng(8).standard_normal(700)
    with_psr = decide(noise, 0.0, DecisionRule(bootstrap_reps=300), stressed_sr=OK_STRESS, **ACTIVE)
    without = decide(noise, 0.0, DecisionRule(bootstrap_reps=300, require_psr=False), stressed_sr=OK_STRESS, **ACTIVE)
    assert any(r.startswith("PSR") for r in with_psr.reasons)
    assert not any(r.startswith("PSR") for r in without.reasons) and any(r.startswith("H0") for r in without.reasons)
    assert 0.0 <= float(str(with_psr.detail["psr"])) <= 1.0


@pytest.mark.parametrize("kind", ["dense", "t3", "ar0.3", "active50"])
def test_false_positive_rate_on_null_pnl_stays_near_alpha(kind: str) -> None:
    """A regression guard, not the calibration itself (that is docs/measurements/phase5-verdict-calibration.md at
    the production alpha/k): at alpha/k = 0.05 on 600-day null pnl the rate must stay within 1.5 x alpha plus the
    sampling error of 400 draws, and above a floor (a rule that never passes would be vacuous)."""
    rng = np.random.default_rng({"dense": 1, "t3": 2, "ar0.3": 3, "active50": 4}[kind])
    rule = DecisionRule(alpha=0.5, k=10, bootstrap_reps=200)
    n, sims, hits = 600, 400, 0
    for _ in range(sims):
        if kind == "dense":
            x = 0.01 * rng.standard_normal(n)
        elif kind == "t3":
            x = 0.01 * rng.standard_t(3, n)
        elif kind == "ar0.3":
            e = 0.01 * rng.standard_normal(n)
            x = np.empty(n)
            x[0] = e[0]
            for i in range(1, n):
                x[i] = 0.3 * x[i - 1] + e[i]
        else:
            x = np.where(rng.random(n) < 0.5, 0.01 * rng.standard_normal(n), 0.0)
        v = decide(x, 0.0, rule, stressed_sr=OK_STRESS, stressed_p=OK_P, **ACTIVE)
        hits += int(v.passed)
    rate = hits / sims
    tolerance = 2.5 * math.sqrt(0.05 * 0.95 / sims)  # sampling error of the estimate (~0.027)
    assert 0.01 <= rate <= 1.5 * rule.alpha_per_query + tolerance, rate
