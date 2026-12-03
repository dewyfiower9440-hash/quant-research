"""Balance table of the six brain capabilities (design v3.1 section 18). Pure.

Every capability is read on two sides: a "too weak" metric with a lower limit and a "too strong" metric with an
upper limit, so a change that only moves one side is visible. Limits are arguments (pre-registered later); a row
without a value says "unmeasured", a row without limits says "no limit registered". Measurement rows are only
accepted from a COMPLETE run (`complete=True` with the run's registered batch count), the no-peeking rule of
ADR-060 / ADR-062.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from quant_research.brain.calibration_curve import Calibration

Status = Literal["ok", "too_weak", "too_strong", "unmeasured", "no_limit"]
CAPABILITIES = ("의심", "찾는 눈", "사고력", "결단력", "자기복기", "메타인지")


class IncompleteRun(ValueError):
    pass


def wilson_upper(k: int, n: int, z: float = 1.959963984540054) -> float | None:
    if n <= 0:
        return None
    p = k / n
    den = 1 + z * z / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (centre + half) / den


@dataclass(frozen=True, slots=True)
class Side:
    name: str
    value: float | None
    limit: float | None  # lower limit for the weak side, upper limit for the strong side


@dataclass(frozen=True, slots=True)
class Row:
    capability: str
    weak: Side
    strong: Side
    status: Status


def judge(weak: Side, strong: Side) -> Status:
    if weak.value is None and strong.value is None:
        return "unmeasured"
    if weak.limit is None and strong.limit is None:
        return "no_limit"
    if weak.value is not None and weak.limit is not None and weak.value < weak.limit:
        return "too_weak"
    if strong.value is not None and strong.limit is not None and strong.value > strong.limit:
        return "too_strong"
    return "ok"


@dataclass(frozen=True, slots=True)
class FunnelFacts:
    """Read from a complete measurement state file (rows of tools/measure_funnel_power.py)."""

    final_fp_upper: float | None  # null replications with a validated batch: Wilson upper
    candidate_fp_upper: float | None  # null replications with a candidate: Wilson upper
    recovery_vs_oracle: float | None  # expressible cells, z = 6: recovered / oracle-passed (pooled)
    undetermined_share: float | None  # candidates the validator could not judge / candidates


def funnel_facts(rows: Sequence[Mapping[str, object]], *, complete: bool, expected_rows: int) -> FunnelFacts:
    if not complete or len(rows) < expected_rows:
        raise IncompleteRun(f"run not complete ({len(rows)} / {expected_rows} rows): pass counts stay unread")

    def stages(r: Mapping[str, object]) -> Mapping[str, object]:
        s = r.get("stages")
        return cast(Mapping[str, object], s) if isinstance(s, dict) else {}

    null = [r for r in rows if r.get("alpha") == "none"]
    reps: dict[object, list[Mapping[str, object]]] = {}
    for r in null:
        reps.setdefault(r.get("rep"), []).append(r)
    n_rep = len(reps)
    fp_val = sum(1 for g in reps.values() if any(stages(r).get("validated") is True for r in g))
    fp_cand = sum(1 for g in reps.values() if any(stages(r).get("candidate") is True for r in g))
    expr6 = [r for r in rows if r.get("role") == "expressible" and r.get("z") == 6.0 and r.get("oracle_pass") is True]
    rec = sum(1 for r in expr6 if stages(r).get("validated") is True)
    cands = [r for r in rows if stages(r).get("candidate") is True]
    und = sum(1 for r in cands if r.get("insufficient") is True)
    return FunnelFacts(
        final_fp_upper=wilson_upper(fp_val, n_rep) if n_rep else None,
        candidate_fp_upper=wilson_upper(fp_cand, n_rep) if n_rep else None,
        recovery_vs_oracle=rec / len(expr6) if expr6 else None,
        undetermined_share=und / len(cands) if cands else None,
    )


@dataclass(frozen=True, slots=True)
class OtherFacts:
    selection_efficiency: float | None = None  # replay: chosen / pool best (median)
    hit_rate_margin: float | None = None  # thinking: hypothesis hit rate - random base rate
    hypotheses_per_cycle: float | None = None
    budget_use: float | None = None  # decision: used / available compute + query budget
    pass_per_submission: float | None = None
    review_coverage: float | None = None  # self-review: share of failed batches with auto cause + counterfactual
    closed_share: float | None = None  # share of the space closed by self-review / closing rule
    # metacognition: |predicted - realised| pass rate as a FRACTION (0.08 = 8 %p); from a calibration curve use
    # `calibration_error_fraction` (the curve reports percentage points)
    calibration_error: float | None = None
    regression_detect: float | None = None  # planted-defect detection rate of the calibration set
    # metacognition: share of brain judgments left "undetermined" (closing rule, calibration verdicts, power
    # statements); the table reads the larger of this and the funnel's undetermined share
    undetermined_share: float | None = None


# Proposal only (design v3.1 section 18 draft, 9 points): never applied unless the caller passes it to `table`.
# Registration waits for the V1 verdict (ADR). Weak sides are lower limits, strong sides upper limits.
PROPOSED_LIMITS: Mapping[str, float] = {
    "의심.weak": 0.95,  # final false-positive upper bound <= 5 %
    "찾는 눈.weak": 0.8,  # recovery vs oracle at z = 6
    "찾는 눈.strong": 0.10,  # candidate-stage false candidates <= 10 %
    "결단력.weak": 0.8,  # budget use >= 80 %
    "자기복기.weak": 0.9,  # >= 90 % of failed batches with auto cause + counterfactual
    "메타인지.weak": 0.9,  # calibration error <= 10 %p
    "메타인지.strong": 0.20,  # undetermined share <= 20 %
}

UNDETERMINED = "undetermined"


def undetermined_share(verdicts: Sequence[str]) -> float | None:
    """Share of verdicts that are the do-not-know state (`decisions.closing`, `calibration_curve.calibrate`,
    `calibration_set.detect_regression`, `power_statement.state` all spell it "undetermined"). None if empty."""
    return sum(1 for v in verdicts if v == UNDETERMINED) / len(verdicts) if verdicts else None


def calibration_error_fraction(c: Calibration) -> float | None:
    """The dense-bin ECE of a calibration curve in the table's unit (fraction). None when the curve is
    `undetermined`: a do-not-know curve gives no value, so the row stays unmeasured instead of looking fine."""
    if c.verdict == "undetermined" or c.ece_dense_pp is None:
        return None
    return c.ece_dense_pp / 100.0


def _worst(*xs: float | None) -> float | None:
    vals = [x for x in xs if x is not None]
    return max(vals) if vals else None


def table(f: FunnelFacts, o: OtherFacts, limits: Mapping[str, float]) -> list[Row]:
    """`limits` keys: <capability>.weak / <capability>.strong (pre-registered numbers; missing = no limit)."""

    def lim(key: str) -> float | None:
        return limits.get(key)

    def neg(x: float | None) -> float | None:  # the doubt row's weak side is "1 - final FP upper"
        return None if x is None else 1.0 - x

    rows = [
        ("의심", Side("1 - 최종 거짓양성 상한", neg(f.final_fp_upper), lim("의심.weak")),
         Side("오라클 대비 회수율이 낮음(1 - 회수율)", neg(f.recovery_vs_oracle), lim("의심.strong"))),
        ("찾는 눈", Side("오라클 대비 회수율", f.recovery_vs_oracle, lim("찾는 눈.weak")),
         Side("후보 단계 거짓 후보 상한", f.candidate_fp_upper, lim("찾는 눈.strong"))),
        ("사고력", Side("가설 적중률 - 무작위", o.hit_rate_margin, lim("사고력.weak")),
         Side("사이클당 가설 수", o.hypotheses_per_cycle, lim("사고력.strong"))),
        ("결단력", Side("예산 사용률", o.budget_use, lim("결단력.weak")),
         Side("1 - 제출당 통과율", neg(o.pass_per_submission), lim("결단력.strong"))),
        ("자기복기", Side("자동 원인·반사실 비율", o.review_coverage, lim("자기복기.weak")),
         Side("닫힌 영역 비율", o.closed_share, lim("자기복기.strong"))),
        ("메타인지", Side("1 - 보정 오차", neg(o.calibration_error), lim("메타인지.weak")),
         Side("판정 불가 비율(깔때기·두뇌 중 큰 값)", _worst(f.undetermined_share, o.undetermined_share),
              lim("메타인지.strong"))),
    ]  # fmt: skip
    return [Row(c, w, s, judge(w, s)) for c, w, s in rows]


def to_markdown(rows: Sequence[Row]) -> str:
    def v(x: float | None) -> str:
        return "미측정" if x is None else f"{x:.3f}"

    def lm(x: float | None) -> str:
        return "미등록" if x is None else f"{x:.3f}"

    label = {"ok": "균형", "too_weak": "약함", "too_strong": "과함", "unmeasured": "미측정", "no_limit": "기준 미등록"}
    out = ["| 능력 | 약함 쪽 지표 | 값 | 하한 | 셈 쪽 지표 | 값 | 상한 | 상태 |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        out.append(
            f"| {r.capability} | {r.weak.name} | {v(r.weak.value)} | {lm(r.weak.limit)} | {r.strong.name} | "
            f"{v(r.strong.value)} | {lm(r.strong.limit)} | {label[r.status]} |"
        )
    return "\n".join(out)
