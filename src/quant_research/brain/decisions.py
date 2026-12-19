"""Decision rules of the research brain (design v3.1 section 10). Pure, every threshold an argument without default.

- Submission policy: when to spend one of the validator's k queries (ADR-042 budget; the rule itself is unchanged).
- Closing rule: when the evidence of absence for a family / dataset is strong enough to stop spending on it
  (metacognition section 7: "had an alpha of SR >= s existed, we would have found it with probability p").
- Time box: when a step has run past its registered limit, force a decision (anti-procrastination, v3.1 principle 5).
- Autonomous registration gate (user decision D-34, brain review section 3.2): what the AI may register alone.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from quant_research.brain.power_statement import aggregate_power
from quant_research.brain.sources import InfoSourceSet

SubmitDecision = Literal["submit", "hold", "reject"]
CloseDecision = Literal["close", "keep", "undetermined"]
RegistrationKind = Literal[
    "param_range",  # widen a registered family's parameter range
    "new_cell",  # family x timeframe x universe x window of registered families
    "data_filter",  # filter combination of VOI-adopted datasets
    "hypothesis_variant",  # variant of a library hypothesis
    "model_setting",  # added setting of a registered model family
    "new_family",
    "new_dataset",
    "funnel_structure",
    "bar_or_n_rule",
    "space_version",
    "validator_rule",
    "seal_or_budget",
    "hard_limit",
    "trial_accounting",
]
AI_ALLOWED: frozenset[RegistrationKind] = frozenset(
    {"param_range", "new_cell", "data_filter", "hypothesis_variant", "model_setting"}
)
HUMAN_ONLY: frozenset[RegistrationKind] = frozenset(
    {"new_family", "new_dataset", "funnel_structure", "bar_or_n_rule", "space_version"}
)
NOBODY: frozenset[RegistrationKind] = frozenset({"validator_rule", "seal_or_budget", "hard_limit", "trial_accounting"})


@dataclass(frozen=True, slots=True)
class SubmitInput:
    p_pass: float  # calibrated probability that the validator passes it (metacognition calibration curve)
    economic_ok: bool  # D-33 minimum (net SR >= 1.0, MDD <= 20 %, break-even cost >= 2x) met on research data
    queries_left: int
    queries_total: int
    days_to_epoch_end: float  # days until the seal epoch's budget resets / ends
    epoch_days: float


@dataclass(frozen=True, slots=True)
class SubmitRule:
    min_p_pass: float  # never submit below this
    reserve_share: float  # share of the budget kept for later in the epoch...
    reserve_p_pass: float  # ...unless p_pass is at least this


def submission(x: SubmitInput, rule: SubmitRule) -> tuple[SubmitDecision, str]:
    if x.queries_left <= 0:
        return "hold", "no query left in this epoch"
    if not x.economic_ok:
        return "reject", "economic minimum (D-33) not met: no query is spent"
    if x.p_pass < rule.min_p_pass:
        return "hold", f"p_pass {x.p_pass:.2f} < min {rule.min_p_pass:.2f}"
    elapsed = 1.0 - max(0.0, min(1.0, x.days_to_epoch_end / x.epoch_days)) if x.epoch_days > 0 else 1.0
    reserve = rule.reserve_share * (1.0 - elapsed) * x.queries_total  # reserve shrinks as the epoch runs out
    if x.queries_left - 1 < reserve and x.p_pass < rule.reserve_p_pass:
        return (
            "hold",
            f"would cut into the reserve ({reserve:.1f}) with p_pass {x.p_pass:.2f} < {rule.reserve_p_pass:.2f}",
        )
    return "submit", f"p_pass {x.p_pass:.2f}, {x.queries_left} queries left"


@dataclass(frozen=True, slots=True)
class AbsenceEvidence:
    detectable_sr: float | None  # SR an alpha would need to be found with `power` (from the calibration set)
    power: float  # the power that detectable_sr refers to
    batches: int  # batches spent on the family / dataset
    candidates: int
    undetermined_share: float  # share of batches the funnel could not judge


@dataclass(frozen=True, slots=True)
class CloseRule:
    min_batches: int
    min_power: float
    max_detectable_sr: float  # close only if alphas at or above this would have been found
    max_undetermined_share: float


def closing(e: AbsenceEvidence, rule: CloseRule) -> tuple[CloseDecision, str]:
    if e.candidates > 0:
        return "keep", "it produced candidates"
    if e.batches < rule.min_batches:
        return "keep", f"{e.batches} < {rule.min_batches} batches"
    if e.undetermined_share > rule.max_undetermined_share:
        return "undetermined", f"undetermined share {e.undetermined_share:.0%} too high: collect evidence or decide"
    if e.detectable_sr is None or e.power < rule.min_power:
        return "undetermined", "no calibrated power for this family yet"
    if e.detectable_sr <= rule.max_detectable_sr:
        return "close", f"SR >= {e.detectable_sr:.2f} would have been found with power {e.power:.0%}; none was"
    return "keep", f"only SR >= {e.detectable_sr:.2f} is excluded; weaker alphas remain possible"


AreaState = Literal["open", "exhausted", "undetermined", "absent_with_power"]


@dataclass(frozen=True, slots=True)
class AreaEvidence:
    """ADR-072 decision 3: one closing area (a family; the model cells are one area) of a capped campaign."""

    batches: int  # batches spent on the area
    budget: float  # its budget B_f
    r0_candidates: int
    undetermined_share: float  # share of its batches the funnel could not judge
    p_lower: float | None  # per-batch Wilson lower bound of the harness recovery at strength z 4 and this N
    rho_upper: float | None  # the same-market repetition correlation's 95 % upper bound (None: not measured)


@dataclass(frozen=True, slots=True)
class ExhaustRule:
    max_undetermined_share: float  # ADR-072: 0.3
    min_power: float  # ADR-072: 0.8 at K_eff
    # ADR-072 addendum (user decision 2026-12-06): the rho upper bound feeds an absence with power only when its
    # coverage >= 0.95 was confirmed by simulation before registration; otherwise that verdict is not given
    rho_bound_usable: bool


def area_state(e: AreaEvidence, rule: ExhaustRule) -> tuple[AreaState, str]:
    """ADR-072 decision 3. `exhausted` is not an absence: its power is [p_lower, 1 - (1 - p_lower)^K]; only a
    measured rho upper bound whose K_eff power reaches `min_power` makes `absent_with_power`."""
    if e.r0_candidates > 0:
        return "open", f"{e.r0_candidates} R0 candidates"
    if e.batches < e.budget:
        return "open", f"{e.batches} of {e.budget:g} budgeted batches"
    if e.undetermined_share > rule.max_undetermined_share:
        return "undetermined", f"undetermined share {e.undetermined_share:.0%} > {rule.max_undetermined_share:.0%}"
    if e.p_lower is None:
        return "exhausted", "budget spent, no R0 candidate; no harness power at this N"
    agg = aggregate_power(e.p_lower, e.batches, e.rho_upper)
    interval = f"power [{agg.lower:.3f}, {agg.independent_upper:.3f}]"
    if agg.with_rho is not None and agg.with_rho >= rule.min_power:
        if not rule.rho_bound_usable:
            return (
                "exhausted",
                f"budget spent, no R0 candidate; {interval}; absence with power undetermined: the rho bound's "
                "coverage is not confirmed (not an absence)",
            )
        return "absent_with_power", f"K_eff {agg.k_eff:.1f} gives power {agg.with_rho:.3f}; {interval}"
    return "exhausted", f"budget spent, no R0 candidate; {interval} (not an absence)"


# ADR-082 addendum 1 decision 3: a family (closing area) is closed when exhausted, undetermined or absent with power,
# or "ended": every preregistered group opened, every cell of the family retired, budget left. "ended" lives at the
# source level only (the absence ledger's states stay AreaState)
SourceState = Literal[AreaState, "ended"]
CLOSED: frozenset[SourceState] = frozenset({"exhausted", "undetermined", "absent_with_power", "ended"})
SourceVerdict = Literal["open", "closed", "excluded"]
DirectionDecision = Literal["continue", "interim_report", "review", "stop"]


def source_states(family_states: Mapping[str, SourceState], sources: InfoSourceSet) -> dict[str, SourceVerdict]:
    """ADR-082 addendum 1 decision 3 and addendum 2 decision 3: a source is closed when every testable family of it
    is closed; incomplete families are left out, and a source with no testable family is `excluded` (outside the
    run). A testable family the campaign has no state for is not closed."""
    out: dict[str, SourceVerdict] = {}
    for source, families in sources.groups.items():
        testable = [f for f in families if f not in sources.incomplete]
        if not testable:
            out[source] = "excluded"
        elif all(family_states.get(f, "open") in CLOSED for f in testable):
            out[source] = "closed"
        else:
            out[source] = "open"
    return out


def closing_order(closed_at: Mapping[str, int]) -> list[str]:
    """Closed sources in closing order (ADR-082 addendum 1 decision 4); a tie by name."""
    return [s for s, _t in sorted(closed_at.items(), key=lambda kv: (kv[1], kv[0]))]


def budget_usage(n_now: int, *, start_n: int, n_cap: int) -> float:
    """ADR-082 addendum 3: the campaign's own share of its N, (N - start N) / (cap - start N); start N = the pooled
    N before the campaign's first batch (its prior plus the 2 of a batch, c3: 494)."""
    if n_cap <= start_n:
        raise ValueError(f"the N cap {n_cap} must lie above the start N {start_n}")
    return (n_now - start_n) / (n_cap - start_n)


def direction_change(
    closed_at: Mapping[str, int],
    *,
    last_candidate_ns: int | None,
    n_cap_reached: bool,
    budget_used: float,
    candidates: int,
    run_of_closed: int,
    interim_share: float,
) -> tuple[DirectionDecision, str]:
    """ADR-072 decision 4 as ADR-082 addendum 1 decision 4 replaced its (b) (user decision 2026-12-19): `stop` only
    at the N cap; `review` (a human looks; the run goes on, no automatic stop) when `run_of_closed` sources closed
    after the last R0 candidate (`closed_at`: closed source -> closing time; a candidate resets the run to 0); with
    no R0 candidate at `interim_share` of the campaign's usage, an interim report only."""
    if n_cap_reached:
        return "stop", "the N cap is reached"
    run = [s for s in closing_order(closed_at) if last_candidate_ns is None or closed_at[s] > last_candidate_ns]
    if run_of_closed > 0 and len(run) >= run_of_closed:
        return "review", f"{len(run)} information sources closed in a row: {', '.join(run)} (human review, no stop)"
    if candidates == 0 and budget_used >= interim_share:
        return "interim_report", f"{budget_used:.0%} of the campaign's N used with no R0 candidate"
    return "continue", f"{len(run)} sources closed in a row (review at {run_of_closed})"


def time_box(elapsed_days: float, limit_days: float) -> Literal["ok", "decide"]:
    """'decide': the step is past its registered limit; a stop point must choose extend / shrink / close."""
    return "decide" if elapsed_days > limit_days else "ok"


@dataclass(frozen=True, slots=True)
class RegistrationState:
    this_cycle: int
    this_week: int
    calibration_ok: bool  # metacognition calibration set exists and passed its last run
    false_candidates_rising: bool  # the calibration set's null false candidates went up (emergency stop)


@dataclass(frozen=True, slots=True)
class RegistrationLimits:
    per_cycle: int
    per_week: int


def may_register(
    kind: RegistrationKind, state: RegistrationState, limits: RegistrationLimits
) -> tuple[Literal["ai", "human", "never"], str]:
    if kind in NOBODY:
        return "never", "nobody changes this (validator rule, seal / budget, hard limits, trial accounting)"
    if kind in HUMAN_ONLY:
        return "human", "needs a human ADR"
    if not state.calibration_ok:
        return "human", "autonomy waits for a passing calibration set (v3.1 principle 7)"
    if state.false_candidates_rising:
        return "human", "emergency stop: null false candidates rising in the calibration set"
    if state.this_cycle >= limits.per_cycle or state.this_week >= limits.per_week:
        return "human", "autonomous registration limit reached"
    return "ai", "within the AI-allowed scope and limits: register with a hash before any result"


def kinds_overview() -> Sequence[tuple[str, str]]:
    return (
        [(k, "ai") for k in sorted(AI_ALLOWED)]
        + [(k, "human") for k in sorted(HUMAN_ONLY)]
        + [(k, "never") for k in sorted(NOBODY)]
    )
