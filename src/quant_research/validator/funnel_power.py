"""ADR-056: recovery of a planted alpha through the whole campaign funnel. Pure part: which conditions are
measured, how one batch is reduced to stage flags, the recovery table and the pre-registered branch.

The I/O (synthetic markets, the campaign runner, the validator rule on a synthetic holdout) is in
`tools/measure_funnel_power.py`. The one writer here is `save_setup` (the rule of when a setup file may be written
is kept beside the file write so that both are tested together)."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal, cast

import numpy as np
import numpy.typing as npt

from quant_research.brain.calibration_set import (
    CalibrationCase,
    CaseSummary,
    Tolerance,
    detect_regression,
    outcome_of,
    summarize,
)
from quant_research.brain.power_statement import NULL_RATES, icc_upper_exact, noninferiority_power, null_gate_pass
from quant_research.search.multiplicity import psr, sharpe_stats
from quant_research.strategy.space import Choice, Point, Space
from quant_research.validator.null_pipeline import (
    STRENGTH_ZERO_Q,
    Alpha,
    StrengthZero,
    oracle_pnl,
    strength_zero_valid,
    wilson,
)
from quant_research.validator.verdict import DecisionRule, sr_test

Verdict = Literal["sufficient", "low", "null_stop", "incomplete"]

REPS = 43  # decision 6: Wilson 95 % half-width <= 0.15 at a recovery of 0.5
REQUIRED_Z: tuple[float, ...] = (6.0, 4.0)  # decision 5: this order
OPTIONAL_Z: tuple[float, ...] = (2.0,)
# decision 4 as amended before the measurement (addenda 1 and 2): trend@1d is infeasible in space v3 (ADR-051), and
# the one-bar mean reversion cannot survive the validator's one-bar lag stress on daily bars, so the mechanism
# alpha is the slow one. alpha -> (a family that can express it, one that cannot)
PAIRS: dict[str, tuple[str, str]] = {
    "random": ("breakout", "xs_reversal"),
    "slow_reversion": ("mean_reversion", "momentum"),
    "cross": ("low_vol", "momentum"),
}
MODEL_CELLS: tuple[str, ...] = ("combo", "ridge")
# decision 8: the branch looks at these alphas' expressible cells only (the drift alpha is a control)
CRITERION_ALPHAS: tuple[str, ...] = ("slow_reversion", "cross")
THRESHOLDS: dict[float, float] = {4.0: 0.5, 6.0: 0.8}
NULL_UPPER = 0.05  # decision 9
STAGES: tuple[str, ...] = (
    "s1",
    "s2",
    "exposed",
    "s2_positive",
    "s3_positive",
    "cross_positive",
    "candidate",
    "validated",
)
# causes of a batch that did not measure anything: the run failed or the cell could not run
FAILED_CAUSES: tuple[str, ...] = ("error", "data_missing", "infeasible")


@dataclass(frozen=True, slots=True)
class Condition:
    alpha: str  # none / random / slow_reversion / cross
    z: float  # oracle z on the synthetic holdout (0 for the null)
    family: str
    role: str  # expressible / not_expressible / combo / ridge / null

    @property
    def key(self) -> tuple[str, float, str, str]:
        return self.alpha, self.z, self.role, self.family


def conditions(zs: Sequence[float] = REQUIRED_Z) -> list[Condition]:
    """Planted conditions, in running order: every alpha's four cells at the first z, then the next z."""
    out: list[Condition] = []
    for z in zs:
        for alpha, (can, cannot) in PAIRS.items():
            out.append(Condition(alpha, z, can, "expressible"))
            out.append(Condition(alpha, z, cannot, "not_expressible"))
            out.extend(Condition(alpha, z, model, model) for model in MODEL_CELLS)
    return out


def null_conditions() -> list[Condition]:
    """The null market, once per family that appears in a planted condition."""
    families = list(dict.fromkeys([f for pair in PAIRS.values() for f in pair] + list(MODEL_CELLS)))
    return [Condition("none", 0.0, f, "null") for f in families]


def _positive(value: object) -> bool:
    return isinstance(value, int | float) and float(value) > 0


def stages(summary: Mapping[str, object], cause: str, *, validated: bool | None) -> dict[str, bool]:
    """Where one batch got to. Cumulative: a stage holds only if every earlier one does, so the counts of a
    condition never rise from one stage to the next (the table shows where a planted alpha is lost).
    `s2_positive` is the selection-split SR of the best exposed point: the runner still runs an S3 for a batch
    whose selection SR is not positive, and without this stage such a batch would read as lost at the cross
    confirmation."""
    reached = [
        _positive(summary.get("s1_finite")),
        _positive(summary.get("s2_done")),
        _positive(summary.get("s2_exposed")),
        _positive(summary.get("best_sr_net")),
        _positive(summary.get("s3_sr")),
        _positive(summary.get("cross_sr")),
        cause == "candidate",
        validated is True,
    ]
    out: dict[str, bool] = {}
    alive = True
    for name, ok in zip(STAGES, reached, strict=True):
        alive = alive and ok
        out[name] = alive
    return out


def row_of(
    cond: Condition,
    rep: int,
    cause: str,
    summary: Mapping[str, object],
    *,
    validated: bool | None,
    insufficient: bool = False,
    reasons: Sequence[str] = (),
    seconds: float | None = None,
    variant: Mapping[str, object] | None = None,
    sizing: str | None = None,
    oracle: bool | None = None,
) -> dict[str, object]:
    """One line of the measurement's state file. `validated` is None when the batch was no candidate;
    `insufficient`: the holdout gave no verdict (ADR-042 preconditions or an incomplete run), which is neither a
    pass nor a statistical failure. `variant` (ADR-060): the run's space version and N rule, written on every
    row with the raw-N bar, the sizing of the batch's S3 point and whether the replication's oracle passed."""
    out: dict[str, object] = {
        "alpha": cond.alpha,
        "z": cond.z,
        "family": cond.family,
        "role": cond.role,
        "rep": rep,
        "cause": cause,
        "stages": stages(summary, cause, validated=validated),
        "best_sr_net": summary.get("best_sr_net"),
        "s3_sr": summary.get("s3_sr"),
        "cross_sr": summary.get("cross_sr"),
        "pooled_sr": summary.get("pooled_sr"),
        "pooled_threshold": summary.get("pooled_threshold"),
        "validated": validated,
        "insufficient": insufficient,
        "lag_stress_failed": any("stress lag" in r for r in reasons),
        "reasons": list(reasons),
        "error": summary.get("error", ""),
        "seconds": seconds,
    }
    if variant is not None:  # ADR-060: rows of the first measurement (ADR-056) keep their shape
        out |= {
            **variant,
            # ADR-061 decision 5: how often the cell group was judged and whether a better judgment stood before
            # it (the cell rule only; the raw rule records None / False)
            "cell_judged": summary.get("cell_judged"),
            "not_cell_best": summary.get("not_cell_best") is True,
            "pooled_threshold_raw": summary.get("pooled_threshold_raw"),
            "sizing": sizing,
            "oracle_pass": oracle,
        }
    return out


VERDICT_FIELDS = ("sr_holdout", "p_one_sided", "c_floor", "in_sample_sr")


def _finite(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and math.isfinite(value) else None


def verdict_columns(detail: Mapping[str, object] | None) -> dict[str, object]:
    """ADR-076 decision 2: what a row keeps of a validator verdict's detail, so the strengthened lag rule (options A
    and B) can be computed from the rows later: the holdout SR and its one-sided p, the shrink floor and the
    in-sample SR, and per stress {sr, p}. None when the batch had no verdict; an insufficient verdict (no SR test
    ran) keeps None values. Non-finite numbers become None (a JSON line holds no NaN)."""
    if detail is None:
        return {"verdict_detail": None}
    srs = detail.get("stressed_sr")
    ps = detail.get("stressed_p")
    empty: Mapping[str, object] = {}
    sr_map = cast(Mapping[str, object], srs) if isinstance(srs, Mapping) else empty
    p_map = cast(Mapping[str, object], ps) if isinstance(ps, Mapping) else empty
    out: dict[str, object] = {key: _finite(detail.get(key)) for key in VERDICT_FIELDS}
    out["stress"] = {
        name: {"sr": _finite(sr_map.get(name)), "p": _finite(p_map.get(name))}
        for name in sorted(set(sr_map) | set(p_map))
    }
    return {"verdict_detail": out}


def _key(row: Mapping[str, object]) -> tuple[str, float, str, str]:
    return str(row["alpha"]), float(cast(float, row["z"])), str(row["role"]), str(row["family"])


@dataclass(frozen=True, slots=True)
class Cell:
    n: int
    recovered: int
    low: float
    high: float
    passed: dict[str, int]  # batches that reached each stage
    failed: int = 0  # batches that measured nothing (FAILED_CAUSES)
    insufficient: int = 0  # candidates the holdout gave no verdict on
    lag_stress_failed: int = 0  # candidates rejected (also) by a lag stress

    @property
    def rate(self) -> float:
        return self.recovered / self.n if self.n else 0.0


def recovery(rows: Sequence[Mapping[str, object]]) -> dict[tuple[str, float, str, str], Cell]:
    """Per condition: batches, recovered ones (validated) with the Wilson 95 % interval, and the stage counts."""
    grouped: dict[tuple[str, float, str, str], list[Mapping[str, object]]] = {}
    for row in rows:
        grouped.setdefault(_key(row), []).append(row)
    out: dict[tuple[str, float, str, str], Cell] = {}
    for key, batch in grouped.items():
        flags = [cast(Mapping[str, bool], r["stages"]) for r in batch]
        passed = {stage: sum(1 for f in flags if f.get(stage)) for stage in STAGES}
        n, hit = len(batch), passed["validated"]
        low, high = wilson(hit / n, n)
        out[key] = Cell(
            n,
            hit,
            low,
            high,
            passed,
            failed=sum(1 for r in batch if r.get("cause") in FAILED_CAUSES),
            insufficient=sum(1 for r in batch if r.get("insufficient") is True),
            lag_stress_failed=sum(1 for r in batch if r.get("lag_stress_failed") is True),
        )
    return out


def null_replications(rows: Sequence[Mapping[str, object]]) -> tuple[int, int]:
    """(null replications, those with at least one candidate). The seven null cells of a replication share its
    markets, so the replication is the independent unit; the registered stop reads batches (decision 9)."""
    by_rep: dict[int, bool] = {}
    for row in rows:
        if row.get("alpha") == "none":
            rep = int(cast(int, row["rep"]))
            by_rep[rep] = by_rep.get(rep, False) or row.get("cause") == "candidate"
    return len(by_rep), sum(1 for hit in by_rep.values() if hit)


@dataclass(frozen=True, slots=True)
class Branch:
    verdict: Verdict
    detail: str


def branch(
    rows: Sequence[Mapping[str, object]],
    *,
    reps: int = REPS,
    null_reps: int | None = None,
    null_unit: Literal["batch", "replication"] = "batch",
) -> Branch:
    """ADR-056 decisions 8 and 9, as registered before the measurement. `incomplete` until every condition the
    rule reads has `reps` batches (the criterion cells and the whole null) and none of them failed to run: a batch
    that measured nothing would lower a recovery, or widen the null's denominator, without being evidence.
    ADR-060: the null has its own number of replications (`null_reps`) and its condition is read per replication
    (`null_unit`): the share of replications with at least one candidate among their seven cells."""
    table = recovery(rows)
    read: list[tuple[str, Cell]] = []
    wanted_null = reps if null_reps is None else null_reps
    for cond in null_conditions():
        cell = table.get(cond.key)
        if cell is None or cell.n < wanted_null:
            return Branch("incomplete", f"null {cond.family}: {0 if cell is None else cell.n} of {wanted_null} batches")
        read.append((f"null {cond.family}", cell))
    needed: list[tuple[str, float, Cell]] = []
    for alpha in CRITERION_ALPHAS:
        for z in THRESHOLDS:
            cond = Condition(alpha, z, PAIRS[alpha][0], "expressible")
            cell = table.get(cond.key)
            if cell is None or cell.n < reps:
                return Branch("incomplete", f"{alpha} z={z:g}: {0 if cell is None else cell.n} of {reps} batches")
            needed.append((alpha, z, cell))
            read.append((f"{alpha} z={z:g}", cell))
    broken = [f"{name}: {cell.failed}" for name, cell in read if cell.failed]
    if broken:
        return Branch(
            "incomplete", "batches that did not run (error / data_missing / infeasible): " + "; ".join(broken)
        )
    if null_unit == "replication":
        null_n, null_hits = null_replications(rows)
        unit = "null replications with a candidate"
    else:
        null_n = sum(cell.n for name, cell in read if name.startswith("null "))
        null_hits = sum(cell.passed["candidate"] for name, cell in read if name.startswith("null "))
        unit = "null candidates"
    upper = wilson(null_hits / null_n, null_n)[1]
    if upper > NULL_UPPER:
        return Branch(
            "null_stop",
            f"{unit} {null_hits} of {null_n}: Wilson upper {upper:.3f} > {NULL_UPPER:.2f} (no branch)",
        )
    misses = [f"{a} z={z:g}: {c.rate:.3f} < {THRESHOLDS[z]}" for a, z, c in needed if c.rate < THRESHOLDS[z]]
    if misses:
        return Branch("low", "; ".join(misses))
    return Branch("sufficient", "; ".join(f"{a} z={z:g}: {c.rate:.3f}" for a, z, c in needed))


def render(
    rows: Sequence[Mapping[str, object]],
    *,
    start_n: Mapping[str, int],
    strengths: Mapping[str, float],
    seconds_per_batch: float | None,
) -> str:
    """The measurement table (Korean report text; a measurement, not a performance claim)."""
    table = recovery(rows)
    decided = branch(rows)
    total_n = sum(start_n.values())
    null_reps, null_rep_hits = null_replications(rows)
    rep_upper = wilson(null_rep_hits / null_reps, null_reps)[1] if null_reps else float("nan")
    lines = [
        "# 깔때기 전체의 심은 알파 회수율 (ADR-056, v2.5 단계 6)",
        "",
        "> c2 러너(공간 v3, S1 60, S2 5 + 5%, 노출 5% 자격, S3, 교차 확인, 결합 기준)에 알파를 심은 합성 일봉",
        "> 시장을 넣고, 후보가 합성 holdout에서 검증기 규칙(ADR-042)까지 통과한 비율을 잰 측정이다.",
        "> 성과 주장이 아니다. 기준은 측정 전에 ADR-056과 그 보강으로 등록했다.",
        "",
        f"- 시작 N(측정 시작 시점의 누적 S3 판정 수, 고정): N {total_n} ({dict(start_n)})",
        f"- 알파 강도(오라클 z에 맞춘 값): {dict(strengths)}",
        f"- 배치당 시간: {'미측정' if seconds_per_batch is None else f'{seconds_per_batch:.1f}초'}",
        f"- 배치 수: {len(rows)}",
        f"- 분기 판정(ADR-056 결정 8·9): **{decided.verdict}** — {decided.detail}",
        f"- 귀무의 반복 단위: 후보가 하나라도 나온 반복 {null_rep_hits} / {null_reps}"
        + ("" if not null_reps else f" (Wilson 95% 상한 {rep_upper:.3f})"),
        "",
        "## 회수율과 단계별 통과 수",
        "",
        "| 알파 | z | 역할 | 계열 | 배치 | 회수 | 회수율 | Wilson 95% | "
        + " | ".join(STAGES)
        + " | 실행 실패 | 판정 불가 | 지연 스트레스 탈락 |",
        "|---|---|---|---|---|---|---|---|" + "---|" * (len(STAGES) + 3),
    ]
    for key in sorted(table, key=lambda k: (k[0] == "none", k[0], -k[1], k[2], k[3])):
        alpha, z, role, family = key
        cell = table[key]
        counts = " | ".join(str(cell.passed[s]) for s in STAGES)
        lines.append(
            f"| {alpha} | {z:g} | {role} | {family} | {cell.n} | {cell.recovered} | {cell.rate:.3f} | "
            f"{cell.low:.3f}~{cell.high:.3f} | {counts} | {cell.failed} | {cell.insufficient} | "
            f"{cell.lag_stress_failed} |"
        )
    lines += [
        "",
        "## 읽는 법",
        "- 단계는 누적이다. 한 단계를 통과하지 못한 배치는 그 뒤 단계에서도 세지 않는다.",
        "- `s2_positive`는 선택 구간에서 노출 자격을 넘은 최선의 순 SR이 양수인 배치다.",
        "- `candidate`는 결합 기준까지 넘은 배치다.",
        "- `validated`는 그 spec이 합성 holdout에서 검증기 규칙을 통과한 배치다.",
        "- 판정 불가는 holdout이 판정을 내리지 않은 후보다(진입 수·활성 일수·노출의 사전 조건 미달, 실행 미완료).",
        "- 지연 스트레스 탈락은 체결을 한 봉 또는 두 봉 늦췄을 때 SR이 0 이하가 된 후보다(일봉에서는 하루, 이틀).",
        "- 귀무(`none`) 행의 `candidate`가 거짓 후보다.",
        "  분기 판정은 배치 단위 비율의 Wilson 상한이 0.05 이하일 때만 한다.",
        "  한 반복의 귀무 7셀은 같은 시장을 쓰므로 독립 단위는 반복이다. 반복 단위 값을 위에 함께 적는다.",
        "- 드리프트형(`random`)은 분기 기준에 쓰지 않는다(대조군).",
        "",
    ]
    return "\n".join(lines)


# ---- ADR-060: the re-measurement after step 8a (space v4, the cell-level N), beside the criterion of ADR-056

NULL_REPS_REMEASURE = 111  # decision 2: one null replication with a candidate still reads below 0.05, two do not
F64 = npt.NDArray[np.float64]


def criterion_conditions(zs: Sequence[float] = REQUIRED_Z) -> list[Condition]:
    """Decision 3: the cells the branch reads, in running order (the "before" run measures only these)."""
    return [Condition(alpha, z, PAIRS[alpha][0], "expressible") for z in zs for alpha in CRITERION_ALPHAS]


OracleStage = Literal["pass", "bar", "holdout_h0", "holdout_psr"]


def oracle_stage(in_sample: F64, holdout: F64, *, bar: float, rule: DecisionRule) -> OracleStage:
    """Decision 6, as the place the oracle fell (P3c, backlog #220): "bar" = its pnl does not clear the pooled bar
    on the joined confirmation splits (daily SR above `bar`; no variance = no SR); "holdout_h0" = on the synthetic
    holdout H0 is not rejected; "holdout_psr" = the PSR is not above 1 - alpha / k; "pass" = none of these. The
    checks run in this order and the first failure is named. No preconditions, no stress runs, no floor against the
    in-sample SR: a ceiling, not a strategy."""
    sd = float(np.std(in_sample, ddof=1)) if in_sample.shape[0] > 1 else 0.0
    if sd <= 0 or float(np.mean(in_sample)) / sd <= bar:
        return "bar"
    test = sr_test(holdout, rule)
    if not test.reject:
        return "holdout_h0"
    stats = sharpe_stats(holdout)
    if psr(stats.sr, 0.0, stats.skew, stats.kurt, stats.t) > 1 - rule.alpha_per_query:
        return "pass"
    return "holdout_psr"


def oracle_passes(in_sample: F64, holdout: F64, *, bar: float, rule: DecisionRule) -> bool:
    """Decision 6: the oracle's pnl clears the pooled bar on the joined confirmation splits (daily SR above `bar`)
    and, on the synthetic holdout, the significance part of the validator rule (H0 rejected and the PSR above
    1 - alpha / k): `oracle_stage` with no failed check."""
    return oracle_stage(in_sample, holdout, bar=bar, rule=rule) == "pass"


def oracle_rates(rows: Sequence[Mapping[str, object]]) -> dict[tuple[str, float], tuple[int, int]]:
    """(alpha, z) -> (replications with an oracle result, those where the oracle passed). The cells of a
    replication carry the same value: it is counted once."""
    seen: dict[tuple[str, float, int], bool] = {}
    for row in rows:
        value = row.get("oracle_pass")
        if isinstance(value, bool):
            seen[(str(row["alpha"]), float(cast(float, row["z"])), int(cast(int, row["rep"])))] = value
    out: dict[tuple[str, float], tuple[int, int]] = {}
    for (alpha, z, _rep), ok in seen.items():
        n, hit = out.get((alpha, z), (0, 0))
        out[(alpha, z)] = (n + 1, hit + ok)
    return out


def _over_raw_bar(row: Mapping[str, object]) -> bool:
    raw, pooled = row.get("pooled_threshold_raw"), row.get("pooled_sr")
    if raw is None:  # a run under the raw rule: its bar is the raw one
        return True
    return isinstance(raw, int | float) and isinstance(pooled, int | float) and float(pooled) > float(raw)


def as_raw_rule(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Decision 5: the same rows judged by the raw-N bar (the bar of ADR-049 as it was). A candidate of the cell
    rule that does not clear the raw bar is no candidate here, and so not validated either; its cause reads
    `below_bar`. The raw bar is never below the cell bar, so no batch becomes a candidate that was not one."""
    out: list[dict[str, object]] = []
    for row in rows:
        new = dict(row)
        if not _over_raw_bar(row):
            stages_ = dict(cast(Mapping[str, bool], row["stages"]))
            if stages_.get("candidate"):
                stages_["candidate"] = False
                stages_["validated"] = False
                new["stages"] = stages_
                new["cause"] = "below_bar"
        out.append(new)
    return out


def paired(
    before: Sequence[Mapping[str, object]], after: Sequence[Mapping[str, object]]
) -> dict[tuple[str, float, str], tuple[int, int, int, int]]:
    """Decision 7: per criterion cell (alpha, z, family), the replications both runs have, split into (recovered
    in both, before only, after only, neither). The same (alpha, z, replication) is the same market."""

    def recovered(rows: Sequence[Mapping[str, object]]) -> dict[tuple[str, float, str, int], bool]:
        return {
            (
                str(r["alpha"]),
                float(cast(float, r["z"])),
                str(r["family"]),
                int(cast(int, r["rep"])),
            ): cast(Mapping[str, bool], r["stages"]).get("validated") is True
            for r in rows
        }

    b, a = recovered(before), recovered(after)
    out: dict[tuple[str, float, str], tuple[int, int, int, int]] = {}
    for cond in criterion_conditions():
        both = only_b = only_a = neither = 0
        for key in sorted(set(b) & set(a)):
            if key[:3] != (cond.alpha, cond.z, cond.family):
                continue
            both += b[key] and a[key]
            only_b += b[key] and not a[key]
            only_a += a[key] and not b[key]
            neither += not b[key] and not a[key]
        out[(cond.alpha, cond.z, cond.family)] = (both, only_b, only_a, neither)
    return out


def _table(rows: Sequence[Mapping[str, object]], *, raw_column: bool) -> list[str]:
    table = recovery(rows)
    raw_table = recovery(as_raw_rule(rows))
    equal: dict[tuple[str, float, str, str], int] = {}
    for row in rows:
        if row.get("sizing") == "equal":
            equal[_key(row)] = equal.get(_key(row), 0) + 1
    head = "| 알파 | z | 역할 | 계열 | 배치 | 회수 | 회수율 | Wilson 95% | " + " | ".join(STAGES)
    head += " | 실행 실패 | 판정 불가 | 지연 스트레스 탈락 |"
    extra = 0
    if raw_column:
        head += " 원시 N 기준 후보 | 원시 N 기준 회수 | S3 점이 equal 비중 |"
        extra = 3
    lines = [head, "|---|---|---|---|---|---|---|---|" + "---|" * (len(STAGES) + 3 + extra)]
    for key in sorted(table, key=lambda k: (k[0] == "none", k[0], -k[1], k[2], k[3])):
        alpha, z, role, family = key
        cell = table[key]
        counts = " | ".join(str(cell.passed[st]) for st in STAGES)
        line = (
            f"| {alpha} | {z:g} | {role} | {family} | {cell.n} | {cell.recovered} | {cell.rate:.3f} | "
            f"{cell.low:.3f}~{cell.high:.3f} | {counts} | {cell.failed} | {cell.insufficient} | "
            f"{cell.lag_stress_failed} |"
        )
        if raw_column:
            raw = raw_table[key]
            line += f" {raw.passed['candidate']} | {raw.recovered} | {equal.get(key, 0)} |"
        lines.append(line)
    return lines


def render_remeasure(
    after: Sequence[Mapping[str, object]],
    before: Sequence[Mapping[str, object]],
    *,
    start_n: Mapping[str, int],
    start_pairs: int,
    strengths: Mapping[str, float],
    seconds_per_batch: float | None,
) -> str:
    """The table of the re-measurement (Korean report text; a measurement, not a performance claim)."""
    main = branch(after, null_reps=NULL_REPS_REMEASURE, null_unit="replication")
    raw = branch(as_raw_rule(after), null_reps=NULL_REPS_REMEASURE, null_unit="replication")
    null_reps, null_rep_hits = null_replications(after)
    rep_upper = wilson(null_rep_hits / null_reps, null_reps)[1] if null_reps else float("nan")
    null_rows = [r for r in after if r.get("alpha") == "none"]
    null_hits = sum(1 for r in null_rows if r.get("cause") == "candidate")
    batch_upper = wilson(null_hits / len(null_rows), len(null_rows))[1] if null_rows else float("nan")
    lines = [
        "# 8a 수정 뒤의 깔때기 회수율 재측정 (ADR-060, v2.5 단계 8a)",
        "",
        "> 공간 v4(포트폴리오 단위 변동성 목표, ADR-059)와 셀 단위 N(ADR-058 재검토)을 넣은 러너에 알파를 심은",
        "> 합성 일봉 시장을 넣고, 후보가 합성 holdout에서 검증기 규칙(ADR-042)까지 통과한 비율을 잰 측정이다.",
        "> 성과 주장이 아니다. 기준과 읽는 법은 측정 전에 ADR-060으로 등록했다. 주 판정은 ADR-056의 기준 그대로다.",
        "",
        f"- 시작 N(고정): 쌍의 수 {start_pairs}(이 측정의 기준), "
        f"원시 판정 수 {sum(start_n.values())} ({dict(start_n)})",
        f"- 알파 강도(오라클 z에 맞춘 값): {dict(strengths)}",
        f"- 배치당 시간: {'미측정' if seconds_per_batch is None else f'{seconds_per_batch:.1f}초'}",
        f"- 배치 수: 수정 뒤 {len(after)}, 수정 전 {len(before)}",
        f"- 주 판정(ADR-056 결정 8, 귀무는 ADR-060 결정 8): **{main.verdict}** — {main.detail}",
        f"- 원시 N 기준으로 읽은 같은 판정(병행 보고): **{raw.verdict}** — {raw.detail}",
        f"- 귀무, 반복 단위(주 기준): 후보가 하나라도 나온 반복 {null_rep_hits} / {null_reps}"
        + ("" if not null_reps else f" (Wilson 95% 상한 {rep_upper:.3f})"),
        f"- 귀무, 배치 단위(병기): 후보 {null_hits} / {len(null_rows)}"
        + ("" if not null_rows else f" (Wilson 95% 상한 {batch_upper:.3f})"),
        "",
        "## 수정 뒤: 회수율과 단계별 통과 수",
        "",
        *_table(after, raw_column=True),
        "",
        "## 보조 1: 오라클 대비 회수율 (ADR-060 결정 6, 판정에 쓰지 않는다)",
        "",
        "| 알파 | z | 반복 | 오라클 통과 | 통과율 | Wilson 95% | 셀별 회수율 ÷ 오라클 통과율 |",
        "|---|---|---|---|---|---|---|",
    ]
    table = recovery(after)
    for (alpha, z), (n, hit) in sorted(oracle_rates(after).items(), key=lambda kv: (kv[0][0], -kv[0][1])):
        low, high = wilson(hit / n, n)
        cells = [(key, cell) for key, cell in table.items() if key[:2] == (alpha, z)]
        ratios = (
            "오라클 통과 0: 비율 없음"
            if hit == 0
            else ", ".join(f"{key[3]} {cell.rate / (hit / n):.2f}" for key, cell in sorted(cells))
        )
        lines.append(f"| {alpha} | {z:g} | {n} | {hit} | {hit / n:.3f} | {low:.3f}~{high:.3f} | {ratios} |")
    lines += [
        "",
        "## 보조 2: 수정 전과의 비교 (ADR-060 결정 7, 판정에 쓰지 않는다)",
        "",
        "같은 (알파, z, 반복 번호)는 같은 시장이다. 수정 전은 공간 v3과 원시 N 규칙이다.",
        "",
        "| 알파 | z | 계열 | 둘 다 회수 | 전만 | 후만 | 둘 다 아님 |",
        "|---|---|---|---|---|---|---|",
    ]
    for (alpha, z, family), (both, only_b, only_a, neither) in paired(before, after).items():
        lines.append(f"| {alpha} | {z:g} | {family} | {both} | {only_b} | {only_a} | {neither} |")
    lines += ["", "### 수정 전: 회수율과 단계별 통과 수", "", *_table(before, raw_column=False)]
    lines += [
        "",
        "## 읽는 법",
        "- 단계는 누적이다. 한 단계를 통과하지 못한 배치는 그 뒤 단계에서도 세지 않는다.",
        "- `candidate`는 그 실행의 결합 기준(수정 뒤는 셀 단위 N)을 넘은 배치다.",
        "- `validated`는 검증기 규칙까지 통과한 배치다.",
        "- 원시 N 기준 열은 같은 배치를 옛 기준값(원시 판정 수의 N)으로 다시 읽은 수다.",
        "- 오라클은 비용이 없는 상한이다(전 종목 동일 가중, 결합 기준과 holdout의 H0·PSR만 적용).",
        "- 귀무(`none`) 행의 `candidate`가 거짓 후보다. 한 반복의 귀무 7셀은 같은 시장을 쓴다.",
        "- 수정의 효과는 보조 1과 보조 2로 읽는다. 결과를 본 뒤 기준을 바꾸지 않는다(ADR-060).",
        "- 드리프트형(`random`)은 분기 기준에 쓰지 않는다(대조군).",
        "",
    ]
    return "\n".join(lines)


# ---- the run rules of tools/measure_funnel_power.py (review of step 8a): which runs exist, when one is complete,
# and what a run may print. ADR-060 decision 9: nothing about pass counts leaves a run of the re-measurement before
# the whole registered design is there.

# v0p / v1: ADR-062; m1a..m1c: T1's M1 (design §F.1, registry above)
RunKind = Literal["first", "after", "before", "trial", "v0p", "v1", "m1a", "m1b", "m1c", "m2"]
Key = tuple[str, float, str, int]  # (alpha, z, family, replication)
FIRST_SEED = 56  # ADR-056
REMEASURE_SEED = 57  # ADR-060 decision 1
VARIANTS: dict[RunKind, tuple[int, str]] = {"after": (4, "cell"), "before": (3, "raw")}  # (space version, N rule)


def run_kind(
    *,
    space_version: int,
    n_rule: str,
    only_criterion: bool,
    seed: int,
    reps: int | None,
    null_reps: int | None,
    zs: Sequence[float],
    setup_given: bool,
    trial: bool,
    null: bool = False,
) -> RunKind:
    """Which registered run a command line is. `first`: the measurement of ADR-056 as it was. `after` / `before`:
    the two runs of ADR-060 (space v4 with the cell rule; the criterion cells on space v3 with the raw rule), with
    the registered seed and replications only. Anything else is refused (ValueError) unless it is an explicit
    `trial`, which never prints pass counts and never writes a report: a forgotten flag must not start an
    unregistered measurement on the registered markets."""
    if trial:
        return "trial"
    variant = (space_version, n_rule)
    kind: RunKind | None = None
    if variant == VARIANTS["after"] and not only_criterion:
        kind = "after"
    elif variant == VARIANTS["before"] and only_criterion:
        kind = "before"
    elif variant == VARIANTS["before"] and not setup_given and null_reps is None and seed == FIRST_SEED:
        return "first"
    if kind is None:
        raise ValueError(
            f"not a registered run: space version {space_version}, N rule {n_rule}, only_criterion {only_criterion}, "
            f"seed {seed} (ADR-056: v3 / raw / seed {FIRST_SEED}; ADR-060 after: v4 / cell; before: v3 / raw / "
            "--only-criterion). Use --trial for anything else"
        )
    problems: list[str] = []
    if seed != REMEASURE_SEED:
        problems.append(f"seed {seed} (registered: {REMEASURE_SEED})")
    if reps not in (None, REPS):
        problems.append(f"--reps {reps} (registered: {REPS})")
    if null_reps not in (None, NULL_REPS_REMEASURE):
        problems.append(f"--null-reps {null_reps} (registered: {NULL_REPS_REMEASURE})")
    if not set(zs) <= set(REQUIRED_Z):
        problems.append(f"--z {list(zs)} (registered: {list(REQUIRED_Z)})")
    if kind == "before" and not setup_given:
        problems.append("the before run reads the N and the strengths of the after run's setup file: give --setup")
    if kind == "before" and null:
        problems.append("--null (the before run measures the four criterion cells only)")
    if problems:
        raise ValueError(f"the {kind} run of ADR-060 is registered otherwise: " + "; ".join(problems))
    return kind


def key_of(row: Mapping[str, object]) -> Key:
    return str(row["alpha"]), float(cast(float, row["z"])), str(row["family"]), int(cast(int, row["rep"]))


def design_keys(kind: RunKind, *, zs: Sequence[float] = REQUIRED_Z, null: bool = True) -> list[Key]:
    """Every batch of a registered run of ADR-060 (the whole design by default; `zs` / `null` narrow it to what one
    call asks for)."""
    if kind == "before":
        return [(c.alpha, c.z, c.family, rep) for c in criterion_conditions(zs) for rep in range(REPS)]
    if kind != "after":
        raise ValueError(f"{kind}: only the runs of ADR-060 have a registered design here")
    out: list[Key] = []
    if null:
        out += [(c.alpha, c.z, c.family, rep) for c in null_conditions() for rep in range(NULL_REPS_REMEASURE)]
    out += [(c.alpha, c.z, c.family, rep) for c in conditions(zs) for rep in range(REPS)]
    return out


def variant_problem(rows: Sequence[Mapping[str, object]], kind: RunKind, variant: Mapping[str, object]) -> str | None:
    """Why this run may not append to a state file with these rows (None: it may). Rows of the first measurement
    carry no variant; a run of ADR-060 or a trial appends only to rows of exactly its own space version and N
    rule (decision 5)."""
    carrying = [r for r in rows if "space_version" in r or "n_rule" in r]
    if kind == "first":
        return f"{len(carrying)} rows of a re-measurement or a trial are in this state file" if carrying else None
    plain = len(rows) - len(carrying)
    mine = {**variant, "trial": kind == "trial"}  # a trial never appends to a registered run's file, nor back
    other = sum(1 for r in carrying if any(r.get(k, False) != v for k, v in mine.items()))
    if plain or other:
        return (
            f"{plain} rows without a variant and {other} rows of another space version, N rule or kind of run "
            f"than {mine} are in this state file"
        )
    return None


def report_problems(
    after: Sequence[Mapping[str, object]], before: Sequence[Mapping[str, object]], *, seed: int
) -> list[str]:
    """Why the report of ADR-060 may not be written yet (empty: it may). Both runs must hold their whole
    registered design exactly once, each in its registered variant, on the registered seed, and nothing else.
    Only batch counts are named."""
    out: list[str] = []
    if seed != REMEASURE_SEED:
        out.append(f"the setup was fixed with seed {seed}, not the registered {REMEASURE_SEED}")
    for kind, rows in (("after", after), ("before", before)):
        version, rule = VARIANTS[cast(RunKind, kind)]
        wrong = sum(1 for r in rows if (r.get("space_version"), r.get("n_rule")) != (version, rule))
        if wrong:
            out.append(f"{kind}: {wrong} rows are not space version {version} / N rule {rule}")
        if trials := sum(1 for r in rows if r.get("trial") is True):
            out.append(f"{kind}: {trials} rows are of a trial run")
        wanted = set(design_keys(cast(RunKind, kind)))
        have = {key_of(r) for r in rows}
        if doubled := len(rows) - len(have):  # two processes on one state file: every rate would be off
            out.append(f"{kind}: {doubled} batches are there more than once")
        if missing := len(wanted - have):
            out.append(f"{kind}: {missing} of {len(wanted)} batches are missing")
        if extra := len(have - wanted):
            out.append(f"{kind}: {extra} batches are outside the registered design")
    return out


def closing_line(
    kind: RunKind,
    rows: Sequence[Mapping[str, object]],
    *,
    ran: int,
    wanted: Sequence[Key],
    seconds_per_batch: float | None,
    report: str | None,
    waiting: Sequence[str] = (),
) -> dict[str, object]:
    """What a call prints when it ends. A run of ADR-060 or a trial names batch counts, failures and time only
    (decision 9); the first measurement keeps the line it always printed."""
    done = {key_of(r) for r in rows}
    failed = sum(1 for r in rows if r.get("cause") in FAILED_CAUSES)
    per_batch = None if seconds_per_batch is None else round(seconds_per_batch, 1)
    if kind == "first":
        return {
            "ran": ran,
            "batches": len(rows),
            "seconds_per_batch": per_batch,
            "candidates": sum(1 for r in rows if r.get("cause") == "candidate"),
            "errors": sum(1 for r in rows if r.get("cause") == "error"),
            "report": report,
        }
    return {
        "kind": kind,
        "ran": ran,
        "batches": len(rows),
        "this_call_missing": len(set(wanted) - done),
        "seconds_per_batch": per_batch,
        "failed": failed,
        "report": report,
        "report_waits_for": list(waiting),
    }


def oracle_tail(alpha: Alpha, closes: F64, days: int) -> F64:
    """Decision 6: the oracle's pnl on the live bars of the last `days` decisions of a synthetic market's close
    matrix (T x N). A synthetic panel repeats its last closes (the final decisions have no new bar): those
    decisions belong to the split but nothing moves on them, for the oracle as for any strategy. The window
    keeps the split's start and leaves the dead bars out, so it has `days` minus the dead bars."""
    rets = np.nan_to_num(np.diff(np.log(closes), axis=0), nan=0.0)
    live = np.flatnonzero(np.any(rets != 0.0, axis=1))
    if live.shape[0] == 0:
        return np.zeros(0, dtype=np.float64)
    dead = rets.shape[0] - (int(live[-1]) + 1)
    pnl = oracle_pnl(alpha, rets[: int(live[-1]) + 1])
    keep = days - dead
    return np.asarray(pnl[-keep:] if keep > 0 else pnl[:0], dtype=np.float64)


# ---- ADR-062: the measurements V0' (space v5, raw N, realistic quote volume: the new baseline) and V1 (V0' with
# every S0-passing candidate sent to S2). The same seed gives both the same markets; they are read as pairs.

PAIRED_SEED = 58  # decision 3
PAIRED_VARIANT: tuple[int, str] = (5, "raw")  # (space version, N rule) of both
PAIRED_KINDS: tuple[RunKind, ...] = ("v0p", "v1")
PAIRED_NULL_REPS = NULL_REPS_REMEASURE
MCNEMAR_ALPHA = 0.05  # decision 8.2
ORACLE_GAIN = 0.10  # decision 8.3
ORACLE_GAIN_EXACT = Fraction(1, 10)  # compared in whole counts: 30/100 - 20/100 is not 0.1 in floating point
AdoptionVerdict = Literal["adopt", "keep", "no_trust"]


def paired_conditions(kind: RunKind, zs: Sequence[float] = REQUIRED_Z) -> list[Condition]:
    """Decision 2: the criterion cells, and in V0' the model cells of the same alphas (a model cell sends every
    point to S2 already, so V1 would repeat V0' there and does not run them)."""
    out: list[Condition] = []
    for z in zs:
        for alpha in CRITERION_ALPHAS:
            out.append(Condition(alpha, z, PAIRS[alpha][0], "expressible"))
            if kind == "v0p":
                out.extend(Condition(alpha, z, model, model) for model in MODEL_CELLS)
    return out


def paired_null_conditions(kind: RunKind) -> list[Condition]:
    families = [PAIRS[alpha][0] for alpha in CRITERION_ALPHAS] + (list(MODEL_CELLS) if kind == "v0p" else [])
    return [Condition("none", 0.0, f, "null") for f in families]


def paired_design_keys(kind: RunKind, *, zs: Sequence[float] = REQUIRED_Z, null: bool = True) -> list[Key]:
    """Every batch of a registered run of ADR-062 (`zs` / `null` narrow it to what one call asks for)."""
    if kind not in PAIRED_KINDS:
        raise ValueError(f"{kind}: not a run of ADR-062")
    out: list[Key] = []
    if null:
        out += [(c.alpha, c.z, c.family, rep) for c in paired_null_conditions(kind) for rep in range(PAIRED_NULL_REPS)]
    out += [(c.alpha, c.z, c.family, rep) for c in paired_conditions(kind, zs) for rep in range(REPS)]
    return out


def paired_run_kind(
    *,
    funnel: str,
    space_version: int,
    n_rule: str,
    only_criterion: bool,
    seed: int,
    reps: int | None,
    null_reps: int | None,
    zs: Sequence[float],
    setup_given: bool,
    trial: bool,
) -> RunKind:
    """Which run of ADR-062 a command line with `--funnel` is: the registered seed, variant and replications, or
    an explicit `trial` (no pass counts, no report, a state file of its own). Anything else is refused."""
    if funnel not in PAIRED_KINDS:
        raise ValueError(f"--funnel {funnel}: one of {list(PAIRED_KINDS)}")
    if trial:
        return "trial"
    kind: RunKind = funnel
    problems: list[str] = []
    if (space_version, n_rule) != PAIRED_VARIANT:
        problems.append(f"space version {space_version} / N rule {n_rule} (registered: 5 / raw)")
    if seed != PAIRED_SEED:
        problems.append(f"seed {seed} (registered: {PAIRED_SEED})")
    if reps not in (None, REPS):
        problems.append(f"--reps {reps} (registered: {REPS})")
    if null_reps not in (None, PAIRED_NULL_REPS):
        problems.append(f"--null-reps {null_reps} (registered: {PAIRED_NULL_REPS})")
    if not set(zs) <= set(REQUIRED_Z):
        problems.append(f"--z {list(zs)} (registered: {list(REQUIRED_Z)})")
    if only_criterion:
        problems.append("--only-criterion (the cells of a run of ADR-062 are fixed by --funnel)")
    if kind == "v1" and not setup_given:
        problems.append("V1 reads the N, the strengths and the quote volumes of V0''s setup file: give --setup")
    if problems:
        raise ValueError(f"the {kind} run of ADR-062 is registered otherwise: " + "; ".join(problems))
    return kind


def v1_setup_problem(setup: Mapping[str, object]) -> str | None:
    """ADR-062 decision 3: V0' fixes the N, the symbols, the strengths and the quote volumes, V1 only reads them.
    Why this setup cannot be the one V0' wrote (None: it can). A mistyped `--setup` would otherwise let V1 fix
    a setup of its own."""
    missing = [k for k in ("start_n", "symbols", "strengths", "quote_volume") if not setup.get(k)]
    return f"the setup of V0' is missing or has no {', '.join(missing)}: run --funnel v0p first" if missing else None


def setup_changed(loaded: Mapping[str, object] | None, setup: Mapping[str, object]) -> bool:
    """Whether the setup a run ends up with differs from the one it read (`loaded`: None when there was no file).
    Compared as JSON values, so a tuple and the list it is written as are the same thing."""
    return loaded is None or json.loads(json.dumps(setup)) != loaded


def save_setup(path: Path, setup: Mapping[str, object], *, loaded: Mapping[str, object] | None, kind: RunKind) -> bool:
    """The one place a setup file is written: only when the run changed it (True: written).

    A run that only reads its setup (a restart, the second run of a pair) leaves the file as it is, bytes and
    modification time: a setup shared by two runs is evidence of what both were measured against. V1 never
    writes (ADR-062 decision 3: V0' fixes the setup, V1 reads it), so a V1 that would change it is refused
    instead of measuring against values V0' never fixed.
    """
    if not setup_changed(loaded, setup):
        return False
    if kind in ("m1b", "m1c"):  # T1 M1: m1a fixes the shared setup, the other two only read it
        raise ValueError(f"{kind} only reads the setup m1a fixed and would change it: start m1a first")
    shared = (
        isinstance(loaded, Mapping)
        and cast(Mapping[str, object], loaded.get("design", {})).get("measurement") == "t1-m1"
    )
    if kind == "trial" and shared:  # M1-0 (a trial) may read the evidence file of M1, never change it
        raise ValueError("a trial would change the shared M1 setup: give the trial a --setup of its own")
    if kind == "v1":
        before = loaded or {}
        differs = sorted(k for k in {*before, *setup} if json.loads(json.dumps(setup.get(k))) != before.get(k))
        raise ValueError(
            f"V1 only reads the setup V0' fixed, and this run would change {', '.join(differs)}: "
            "the setup file is not written; start V1 with the registered arguments on V0''s setup"
        )
    path.write_text(json.dumps(setup, indent=1), encoding="utf-8")
    return True


def paired_variant(kind: RunKind) -> dict[str, object]:
    """What every row of a run of ADR-062 carries (a state file never mixes two of these)."""
    return {"space_version": PAIRED_VARIANT[0], "n_rule": PAIRED_VARIANT[1], "funnel": kind}


def paired_report_problems(
    v0p: Sequence[Mapping[str, object]], v1: Sequence[Mapping[str, object]], *, seed: int
) -> list[str]:
    """Why the report of ADR-062 may not be written yet (empty: it may): both runs hold their whole registered
    design exactly once, in their own variant, on the registered seed. Only batch counts are named."""
    out: list[str] = []
    if seed != PAIRED_SEED:
        out.append(f"the setup was fixed with seed {seed}, not the registered {PAIRED_SEED}")
    for kind, rows in (("v0p", v0p), ("v1", v1)):
        mine = paired_variant(cast(RunKind, kind))
        wrong = sum(1 for r in rows if any(r.get(k) != v for k, v in mine.items()))
        if wrong:
            out.append(f"{kind}: {wrong} rows are not {mine}")
        if trials := sum(1 for r in rows if r.get("trial") is True):
            out.append(f"{kind}: {trials} rows are of a trial run")
        wanted = set(paired_design_keys(cast(RunKind, kind)))
        have = {key_of(r) for r in rows}
        if doubled := len(rows) - len(have):
            out.append(f"{kind}: {doubled} batches are there more than once")
        if missing := len(wanted - have):
            out.append(f"{kind}: {missing} of {len(wanted)} batches are missing")
        if extra := len(have - wanted):
            out.append(f"{kind}: {extra} batches are outside the registered design")
    return out


def mcnemar_p(gained: int, lost: int) -> float:
    """Exact one-sided McNemar test: the probability of `gained` or more of the `gained + lost` discordant pairs
    going one way when either way is equally likely (1.0 without a discordant pair)."""
    if gained < 0 or lost < 0:
        raise ValueError(f"counts must not be negative, got {gained}, {lost}")
    n = gained + lost
    return float(sum(math.comb(n, k) for k in range(gained, n + 1)) / 2**n)


@dataclass(frozen=True, slots=True)
class NullHits:
    reps: int
    candidate_reps: int  # replications with a candidate in any of the counted null cells
    validated_reps: int  # ... with a batch that also passed the validator rule
    batches: int
    candidate_batches: int
    validated_batches: int

    @property
    def trusted(self) -> bool:
        """Decision 7: the Wilson 95 % upper bound of the validated replications is at most 0.05."""
        return self.reps > 0 and wilson(self.validated_reps / self.reps, self.reps)[1] <= NULL_UPPER


@dataclass(frozen=True, slots=True)
class M1Kind:
    """One registered M1 run (T1 design §F.1). `confirm`: confirmation length factor (2 = the x2 switch);
    `selection_sr`: the campaign's selection (ADR-057); every M1 market is prefix-stable (§F.2)."""

    zs: tuple[float, ...]
    confirm: int = 1
    selection_sr: str = "raw"
    prefix_stable: bool = True
    # what `rule_candidates` assumes of the runner: its cause is R0's (raw N, the ADR-049 bar)
    n_rule: str = "raw"
    stage1_rule: str = "r0"


M1_SEED = 59  # T1 design §F.1: a new seed after ADR-062's 58
M1_SPACE_VERSION = 5  # the c3 spaces (ADR-061), as ADR-062's V0'
M1_N_RULE = "raw"  # raw N: the runner judges R0 (rule_candidates assumes it)
CRASH_QUANTILE = 0.01  # improvement 4: the base's crash-day level
OVERFIT_Z = 6.0  # the overfit defect plants its alpha at this oracle z
M1_REPS = 43  # signal replications per condition (ADR-060 size)
M1_NULL_REPS = 222  # null replications per family: 4 x 222 = 888 null batches (T1 design §B.3, decision 11)
M1_KINDS: dict[str, M1Kind] = {
    "m1a": M1Kind(zs=(2.0, 3.0, 4.0)),  # rules R0..R2 re-scored on the same rows, the z power curve
    "m1b": M1Kind(zs=(3.0,), confirm=2),  # confirmation x2
    "m1c": M1Kind(zs=(3.0,), selection_sr="residual"),  # residual SR selection
}
M1_RULES = ("r0", "r1", "r2")
_BARS = {"r1": "bar_r1", "r2": "bar_r2"}


def rule_candidates(summary: Mapping[str, object], cause: str) -> dict[str, bool]:
    """Whether the batch is a stage-1 candidate under each rule (T1 design §B). The runner judged R0 (`cause`);
    R1 / R2 relax only the pooled bar, so a batch below R0's bar passes them iff it reached the pooled comparison
    (cause candidate or below_bar with a positive cross SR) and its pooled SR clears their bar. The runner must
    have judged with n_rule raw and stage1_rule r0 (the M1 kinds): a cell-rule row is refused."""
    if summary.get("pooled_threshold_raw") is not None or summary.get("cell_judged") is not None:
        raise ValueError("rule_candidates needs a raw-N runner: this row was judged under the cell rule")
    out = {"r0": cause == "candidate"}
    pooled = summary.get("pooled_sr")
    reached = (
        cause in ("candidate", "below_bar")
        and _positive(summary.get("cross_sr"))
        and summary.get("not_cell_best") is not True
    )
    for rule, key in _BARS.items():
        bar = summary.get(key)
        out[rule] = (
            reached and isinstance(pooled, int | float) and isinstance(bar, int | float) and float(pooled) > float(bar)
        )
    return out


def loose_candidate(summary: Mapping[str, object], cause: str) -> bool:
    """T1 design §F.2-1: the harness runs the validator on every batch some rule passes."""
    return any(rule_candidates(summary, cause).values())


def m1_fields(
    summary: Mapping[str, object],
    cause: str,
    *,
    validated_loose: bool | None,
    insufficient_loose: bool = False,
    reasons_loose: Sequence[str] = (),
    s3_sr_gross: float | None = None,
    holdout_kurtosis: float | None = None,
    crash_days: int | None = None,
) -> dict[str, object]:
    """The M1 columns of a row (T1 design §F.2-2..4): pooled days and p, the fixed-N bars, every rule's verdict,
    the validator verdict of a loose candidate (with its insufficient flag and reasons), the S3 SR before costs
    (improvement 5) and the holdout's kurtosis and resampled crash days (improvement 4). ADR-067 addendum 2: the
    raw SRs and the cause judged on them (ADR-057 decision 3), which the runner fills under the residual selection
    only; under the raw selection they are None and the main columns are the raw ones."""
    return {
        "pooled_days": summary.get("pooled_days"),
        "pooled_p": summary.get("pooled_p"),
        "bar_r1": summary.get("bar_r1"),
        "bar_r2": summary.get("bar_r2"),
        "rule_candidates": rule_candidates(summary, cause),
        "validated_loose": validated_loose,
        "insufficient_loose": insufficient_loose,
        "reasons_loose": list(reasons_loose),
        "s3_sr_gross": s3_sr_gross,
        "holdout_kurtosis": holdout_kurtosis,
        "crash_days": crash_days,
        **{key: summary.get(key) for key in RAW_COLUMNS},
    }


RAW_COLUMNS = ("best_sr_net_raw", "s3_sr_raw", "cross_sr_raw", "pooled_sr_raw", "cause_raw")


@dataclass(frozen=True, slots=True)
class NullFamilyRow:
    """ADR-069 decision 1: one (family, sizing) group of a run's null. `mean_z` / `se`: the own S3 SR on the own
    confirmation scale (SR x sqrt(days)) over the batches whose S3 ran; `mean_z_raw`: the same on the raw SR when
    the rows carry it (residual selection), else None."""

    family: str
    sizing: str
    batches: int
    measured: int
    mean_z: float | None
    se: float | None
    r0_candidates: int
    mean_z_raw: float | None


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def null_family_table(rows: Sequence[Mapping[str, object]], *, own_days: int) -> list[NullFamilyRow]:
    """ADR-069 decision 1: the null by family x sizing (a diagnostic; verdicts use the whole registered null)."""
    groups: dict[tuple[str, str], list[Mapping[str, object]]] = {}
    for row in rows:
        if row.get("alpha") == "none":
            groups.setdefault((str(row.get("family")), str(row.get("sizing"))), []).append(row)
    scale = math.sqrt(own_days)
    out: list[NullFamilyRow] = []
    for (family, sizing), group in sorted(groups.items()):
        zs = [v * scale for r in group if (v := _number(r.get("s3_sr"))) is not None]
        raw = [v * scale for r in group if (v := _number(r.get("s3_sr_raw"))) is not None]
        mean = sum(zs) / len(zs) if zs else None
        se = None
        if mean is not None and len(zs) > 1:
            se = math.sqrt(sum((z - mean) ** 2 for z in zs) / (len(zs) - 1)) / math.sqrt(len(zs))
        cand = sum(1 for r in group if cast(Mapping[str, bool], r["stages"]).get("candidate") is True)
        out.append(
            NullFamilyRow(family, sizing, len(group), len(zs), mean, se, cand, sum(raw) / len(raw) if raw else None)
        )
    return out


def provenance_problem(rows: Sequence[Mapping[str, object]], settings_digest: str) -> str | None:
    """ADR-067 addendum 2: why a run may not append to these rows (None: it may). Every row names the settings
    digest it ran under; rows without one (written before the addendum) or with another one are another run. The
    code sha is recorded, not compared: a later commit that leaves the settings alone is the same run."""
    other = sum(1 for r in rows if r.get("settings_digest") != settings_digest)
    if other:
        return f"{other} rows were written without the settings digest {settings_digest[:12]}… (another run)"
    return None


def rescore(rows: Sequence[Mapping[str, object]], rule: str) -> list[dict[str, object]]:
    """The rows as `rule` would have judged them (T1 design §B.2): candidate per `rule_candidates`, validated by
    the verdict the harness took for every loose candidate. R0 leaves a row as it was."""
    if rule not in M1_RULES:
        raise ValueError(f"unknown stage-1 rule {rule!r}; one of {M1_RULES}")
    out: list[dict[str, object]] = []
    for row in rows:
        flags = row.get("rule_candidates")
        if not isinstance(flags, Mapping):
            raise ValueError("a row without rule_candidates (not an M1 row) cannot be re-scored")
        new = dict(row)
        if rule != "r0":
            candidate = cast(Mapping[str, bool], flags).get(rule) is True
            validated = candidate and row.get("validated_loose") is True
            st = dict(cast(Mapping[str, bool], row["stages"]))
            st["candidate"], st["validated"] = candidate, validated
            new["stages"] = st
            new["validated"] = validated if candidate else None
            # the verdict's other columns follow it (review of step 5): the loose verdict's, or none at all
            reasons = list(cast(Sequence[str], row.get("reasons_loose", []))) if candidate else []
            new["insufficient"] = candidate and row.get("insufficient_loose") is True
            new["reasons"] = reasons
            new["lag_stress_failed"] = any("stress lag" in r for r in reasons)
            if candidate:
                new["cause"] = "candidate"
            elif row.get("cause") == "candidate":
                new["cause"] = "below_bar"
        out.append(new)
    return out


def m1_variant(m1: str) -> dict[str, object]:
    """What every row of an M1 run carries (a state file never mixes two runs)."""
    return {"space_version": PAIRED_VARIANT[0], "n_rule": PAIRED_VARIANT[1], "m1": m1}


def m1_run_kind(
    *,
    m1: str,
    seed: int,
    reps: int | None,
    null_reps: int | None,
    zs: Sequence[float],
    space_version: int,
    n_rule: str,
    trial: bool,
    seed_registered: int = M1_SEED,  # a registered harness v2 run has its own seed (V2_SEEDS)
) -> RunKind:
    """Which M1 run a command line with `--m1` is (T1 design §F.1): the registered one, or an explicit `trial`
    (M1-0: anything goes, no report). Anything else is refused."""
    if m1 not in M1_KINDS:
        raise ValueError(f"--m1 {m1}: one of {list(M1_KINDS)}")
    if trial:
        return "trial"
    kind = M1_KINDS[m1]
    problems: list[str] = []
    if (space_version, n_rule) != (PAIRED_VARIANT[0], kind.n_rule):
        problems.append(f"space version {space_version} / N rule {n_rule} (registered: 5 / raw)")
    if seed != seed_registered:
        problems.append(f"seed {seed} (registered: {seed_registered})")
    if reps not in (None, M1_REPS):
        problems.append(f"--reps {reps} (registered: {M1_REPS})")
    if null_reps not in (None, M1_NULL_REPS):
        problems.append(f"--null-reps {null_reps} (registered: {M1_NULL_REPS})")
    if not set(zs) <= set(kind.zs):
        problems.append(f"--z {list(zs)} (registered: {list(kind.zs)})")
    if problems:
        raise ValueError(f"the {m1} run of T1 is registered otherwise: " + "; ".join(problems))
    return cast(RunKind, m1)


M2_HOLDOUT_DAYS = 700  # the harness holdout (tools/measure_funnel_power.HOLDOUT_DAYS)
M2_SEED = 60  # T1 design §F.3: M2 (the precise calibration set) on a seed of its own, after M1's 59


@dataclass(frozen=True, slots=True)
class DefectPlan:
    """How a planted defect changes a replication's markets (T1 design §F.2-5): `leak` shows every decision the
    next bar (a lookahead; the lag stress must catch it); `research_alpha` plants an alpha in the selection /
    confirmation markets only (an overfit the holdout lacks); `holdout_days` below the validator's minimum gives
    no verdict (insufficient)."""

    leak: bool = False
    research_alpha: str | None = None
    holdout_days: int = M2_HOLDOUT_DAYS


DEFECT_PLANS: dict[str, DefectPlan] = {
    "lookahead": DefectPlan(leak=True),
    # an alpha the case's family expresses (mean_reversion <- slow_reversion), so the funnel does pick it up
    "overfit": DefectPlan(research_alpha="slow_reversion"),
    "short_holdout": DefectPlan(holdout_days=599),  # ADR-042 addendum: 600 days at least
}


def defect_plan(defect: str | None) -> DefectPlan:
    if defect is None:
        return DefectPlan()
    if defect not in DEFECT_PLANS:
        raise ValueError(f"unknown defect {defect!r}; one of {list(DEFECT_PLANS)}")
    return DEFECT_PLANS[defect]


def market_alpha(
    alpha: str, strength: float, plan: DefectPlan, strengths: Mapping[str, float], *, research: bool
) -> tuple[str, float]:
    """The alpha and strength a replication's market carries: the case's own, except that an overfit plan puts
    its alpha (at z 6) into the selection / confirmation markets only; the holdout keeps the case's."""
    if research and plan.research_alpha is not None:
        return plan.research_alpha, strengths[f"{plan.research_alpha}:{OVERFIT_Z:g}"]
    return alpha, strength


def _market_days(closes: F64) -> F64:
    """Equal-weight daily log return of a daily market (T x N closes; missing closes skipped per day)."""
    logs = np.log(np.asarray(closes, dtype=np.float64))
    with np.errstate(all="ignore"):
        steps = np.diff(logs, axis=0)
    counts = np.sum(np.isfinite(steps), axis=1)
    sums = np.nansum(np.where(np.isfinite(steps), steps, np.nan), axis=1)
    return np.asarray(sums[counts > 0] / counts[counts > 0], dtype=np.float64)


def crash_level_of(closes: F64) -> float:
    """Improvement 4: the base market's crash-day level (1 % quantile of its equal-weight daily return)."""
    return float(np.quantile(_market_days(closes), CRASH_QUANTILE))


def holdout_tail(closes: F64, *, crash: float, skip: int = 0) -> tuple[float, int]:
    """Improvement 4 (T1 design §F.4): the excess kurtosis of the equal-weight daily log return of a daily
    holdout market (T x N closes, the first `skip` rows a warm-up that is not the holdout) and the number of its
    days below `crash` (the base's crash-day level)."""
    ret = _market_days(np.asarray(closes, dtype=np.float64)[skip:])
    centred = ret - float(np.mean(ret)) if len(ret) else ret
    m2 = float(np.mean(centred**2)) if len(ret) else 0.0
    kurt = float(np.mean(centred**4)) / m2**2 - 3.0 if m2 > 0 else math.nan
    return kurt, int(np.sum(ret < crash))


def in_sample_sr_of(summary: Mapping[str, object]) -> float:
    """The in-sample SR the validator's shrink floor reads: the raw pooled SR whenever the summary has one
    (residual selection, ADR-057 decision 5; 0.0 is a value), else the pooled SR."""
    raw = summary.get("pooled_sr_raw")
    return float(cast(float, raw if raw is not None else summary["pooled_sr"]))


def m1_design_keys(m1: str) -> list[Key]:
    """Every batch of a registered M1 run: the four V0' null families x 222 and the kind's z x 6 cells x 43."""
    kind = M1_KINDS[m1]
    out: list[Key] = [
        (c.alpha, c.z, c.family, rep) for c in paired_null_conditions("v0p") for rep in range(M1_NULL_REPS)
    ]
    out += [(c.alpha, c.z, c.family, rep) for c in paired_conditions("v0p", kind.zs) for rep in range(M1_REPS)]
    return out


def m1_report_problems(
    rows: Sequence[Mapping[str, object]], m1: str, *, seed: int, registered_seed: int = M1_SEED
) -> list[str]:
    """Why the M1 report may not be written yet (empty: it may): the whole registered design once, in its own
    variant, no trial row, on the registered seed (T1 design §F.6-3: no counts before the run is whole).
    `registered_seed` is the run's own registered seed: 59 for the v1 runs, the v2 seed for a registered harness v2
    run (as `m1_run_kind`'s `seed_registered`; c3 to-do (3)). The design checked is still the v1 M1 design."""
    out: list[str] = []
    if seed != registered_seed:
        out.append(f"the setup was fixed with seed {seed}, not the registered {registered_seed}")
    mine = m1_variant(m1)
    if wrong := sum(1 for r in rows if any(r.get(k) != v for k, v in mine.items())):
        out.append(f"{m1}: {wrong} rows are not {mine}")
    if trials := sum(1 for r in rows if r.get("trial") is True):
        out.append(f"{m1}: {trials} rows are of a trial run")
    wanted = set(m1_design_keys(m1))
    have = {key_of(r) for r in rows}
    if doubled := len(rows) - len(have):
        out.append(f"{m1}: {doubled} batches are there more than once")
    if missing := len(wanted - have):
        out.append(f"{m1}: {missing} of {len(wanted)} batches are missing")
    if extra := len(have - wanted):
        out.append(f"{m1}: {extra} batches are outside the registered design")
    return out


def render_m1(
    rows: Sequence[Mapping[str, object]],
    *,
    kind: str,
    start_n: Mapping[str, int],
    seconds_per_batch: float | None,
    own_days: int,
    seed: int = M1_SEED,
) -> str:
    """The M1 report (T1 design §F): every stage-1 rule re-scored on the same rows, the planted alphas by rule
    and z, and the null by rule with its Wilson bound and expected false candidates against k; then the null by
    family x sizing on the own confirmation of `own_days` (ADR-069 decision 1, a diagnostic). Selection by the
    registered rule (§B.3) is the ADR's step, on these numbers, after an independent recount."""
    k = DecisionRule().k
    lines = [
        f"# T1 측정 {kind} (시드 {seed})",
        "",
        f"- 시작 N(고정): {sum(start_n.values())}, 배치 {len(rows)}개, 배치당 "
        + ("미측정" if seconds_per_batch is None else f"{seconds_per_batch:.1f}초"),
        "",
        "## 심은 알파: 규칙별 후보와 검증기 통과",
        "",
        "| 규칙 | 알파 | z | 배치 | 후보 | 통과 |",
        "|---|---|---|---|---|---|",
    ]
    signal = [r for r in rows if r.get("alpha") != "none"]
    null = [r for r in rows if r.get("alpha") == "none"]
    for rule in M1_RULES:
        scored = rescore(signal, rule)
        for alpha, z in sorted({(str(r["alpha"]), float(cast(float, r["z"]))) for r in scored}):
            cell = [r for r in scored if r["alpha"] == alpha and float(cast(float, r["z"])) == z]
            cand = sum(cast(Mapping[str, bool], r["stages"])["candidate"] for r in cell)
            passed = sum(cast(Mapping[str, bool], r["stages"])["validated"] for r in cell)
            lines.append(f"| {rule} | {alpha} | {z:g} | {len(cell)} | {cand} | {passed} |")
    lines += [
        "",
        "## 귀무: 규칙별 (배치 단위, T1 설계 §B.3)",
        "",
        "| 규칙 | 배치 | 후보 | Wilson 95% 상한 | 최종 통과 | 기대 거짓 후보 수 |",
        "|---|---|---|---|---|---|",
    ]
    for rule in M1_RULES:
        scored = rescore(null, rule)
        n = len(scored)
        cand = sum(cast(Mapping[str, bool], r["stages"])["candidate"] for r in scored)
        final = sum(cast(Mapping[str, bool], r["stages"])["validated"] for r in scored)
        upper = wilson(cand / n, n)[1] if n else math.nan
        lines.append(f"| {rule} | {n} | {cand} | {upper:.4f} | {final} | {expected_false(n, cand):.1f} |")
    lines += ["", f"- 기대 거짓 후보 수는 검증기 질의 예산 k = {k}과 견준다(v2.5 P11)."]
    lines += [
        "",
        "## 귀무: 계열·비중별 (ADR-069 결정 1, 진단: 판정에 쓰지 않는다)",
        "",
        f"자기 z = 자기 S3 SR x √{own_days}(자기 확인 일수). 원래 SR 열은 잔차 선택(m1c)에서만 있다.",
        "",
        "| 계열 | 비중 | 배치 | S3 잰 배치 | 자기 z 평균 | 표준오차 | R0 후보 | 자기 z 평균(원래 SR) |",
        "|---|---|---|---|---|---|---|---|",
    ]

    def show(value: float | None, fmt: str) -> str:
        return "—" if value is None else format(value, fmt)

    for t in null_family_table(null, own_days=own_days):
        lines.append(
            f"| {t.family} | {t.sizing} | {t.batches} | {t.measured} | {show(t.mean_z, '+.3f')} | "
            f"{show(t.se, '.3f')} | {t.r0_candidates} | {show(t.mean_z_raw, '+.3f')} |"
        )
    return "\n".join(lines) + "\n"


def expected_false(batches: int, candidates: int) -> float:
    """v2.5 P11: the false candidates a run of `batches` null batches can produce at the Wilson 95 % upper bound
    of the observed per-batch rate (read against the validator's k)."""
    if batches <= 0:
        return 0.0
    return batches * wilson(candidates / batches, batches)[1]


def null_hits(rows: Sequence[Mapping[str, object]], families: Sequence[str] | None = None) -> NullHits:
    """The null of one run, by replication (the cells of a replication share its markets) and by batch."""
    cand: dict[int, bool] = {}
    done: dict[int, bool] = {}
    batches = cand_b = done_b = 0
    for row in rows:
        if row.get("alpha") != "none" or (families is not None and row.get("family") not in families):
            continue
        flags = cast(Mapping[str, bool], row["stages"])
        rep = int(cast(int, row["rep"]))
        c, v = flags.get("candidate") is True, flags.get("validated") is True
        cand[rep] = cand.get(rep, False) or c
        done[rep] = done.get(rep, False) or v
        batches, cand_b, done_b = batches + 1, cand_b + c, done_b + v
    return NullHits(len(cand), sum(cand.values()), sum(done.values()), batches, cand_b, done_b)


def _recovered(rows: Sequence[Mapping[str, object]]) -> dict[Key, bool]:
    return {key_of(r): cast(Mapping[str, bool], r["stages"]).get("validated") is True for r in rows}


def paired_counts(
    v0p: Sequence[Mapping[str, object]], v1: Sequence[Mapping[str, object]]
) -> dict[tuple[str, float, str], tuple[int, int, int, int]]:
    """Decision 5: per criterion cell (alpha, z, family), the replications both runs have as (recovered in both,
    V0' only, V1 only, neither)."""
    a, b = _recovered(v0p), _recovered(v1)
    out: dict[tuple[str, float, str], tuple[int, int, int, int]] = {}
    for cond in criterion_conditions():
        both = only_a = only_b = neither = 0
        for key in sorted(set(a) & set(b)):
            if key[:3] != (cond.alpha, cond.z, cond.family):
                continue
            both += a[key] and b[key]
            only_a += a[key] and not b[key]
            only_b += b[key] and not a[key]
            neither += not a[key] and not b[key]
        out[(cond.alpha, cond.z, cond.family)] = (both, only_a, only_b, neither)
    return out


def oracle_relative(rows: Sequence[Mapping[str, object]]) -> tuple[int, int]:
    """Decision 6: (recoveries of the criterion cells, replications of those cells whose oracle passed). The ratio
    is the oracle-relative recovery; it is compared inside this measurement only."""
    cells = {(c.alpha, c.z, c.family) for c in criterion_conditions()}
    mine = [r for r in rows if key_of(r)[:3] in cells]
    recovered = sum(1 for r in mine if cast(Mapping[str, bool], r["stages"]).get("validated") is True)
    return recovered, sum(1 for r in mine if r.get("oracle_pass") is True)


@dataclass(frozen=True, slots=True)
class Adoption:
    verdict: AdoptionVerdict
    detail: str
    gained: int  # recovered by V1 only, over the criterion cells
    lost: int  # recovered by V0' only
    p_value: float
    relative_v0p: float | None
    relative_v1: float | None


def adoption(v0p: Sequence[Mapping[str, object]], v1: Sequence[Mapping[str, object]]) -> Adoption:
    """ADR-062 decisions 7 and 8. `no_trust`: V0' misses the null precondition, nothing is concluded. `adopt`: both
    runs meet it, the one-sided exact McNemar test over the criterion cells' pairs gives p <= 0.05 and the
    oracle-relative recovery rises by at least 0.10. `keep` otherwise (the budget of V0' stays)."""
    counts = paired_counts(v0p, v1).values()
    lost, gained = sum(c[1] for c in counts), sum(c[2] for c in counts)
    p = mcnemar_p(gained, lost)

    (hit0, oracle0), (hit1, oracle1) = oracle_relative(v0p), oracle_relative(v1)
    r0 = hit0 / oracle0 if oracle0 else None
    r1 = hit1 / oracle1 if oracle1 else None
    null0, null1 = null_hits(v0p), null_hits(v1)

    def out(verdict: AdoptionVerdict, detail: str) -> Adoption:
        return Adoption(verdict, detail, gained, lost, p, r0, r1)

    if not null0.trusted:
        return out("no_trust", f"V0': null replications with a validated batch {null0.validated_reps} of {null0.reps}")
    why: list[str] = []
    if not null1.trusted:
        why.append(f"V1: null replications with a validated batch {null1.validated_reps} of {null1.reps}")
    if p > MCNEMAR_ALPHA:
        why.append(f"McNemar p {p:.4f} > {MCNEMAR_ALPHA} (V1 only {gained}, V0' only {lost})")
    if r0 is None or r1 is None:
        why.append("no replication with a passing oracle: the oracle-relative recovery is undefined")
    elif Fraction(hit1, oracle1) - Fraction(hit0, oracle0) < ORACLE_GAIN_EXACT:  # exact: a gain of 0.10 is met
        why.append(f"oracle-relative recovery {r0:.3f} -> {r1:.3f}: gain {r1 - r0:.3f} < {ORACLE_GAIN}")
    return out("keep", "; ".join(why)) if why else out("adopt", f"p {p:.4f}, oracle-relative {r0:.3f} -> {r1:.3f}")


def render_paired(
    v0p: Sequence[Mapping[str, object]],
    v1: Sequence[Mapping[str, object]],
    *,
    start_n: Mapping[str, int],
    strengths: Mapping[str, float],
    seconds_per_batch: Mapping[str, float | None],
) -> str:
    """The report of ADR-062 (Korean report text; a measurement, not a performance claim)."""
    verdict = adoption(v0p, v1)
    label = {
        "adopt": "채택 (S1 필터 제거를 c3에 쓴다)",
        "keep": "채택하지 않음 (V0'의 예산을 유지)",
        "no_trust": "판단하지 않음 (V0'가 귀무 전제를 못 채움)",
    }[verdict.verdict]
    lines = [
        "# 측정 V0'·V1: 새 기준과 S1 필터 제거 (ADR-062, v2.5 단계 8a)",
        "",
        "> 공간 v5, 원시 N, 실제 수준의 합성 거래대금에서 심은 알파가 검증기 규칙(ADR-042)까지 통과한 비율이다.",
        "> 성과 주장이 아니다. 조건과 읽는 법은 측정 전에 ADR-062로 등록했다. V0'는 앞의 두 측정과 비교하지 않는다.",
        "",
        f"- 시작 N(고정, 원시 판정 수): {sum(start_n.values())} ({dict(start_n)})",
        f"- 알파 강도(오라클 z에 맞춘 값): {dict(strengths)}",
        "- 배치당 시간: "
        + ", ".join(f"{k} {'-' if v is None else f'{v:.1f}초'}" for k, v in seconds_per_batch.items()),
        f"- 배치 수: V0' {len(v0p)}, V1 {len(v1)}",
        f"- **V1 채택 판정(결정 8): {label}** — {verdict.detail}",
        f"- 짝 비교(규칙 계열 4조건): V1만 회수 {verdict.gained}, V0'만 회수 {verdict.lost}, "
        f"정확 McNemar 단측 p = {verdict.p_value:.4f} (기준 {MCNEMAR_ALPHA})",
        "- 오라클 대비 회수율(4조건 합): "
        + " → ".join("-" if r is None else f"{r:.3f}" for r in (verdict.relative_v0p, verdict.relative_v1))
        + f" (기준: +{ORACLE_GAIN} 이상)",
        "",
        "## 귀무 (결정 7: 최종 단계의 반복 단위가 전제다. 후보 단계는 보고만 한다)",
        "",
        "| 실행 | 귀무 셀 | 반복 | 후보가 나온 반복 | Wilson 95% 상한 | 검증기까지 통과한 반복 | Wilson 95% 상한 |"
        " 전제 | 배치 | 후보 배치 | 통과 배치 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    rule_families = [PAIRS[alpha][0] for alpha in CRITERION_ALPHAS]
    for name, rows, families in (("V0'", v0p, None), ("V0' (규칙 계열만)", v0p, rule_families), ("V1", v1, None)):
        h = null_hits(rows, families)
        cells = len({r["family"] for r in rows if r.get("alpha") == "none"} if families is None else set(families))
        upper = [
            wilson(k / h.reps, h.reps)[1] if h.reps else float("nan") for k in (h.candidate_reps, h.validated_reps)
        ]
        lines.append(
            f"| {name} | {cells} | {h.reps} | {h.candidate_reps} | {upper[0]:.3f} | {h.validated_reps} | "
            f"{upper[1]:.3f} | {'충족' if h.trusted else '불충족'} | {h.batches} | {h.candidate_batches} | "
            f"{h.validated_batches} |"
        )
    whole = {"V0'": null_hits(v0p), "V1": null_hits(v1)}
    lines += [
        "",
        "- 기대 거짓 후보 수(배치 x 배치 상한) "
        + ", ".join(f"{n} {expected_false(h.batches, h.candidate_batches):.1f}" for n, h in whole.items())
        + f" — 검증기 질의 예산 k = {DecisionRule().k}과 견준다(v2.5 P11)",
    ]
    lines += ["", "## 짝 비교 (같은 알파·z·반복 번호는 같은 시장이다)", ""]
    lines += ["| 알파 | z | 계열 | 둘 다 회수 | V0'만 | V1만 | 둘 다 아님 |", "|---|---|---|---|---|---|---|"]
    for (alpha, z, family), (both, only_a, only_b, neither) in paired_counts(v0p, v1).items():
        lines.append(f"| {alpha} | {z:g} | {family} | {both} | {only_a} | {only_b} | {neither} |")
    lines += ["", "## 오라클 (비용 없는 상한. 이 측정 안에서만 비교한다)", ""]
    lines += [
        "| 알파 | z | 반복 | 오라클 통과 | 통과율 | 계열 | V0' 회수 | V1 회수 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    rates = oracle_rates(v0p)
    hit0, hit1 = recovery(v0p), recovery(v1)
    for cond in criterion_conditions():
        n, ok = rates.get((cond.alpha, cond.z), (0, 0))
        key = (cond.alpha, cond.z, cond.role, cond.family)
        got = [str(t[key].recovered) if key in t else "-" for t in (hit0, hit1)]
        share = f"{ok / n:.3f}" if n else "-"
        lines.append(f"| {cond.alpha} | {cond.z:g} | {n} | {ok} | {share} | {cond.family} | {got[0]} | {got[1]} |")
    for title, rows in (("V0'", v0p), ("V1", v1)):
        lines += ["", f"## {title}: 회수율과 단계별 통과 수", "", *_table(rows, raw_column=False)]
    lines += ["", "## ADR-056의 기준으로 읽으면 (비교용. 판정에 쓰지 않는다)", ""]
    lines += ["| 실행 | 알파 | z | 계열 | 회수율 | 기준 |", "|---|---|---|---|---|---|"]
    for title, table in (("V0'", hit0), ("V1", hit1)):
        for cond in criterion_conditions():
            cell = table.get((cond.alpha, cond.z, cond.role, cond.family))
            rate = "-" if cell is None else f"{cell.rate:.3f}"
            lines.append(f"| {title} | {cond.alpha} | {cond.z:g} | {cond.family} | {rate} | {THRESHOLDS[cond.z]} |")
    lines += [
        "",
        "## 읽는 법",
        "- 단계는 누적이다. `candidate`는 결합 기준(원시 N)을 넘은 배치, `validated`는 검증기 규칙까지 통과한 배치다.",
        "- V1은 S0을 통과한 S1 후보 전부를 S2로 보낸다. 모델 셀(combo, ridge)은 V0'에서만 잰다(V1에서 같은 결과다).",
        "- 귀무(`none`) 행의 `candidate`가 거짓 후보, `validated`가 거짓 통과다. 한 반복의 귀무 셀은 같은 시장을 쓴다.",
        "- 원천 구간의 폭락일이 블록 재표집으로 되풀이돼 검증기의 PSR·H0 탈락에 섞였을 수 있다(미확인, ADR-062).",
        "- 결과를 본 뒤 조건을 바꾸지 않는다(ADR-062).",
    ]
    return "\n".join(lines) + "\n"


# ---- harness v2 (t1impl2): the setup keys, the stricter null, the probe's TOST verdict, the repetition correlation

NullSource = Literal["bootstrap", "neutral"]
HARNESS_V2 = 2  # ADR-067 addendum 3: the harness version of the v2 setups (v1 setups have no such key)
SOURCE_NAMES = {"neutral": "neutral-v1", "bootstrap": "bootstrap"}  # ADR-071 decision 6
S1_EXPOSURE_BAR = 0.05  # ADR-070 decision 1 (question 4-1): the S1 bar of the switch, the S3 one
BUDGET_PROBE_S1 = 120  # ADR-070 decision 3: twice the S1 budget of 60
BUDGET_PROBE_EVERY = 3  # ...on the pre-assigned third of the signal replications (rep % 3 == 0)


def harness_v2_design(
    *, source: str, cost: str, switch: str | None, budget_probe: bool, strength_zero: bool
) -> dict[str, object] | None:
    """The setup design keys of a harness v2 run (ADR-071 decision 6, ADR-077 decision 8); None when no v2 option
    is given, so the setups of v1 runs keep their design unchanged. The switch and the budget probe are NOT in the
    design: the off / on pair and the probe share one setup (start N, symbols, strengths), as V0' / V1 and
    m1a..m1c do, and differ on the rows (`harness_v2_variant`)."""
    if source not in SOURCE_NAMES:
        raise ValueError(f"unknown source {source!r}; one of {sorted(SOURCE_NAMES)}")
    if not cost.strip():
        raise ValueError("cost must be 'prior' or a calibration table id")
    if source == "bootstrap" and cost == "prior" and switch is None and not budget_probe and not strength_zero:
        return None
    out: dict[str, object] = {"harness": HARNESS_V2, "source": SOURCE_NAMES[source], "cost": cost}
    out["calibration_draws"] = V2_CALIBRATION_DRAWS  # v2.1: a setup fixed with 8 draws is another setup
    if source == "neutral":
        out |= {"winsor": 0.99, "sign_unit": "day-common"}
        out["strength_zero_rule"] = f"{STRENGTH_ZERO_RULE}-{STRENGTH_ZERO_DRAWS}"
    return out


def harness_v2_variant(*, source: str, cost: str, switch: str | None, budget_probe: bool) -> dict[str, object]:
    """What every row of a harness v2 run says about its run: source, cost, the S1 exposure switch and the S1
    budget. One state file holds one variant (`v2_variant_problem`)."""
    return {
        "v2": {
            "source": SOURCE_NAMES[source],
            "cost": cost,
            "switch": switch,
            "s1_count": BUDGET_PROBE_S1 if budget_probe else None,
            # user decision 2026-12-06 (3): with a table, S1's round trip is calibrated too
            "s1_cost": "prior" if cost == "prior" else "calibrated",
        }
    }


def v2_variant_problem(rows: Sequence[Mapping[str, object]], variant: Mapping[str, object] | None) -> str | None:
    """Rows of another v2 variant (or of a v1 run) in the state file: the keys of a batch are the same across
    variants, so a mixed file would silently skip batches and mix nulls. None = the file fits this run."""
    mine = None if variant is None else variant.get("v2")
    other = next((r.get("v2") for r in rows if r.get("v2") != mine), mine)
    if other != mine:
        return f"the state file holds rows of another harness variant ({other} != {mine})"
    return None


STRENGTH_ZERO_ALPHAS = ("slow_reversion", "cross")  # ADR-071 decision 5
# ADR-071 addendum 4 (harness v2.1, user decision 2026-12-06): 4,000 draws and the 99 % interval of the mean inside
# +-0.2. Until then 200 draws and "|mean| <= 0.2 and <= 2 se", which failed two registered M4-0 (seeds 62, 65) on an
# unbiased source: that rule fails 9.6 % of the time by chance (docs/measurements/2026-12-06-m4zero-review.md).
STRENGTH_ZERO_DRAWS = 4000
STRENGTH_ZERO_RULE = "interval99"
V2_CALIBRATION_DRAWS = 32  # the markets a v2 run fits a strength on (v1 runs: 8, their strengths stay what they were)
V1_CALIBRATION_DRAWS = 8
CALIBRATION_CHECK_DRAWS = 500  # fresh markets a fitted strength is measured on (recorded, not a gate)


def calibration_draws(v2_design: Mapping[str, object] | None) -> int:
    """How many markets a run fits its strengths on: 32 for a harness v2 run (8 left the realised z of a target of
    4 anywhere between 3 and 5), 8 for a v1 run."""
    return V1_CALIBRATION_DRAWS if v2_design is None else V2_CALIBRATION_DRAWS


def calibration_check_record(target: float, mean: float, se: float, draws: int) -> dict[str, object]:
    """One (alpha, z) line of a setup's `calibration_check`: the target z, the oracle z measured at the fitted
    strength on fresh markets, and their gap."""
    return {"target": target, "mean": mean, "se": se, "draws": draws, "gap": mean - target}


def render_calibration_check(setup: Mapping[str, object]) -> list[str]:
    """The report lines of a setup's calibration check (empty without one): target z beside the measured z."""
    raw = setup.get("calibration_check")
    if not isinstance(raw, Mapping) or not raw:
        return []
    lines = ["## 목표 z와 실측 z (보정 점검, 판정에 쓰지 않는다)", ""]
    lines += ["| 알파 | 목표 z | 실측 z | se | 차이 | draws |", "|---|---|---|---|---|---|"]
    for key, line in cast(Mapping[str, object], raw).items():
        if not isinstance(line, Mapping):
            continue
        rec = cast(Mapping[str, object], line)
        target, mean, se = (float(cast(float, rec[k])) for k in ("target", "mean", "se"))
        alpha = str(key).rsplit(":", 1)[0]
        lines.append(f"| {alpha} | {target:g} | {mean:.3f} | {se:.3f} | {mean - target:+.3f} | {rec.get('draws')} |")
    return lines


def strength_zero_record(r: StrengthZero) -> dict[str, object]:
    """One alpha's M4-0 line of the setup: the oracle z at strength 0, its 99 % interval and the validity of
    decision 5 (addendum 4). The measured mean is the record of the source's bias, whatever the verdict."""
    return {
        "mean": r.mean,
        "se": r.se,
        "draws": r.draws,
        "null": r.null,
        "valid": r.valid,
        "rule": STRENGTH_ZERO_RULE,
        "lower": r.mean - STRENGTH_ZERO_Q * r.se,
        "upper": r.mean + STRENGTH_ZERO_Q * r.se,
    }


def strength_zero_problem(setup: Mapping[str, object], *, trial: bool) -> str | None:
    """ADR-071 decision 5 (addendum 4): a v2 measurement on the neutral source starts only after M4-0 found both
    oracles' strength-0 mean with its 99 % interval inside +-0.2, on the registered 4,000 draws. A failed M4-0
    refuses even a trial; a missing one refuses a registered run; a record of another number of draws (the old
    rule's 200) is no record of this rule."""
    design = setup.get("design")
    source = cast(Mapping[str, object], design).get("source") if isinstance(design, Mapping) else None
    if source != SOURCE_NAMES["neutral"]:
        return None  # the structure-keeping null is the comparison, not the harness v2 source
    raw = setup.get("strength_zero")
    if not isinstance(raw, Mapping):
        return None if trial else "no strength-0 record (M4-0, ADR-071 decision 5): run --strength-zero first"
    found = cast(Mapping[str, object], raw)
    bad: list[str] = []
    stale: list[str] = []
    for alpha in STRENGTH_ZERO_ALPHAS:
        line = found.get(alpha)
        rec: Mapping[str, object] = cast(Mapping[str, object], line) if isinstance(line, Mapping) else {}
        mean, se = rec.get("mean"), rec.get("se")
        if rec and rec.get("draws") != STRENGTH_ZERO_DRAWS:
            stale.append(f"{alpha} {rec.get('draws')}")
        ok = isinstance(mean, float) and isinstance(se, float) and strength_zero_valid(mean, se)
        if not ok:
            bad.append(f"{alpha} {mean}/{se}")
    if stale:
        return f"the strength-0 record is not of {STRENGTH_ZERO_DRAWS} draws (ADR-071 addendum 4): " + ", ".join(stale)
    if bad:
        return "the strength-0 check failed (ADR-071 addendum 4: the 99 % interval inside +-0.2): " + ", ".join(bad)
    return None


def _avg_ranks(x: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    order = np.argsort(x, kind="stable")
    ranks = np.empty(x.shape[0], dtype=np.float64)
    ranks[order] = np.arange(x.shape[0], dtype=np.float64)
    for v in np.unique(x):  # ties share their mean rank
        tied = x == v
        ranks[tied] = ranks[tied].mean()
    return ranks


def spearman_rho(a: Sequence[float], b: Sequence[float]) -> float | None:
    """Rank correlation with averaged ties; None with fewer than 3 pairs or a constant side."""
    if len(a) != len(b):
        raise ValueError("spearman_rho needs pairs")
    if len(a) < 3:
        return None
    ra, rb = _avg_ranks(np.asarray(a, dtype=np.float64)), _avg_ranks(np.asarray(b, dtype=np.float64))
    if float(np.std(ra)) == 0.0 or float(np.std(rb)) == 0.0:
        return None
    return float(np.corrcoef(ra, rb)[0, 1])


def _finite_of(m: Mapping[str, object], key: str) -> float | None:
    v = m.get(key)
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) else None


def funnel_columns(
    s1: Sequence[tuple[int, Mapping[str, object]]],
    s2: Sequence[tuple[str, Mapping[str, object]]],
    s3_point: object,
) -> dict[str, object]:
    """ADR-070 decision 2 (with ADR-069 decision 5's fields): what a v2 row keeps of its batch's funnel. `s1` =
    (trial id, metrics) of the batch's S1 trials, `s2` = (status, metrics) of its S2 trials. `oracle_distance` (the
    registered distance of the S3 point from the oracle) stays None until that distance is registered."""
    scores = [x for _id, m in s1 if (x := _finite_of(m, "score")) is not None]
    proxies = [x for _id, m in s1 if (x := _finite_of(m, "exposure_proxy")) is not None]
    proxy_of = {tid: _finite_of(m, "exposure_proxy") for tid, m in s1}
    pairs: list[tuple[float, float]] = []
    points: list[dict[str, object]] = []
    for status, m in s2:
        gross = _finite_of(m, "gross_exposure")
        sid = m.get("s1_trial_id")
        proxy = proxy_of.get(sid) if isinstance(sid, int) else None
        points.append(  # `proxy`: the point's S1 exposure proxy, for ADR-070 condition (d) over all points (M4b)
            {
                "point": m.get("point"),
                "sr": _finite_of(m, "sr_daily"),
                "gross": gross,
                "status": status,
                "proxy": proxy,
            }
        )
        if proxy is not None and gross is not None:
            pairs.append((proxy, gross))
    q = None
    if proxies:
        q = [float(v) for v in np.quantile(np.asarray(proxies), [0.1, 0.5, 0.9])]
    return {
        "s3_point": s3_point,
        "s2_points": points,
        "s1_finite": len(scores),
        "s1_best_score": max(scores) if scores else None,
        "s1_exposure_q": q,
        "oracle_distance": None,
        "s1_exposure_proxy_vs_s2": spearman_rho([p for p, _ in pairs], [g for _, g in pairs]),
    }


def budget_probed(rep: int) -> bool:
    """ADR-070 decision 3: the pre-assigned third of the replications that run S1 at twice the budget."""
    return rep % BUDGET_PROBE_EVERY == 0


Z90 = 1.6448536269514722  # one-sided 95 % = two-sided 90 % (TOST)


@dataclass(frozen=True, slots=True)
class NullCount:
    source: str
    batches: int
    candidates: int  # false candidates (the batch cleared the R0 bar)
    passes: int  # false final passes (the validator passed it too)


def null_count(source: str, rows: Sequence[Mapping[str, object]]) -> NullCount:
    """The false candidates and final passes of one null run's rows (alpha `none`)."""
    null = [r for r in rows if r.get("alpha") == "none"]
    return NullCount(
        source,
        len(null),
        sum(1 for r in null if r.get("cause") == "candidate"),
        sum(1 for r in null if r.get("validated") is True),
    )


def stricter_null(counts: Sequence[NullCount]) -> NullCount:
    """ADR-071 decision 4: v2 measurements run the structure-keeping (`bootstrap`) and the neutralised (`neutral`)
    null and are judged by the stricter side. The gate has two numbers (false candidates, false final passes) and
    BOTH nulls must stay within both (ADR-070 decision 4 (b)), so the count to judge is the larger of each number
    (review: one null's row alone let 3 / 0 hide the other's 2 / 2). Both nulls must have run the same batches."""
    if len(counts) != 2 or {c.source for c in counts} != {"bootstrap", "neutral"}:
        raise ValueError(f"the stricter null needs one bootstrap and one neutral count, got {counts}")
    if counts[0].batches != counts[1].batches:
        raise ValueError(f"the two nulls ran different batch counts: {counts}")
    return NullCount(
        "max(bootstrap, neutral)",
        counts[0].batches,
        max(c.candidates for c in counts),
        max(c.passes for c in counts),
    )


@dataclass(frozen=True, slots=True)
class MeanTest:
    mean: float
    se: float
    n: int
    above_zero: bool  # one-sided 95 %: mean - 1.645 se > 0
    equivalent_zero: bool  # TOST: the 90 % interval inside (-margin, +margin)


def mean_test(values: Sequence[float], *, margin: float) -> MeanTest:
    """ADR-074 decision 4: the probe's mean z per variant, its one-sided test against 0 and its equivalence to 0
    (90 % TOST with the registered margin), normal approximation. Fewer than 2 values is refused."""
    x = np.asarray(values, dtype=np.float64)
    if x.shape[0] < 2 or not np.all(np.isfinite(x)):
        raise ValueError("a mean test needs >= 2 finite values")
    if margin <= 0:
        raise ValueError(f"margin must be > 0, got {margin}")
    mean = float(x.mean())
    se = float(x.std(ddof=1)) / math.sqrt(x.shape[0])
    lo, hi = mean - Z90 * se, mean + Z90 * se
    return MeanTest(mean, se, int(x.shape[0]), lo > 0, -margin < lo and hi < margin)


ProbeFinding = Literal["H5", "between_blocks", "directionless", "not_reproduced", "unexplained"]


def probe_finding(
    bootstrap: MeanTest, neutral: MeanTest, block1: MeanTest, blocksign: MeanTest
) -> tuple[ProbeFinding, str]:
    """ADR-074 decision 4 (registered before the measurement), variants (i) bootstrap, (ii) neutral, (iii) block 1
    day, (iv) block-aligned sign. A small mean can be both `above_zero` and `equivalent_zero` (0.10 with se 0.048);
    then "above zero" (a structure is there) wins and its size is reported (user decision 2026-12-06, 2), so every
    variant has exactly one reading (`probe_state`) and at most one rule holds."""
    i, ii, iii, iv = (probe_state(t) for t in (bootstrap, neutral, block1, blocksign))
    sizes = f"(i) {bootstrap.mean:+.3f}, (ii) {neutral.mean:+.3f}, (iii) {block1.mean:+.3f}, (iv) {blocksign.mean:+.3f}"
    if (i, iii, iv, ii) == ("above", "zero", "above", "zero"):
        return "H5", f"(i) > 0, (iii) = 0, (iv) > 0, (ii) = 0: directional structure inside a block; {sizes}"
    if (i, iv, iii) == ("above", "zero", "above"):
        return "between_blocks", f"(i) > 0, (iv) = 0, (iii) > 0: structure between blocks (long memory); {sizes}"
    if (ii, iv, iii) == ("above", "above", "zero"):
        return "directionless", f"(ii) > 0, (iv) > 0, (iii) = 0: clustering or tails; {sizes}"
    if i == "zero":
        return "not_reproduced", f"(i) equivalent to 0; {sizes}"
    return "unexplained", f"no registered pattern holds; {sizes}"


ProbeState = Literal["above", "zero", "open"]


def probe_state(t: MeanTest) -> ProbeState:
    """One reading per variant: above zero first (user decision 2026-12-06, 2), else equivalent to zero, else open."""
    return "above" if t.above_zero else ("zero" if t.equivalent_zero else "open")


@dataclass(frozen=True, slots=True)
class RepetitionCorrelation:
    """ADR-072 decision 5: the within-market correlation of recoveries over search seeds (one-way ANOVA ICC for
    binary outcomes) and its one-sided 95 % upper bound by Searle's exact F interval (`upper`; None when no seed
    of any market disagrees with another, MSW = 0). `usable_for_absence`: whether the bound may feed ADR-072's K_eff
    (`RHO_UPPER_COVERAGE_OK`)."""

    rho: float
    upper: float | None
    markets: int
    seeds: int
    rate: float
    method: str = "icc1-exact-F"
    usable_for_absence: bool = False


# ADR-072 addendum (user decision 2026-12-06, 1): the bound is the exact F interval of ICC(1); it feeds the
# `absent_with_power` verdict only if a simulation shows coverage >= 0.95 before registration. Measured
# (docs/measurements/2026-12-06-rho-rep-coverage.md, 43 markets x 5 seeds, beta-binomial, 20,000 tables per cell):
# at p 0.13 the coverage is 0.952 (rho 0.02), 0.949 (0.05), 0.924 (0.10), 0.904 (0.15); at p 0.05 down to 0.80.
# NOT confirmed: the bound is reported, never used for an absence with power.
RHO_UPPER_METHOD = "icc1-exact-F"
RHO_UPPER_COVERAGE_OK = False


def _mean_squares(table: npt.NDArray[np.float64]) -> tuple[float, float]:
    m, k = table.shape
    grand = float(table.mean())
    means = table.mean(axis=1)
    msb = k * float(np.sum((means - grand) ** 2)) / (m - 1)
    msw = float(np.sum((table - means[:, None]) ** 2)) / (m * (k - 1))
    return msb, msw


def repetition_correlation(recovered: Sequence[Sequence[bool]]) -> RepetitionCorrelation | None:
    """`recovered[market][seed]`: whether the batch with that search seed on that market recovered the alpha.
    Every market needs the same number (>= 2) of seeds; >= 2 markets. None when no batch or every batch recovered
    (a table without variation says nothing about the correlation: it is not read as independence). The estimate
    may be negative (sampling)."""
    table = np.asarray([[1.0 if v else 0.0 for v in row] for row in recovered], dtype=np.float64)
    if table.ndim != 2 or table.shape[0] < 2 or table.shape[1] < 2:
        raise ValueError("the repetition correlation needs >= 2 markets with the same >= 2 seeds each")
    m, k = table.shape
    msb, msw = _mean_squares(table)
    den = msb + (k - 1) * msw
    if den <= 0:
        return None
    upper = icc_upper_exact(msb, msw, groups=m, per_group=k)
    return RepetitionCorrelation(
        (msb - msw) / den, upper, m, k, float(table.mean()), RHO_UPPER_METHOD, RHO_UPPER_COVERAGE_OK
    )


# ---- the probe and the same-market repetition modes (t1impl2 step 13; ADR-074, ADR-072 decision 5)

# ADR-074 decision 3 registered seed 61. Replaced by 64 (user decision 2026-12-06, addendum 2): the first 3
# replications of seed 61 were looked at in a trial run before the registration, so a seed never used anywhere
# (registered seeds then 56..63, trials 9; now 56..68) takes its place, whatever those 3 values were.
PROBE_SEED = 64
PROBE_REPS = 444
PROBE_MARGIN = 0.2  # ADR-074 decision 4: the equivalence margin in z
PROBE_VARIANTS = ("bootstrap", "neutral", "block1", "blocksign")  # (i), (ii), (iii), (iv)
PROBE_SIZING = "equal_capped"  # ADR-074 decision 2
REPEAT_MARKETS = 43  # ADR-072 decision 5
REPEAT_SEEDS = 5
REPEAT_Z = 4.0
REPEAT_ALPHAS = ("slow_reversion", "cross")
RHO_UPPER_STOP = 0.15  # ADR-072 decision 5: above this "absence with power" is out of reach


# The registered harness v2 runs (user decisions 2026-12-06; hashed by tools/m1_settings.py `settings_v2`)
# M4 seed: 62 until its M4-0 failed the validity rule of ADR-071 decision 5 (slow_reversion -0.188, se 0.070). The
# diagnosis (docs/measurements/2026-12-06-m4zero-diagnosis.md) found the neutral source unbiased (+0.010 +- 0.004)
# and the rule failing about 4 % of the time per alpha by the luck of the seed, so M4-0 was re-run ONCE on seed 65
# (ADR-071 addendum 3). That run failed too (slow_reversion +0.200, se 0.074: the other sign). The review
# (docs/measurements/2026-12-06-m4zero-review.md) again found the source unbiased and the 200-draw rule failing
# 9.6 % of the time by chance, so the RULE was changed after the results (addendum 4, harness v2.1: 4,000 draws, the
# 99 % interval inside +-0.2, stricter than the old rule against a bias of 0.2) and M4-0 runs once on seed 66. If
# that fails the v2 source is fixed: no further seed, no further rule.
# M4-0 / M4b / the repetition; the M2 after the validator change (ADR-076 addendum 3); the probe.
# The M2 re-run that chose option B ran on 63, and the M2 re-check under option B on 67 (2026-12-07, both finished):
# history, not registered runs any more. Registered seeds are 56..92 and 101..112 (REGISTERED_SEEDS below).
V2_SEEDS = {"m4": 66, "m2": 68, "probe": PROBE_SEED}
M2_SEED_HISTORY: dict[str, int] = {"rerun_v21": 63, "recheck_b": 67}
# The settings hash the M4-0, the M2 re-run and the M4b files were registered and measured under (2026-12-06,
# harness v2.1, the validator rule of ADR-042). `--m4b-report` judges its rows against this value, whatever the
# current hash is: the hash changed with the validator rule, the M4b measurement did not.
M4B_SETTINGS_DIGEST = "e4cade98532c95955da420f8d5e53437ad1e83e5af2e233bff75e33770ff0241"
# ADR-076 addendum 2 (user decision 2026-12-07): the M2 regression tolerance, registered before the baseline M2's
# rows exist. Recovery drop, false-candidate rise, failed share, and the share of a defect's batches that must reach
# the validator (0: one batch is enough; none at all is undetermined whatever this number is).
M2_TOLERANCE = Tolerance(0.10, 0.05, 0.10, 0.0)
M4_ZERO_HISTORY: dict[str, object] = {
    "failed_seeds": [62, 65],
    "rule_changed_after_results": True,
    "runs": 1,
    "then": "fix the v2 source; no further seed or rule",
}
V2_COST = "cost-cal-v1:ecb38effb8f1"  # ADR-077 decision 8: the D4-1 table every registered v2 run costs with
# ADR-079 decision 5 (2026-12-09): the F1b confirmation measurement runs its signal markets and the neutral null on
# 69 and the bootstrap null on 70 (`tools/measure_f1b_confirm.py`); trials use 9.
# ADR-083 / ADR-084 (P1a, 2026-12-17): 71..90 are reserved for the power plan's measurements (E1 71 / 72, E2 73 / 74,
# E3 75 / 76, E5 77 / 78, the stablecoin source 79 / 80, 81..90 by ADR-085), so the registered seeds were 56..90
# (56..91 since P4b-3, 56..92 since fimpl, below). The set is a refusal list only: it is in no settings digest.
F1B_SEEDS: dict[str, int] = {"signal_neutral": 69, "bootstrap": 70}
E1_SEEDS: dict[str, int] = {"signal_neutral": 71, "bootstrap": 72}  # ADR-083 decision 5: E1 = F1b + R0
E2_SEEDS: dict[str, int] = {"signal_neutral": 73, "bootstrap": 74}  # ADR-083 decision 4: E2 = the effective-N bar
E3_SEEDS: dict[str, int] = {"signal": 75, "null_neutral": 76}  # ADR-083 decision 3: E3 = the cost-prior pairs
# ADR-085 decision 4 (powerplan P5c): E7's arm measurements on 81..85, its combined gate and the re-measurements
# after a drop on 86..90 (round n on the n-th); the assignment inside each range is the E7 registration's
E7_ARM_SEEDS: tuple[int, ...] = (81, 82, 83, 84, 85)
E7_COMBINED_SEEDS: tuple[int, ...] = (86, 87, 88, 89, 90)
# ADR-084 addendum (powerplan P4b-3, 2026-12-19): 91 is the cost-underestimate defect measurement's
# (`validator/defect_cost.py`), so the registered seeds were 56..91 and the failure path started at 92 (see below)
DEFECT_COST_SEED = 91
# ADR-084 addendum (fimpl, 2026-12-27): 92 is the funding-omission defect measurement's (the same module, a spec with
# a `funding_defect` arm), so the registered seeds are 56..92 and ADR-084's failure path starts at 93
DEFECT_FUNDING_SEED = 92
# srcloop2 (ADR-094 addendum 1, decision 3): 101..112 are reserved for the source cards' harness measurements
# (two a card); 93..100 stay with the ADR-084 failure path and are not in this list
CARD_SEEDS = frozenset(range(101, 113))
REGISTERED_SEEDS = frozenset(range(56, 93)) | CARD_SEEDS
TRIAL_SEED = 9  # the seed of every trial (operations.md §24); outside REGISTERED_SEEDS


def f1b_seed_problem(seed: int, *, trial: bool) -> str | None:
    """Why an unregistered (trial) run may not use `seed`: the F1b seeds belong to one registered measurement, and a
    trial that looked at them would make that measurement's markets seen before it ran (ADR-079 decision 5)."""
    if trial and seed in F1B_SEEDS.values():
        return f"seed {seed} is registered for the F1b confirmation measurement (ADR-079); a trial uses another seed"
    return None


def trial_seed_problem(seed: int, *, trial: bool) -> str | None:
    """Why an unregistered (trial) run may not use `seed`: every seed of 56..92 and 101..112 belongs to a registered
    run, and a trial on it would look at that run's markets outside its registration (ADR-070..078 corrections
    addendum 5, item 7; c3prep 2026-12-10). A registered run's own seed is checked by its own rule."""
    if not trial:
        return None
    return f1b_seed_problem(seed, trial=trial) or (
        f"seed {seed} is a registered seed (56..92, 101..112); a trial uses another seed, e.g. {TRIAL_SEED}"
        if seed in REGISTERED_SEEDS
        else None
    )


def registered_seed_problem(seed: int) -> str | None:
    """Why a tool WITHOUT a registered mode may not use `seed` (ADR-084 code bundle A): whatever it runs is
    unregistered, so every seed of 56..92 is refused, trial flag or not."""
    if seed in REGISTERED_SEEDS:
        return (
            f"seed {seed} is a registered seed (56..92, 101..112); this tool runs no registered measurement"
            ": use another seed"
        )
    return None


def v2_registered_problem(
    *,
    m2: bool,
    probe: bool,
    source: str,
    cost: str,
    seed: int,
    reps: int | None,
    base_window: bool,
) -> str | None:
    """Why a harness v2 command line is not one of the registered runs (None: it is). Registered: the D4-1 cost
    table; the registered base span; seed 66 for the M4 runs (strength 0, the switch pair, the repetition), 68 for
    the M2 after the validator change (ADR-076 addendum 3), 64 and the registered 444 replications for the probe;
    the probe ignores
    `--source` (it runs its four nulls), every other run names its null with `--source`. Anything else needs
    `--trial`."""
    problems: list[str] = []
    if cost != V2_COST:
        problems.append(f"--cost {cost} (registered: {V2_COST})")
    if base_window:
        problems.append("--base-window (a diagnostic)")
    want = V2_SEEDS["probe"] if probe else V2_SEEDS["m2"] if m2 else V2_SEEDS["m4"]
    if seed != want:
        problems.append(f"seed {seed} (registered: {want})")
    if probe and reps not in (None, PROBE_REPS):
        problems.append(f"--reps {reps} (registered: {PROBE_REPS})")
    if not probe and source not in SOURCE_NAMES:
        problems.append(f"--source {source}")
    return "; ".join(problems) or None


def grid_centre(space: Space, *, sizing: str | None = None) -> Point:
    """The centre of a space's grid (user decision 2026-12-06, 6): on every axis the middle value, the LOWER of the
    two middle ones when the count is even; `sizing` replaces the centre of the sizing axis (the probe's
    `equal_capped`, ADR-074 decision 2). A point the space's constraint refuses is an error."""

    def mid(values: Sequence[object]) -> object:
        return values[(len(values) - 1) // 2]

    params = {a.name: float(cast(float, mid(a.values()))) for a in space.params}
    struct = {a.name: cast(Choice, mid(a.choices)) for a in space.struct}
    if sizing is not None:
        if sizing not in {str(c) for a in space.struct if a.name == "sizing" for c in a.choices}:
            raise ValueError(f"{space.family} has no sizing {sizing!r}")
        struct["sizing"] = sizing
    if (why := space.violation(params)) is not None:
        raise ValueError(f"the grid centre of {space.family} violates its constraint: {why}")
    return Point.of(space.family, params, struct)


def repeat_cells() -> dict[str, str]:
    """ADR-072 decision 5: the representative cell of each repeated alpha = the family that expresses it."""
    return {c.alpha: c.family for c in conditions((REPEAT_Z,)) if c.role == "expressible" and c.alpha in REPEAT_ALPHAS}


def probe_summary(rows: Sequence[Mapping[str, object]], *, reps: int, margin: float) -> dict[str, object]:
    """The probe's report (ADR-074 decision 4) once every variant has every replication: per variant the mean z,
    its standard error and the two readings, and the registered finding. A failed or flat probe run (z None)
    leaves the whole replication out of every variant (pairs stay pairs) and is counted."""
    by: dict[str, dict[int, float | None]] = {v: {} for v in PROBE_VARIANTS}
    for r in rows:
        if r.get("mode") == "probe" and str(r.get("null")) in by:
            z = r.get("probe_z")  # the row's "z" is the planted strength (0: a null market), as on every row
            by[str(r.get("null"))][int(cast(int, r["rep"]))] = float(z) if isinstance(z, int | float) else None
    missing = sum(1 for v in PROBE_VARIANTS for rep in range(reps) if rep not in by[v])
    if missing:
        return {"complete": False, "missing": missing}
    kept = [rep for rep in range(reps) if all(by[v][rep] is not None for v in PROBE_VARIANTS)]
    if len(kept) < 2:  # nothing to test (a smoke run, or every probe failed): say how many were dropped
        return {
            "complete": True,
            "reps": reps,
            "paired": len(kept),
            "dropped": reps - len(kept),
            "finding": None,
            "why": "fewer than 2 complete pairs: no mean test",
        }
    tests = {v: mean_test([cast(float, by[v][rep]) for rep in kept], margin=margin) for v in PROBE_VARIANTS}
    finding, why = probe_finding(*(tests[v] for v in PROBE_VARIANTS))
    return {
        "complete": True,
        "reps": reps,
        "paired": len(kept),
        "dropped": reps - len(kept),
        "variants": {
            v: {"mean": t.mean, "se": t.se, "above_zero": t.above_zero, "equivalent_zero": t.equivalent_zero}
            for v, t in tests.items()
        },
        "finding": finding,
        "why": why,
    }


def repetition_summary(rows: Sequence[Mapping[str, object]], *, markets: int, seeds: int) -> dict[str, object]:
    """The same-market repetition's report per alpha (ADR-072 decision 5): recovery = the validator passed the
    batch; rho, the exact F upper bound, whether the bound is above the stop level (then an absence with power is
    out of reach) and whether the bound may be used for that verdict at all (`RHO_UPPER_COVERAGE_OK`)."""
    out: dict[str, object] = {}
    for alpha in REPEAT_ALPHAS:
        got = {
            (int(cast(int, r["rep"])), int(cast(int, r["search_seed"]))): r.get("validated") is True
            for r in rows
            if r.get("alpha") == alpha and r.get("search_seed") is not None
        }
        missing = sum(1 for m in range(markets) for k in range(seeds) if (m, k) not in got)
        if missing:
            out[alpha] = {"complete": False, "missing": missing}
            continue
        r = repetition_correlation([[got[(m, k)] for k in range(seeds)] for m in range(markets)])
        if r is None:
            out[alpha] = {"complete": True, "rho": None, "note": "no recovery or all recovered: no estimate"}
            continue
        out[alpha] = {
            "complete": True,
            "rate": r.rate,
            "rho": r.rho,
            "upper": r.upper,
            "method": r.method,
            "above_stop": r.upper is not None and r.upper > RHO_UPPER_STOP,
            "usable_for_absence": r.usable_for_absence,
        }
    return out


# ---- M2 report (t1impl2 step 6): the calibration set's summary and ADR-076's two options from the recorded rows

LagOption = Literal["A", "B", "A+B"]
LAG_STRESSES = ("lag+1", "lagx2")
LAG_TIE = 0.02  # ADR-076 decision 4 (3): within this loss difference the stricter option B is chosen


def lag_option_pass(row: Mapping[str, object], option: LagOption, *, alpha_per_query: float) -> bool:
    """Whether a batch the CURRENT rule passed (`validated` True) would still pass under an option of ADR-076
    decision 3, from the row's recorded verdict numbers. A: both lag stress SRs >= c x SR_in (the recorded floor);
    B: both lag stresses reject H0 (p < alpha / k, the comparison of `sr_test` and of the validator; ADR-076
    addendum 2 recorded "p <= alpha / k". With 2,000 bootstrap draws and no draw dropped p is j / 2001 and never
    equals 0.0025, so the two then agree; `sr_test` drops NaN draws (zero-variance resamples of sparse pnl), and a
    smaller denominator can hit 0.0025 exactly, where "<" is the validator's answer. Changed 2026-12-07, adr076c4).
    A missing stress number fails the option; a row without the recorded verdict (a v1 row) cannot be recomputed
    and is refused."""
    if row.get("validated") is not True:
        return False
    detail = row.get("verdict_detail")
    if not isinstance(detail, Mapping):
        raise ValueError("a validated row without verdict_detail (recorded before ADR-076 decision 2)")
    d = cast(Mapping[str, object], detail)
    stress = d.get("stress")
    none: Mapping[str, object] = {}
    cells = cast(Mapping[str, object], stress) if isinstance(stress, Mapping) else none
    floor = d.get("c_floor")

    def number(name: str, key: str) -> float | None:
        cell = cells.get(name)
        v = cast(Mapping[str, object], cell).get(key) if isinstance(cell, Mapping) else None
        return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None

    def a_ok() -> bool:
        if not isinstance(floor, int | float):
            return False
        return all((sr := number(s, "sr")) is not None and sr >= float(floor) for s in LAG_STRESSES)

    def b_ok() -> bool:
        return all((p := number(s, "p")) is not None and p < alpha_per_query for s in LAG_STRESSES)

    if option == "A":
        return a_ok()
    if option == "B":
        return b_ok()
    return a_ok() and b_ok()


@dataclass(frozen=True, slots=True)
class LagOptionTable:
    """ADR-076 decision 4 from one M2 run's rows. Loss = (batches the current rule passes - batches the option
    passes) / every planted batch of the set (240 in the precise set)."""

    planted_batches: int
    current_passes: int
    passes: Mapping[str, int]
    loss: Mapping[str, float]
    by_alpha: Mapping[str, Mapping[str, int]]  # alpha -> {"batches": reps, "current": n, "A": n, "B": n, "A+B": n}
    lookahead_reached: int  # leaked batches that became candidates
    lookahead_caught: Mapping[str, int]  # of those, not passed under "current" / each option


def lag_option_table(
    rows: Sequence[Mapping[str, object]],
    planted: Mapping[str, tuple[str, int]],
    *,
    alpha_per_query: float,
    lookahead: str = "lookahead",
) -> LagOptionTable:
    """`planted`: case id -> (alpha, registered reps) of the set's planted (no defect) cases; rows carry `case` and
    `defect` (the M2 run's tags)."""
    options: tuple[LagOption, ...] = ("A", "B", "A+B")
    mine = [r for r in rows if r.get("defect") is None and str(r.get("case")) in planted]
    current = [r for r in mine if r.get("validated") is True]
    passes = {o: sum(1 for r in current if lag_option_pass(r, o, alpha_per_query=alpha_per_query)) for o in options}
    total = sum(reps for _alpha, reps in planted.values())
    by_alpha: dict[str, dict[str, int]] = {}
    for alpha, reps in planted.values():  # every planted alpha, also one nothing passed: 0 is a value
        cell = by_alpha.setdefault(alpha, {"batches": 0, "current": 0, **dict.fromkeys(options, 0)})
        cell["batches"] += reps
    for r in current:
        cell = by_alpha[planted[str(r.get("case"))][0]]
        cell["current"] += 1
        for o in options:
            cell[o] += lag_option_pass(r, o, alpha_per_query=alpha_per_query)
    leaked = [r for r in rows if r.get("defect") == lookahead and r.get("cause") == "candidate"]
    caught: dict[str, int] = {"current": sum(1 for r in leaked if r.get("validated") is not True)}
    for o in options:
        caught[o] = sum(1 for r in leaked if not lag_option_pass(r, o, alpha_per_query=alpha_per_query))
    return LagOptionTable(
        planted_batches=total,
        current_passes=len(current),
        passes=passes,
        loss={o: (len(current) - passes[o]) / total if total else 0.0 for o in options},
        by_alpha=by_alpha,
        lookahead_reached=len(leaked),
        lookahead_caught=caught,
    )


def lag_rule_label(rule: DecisionRule) -> str:
    """The name of the registered lag rule in the M2 report, from the rule's own numbers (security review L2: a
    hard-coded name would drift from the computation when a number changes): C4(r) of ADR-076 addendum 3."""
    return f"C4({rule.lag_retention:g})"


def lag_rule_text(rule: DecisionRule) -> str:
    """What the registered lag rule asks of each lag stress, in the M2 report's words, from the rule's numbers."""
    level = "p 검사 없음" if rule.lag_stress_alpha is None else f"p < {rule.lag_stress_alpha:g}"
    return f"{lag_rule_label(rule)} = 그리고 {level}, SR_lag >= {rule.lag_retention:g} x SR_h(등록 규칙)"


@dataclass(frozen=True, slots=True)
class LagRuleSurvival:
    """ADR-076 addendum 3: among the planted batches the validator judged whose other conditions all held and that
    the sign rule passed (`old_passes`), how many each lag rule keeps. OLD = both lag SRs > 0 (ADR-042); B = and
    both p < alpha / k (addendum 2); C4(0.25) = and both p < `DecisionRule().lag_stress_alpha` and SR_lag >=
    `lag_retention` x the holdout SR (addendum 3, the registered rule)."""

    old_passes: int
    survivors: Mapping[str, int]


def _stress_number(cells: Mapping[str, object], name: str, key: str) -> float | None:
    """One recorded stress number (`verdict_detail.stress[name][key]`), None when missing or not a number."""
    cell = cells.get(name)
    v = cast(Mapping[str, object], cell).get(key) if isinstance(cell, Mapping) else None
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def lag_rule_survival(
    rows: Sequence[Mapping[str, object]],
    planted: Mapping[str, tuple[str, int]],
    *,
    alpha_per_query: float,
) -> LagRuleSurvival:
    """From the rows' recorded verdict numbers and reasons (a reason starting "stress lag" is the lag rule's; any
    other reason means a condition outside the lag rule failed and the batch is not counted)."""
    rule = DecisionRule()
    registered = lag_rule_label(rule)
    old = 0
    kept: dict[str, int] = dict.fromkeys(("OLD", "B", registered), 0)
    for r in rows:
        if r.get("defect") is not None or str(r.get("case")) not in planted or r.get("validated") is None:
            continue
        reasons = r.get("reasons")
        listed = [str(x) for x in cast(Sequence[object], reasons)] if isinstance(reasons, list | tuple) else []
        if any(not x.startswith("stress lag") for x in listed):
            continue
        detail = r.get("verdict_detail")
        if not isinstance(detail, Mapping):
            raise ValueError("a judged row without verdict_detail (recorded before ADR-076 decision 2)")
        d = cast(Mapping[str, object], detail)
        stress = d.get("stress")
        empty: Mapping[str, object] = {}
        cells = cast(Mapping[str, object], stress) if isinstance(stress, Mapping) else empty
        base = d.get("sr_holdout")
        srs = [_stress_number(cells, s, "sr") for s in LAG_STRESSES]
        ps = [_stress_number(cells, s, "p") for s in LAG_STRESSES]
        if not all(sr is not None and sr > 0 for sr in srs):
            continue
        old += 1
        kept["OLD"] += 1
        kept["B"] += all(p is not None and p < alpha_per_query for p in ps)
        level, share = rule.lag_stress_alpha, rule.lag_retention
        significant = level is None or all(p is not None and p < level for p in ps)
        h = float(base) if isinstance(base, int | float) and not isinstance(base, bool) else math.nan
        retained = share == 0 or (math.isfinite(h) and h > 0 and all(sr is not None and sr >= share * h for sr in srs))
        kept[registered] += significant and retained
    return LagRuleSurvival(old_passes=old, survivors=kept)


def render_lag_rule_survival(s: LagRuleSurvival) -> str:
    """The table under the ADR-076 section of the M2 report."""
    lines = ["| 규칙 | 생존 | 단독 탈락 | 생존 비율 |", "|---|---|---|---|"]
    for name, kept in s.survivors.items():  # OLD, B, then the registered rule
        rate = "-" if s.old_passes == 0 else f"{kept / s.old_passes:.3f}"
        lines.append(f"| {name} | {kept} | {s.old_passes - kept} | {rate} |")
    return "\n".join(lines)


LagChoice = Literal["A", "B", "A+B", "stop", "extend_lookahead"]
LOOKAHEAD_EXTENSION = 2  # user decision 2026-12-06 (4): the one-time factor on the lookahead case's replications


# ADR-076 addendum 2 (user decision 2026-12-07, 3): the one-time factor on the overfit case's replications when
# none of them reached the validator (8 of 8 fell before it in the re-run of seed 63)
OVERFIT_EXTENSION = 2


def m2_reps(
    case: CalibrationCase,
    *,
    lookahead_doubled: bool,
    overfit_doubled: bool = False,
    lookahead: str = "lookahead",
    overfit: str = "overfit",
) -> int:
    """The replications of an M2 case: its registered count, LOOKAHEAD_EXTENSION times it for the lookahead defect
    case of a run doubled for it (user decision 2026-12-06, 4), OVERFIT_EXTENSION times it for the overfit defect
    case of a run doubled for that (2026-12-07, 3). The extra replications continue the numbering."""
    defect = None if case.defect is None else case.defect.id
    if lookahead_doubled and defect == lookahead:
        return case.reps * LOOKAHEAD_EXTENSION
    if overfit_doubled and defect == overfit:
        return case.reps * OVERFIT_EXTENSION
    return case.reps


def lookahead_doubled_in(
    rows: Sequence[Mapping[str, object]], cases: Sequence[CalibrationCase], lookahead: str = "lookahead"
) -> bool:
    """Whether the rows hold replications past the lookahead case's registered count: the run WAS doubled. Read
    from the rows, not from a command-line flag, so a later call without the flag reports the same run."""
    reps = {c.id: c.reps for c in cases if c.defect is not None and c.defect.id == lookahead}
    return any(str(r.get("case")) in reps and int(cast(int, r.get("rep", 0))) >= reps[str(r.get("case"))] for r in rows)


def overfit_doubled_in(
    rows: Sequence[Mapping[str, object]], cases: Sequence[CalibrationCase], overfit: str = "overfit"
) -> bool:
    """`lookahead_doubled_in` for the overfit defect case: read from the rows, never from a flag."""
    return lookahead_doubled_in(rows, cases, overfit)


def _m2_missing(
    rows: Sequence[Mapping[str, object]], cases: Sequence[CalibrationCase], *, overfit_doubled: bool
) -> int:
    """Batches of the set still to run, with the doublings the rows themselves show (and the overfit one as told)."""
    lookahead_doubled = lookahead_doubled_in(rows, cases)
    have = {(str(r.get("case")), int(cast(int, r.get("rep", -1)))) for r in rows}
    return sum(
        1
        for c in cases
        for rep in range(m2_reps(c, lookahead_doubled=lookahead_doubled, overfit_doubled=overfit_doubled))
        if (c.id, rep) not in have
    )


def _defect_counts(
    rows: Sequence[Mapping[str, object]], cases: Sequence[CalibrationCase]
) -> dict[str, tuple[int, int, int]]:
    """Defect id -> (caught, reached the validator, ran), by the calibration set's own `summarize`."""
    by_id = {c.id: c for c in cases}
    outcomes = [
        outcome_of(str(r.get("case")), int(cast(int, r["rep"])), r) for r in rows if str(r.get("case")) in by_id
    ]
    summary = summarize(cases, outcomes)
    return {
        c.defect.id: (summary[c.id].hits, summary[c.id].measured, summary[c.id].measured + summary[c.id].not_reached)
        for c in cases
        if c.defect is not None
    }


def overfit_x2_problem(
    rows: Sequence[Mapping[str, object]], cases: Sequence[CalibrationCase], overfit: str = "overfit"
) -> str | None:
    """Why the overfit case may NOT be doubled now (None = it may). The registered rule (user decision 2026-12-07,
    3): once, and only after the whole set ran without an overfit batch at the validator. A run already doubled
    may be continued."""
    if overfit_doubled_in(rows, cases, overfit):
        return None
    missing = _m2_missing(rows, cases, overfit_doubled=False)
    if missing:
        return f"the registered set is not complete yet ({missing} batches missing): no doubling before its result"
    reached = _defect_counts(rows, cases).get(overfit, (0, 0, 0))[1]
    if reached:
        return f"{reached} overfit batches reached the validator: the doubling is for a run without any"
    return None


M2Verdict = Literal[
    "valid", "valid_overfit_unconfirmed", "invalid", "extend_lookahead", "extend_overfit", "undetermined", "incomplete"
]


@dataclass(frozen=True, slots=True)
class M2Validity:
    """Whether an M2 run is a valid calibration measurement (ADR-067 decision 6 with ADR-076 addendum 2)."""

    verdict: M2Verdict
    why: str
    defects: Mapping[str, tuple[int, int, int]]  # defect id -> (caught, reached the validator, ran)


def m2_validity(
    rows: Sequence[Mapping[str, object]],
    cases: Sequence[CalibrationCase],
    *,
    lookahead: str = "lookahead",
    overfit: str = "overfit",
) -> M2Validity:
    """The registered reading of an M2 run's planted defects, in this order:
    - batches still to run (with the doublings the rows show): `incomplete`;
    - a defect batch that reached the validator and was not caught: `invalid` (ADR-067 decision 6);
    - no lookahead batch at the validator: `extend_lookahead` once (user decision 2026-12-06, 4), then
      `undetermined`;
    - any other judging defect (the short holdout) with no batch at the validator: `undetermined`;
    - no overfit batch at the validator: `extend_overfit` once, then the overfit case is closed as unconfirmed and
      the run is `valid_overfit_unconfirmed`, judged by the defects that did reach the validator;
    - otherwise `valid`.
    `brain.calibration_set.detect_regression` is unchanged: it still reads a defect that tested nothing as
    undetermined, so a run closed as `valid_overfit_unconfirmed` is not a clean pass there."""
    overfit_doubled = overfit_doubled_in(rows, cases, overfit)
    missing = _m2_missing(rows, cases, overfit_doubled=overfit_doubled)
    if missing:
        return M2Validity("incomplete", f"{missing} batches still to run", {})
    counts = _defect_counts(rows, cases)
    missed = {d: reached - caught for d, (caught, reached, _ran) in counts.items() if caught < reached}
    if missed:
        return M2Validity("invalid", f"planted defects got through the validator: {missed}", counts)
    if lookahead in counts and counts[lookahead][1] == 0:
        if not lookahead_doubled_in(rows, cases, lookahead):
            return M2Validity("extend_lookahead", "no leaked batch reached the validator: double it once", counts)
        return M2Validity("undetermined", "no leaked batch reached the validator after doubling", counts)
    silent = [d for d, (_caught, reached, _ran) in counts.items() if reached == 0 and d not in (lookahead, overfit)]
    if silent:
        return M2Validity("undetermined", f"no batch at the validator for {silent}", counts)
    if overfit in counts and counts[overfit][1] == 0:
        if not overfit_doubled:
            return M2Validity("extend_overfit", "no overfit batch reached the validator: double it once", counts)
        return M2Validity(
            "valid_overfit_unconfirmed",
            "no overfit batch reached the validator after doubling: closed as unconfirmed, judged by the others",
            counts,
        )
    return M2Validity("valid", "every planted defect that reached the validator was caught", counts)


def lookahead_x2_problem(
    rows: Sequence[Mapping[str, object]], cases: Sequence[CalibrationCase], *, alpha_per_query: float
) -> str | None:
    """Why the lookahead case may NOT be doubled now (None = it may). The registered rule (user decision
    2026-12-06, 4): once, and only after the whole registered set ran without a leaked batch at the validator.
    A run already doubled may be continued."""
    if lookahead_doubled_in(rows, cases):
        return None
    have = {(str(r.get("case")), int(cast(int, r.get("rep", -1)))) for r in rows}
    missing = sum(1 for c in cases for rep in range(c.reps) if (c.id, rep) not in have)
    if missing:
        return f"the registered set is not complete yet ({missing} batches missing): no doubling before its result"
    planted = {c.id: (c.alpha, c.reps) for c in cases if c.kind == "planted"}
    reached = lag_option_table(rows, planted, alpha_per_query=alpha_per_query).lookahead_reached
    if reached:
        return f"{reached} leaked batches reached the validator: the doubling is for a run without any"
    return None


def choose_lag_option(t: LagOptionTable, *, lookahead_doubled: bool) -> tuple[LagChoice, str]:
    """ADR-076 decision 4, as registered: (1) only options that catch EVERY planted lookahead that reached the
    validator stay; (2) the smaller recovery loss wins; (3) within LAG_TIE the stricter B; (4) neither catches all:
    A and B together (to be re-measured), and if together they still miss one, the selection stops.
    No leaked batch at the validator (user decision 2026-12-06, 4, registered before the M2 re-run): the lookahead
    case's replications are doubled once (`extend_lookahead`); if the doubled run still has none, option B (the
    stricter) is applied by default."""
    if t.lookahead_reached == 0:
        if not lookahead_doubled:
            return "extend_lookahead", "no leaked batch reached the validator: double the lookahead replications once"
        return "B", "no leaked batch reached the validator after doubling: B by the registered default"
    full = [o for o in ("A", "B") if t.lookahead_caught[o] == t.lookahead_reached]
    note = ""
    if t.lookahead_caught["current"] == t.lookahead_reached:  # re-review: said, not hidden
        note = " (the current rule already drops every leak: these rows hold no evidence that separates A and B)"
    if len(full) == 2:
        if abs(t.loss["A"] - t.loss["B"]) <= LAG_TIE:
            return "B", f"both catch every lookahead; losses within {LAG_TIE}: the stricter B{note}"
        best: LagChoice = "A" if t.loss["A"] < t.loss["B"] else "B"
        return best, f"both catch every lookahead; {best} loses less{note}"
    if full == ["A"]:
        return "A", "only A catches every lookahead"
    if full == ["B"]:
        return "B", "only B catches every lookahead"
    if t.lookahead_caught["A+B"] == t.lookahead_reached:
        return "A+B", "neither alone catches every lookahead; together they do: apply both and re-measure"
    return "stop", "A and B together still miss a lookahead: stop the selection, back to the cause"


def m2_report(
    rows: Sequence[Mapping[str, object]],
    cases: Sequence[CalibrationCase],
    *,
    title: str,
    alpha_per_query: float,
) -> str:
    """The M2 report of a finished run: the calibration set's own summary (`summarize` of the parsed rows) and the
    ADR-076 option table. Rows validated before ADR-076 decision 2 (no recorded verdict numbers) are refused.
    Whether the lookahead case was doubled is read from the rows (`lookahead_doubled_in`)."""
    lookahead_doubled = lookahead_doubled_in(rows, cases)
    by_id = {c.id: c for c in cases}
    outcomes = [
        outcome_of(str(r.get("case")), int(cast(int, r["rep"])), r) for r in rows if str(r.get("case")) in by_id
    ]
    summary = summarize(cases, outcomes)
    lines = [(s.case_id, s.kind, s.measured, s.hits, s.not_reached, s.failed) for s in summary.values()]
    planted = {c.id: (c.alpha, c.reps) for c in cases if c.kind == "planted"}
    table = lag_option_table(rows, planted, alpha_per_query=alpha_per_query)
    return render_m2(
        title,
        lines,
        table,
        alpha_per_query=alpha_per_query,
        lookahead_doubled=lookahead_doubled,
        validity=m2_validity(rows, cases),
        survival=lag_rule_survival(rows, planted, alpha_per_query=alpha_per_query),
    )


def m2_regression_lines(
    baseline_rows: Sequence[Mapping[str, object]],
    rows: Sequence[Mapping[str, object]],
    cases: Sequence[CalibrationCase],
    tol: Tolerance,
) -> list[str]:
    """The calibration feedback (ADR-076's connection): this M2 run against a baseline run, case by case, with
    `brain.calibration_set.detect_regression`. The tolerance and the baseline are the caller's (registered before
    the baseline M2, user decision 2026-12-06, 6); the lines go under the M2 report."""
    by_id = {c.id for c in cases}

    def summary(some: Sequence[Mapping[str, object]]) -> dict[str, CaseSummary]:
        return summarize(
            cases,
            [outcome_of(str(r.get("case")), int(cast(int, r["rep"])), r) for r in some if str(r.get("case")) in by_id],
        )

    report = detect_regression(summary(baseline_rows), summary(rows), tol)
    detection = "-" if report.defect_detection is None else f"{report.defect_detection:.3f}"
    lines = ["", "## 기준선 대비 (보정 환류)", ""]
    lines += [f"- 판정: **{report.verdict}**, 결함 탐지율 {detection}, 판정 불가 비율 {report.undetermined_share:.3f}"]
    lines += [f"- 거짓 후보 증가 경보: {'예' if report.false_candidates_rising else '아니오'}", ""]
    lines += ["| 사례 | 판정 | 근거 |", "|---|---|---|"]
    lines += [f"| {f.case_id} | {f.verdict} | {f.detail} |" for f in report.findings]
    lines += [f"- {note}" for note in report.notes]
    return lines


def render_m2(
    title: str,
    cases: Sequence[tuple[str, str, int, int, int, int]],
    table: LagOptionTable,
    *,
    alpha_per_query: float,
    lookahead_doubled: bool = False,
    validity: M2Validity | None = None,
    survival: LagRuleSurvival | None = None,
) -> str:
    """The M2 report. `cases`: (case id, kind, measured, hits, not reached, failed) per case, from
    `brain.calibration_set.summarize` (planted: validated; null: false candidates; defect: detected of the batches
    that reached the validator). `validity`: the run's `m2_validity`, shown as a section of its own. `survival`
    (ADR-076 addendum 3): what each lag rule alone drops of the planted batches, so its cost cannot hide."""
    lines = [f"# {title}", ""]
    if validity is not None:
        lines += ["## M2 유효 판정 (ADR-067 결정 6, ADR-076 보강 2)", ""]
        lines += [f"- 판정: **{validity.verdict}** ({validity.why})", ""]
        lines += ["| 결함 | 잡음 | 검증기 도달 | 돈 배치 |", "|---|---|---|---|"]
        lines += [f"| {d} | {c} | {r} | {n} |" for d, (c, r, n) in validity.defects.items()]
        lines += [""]
    lines += ["## 사례별 결과", ""]
    lines += ["| 사례 | 종류 | 잰 배치 | 적중 | 비율 | 검증기 전 탈락 | 실패 |", "|---|---|---|---|---|---|---|"]
    for cid, kind, measured, hits, not_reached, failed in cases:
        rate = "-" if measured == 0 else f"{hits / measured:.3f}"
        lines.append(f"| {cid} | {kind} | {measured} | {hits} | {rate} | {not_reached} | {failed} |")
    choice, why = choose_lag_option(table, lookahead_doubled=lookahead_doubled)
    lines += ["", "## ADR-076 안 A·B (같은 행으로 계산, 판정 아님)", ""]
    lines += [f"- 심은 알파 배치(분모): {table.planted_batches}, 현 규칙 통과: {table.current_passes}"]
    lines += [f"- 안 B의 기준: 스트레스 p < {alpha_per_query:g}(검증기와 같은 비교)", ""]
    lines += ["| 안 | 통과 | 손실 | 현 통과 중 탈락 비율 | lookahead 잡음 / 후보 |", "|---|---|---|---|---|"]
    for o in ("A", "B", "A+B"):
        dropped = "-" if table.current_passes == 0 else f"{1 - table.passes[o] / table.current_passes:.3f}"
        lines.append(
            f"| {o} | {table.passes[o]} | {table.loss[o]:.4f} | {dropped} | "
            f"{table.lookahead_caught[o]} / {table.lookahead_reached} |"
        )
    lines += ["", f"- 현 규칙의 lookahead: {table.lookahead_caught['current']} / {table.lookahead_reached}"]
    lines += ["- 여기서 lookahead '잡음'은 그 규칙에서 미통과라는 뜻이다. 사례 표의 결함 적중은 세트가 정한 표시"]
    lines += ["  (lookahead: lag 스트레스 사유)로 세므로 두 숫자가 다를 수 있다."]
    lines += ["", "| 알파 | 심은 배치 | 현 통과 | A | B | A+B | 손실 A | 손실 B |", "|---|---|---|---|---|---|---|---|"]
    for alpha, c in sorted(table.by_alpha.items()):
        n = c["batches"]
        loss_a = "-" if n == 0 else f"{(c['current'] - c['A']) / n:.4f}"
        loss_b = "-" if n == 0 else f"{(c['current'] - c['B']) / n:.4f}"
        lines.append(f"| {alpha} | {n} | {c['current']} | {c['A']} | {c['B']} | {c['A+B']} | {loss_a} | {loss_b} |")
    lines += ["", f"- 등록된 선택 규칙(ADR-076 결정 4)의 결과: **{choice}** ({why})"]
    lines += ["- 이 표는 계산이다. 안의 선택과 검증기 적용은 result-verifier 재계산 뒤 별도 단계에서 한다."]
    if survival is not None:
        lines += ["", "## ADR-076 lag 규칙별 생존 (보강 3, 같은 행으로 계산)", ""]
        lines += [f"- 대상: lag 밖의 조건을 모두 채우고 부호 규칙(OLD)을 통과한 심은 알파 배치 {survival.old_passes}개"]
        lines += ["- OLD = 두 lag SR > 0, B = 그리고 p < alpha/k"]
        lines += [f"- {lag_rule_text(DecisionRule())}"]
        lines += ["", render_lag_rule_survival(survival)]
    return "\n".join(lines) + "\n"


# ---- M4b: the S1 exposure switch, off against on (ADR-070 decision 4; registered before the measurement)

M4B_JUDGED_Z = 4.0  # (c) is judged at z 4; z 3 is reported only
M4B_REPORT_Z = 3.0
# user decision 2026-12-06 (ADR-075): the z 4 rule cells run 3 x 43 replications in both runs, 2 cells x 129 = 258
# pairs (the pair count of ADR-070's power table); only the replication count grows, no judged number changes
M4B_REPS = 3 * M1_REPS
M4B_SPARSE_FAMILY = "mean_reversion"
M4B_SPARSE_MAX = 3  # (a): at most 3 of the first 43 mean_reversion batches are unexposed (ADR-070's 3 / 43)
M4B_NULL_MAX = (3, 1)  # (b): false candidates, false final passes of the 888 null batches (ADR-068 decision 2)
M4B_MARGIN = 0.05  # (c): the one-sided 95 % lower bound of the paired recovery difference >= -margin
M4B_PROXY_RHO = 0.5  # (d): rank correlation of the S1 proxy with S2's gross exposure
M4B_KEEP = (0.6, 0.8)  # the KEEP assumptions of the power table (ADR-070)
M4B_DIFFS = (-0.05, -0.02, 0.0, 0.05)  # the true differences of the report's power table

M4bVerdict = Literal["adopt", "reject", "waiting"]


def is_model_row(row: Mapping[str, object]) -> bool:
    """A model cell (combo, ridge): the switch never applies there (user decision 2026-12-06, 5)."""
    return str(row.get("family")) in MODEL_CELLS


def m4b_unexposed(row: Mapping[str, object]) -> bool:
    """Condition (a) (user decision 2026-12-06, an addendum to ADR-070's wording): the batch never reached an
    exposure that can be judged. It ended `sparse`, or no point finished S2 at all: with the switch on, a batch
    whose S1 points all miss the bar sends nothing to S2 and is labelled `no_signal` (`campaign.classify` checks
    that first), which would meet a count of the `sparse` label without any improvement."""
    points = cast(Sequence[Mapping[str, object]], row.get("s2_points") or [])
    return row.get("cause") == "sparse" or not any(p.get("status") == "done" for p in points)


def paired_wald(off: Sequence[bool], on: Sequence[bool]) -> tuple[float, float, float]:
    """(mean difference on - off, its standard error, the one-sided 95 % lower bound) of paired outcomes."""
    if len(off) != len(on) or len(off) < 2:
        raise ValueError("a paired comparison needs the same >= 2 pairs on both sides")
    d = np.asarray(on, dtype=np.float64) - np.asarray(off, dtype=np.float64)
    mean = float(d.mean())
    se = float(d.std(ddof=1)) / math.sqrt(d.shape[0])
    return mean, se, mean - Z90 * se


def m4b_pair_keys(reps: int = M4B_REPS) -> list[Key]:
    """The judged pairs: the rule cells of the criterion alphas at z 4, every replication (2 x 129 = 258)."""
    cells = [c for c in paired_conditions("v0p", (M4B_JUDGED_Z,)) if c.family not in MODEL_CELLS]
    return [(c.alpha, c.z, c.family, rep) for c in cells for rep in range(reps)]


def m4b_null_keys(null_reps: int = M1_NULL_REPS) -> list[Key]:
    """The null gate's batches: the four V0' null families x 222 = 888."""
    return [(c.alpha, c.z, c.family, rep) for c in paired_null_conditions("v0p") for rep in range(null_reps)]


def m4b_allowed_keys(*, reps: int, base_reps: int, null_reps: int) -> set[Key]:
    """Every batch an M4b state file may hold: the judged pairs, the nulls, and the m1a signal cells at the base
    replication count (z 3 and the model cells are reported, never judged)."""
    signal = paired_conditions("v0p", M1_KINDS["m1a"].zs)
    base = {(c.alpha, c.z, c.family, rep) for c in signal for rep in range(base_reps)}
    return base | set(m4b_pair_keys(reps)) | set(m4b_null_keys(null_reps))


def m4b_row_problem(
    row: Mapping[str, object], *, source: str, switch: str | None, digest: str, seed: int, cost: str
) -> str | None:
    """Why a row is not of the registered M4b run its file is given as (None: it is): a registered (non-trial) m1a
    row under the registered v2 settings hash, on the registered seed and cost table, of the named null source and
    switch state, at the registered S1 budget (a budget-probe row is a diagnostic). A row without its batch key
    (alpha, z, family, rep) is no row of any run."""
    alpha, z, family, rep = (row.get(k) for k in ("alpha", "z", "family", "rep"))
    keyed = isinstance(alpha, str) and isinstance(family, str)
    keyed = keyed and isinstance(z, int | float) and not isinstance(z, bool)
    if not (keyed and isinstance(rep, int) and not isinstance(rep, bool)):
        return "no batch key (alpha, z, family, rep)"
    if row.get("trial") is True:
        return "a trial row"
    if row.get("m1") != "m1a":
        return f"m1 {row.get('m1')!r}, not 'm1a'"
    if row.get("settings_digest") != digest:
        return f"settings hash {row.get('settings_digest')!r}, not the registered {digest}"
    if row.get("seed") != seed:
        return f"seed {row.get('seed')!r}, not the registered {seed}"
    v2 = row.get("v2")
    if not isinstance(v2, Mapping):
        return "no harness v2 variant"
    variant = cast(Mapping[str, object], v2)
    want = {"source": SOURCE_NAMES[source], "switch": switch, "cost": cost, "s1_count": None}
    for name, value in want.items():
        if variant.get(name) != value:
            return f"v2.{name} {variant.get(name)!r}, not {value!r}"
    return None


@dataclass(frozen=True, slots=True)
class M4bResult:
    verdict: M4bVerdict
    waiting: tuple[str, ...]  # what the registered design still lacks (then nothing is judged)
    conditions: Mapping[str, Mapping[str, object]]  # "a".."d": {"ok": bool, ...numbers}
    report_only: Mapping[str, object]  # z 3, the off run's nulls, the model cells, the causes behind (a)


def _keyed(name: str, rows: Sequence[Mapping[str, object]], allowed: set[Key]) -> dict[Key, Mapping[str, object]]:
    """The rows of one state file by batch. A batch written twice or one outside the design is an error, never a
    silent overwrite: the file is not the run it is given as (CLAUDE.md Gotcha 2026-11-26)."""
    out: dict[Key, Mapping[str, object]] = {}
    doubled = 0
    for r in rows:
        k = key_of(r)
        doubled += k in out
        out[k] = r
    extra = sorted(set(out) - allowed)
    if doubled or extra:
        first = f" (first: {extra[0]})" if extra else ""
        raise ValueError(f"{name}: {doubled} batches are there more than once, {len(extra)} outside the design{first}")
    return out


def _m4b_hits(rows: Mapping[Key, Mapping[str, object]], keys: Sequence[Key]) -> list[bool]:
    return [rows[k].get("validated") is True for k in keys]


def _both(a: Mapping[Key, object], b: Mapping[Key, object], z: float, *, model: bool) -> list[Key]:
    """The signal batches both runs hold at strength z, rule or model cells (for the reported counts)."""
    return sorted(k for k in set(a) & set(b) if k[0] != "none" and k[1] == z and (k[2] in MODEL_CELLS) is model)


def m4b_judgment(
    off: Sequence[Mapping[str, object]],
    on: Sequence[Mapping[str, object]],
    on_boot: Sequence[Mapping[str, object]],
    off_boot: Sequence[Mapping[str, object]] | None = None,
    *,
    reps: int = M4B_REPS,
    base_reps: int = M1_REPS,
    null_reps: int = M1_NULL_REPS,
) -> M4bResult:
    """ADR-070 decision 4, as registered before M4b. `off` / `on`: the neutral runs without / with the switch (the
    same seed and setup, so the same markets); `on_boot`: the switched run's bootstrap null (ADR-071 decision 4:
    both nulls, the stricter side); `off_boot` is reported only. The switch acts on rule cells only, so (a), (c)
    and (d) read rule cells; the model cells are reported apart. The null gate (b) keeps its registered 888 batches
    (4 families x 222), model families included.
    (a) of the switched run's first 43 mean_reversion batches at z 4, those that never reached a judgeable
        exposure (`m4b_unexposed`) <= 3;
    (b) the switched run's false candidates <= 3 and false final passes <= 1 under BOTH nulls;
    (c) z 4 recovery over the 258 pairs (2 rule cells x 129 replications): the one-sided 95 % lower bound of
        (on - off) >= -0.05 (paired Wald); z 3 is reported;
    (d) over the S2 points of the off run's 258 judged batches, rank correlation of the S1 proxy with S2's gross
        exposure >= 0.5.
    All four -> adopt; any miss -> reject; a judged batch missing -> waiting (nothing judged). A batch written twice
    or outside the design raises ValueError."""
    allowed = m4b_allowed_keys(reps=reps, base_reps=base_reps, null_reps=null_reps)
    off_by, on_by = _keyed("off", off, allowed), _keyed("on", on, allowed)
    boot_by = _keyed("on-boot", on_boot, allowed)
    off_boot_by = None if off_boot is None else _keyed("off-boot", off_boot, allowed)
    pairs, nulls = m4b_pair_keys(reps), m4b_null_keys(null_reps)
    waiting: list[str] = []
    for name, have, wanted, what in (
        ("off", off_by, pairs, f"z {M4B_JUDGED_Z:g} rule-cell batches"),
        ("on", on_by, pairs, f"z {M4B_JUDGED_Z:g} rule-cell batches"),
        ("on", on_by, nulls, "neutral null batches"),
        ("on-boot", boot_by, nulls, "bootstrap null batches"),
    ):
        if missing := len(set(wanted) - set(have)):
            waiting.append(f"{name}: {missing} of {len(wanted)} {what} are missing")
    sparse_keys = [k for k in pairs if k[2] == M4B_SPARSE_FAMILY and k[3] < base_reps]
    model, z3 = _both(off_by, on_by, M4B_JUDGED_Z, model=True), _both(off_by, on_by, M4B_REPORT_Z, model=False)

    def gate(rows: Mapping[Key, Mapping[str, object]] | None, name: str) -> list[int] | None:
        if rows is None:
            return None
        count = null_count(name, list(rows.values()))
        return [count.candidates, count.passes]

    def causes(rows: Mapping[Key, Mapping[str, object]]) -> dict[str, int]:
        found = [str(rows[k].get("cause")) for k in sparse_keys if k in rows]
        return {c: found.count(c) for c in sorted(set(found))}

    report: dict[str, object] = {
        "model_cells_z4": {
            "pairs": len(model),
            "off": sum(_m4b_hits(off_by, model)),
            "on": sum(_m4b_hits(on_by, model)),
        },
        "z3": {"pairs": len(z3), "off": sum(_m4b_hits(off_by, z3)), "on": sum(_m4b_hits(on_by, z3))},
        "off_nulls": {"neutral": gate(off_by, "neutral"), "bootstrap": gate(off_boot_by, "bootstrap")},
        # the causes of the (a) batches in both runs: a switched batch whose points all miss the bar sends nothing
        # to S2 and ends `no_signal`, not `sparse`
        "sparse_family_causes": {"off": causes(off_by), "on": causes(on_by)},
    }
    if waiting:
        return M4bResult("waiting", tuple(waiting), {}, report)
    points = [
        (float(cast(float, p["proxy"])), float(cast(float, p["gross"])))
        for k in pairs
        for p in cast(Sequence[Mapping[str, object]], off_by[k].get("s2_points") or [])
        if isinstance(p.get("proxy"), int | float) and isinstance(p.get("gross"), int | float)
    ]
    sparse = sum(1 for k in sparse_keys if m4b_unexposed(on_by[k]))
    neutral, boot = null_count("neutral", list(on_by.values())), null_count("bootstrap", list(boot_by.values()))
    strict = stricter_null([boot, neutral])
    off_hits, on_hits = _m4b_hits(off_by, pairs), _m4b_hits(on_by, pairs)
    mean, se, lower = paired_wald(off_hits, on_hits)
    rho = spearman_rho([p for p, _ in points], [g for _, g in points])
    conditions: dict[str, Mapping[str, object]] = {
        "a": {"ok": sparse <= M4B_SPARSE_MAX, "sparse": sparse, "of": len(sparse_keys)},
        "b": {
            "ok": strict.candidates <= M4B_NULL_MAX[0] and strict.passes <= M4B_NULL_MAX[1],
            "candidates": strict.candidates,
            "passes": strict.passes,
            "neutral": [neutral.candidates, neutral.passes],
            "bootstrap": [boot.candidates, boot.passes],
        },
        "c": {
            "ok": lower >= -M4B_MARGIN,
            "pairs": len(pairs),
            "off": sum(off_hits),
            "on": sum(on_hits),
            "difference": mean,
            "se": se,
            "lower": lower,
        },
        "d": {"ok": rho is not None and rho >= M4B_PROXY_RHO, "rho": rho, "points": len(points)},
    }
    adopt = all(bool(c["ok"]) for c in conditions.values())
    return M4bResult("adopt" if adopt else "reject", (), conditions, report | {"s2_points": len(points)})


def keep_feasible(base: float, new: float, keep: float) -> bool:
    """Whether the paired model of ADR-070 / ADR-075 can hold the new arm's rate `new` with KEEP: with a high base
    rate the baseline failures are too few to supply the new arm's other successes, and a simulated "difference"
    would be another one than asked for."""
    if not (0.0 <= base < 1.0 and 0.0 <= new <= 1.0):
        return False
    if base == 0.0:  # nothing to keep: every success of the new arm comes from the baseline failures
        return True
    return (new - base * min(keep, new / base)) / (1.0 - base) <= 1.0


def m4b_power_table(*, pairs: int, base: float, sims: int = 2000, seed: int = 0) -> list[list[float | None]]:
    """P((c) passes | true difference) per KEEP assumption (rows) and true difference of `M4B_DIFFS` (columns);
    None where the KEEP assumption cannot hold that difference at this base rate."""
    return [
        [
            noninferiority_power(n=pairs, base=base, diff=d, keep=keep, margin=M4B_MARGIN, sims=sims, seed=seed)
            if keep_feasible(base, base + d, keep)
            else None
            for d in M4B_DIFFS
        ]
        for keep in M4B_KEEP
    ]


def render_m4b(result: M4bResult, *, sims: int = 2000, seed: int = 0) -> str:
    """The M4b report: the verdict, the four conditions with their numbers, what is reported only, and the power
    of the judgment (ADR-075 decision 1: the non-inferiority pass probability by true difference under both KEEP
    assumptions, and the null gate's pass probability by true false-candidate rate)."""
    words = {"adopt": "채택", "reject": "기각", "waiting": "대기"}
    lines = ["# M4b: S1 노출 스위치 끔/켬 짝 비교 (ADR-070 결정 4)", "", f"- 판정: **{words[result.verdict]}**"]
    if result.waiting:
        lines += ["- 등록 설계가 다 차지 않아 판정하지 않는다:", *(f"  - {w}" for w in result.waiting)]
    else:
        a, b, c, d = (result.conditions[k] for k in "abcd")

        def mark(cond: Mapping[str, object]) -> str:
            return "충족" if cond["ok"] else "미달"

        rho = d["rho"]
        lines += [
            "",
            "| 조건 | 값 | 기준 | 결과 |",
            "|---|---|---|---|",
            f"| (a) mean_reversion sparse(켬, z 4, 앞 {a['of']}배치) | {a['sparse']} / {a['of']} "
            f"| ≤ {M4B_SPARSE_MAX} | {mark(a)} |",
            f"| (b) 귀무 거짓 후보 / 최종 통과(켬, 두 귀무 중 큰 값) | {b['candidates']} / {b['passes']} "
            f"| ≤ {M4B_NULL_MAX[0]} / ≤ {M4B_NULL_MAX[1]} | {mark(b)} |",
            f"| (c) z 4 회수 차이(켬 - 끔)의 단측 95% 하한 | {cast(float, c['lower']):+.4f} "
            f"(차이 {cast(float, c['difference']):+.4f}, 켬 {c['on']} / 끔 {c['off']} / 짝 {c['pairs']}) "
            f"| ≥ -{M4B_MARGIN} | {mark(c)} |",
            f"| (d) S1 대리값과 S2 총노출의 순위 상관(끔, z 4 규칙 셀의 점 {d['points']}개) "
            f"| {'-' if rho is None else f'{cast(float, rho):.3f}'} | ≥ {M4B_PROXY_RHO} | {mark(d)} |",
            "",
            f"- (b)의 귀무별 값(거짓 후보, 최종 통과): neutral {b['neutral']}, bootstrap {b['bootstrap']}",
        ]
        pairs = int(cast(int, c["pairs"]))
        base = int(cast(int, c["off"])) / pairs
        lines += ["", "## 이 판정의 검정력 (ADR-075, 짝 이진 모의)", ""]
        lines += [f"- (c) 짝 {pairs}개, 끔 회수율 {base:.3f}에서 진짜 차이별 통과 확률:"]
        lines += ["", "| 진짜 차이 | " + " | ".join(f"{x:+g}" for x in M4B_DIFFS) + " |", "|---|---|---|---|---|"]
        table = m4b_power_table(pairs=pairs, base=base, sims=sims, seed=seed)
        for keep, row in zip(M4B_KEEP, table, strict=True):
            lines.append(f"| KEEP {keep} | " + " | ".join("-" if p is None else f"{p:.2f}" for p in row) + " |")
        lines += ["", "- `-`: 그 끔 회수율에서는 KEEP 가정으로 그 차이를 만들 수 없다(가정 불가, 계산하지 않음)."]
        lines += ["- 통과 확률이 0.8 미만인 칸에서는 기각이 스위치의 유해를 뜻하지 않는다(검정력 부족)."]
        gate = [null_gate_pass(r, allowed=M4B_NULL_MAX[0], batches=888) for r in NULL_RATES]
        lines += ["- (b) 거짓 후보 관문(888 중 ≤ 3)의 통과 확률, 진짜 율 " + " / ".join(f"{r:g}" for r in NULL_RATES)]
        lines += ["  : " + " / ".join(f"{p:.3f}" for p in gate) + " (귀무 하나 기준, 두 귀무를 모두 넘어야 한다)"]
    r = result.report_only
    lines += ["", "## 보고만 하는 값 (판정에 쓰지 않는다)", ""]
    lines += [f"- z 3 회수(규칙 셀): {r['z3']}", f"- 모델 셀 z 4 회수(스위치 미적용): {r['model_cells_z4']}"]
    lines += [f"- 끔 실행의 귀무(거짓 후보, 최종 통과): {r['off_nulls']}"]
    lines += [f"- (a) 배치의 원인 분포(끔 / 켬): {r['sparse_family_causes']}"]
    lines += ["", "- 이 표는 계산이다. 채택 여부는 result-verifier 재계산 뒤 ADR로 기록한다."]
    return "\n".join(lines) + "\n"
