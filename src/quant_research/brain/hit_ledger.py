"""Hypothesis hit-rate ledger (thinking, design v3.1 section 9 and section 18). Pure.

A hypothesis "hits" when the test registered for it reaches the stage registered as its hit stage (for example a
candidate, or the validator) WITHOUT any of its falsifiers being observed. The hit rate of a group of hypotheses
(by origin: human / llm / literature) is compared with the base rate of the same stage for random search
(Random / TPE cells in the same budget) by an exact one-sided binomial test. Thresholds are arguments.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from quant_research.brain.hypotheses import Hypothesis, HypothesisError, validate


@dataclass(frozen=True, slots=True)
class Attempt:
    hypothesis_id: str
    origin: str
    reached_hit_stage: bool
    falsifier_seen: bool
    trials: int  # trials this test spent (all counted in N)
    mechanism_seen: str = ""  # mechanism record of the observation (set by `record`)

    @property
    def hit(self) -> bool:
        return self.reached_hit_stage and not self.falsifier_seen


@dataclass(frozen=True, slots=True)
class HitRate:
    origin: str
    attempts: int
    hits: int
    rate: float | None
    base_rate: float
    p_value: float | None  # P(X >= hits | n, base_rate)
    trials: int


def binom_sf(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p), exact."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    total = 0.0
    for i in range(k, n + 1):
        total += math.comb(n, i) * (p**i) * ((1.0 - p) ** (n - i))
    return min(1.0, total)


def hit_rates(attempts: Sequence[Attempt], *, base_rate: float, min_attempts: int) -> list[HitRate]:
    """Per origin. `base_rate` is the random-search rate of the same stage (measured, not assumed); groups with fewer
    than `min_attempts` attempts get rate and p-value None (not enough to judge)."""
    if not 0.0 <= base_rate <= 1.0:
        raise ValueError("base_rate must be in [0, 1]")
    out: list[HitRate] = []
    for origin in sorted({a.origin for a in attempts}):
        g = [a for a in attempts if a.origin == origin]
        n, k = len(g), sum(1 for a in g if a.hit)
        enough = n >= min_attempts
        out.append(
            HitRate(
                origin=origin,
                attempts=n,
                hits=k,
                rate=k / n if enough else None,
                base_rate=base_rate,
                p_value=binom_sf(k, n, base_rate) if enough else None,
                trials=sum(a.trials for a in g),
            )
        )
    return out


def falsified(attempts: Sequence[Attempt], *, min_attempts: int, max_hits: int) -> list[str]:
    """Hypotheses to retire: at least `min_attempts` attempts, at most `max_hits` hits, and a falsifier seen."""
    ids = sorted({a.hypothesis_id for a in attempts})
    out: list[str] = []
    for i in ids:
        g = [a for a in attempts if a.hypothesis_id == i]
        if len(g) >= min_attempts and sum(1 for a in g if a.hit) <= max_hits and any(a.falsifier_seen for a in g):
            out.append(i)
    return out


# ---- link to the hypothesis library: falsifiers first, mechanism on record (design v3.1 section 9) ----


@dataclass(frozen=True, slots=True)
class Registration:
    """A hypothesis test registered BEFORE any result: what would prove it wrong and who is supposed to trade."""

    hypothesis_id: str
    origin: str
    mechanism: str  # who is forced to trade, when and why (as registered)
    falsifiers: tuple[str, ...]  # what we would see if it were wrong (as registered)
    hit_stage: str  # stage that counts as a hit, e.g. "candidate" or "validated"
    registered_at: datetime
    digest: str  # sha256 of mechanism + falsifiers + hit stage: any later edit changes it


def _digest(mechanism: str, falsifiers: Sequence[str], hit_stage: str) -> str:
    payload = json.dumps([mechanism, list(falsifiers), hit_stage], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def register(h: Hypothesis, *, hit_stage: str, at: datetime) -> Registration:
    """Freeze a library hypothesis for one test. Refused if it fails library validation (no mechanism, no
    falsifier, ...) or is not searchable status-wise; `at` must be timezone-aware."""
    problems = validate(h)
    if h.status not in ("ready", "testing"):
        problems.append(f"{h.id}: status {h.status} cannot be tested")
    if not hit_stage.strip():
        problems.append(f"{h.id}: hit stage is empty")
    if at.tzinfo is None:
        problems.append(f"{h.id}: registration time must be timezone-aware")
    if problems:
        raise HypothesisError("; ".join(problems))
    return Registration(
        hypothesis_id=h.id,
        origin=h.origin,
        mechanism=h.mechanism,
        falsifiers=h.falsifiers,
        hit_stage=hit_stage,
        registered_at=at,
        digest=_digest(h.mechanism, h.falsifiers, hit_stage),
    )


@dataclass(frozen=True, slots=True)
class Observation:
    observed_at: datetime
    reached_hit_stage: bool
    falsifiers_seen: tuple[int, ...]  # indexes into Registration.falsifiers
    mechanism_seen: str  # what the data showed about the registered actors' trading (free text, kept on record)
    trials: int


def record(reg: Registration, obs: Observation) -> Attempt:
    """Turn a registered test and its observation into a ledger attempt. Refused when the observation is not
    later than the registration, the registration was edited after the fact, a falsifier index is unknown, or no
    mechanism note was written (an unexplained hit teaches nothing about the hypothesis)."""
    if obs.observed_at.tzinfo is None or obs.observed_at <= reg.registered_at:
        raise HypothesisError(f"{reg.hypothesis_id}: observation must come after the registration")
    if _digest(reg.mechanism, reg.falsifiers, reg.hit_stage) != reg.digest:
        raise HypothesisError(f"{reg.hypothesis_id}: registration changed after it was frozen")
    bad = [i for i in obs.falsifiers_seen if not 0 <= i < len(reg.falsifiers)]
    if bad:
        raise HypothesisError(f"{reg.hypothesis_id}: unknown falsifier index {bad}")
    if not obs.mechanism_seen.strip():
        raise HypothesisError(f"{reg.hypothesis_id}: record what the registered actors were seen doing")
    if obs.trials < 0:
        raise HypothesisError(f"{reg.hypothesis_id}: trials must be >= 0")
    return Attempt(
        hypothesis_id=reg.hypothesis_id,
        origin=reg.origin,
        reached_hit_stage=obs.reached_hit_stage,
        falsifier_seen=bool(obs.falsifiers_seen),
        trials=obs.trials,
        mechanism_seen=obs.mechanism_seen,
    )
