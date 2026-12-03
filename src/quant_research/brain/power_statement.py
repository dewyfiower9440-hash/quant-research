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
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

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
