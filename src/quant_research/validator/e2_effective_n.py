"""E2 (ADR-083 decision 4 with addendum 1; ADR-085 C2): the effective-N bar M-rho. The registered design and its
judgment (pure, no I/O).

One arm, the rule in force (the funnel under the residual selection at the calibrated costs), on the synthetic
markets of harness v2.1 (cells `<family>@1d|top100|w2`, cross window w1, space v5, raw N). Every batch is read at
two stage-1 bars:
  current  R0: `expected_max_sr(N, 1 / pooled_days)` (what the runner judged: the row's `r0` flag);
  M-rho    `expected_max_sr(N, 1 / pooled_days, rho=rho_bar)` = sqrt(1 - rho_bar) x the R0 bar (Bailey and Lopez de
           Prado's equicorrelated shrink), N the same pooled N.
An M-rho candidate has the reach conditions of R0 / R1 (`funnel_power.rule_candidates`: cause candidate or
below_bar, a positive cross SR, the cell's best) and a pooled SR over the M-rho bar. `rho_bar` (the mean pairwise
correlation of the daily pnl of S3 runs judged on the same confirmation split, `tools/compute_rho_bar.py`) is a
registered constant: `RHO_BAR` was set at registration (2026-12-22, ADR-083 addendum 9) and a registered call does
not start without it. It is in the settings digest, so rows written under one value are never read under another.

Signal: slow_reversion and cross at z 4, 129 markets each = 258 batches (seed 73). Nulls: `neutral` (seed 73) and
`bootstrap` (seed 74), 444 markets x the two rule families = 888 batches each. `tools/measure_e2.py` writes one JSON
line per key; this module names the keys, checks the rows and judges them.

Verdict coverage: the validator judges a batch when its R1 flag is set OR it reached the pooled comparison with a
pooled SR over the M-rho bar at min(rho_bar + 0.1, 0.95). So every batch over the lower bar has a verdict (decision
4), and so has every batch the sensitivity report needs (addendum 1). `report_problems` refuses rows where a
candidate at R0 or at the M-rho bar of rho_bar or of rho_bar +- 0.1 has no verdict.

Judgment (decision 4, all three to adopt):
  (a) each null: M-rho false candidates <= 3 of 888 and their validator passes <= 1;
  (b) over the 258 batches the pass-rate gain (M-rho passes - current passes) >= 0.03 and the exact one-sided
      McNemar p <= 0.05;
  (c) each null: M-rho false candidates <= 3 x the current rule's + 2.
  "예" = (a), (b) and (c); "아니오" = (a) or (c) fails, or the current bar passes more with McNemar p <= 0.05;
  "구분 불가" = otherwise (the convention of `f1b_confirm.judgment`; the two null criteria both close the answer).
Reported beside it, never judged (addendum 1): the same reading at rho_bar - 0.1 and rho_bar + 0.1, clipped to
[0, 0.95].
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal, cast

from quant_research.search.multiplicity import expected_max_sr
from quant_research.validator.funnel_power import E2_SEEDS, mcnemar_p
from quant_research.validator.null_pipeline import wilson

Verdict = Literal["예", "아니오", "구분 불가"]
NullName = Literal["neutral", "bootstrap"]

ADR = "ADR-083 decision 4 (addendum 1)"
REGISTRATION_DOC = "docs/measurements/2026-12-22-e2-registration.md"
STATE_DIR = "e2-effective-n"
ALPHAS: tuple[str, ...] = ("slow_reversion", "cross")
CELL_FAMILY: dict[str, str] = {"slow_reversion": "mean_reversion", "cross": "low_vol"}
Z = 4  # the oracle z of the signal markets (the strengths of the harness setup, `<alpha>:4`)
PAIRS_PER_ALPHA = 129  # 258 batches
NULLS: tuple[NullName, ...] = ("neutral", "bootstrap")
NULL_MARKETS = 444  # x 2 rule families = 888 batches per null
SIGNAL_SEED = E2_SEEDS["signal_neutral"]
NULL_SEED: dict[NullName, int] = {"neutral": E2_SEEDS["signal_neutral"], "bootstrap": E2_SEEDS["bootstrap"]}
TRIAL_SEED = 9
MIN_FREE_MB = 3_000
ARM: dict[str, str] = {"selection_rule": "funnel", "selection_sr": "residual", "cost": "calibrated"}
ARM_KEY = "arm"  # the row field of the one arm's record
# rho-bar: the registered mean pairwise correlation, computed once by `tools/compute_rho_bar.py` from c1 / c2
# (466 S3 runs, 54,092 pairs, none left out; ADR-083 addendum 9) and never recomputed. None would mean "not
# registered": no registered call starts and nothing is judged. Trials pass their own
RHO_BAR: float | None = 0.09191609165990049
RHO_STEP = 0.1  # the sensitivity readings, and the margin of the verdict coverage
RHO_MIN, RHO_MAX = 0.0, 0.95  # the range of rho-bar and of its sensitivity values (addendum 1)
COVER_FLAG = "m_cover"
JUDGED_ON: tuple[str, ...] = ("r1", COVER_FLAG)  # the flags a batch is judged by the validator on
MIN_GAIN = Fraction(3, 100)
MCNEMAR_ALPHA = 0.05
NULL_MAX_CANDIDATES = 3  # of 888, per null
NULL_MAX_PASS = 1
NULL_RATIO, NULL_RATIO_ADD = 3, 2  # (c): M-rho false candidates <= 3 x the current rule's + 2
REACH_CAUSES: tuple[str, ...] = ("candidate", "below_bar")
VALIDATOR_RULE = "cd87ba40a31843a377ddbf6f5e52a1e9328f82e0b83b42b24b04071bdecfce09"


def signal_key(alpha: str, k: int) -> str:
    return f"signal|{alpha}|{k}"


def null_key(kind: str, family: str, k: int) -> str:
    return f"null|{kind}|{family}|{k}"


def registered_keys() -> frozenset[str]:
    """Every key the registered design names: 258 signal batches and 2 x 888 null batches."""
    keys = {signal_key(a, k) for a in ALPHAS for k in range(PAIRS_PER_ALPHA)}
    keys |= {null_key(n, f, k) for n in NULLS for f in CELL_FAMILY.values() for k in range(NULL_MARKETS)}
    return frozenset(keys)


def settings_e2(rho_bar: float | None = RHO_BAR) -> dict[str, object]:
    """What E2 is run and judged by, hashed by `digest_e2` (changing one needs a new registration)."""
    return {
        "adr": ADR,
        "arm": dict(ARM),
        "rho_bar": rho_bar,
        "bars": {
            "current": "R0: expected_max_sr(N, 1 / pooled_days), the runner's cause",
            "m_rho": "expected_max_sr(N, 1 / pooled_days, rho=rho_bar), the same pooled N",
            "candidate": "cause candidate or below_bar, cross_sr > 0, the cell's best, pooled_sr > the bar",
            "rho_range": [RHO_MIN, RHO_MAX],
        },
        "rho_definition": {
            "what": "mean pairwise correlation of the daily pnl of the S3 runs judged on the same confirmation split",
            "source": "c1 and c2 (research.db opened mode=ro); no c3 trial",
            "min_overlap_days": 60,
            "negative_mean": "clipped to 0",
        },
        "judged_on": list(JUDGED_ON),
        "coverage": {"flag": COVER_FLAG, "rho": "min(rho_bar + step, max)", "step": RHO_STEP, "max": RHO_MAX},
        "sensitivity": {"rhos": "rho_bar - step, rho_bar + step, clipped to the range", "judged": False},
        "signal": {"alphas": list(ALPHAS), "cell_family": CELL_FAMILY, "z": Z, "pairs_per_alpha": PAIRS_PER_ALPHA},
        "nulls": {"kinds": list(NULLS), "markets": NULL_MARKETS, "families": sorted(CELL_FAMILY.values())},
        "seeds": {"signal": SIGNAL_SEED, **{f"null_{k}": v for k, v in NULL_SEED.items()}, "trial": TRIAL_SEED},
        "judgment": {
            "min_gain": f"{MIN_GAIN.numerator}/{MIN_GAIN.denominator}",
            "mcnemar_alpha": MCNEMAR_ALPHA,
            "null_max_candidates": NULL_MAX_CANDIDATES,
            "null_max_pass": NULL_MAX_PASS,
            "null_ratio": [NULL_RATIO, NULL_RATIO_ADD],
            "null_rule": "each null separately (ADR-071 decision 4: the worse decides)",
            "no": "(a) or (c) fails, or the current bar passes more with McNemar p <= alpha",
        },
        "harness": {"version": "v2.1", "source": "neutral", "cost": "cost-cal-v1:ecb38effb8f1"},
        "validator_rule": VALIDATOR_RULE,
        "min_free_mb": MIN_FREE_MB,
    }


def digest_e2(rho_bar: float | None = RHO_BAR) -> str:
    body = json.dumps(settings_e2(rho_bar), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# ---- rho-bar and the bars


def rho_problem(rho_bar: float) -> str | None:
    """Why a value cannot be rho-bar: outside [0, 0.95] (the range addendum 1 clips to; the bar needs rho < 1)."""
    if not (math.isfinite(rho_bar) and RHO_MIN <= rho_bar <= RHO_MAX):
        return f"rho-bar must be in [{RHO_MIN:g}, {RHO_MAX:g}], got {rho_bar!r}"
    return None


def registration_problems(rho_bar: float | None = RHO_BAR) -> list[str]:
    """What of the design itself is still open (beside the registration document's sha256): a registered call
    does not start, and nothing is judged, while this is not empty."""
    if rho_bar is None:
        return ["rho-bar (RHO_BAR) is not set: its value is decided at registration"]
    problem = rho_problem(rho_bar)
    return [] if problem is None else [problem]


def _clip(rho: float) -> float:
    return min(max(round(rho, 10), RHO_MIN), RHO_MAX)


def sensitivity_rhos(rho_bar: float) -> tuple[float, float]:
    """(rho_bar - 0.1, rho_bar + 0.1), each clipped to [0, 0.95] (addendum 1: reported, never judged)."""
    return _clip(rho_bar - RHO_STEP), _clip(rho_bar + RHO_STEP)


def cover_rho(rho_bar: float) -> float:
    """The rho of the verdict-coverage bar: min(rho_bar + 0.1, 0.95), the lowest bar anything is read at."""
    return _clip(rho_bar + RHO_STEP)


def m_rho_bar(n: int, pooled_days: int, rho: float) -> float:
    """The M-rho bar: the best-of-N null SR over `pooled_days` joined confirmation days, shrunk for equicorrelated
    trials. rho 0 is the runner's R0 bar (`campaign_runner.pooled_bar`)."""
    return expected_max_sr(n, 1.0 / max(pooled_days, 1), rho=rho)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(float(value)):
        return None
    return float(value)


def reached(arm: Mapping[str, object]) -> bool:
    """The batch reached the pooled comparison, as R0 / R1 read it (`funnel_power.rule_candidates`): its cause is
    candidate or below_bar, its cross SR is positive and it is its cell group's best."""
    cross = _number(arm.get("cross_sr"))
    return arm.get("cause") in REACH_CAUSES and cross is not None and cross > 0 and arm.get("not_cell_best") is not True


def m_rho_candidate(arm: Mapping[str, object], rho: float) -> bool:
    """A stage-1 candidate at the M-rho bar of `rho`: reached, and its pooled SR is over the bar."""
    pooled, days, n = _number(arm.get("pooled_sr")), _number(arm.get("pooled_days")), _number(arm.get("pooled_n"))
    if not reached(arm) or pooled is None or days is None or n is None:
        return False
    return pooled > m_rho_bar(int(n), int(days), rho)


def covered(arm: Mapping[str, object], rho_bar: float) -> bool:
    """Whether the validator judges the batch: its R1 flag is set, or it is an M-rho candidate at the coverage
    rho (so also at rho_bar and at every sensitivity value: a larger rho is a lower bar)."""
    return arm.get("r1") is True or m_rho_candidate(arm, cover_rho(rho_bar))


def arm_flags(arm: Mapping[str, object], rho_bar: float) -> dict[str, bool]:
    """The flags the tool writes beside the runner's: reached, the M-rho candidate at rho_bar, the coverage."""
    return {
        "reached": reached(arm),
        "m_rho": m_rho_candidate(arm, rho_bar),
        COVER_FLAG: m_rho_candidate(arm, cover_rho(rho_bar)),
    }


# ---- rows


def _arm_of(row: Mapping[str, object]) -> Mapping[str, object]:
    value = row.get(ARM_KEY)
    if not isinstance(value, Mapping):
        raise ValueError(f"{row.get('key')}: the arm is missing")
    return cast(Mapping[str, object], value)


def _verdict_passed(arm: Mapping[str, object]) -> bool:
    verdict = arm.get("verdict")
    return isinstance(verdict, Mapping) and cast(Mapping[str, object], verdict).get("passed") is True


def passed_current(arm: Mapping[str, object]) -> bool:
    """A validator pass under the current bar: an R0 candidate whose C4 verdict passed."""
    return arm.get("r0") is True and _verdict_passed(arm)


def passed_m_rho(arm: Mapping[str, object], rho: float) -> bool:
    """A validator pass under the M-rho bar of `rho`: a candidate at that bar whose C4 verdict passed."""
    return m_rho_candidate(arm, rho) and _verdict_passed(arm)


def report_problems(rows: Sequence[Mapping[str, object]], settings_digest: str, rho_bar: float | None) -> list[str]:
    """Why these rows cannot be judged as E2: no (or an impossible) rho-bar, trial rows, duplicated / missing /
    unexpected keys, mixed provenance, another settings digest than `settings_digest` (the registered one, rho-bar
    in it), a missing arm, a stored M-rho flag that is not the rule's, a candidate (R0, or M-rho at rho_bar or at
    a sensitivity value) without a verdict. Empty = the registered design is whole (decided from the key set,
    never from a row count)."""
    if problems := registration_problems(rho_bar):
        return problems
    rho = cast(float, rho_bar)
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
    rhos = (rho, *sensitivity_rhos(rho))
    armless: list[str] = []
    stale: list[str] = []
    unjudged: list[str] = []
    for r in rows:
        arm = r.get(ARM_KEY)
        if not isinstance(arm, Mapping):
            armless.append(str(r.get("key")))
            continue
        side = cast(Mapping[str, object], arm)
        if side.get("m_rho") is not m_rho_candidate(side, rho):
            stale.append(str(r.get("key")))
        candidate = side.get("r0") is True or any(m_rho_candidate(side, x) for x in rhos)
        if candidate and not isinstance(side.get("verdict"), Mapping):
            unjudged.append(str(r.get("key")))  # neither a pass nor a fail: it was never judged
    if armless:
        out.append(f"{len(armless)} rows: the arm is missing, e.g. {armless[0]}")
    if stale:
        out.append(f"{len(stale)} rows: the stored M-rho flag is not the rule's at rho-bar {rho:g}, e.g. {stale[0]}")
    if unjudged:
        out.append(f"{len(unjudged)} candidates have no verdict, e.g. {unjudged[0]}")
    return out


# ---- the judgment


@dataclass(frozen=True, slots=True)
class NullCount:
    batches: int
    current: int  # false candidates at the current bar (R0)
    m_rho: int  # false candidates at the M-rho bar: what (a) and (c) count
    r1: int  # reported beside them
    passes_current: int
    passes_m_rho: int
    wilson_upper: float  # of m_rho / batches
    limit_c: int  # 3 x current + 2
    gate_a: bool
    gate_c: bool


@dataclass(frozen=True, slots=True)
class RhoResult:
    """The whole reading at one rho: rho_bar's is the judgment, the others are the sensitivity report."""

    rho: float
    factor: float  # sqrt(1 - rho): the M-rho bar over the R0 bar
    bar: float | None  # the M-rho bar itself when every batch that names them has the same N and days
    pairs: int
    candidates_current: int
    candidates_m_rho: int
    pass_current: int
    pass_m_rho: int
    gained: int  # batches passing under M-rho only
    lost: int  # batches passing under the current bar only
    gain: float
    p_gain: float  # exact one-sided McNemar: M-rho passes more
    p_loss: float  # the current bar passes more
    gate_a: bool
    gate_b: bool
    gate_c: bool
    nulls: dict[str, NullCount]
    verdict: Verdict


@dataclass(frozen=True, slots=True)
class Judgment:
    verdict: Verdict  # of `main` alone (decision 4: one fixed rho-bar judges)
    rho_bar: float
    main: RhoResult
    sensitivity: tuple[RhoResult, RhoResult]  # at rho_bar - 0.1 and rho_bar + 0.1 (clipped): reported, never judged


def _null_count(arms: Sequence[Mapping[str, object]], rho: float) -> NullCount:
    current = sum(a.get("r0") is True for a in arms)
    m_rho = sum(m_rho_candidate(a, rho) for a in arms)
    passes = sum(passed_m_rho(a, rho) for a in arms)
    limit = NULL_RATIO * current + NULL_RATIO_ADD
    return NullCount(
        batches=len(arms),
        current=current,
        m_rho=m_rho,
        r1=sum(a.get("r1") is True for a in arms),
        passes_current=sum(passed_current(a) for a in arms),
        passes_m_rho=passes,
        wilson_upper=wilson(m_rho / len(arms), len(arms))[1] if arms else math.nan,
        limit_c=limit,
        gate_a=m_rho <= NULL_MAX_CANDIDATES and passes <= NULL_MAX_PASS,
        gate_c=m_rho <= limit,
    )


def _reading(rows: Sequence[Mapping[str, object]], rho: float) -> RhoResult:
    signal = [_arm_of(r) for r in rows if str(r.get("key", "")).startswith("signal|")]
    if len(signal) < 2:
        raise ValueError(f"a judgment needs signal pairs, got {len(signal)}")
    cur = [passed_current(a) for a in signal]
    new = [passed_m_rho(a, rho) for a in signal]
    gained = sum(y and not x for x, y in zip(cur, new, strict=True))
    lost = sum(x and not y for x, y in zip(cur, new, strict=True))
    p_gain, p_loss = mcnemar_p(gained, lost), mcnemar_p(lost, gained)
    nulls = {
        kind: _null_count([_arm_of(r) for r in rows if str(r.get("key", "")).startswith(f"null|{kind}|")], rho)
        for kind in NULLS
    }
    gate_a = all(n.gate_a for n in nulls.values() if n.batches)
    gate_c = all(n.gate_c for n in nulls.values() if n.batches)
    gate_b = Fraction(sum(new) - sum(cur), len(signal)) >= MIN_GAIN and p_gain <= MCNEMAR_ALPHA
    verdict: Verdict
    if gate_a and gate_b and gate_c:
        verdict = "예"
    elif not gate_a or not gate_c or (sum(cur) > sum(new) and p_loss <= MCNEMAR_ALPHA):
        verdict = "아니오"
    else:
        verdict = "구분 불가"
    shapes = {
        (int(n), int(d))
        for a in (_arm_of(r) for r in rows)
        if (n := _number(a.get("pooled_n"))) is not None and (d := _number(a.get("pooled_days"))) is not None
    }
    return RhoResult(
        rho=rho,
        factor=math.sqrt(1.0 - rho),
        bar=m_rho_bar(*next(iter(shapes)), rho) if len(shapes) == 1 else None,
        pairs=len(signal),
        candidates_current=sum(a.get("r0") is True for a in signal),
        candidates_m_rho=sum(m_rho_candidate(a, rho) for a in signal),
        pass_current=sum(cur),
        pass_m_rho=sum(new),
        gained=gained,
        lost=lost,
        gain=(sum(new) - sum(cur)) / len(signal),
        p_gain=p_gain,
        p_loss=p_loss,
        gate_a=gate_a,
        gate_b=gate_b,
        gate_c=gate_c,
        nulls=dict(nulls),
        verdict=verdict,
    )


def judgment(
    rows: Sequence[Mapping[str, object]], *, rho_bar: float | None, settings_digest: str, check: bool = True
) -> Judgment:
    """The registered judgment at `rho_bar`, with the sensitivity readings beside it. `check` refuses rows that
    are not the whole registered design (False: tests and partial views only; a report never passes False)."""
    if problems := registration_problems(rho_bar):
        raise ValueError("no judgment: " + "; ".join(problems))
    rho = cast(float, rho_bar)
    if check and (problems := report_problems(rows, settings_digest, rho)):
        raise ValueError("the rows cannot be judged: " + "; ".join(problems))
    main = _reading(rows, rho)
    lower, upper = sensitivity_rhos(rho)
    return Judgment(main.verdict, rho, main, (_reading(rows, lower), _reading(rows, upper)))
