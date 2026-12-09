"""ADR-079 (F1b): the selection rule of a 1d rule cell that combines its best signal points.

The structure axes are fixed at the reference structure (`strategy.space.reference_struct`); every point of the
signal grid (`strategy.space.signal_grid`) goes through S1 and S2 on the fit part of selection (the first 75 %;
the last 25 % is the bandit's, as in the current funnel). Of the points with mean gross exposure >= the minimum,
the F1B_TOP best by S2 SR (ties: the earlier grid point) are combined with equal weights into ONE spec of the cell's
family (`strategy.spec.combination`), which is the batch's one S3 on the confirmation split. One point is sent as
itself. S1 and S2 are not judged, so the pooled N grows by the same 2 per batch as under the funnel (ADR-079
decision 4). A combination whose confirmation pnl is flat on more than F1B_DILUTION_LIMIT of its days is not a
candidate (cause `sparse`, decision 2); there is no correlation gate (decision 2).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from quant_research.backtest.panel import Panel
from quant_research.backtest.run import RunConfig, RunOutcome, experiment_config, run_backtest, unblob
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import Stage, TrialLedger, TrialOrigin, experiment_key
from quant_research.search.campaign import BatchSummary
from quant_research.search.cost_model import spec_ops
from quant_research.search.optimizers import FixedSearcher
from quant_research.search.pipeline import (
    SearchBudget,
    SearchResult,
    existing_trial,
    outcome_from_trial,
    point_json,
    run_family_search,
    split_for_reward,
)
from quant_research.search.residual import sr_of
from quant_research.search.s1 import S1Config
from quant_research.search.s2_stage import S2Scored, s2_engine_config
from quant_research.strategy.space import Point, build_point, signal_grid, space_of
from quant_research.strategy.spec import Combiner, StrategySpec, combination

F64 = NDArray[np.float64]

F1B_TOP = 5  # ADR-079 decision 1
F1B_DILUTION_LIMIT = 0.5  # ADR-079 decision 2: flat on more than this share of confirmation days -> not a candidate
F1B_TIMEFRAMES = ("1d",)  # ADR-079 (user decision 2026-12-09): the reference sizing exists on 1d spaces only
F1B_REWARD_SPLIT = 0.25  # the bandit's share of selection, as `pipeline.run_family_search`


def applies(timeframe: str, *, model: bool) -> bool:
    """Whether a cell is selected by F1b under `selection_rule = "f1b"`: 1d rule cells. Every other cell keeps the
    funnel (model cells are not searched; other timeframes have no registered reference sizing)."""
    return not model and timeframe in F1B_TIMEFRAMES


def member_order(rows: Sequence[tuple[int, float, float]], *, min_exposure: float, top: int = F1B_TOP) -> list[int]:
    """The grid indices to combine, best first. `rows` = (grid index, S2 SR, mean gross exposure) of the done S2
    runs. A point below the exposure floor or without a finite SR is never a member; ties go to the earlier point."""
    ok = [(i, sr) for i, sr, exposure in rows if exposure >= min_exposure and math.isfinite(sr)]
    return [i for i, _sr in sorted(ok, key=lambda r: (-r[1], r[0]))[:top]]


def off_day_share(pnl: F64) -> float | None:
    """Share of days with exactly zero pnl (the combination was out of the market); None without days."""
    return None if pnl.shape[0] == 0 else float(np.count_nonzero(pnl == 0.0)) / pnl.shape[0]


def diluted(share: float | None, limit: float = F1B_DILUTION_LIMIT) -> bool:
    return share is not None and share > limit


def daily_pnl(ledger: TrialLedger, trial_id: int) -> F64:
    row = ledger.store.conn.execute("select pnl_daily from backtest_run where trial_id = ?", (trial_id,)).fetchone()
    return unblob(bytes(row[0])) if row is not None and row[0] is not None else np.zeros(0)


@dataclass(frozen=True, slots=True)
class F1bPick:
    """What F1b chose and how its one S3 went (None fields: nothing was exposed / no S3 ran)."""

    members: tuple[Point, ...]
    member_s2: tuple[int, ...]  # the members' S2 trial ids
    spec: StrategySpec | None  # the combination (or the one point's spec)
    s3: RunOutcome | None
    selection_sr: float | None  # SR of the members' mean S2 pnl (the combined selection score)
    off_share: float | None  # of the S3 confirmation pnl
    diluted: bool


def f1b_spec(members: Sequence[StrategySpec]) -> StrategySpec:
    """One member is sent as itself; 2..F1B_TOP members as an equal-weight combination of their own family."""
    if not members:
        raise ValueError("F1b needs at least one member")
    if len(members) == 1:
        return members[0]
    return combination(tuple(members), Combiner(kind="equal"), family=members[0].family)


def _mean_pnl(ledger: TrialLedger, trials: Sequence[int]) -> F64:
    rows = [daily_pnl(ledger, t) for t in trials]
    n = min((r.shape[0] for r in rows), default=0)
    if n == 0:
        return np.zeros(0)
    return np.asarray(np.mean(np.stack([r[:n] for r in rows]), axis=0), dtype=np.float64)


def run_f1b_search(
    ledger: TrialLedger,
    family: str,
    *,
    selection: Panel,
    confirmation: Panel,
    catalog: Catalog,
    config: Mapping[str, object],
    s1: S1Config,
    seed: int,
    fold: str,
    min_exposure: float,
    s2_config: RunConfig | None = None,
    s3_config: RunConfig | None = None,
    origin: TrialOrigin | None = None,
) -> tuple[SearchResult, F1bPick]:
    """One F1b batch of the space `family`: S1 / S2 of the whole signal grid on the fit part of selection, the
    combination's S3 on `confirmation`, its reward run on the last part of selection. Every evaluation is a trial;
    S3 and the reward run are reused on a replayed batch, as in the funnel."""
    space = space_of(family)
    grid = signal_grid(space)
    index = {p: i for i, p in enumerate(grid)}
    fit, reward_panel = split_for_reward(selection, F1B_REWARD_SPLIT)
    budget = SearchBudget(
        s1_count=len(grid),
        top_k=len(grid),
        promote_rate=1.0,  # every grid point reaches S2, whatever its S1 score
        s3_top=0,  # the S3 is the combination's, below
        s3_random_rate=0.0,
        min_s3_exposure=0.0,
        min_s1_exposure=0.0,
    )
    s2cfg = s2_config or RunConfig(engine="vector", seed=seed)
    s3cfg = s3_config or RunConfig(engine="event", seed=seed)
    result = run_family_search(
        ledger,
        family,
        FixedSearcher(space, grid),
        selection=fit,
        confirmation=None,
        catalog=catalog,
        config=config,
        s1=s1,
        budget=budget,
        seed=seed,
        fold=fold,
        origin=origin,
        s2_config=s2cfg,
        s3_config=s3cfg,
    )
    done: dict[int, S2Scored] = {}
    for s in result.s2:
        if s.outcome.status == "done":
            done[index[s.source.candidate.point]] = s
    rows = [
        (i, _metric(s.outcome.metrics, "sr_daily"), _metric(s.outcome.metrics, "gross_exposure", 0.0))
        for i, s in done.items()
    ]
    order = member_order(rows, min_exposure=min_exposure)
    if not order:
        return result, F1bPick((), (), None, None, None, None, False)
    members = tuple(grid[i] for i in order)
    member_s2 = tuple(done[i].outcome.trial_id for i in order)
    spec = f1b_spec([build_point(space, p) for p in members])
    tags: dict[str, object] = {
        "selection_rule": "f1b",
        "members": [point_json(p) for p in members],
        "s2_trial_ids": list(member_s2),
        "rows": confirmation.frame.height,
        "ops": spec_ops(spec),
    }
    if len(members) == 1:
        tags["point"] = point_json(members[0])
    s3 = _reused_or_run(ledger, spec, confirmation, catalog, s3cfg, stage="S3", fold=fold, origin=origin, tags=tags)
    result.s3 = [s3]
    vfold = f"{fold}:val"
    vtags = {**tags, "purpose": "bandit_reward", "rows": reward_panel.frame.height}
    result.validation = _reused_or_run(
        ledger,
        spec,
        reward_panel,
        catalog,
        s2_engine_config(spec, s2cfg),
        stage="S2",
        fold=vfold,
        origin=origin,
        tags=vtags,
    )
    share = off_day_share(daily_pnl(ledger, s3.trial_id)) if s3.status == "done" else None
    pick = F1bPick(members, member_s2, spec, s3, sr_of(_mean_pnl(ledger, member_s2)), share, diluted(share))
    return result, pick


def _metric(metrics: Mapping[str, object], key: str, missing: float = -math.inf) -> float:
    v = metrics.get(key)
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(float(v)) else missing


def _reused_or_run(
    ledger: TrialLedger,
    spec: StrategySpec,
    panel: Panel,
    catalog: Catalog,
    cfg: RunConfig,
    *,
    stage: Stage,
    fold: str,
    origin: TrialOrigin | None,
    tags: dict[str, object],
) -> RunOutcome:
    h, conf = experiment_config(spec, panel, catalog, cfg)
    prior = existing_trial(ledger, experiment_key(h, conf), stage, fold)
    if prior is not None:
        return outcome_from_trial(ledger, prior)
    return run_backtest(spec, panel, catalog, ledger, cfg, stage=stage, fold=fold, origin=origin, tags=tags)


def summarize_f1b(
    result: SearchResult,
    pick: F1bPick,
    *,
    min_exposure: float,
    s3_threshold: float = 0.0,
    capital: float = 10_000.0,
) -> BatchSummary:
    """The batch reduced to the cause rules' numbers, as `campaign_runner.summarize` does for the funnel: the
    "best S2" numbers are the combination's on selection (its SR = the members' mean S2 pnl; total return, costs,
    exposure and funding = the members' means), its S3 is the combination's own."""
    finite = [s for s in result.s1 if math.isfinite(s.result.score())]
    done = [s.outcome for s in result.s2 if s.outcome.status == "done"]
    chosen = set(pick.member_s2)
    members = [o for o in done if o.trial_id in chosen]
    exposed = sum(1 for o in done if _metric(o.metrics, "gross_exposure", 0.0) >= min_exposure)

    def mean(key: str) -> float | None:
        values = [_metric(o.metrics, key, math.nan) for o in members]
        values = [v for v in values if math.isfinite(v)]
        return float(np.mean(values)) if values else None

    costs, funding = mean("costs"), mean("funding")
    s3 = pick.s3 if pick.s3 is not None and pick.s3.status == "done" else None
    s3_sr = None if s3 is None else _metric(s3.metrics, "sr_daily", math.nan)
    return BatchSummary(
        s1_scored=len(result.s1),
        s1_finite=len(finite),
        s2_done=len(done),
        s2_exposed=exposed,
        best_sr_net=pick.selection_sr,
        best_total_return=mean("total_return"),
        best_cost_fraction=None if costs is None else costs / capital,
        best_gross_exposure=mean("gross_exposure"),
        s3_sr=None if s3_sr is None or not math.isfinite(s3_sr) else s3_sr,
        data_missing=(),
        s3_threshold=s3_threshold,
        s3_trial_id=None if s3 is None else s3.trial_id,
        best_funding_fraction=None if funding is None else funding / capital,
        f1b_members=len(pick.members),
        combo_off_share=pick.off_share,
        diluted=pick.diluted,
    )
