"""Conclusions with their power attached (metacognition, design v3.1 section 7; brain review section 2.6 item 2). Pure.

"No effect" is never written alone. A null result is stated as "an alpha of strength z >= X would have been found
with probability >= Y %" where X and Y come from planted-alpha detection counts (the funnel power harness or the
calibration set) and Y is the Wilson 95 % LOWER bound, so a small harness cannot overstate its power.

Strength is the harness's oracle z on the synthetic holdout (`funnel_power.Condition.z`). For a holdout of `days`
daily returns the same z is a daily Sharpe ratio of z / sqrt(days) (`z_to_daily_sr`), the unit of the closing rule
(`decisions.AbsenceEvidence.detectable_sr`).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import numpy.typing as npt

Z95 = 1.959963984540054
# Proposal only (design v3.1 section 18, B1): the power a "none found" statement should reach. Not registered:
# every function takes the power as an argument; this constant is never a default (ADR after the V1 verdict).
PROPOSED_POWER = 0.8


def wilson_interval(k: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """Wilson score interval of k successes in n trials; None when n == 0."""
    if n <= 0:
        return None
    if not 0 <= k <= n:
        raise ValueError(f"k must be in [0, n], got k={k}, n={n}")
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    lo = 0.0 if k == 0 else max(0.0, centre - half)  # exact ends: no rounding residue at 0 / n successes
    hi = 1.0 if k == n else min(1.0, centre + half)
    return lo, hi


def z_to_daily_sr(z: float, holdout_days: int) -> float:
    if holdout_days <= 0:
        raise ValueError("holdout_days must be positive")
    return z / math.sqrt(holdout_days)


@dataclass(frozen=True, slots=True)
class DetectionPoint:
    """Planted alphas of one strength: how many were found (reached the stage the statement is about)."""

    z: float
    found: int
    planted: int

    def __post_init__(self) -> None:
        if self.planted < 0 or not 0 <= self.found <= self.planted:
            raise ValueError(f"bad detection count {self.found}/{self.planted} at z={self.z}")


def detection_lower(p: DetectionPoint) -> float | None:
    iv = wilson_interval(p.found, p.planted)
    return None if iv is None else iv[0]


def pooled(points: Sequence[DetectionPoint]) -> list[DetectionPoint]:
    """One point per strength, counts summed (two runs at the same z are one larger sample), sorted by z."""
    acc: dict[float, tuple[int, int]] = {}
    for p in points:
        f, n = acc.get(p.z, (0, 0))
        acc[p.z] = (f + p.found, n + p.planted)
    return [DetectionPoint(z, f, n) for z, (f, n) in sorted(acc.items())]


def min_detectable_z(points: Sequence[DetectionPoint], *, power: float) -> float | None:
    """Smallest tested strength from which EVERY stronger tested strength has a Wilson lower bound >= `power`.

    Requiring all stronger points keeps a lucky weak point from claiming power the curve does not have. Points of
    the same strength are pooled first. None when no tested strength qualifies (the harness cannot support an
    absence statement at this power)."""
    if not 0.0 < power < 1.0:
        raise ValueError("power must be in (0, 1)")
    ordered = pooled(points)
    best: float | None = None
    for p in reversed(ordered):
        lo = detection_lower(p)
        if lo is None or lo < power:
            break
        best = p.z
    return best


Verdict = Literal["found", "absent_with_power", "undetermined"]


@dataclass(frozen=True, slots=True)
class PowerStatement:
    scope: str  # hypothesis id, family, dataset or cell the statement is about
    verdict: Verdict
    min_detectable_z: float | None
    power: float  # the requested power (the bound the statement guarantees)
    achieved_lower: float | None  # Wilson lower bound at min_detectable_z
    min_detectable_daily_sr: float | None
    text: str


def state(
    scope: str,
    *,
    found: int,
    points: Sequence[DetectionPoint],
    power: float,
    holdout_days: int | None,
) -> PowerStatement:
    """The conclusion of a search of `scope` that found `found` candidates, with the harness `points` behind it."""
    if found < 0:
        raise ValueError("found must be >= 0")
    mdz = min_detectable_z(points, power=power)
    lower = None
    if mdz is not None:
        lower = detection_lower(next(p for p in pooled(points) if p.z == mdz))
    sr = None if mdz is None or holdout_days is None else z_to_daily_sr(mdz, holdout_days)
    if found > 0:
        return PowerStatement(scope, "found", mdz, power, lower, sr, f"{scope}: 후보 {found}개 발견(없음 결론 아님)")
    if mdz is None or lower is None:
        tested = max((p.z for p in points), default=None)
        where = "시험한 강도 없음" if tested is None else f"시험한 최대 z={tested:g}에서도 하한 미달"
        return PowerStatement(
            scope, "undetermined", None, power, None, None,
            f"{scope}: 판정 불가 — 검정력 {power:.0%}를 보장하는 강도가 없다({where}). '없음'으로 쓰지 않는다",
        )  # fmt: skip
    sr_txt = "" if sr is None else f"(일 SR ≥ {sr:.3f})"
    return PowerStatement(
        scope, "absent_with_power", mdz, power, lower, sr,
        f"{scope}: 찾지 못함. z ≥ {mdz:g}{sr_txt}인 알파였다면 {lower:.0%} 이상 확률(Wilson 95% 하한)로 잡았을 것",
    )  # fmt: skip


# ---- ADR-072 decisions 3 and 5: the power of K batches of one area


@dataclass(frozen=True, slots=True)
class AggregatePower:
    """What K batches of one area could have found, each with a per-batch detection probability of at least
    `lower` (the Wilson lower bound of the harness recovery at that N). `independent_upper` = 1 - (1 - p)^K assumes
    independent batches (an UPPER bound: batches of one area re-search the same real market); `with_rho` uses
    K_eff = K / (1 + (K - 1) rho) with the measured within-market correlation's upper bound (None: not measured)."""

    lower: float
    independent_upper: float
    k: int
    rho: float | None
    k_eff: float | None
    with_rho: float | None


def aggregate_power(p_lower: float, k: int, rho: float | None) -> AggregatePower:
    if not 0.0 <= p_lower <= 1.0:
        raise ValueError(f"p_lower must be in [0, 1], got {p_lower}")
    if k < 0:
        raise ValueError(f"k must be >= 0, got {k}")
    if rho is not None and not 0.0 <= rho <= 1.0:
        raise ValueError(f"rho must be in [0, 1], got {rho}")
    upper = 1.0 - (1.0 - p_lower) ** k
    if rho is None:
        return AggregatePower(p_lower, upper, k, None, None, None)
    if k == 0:
        return AggregatePower(p_lower, upper, k, rho, 0.0, 0.0)
    k_eff = k / (1.0 + (k - 1) * rho)
    return AggregatePower(p_lower, upper, k, rho, k_eff, 1.0 - (1.0 - p_lower) ** k_eff)


# ---- ADR-075 decision 1: the power table every switch or rule registration carries

Z90_ONE_SIDED = 1.6448536269514722


def _paired(
    rng: np.random.Generator, n: int, sims: int, base: float, new: float, keep: float
) -> tuple[npt.NDArray[np.bool_], npt.NDArray[np.bool_]]:
    """Paired binary model (ADR-070 / ADR-075 assumption): a batch recovered at baseline stays recovered with
    probability KEEP (lowered when the new rate cannot hold it); the new arm's other successes come from the
    baseline failures so that its marginal is `new`."""
    b = rng.random((sims, n)) < base
    k = min(keep, new / base) if base > 0 else 0.0
    gain = max(new - base * k, 0.0) / max(1.0 - base, 1e-12)
    nw = np.where(b, rng.random((sims, n)) < k, rng.random((sims, n)) < gain)
    return b, nw


def mcnemar_one_sided(only_new: int, only_base: int) -> float:
    """Exact one-sided McNemar p: P(X >= only_new), X ~ Bin(only_new + only_base, 1/2); 1 with no discordant pair."""
    if only_new < 0 or only_base < 0:
        raise ValueError("discordant counts must be >= 0")
    m = only_new + only_base
    if m == 0:
        return 1.0
    return sum(math.comb(m, j) for j in range(only_new, m + 1)) / 2**m


def superiority_power(
    *, n: int, base: float, gain: float, keep: float, min_gain: float, alpha: float, sims: int, seed: int
) -> float:
    """P(adopt | true gain): adopt when the paired difference >= `min_gain` AND McNemar one-sided p <= `alpha`."""
    rng = np.random.default_rng(seed)
    b, nw = _paired(rng, n, sims, base, min(base + gain, 1.0), keep)
    on = np.sum(nw & ~b, axis=1)
    ob = np.sum(b & ~nw, axis=1)
    hits = [
        (o - x) / n >= min_gain and mcnemar_one_sided(int(o), int(x)) <= alpha
        for o, x in zip(on.tolist(), ob.tolist(), strict=True)
    ]
    return sum(hits) / sims


def noninferiority_power(
    *, n: int, base: float, diff: float, keep: float, margin: float, sims: int, seed: int
) -> float:
    """P(pass | true difference): pass when the one-sided 95 % paired Wald lower bound of (new - base) >= -margin."""
    rng = np.random.default_rng(seed)
    b, nw = _paired(rng, n, sims, base, max(base + diff, 0.0), keep)
    d = nw.astype(np.float64) - b.astype(np.float64)
    mean = d.mean(axis=1)
    se = d.std(axis=1, ddof=1) / math.sqrt(n)
    return float(np.mean(mean - Z90_ONE_SIDED * se >= -margin))


def null_gate_pass(rate: float, *, allowed: int, batches: int) -> float:
    """P(at most `allowed` false candidates in `batches`) at a true per-batch rate (binomial)."""
    if not 0.0 <= rate <= 1.0 or allowed < 0 or batches < 0:
        raise ValueError("rate must be in [0, 1], allowed and batches >= 0")
    top = min(allowed, batches)
    return sum(math.comb(batches, i) * rate**i * (1 - rate) ** (batches - i) for i in range(top + 1))


SWITCH_GAINS = (0.0, 0.05, 0.10)  # ADR-075 decision 1
NULL_RATES = (0.002, 0.0045, 0.0099)
MIN_ADOPT_AT_GAIN = 0.8  # ADR-075 decision 2: P(adopt | gain 0.10) >= 0.8, else "screening only"


@dataclass(frozen=True, slots=True)
class SwitchPowerTable:
    """ADR-075 decision 1: the registration table of a switch (superiority) and its null gate."""

    adopt: Mapping[float, float]  # true gain -> P(adopt)
    null_gate: Mapping[float, float]  # true false-candidate rate -> P(gate passes)
    meets_minimum: bool  # decision 2

    def lines(self) -> list[str]:
        out = ["| true gain | " + " | ".join(f"{g:g}" for g in self.adopt) + " |"]
        out.append("|---" * (len(self.adopt) + 1) + "|")
        out.append("| P(adopt) | " + " | ".join(f"{p:.3f}" for p in self.adopt.values()) + " |")
        out.append("")
        out.append("| null true rate | " + " | ".join(f"{r:g}" for r in self.null_gate) + " |")
        out.append("|---" * (len(self.null_gate) + 1) + "|")
        out.append("| P(gate passes) | " + " | ".join(f"{p:.3f}" for p in self.null_gate.values()) + " |")
        if not self.meets_minimum:
            out.append("")
            out.append("선별용, 검출 불가 영역: P(채택 | 이득 0.10) < 0.8 (ADR-075 결정 2)")
        return out


def switch_power(
    *,
    n: int,
    base: float,
    keep: float,
    min_gain: float,
    alpha: float,
    null_allowed: int,
    null_batches: int,
    sims: int,
    seed: int,
) -> SwitchPowerTable:
    adopt = {
        g: superiority_power(n=n, base=base, gain=g, keep=keep, min_gain=min_gain, alpha=alpha, sims=sims, seed=seed)
        for g in SWITCH_GAINS
    }
    gate = {r: null_gate_pass(r, allowed=null_allowed, batches=null_batches) for r in NULL_RATES}
    return SwitchPowerTable(adopt, gate, adopt[0.10] >= MIN_ADOPT_AT_GAIN)
