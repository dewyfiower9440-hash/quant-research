"""Decision-rule simulator (decision, design v3.1 section 10: choose rules by simulation before registering them).

A synthetic stream of candidates, each with a TRUE daily SR (zero for most, positive for a few) and a noisy
in-sample estimate, is passed through a submission rule with a finite query budget. The validator is modelled
by its power: a one-sided test at alpha/k on `holdout_days` days passes with
P = 1 - Phi(z_crit - SR_true * sqrt(holdout_days)). The output compares rules by discoveries per query and false
passes. Numbers here are a skeleton to compare RULES, not a forecast of results. Pure (numpy only), seeded.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from quant_research.brain.decisions import AbsenceEvidence, CloseRule, closing


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_ppf(p: float) -> float:
    """Inverse normal CDF (Acklam's approximation, |error| < 1.2e-9)."""
    if not 0.0 < p < 1.0:
        raise ValueError("p must be in (0, 1)")
    a = (-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02, 1.383577518672690e02,
         -3.066479806614716e01, 2.506628277459239e00)  # fmt: skip
    b = (-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02, 6.680131188771972e01,
         -1.328068155288572e01)  # fmt: skip
    c = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00, -2.549732539343734e00,
         4.374664141464968e00, 2.938163982698783e00)  # fmt: skip
    d = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00, 3.754408661907416e00)
    lo = 0.02425
    if p < lo:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
        )
    if p > 1 - lo:
        return -norm_ppf(1 - p)
    q = p - 0.5
    r = q * q
    return (
        (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
        * q
        / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
    )


@dataclass(frozen=True, slots=True)
class World:
    candidates: int  # candidates reaching the submission decision over the horizon
    alpha_share: float  # share with a real alpha
    alpha_sr: float  # true daily SR of a real alpha
    estimate_noise: float  # sd of the in-sample SR estimate around the truth (daily SR units)
    selection_bias: float  # upward bias of the in-sample estimate (winner's curse), daily SR units
    holdout_days: int
    alpha_over_k: float  # 0.0025 (ADR-042), kept as an input for the record


@dataclass(frozen=True, slots=True)
class Outcome:
    submitted: int
    passed_true: int
    passed_false: int
    queries_used: int
    discoveries_per_query: float | None


Rule = Callable[[float, int], bool]  # (in-sample estimate, queries left) -> submit?


def validator_pass_prob(true_sr: float, world: World) -> float:
    z_crit = norm_ppf(1.0 - world.alpha_over_k)
    return 1.0 - norm_cdf(z_crit - true_sr * math.sqrt(world.holdout_days))


def simulate(world: World, rule: Rule, *, queries: int, runs: int, seed: int) -> Outcome:
    """Average over `runs` independent streams. Candidates arrive in random order; each may use one query."""
    rng = np.random.default_rng(seed)
    sub = pt = pf = used = 0
    for _ in range(runs):
        is_alpha = rng.random(world.candidates) < world.alpha_share
        truth = is_alpha.astype(np.float64) * world.alpha_sr
        est = truth + world.selection_bias + rng.normal(0.0, world.estimate_noise, world.candidates)
        left = queries
        for i in range(world.candidates):
            if left <= 0:
                break
            if not rule(float(est[i]), left):
                continue
            left -= 1
            sub += 1
            if rng.random() < validator_pass_prob(float(truth[i]), world):
                if is_alpha[i]:
                    pt += 1
                else:
                    pf += 1
        used += queries - left
    return Outcome(
        submitted=sub,
        passed_true=pt,
        passed_false=pf,
        queries_used=used,
        discoveries_per_query=(pt / used) if used else None,
    )


def threshold_rule(min_estimate: float) -> Rule:
    """Submit when the in-sample estimate is at least `min_estimate` (one family of rules to compare)."""
    return lambda est, _left: est >= min_estimate


# ---- closing rules (decisions.closing) compared on a synthetic market of families (v3.1 section 10) ----


@dataclass(frozen=True, slots=True)
class FamilyWorld:
    families: int  # families searched over the horizon
    alpha_share: float  # share of families that hold a real alpha
    find_prob_alpha: float  # per-batch probability an alpha family yields a candidate (funnel power)
    false_candidate_prob: float  # per-batch probability a null family yields a (false) candidate
    undetermined_prob: float  # per-batch probability a batch cannot be judged
    detectable_sr: float | None  # what the calibration set says the search would find (closing rule input)
    power: float
    max_batches: int  # time box per family: after this the family is left without a decision


@dataclass(frozen=True, slots=True)
class CloseOutcome:
    batches: int
    alpha_families: int
    alpha_found: int
    alpha_closed: int  # alpha families closed before they gave a candidate: real alphas thrown away
    null_closed: int  # null families closed: budget saved
    false_found: int
    discoveries_per_100_batches: float | None
    lost_alpha_share: float | None  # alpha_closed / alpha_families


def _check_runs(runs: int) -> None:
    """A comparison over no simulated world says nothing (and `runs = 0` divided by zero before)."""
    if runs < 1:
        raise ValueError(f"runs must be >= 1, got {runs}")


def simulate_closing(world: FamilyWorld, rule: CloseRule, *, runs: int, seed: int) -> CloseOutcome:
    """Each family is searched batch by batch until it gives a candidate, the closing rule closes it, or the
    time box ends. Same seed -> same stream for every rule (common random numbers), so rules differ only by
    their decisions."""
    _check_runs(runs)
    rng = np.random.default_rng(seed)
    batches = alpha_n = found = closed_a = closed_n = false_found = 0
    for _ in range(runs):
        is_alpha = rng.random(world.families) < world.alpha_share
        draws = rng.random((world.families, world.max_batches, 2))
        for f in range(world.families):
            alpha = bool(is_alpha[f])
            alpha_n += alpha
            p_cand = world.find_prob_alpha if alpha else world.false_candidate_prob
            und = 0
            for b in range(world.max_batches):
                batches += 1
                if draws[f, b, 0] < world.undetermined_prob:
                    und += 1
                elif draws[f, b, 1] < p_cand:
                    found += alpha
                    false_found += not alpha
                    break
                ev = AbsenceEvidence(world.detectable_sr, world.power, b + 1, 0, und / (b + 1))
                if closing(ev, rule)[0] == "close":
                    closed_a += alpha
                    closed_n += not alpha
                    break
    return CloseOutcome(
        batches=batches,
        alpha_families=alpha_n,
        alpha_found=found,
        alpha_closed=closed_a,
        null_closed=closed_n,
        false_found=false_found,
        discoveries_per_100_batches=100.0 * found / batches if batches else None,
        lost_alpha_share=closed_a / alpha_n if alpha_n else None,
    )


def compare_closing(
    world: FamilyWorld, rules: Mapping[str, CloseRule], *, runs: int, seed: int
) -> dict[str, CloseOutcome]:
    _check_runs(runs)  # also when `rules` is empty
    return {name: simulate_closing(world, r, runs=runs, seed=seed) for name, r in rules.items()}


def recommend_closing(outcomes: Mapping[str, CloseOutcome], *, max_lost_alpha_share: float) -> str | None:
    """Recommended candidate only (registration is a human ADR): the most discoveries per batch among rules that
    throw away at most `max_lost_alpha_share` of the real alphas; ties go to fewer batches. None if none
    qualifies (both sides of the balance principle: speed and lost alphas)."""
    ok = [
        (n, o)
        for n, o in outcomes.items()
        if o.lost_alpha_share is not None
        and o.lost_alpha_share <= max_lost_alpha_share
        and o.discoveries_per_100_batches is not None
    ]
    if not ok:
        return None
    return min(ok, key=lambda t: (-(t[1].discoveries_per_100_batches or 0.0), t[1].batches, t[0]))[0]


# ---- budget allocation across arms (hypotheses, bandit families) compared on a synthetic market ----


@dataclass(frozen=True, slots=True)
class Arm:
    name: str
    alpha_prob: float  # prior probability the arm holds an alpha
    find_prob: float  # per-batch probability of finding it when it is there


@dataclass(frozen=True, slots=True)
class AllocationOutcome:
    batches: dict[str, int]  # batches per arm for the budget
    mean_discoveries: float  # per run
    discoveries_per_100_batches: float


def split_budget(weights: Sequence[float], budget: int) -> list[int]:
    """Largest-remainder split of `budget` batches by non-negative weights (sum > 0)."""
    if budget < 0 or any(w < 0 for w in weights) or sum(weights) <= 0:
        raise ValueError("budget >= 0 and non-negative weights with a positive sum are required")
    total = sum(weights)
    raw = [w / total * budget for w in weights]
    out = [math.floor(x) for x in raw]
    order = sorted(range(len(raw)), key=lambda i: (-(raw[i] - out[i]), i))
    for i in order[: budget - sum(out)]:
        out[i] += 1
    return out


def compare_allocations(
    arms: Sequence[Arm], allocations: Mapping[str, Sequence[float]], *, budget: int, runs: int, seed: int
) -> dict[str, AllocationOutcome]:
    """Every allocation sees the same worlds (common random numbers): which arms hold an alpha and the uniform
    draws behind finding it are fixed per run."""
    _check_runs(runs)
    if budget <= 0:
        raise ValueError("budget must be positive")
    rng = np.random.default_rng(seed)
    present = rng.random((runs, len(arms))) < np.array([a.alpha_prob for a in arms])
    luck = rng.random((runs, len(arms)))
    out: dict[str, AllocationOutcome] = {}
    for name, w in allocations.items():
        if len(w) != len(arms):
            raise ValueError(f"allocation {name}: {len(w)} weights for {len(arms)} arms")
        n = split_budget(w, budget)
        p_find = np.array([1.0 - (1.0 - a.find_prob) ** k for a, k in zip(arms, n, strict=True)])
        hits = float((present & (luck < p_find)).sum())
        out[name] = AllocationOutcome(
            batches={a.name: k for a, k in zip(arms, n, strict=True)},
            mean_discoveries=hits / runs,
            discoveries_per_100_batches=100.0 * hits / (runs * budget),
        )
    return out


def recommend_allocation(outcomes: Mapping[str, AllocationOutcome]) -> str | None:
    """Recommended candidate only: the most discoveries; ties go to the name order (deterministic)."""
    if not outcomes:
        return None
    return min(outcomes.items(), key=lambda t: (-t[1].mean_discoveries, t[0]))[0]
