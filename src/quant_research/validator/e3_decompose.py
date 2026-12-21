"""E3 (ADR-083 decision 3 with addendum 1; ADR-084 decision 2): the cost-prior pairs with the keep-loss record.
The registered design and how its rows are read (pure, no I/O). A DECOMPOSITION, not an adoption verdict: whatever
it says, research keeps costing max(calibrated, prior) (ADR-077).

Arms, paired on the same synthetic markets of harness v2.1 (cells `<family>@1d|top100|w2`, cross window w1, space
v5, the funnel under the residual selection: the rule in force, ADR-078):
  C = the calibrated costs (S1 calibrated);  P = the prior costs (S1 prior).
The validator judges both at max(calibrated, prior). Signal: slow_reversion and cross at z 4, 129 markets each =
258 pairs (seed 75). Null: `neutral` only, 444 markets x the two rule families = 888 batches (seed 76).
`tools/measure_e3.py` writes one JSON line per key; this module names the keys, checks the rows and reads them.

What is read:
  cost share  S = (cand_P - cand_C) / (cand_v1 - cand_C), candidates = stage-1 R0 candidates among the 258 signal
              pairs; cand_v1 (후보_v1) = the reference count converted from m1a, the registered constant
              `CANDIDATES_V1` = 50 (ADR-083 addendum 7). S >= 0.5: cost is the main cause of the recovery
              loss; S <= 0.2: it is not; between: mixed. Denominator <= 0 (or no reference): S is not computed,
              "비용 몫 판정 불가", recorded as mixed (addendum 1).
  keep loss   (ADR-084 decision 2) over arm C's 258 signal pairs. Every t = daily SR x sqrt(days) on the two
              confirmation splits joined:
                t_O        the oracle
                t_G*       the largest GROSS (cost-free) t among the batch's S2 points; p* = that point
                t_N(p*)    the NET t of p* (arm C's costs)
                t_S(raw)   the net t of the point the selection-split RAW SR picks
                t_S        the net t of the point the rule in force (the residual SR) picks
              L = t_O - t_S = expression (t_O - t_G*) + cost (t_G* - t_N(p*)) + S3 noise (t_N(p*) - t_S(raw))
              + residual selection (t_S(raw) - t_S). The parts are summed over the batches; a share is a part's sum
              over the summed t_O (the four sum to 1 - sum t_S / sum t_O), and also over the summed L (what
              ADR-084 decision 4 reads); negative shares are reported as they are. Each share has a batch-block
              bootstrap 95 % interval. A batch without all five t values (nothing picked, no variance) is left
              out and counted.
  beside them the place the oracle itself fell (`funnel_power.oracle_stage`), arm P's false candidates on the
  null against arm C's, and each arm's stage survival.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal, cast

import numpy as np
import numpy.typing as npt

from quant_research.validator.funnel_power import E3_SEEDS, STAGES

F64 = npt.NDArray[np.float64]
ArmName = Literal["c", "p"]
Band = Literal["main", "minor", "mixed", "undefined"]
PickBy = Literal["raw", "residual"]

ADR = "ADR-083 decision 3 (addendum 1), ADR-084 decision 2"
REGISTRATION_DOC = "docs/measurements/2026-12-21-e3-registration.md"  # registered by ADR-083 addendum 7
STATE_DIR = "e3-cost-prior"
ALPHAS: tuple[str, ...] = ("slow_reversion", "cross")
CELL_FAMILY: dict[str, str] = {"slow_reversion": "mean_reversion", "cross": "low_vol"}
Z = 4  # the oracle z of the signal markets (the strengths of the harness setup, `<alpha>:4`)
PAIRS_PER_ALPHA = 129  # 258 pairs
NULL_KIND = "neutral"  # the only null of E3
NULL_MARKETS = 444  # x 2 rule families = 888 batches
SIGNAL_SEED = E3_SEEDS["signal"]
NULL_SEED = E3_SEEDS["null_neutral"]
TRIAL_SEED = 9
MIN_FREE_MB = 3_000
ARM_NAMES: tuple[ArmName, ...] = ("c", "p")
ARMS: dict[str, dict[str, str]] = {
    "c": {"selection_rule": "funnel", "selection_sr": "residual", "cost": "calibrated"},
    "p": {"selection_rule": "funnel", "selection_sr": "residual", "cost": "prior"},
}
CANDIDATE_RULE = "r0"  # the stage-1 rule S counts its candidates at
JUDGED_ON: tuple[str, ...] = ("r1",)  # the flags a batch is judged by the validator on (an R0 candidate is one)
S_MAIN = Fraction(1, 2)
S_MINOR = Fraction(1, 5)
# 후보_v1: the reference count of the cost share, m1a's R0 candidates of the same alphas at z 4: 50 of 258 (22
# slow_reversion + 28 cross, docs/measurements/2026-12-05-m1-ab-verdict.md); E3 has 258 pairs too, so the count
# converts 1 to 1 (registered by ADR-083 addendum 7). None = not registered: no registered call starts and S
# reads "undefined"
CANDIDATES_V1: Fraction | None = Fraction(50)
KEEP_FIELDS: tuple[str, ...] = ("t_o", "t_g_star", "t_n_pstar", "t_s_raw", "t_s", "days", "s2_points", "oracle_stage")
T_FIELDS: tuple[str, ...] = KEEP_FIELDS[:5]
SHARES: tuple[str, ...] = ("expression", "cost", "s3_noise", "residual_selection")
ORACLE_STAGES: tuple[str, ...] = ("pass", "bar", "holdout_h0", "holdout_psr")
BOOTSTRAP_REPS = 10_000
BOOTSTRAP_SEED = 0
BOOTSTRAP_LEVEL = 0.95
VALIDATOR_RULE = "cd87ba40a31843a377ddbf6f5e52a1e9328f82e0b83b42b24b04071bdecfce09"
BAND_TEXT: dict[Band, str] = {
    "main": "비용이 회수 손실의 주원인 (S >= 0.5)",
    "minor": "비용은 주원인이 아님 (S <= 0.2)",
    "mixed": "혼합 (0.2 < S < 0.5)",
    "undefined": "비용 몫 판정 불가 (분모 <= 0 또는 후보_v1 미정; 혼합으로 기록)",
}


def signal_key(alpha: str, k: int) -> str:
    return f"signal|{alpha}|{k}"


def null_key(family: str, k: int) -> str:
    return f"null|{NULL_KIND}|{family}|{k}"


def registered_keys() -> frozenset[str]:
    """Every key the registered design names: 258 signal pairs and 888 neutral null batches."""
    keys = {signal_key(a, k) for a in ALPHAS for k in range(PAIRS_PER_ALPHA)}
    keys |= {null_key(f, k) for f in CELL_FAMILY.values() for k in range(NULL_MARKETS)}
    return frozenset(keys)


def _reference(candidates_v1: Fraction | None) -> str | None:
    return None if candidates_v1 is None else f"{candidates_v1.numerator}/{candidates_v1.denominator}"


def settings_e3(candidates_v1: Fraction | None = CANDIDATES_V1) -> dict[str, object]:
    """What E3 is run and read by, hashed by `digest_e3` (changing one needs a new registration)."""
    return {
        "adr": ADR,
        "arms": {name: dict(arm) for name, arm in ARMS.items()},
        "judged_cost": "max(calibrated, prior) for both arms (ADR-077)",
        "judged_on": list(JUDGED_ON),
        "signal": {"alphas": list(ALPHAS), "cell_family": CELL_FAMILY, "z": Z, "pairs_per_alpha": PAIRS_PER_ALPHA},
        "nulls": {"kinds": [NULL_KIND], "markets": NULL_MARKETS, "families": sorted(CELL_FAMILY.values())},
        "seeds": {"signal": SIGNAL_SEED, "null_neutral": NULL_SEED, "trial": TRIAL_SEED},
        "cost_share": {
            "formula": "(cand_P - cand_C) / (cand_v1 - cand_C)",
            "candidate_rule": CANDIDATE_RULE,
            "reference_candidates": _reference(candidates_v1),
            "main": float(S_MAIN),
            "minor": float(S_MINOR),
            "undefined": "denominator <= 0 or no reference: S is not computed, recorded as mixed (addendum 1)",
        },
        "keep": {
            "fields": list(KEEP_FIELDS),
            "t": "daily SR x sqrt(days) on the two confirmation splits joined",
            "star": "the largest gross t among the S2 points (CostModel(stress=0)); the earlier trial on a tie",
            "picks": "exposed S2 points, the largest selection-split SR (raw / residual), the earlier trial on a tie",
            "shares": list(SHARES),
            "parts": ["t_o - t_g_star", "t_g_star - t_n_pstar", "t_n_pstar - t_s_raw", "t_s_raw - t_s"],
            "normalisers": ["sum t_o", "sum (t_o - t_s)"],
            "sample": "arm c, the signal pairs with all five t values",
        },
        "oracle_stage": {
            "stages": list(ORACLE_STAGES),
            "bar": "expected_max_sr(pooled N, 1 / joined confirmation days)",
            "holdout": "sr_test rejects H0, then PSR > 1 - alpha / k (funnel_power.oracle_stage)",
        },
        "bootstrap": {
            "unit": "batch",
            "replications": BOOTSTRAP_REPS,
            "seed": BOOTSTRAP_SEED,
            "level": BOOTSTRAP_LEVEL,
            "interval": "percentile",
        },
        "harness": {"version": "v2.1", "source": "neutral", "cost": "cost-cal-v1:ecb38effb8f1"},
        "validator_rule": VALIDATOR_RULE,
        "min_free_mb": MIN_FREE_MB,
    }


def digest_e3(candidates_v1: Fraction | None = CANDIDATES_V1) -> str:
    body = json.dumps(settings_e3(candidates_v1), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def registration_problems(candidates_v1: Fraction | None = CANDIDATES_V1) -> list[str]:
    """What of the design itself is still open (beside the registration document's sha256): a registered call
    does not start while this is not empty."""
    if candidates_v1 is None:
        return ["후보_v1 (the cost share's reference count, CANDIDATES_V1) is not set: decided at registration"]
    return []


# ---- the keep record of one batch


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(float(value)):
        return None
    return float(value)


def t_stat(pnl: F64 | None) -> float | None:
    """Daily SR x sqrt(days) of a daily pnl series; None without a variance (fewer than two days, a flat series)."""
    if pnl is None or pnl.shape[0] < 2:
        return None
    sd = float(np.std(pnl, ddof=1))
    if not math.isfinite(sd) or sd <= 0.0:
        return None
    return float(np.mean(pnl)) / sd * math.sqrt(pnl.shape[0])


@dataclass(frozen=True, slots=True)
class PointT:
    """One S2 point of a batch: its selection-split SRs and its confirmation t without and with costs."""

    trial_id: int
    exposed: bool  # gross exposure >= the runner's minimum: only such a point can be picked for S3
    sr_raw: float | None
    sr_residual: float | None
    t_gross: float | None
    t_net: float | None


def pick(points: Sequence[PointT], by: PickBy) -> PointT | None:
    """The point a selection SR picks, by the runner's rule (`campaign_runner.summarize`): the exposed points, the
    largest SR (a missing SR reads as the lowest), the earlier trial on a tie."""

    def sr(p: PointT) -> float:
        value = p.sr_raw if by == "raw" else p.sr_residual
        return -math.inf if value is None else value

    return max((p for p in points if p.exposed), key=lambda p: (sr(p), -p.trial_id), default=None)


def keep_record(oracle: F64, points: Sequence[PointT], *, stage: str) -> dict[str, object]:
    """ADR-084 decision 2 for one batch of arm C: the five t values, the days of the joined confirmation (the
    oracle's), every S2 point with its role, and the place the oracle fell."""
    star = max(
        (p for p in points if p.t_gross is not None), key=lambda p: (p.t_gross or 0.0, -p.trial_id), default=None
    )
    raw, residual = pick(points, "raw"), pick(points, "residual")
    roles = {"star": star, "raw": raw, "residual": residual}
    return {
        "t_o": t_stat(oracle),
        "t_g_star": None if star is None else star.t_gross,
        "t_n_pstar": None if star is None else star.t_net,
        "t_s_raw": None if raw is None else raw.t_net,
        "t_s": None if residual is None else residual.t_net,
        "days": int(oracle.shape[0]),
        "s2_points": [
            {
                "trial_id": p.trial_id,
                "exposed": p.exposed,
                "sr_raw": p.sr_raw,
                "sr_residual": p.sr_residual,
                "t_gross": p.t_gross,
                "t_net": p.t_net,
                "roles": [
                    name for name, chosen in roles.items() if chosen is not None and chosen.trial_id == p.trial_id
                ],
            }
            for p in points
        ],
        "oracle_stage": stage,
    }


# ---- rows


def _arm(row: Mapping[str, object], arm: str) -> Mapping[str, object]:
    value = row.get(arm)
    if not isinstance(value, Mapping):
        raise ValueError(f"{row.get('key')}: arm {arm} is missing")
    return cast(Mapping[str, object], value)


def _flag(arm: Mapping[str, object], name: str) -> bool:
    return arm.get(name) is True


def passed(arm: Mapping[str, object]) -> bool:
    """A validator pass: a candidate at the counted rule whose C4 verdict passed."""
    verdict = arm.get("verdict")
    return (
        _flag(arm, CANDIDATE_RULE)
        and isinstance(verdict, Mapping)
        and cast(Mapping[str, object], verdict).get("passed") is True
    )


def _signal(rows: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
    return [r for r in rows if str(r.get("key", "")).startswith("signal|")]


def _null(rows: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
    return [r for r in rows if str(r.get("key", "")).startswith("null|")]


def _keep_of(row: Mapping[str, object]) -> Mapping[str, object] | None:
    arm = row.get("c")
    keep = cast(Mapping[str, object], arm).get("keep") if isinstance(arm, Mapping) else None
    if not isinstance(keep, Mapping):
        return None
    record = cast(Mapping[str, object], keep)
    return record if all(f in record for f in KEEP_FIELDS) else None


def report_problems(rows: Sequence[Mapping[str, object]], settings_digest: str) -> list[str]:
    """Why these rows cannot be read as E3: trial rows, duplicated / missing / unexpected keys, mixed provenance,
    another settings digest than `settings_digest` (the registered one), a missing arm, a candidate at the counted
    rule without a verdict, a signal row without its whole keep record. Empty = the registered design is whole
    (decided from the key set, never from a row count)."""
    out: list[str] = []
    keys = [str(r.get("key")) for r in rows]
    if any(r.get("trial") is True for r in rows):
        out.append("trial rows are never judged")
    if dupes := sorted({k for k in keys if keys.count(k) > 1}):
        out.append(f"{len(dupes)} keys appear more than once, e.g. {dupes[0]}")
    want = registered_keys()
    if missing := sorted(want - set(keys)):
        out.append(f"{len(missing)} registered keys have no row yet, e.g. {missing[0]}")
    if extra := sorted(set(keys) - want):
        out.append(f"{len(extra)} keys are outside the registered design, e.g. {extra[0]}")
    for name in ("code_sha", "settings_digest", "registration_sha256"):
        seen = {str(r.get(name)) for r in rows}
        if len(seen) > 1:
            out.append(f"rows carry {len(seen)} different {name} values")
    if rows and {str(r.get("settings_digest")) for r in rows} != {settings_digest}:
        out.append("rows were not written under the registered settings digest")
    armless: list[str] = []
    unjudged: list[str] = []
    for r in rows:
        for name in ARM_NAMES:
            arm = r.get(name)
            if not isinstance(arm, Mapping):
                armless.append(f"{r.get('key')}: arm {name} is missing")
                continue
            side = cast(Mapping[str, object], arm)
            if _flag(side, CANDIDATE_RULE) and not isinstance(side.get("verdict"), Mapping):
                unjudged.append(f"{r.get('key')} arm {name}")  # neither a pass nor a fail: it was never judged
    if armless:
        out.append(f"{len(armless)} arms have no record, e.g. {armless[0]}")
    if unjudged:
        out.append(f"{len(unjudged)} {CANDIDATE_RULE.upper()} candidates have no verdict, e.g. {unjudged[0]}")
    keepless = [str(r.get("key")) for r in _signal(rows) if _keep_of(r) is None]
    if keepless:
        out.append(f"{len(keepless)} signal rows have no whole keep record (arm c), e.g. {keepless[0]}")
    return out


# ---- the cost share (ADR-083 decision 3, addendum 1)


@dataclass(frozen=True, slots=True)
class CostShare:
    cand_p: int
    cand_c: int
    cand_v1: Fraction | None
    value: float | None  # S; None when it is not computed
    band: Band

    @property
    def recorded_as(self) -> Band:
        """The band of the interpretation rule the result is recorded under: an undefined S is recorded as mixed."""
        return "mixed" if self.band == "undefined" else self.band


def cost_share(*, cand_p: int, cand_c: int, cand_v1: Fraction | None) -> CostShare:
    """S = (cand_P - cand_C) / (cand_v1 - cand_C) and its band, compared in exact fractions (the boundaries 0.5 and
    0.2 belong to the outer bands). Not computed when the denominator is not positive or there is no reference."""
    if cand_v1 is None or cand_v1 - cand_c <= 0:
        return CostShare(cand_p, cand_c, cand_v1, None, "undefined")
    s = Fraction(cand_p - cand_c) / (cand_v1 - cand_c)
    band: Band = "main" if s >= S_MAIN else "minor" if s <= S_MINOR else "mixed"
    return CostShare(cand_p, cand_c, cand_v1, float(s), band)


# ---- the keep decomposition (ADR-084 decision 2)


@dataclass(frozen=True, slots=True)
class Bootstrap:
    """The percentile intervals of the four shares, in the order of `SHARES`; None where no replication had a
    positive normaliser."""

    of_oracle: tuple[tuple[float, float] | None, ...]
    of_loss: tuple[tuple[float, float] | None, ...]


def _percentiles(values: F64, keep: npt.NDArray[np.bool_], level: float) -> tuple[tuple[float, float] | None, ...]:
    if not bool(np.any(keep)):
        return tuple(None for _ in SHARES)
    tail = (1.0 - level) / 2.0
    lo = np.asarray(np.quantile(values[keep], tail, axis=0), dtype=np.float64)
    hi = np.asarray(np.quantile(values[keep], 1.0 - tail, axis=0), dtype=np.float64)
    return tuple((float(lo[j]), float(hi[j])) for j in range(len(SHARES)))


def block_bootstrap(
    parts: F64, t_o: F64, *, reps: int = BOOTSTRAP_REPS, seed: int = BOOTSTRAP_SEED, level: float = BOOTSTRAP_LEVEL
) -> Bootstrap | None:
    """Batch-block bootstrap of the shares: `reps` resamples of the batches (rows of `parts`, batches x the four
    parts, with their `t_o`) with replacement, each giving the shares of its own sums; the percentile interval at
    `level`. The same seed gives the same intervals. None without a batch. A resample whose normaliser is not
    positive has no share and is left out of that normaliser's interval."""
    n = int(parts.shape[0])
    if parts.ndim != 2 or parts.shape[1] != len(SHARES) or t_o.shape != (n,):
        raise ValueError(
            f"parts must be batches x {len(SHARES)} with one t_o per batch, got {parts.shape}, {t_o.shape}"
        )
    if reps < 1:
        raise ValueError(f"reps must be >= 1, got {reps}")
    if n == 0:
        return None
    rng = np.random.default_rng(seed)
    counts = np.asarray(rng.multinomial(n, np.full(n, 1.0 / n), size=reps), dtype=np.float64)  # reps x batches
    sums = np.asarray(counts @ parts, dtype=np.float64)  # reps x parts
    oracle = np.asarray(counts @ t_o, dtype=np.float64)
    loss = np.asarray(np.add.reduce(sums, axis=1), dtype=np.float64)
    ok_o, ok_l = oracle > 0.0, loss > 0.0
    by_oracle = np.asarray(sums / np.where(ok_o, oracle, 1.0)[:, None], dtype=np.float64)
    by_loss = np.asarray(sums / np.where(ok_l, loss, 1.0)[:, None], dtype=np.float64)
    return Bootstrap(_percentiles(by_oracle, ok_o, level), _percentiles(by_loss, ok_l, level))


@dataclass(frozen=True, slots=True)
class ShareRow:
    total: float  # the part summed over the batches (in t)
    of_oracle: float | None  # total / sum t_O; None when that sum is not positive
    of_loss: float | None  # total / L; None when L is not positive
    interval: tuple[float, float] | None  # of `of_oracle`
    loss_interval: tuple[float, float] | None  # of `of_loss`


@dataclass(frozen=True, slots=True)
class KeepDecomposition:
    batches: int  # the signal pairs with all five t values
    excluded: int  # the pairs left out: a t value missing (nothing picked, no variance)
    t_o: float  # sums over the batches
    t_s: float
    loss: float  # L = t_o - t_s
    shares: dict[str, ShareRow]


def keep_parts(keep: Mapping[str, object]) -> tuple[float, tuple[float, float, float, float], float] | None:
    """(t_O, the four parts, t_S) of one keep record; None when one of the five t values is missing."""
    t = [_finite(keep.get(name)) for name in T_FIELDS]
    if any(v is None for v in t):
        return None
    t_o, t_g, t_n, t_raw, t_s = (float(cast(float, v)) for v in t)
    return t_o, (t_o - t_g, t_g - t_n, t_n - t_raw, t_raw - t_s), t_s


def keep_decomposition(
    rows: Sequence[Mapping[str, object]], *, reps: int = BOOTSTRAP_REPS, seed: int = BOOTSTRAP_SEED
) -> KeepDecomposition:
    """The four shares of the keep loss over arm C's signal rows, with their batch-block bootstrap intervals."""
    kept: list[tuple[float, tuple[float, float, float, float], float]] = []
    excluded = 0
    for r in _signal(rows):
        keep = _keep_of(r)
        if keep is None:
            raise ValueError(f"{r.get('key')}: arm c has no whole keep record")
        parts = keep_parts(keep)
        if parts is None:
            excluded += 1
        else:
            kept.append(parts)
    t_o = math.fsum(k[0] for k in kept)
    t_s = math.fsum(k[2] for k in kept)
    totals = [math.fsum(k[1][j] for k in kept) for j in range(len(SHARES))]
    loss = math.fsum(totals)
    matrix = np.asarray([k[1] for k in kept], dtype=np.float64).reshape(len(kept), len(SHARES))
    boot = block_bootstrap(matrix, np.asarray([k[0] for k in kept], dtype=np.float64), reps=reps, seed=seed)
    shares = {
        name: ShareRow(
            total=totals[j],
            of_oracle=totals[j] / t_o if t_o > 0.0 else None,
            of_loss=totals[j] / loss if loss > 0.0 else None,
            interval=None if boot is None else boot.of_oracle[j],
            loss_interval=None if boot is None else boot.of_loss[j],
        )
        for j, name in enumerate(SHARES)
    }
    return KeepDecomposition(len(kept), excluded, t_o, t_s, loss, shares)


# ---- beside them: the oracle's own stage, the null, the stage survival


@dataclass(frozen=True, slots=True)
class OracleRow:
    batches: int
    candidates_c: int
    passes_c: int
    candidates_p: int


def oracle_stage_table(rows: Sequence[Mapping[str, object]]) -> dict[str, OracleRow]:
    """Per place the oracle fell (or "pass"): the signal pairs, and how many of them each arm made a candidate."""
    counts: dict[str, list[int]] = {stage: [0, 0, 0, 0] for stage in ORACLE_STAGES}
    for r in _signal(rows):
        keep = _keep_of(r)
        stage = None if keep is None else keep.get("oracle_stage")
        if not isinstance(stage, str) or stage not in counts:
            raise ValueError(f"{r.get('key')}: unknown oracle stage {stage!r}")
        c, p = _arm(r, "c"), _arm(r, "p")
        cell = counts[stage]
        cell[0] += 1
        cell[1] += _flag(c, CANDIDATE_RULE)
        cell[2] += passed(c)
        cell[3] += _flag(p, CANDIDATE_RULE)
    return {stage: OracleRow(*cell) for stage, cell in counts.items()}


@dataclass(frozen=True, slots=True)
class NullIncrease:
    batches: int
    candidates_c: int  # false candidates at the counted rule
    candidates_p: int
    increase: int  # arm P's minus arm C's
    r1_c: int
    r1_p: int
    passes_c: int
    passes_p: int


def null_increase(rows: Sequence[Mapping[str, object]]) -> NullIncrease:
    """Arm P's false candidates on the neutral null against arm C's (reported, ADR-083 decision 3)."""
    null = _null(rows)
    c = [_arm(r, "c") for r in null]
    p = [_arm(r, "p") for r in null]
    cand_c = sum(_flag(x, CANDIDATE_RULE) for x in c)
    cand_p = sum(_flag(x, CANDIDATE_RULE) for x in p)
    return NullIncrease(
        batches=len(null),
        candidates_c=cand_c,
        candidates_p=cand_p,
        increase=cand_p - cand_c,
        r1_c=sum(_flag(x, "r1") for x in c),
        r1_p=sum(_flag(x, "r1") for x in p),
        passes_c=sum(passed(x) for x in c),
        passes_p=sum(passed(x) for x in p),
    )


def stage_survival(rows: Sequence[Mapping[str, object]], arm: ArmName) -> dict[str, int]:
    """How many of the arm's signal batches reached each funnel stage (`funnel_power.stages`, cumulative)."""
    out = dict.fromkeys(STAGES, 0)
    for r in _signal(rows):
        stages = _arm(r, arm).get("stages")
        if not isinstance(stages, Mapping):
            raise ValueError(f"{r.get('key')}: arm {arm} has no stages")
        reached = cast(Mapping[str, Any], stages)
        for name in STAGES:
            out[name] += reached.get(name) is True
    return out


@dataclass(frozen=True, slots=True)
class E3Result:
    pairs: int
    candidates: dict[str, int]  # per arm, at the counted rule, of the signal pairs
    passes: dict[str, int]
    cost: CostShare
    keep: KeepDecomposition
    t_s_p: tuple[int, float]  # arm P: the pairs with a t_S and their sum (the contrast of the cost share only)
    oracle: dict[str, OracleRow]
    null: NullIncrease
    survival: dict[str, dict[str, int]]


def decomposition(
    rows: Sequence[Mapping[str, object]],
    *,
    settings_digest: str,
    candidates_v1: Fraction | None = CANDIDATES_V1,
    reps: int = BOOTSTRAP_REPS,
    seed: int = BOOTSTRAP_SEED,
) -> E3Result:
    """Everything E3 reports, from the whole registered design only (`report_problems` empty)."""
    if problems := report_problems(rows, settings_digest):
        raise ValueError("the rows cannot be read: " + "; ".join(problems))
    signal = _signal(rows)
    arms = {name: [_arm(r, name) for r in signal] for name in ARM_NAMES}
    candidates = {name: sum(_flag(x, CANDIDATE_RULE) for x in side) for name, side in arms.items()}
    t_p = [v for x in arms["p"] if (v := _finite(x.get("t_s"))) is not None]
    return E3Result(
        pairs=len(signal),
        candidates=candidates,
        passes={name: sum(passed(x) for x in side) for name, side in arms.items()},
        cost=cost_share(cand_p=candidates["p"], cand_c=candidates["c"], cand_v1=candidates_v1),
        keep=keep_decomposition(rows, reps=reps, seed=seed),
        t_s_p=(len(t_p), math.fsum(t_p)),
        oracle=oracle_stage_table(rows),
        null=null_increase(rows),
        survival={name: stage_survival(rows, name) for name in ARM_NAMES},
    )
