"""ADR-073 (T5): the ingredient pre-check and the combination gate.

An ingredient is a registered point of a registered space plus its plateau neighbours (one grid step on up to two
axes). Each is evaluated on the CONFIRMATION split of both research windows only (never a selection split, never
the holdout), with the calibrated taker costs. Ingredients that qualify are put together by a rule fixed before
any result (`search.combine.select_ingredients`), and the combination is judged like one S3: own and cross SR > 0,
pooled SR above the registered stage-1 bar. Nothing here submits to the validator.

Trial accounting (decision 3): the ledger gets one row per evaluation (a spec on one window); the pooled N counts
specs (an ingredient = 1 + its neighbours, a combination = 1), at most `MAX_PRECHECK_TRIALS` a pre-check, and the
count joins the prior N of every later pooled bar (`campaign_runner.pooled_n`, key `PRECHECK_PRIOR`)."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from quant_research.backtest.cost_calibration import CostCalibration, breakeven_multiple, repriced_sr
from quant_research.backtest.panel import Panel
from quant_research.backtest.run import RunConfig, RunOutcome, experiment_config, run_backtest, spec_datasets, unblob
from quant_research.brain.decisions import AreaEvidence
from quant_research.catalog.store import Catalog
from quant_research.errors import AppError
from quant_research.research.ledger import Stage, TrialLedger, experiment_key
from quant_research.search.campaign_runner import (
    FUNDING_DATASET,
    PRECHECK_PRIOR,
    STAGE1_FIXED_N,
    SelectionSR,
    Stage1Rule,
    stage_config,
)
from quant_research.search.combine import (
    F64,
    Candidate,
    CombinerKind,
    Selection,
    causal_weights,
    check_combiner,
    choose_combiner,
    pairwise_correlation,
    select_ingredients,
)
from quant_research.search.multiplicity import expected_max_sr
from quant_research.search.pipeline import existing_trial, missing_inputs
from quant_research.search.residual import sr_of
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.ops import KLINES, MARK, OPS, TAKER_BUY_QUOTE
from quant_research.strategy.s0 import check
from quant_research.strategy.space import Point, build_point, neighbours, s0_context, space_of
from quant_research.strategy.spec import MAX_COMPONENTS, Combiner, StrategySpec, combination

MAX_PRECHECK_TRIALS = 43  # ADR-073 decision 3: 8 ingredients x (1 + 4 neighbours) + 3 combinations
MAX_AXES = 2
WINDOWS = ("w1", "w2")  # both confirmation splits (decision 2b); w2 is the combination's own window
OWN, CROSS = "w2", "w1"
Source = Literal["price", "derivatives", "liquidation", "flow", "cross_exchange", "event", "onchain"]
BASE_DATASETS = frozenset({KLINES, MARK})  # what every backtest reads: prices only
# t5fix1: the columns of the price datasets a price ingredient may read, and the order-flow columns
PRICE_COLUMNS = frozenset({"open", "high", "low", "close", "volume", "quote_volume", "atr", "mark_close"})
FLOW_COLUMNS = frozenset({TAKER_BUY_QUOTE, "taker_ls"})
Json = dict[str, object]
PanelSource = Callable[[str, StrategySpec], Panel]  # (window, spec) -> the confirmation panel of that window
NO_DATA = "no_data"  # t5fix1: a run the input rule stopped before any trial


class PrecheckError(AppError):
    """A pre-check that may not run or continue (bad list, wrong window, trial cap)."""


class Ingredient(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")
    source: Source
    space: str
    params: dict[str, float]
    struct: dict[str, str | int] = Field(default_factory=lambda: dict[str, str | int]())
    axes: tuple[str, ...] = Field(default=(), max_length=MAX_AXES)  # the plateau axes (decision 2c)
    predicted_eligible: float | None = Field(default=None, ge=0, le=1)  # ADR-075: filled at registration


class AreaNumbers(BaseModel):
    """The registered numbers a combination area needs for the ADR-072 exhausted rule (none registered yet)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    budget: float = Field(gt=0)  # pre-checks the area may spend
    p_lower: float = Field(gt=0, lt=1)  # per pre-check lower bound of the recovery at `strength_z`
    strength_z: float = Field(gt=0)
    holdout_days: int = Field(ge=1)
    max_undetermined_share: float = Field(ge=0, le=1)
    min_power: float = Field(gt=0, lt=1)


class PrecheckList(BaseModel):
    """The registered list of one pre-check. No threshold has a default: the list states every number."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    note: str = ""  # free text for the reader of the file; nothing reads it
    precheck_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")
    space_version: int = Field(ge=1)
    top_m: int = Field(ge=1, le=100)  # the liquidity universe of the panels (a campaign cell's top-M)
    stage1_rule: Stage1Rule
    selection_sr: SelectionSR
    cost_calibration: str
    correlation_limit: float = Field(ge=-1, le=1)
    diluted_limit: float = Field(ge=0, le=1)
    ingredients: tuple[Ingredient, ...] = Field(min_length=1, max_length=MAX_COMPONENTS)
    combiners: tuple[Combiner, ...] = Field(min_length=1, max_length=3)
    predicted_r0: float | None = Field(default=None, ge=0, le=1)
    n_cap: int | None = Field(default=None, ge=1)  # ADR-072 decision 1, when the list registers one
    area: AreaNumbers | None = None

    @model_validator(mode="after")
    def _consistent(self) -> PrecheckList:
        ids = [i.id for i in self.ingredients]
        if len(set(ids)) != len(ids):
            raise ValueError("ingredient ids must be distinct")
        kinds = [c.kind for c in self.combiners]
        if kinds[0] != "equal" or len(set(kinds)) != len(kinds):
            raise ValueError("combiners: equal weights first (the default the others must beat), each kind once")
        problems = [p for c in self.combiners for p in check_combiner(c.kind, c.lookback_days, c.alpha)]
        if problems:
            raise ValueError("; ".join(problems))
        return self


def parse_list(raw: str | bytes) -> PrecheckList:
    try:
        return PrecheckList.model_validate_json(raw)
    except ValueError as e:  # pydantic's ValidationError is a ValueError
        raise PrecheckError(f"pre-check list: {e}") from e


def list_sha(raw: bytes) -> str:
    """The identity a list is registered under: the sha256 of the file's bytes."""
    return hashlib.sha256(raw).hexdigest()


def missing_predictions(plist: PrecheckList) -> list[str]:
    """ADR-075: what a registered run must have predicted before it sees a result."""
    out = [f"ingredient {i.id}: predicted_eligible" for i in plist.ingredients if i.predicted_eligible is None]
    return out + (["predicted_r0"] if plist.predicted_r0 is None else [])


@dataclass(frozen=True, slots=True)
class Planned:
    entry: Ingredient
    spec: StrategySpec
    neighbours: tuple[tuple[str, StrategySpec], ...]  # (label like "lookback+1", spec)
    missing: tuple[str, ...]  # neighbours that do not exist, with the reason

    @property
    def trials(self) -> int:
        return 1 + len(self.neighbours)


def data_columns(spec: StrategySpec) -> frozenset[str]:
    """The panel columns the spec's data operators read (the way `backtest.run.spec_datasets` finds them)."""
    text = spec.model_dump_json()
    return frozenset(
        op.column for name, op in OPS.items() if op.kind == "data" and op.column and f'"op":"{name}"' in text
    )


def _source_problem(entry: Ingredient, spec: StrategySpec) -> str | None:
    """The sources the spec can show: price reads price columns of the price datasets only, derivatives reads
    another dataset, flow reads a flow column (t5fix1: the taker share lives in the klines dataset, so a dataset
    check could not tell it from a price spec). The other sources are what the list states."""
    extra = set(spec_datasets(spec)) - BASE_DATASETS
    columns = data_columns(spec)
    if entry.source == "price" and (extra or columns - PRICE_COLUMNS):
        return f"source price, but the spec reads {sorted(extra or columns - PRICE_COLUMNS)}"
    if entry.source == "derivatives" and not extra:
        return "source derivatives, but the spec reads prices only"
    if entry.source == "flow" and not columns & FLOW_COLUMNS:
        return f"source flow, but the spec reads no flow column ({sorted(FLOW_COLUMNS)})"
    return None


def plan(plist: PrecheckList) -> list[Planned]:
    """Every listed ingredient as specs (the point and its neighbours), or the reason the list cannot run.
    Nothing is evaluated."""
    out: list[Planned] = []
    for entry in plist.ingredients:
        try:
            space = space_of(entry.space)
            point = Point.of(space.family, entry.params, entry.struct)
            spec = build_point(space, point)
            around = neighbours(space, point, entry.axes)
        except (KeyError, ValueError) as e:
            raise PrecheckError(f"ingredient {entry.id}: {e}") from e
        if (why := _source_problem(entry, spec)) is not None:
            raise PrecheckError(f"ingredient {entry.id}: {why}")
        ctx = s0_context(space)
        if violations := check(spec, ctx):
            raise PrecheckError(f"ingredient {entry.id}: S0: {'; '.join(violations)}")
        specs: list[tuple[str, StrategySpec]] = []
        missing: list[str] = []
        for n in around:
            label = f"{n.axis}{n.step:+d}"
            if n.point is None:
                missing.append(f"{label}: {n.missing}")
                continue
            neighbour = build_point(space, n.point)
            if violations := check(neighbour, ctx):
                missing.append(f"{label}: S0: {'; '.join(violations)}")
                continue
            specs.append((label, neighbour))
        out.append(Planned(entry, spec, tuple(specs), tuple(missing)))
    for name in ("venue", "market", "timeframe"):  # one panel per window: a combination runs its ingredients on it
        if len({getattr(p.spec, name) for p in out}) > 1:
            raise PrecheckError(f"the ingredients differ in {name}: a combination needs one (ADR-073 note, t5impl)")
    return out


def planned_trials(plist: PrecheckList, planned: Sequence[Planned]) -> int:
    """The spec-unit trials a pre-check can use at most: every ingredient with its neighbours, every combiner."""
    return sum(p.trials for p in planned) + len(plist.combiners)


def check_budget(plist: PrecheckList, planned: Sequence[Planned], prior_n: int) -> int:
    """Refuse before any evaluation: more than the pre-check cap, or a pooled N beyond the registered N cap."""
    n = planned_trials(plist, planned)
    if n > MAX_PRECHECK_TRIALS:
        raise PrecheckError(f"the list plans {n} trials, a pre-check takes at most {MAX_PRECHECK_TRIALS}")
    if plist.n_cap is not None and prior_n + n > plist.n_cap:
        raise PrecheckError(f"pooled N {prior_n} + {n} would pass the N cap {plist.n_cap}")
    return n


def check_confirmation(panel: Panel, bounds: tuple[int, int], window: str) -> None:
    """The panel's evaluated decisions must lie inside the window's confirmation split [from, end): a selection
    panel, or one reaching past the window (the holdout starts there), is refused. Warm-up rows before the split
    are features only (`Panel.evaluate_from_ns`)."""
    conf_from, end = bounds
    decisions = panel.frame["decision_ns"]
    if decisions.len() == 0:
        raise PrecheckError(f"{window}: the confirmation panel is empty")
    first = panel.evaluate_from_ns if panel.evaluate_from_ns is not None else int(cast(int, decisions.min()))
    last = int(cast(int, decisions.max()))
    if first < conf_from:
        raise PrecheckError(
            f"{window}: the panel is evaluated from {first}, before the confirmation split {conf_from} "
            "(ADR-073 decision 2a: nothing is computed on a selection split)"
        )
    if last >= end:
        raise PrecheckError(f"{window}: the panel reaches {last}, past the end of the research window {end}")


@dataclass(frozen=True, slots=True)
class Run:
    """One spec on one confirmation split: the trial and what the report needs from it. Status `no_data` (t5fix1):
    the panel missed an input of the spec, nothing was evaluated and no trial was written (`trial_id` None)."""

    window: str
    trial_id: int | None
    status: str
    reason: str | None
    pnl: F64
    resid: F64
    costs_fraction: float

    @property
    def done(self) -> bool:
        return self.status == "done"

    @property
    def no_data(self) -> bool:
        return self.status == NO_DATA

    @property
    def sr_net(self) -> float | None:  # the run's SR: after the calibrated taker costs
        return sr_of(self.pnl) if self.done else None

    @property
    def sr_residual(self) -> float | None:
        return sr_of(self.resid) if self.done else None

    @property
    def sr_gross(self) -> float | None:
        if not self.done:
            return None
        sr = repriced_sr(self.pnl, costs_fraction=self.costs_fraction, ratio=0.0)
        return sr if math.isfinite(sr) else None

    @property
    def breakeven(self) -> float | None:
        return breakeven_multiple(self.pnl, costs_fraction=self.costs_fraction) if self.done else None

    @property
    def off_share(self) -> float | None:
        """Decision 2b: the share of days with exactly no return (no position and no cost that day)."""
        return float(np.count_nonzero(self.pnl == 0.0)) / len(self.pnl) if self.done and len(self.pnl) else None

    def json(self) -> Json:
        return {
            "trial_id": self.trial_id,
            "status": self.status,
            "reason": self.reason,
            "days": len(self.pnl),
            "sr_net": self.sr_net,
            "sr_gross": self.sr_gross,
            "sr_residual": self.sr_residual,
            "breakeven_cost_multiple": self.breakeven,
            "off_day_share": self.off_share,
        }


@dataclass(frozen=True, slots=True)
class Env:
    """What an evaluation needs: the panels of the two confirmation splits and where trials go."""

    panels: PanelSource
    bounds: Mapping[str, tuple[int, int]]  # window -> (confirmation start, window end)
    catalog: Catalog
    ledger: TrialLedger
    calibration: CostCalibration | None
    seed: int = 0
    require_funding: bool = False  # ADR-052 (space version 3 on): no judgement without funding cash flows

    def config(self) -> RunConfig:
        return stage_config("event", self.seed, self.calibration)


def _series(ledger: TrialLedger, trial_id: int) -> tuple[F64, F64]:
    """(daily pnl, daily residual) of a trial's run; empty when the trial recorded none (a refusal)."""
    row = ledger.store.conn.execute(
        "select pnl_daily, resid_daily from backtest_run where trial_id = ?", (trial_id,)
    ).fetchone()
    if row is None:
        return np.zeros(0), np.zeros(0)
    pnl = unblob(bytes(row[0])) if row[0] is not None else np.zeros(0)
    return pnl, unblob(bytes(row[1])) if row[1] is not None else np.zeros(len(pnl))


def missing_data(spec: StrategySpec, panel: Panel, *, require_funding: bool) -> tuple[str, ...]:
    """The campaigns' input rule for a pre-check evaluation (`pipeline.missing_inputs`: an input must cover the
    member rows; ADR-052: with `require_funding` the funding column and at least one settlement). A combination
    needs what every ingredient needs."""
    also = ("funding",) if require_funding else ()
    parts = spec.components or (spec,)
    missing = [d for part in parts for d in missing_inputs(part.family, panel, also=also)]
    if require_funding and panel.funding.height == 0:
        missing.append(FUNDING_DATASET)
    return tuple(dict.fromkeys(missing))


def evaluate(env: Env, spec: StrategySpec, window: str, *, stage: Stage, fold: str) -> Run:
    """One trial: `spec` on the confirmation split of `window`. A finished trial of the SAME experiment (spec,
    panel data, window, costs) in this fold is reused, so a re-run evaluates nothing twice; another panel or
    another cost table is another experiment and is evaluated. A panel that misses an input of the spec (the
    campaigns' input rule) gives a `no_data` run and no trial (t5fix1): the caller records it and goes on."""
    if window not in env.bounds:
        raise PrecheckError(f"unknown window {window!r}: a pre-check reads {sorted(env.bounds)}")
    panel = env.panels(window, spec)
    check_confirmation(panel, env.bounds[window], window)
    if missing := missing_data(spec, panel, require_funding=env.require_funding):
        why = f"{window}: the panel does not cover {list(missing)} for the spec (no judgement on it)"
        return Run(window, None, NO_DATA, why, np.zeros(0), np.zeros(0), 0.0)
    h, conf = experiment_config(spec, panel, env.catalog, env.config())
    prior = existing_trial(env.ledger, experiment_key(h, conf), stage, fold)
    if prior is None:
        out: RunOutcome = run_backtest(spec, panel, env.catalog, env.ledger, env.config(), stage=stage, fold=fold)
        trial_id, status, reason = out.trial_id, out.status, out.reason
    else:
        found = env.ledger.store.conn.execute(
            "select status, reason from trial where trial_id = ?", (prior,)
        ).fetchone()
        trial_id, status, reason = prior, str(found[0]), None if found[1] is None else str(found[1])
    row = env.ledger.store.conn.execute("select metrics_json from trial where trial_id = ?", (trial_id,)).fetchone()
    costs = _costs(None if row is None or row[0] is None else str(row[0]))
    pnl, resid = _series(env.ledger, trial_id)
    return Run(window, trial_id, status, reason, pnl, resid, costs / env.config().capital)


def _costs(metrics_json: str | None) -> float:
    if not metrics_json:
        return 0.0
    body = json.loads(metrics_json)
    value = cast(dict[str, object], body).get("costs") if isinstance(body, dict) else None
    return float(value) if isinstance(value, int | float) and math.isfinite(value) else 0.0


@dataclass(frozen=True, slots=True)
class IngredientResult:
    planned: Planned
    runs: Mapping[str, Run]  # window -> the ingredient's own run
    neighbour_runs: tuple[tuple[str, Mapping[str, Run]], ...]
    eligible: bool
    reasons: tuple[str, ...]

    @property
    def no_data(self) -> bool:
        """t5fix1: the ingredient or one of its neighbours missed an input on some split."""
        runs = [*self.runs.values(), *(r for _, per in self.neighbour_runs for r in per.values())]
        return any(r.no_data for r in runs)


def eligibility(runs: Mapping[str, Run], neighbour_runs: Sequence[tuple[str, Mapping[str, Run]]]) -> list[str]:
    """Decision 2(e): why an ingredient does NOT qualify (empty: it does). On both confirmation splits the SR
    after costs and the residual SR are > 0, and every existing neighbour has a positive SR too (the same sign).
    An SR of exactly 0, an undefined SR and a refused run do not qualify."""
    out: list[str] = []
    for window in WINDOWS:
        run = runs[window]
        if not run.done:
            out.append(f"{window}: not evaluated ({run.reason})")
            continue
        for name, sr in (("SR after costs", run.sr_net), ("residual SR", run.sr_residual)):
            if sr is None or not sr > 0:
                out.append(f"{window}: {name} {_fmt(sr)} is not > 0")
        for label, per_window in neighbour_runs:
            neighbour = per_window[window]
            if neighbour.no_data:  # t5fix1: a neighbour without data cannot show the plateau
                out.append(f"{window}: neighbour {label} not evaluated ({neighbour.reason})")
                continue
            sr = neighbour.sr_net
            if sr is None or not sr > 0:
                out.append(f"{window}: neighbour {label} SR {_fmt(sr)} is not > 0")
    return out


def _fmt(value: float | None) -> str:
    return "undefined" if value is None else f"{value:.4f}"


def evaluate_ingredients(env: Env, plist: PrecheckList, planned: Sequence[Planned]) -> list[IngredientResult]:
    """Decision 2: every ingredient and its neighbours on both confirmation splits, as `reference` trials (the
    validator's outbox takes S3 trials only: an ingredient is never queried on its own)."""
    out: list[IngredientResult] = []
    for p in planned:
        base = f"precheck:{plist.precheck_id}:{p.entry.id}"
        runs = {w: evaluate(env, p.spec, w, stage="reference", fold=f"{base}:{w}") for w in WINDOWS}
        around = tuple(
            (label, {w: evaluate(env, spec, w, stage="reference", fold=f"{base}:{label}:{w}") for w in WINDOWS})
            for label, spec in p.neighbours
        )
        reasons = eligibility(runs, around)
        out.append(IngredientResult(p, runs, around, not reasons, tuple(reasons)))
    return out


def _both(runs: Mapping[str, Run], column: Literal["pnl", "resid"]) -> F64:
    return np.concatenate([getattr(runs[w], column) for w in WINDOWS]).astype(np.float64)


def compose(results: Sequence[IngredientResult], limit: float) -> tuple[Selection, F64]:
    """Decisions 2(d) and 4: the residual-correlation matrix of the listed ingredients over both confirmation
    splits (already evaluated: no new trial; a row of an ingredient that did not run is undefined) and the
    ingredients the fixed rule takes."""
    series = [_both(r.runs, "resid") for r in results]
    lengths = {len(s) for s, r in zip(series, results, strict=True) if r.eligible}
    if len(lengths) > 1:
        raise PrecheckError(f"eligible ingredients cover different numbers of days: {sorted(lengths)}")
    width = max(lengths) if lengths else 0
    padded = [s if len(s) == width else np.zeros(width) for s in series]  # a flat series: no correlation (NaN)
    corr = pairwise_correlation(padded)
    candidates = [Candidate(r.planned.entry.id, r.planned.entry.source, r.eligible) for r in results]
    return select_ingredients(candidates, corr, limit=limit), corr


@dataclass(frozen=True, slots=True)
class ComboResult:
    combiner: Combiner
    spec: StrategySpec
    own: Run
    cross: Run
    off_weight: float | None  # mean weight held by ingredients on their off days (decision 6: dilution)

    def pooled(self, metric: SelectionSR) -> tuple[float | None, int]:
        """(pooled SR over both splits, pooled days) in the registered selection metric."""
        if not (self.own.done and self.cross.done):
            return None, 0
        column: Literal["pnl", "resid"] = "pnl" if metric == "raw" else "resid"
        joined = np.concatenate([getattr(self.own, column), getattr(self.cross, column)]).astype(np.float64)
        return sr_of(joined), len(joined)

    def sr(self, run: Run, metric: SelectionSR) -> float | None:
        return run.sr_net if metric == "raw" else run.sr_residual


def _off_weight(chosen: Sequence[IngredientResult], combiner: Combiner) -> float | None:
    total, days = 0.0, 0
    for window in WINDOWS:
        returns = np.column_stack([r.runs[window].pnl for r in chosen]).astype(np.float64)
        if returns.shape[0] == 0:
            continue
        weights = causal_weights(returns, combiner.kind, lookback_days=combiner.lookback_days, alpha=combiner.alpha)
        total += float(np.dot(weights.ravel(), (returns == 0.0).ravel().astype(np.float64)))
        days += returns.shape[0]
    return total / days if days else None


def _combo_fold(plist: PrecheckList, combiner: Combiner) -> str:
    return f"precheck:{plist.precheck_id}:combo:{combiner.kind}"


def evaluate_combinations(env: Env, plist: PrecheckList, chosen: Sequence[IngredientResult]) -> list[ComboResult]:
    """Decision 4: the chosen ingredients under every registered combiner, one spec each, on both confirmation
    splits (own = w2, cross = w1 in fold `...:x`, as the campaigns do). These are `reference` trials (t5fix1): which
    combiner is judged is known only after all of them ran, and a finished trial's stage cannot change, so only
    `confirm_judged` writes the S3 trials the validator's outbox accepts."""
    out: list[ComboResult] = []
    specs = tuple(r.planned.spec for r in chosen)
    for combiner in plist.combiners:
        spec = combination(specs, combiner)
        if violations := check(spec):
            raise PrecheckError(f"combination {combiner.kind}: S0: {'; '.join(violations)}")
        fold = _combo_fold(plist, combiner)
        own = evaluate(env, spec, OWN, stage="reference", fold=fold)
        cross = evaluate(env, spec, CROSS, stage="reference", fold=f"{fold}:x")
        out.append(ComboResult(combiner, spec, own, cross, _off_weight(chosen, combiner)))
    return out


def confirm_judged(env: Env, plist: PrecheckList, combo: ComboResult) -> tuple[Run, Run]:
    """t5fix1 (user decision 2026-12-08): the judged combination evaluated again as S3, own and cross, in the folds
    of its reference trials. The same spec: the pooled N's spec units do not change, the ledger gets two rows. The
    run is deterministic, so a result that differs from the reference trial's is an error, not a second chance."""
    fold = _combo_fold(plist, combo.combiner)
    own = evaluate(env, combo.spec, OWN, stage="S3", fold=fold)
    cross = evaluate(env, combo.spec, CROSS, stage="S3", fold=f"{fold}:x")
    for s3, ref in ((own, combo.own), (cross, combo.cross)):
        if s3.status != ref.status or not np.array_equal(s3.pnl, ref.pnl):
            raise PrecheckError(
                f"combination {combo.combiner.kind} {s3.window}: the S3 run (trial {s3.trial_id}, {s3.status}) differs "
                f"from its reference run (trial {ref.trial_id}, {ref.status}). A run resumed after the engine code "
                "changed reuses the old reference trials (the experiment key holds no code version): such a list "
                "needs a new precheck_id"
            )
    return own, cross


def stage1_bar(rule: Stage1Rule, n: int, days: int) -> float:
    """The registered stage-1 bar on the pooled daily SR: R0 = the expected maximum of `n` null SRs over `days`
    (ADR-049 decision 3); R1 / R2 fix the N (T1 design B.1)."""
    var = 1.0 / max(days, 1)
    return expected_max_sr(STAGE1_FIXED_N[rule] if rule in STAGE1_FIXED_N else max(n, 1), var)


def combo_area(sources: Sequence[str], kind: str) -> str:
    """Decision 6: the closing area of a combination = its set of information sources x its combiner."""
    return f"t5:{'+'.join(sorted(set(sources)))}:{kind}"


def judge(plist: PrecheckList, combos: Sequence[ComboResult], pooled_n: int) -> Json:
    """Decision 5: the combination that is judged (equal weights unless another combiner's pooled SR is higher) as
    one S3: own and cross SR > 0 and pooled SR above the bar of the registered rule at `pooled_n`."""
    metric = plist.selection_sr
    pooled: dict[CombinerKind, float | None] = {c.combiner.kind: c.pooled(metric)[0] for c in combos}
    kind = choose_combiner(pooled)
    combo = next(c for c in combos if c.combiner.kind == kind)
    pooled_sr, days = combo.pooled(metric)
    own, cross = combo.sr(combo.own, metric), combo.sr(combo.cross, metric)
    bar = stage1_bar(plist.stage1_rule, pooled_n, days)
    if own is None or not own > 0:
        cause = "unstable"
    elif cross is None or pooled_sr is None:
        cause = "no_cross"
    elif not cross > 0:
        cause = "sign_mismatch"
    elif not pooled_sr > bar:
        cause = "pooled_below"
    else:
        cause = "candidate"
    return {
        "combiner": kind,
        "spec_hash": spec_hash(combo.spec),
        "selection_sr": metric,
        "rule": plist.stage1_rule,
        "pooled_n": pooled_n,
        "pooled_days": days,
        "bar": bar,
        "own_sr": own,
        "cross_sr": cross,
        "pooled_sr": pooled_sr,
        "pooled_sr_raw": combo.pooled("raw")[0],  # ADR-057 decision 3: both are always recorded
        "pooled_sr_residual": combo.pooled("residual")[0],
        "cause": cause,
        "passed": cause == "candidate",
        "reference_trial_id": combo.own.trial_id,
        # what a submission would name (filled by `run_precheck` from `confirm_judged`); the pre-check does not submit
        "s3_trial_id": None,
        "s3_cross_trial_id": None,
        "off_weight": combo.off_weight,
    }


def failures(
    plist: PrecheckList, results: Sequence[IngredientResult], selection: Selection, judgement: Json | None
) -> list[Json]:
    """Decision 6: the failure types of this pre-check (`brain.failure_types`)."""
    out: list[Json] = [
        {
            "type": "ingredient_no_data" if r.no_data else "weak_ingredient",
            "subject": r.planned.entry.id,
            "detail": "; ".join(r.reasons),
        }
        for r in results
        if not r.eligible
    ]
    if len(selection.chosen) < 2:
        correlated = len(selection.chosen) + len(selection.correlated) >= 2
        out.append(
            {
                "type": "combo_correlated" if correlated else "combo_weak_ingredient",
                "subject": plist.precheck_id,
                "detail": (
                    f"residual correlation above {plist.correlation_limit:g} left {len(selection.chosen)}: "
                    f"dropped {list(selection.correlated)}"
                    if correlated
                    else f"{len(selection.chosen)} qualified ingredient(s) from different sources: no combination"
                ),
            }
        )
    elif judgement is not None and not judgement["passed"]:
        off = judgement.get("off_weight")
        if isinstance(off, float) and off > plist.diluted_limit:
            out.append(
                {
                    "type": "combo_diluted",
                    "subject": str(judgement["combiner"]),
                    "detail": f"mean weight on off days {off:.3f} > {plist.diluted_limit:g} ({judgement['cause']})",
                }
            )
    return out


def run_precheck(env: Env, plist: PrecheckList, *, prior_n: int, trial: bool) -> Json:
    """The whole pre-check as one JSON-ready record. `prior_n`: the pooled N before it (every campaign's judged
    S3 and every earlier pre-check). `trial`: an unregistered run (synthetic data), which never joins a prior N."""
    planned = plan(plist)
    check_budget(plist, planned, prior_n)
    results = evaluate_ingredients(env, plist, planned)
    selection, corr = compose(results, plist.correlation_limit)
    by_id = {r.planned.entry.id: r for r in results}
    chosen = [by_id[i] for i in selection.chosen]
    combos = evaluate_combinations(env, plist, chosen) if len(chosen) >= 2 else []
    spec_units = sum(r.planned.trials for r in results) + len(combos)
    pooled_n = prior_n + spec_units  # the combination is judged against every trial of this pre-check too
    judgement = judge(plist, combos, pooled_n) if combos else None
    if judgement is not None:
        judged = next(c for c in combos if c.combiner.kind == judgement["combiner"])
        s3_own, s3_cross = confirm_judged(env, plist, judged)
        judgement["s3_trial_id"], judgement["s3_cross_trial_id"] = s3_own.trial_id, s3_cross.trial_id
    # the trials written (review, t5fix1): each spec on both confirmation splits, the judged combination once more
    # as S3 (the same spec); a `no_data` run wrote none, a reused trial counts once
    runs = [
        run for r in results for run in (*r.runs.values(), *(n for _, per in r.neighbour_runs for n in per.values()))
    ] + [run for c in combos for run in (c.own, c.cross)]
    written = {run.trial_id for run in runs if run.trial_id is not None}
    if judgement is not None:
        written |= {t for t in (judgement["s3_trial_id"], judgement["s3_cross_trial_id"]) if isinstance(t, int)}
    rows = len(written)
    sources = [by_id[i].planned.entry.source for i in selection.chosen]
    return {
        "precheck_id": plist.precheck_id,
        "trial": trial,
        "stage1_rule": plist.stage1_rule,
        "selection_sr": plist.selection_sr,
        "cost_calibration": plist.cost_calibration,
        "correlation_limit": plist.correlation_limit,
        "diluted_limit": plist.diluted_limit,
        "ingredients": [_ingredient_json(r) for r in results],
        "correlation": {
            "ids": [r.planned.entry.id for r in results],
            "matrix": [[None if math.isnan(v) else float(v) for v in row] for row in corr.tolist()],
        },
        "selection": {
            "chosen": list(selection.chosen),
            "ineligible": list(selection.ineligible),
            "same_source": list(selection.same_source),
            "correlated": list(selection.correlated),
        },
        "combinations": [_combo_json(c, plist.selection_sr) for c in combos],
        "judgement": judgement,
        "area": combo_area(sources, str(judgement["combiner"])) if judgement is not None else None,
        "failures": failures(plist, results, selection, judgement),
        "trials": {
            "spec_units": spec_units,
            "ledger_rows": rows,
            "prior_n": prior_n,
            "pooled_n": pooled_n,
            "cap": MAX_PRECHECK_TRIALS,
            # what later pooled bars add (campaign_runner.pooled_n): nothing for an unregistered trial run
            PRECHECK_PRIOR: 0 if trial else spec_units,
        },
        "predictions": {
            "eligible": {i.id: i.predicted_eligible for i in plist.ingredients},
            "r0": plist.predicted_r0,
        },
    }


def _ingredient_json(r: IngredientResult) -> Json:
    e = r.planned.entry
    return {
        "id": e.id,
        "source": e.source,
        "space": e.space,
        "spec_hash": spec_hash(r.planned.spec),
        "eligible": r.eligible,
        "reasons": list(r.reasons),
        "windows": {w: run.json() for w, run in r.runs.items()},
        "neighbours": [
            {"label": label, "windows": {w: run.json() for w, run in per.items()}} for label, per in r.neighbour_runs
        ],
        "missing_neighbours": list(r.planned.missing),
        "trials": r.planned.trials,
        "predicted_eligible": e.predicted_eligible,
    }


def _combo_json(c: ComboResult, metric: SelectionSR) -> Json:
    pooled, days = c.pooled(metric)
    return {
        "combiner": c.combiner.model_dump(mode="json", exclude_none=True),
        "spec_hash": spec_hash(c.spec),
        "own": c.own.json(),
        "cross": c.cross.json(),
        "pooled_sr": pooled,
        "pooled_days": days,
        "off_weight": c.off_weight,
    }


def prior_precheck_trials(states: Sequence[Mapping[str, object]], own_id: str | None = None) -> int:
    """Decision 3: the spec-unit trials of the pre-checks that ran (state files `run/precheck-*.json`), for the
    prior N of a later pooled bar. Trial runs count nothing; `own_id` leaves one pre-check out (its own re-run)."""
    total = 0
    for state in states:
        if own_id is not None and state.get("precheck_id") == own_id:
            continue
        trials = state.get("trials")
        if not isinstance(trials, Mapping):
            raise PrecheckError(f"pre-check state {state.get('precheck_id')!r} has no trial count")
        count = cast(Mapping[str, object], trials).get(PRECHECK_PRIOR)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise PrecheckError(f"pre-check state {state.get('precheck_id')!r}: bad trial count {count!r}")
        total += count
    return total


def load_states(run_dir: Path) -> list[Json]:
    """Every pre-check record under `run_dir` (`precheck-<id>.json`). An unreadable file is an error, not a skip:
    the pooled N would silently lose its trials."""
    out: list[Json] = []
    for path in sorted(run_dir.glob("precheck-*.json")):
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise PrecheckError(f"unreadable pre-check file {path.name}: {type(e).__name__}: {e}") from e
        if not isinstance(body, dict):
            raise PrecheckError(f"unreadable pre-check file {path.name}: not a JSON object")
        out.append(cast(Json, body))
    return out


def superseded_by(states: Sequence[Mapping[str, object]]) -> dict[str, str]:
    """original pre-check id -> the registered re-run that supersedes it (c3fix2, ADR-080 addendum 2): a record that
    names `rerun_of` (tools/precheck_ingredients.py `--rerun-as`) repeats a pre-check judged with the code before
    funding_rule 2, so only the re-run counts wherever records are summed (area batches, calibration points). The
    original record stays on disk and its trials stay in the prior N; a trial record supersedes nothing. Two re-runs
    of one id are refused, never one picked."""
    out: dict[str, str] = {}
    for s in states:
        original = s.get("rerun_of")
        if s.get("trial") is True or not isinstance(original, str):
            continue
        if original in out:
            raise PrecheckError(
                f"two re-runs supersede pre-check {original!r}: {out[original]!r}, {s.get('precheck_id')!r}"
            )
        out[original] = str(s.get("precheck_id"))
    return out


def area_evidence(states: Sequence[Mapping[str, object]], area: str, numbers: AreaNumbers) -> AreaEvidence:
    """ADR-072 decision 3 for a combination area (ADR-073 decision 6): the registered pre-checks that judged a
    combination of this area are its batches; the ones that passed the gate its R0 candidates. A pre-check that
    judged no combination belongs to no area, so no batch of an area is undetermined."""
    mine = [s for s in states if s.get("area") == area and s.get("trial") is not True]
    passed = 0
    for s in mine:
        judgement = s.get("judgement")
        if isinstance(judgement, Mapping) and cast(Mapping[str, object], judgement).get("passed") is True:
            passed += 1
    return AreaEvidence(len(mine), numbers.budget, passed, 0.0, numbers.p_lower, None)


def _cell(value: object, digits: int = 3) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "예" if value else "아니오"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _dict(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _names(value: object) -> str:
    return ", ".join(str(i) for i in _list(value)) or "없음"


def render_report(state: Mapping[str, object]) -> str:
    """The pre-check report (ADR-073 decision 7 and the plan's step 6) from a record of `run_precheck`: every
    ingredient's SR after costs next to its residual SR on both splits, the residual-correlation matrix, the
    combinations, the judgement, the failures, the trial count and the registered predictions against the
    outcome. Reports are written in Korean like the campaign reports."""
    trials = _dict(state.get("trials"))
    kind = "시험 실행(합성 데이터, prior N에 들어가지 않음)" if state.get("trial") else "등록 실행"
    lines = [
        f"# T5 사전 점검 {state.get('precheck_id')}",
        "",
        f"- 종류: {kind}",
        f"- 1단 규칙 {state.get('stage1_rule')}, 선택 기준 {state.get('selection_sr')} SR, "
        f"비용 보정표 {state.get('cost_calibration') or '없음(사전값)'}",
        f"- 잔차 상관 한도 {_cell(state.get('correlation_limit'), 2)}, "
        f"희석 한도 {_cell(state.get('diluted_limit'), 2)}",
        "- 평가 구간: 두 연구 창의 확인 분할(w1, w2)뿐이다. 선택 분할과 holdout은 읽지 않는다.",
        "- 꺼진 날 = 일간 수익률이 정확히 0인 날(포지션도 비용도 없는 날)의 비율.",
        "- 조합의 비용: 재료 사이에 상계되지 않고(과대), 규칙 결합기가 비중을 옮기는 비용은 매기지 않는다(과소).",
        "",
        "## 1. 재료 (원래 SR과 잔차 SR, 일 단위)",
        "",
        "| 재료 | 정보원 | 구간 | 비용 전 SR | 비용 후 SR | 잔차 SR | 손익분기 비용 배수 | 꺼진 날 | "
        "이웃 SR(비용 후) | 자격 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    ingredients = [_dict(i) for i in _list(state.get("ingredients"))]
    for ing in ingredients:
        windows = _dict(ing.get("windows"))
        for w in WINDOWS:
            run = _dict(windows.get(w))
            around = ", ".join(
                f"{_dict(n).get('label')} {_cell(_dict(_dict(_dict(n).get('windows')).get(w)).get('sr_net'))}"
                for n in _list(ing.get("neighbours"))
            )
            lines.append(
                f"| {ing.get('id')} | {ing.get('source')} | {w} | {_cell(run.get('sr_gross'))} | "
                f"{_cell(run.get('sr_net'))} | {_cell(run.get('sr_residual'))} | "
                f"{_cell(run.get('breakeven_cost_multiple'), 2)} | {_cell(run.get('off_day_share'), 2)} | "
                f"{around or '-'} | {_cell(ing.get('eligible'))} |"
            )
    for ing in ingredients:
        lines += [f"- {ing.get('id')}: 없는 이웃 {missing}" for missing in _list(ing.get("missing_neighbours"))]
        if not ing.get("eligible"):
            lines.append(f"- {ing.get('id')}: 자격 없음. {'; '.join(str(r) for r in _list(ing.get('reasons')))}")
    correlation = _dict(state.get("correlation"))
    ids = [str(i) for i in _list(correlation.get("ids"))]
    lines += ["", "## 2. 잔차 일간 손익의 쌍별 상관 (두 확인 분할, 새 평가 아님)", ""]
    lines += ["| | " + " | ".join(ids) + " |", "|---" * (len(ids) + 1) + "|"]
    for name, row in zip(ids, _list(correlation.get("matrix")), strict=False):
        lines.append(f"| {name} | " + " | ".join(_cell(v, 2) for v in _list(row)) + " |")
    selection = _dict(state.get("selection"))
    lines += [
        "",
        "## 3. 조합 구성 (결과 전에 고정된 규칙: 등록 순서, 정보원당 하나, 고른 재료와의 상관이 한도 이하)",
        "",
        f"- 고른 재료: {_names(selection.get('chosen'))}",
        f"- 자격 없음: {_names(selection.get('ineligible'))}",
        f"- 같은 정보원이라 빠짐: {_names(selection.get('same_source'))}",
        f"- 상관 한도로 빠짐: {_names(selection.get('correlated'))}",
        "",
        "## 4. 조합",
        "",
        "| 결합기 | 자기(w2) SR | 교차(w1) SR | 결합 SR | 결합 일수 | 꺼진 재료의 평균 비중 |",
        "|---|---|---|---|---|---|",
    ]
    for combo in (_dict(c) for c in _list(state.get("combinations"))):
        own, cross = _dict(combo.get("own")), _dict(combo.get("cross"))
        lines.append(
            f"| {_dict(combo.get('combiner')).get('kind')} | {_cell(own.get('sr_net'))} | "
            f"{_cell(cross.get('sr_net'))} | {_cell(combo.get('pooled_sr'))} | {_cell(combo.get('pooled_days'))} | "
            f"{_cell(combo.get('off_weight'), 2)} |"
        )
    judgement = _dict(state.get("judgement"))
    lines += ["", "## 5. 판정 (조합을 하나의 S3처럼)", ""]
    if judgement:
        lines += [
            f"- 판정 대상 결합기: {judgement.get('combiner')} (같은 비중이 기본, 다른 결합기는 결합 SR이 더 클 때만)",
            f"- 자기 SR {_cell(judgement.get('own_sr'))}, 교차 SR {_cell(judgement.get('cross_sr'))}, "
            f"결합 SR {_cell(judgement.get('pooled_sr'))} "
            f"(원래 {_cell(judgement.get('pooled_sr_raw'))}, 잔차 {_cell(judgement.get('pooled_sr_residual'))})",
            f"- 문턱 {_cell(judgement.get('bar'))} = 규칙 {judgement.get('rule')}, N {judgement.get('pooled_n')}, "
            f"{judgement.get('pooled_days')}일",
            f"- 결과: {'통과(후보)' if judgement.get('passed') else '미달'} ({judgement.get('cause')}), "
            f"S3 trial {judgement.get('s3_trial_id')} (교차 {judgement.get('s3_cross_trial_id')}), "
            f"영역 {state.get('area')}",
            "- 결합기는 모두 reference trial로 평가하고, 판정된 조합만 같은 spec을 S3로 한 번 더 평가한다"
            "(결과가 같아야 한다. 판정되지 않은 결합기는 제출 경로에 오르지 않는다).",
            "- 이 도구는 검증기에 제출하지 않는다.",
        ]
    else:
        lines.append("- 조합을 만들지 못해 판정하지 않았다.")
    lines += ["", "## 6. 실패 기록", ""]
    failed = [_dict(f) for f in _list(state.get("failures"))]
    lines += [f"- {f.get('type')} ({f.get('subject')}): {f.get('detail')}" for f in failed] or ["- 없음"]
    predictions = _dict(state.get("predictions"))
    predicted = _dict(predictions.get("eligible"))
    lines += [
        "",
        "## 7. trial 회계",
        "",
        f"- spec 단위 {trials.get('spec_units')} (상한 {trials.get('cap')}), 장부 줄 {trials.get('ledger_rows')} "
        "(spec마다 두 확인 분할, 판정된 조합의 S3 두 줄 포함)",
        f"- 이전 N {trials.get('prior_n')} + 이번 {trials.get('spec_units')} = 판정 N {trials.get('pooled_n')}",
        f"- 이후 캠페인의 prior N에 더해지는 수: {trials.get(PRECHECK_PRIOR)}",
        "",
        "## 8. 사전 예측 대비",
        "",
        "| 대상 | 예측 확률 | 결과 |",
        "|---|---|---|",
    ]
    lines += [
        f"| {ing.get('id')} 자격 | {_cell(predicted.get(str(ing.get('id'))), 2)} | {_cell(ing.get('eligible'))} |"
        for ing in ingredients
    ]
    outcome = _cell(judgement.get("passed")) if judgement else "판정 없음"
    lines.append(f"| 조합의 1단 통과 | {_cell(predictions.get('r0'), 2)} | {outcome} |")
    return "\n".join(lines) + "\n"
