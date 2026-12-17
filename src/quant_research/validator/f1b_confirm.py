"""ADR-079 decision 5: the F1b confirmation measurement's registered design and its judgment (pure, no I/O).

Arm A = the funnel (`selection_rule "funnel"`), arm B = F1b (`"f1b"`), both under the stage-1 rule R1, paired on the
same synthetic markets. Signal: slow_reversion (cell family mean_reversion) and cross (low_vol), z 4, 129 markets
each = 258 pairs, seed 69. Nulls: `neutral` (seed 69) and `bootstrap` (seed 70), 444 markets x the two rule families
= 888 batches each; judged on arm B (arm A is recorded beside it). The tool `tools/measure_f1b_confirm.py` writes
one JSON line per key; this module names the keys, checks that the rows are whole and judges them.

Judgment (registration document `docs/measurements/2026-12-09-f1b-confirm-registration.md`):
  (a) each null: arm B's false R1 candidates <= 3 of 888 and its validator passes <= 1;
  (b) the pass-rate gain (B - A) over the 258 pairs >= 0.05 and the exact one-sided McNemar p <= 0.05.
  "예" = (a) and (b); "아니오" = (a) fails, or arm A passes more with McNemar p <= 0.05; "구분 불가" = otherwise.
Reported beside it (not judged): the 95 % t interval of the paired true-SR ratio difference, R0 / R1 counts, the
nulls' Wilson upper bounds.

The same paired design is run again as other experiments (`Experiment`; powerplan P2). `F1B` is the finished
measurement above: its settings (`settings_f1b`, digest bde76410...) and its judgment do not move. `E1` (ADR-083
decision 5, addenda 1 and 2; registration `docs/measurements/2026-12-18-e1-registration.md`) differs in the stage-1
rule the judgment reads (R0), the seeds (71 / 71 / 72) and one more criterion:
  (c) the Wilson 95 % interval of arm A's R0 passes / 258 overlaps that of 4 / 258 (the post-hoc R0 count of the
      F1b measurement, a reproduction check); no overlap = "판정 보류", whatever (a) and (b) say.
The run itself is the same for every experiment: only R1 candidates are judged by the validator, and an R0 candidate
is an R1 candidate (`report_problems` refuses a candidate at the experiment's rule that has no verdict).
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from quant_research.validator.funnel_power import E1_SEEDS, F1B_SEEDS, mcnemar_p
from quant_research.validator.null_pipeline import wilson

Verdict = Literal["예", "아니오", "구분 불가", "판정 보류"]  # "판정 보류": only an experiment with (c), E1
NullName = Literal["neutral", "bootstrap"]
Rule = Literal["r1", "r0"]  # the stage-1 rule a judgment reads its candidates and passes at
ExperimentId = Literal["f1b", "e1"]

REGISTRATION_DOC = "docs/measurements/2026-12-09-f1b-confirm-registration.md"
ALPHAS: tuple[str, ...] = ("slow_reversion", "cross")
CELL_FAMILY: dict[str, str] = {"slow_reversion": "mean_reversion", "cross": "low_vol"}
Z = 4  # the oracle z of the signal markets (the strengths of the harness setup, `<alpha>:4`)
PAIRS_PER_ALPHA = 129  # 258 pairs
NULLS: tuple[NullName, ...] = ("neutral", "bootstrap")
NULL_MARKETS = 444  # x 2 rule families = 888 batches per null
NULL_SEED: dict[NullName, int] = {"neutral": F1B_SEEDS["signal_neutral"], "bootstrap": F1B_SEEDS["bootstrap"]}
SIGNAL_SEED = F1B_SEEDS["signal_neutral"]
RULER_MARKETS = 7  # per alpha, 700 days each: the true SR of a chosen spec
MIN_GAIN = 0.05
MCNEMAR_ALPHA = 0.05
NULL_MAX_R1 = 3  # of 888
NULL_MAX_PASS = 1
STAGE1_RULE = "r1"
MIN_FREE_MB = 3_000
TRIAL_SEED = 9


@dataclass(frozen=True, slots=True)
class Seeds:
    signal: int
    neutral: int
    bootstrap: int

    def null(self, kind: NullName) -> int:
        return self.neutral if kind == "neutral" else self.bootstrap


@dataclass(frozen=True, slots=True)
class Experiment:
    """One registered run of the paired design: what differs between the F1b measurement and its repetitions."""

    id: ExperimentId
    adr: str
    registration_doc: str
    seeds: Seeds
    rule: Rule
    null_max: int  # arm B's false candidates at `rule`, of 888, per null
    null_max_pass: int
    state_dir: str  # the folder under <data root>/run
    reproduction: tuple[int, int] | None  # (c): arm A's passes are compared with these (passes, pairs); None = no (c)

    def state_name(self, *, trial: bool) -> str:
        return self.state_dir + ("-trial" if trial else "")


F1B = Experiment(
    id="f1b",
    adr="ADR-079",
    registration_doc=REGISTRATION_DOC,
    seeds=Seeds(SIGNAL_SEED, NULL_SEED["neutral"], NULL_SEED["bootstrap"]),
    rule="r1",
    null_max=NULL_MAX_R1,
    null_max_pass=NULL_MAX_PASS,
    state_dir="f1b-confirm",
    reproduction=None,
)
# ADR-083 decision 5 with addendum 1: the same design judged at R0, on seeds of its own; (c) compares arm A with the
# F1b measurement's R0 count 4 / 258, a number counted AFTER that measurement (post-hoc, disclosed at registration)
E1 = Experiment(
    id="e1",
    adr="ADR-083",
    registration_doc="docs/measurements/2026-12-18-e1-registration.md",
    seeds=Seeds(E1_SEEDS["signal_neutral"], E1_SEEDS["signal_neutral"], E1_SEEDS["bootstrap"]),
    rule="r0",
    null_max=3,
    null_max_pass=1,
    state_dir="e1-f1b-r0",
    reproduction=(4, 2 * PAIRS_PER_ALPHA),
)
EXPERIMENTS: dict[str, Experiment] = {F1B.id: F1B, E1.id: E1}


def signal_key(alpha: str, k: int) -> str:
    return f"signal|{alpha}|{k}"


def null_key(kind: str, family: str, k: int) -> str:
    return f"null|{kind}|{family}|{k}"


def registered_keys() -> frozenset[str]:
    """Every key the registered design names: 258 signal pairs and 2 x 888 null batches."""
    keys = {signal_key(a, k) for a in ALPHAS for k in range(PAIRS_PER_ALPHA)}
    keys |= {null_key(n, f, k) for n in NULLS for f in CELL_FAMILY.values() for k in range(NULL_MARKETS)}
    return frozenset(keys)


def settings_f1b() -> dict[str, object]:
    """The numbers the measurement is judged by, hashed by `digest_f1b` (changing one needs a new registration)."""
    return {
        "adr": "ADR-079",
        "arms": {"a": "funnel", "b": "f1b"},
        "stage1_rule": STAGE1_RULE,
        "selection": {
            "top": 5,
            "dilution_limit": 0.5,
            "combiner": "equal",
            "reference_sizing": "portfolio_vol_target:40",
        },
        "signal": {"alphas": list(ALPHAS), "cell_family": CELL_FAMILY, "z": Z, "pairs_per_alpha": PAIRS_PER_ALPHA},
        "nulls": {"kinds": list(NULLS), "markets": NULL_MARKETS, "families": sorted(CELL_FAMILY.values())},
        "seeds": {"signal": SIGNAL_SEED, **{f"null_{k}": v for k, v in NULL_SEED.items()}, "trial": TRIAL_SEED},
        "ruler_markets": RULER_MARKETS,
        "judgment": {
            "min_gain": MIN_GAIN,
            "mcnemar_alpha": MCNEMAR_ALPHA,
            "null_max_r1": NULL_MAX_R1,
            "null_max_pass": NULL_MAX_PASS,
            "null_rule": "each null separately (ADR-071 decision 4: the worse decides)",
        },
        "harness": {"version": "v2.1", "source": "neutral", "cost": "cost-cal-v1:ecb38effb8f1"},
        "validator_rule": "cd87ba40a31843a377ddbf6f5e52a1e9328f82e0b83b42b24b04071bdecfce09",
        "min_free_mb": MIN_FREE_MB,
    }


def digest_f1b() -> str:
    body = json.dumps(settings_f1b(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def settings(exp: Experiment) -> dict[str, object]:
    """The numbers `exp` is judged by. F1b's are `settings_f1b()` itself (its registered digest must not move);
    another experiment's are those with its own ADR, rule, seeds, null gate and reproduction check."""
    if exp == F1B:
        return settings_f1b()
    out = settings_f1b()
    out["adr"] = exp.adr
    out["stage1_rule"] = exp.rule
    out["seeds"] = {
        "signal": exp.seeds.signal,
        "null_neutral": exp.seeds.neutral,
        "null_bootstrap": exp.seeds.bootstrap,
        "trial": TRIAL_SEED,
    }
    out["judgment"] = {
        "min_gain": MIN_GAIN,
        "mcnemar_alpha": MCNEMAR_ALPHA,
        f"null_max_{exp.rule}": exp.null_max,
        "null_max_pass": exp.null_max_pass,
        "null_rule": "each null separately (ADR-071 decision 4: the worse decides)",
    }
    if exp.reproduction is not None:
        out["reproduction"] = {
            "arm_a_passes": exp.reproduction[0],
            "pairs": exp.reproduction[1],
            "interval": "wilson95",
            "note": "post-hoc number: arm A's R0 passes counted after the F1b confirmation measurement "
            "(ADR-079 addendum 2, ADR-083 addendum 1); a reproduction check, not a criterion of adoption",
        }
    return out


def digest(exp: Experiment) -> str:
    body = json.dumps(settings(exp), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# ---- small statistics (stdlib)


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction of the regularised incomplete beta (Lentz)."""
    tiny, qab, qap, qam = 1e-300, a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c if abs(1.0 + aa / c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c if abs(1.0 + aa / c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def t_cdf(t: float, df: int) -> float:
    """Student t distribution function."""
    if df < 1:
        raise ValueError(f"df must be >= 1, got {df}")
    tail = 0.5 * _betainc(df / 2.0, 0.5, df / (df + t * t))
    return 1.0 - tail if t >= 0 else tail


def t_quantile(p: float, df: int) -> float:
    if not 0.0 < p < 1.0:
        raise ValueError(f"p must be in (0, 1), got {p}")
    lo, hi = -1e3, 1e3
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


@dataclass(frozen=True, slots=True)
class Interval:
    n: int
    mean: float
    lo: float
    hi: float


def t_interval(values: Sequence[float], level: float = 0.95) -> Interval:
    """Two-sided t interval of the mean (n >= 2)."""
    n = len(values)
    if n < 2:
        raise ValueError(f"a t interval needs at least 2 values, got {n}")
    mean = math.fsum(values) / n
    sd = math.sqrt(math.fsum((v - mean) ** 2 for v in values) / (n - 1))
    half = t_quantile(0.5 + level / 2.0, n - 1) * sd / math.sqrt(n)
    return Interval(n, mean, mean - half, mean + half)


# ---- rows


def _arm(row: Mapping[str, object], arm: str) -> Mapping[str, object]:
    value = row.get(arm)
    if not isinstance(value, Mapping):
        raise ValueError(f"{row.get('key')}: arm {arm} is missing")
    return cast(Mapping[str, object], value)


def _flag(arm: Mapping[str, object], name: str) -> bool:
    return arm.get(name) is True


def passed(arm: Mapping[str, object], rule: Rule = "r1") -> bool:
    """A validator pass at `rule`: a candidate at that rule whose real C4 verdict passed (only R1 candidates are
    judged; an R0 candidate is one of them)."""
    verdict = arm.get("verdict")
    return (
        _flag(arm, rule) and isinstance(verdict, Mapping) and cast(Mapping[str, object], verdict).get("passed") is True
    )


def report_problems(rows: Sequence[Mapping[str, object]], exp: Experiment = F1B) -> list[str]:
    """Why these rows cannot be judged as `exp`: trial rows, duplicated / missing / unexpected keys, mixed
    provenance, another experiment's settings digest, a candidate at the experiment's rule without a verdict.
    Empty = the registered design is whole (decided from the key set, never from a row count)."""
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
    for field in ("code_sha", "settings_digest", "registration_sha256"):
        seen = {str(r.get(field)) for r in rows}
        if len(seen) > 1:
            out.append(f"rows carry {len(seen)} different {field} values")
    if rows and {str(r.get("settings_digest")) for r in rows} != {digest(exp)}:
        out.append("rows were not written under the registered settings digest")
    unjudged: list[str] = []
    for r in rows:  # such an arm is neither a pass nor a fail: it was never judged
        for name in ("a", "b"):
            arm = r.get(name)
            if isinstance(arm, Mapping):
                side = cast(Mapping[str, object], arm)
                if _flag(side, exp.rule) and not isinstance(side.get("verdict"), Mapping):
                    unjudged.append(f"{r.get('key')} arm {name}")
    if unjudged:
        out.append(f"{len(unjudged)} {exp.rule.upper()} candidates have no verdict, e.g. {unjudged[0]}")
    return out


@dataclass(frozen=True, slots=True)
class NullResult:
    batches: int
    r1: int  # arm B's R1 candidates (F1b: the judged count; otherwise reported beside `candidates`)
    passes: int  # arm B's passes at the experiment's rule
    wilson_upper: float  # of candidates / batches
    a_r1: int
    a_passes: int
    holds: bool
    rule: Rule = "r1"
    candidates: int = 0  # arm B's false candidates at `rule`: what the gate counts
    a_candidates: int = 0


@dataclass(frozen=True, slots=True)
class Share:
    passes: int
    n: int

    @property
    def rate(self) -> float | None:
        return self.passes / self.n if self.n else None


@dataclass(frozen=True, slots=True)
class Reproduction:
    """(c): arm A's passes against the reference count, both as Wilson 95 % intervals."""

    passes: int
    pairs: int
    lo: float
    hi: float
    reference_passes: int
    reference_pairs: int
    reference_lo: float
    reference_hi: float
    overlap: bool


@dataclass(frozen=True, slots=True)
class Judgment:
    verdict: Verdict
    pairs: int
    pass_a: int
    pass_b: int
    both: int
    b_only: int
    a_only: int
    gain: float
    p_b_more: float
    p_a_more: float
    gate_a: bool
    gate_b: bool
    nulls: dict[str, NullResult]
    ratio_diff: Interval | None  # None when fewer than two pairs have both true SRs
    ratio_excluded: int  # pairs left out of `ratio_diff`: a true or oracle SR undefined (no S3 spec, no variance)
    r0: dict[str, int]
    r1: dict[str, int]
    rule: Rule = "r1"  # the stage-1 rule the passes, the gain and the null gate were counted at
    gate_c: bool | None = None  # None: the experiment has no reproduction check
    reproduction: Reproduction | None = None
    # reported, not judged (ADR-083 addendum 2 reads them after E3): arm B's passes among the pairs where ONLY arm B
    # is a candidate at `rule`, and arm A's passes among arm A's candidates
    share_b_only: Share = Share(0, 0)
    share_a: Share = Share(0, 0)


def null_result(rows: Sequence[Mapping[str, object]], exp: Experiment = F1B) -> NullResult:
    b = [_arm(r, "b") for r in rows]
    a = [_arm(r, "a") for r in rows]
    candidates = sum(_flag(x, exp.rule) for x in b)
    passes = sum(passed(x, exp.rule) for x in b)
    return NullResult(
        batches=len(rows),
        r1=sum(_flag(x, "r1") for x in b),
        passes=passes,
        wilson_upper=wilson(candidates / len(rows), len(rows))[1] if rows else math.nan,
        a_r1=sum(_flag(x, "r1") for x in a),
        a_passes=sum(passed(x, exp.rule) for x in a),
        holds=candidates <= exp.null_max and passes <= exp.null_max_pass,
        rule=exp.rule,
        candidates=candidates,
        a_candidates=sum(_flag(x, exp.rule) for x in a),
    )


def reproduction_check(passes: int, pairs: int, reference: tuple[int, int]) -> Reproduction:
    """(c): do the Wilson 95 % intervals of passes / pairs and of the reference count overlap?"""
    lo, hi = wilson(passes / pairs, pairs)
    ref_lo, ref_hi = wilson(reference[0] / reference[1], reference[1])
    return Reproduction(
        passes, pairs, lo, hi, reference[0], reference[1], ref_lo, ref_hi, lo <= ref_hi and ref_lo <= hi
    )


def judgment(rows: Sequence[Mapping[str, object]], exp: Experiment = F1B, *, check: bool = True) -> Judgment:
    """The registered judgment of `exp`. `check` refuses rows that are not the whole registered design (False: tests
    and partial views only; a report never passes False)."""
    if check and (problems := report_problems(rows, exp)):
        raise ValueError("the rows cannot be judged: " + "; ".join(problems))
    signal = [r for r in rows if str(r.get("key", "")).startswith("signal|")]
    if len(signal) < 2:
        raise ValueError(f"a judgment needs signal pairs, got {len(signal)}")
    a = [_arm(r, "a") for r in signal]
    b = [_arm(r, "b") for r in signal]
    pa = [passed(x, exp.rule) for x in a]
    pb = [passed(x, exp.rule) for x in b]
    both = sum(x and y for x, y in zip(pa, pb, strict=True))
    b_only = sum(y and not x for x, y in zip(pa, pb, strict=True))
    a_only = sum(x and not y for x, y in zip(pa, pb, strict=True))
    gain = (sum(pb) - sum(pa)) / len(signal)
    p_b, p_a = mcnemar_p(b_only, a_only), mcnemar_p(a_only, b_only)
    nulls = {
        kind: null_result([r for r in rows if str(r.get("key", "")).startswith(f"null|{kind}|")], exp) for kind in NULLS
    }
    gate_a = all(n.holds for n in nulls.values() if n.batches)
    gate_b = gain >= MIN_GAIN and p_b <= MCNEMAR_ALPHA
    reproduction = None if exp.reproduction is None else reproduction_check(sum(pa), len(signal), exp.reproduction)
    verdict: Verdict
    if reproduction is not None and not reproduction.overlap:
        verdict = "판정 보류"  # (c): not judged, the cause is looked into (ADR-083 decision 5, addendum 1)
    elif gate_a and gate_b:
        verdict = "예"
    elif not gate_a or (sum(pa) > sum(pb) and p_a <= MCNEMAR_ALPHA):
        verdict = "아니오"
    else:
        verdict = "구분 불가"
    cand_a = [_flag(x, exp.rule) for x in a]
    cand_b = [_flag(x, exp.rule) for x in b]
    diffs: list[float] = []
    for r in signal:  # registration §4: a pair without both true SRs is left out of the interval and counted
        ta, tb, oracle = _finite(r, "true_a"), _finite(r, "true_b"), _finite(r, "oracle_true_sr")
        if ta is not None and tb is not None and oracle is not None and oracle != 0.0:
            diffs.append((tb - ta) / oracle)
    return Judgment(
        verdict=verdict,
        pairs=len(signal),
        pass_a=sum(pa),
        pass_b=sum(pb),
        both=both,
        b_only=b_only,
        a_only=a_only,
        gain=gain,
        p_b_more=p_b,
        p_a_more=p_a,
        gate_a=gate_a,
        gate_b=gate_b,
        nulls=dict(nulls),
        ratio_diff=t_interval(diffs) if len(diffs) >= 2 else None,
        ratio_excluded=len(signal) - len(diffs),
        r0={"a": sum(_flag(x, "r0") for x in a), "b": sum(_flag(x, "r0") for x in b)},
        r1={"a": sum(_flag(x, "r1") for x in a), "b": sum(_flag(x, "r1") for x in b)},
        rule=exp.rule,
        gate_c=None if reproduction is None else reproduction.overlap,
        reproduction=reproduction,
        share_b_only=Share(
            sum(y for y, ca, cb in zip(pb, cand_a, cand_b, strict=True) if cb and not ca),
            sum(cb and not ca for ca, cb in zip(cand_a, cand_b, strict=True)),
        ),
        share_a=Share(sum(pa), sum(cand_a)),
    )


def _finite(row: Mapping[str, object], name: str) -> float | None:
    v = row.get(name)
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(float(v)):
        return None
    return float(v)
