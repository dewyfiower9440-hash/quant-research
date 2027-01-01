"""Campaign driver (v2.2 B7, D8): runs cells chosen by `search/campaign.py` through the search pipeline.

I/O stays at the edges: the caller injects the panel provider (one (selection, confirmation) pair per cell),
the resource gate, the time budget, the stop check and the state persister; the driver only orchestrates. Every
batch's fold is `<run>:<cell>:<pull>` and its seeds are derived from (campaign seed, cell, pull), so a batch
interrupted before its state was saved repeats with the same proposals and the pipeline reuses its finished trials.

Candidate rule (ADR-049 decision 3): the best S3-eligible S2 survivor's own S3 must be positive, the same spec's S3
on the other research window's confirmation split must be positive too, and the SR of both splits' daily pnl joined
must beat the expected maximum SR under the null of every S3 judged on the two splits, earlier campaigns included
(Bailey-LdP, variance 1 / pooled days), so a campaign that tries many cells does not turn noise into validator
queries. The own-window bar (`s3_threshold`) is still computed and stored with the batch, for reports only. The
bandit's reward is the batch's validation-split SR (A4) floored at 0, not per second (a replayed batch costs almost
nothing). ADR-085 C1 (`CampaignConfig.cross_span = "evaluation"`, off by default, not registered): the cross S3 runs
on the other window's whole evaluation span instead of its confirmation split (`evaluation_span`, a `cross_panels`
provider); the rule, the pooling and the N are the same, and the bar's variance is 1 / the days that were pooled.

Space version 3 (ADR-051..055, campaign c2): the capped spaces `family@tf/v3` with a three-month warm-up
(`SplitRule.of(3)`), funding required on every panel a cell is judged on, model cells (`combo`, `ridge`: fixed
points whose weights are fitted on the first 75 % of selection and compared on the rest) and regime-gated cells
(`<family>~regime`). A (family, timeframe) without a v3 space ends as `infeasible` without a panel or a trial."""

from __future__ import annotations

import math
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from statistics import NormalDist
from typing import Literal, cast

import numpy as np
import structlog
from numpy.typing import NDArray

from quant_research.backtest.cost_calibration import CostCalibration
from quant_research.backtest.costs import CostModel
from quant_research.backtest.panel import Panel, slice_panel
from quant_research.backtest.panel_store import Window
from quant_research.backtest.run import Engine, FundingMode, RunConfig, experiment_config, run_backtest, unblob
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger, experiment_key
from quant_research.search.bandit import BanditPrior, FamilyBandit
from quant_research.search.campaign import (
    WINDOWS,
    Availability,
    BatchSummary,
    CampaignState,
    CauseCode,
    Cell,
    choice_count,
    classify,
    is_prefixed,
    next_round,
)
from quant_research.search.cost_model import spec_ops
from quant_research.search.f1b import F1bPick, run_f1b_search, summarize_f1b
from quant_research.search.f1b import applies as f1b_applies
from quant_research.search.model_cells import RIDGE_ALPHAS, check_terms, model_points
from quant_research.search.multiplicity import expected_max_sr, s3_power_table
from quant_research.search.optimizers import FixedSearcher, RandomSearcher, Searcher
from quant_research.search.pipeline import (
    DATA_COLUMNS,
    SearchBudget,
    SearchResult,
    existing_trial,
    missing_inputs,
    outcome_from_trial,
    point_json,
    run_family_search,
    split_for_reward,
)
from quant_research.search.prefixed import (
    BUNDLE_ID,
    MAX_BUNDLES,
    PrefixedBundle,
    bundle_id_of,
    bundle_spec,
    bundles_of,
    registered,
)
from quant_research.search.residual import sr_of
from quant_research.search.s1 import S1Config
from quant_research.strategy.space import (
    INFEASIBLE_V3,
    SPACE_V3_SUFFIX,
    SPACE_V4_SUFFIX,
    SPACE_V5_SUFFIX,
    Point,
    Space,
    build_point,
    space_of,
)
from quant_research.strategy.spec import StrategySpec
from quant_research.strategy.templates import MODEL_FAMILIES, base_family

F64 = NDArray[np.float64]
log = structlog.get_logger(__name__)
S1_HORIZON_BARS: dict[str, int] = {"1h": 24, "4h": 6, "1d": 5}  # about one day, one day, one week ahead
# Warm-up rows a split keeps before its first evaluated decision. It bounds what a spec may need: the longest v2
# lookback (720) + smoothing + volatility windows, and since v2.4 the regime gates (1,110 bars on 1h); the
# validator's holdout panel keeps the same number (tools/run_validator.py). An invariant test pins it against
# every v3 and regime space.
MAX_WARMUP_BARS = 1_200
# "n_cap" (ADR-072 decision 1): the next batch's pooled N would pass the cap; a human reviews before more batches
Status = Literal["exhausted", "budget", "stopped", "gate", "waiting_data", "n_cap"]
NRule = Literal["raw", "cell"]
# T1 design §B.1 (confirmed 2026-12-04): R0 = the ADR-049 bar; R1 / R2 fix the N of the same best-of-N bar (v3.1
# §5.1 improvement 1). The FDR rules R3 / R4 were left out (an online FDR is stricter than R0 at this N).
Stage1Rule = Literal["r0", "r1", "r2"]
STAGE1_FIXED_N: dict[str, int] = {"r1": 110, "r2": 50}
SelectionSR = Literal["raw", "residual"]
SR_METRIC: dict[str, str] = {"raw": "sr_daily", "residual": "sr_residual_daily"}
# ADR-079: "funnel" = S1 sample -> promotion -> S2 -> the best S2's S3 (every campaign before); "f1b" = the 1d rule
# cells combine the top of their whole signal grid at the reference structure (`search.f1b`)
SelectionRule = Literal["funnel", "f1b"]
UniverseVersion = Literal[
    "v1", "v2", "v3"
]  # c3reg, univ3: rule pit_top100.v1 / .v2 / .v3 (`catalog.universe_load.UNIVERSE_RULES`)
# ADR-085 C1 (powerplan P4a): what the cross S3 runs on. "confirmation" = the other window's confirmation split
# (ADR-049 decision 3, every campaign before); "evaluation" = the other window's whole evaluation span
# (`evaluation_span`: selection start to window end). Selection, the own S3, the pooling and the N are the same
CrossSpan = Literal["confirmation", "evaluation"]
# ADR-085 A3: what a ridge batch adds to N. "s3" = its judged S3 runs (every campaign before); "candidates" = also
# the number of points compared at S2 when there were two or more (a hyperparameter chosen on the selection window)
ModelChoiceN = Literal["s3", "candidates"]
RIDGE_SPACE_FAMILY = "ridge"  # the model family the A3 settings belong to


@dataclass(frozen=True, slots=True)
class Rounds:
    """ADR-049 rounds: the pre-registered grid groups, the research coverage (read when a round is computed) and a
    hook run before a round starts (the caller drops its in-process panel cache: reopened cells need new panels)."""

    groups: Sequence[Sequence[Cell]]
    available: Callable[[], Availability]
    on_start: Callable[[], None] = lambda: None


@dataclass(frozen=True, slots=True)
class CampaignConfig:
    seed: int = 0
    s1_count: int = 60
    top_k: int = 5
    promote_rate: float = 0.05
    s3_top: int = 1
    s3_random_rate: float = 0.05
    min_exposure: float = 0.05  # ADR-042's verdict precondition, also the S3 eligibility (B5)
    max_batches: int | None = None
    # 3: the capped spaces of ADR-051 (`family@timeframe/v3`); 4: those with the portfolio-level volatility
    # target of ADR-059 (`.../v4`), everything else as in 3
    space_version: int = 2
    n_rule: NRule = "raw"  # ADR-058 re-examination: "cell" counts cell pairs, not every judged S3
    stage1_rule: Stage1Rule = "r0"  # T1-1: the bar a candidate must clear (R1 / R2: fixed N)
    first_pull_all: bool = False  # v2.5 N06: every eligible cell of a round gets a batch before any second one
    selection_sr: SelectionSR = "raw"  # ADR-057 (T1-3): "residual" selects and judges by the residual SR
    # ADR-070 decision 1: S1 points below this exposure proxy are not promoted to S2 (0 = off, the switch's value
    # when on is 0.05); a default value is left out of `identity()`, so earlier campaigns resume
    min_s1_exposure: float = 0.0
    # ADR-072 decisions 1 and 2 (None = off, the behaviour of before; left out of `identity()` then): no batch starts
    # whose pooled N would pass `n_cap`; with `family_budget` (the factor 1.5 of decision 2) an area stops being
    # picked once it used factor x its equal share of the batches the cap allows
    n_cap: int | None = None
    family_budget: float | None = None
    selection_rule: SelectionRule = "funnel"  # ADR-079; the default is left out of `identity()`
    # c3reg: the universe rule the panels are drawn from (v1 = `binance.um.pit_top100.v1`, v2 = without the
    # non-crypto products, `catalog.universe_v2`); v1 is left out of `identity()`, so c1 / c2 resume on v1
    universe: UniverseVersion = "v1"
    # P1a: (found, planted) of the harness's z 4 recovery the campaign states its absences with (ADR-072 decision
    # 3). None is left out of `identity()` (c1 / c2 resume); a value is part of it, as a JSON list. c3 ran with
    # 2/60 outside the identity and is closed (ADR-082 addendum 4): its state file resumes only without a value
    harness_recovery: tuple[int, int] | None = None
    # ADR-085 C1: the span of the cross S3; the default is left out of `identity()` (c1 / c2 / c3 resume), another
    # value is part of it, so a run never resumes under the other span. "evaluation" needs a `cross_panels` provider
    cross_span: CrossSpan = "confirmation"
    # ADR-085 A2: the ids of the pre-fixed bundles (`search.prefixed`) this campaign runs as cells `a2.<id>`. Empty
    # is left out of `identity()` (every campaign before resumes); otherwise the sorted ids are part of it. Whether
    # an id is registered is checked where the registry is known (`run_campaign` / `run_batch`, before any batch)
    prefixed: tuple[str, ...] = ()
    # ADR-085 A3: the ridge cell's settings (the combination cell reads none of them). Each default is left out of
    # `identity()` (every campaign before resumes); another value is part of it.
    # the alphas whose points compete in a ridge batch, in this order (ADR-054's three); one alpha = one test
    ridge_alphas: tuple[float, ...] = RIDGE_ALPHAS
    # "s3": N counts the judged S3 runs (every campaign before). "candidates": a ridge batch in which two or more
    # points were compared at S2 also adds that number of points (`BatchSummary.choice_n`), to its own bars and
    # to every later one
    model_choice_n: ModelChoiceN = "s3"
    # the features of the ridge fit, a subset of its 13 registered terms (`templates.model_term_names("ridge")`);
    # None = all 13 and the specs of before. The left-out terms get weight 0 and are not in the spec
    model_terms: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        given = cast(object, self.ridge_alphas)  # boundary: a list read back from JSON or a caller's literal
        if not isinstance(given, list | tuple):
            raise ValueError(f"ridge_alphas: a tuple of numbers, got {given!r}")
        parts = cast(Sequence[object], given)
        if any(isinstance(a, bool) or not isinstance(a, int | float) for a in parts):
            raise ValueError(f"ridge_alphas: every alpha must be a number, got {list(parts)}")
        alphas = tuple(float(cast(float, a)) for a in parts)
        object.__setattr__(self, "ridge_alphas", alphas)  # one form whatever was given: a tuple of floats
        if not alphas or not all(math.isfinite(a) and a > 0.0 for a in alphas):
            raise ValueError(f"ridge_alphas: one or more alphas, each finite and > 0, got {list(alphas)}")
        if len({f"{a:g}" for a in alphas}) != len(alphas):
            # `model_cells.ridge_points` records each alpha's weights under f"{alpha:g}": two that print alike
            # (equal ones among them) would share one record
            raise ValueError(f"ridge_alphas: every alpha must print differently under ':g', got {list(alphas)}")
        if self.model_choice_n not in ("s3", "candidates"):
            raise ValueError(f"model_choice_n must be 's3' or 'candidates', got {self.model_choice_n!r}")
        if self.model_choice_n == "candidates" and self.n_rule == "cell":
            raise ValueError(
                "model_choice_n 'candidates' adds to the raw N (n_rule 'raw'), not to the cell rule's pairs"
            )
        if self.model_terms is not None:
            check_terms(RIDGE_SPACE_FAMILY, self.model_terms, what="model_terms")
        if bad := [i for i in self.prefixed if not BUNDLE_ID.fullmatch(i)]:
            raise ValueError(f"prefixed: bundle ids must match {BUNDLE_ID.pattern}, got {bad}")
        if len(set(self.prefixed)) != len(self.prefixed) or len(self.prefixed) > MAX_BUNDLES:
            raise ValueError(f"prefixed: at most {MAX_BUNDLES} different bundle ids, got {list(self.prefixed)}")
        if self.prefixed and self.n_rule == "cell":
            raise ValueError("prefixed: a pre-fixed bundle is judged under the raw N (n_rule 'raw'), not the cell rule")
        if self.cross_span not in ("confirmation", "evaluation"):
            raise ValueError(f"cross_span must be 'confirmation' or 'evaluation', got {self.cross_span!r}")
        if self.harness_recovery is not None:
            found, planted = self.harness_recovery
            if not 0 < found <= planted:
                raise ValueError(f"harness_recovery: 0 < found <= planted, got {self.harness_recovery!r}")
        if self.universe not in ("v1", "v2", "v3"):
            raise ValueError(f"universe must be 'v1', 'v2' or 'v3', got {self.universe!r}")
        if not (math.isfinite(self.min_s1_exposure) and self.min_s1_exposure >= 0.0):
            raise ValueError(f"min_s1_exposure must be finite and >= 0, got {self.min_s1_exposure}")
        if self.n_cap is not None and self.n_cap < 1:
            raise ValueError(f"n_cap must be >= 1, got {self.n_cap}")
        if self.family_budget is not None:
            if not (math.isfinite(self.family_budget) and self.family_budget > 0.0):
                raise ValueError(f"family_budget must be finite and > 0, got {self.family_budget}")
            if self.n_cap is None:
                raise ValueError("family_budget shares the batches an n_cap allows: set n_cap too")
        if self.space_version not in (2, 3, 4, 5):  # 5: ADR-061 (`.../v5`)
            raise ValueError(f"space_version must be 2, 3, 4 or 5, got {self.space_version}")
        if self.n_rule not in ("raw", "cell"):
            raise ValueError(f"n_rule must be 'raw' or 'cell', got {self.n_rule!r}")
        if self.stage1_rule not in ("r0", "r1", "r2"):
            raise ValueError(f"stage1_rule must be 'r0', 'r1' or 'r2', got {self.stage1_rule!r}")
        if self.selection_sr not in ("raw", "residual"):
            raise ValueError(f"selection_sr must be 'raw' or 'residual', got {self.selection_sr!r}")
        if self.stage1_rule != "r0" and self.n_rule == "cell":
            raise ValueError("a fixed-N stage1_rule has no cell-rule counterpart: use n_rule 'raw'")
        if self.selection_rule not in ("funnel", "f1b"):
            raise ValueError(f"selection_rule must be 'funnel' or 'f1b', got {self.selection_rule!r}")
        if self.selection_rule == "f1b" and self.space_version != 5:
            raise ValueError("selection_rule 'f1b' runs on the space_version 5 spaces (ADR-079)")
        if self.selection_rule == "f1b" and self.selection_sr != "raw":
            raise ValueError("selection_rule 'f1b' ranks and judges by the raw SR (ADR-079): use selection_sr 'raw'")

    def identity(self) -> dict[str, object]:
        """What defines the batches' proposals and evaluations (a resumed campaign must keep it)."""
        out = asdict(self)
        out.pop("max_batches")
        if self.space_version == 2:  # campaigns saved before ADR-051 have no such key and must still resume
            out.pop("space_version")
        if self.n_rule == "raw":  # likewise for the campaigns saved before ADR-058 was re-examined
            out.pop("n_rule")
        if self.stage1_rule == "r0":  # and for those saved before the T1 stage-1 rule switch
            out.pop("stage1_rule")
        if not self.first_pull_all:
            out.pop("first_pull_all")
        if self.selection_sr == "raw":
            out.pop("selection_sr")
        if self.min_s1_exposure == 0.0:
            out.pop("min_s1_exposure")
        if self.n_cap is None:
            out.pop("n_cap")
        if self.family_budget is None:
            out.pop("family_budget")
        if self.selection_rule == "funnel":
            out.pop("selection_rule")
        if self.universe == "v1":
            out.pop("universe")
        if self.harness_recovery is None:
            out.pop("harness_recovery")
        else:  # a list, as a saved identity read back from JSON has it
            out["harness_recovery"] = list(self.harness_recovery)
        if self.cross_span == "confirmation":
            out.pop("cross_span")
        if not self.prefixed:
            out.pop("prefixed")
        else:  # the set of bundles, as a JSON list (the order they are named in is not a setting)
            out["prefixed"] = sorted(self.prefixed)
        if self.ridge_alphas == RIDGE_ALPHAS:
            out.pop("ridge_alphas")
        else:  # a JSON list, in the order given (the order of the points)
            out["ridge_alphas"] = list(self.ridge_alphas)
        if self.model_choice_n == "s3":
            out.pop("model_choice_n")
        if self.model_terms is None:
            out.pop("model_terms")
        else:  # the set of features in their registered order (the order they are named in is not a setting)
            out["model_terms"] = list(check_terms(RIDGE_SPACE_FAMILY, self.model_terms, what="model_terms"))
        return out


def space_name(cell: Cell, version: int) -> str:
    """The registered space of a cell under a space version (model cells exist from version 3 on)."""
    if version < 3 and cell.family in MODEL_FAMILIES:
        raise ValueError(f"{cell.key}: model cells need space version 3 or later (ADR-053)")
    return cell.space + {3: SPACE_V3_SUFFIX, 4: SPACE_V4_SUFFIX, 5: SPACE_V5_SUFFIX}.get(version, "")


MODEL_VALIDATION_SHARE = 0.25  # the last quarter of selection: where a model cell's points compete


def is_model(cell: Cell) -> bool:
    """ADR-053: a cell whose family combines other families' signals (fixed points, no search)."""
    return cell.family in MODEL_FAMILIES


def infeasible(cell: Cell, version: int) -> bool:
    """ADR-051: the cell's (family, timeframe) has no v3 space (an axis starts beyond the lookback cap)."""
    return version >= 3 and f"{base_family(cell.family)}@{cell.timeframe}" in INFEASIBLE_V3


@dataclass(frozen=True, slots=True)
class CampaignOutcome:
    status: Status
    batches: int  # batches run in this call
    reason: str = ""


PanelProvider = Callable[[Cell], tuple[Panel, Panel]]
# ADR-085 C1: the panel the cross S3 of a batch runs on when `cross_span` is "evaluation": called with the cell of
# the OTHER window, it returns that window's evaluation span (`evaluation_span`)
CrossPanels = Callable[[Cell], Panel]


def cross_provider(config: CampaignConfig, cross_panels: CrossPanels | None) -> CrossPanels | None:
    """The provider the cross step uses: None under the default span (the pair provider's confirmation split, also
    when a cross provider was handed over), the cross provider under "evaluation". ValueError when that span has
    none: the cross S3 would silently run on the confirmation split."""
    if config.cross_span == "confirmation":
        return None
    if cross_panels is None:
        raise ValueError("cross_span 'evaluation' needs cross_panels (the other window's evaluation span)")
    return cross_panels


FUNDING_DATASET = DATA_COLUMNS["funding"][1]


def missing_data(cell: Cell, panel: Panel, *, require_funding: bool = False) -> tuple[str, ...]:
    """Datasets the cell's family needs that the panel does not cover (pipeline.missing_inputs). With
    `require_funding` (ADR-052, v3 campaigns) every cell also needs the funding rate column and at least one
    settlement: a perpetual backtest without funding cash flows is not judged."""
    family = base_family(cell.family)  # a regime-gated cell reads what its family reads
    if not require_funding:
        return missing_inputs(family, panel)
    missing = missing_inputs(family, panel, also=("funding",))
    if panel.funding.height == 0 and FUNDING_DATASET not in missing:
        missing = (*missing, FUNDING_DATASET)
    return missing


def spec_missing(spec: StrategySpec, panel: Panel, *, require_funding: bool = False) -> tuple[str, ...]:
    """`missing_data` for a cell that is one composite spec (ADR-085 A2): the datasets any ingredient's family needs
    and the panel does not cover, with the same funding rule (as the pre-check's input rule, ADR-073)."""
    also = ("funding",) if require_funding else ()
    parts = spec.components or (spec,)
    missing = [d for part in parts for d in missing_inputs(part.family, panel, also=also)]
    if require_funding and panel.funding.height == 0:
        missing.append(FUNDING_DATASET)
    return tuple(dict.fromkeys(missing))


def bundle_of(cell: Cell, config: CampaignConfig, bundles: Sequence[PrefixedBundle] | None) -> PrefixedBundle:
    """The bundle a cell `a2.<id>` runs (ADR-085 A2). ValueError unless the campaign names the id
    (`CampaignConfig.prefixed`), the id is registered (`bundles`: another registry than REGISTERED_BUNDLES) and the
    cell is the bundle's one cell: its timeframe, top-M and window (the other window is no cell of the bundle)."""
    bundle_id = bundle_id_of(cell.family)
    if bundle_id not in config.prefixed:
        raise ValueError(f"{cell.key}: bundle {bundle_id!r} is not in CampaignConfig.prefixed {list(config.prefixed)}")
    bundle = registered(bundle_id, bundles)
    if (cell.timeframe, cell.top_m, cell.window) != (bundle.timeframe, bundle.top_m, bundle.window):
        raise ValueError(
            f"{cell.key}: bundle {bundle.id} is registered on {bundle.timeframe} top{bundle.top_m} {bundle.window}"
        )
    return bundle


def requires_funding(config: CampaignConfig) -> bool:
    """ADR-052 applies to the campaigns pre-registered after it (space version 3 on); c1 keeps its rule."""
    return config.space_version >= 3


def _number(metrics: Mapping[str, object], key: str) -> float | None:
    value = metrics.get(key)
    return float(value) if isinstance(value, int | float) and math.isfinite(float(value)) else None


def _sr_key(metrics: Mapping[str, object], key: str = "sr_daily") -> float:
    value = _number(metrics, key)
    return -math.inf if value is None else value


def summarize(
    result: SearchResult,
    *,
    min_exposure: float,
    s3_threshold: float = 0.0,
    capital: float = 10_000.0,
    sr_metric: str = "sr_daily",
) -> BatchSummary:
    """The batch reduced to the cause rules' numbers. The best S2 is the S3-eligible one (exposure >= min, as the
    pipeline picks its top S3); its S3 is matched by `s2_trial_id`, so a fidelity sample never decides.
    `sr_metric` "sr_residual_daily" (ADR-057): best and SR fields by the residual SR, the raw ones kept beside."""
    finite = [s for s in result.s1 if math.isfinite(s.result.score())]
    done = [s.outcome for s in result.s2 if s.outcome.status == "done"]
    exposed = [o for o in done if (_number(o.metrics, "gross_exposure") or 0.0) >= min_exposure]
    best = max(exposed, key=lambda o: (_sr_key(o.metrics, sr_metric), -o.trial_id), default=None)
    residual = sr_metric != "sr_daily"
    s3 = None
    if best is not None:
        s3 = next((o for o in result.s3 if o.status == "done" and o.metrics.get("s2_trial_id") == best.trial_id), None)
    costs = None if best is None else _number(best.metrics, "costs")
    funding = None if best is None else _number(best.metrics, "funding")
    return BatchSummary(
        s1_scored=len(result.s1),
        s1_finite=len(finite),
        s2_done=len(done),
        s2_exposed=len(exposed),
        best_sr_net=None if best is None else _number(best.metrics, sr_metric),
        best_total_return=None if best is None else _number(best.metrics, "total_return"),
        best_cost_fraction=None if costs is None else costs / capital,
        best_gross_exposure=None if best is None else _number(best.metrics, "gross_exposure"),
        s3_sr=None if s3 is None else _number(s3.metrics, sr_metric),
        data_missing=(),
        s3_threshold=s3_threshold,
        s3_trial_id=None if s3 is None else s3.trial_id,
        best_funding_fraction=None if funding is None else funding / capital,
        best_sr_net_raw=None if best is None or not residual else _number(best.metrics, "sr_daily"),
        s3_sr_raw=None if s3 is None or not residual else _number(s3.metrics, "sr_daily"),
    )


def _judged(history: Sequence[Mapping[str, object]], window: str) -> int:
    """S3 runs judged on this window's confirmation split: a cell's own S3 in this window, plus the cross S3 of a
    cell of the other window (ADR-049 decision 3 runs it on this split; under ADR-085 C1 on this window's whole
    evaluation span, counted the same: one judged S3). ADR-085 A3: plus the `choice_n` of this window's cells (the
    points a ridge batch compared on this window's selection, under `model_choice_n` "candidates"), whatever
    the batch went on to judge; 0 in every file of before."""
    n = 0
    for h in history:
        summary = h.get("summary")
        if not isinstance(summary, Mapping):
            continue
        s = cast(Mapping[str, object], summary)
        mine = str(h.get("cell", "")).endswith(f"|{window}")
        n += (s.get("s3_sr") is not None) if mine else (s.get("cross_sr") is not None)
        if mine:
            n += choice_count(s)
    return n


def earlier_histories(states: Sequence[CampaignState], own_run: str) -> list[list[dict[str, object]]]:
    """One history per other run id: the longest (histories only grow, so a stale copy such as campaign-c1-old.json
    neither counts a run twice nor replaces its current file and lowers the null N)."""
    best: dict[str, list[dict[str, object]]] = {}
    for s in states:
        if s.run_id != own_run and len(s.history) >= len(best.get(s.run_id, [])):
            best[s.run_id] = s.history
    return list(best.values())


def judged_s3_counts(histories: Sequence[Sequence[Mapping[str, object]]]) -> dict[str, int]:
    """S3 runs judged per research window in earlier campaigns (ADR-049 decision 2: the null N carries over)."""
    out: dict[str, int] = {}
    for window in WINDOWS:
        n = sum(_judged(h, window) for h in histories)
        if n:
            out[window] = n
    return out


def s3_null_threshold(
    history: Sequence[Mapping[str, object]], window: str, confirmation_days: int, *, prior: int = 0, choice_n: int = 0
) -> float:
    """Expected max daily SR under the null of the S3 runs judged on this window's confirmation split so far, this
    one included (N = earlier judged S3, `prior` ones of earlier campaigns among them, + 1; variance ~ 1 / days).
    `choice_n` (ADR-085 A3): the points THIS batch compared, counted with its own trial."""
    return expected_max_sr(prior + _judged(history, window) + 1 + choice_n, 1.0 / max(confirmation_days, 1))


def pooled_null_threshold(
    history: Sequence[Mapping[str, object]], prior: Mapping[str, int], days: int, *, choice_n: int = 0
) -> float:
    """ADR-049 decision 3: expected max daily SR under the null of every S3 judged on the two confirmation splits
    (earlier campaigns included) plus this batch's two (own + cross) and (ADR-085 A3) the `choice_n` points it
    compared; variance ~ 1 / pooled days."""
    return expected_max_sr(pooled_n(history, prior, choice_n=choice_n), 1.0 / max(days, 1))


def stage1_bars(
    history: Sequence[Mapping[str, object]], prior: Mapping[str, int], days: int, *, choice_n: int = 0
) -> dict[str, float]:
    """T1-1: the pooled bar of every stage-1 rule for the next batch (R0 = `pooled_null_threshold`). `choice_n`
    (ADR-085 A3) enters R0's N; the fixed-N rules R1 / R2 have no N to add to."""
    var = 1.0 / max(days, 1)
    bars = {"r0": pooled_null_threshold(history, prior, days, choice_n=choice_n)}
    bars.update({rule: expected_max_sr(n, var) for rule, n in STAGE1_FIXED_N.items()})
    return bars


PRECHECK_PRIOR = "precheck"  # ADR-073 decision 3: the key of the T5 pre-check trials in a `prior` mapping


def pooled_n(history: Sequence[Mapping[str, object]], prior: Mapping[str, int], *, choice_n: int = 0) -> int:
    """The N of the pooled bar for the next batch: every S3 judged on the two splits so far (with the compared
    points of earlier ridge batches, `_judged`), plus its two, plus (ADR-073 decision 3) the trials of the T5
    pre-checks that ran, when `prior` carries them. `choice_n` (ADR-085 A3): the points the batch being judged
    compared itself, in its own N like its own two trials."""
    base = sum(prior.get(w, 0) + _judged(history, w) for w in WINDOWS) + 2 + prior.get(PRECHECK_PRIOR, 0)
    return base + choice_n


def own_choice_bound(cell: Cell, config: CampaignConfig) -> int:
    """ADR-085 A3: the most points a batch of `cell` can add to its own N as compared points: one per alpha for
    a ridge cell under `model_choice_n` "candidates" with two or more alphas, else 0. An upper bound (equal
    points are drawn once and a point may fail S2), used where the batch has not run yet (the n_cap check)."""
    counted = cell.family == RIDGE_SPACE_FAMILY and config.model_choice_n == "candidates"
    return len(config.ridge_alphas) if counted and len(config.ridge_alphas) >= 2 else 0


MODEL_AREA = "models"
NO_N = ("infeasible", "data_missing")  # causes whose batch judged nothing: no N, no budget


def area_of(cell: Cell) -> str:
    """ADR-072 decision 2: the closing area of a cell = its family (all timeframes, windows and universes); the model
    cells together are one area."""
    return MODEL_AREA if cell.family in MODEL_FAMILIES else base_family(cell.family)


def area_batches(history: Sequence[Mapping[str, object]]) -> dict[str, int]:
    """Batches each area spent (a batch that judged nothing, infeasible or data missing, spends nothing)."""
    out: dict[str, int] = {}
    for h in history:
        if str(h["cause"]) in NO_N:
            continue
        a = area_of(Cell.parse(str(h["cell"])))
        out[a] = out.get(a, 0) + 1
    return out


def area_budget(history: Sequence[Mapping[str, object]], prior: Mapping[str, int], *, n_cap: int, factor: float,
                areas: int) -> float | None:  # fmt: skip
    """B_f = factor x (batches so far + batches the cap still allows) / areas, the remaining batches estimated from
    the pooled N's measured growth per batch of this campaign (ADR-072 decision 2). None until a batch has grown N."""
    spent = sum(area_batches(history).values())
    grown = pooled_n(history, prior) - pooled_n([], prior)
    if spent == 0 or grown <= 0 or areas < 1:
        return None
    left = max(n_cap - pooled_n(history, prior), 0) / (grown / spent)
    return factor * (spent + left) / areas


def blocked_cells(state: CampaignState, prior: Mapping[str, int], config: CampaignConfig) -> frozenset[str]:
    """The cells of areas whose budget is spent (empty when `family_budget` is off)."""
    if config.family_budget is None or config.n_cap is None:
        return frozenset()
    cells = state.all_cells()
    areas = {area_of(c) for c in cells}
    budget = area_budget(state.history, prior, n_cap=config.n_cap, factor=config.family_budget, areas=len(areas))
    if budget is None:
        return frozenset()
    used = area_batches(state.history)
    full = {a for a in areas if used.get(a, 0) >= budget}
    return frozenset(c.key for c in cells if area_of(c) in full)


@dataclass(frozen=True, slots=True)
class AreaUse:
    """ADR-072 decision 3: what one closing area spent, for the exhausted / absent judgment (`brain.decisions`)."""

    area: str
    batches: int  # batches that judged something
    budget: float | None  # B_f now (None: no measured N growth yet, or the budget is off)
    r0_candidates: int
    undetermined_share: float  # share of its batches that ended as `error` (the funnel could not judge them)


def area_use(state: CampaignState, prior: Mapping[str, int], config: CampaignConfig) -> list[AreaUse]:
    """Every area of the campaign's cells with what it spent so far, by area name."""
    areas = sorted({area_of(c) for c in state.all_cells()})
    budget = None
    if config.family_budget is not None and config.n_cap is not None:
        budget = area_budget(state.history, prior, n_cap=config.n_cap, factor=config.family_budget, areas=len(areas))
    out: list[AreaUse] = []
    for area in areas:
        mine = [h for h in state.history if str(h["cause"]) not in NO_N and area_of(Cell.parse(str(h["cell"]))) == area]
        errors = sum(1 for h in mine if str(h["cause"]) == "error")
        out.append(
            AreaUse(
                area,
                len(mine),
                budget,
                sum(1 for h in mine if str(h["cause"]) == "candidate"),
                errors / len(mine) if mine else 0.0,
            )
        )
    return out


def pair_key(version: int, cell: Cell, window: str) -> str:
    """ADR-058 re-examination, decision 1: what the cell rule counts once, however often it is judged."""
    return f"v{version}|{cell.space}|top{cell.top_m}|{window}"


def _other_window(window: str) -> str:
    return next(w for w in WINDOWS if w != window)


def judged_pairs(history: Sequence[Mapping[str, object]], version: int) -> frozenset[str]:
    """The pairs with an S3 judgment in a history: a batch's own S3 on its window's confirmation split and its
    cross S3 on the other window's (its confirmation split, or its evaluation span under ADR-085 C1)."""
    out: set[str] = set()
    for h in history:
        summary = h.get("summary")
        if not isinstance(summary, Mapping):
            continue
        s = cast(Mapping[str, object], summary)
        cell = Cell.parse(str(h.get("cell", "")))
        if s.get("s3_sr") is not None:
            out.add(pair_key(version, cell, cell.window))
        if s.get("cross_sr") is not None:
            out.add(pair_key(version, cell, _other_window(cell.window)))
    return frozenset(out)


def saved_space_version(state: CampaignState) -> int:
    """The space version a saved campaign ran under (campaigns before ADR-051 have no such key: 2)."""
    config = state.settings.get("config")
    raw = cast(Mapping[str, object], config).get("space_version", 2) if isinstance(config, Mapping) else 2
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"campaign {state.run_id}: space_version must be an integer, got {raw!r}")
    return raw


def earlier_pairs(states: Sequence[CampaignState], own_run: str) -> frozenset[str]:
    """The judged pairs of every other run id, each under the space version it was saved with (one state per run
    id: the longest history, as in `earlier_histories`)."""
    best: dict[str, CampaignState] = {}
    for s in states:
        if s.run_id != own_run and (s.run_id not in best or len(s.history) >= len(best[s.run_id].history)):
            best[s.run_id] = s
    out: set[str] = set()
    for s in best.values():
        out |= judged_pairs(s.history, saved_space_version(s))
    return frozenset(out)


def pooled_n_cell(
    history: Sequence[Mapping[str, object]], version: int, prior_pairs: frozenset[str], cell: Cell
) -> int:
    """The N of the pooled bar under the cell rule for a batch of `cell`: the distinct pairs judged so far (earlier
    campaigns included) together with this batch's own and cross pair."""
    mine = {pair_key(version, cell, w) for w in WINDOWS}
    return len(prior_pairs | judged_pairs(history, version) | mine)


def cell_group(cell: Cell) -> tuple[str, str, int]:
    """ADR-058 re-examination, decision 2: the cells of both research windows are one group."""
    return cell.family, cell.timeframe, cell.top_m


def group_record(history: Sequence[Mapping[str, object]], cell: Cell) -> tuple[int, float | None]:
    """(judged batches of the cell's group in this campaign, the largest pooled SR recorded among them)."""
    judged, best = 0, None
    for h in history:
        summary = h.get("summary")
        if not isinstance(summary, Mapping) or cell_group(Cell.parse(str(h.get("cell", "")))) != cell_group(cell):
            continue
        s = cast(Mapping[str, object], summary)
        judged += s.get("s3_sr") is not None
        pooled = s.get("pooled_sr")
        if isinstance(pooled, int | float) and not isinstance(pooled, bool):
            best = float(pooled) if best is None else max(best, float(pooled))
    return judged, best


def pooled_power(
    history: Sequence[Mapping[str, object]], prior: Mapping[str, int], days: int
) -> tuple[int, float, list[tuple[float, float]]]:
    """(N, the pooled bar as an annual SR, power per true annual SR) for the next batch (design v2.3 section 3)."""
    n = pooled_n(history, prior)
    bar_ann, rows = s3_power_table(days, n)
    return n, bar_ann, rows


@dataclass(frozen=True, slots=True)
class CrossResult:
    trial_id: int
    cross_sr: float | None  # the cross S3's own daily SR
    pooled_sr: float | None  # SR of the own S3 and the cross S3 daily pnl joined
    days: int  # pooled days
    # ADR-057 (T1-3): the same two with the residual series (each run's own beta); None when a run has none
    cross_sr_resid: float | None = None
    pooled_sr_resid: float | None = None


def _daily_pnl(ledger: TrialLedger, trial_id: int) -> F64:
    row = ledger.store.conn.execute("select pnl_daily from backtest_run where trial_id = ?", (trial_id,)).fetchone()
    return unblob(bytes(row[0])) if row is not None and row[0] is not None else np.zeros(0)


def _daily_resid(ledger: TrialLedger, trial_id: int) -> F64 | None:
    row = ledger.store.conn.execute("select resid_daily from backtest_run where trial_id = ?", (trial_id,)).fetchone()
    return unblob(bytes(row[0])) if row is not None and row[0] is not None else None


def stage_config(
    engine: Engine, seed: int, calibration: CostCalibration | None, *, funding: FundingMode = "settle"
) -> RunConfig:
    """A campaign stage's run configuration: the priors (None, every campaign before c3), or the calibrated costs of
    a D4-1 table (ADR-077 decision 8: harness v2; c3 on registration), without the validator's prior floor.
    `funding` "omit" (fimpl): the funding-omission defect of a harness arm; only with a table (`funding_problem`)."""
    if calibration is None:
        if funding != "settle":
            raise ValueError("funding 'omit' needs calibrated stage costs (the prior-cost stages build their own runs)")
        return RunConfig(engine=engine, seed=seed)
    return RunConfig(
        engine=engine,
        seed=seed,
        cost=CostModel(calibration=calibration.version_id),
        calibration_table=calibration,
        funding=funding,
    )


def funding_problem(funding: FundingMode, config: CampaignConfig, calibration: CostCalibration | None) -> str | None:
    """Why a campaign cannot run its stages with `funding` (fimpl, ADR-084 addendum 2026-12-27). "omit" is a harness
    arm's defect, wired only where the batch's S2, own S3 and cross S3 all take their configuration from
    `stage_config`: calibrated costs, the funnel selection, no pre-fixed bundle."""
    if funding == "settle":
        return None
    if cast(object, funding) != "omit":
        return f"funding must be 'settle' or 'omit', got {funding!r}"
    if calibration is None:
        return "funding 'omit' needs calibrated stage costs (the prior-cost stages build their own runs)"
    if config.selection_rule != "funnel":
        return f"funding 'omit' runs under the funnel selection only, not {config.selection_rule!r}"
    if config.prefixed:
        return "funding 'omit' has no pre-fixed bundle batches"
    return None


def s1_round_trips(calibration: CostCalibration) -> dict[str, float]:
    """ADR-077 decision 9: the S1 round trip of every symbol the table has a level for = 2 x (taker fee + its
    calibrated half spread, the symbol-level median). A symbol without a level keeps S1's scalar prior."""
    fee = CostModel().fee
    return {s: 2.0 * (fee + level) for s, level in sorted(calibration.symbol_level.items())}


def cross_confirm(
    ledger: TrialLedger,
    catalog: Catalog,
    space: Space | None,
    point: Point | None,
    own_s3_trial: int,
    other_confirmation: Panel,
    *,
    fold: str,
    seed: int,
    calibration: CostCalibration | None = None,
    spec: StrategySpec | None = None,
    spec_tags: Mapping[str, object] | None = None,
    funding: FundingMode = "settle",
) -> CrossResult | None:
    """Run (or reuse, on a replayed batch) the spec's S3 on the other window's confirmation split as one trial in fold
    `<fold>:x`, and pool its daily pnl with the own S3's. Each split is a separate backtest: no run crosses the sealed
    holdout between the research windows (v2.2 §2.1). None when the cross run was refused. `spec` (ADR-079): the
    F1b batch's own S3 spec (a combination) in place of the point's. `other_confirmation` is whatever panel of the
    other window the caller hands over: under ADR-085 C1 its whole evaluation span; the pooled days follow it.
    `spec_tags` (ADR-085 A2): what a new trial of a given `spec` is tagged with in place of the F1b mark (a
    pre-fixed bundle's own S3 spec; it has no space)."""
    if spec is None:
        if point is None or space is None:
            raise ValueError("cross_confirm needs a point of a space, or a spec")
        spec = build_point(space, point)
    cfg = stage_config("event", seed, calibration, funding=funding)  # the pipeline's S3 engine
    h, conf = experiment_config(spec, other_confirmation, catalog, cfg)
    fold_x = f"{fold}:x"
    prior = existing_trial(ledger, experiment_key(h, conf), "S3", fold_x)
    if prior is not None:
        out = outcome_from_trial(ledger, prior)
    else:
        mark: Mapping[str, object] = {"selection_rule": "f1b"} if spec_tags is None else spec_tags
        tags: dict[str, object] = {
            **({"point": point_json(point)} if point is not None else mark),
            "cross_of": own_s3_trial,
            "rows": other_confirmation.frame.height,
            "ops": spec_ops(spec),
        }
        out = run_backtest(spec, other_confirmation, catalog, ledger, cfg, stage="S3", fold=fold_x, tags=tags)
    if out.status != "done":
        return None
    joined = np.concatenate([_daily_pnl(ledger, own_s3_trial), _daily_pnl(ledger, out.trial_id)])
    sd = float(np.std(joined, ddof=1)) if len(joined) > 1 else 0.0
    pooled = float(np.mean(joined)) / sd if sd > 0 else None
    own_resid, cross_resid = _daily_resid(ledger, own_s3_trial), _daily_resid(ledger, out.trial_id)
    pooled_resid = None
    if own_resid is not None and cross_resid is not None:
        pooled_resid = sr_of(np.concatenate([own_resid, cross_resid]))
    return CrossResult(
        out.trial_id,
        _number(out.metrics, "sr_daily"),
        pooled,
        len(joined),
        cross_sr_resid=_number(out.metrics, "sr_residual_daily"),
        pooled_sr_resid=pooled_resid,
    )


def split_window(
    panel: Panel,
    window: Window,
    *,
    selection_share: float = 0.7,
    max_warmup_bars: int = MAX_WARMUP_BARS,
    rule: SplitRule | None = None,
) -> tuple[Panel, Panel]:
    """(selection, confirmation) of a window panel: the first month is warm-up only (its ranking month may lie in a
    sealed holdout, B3); the remaining months split by `selection_share` at a month boundary. Each split keeps up to
    `max_warmup_bars` earlier rows as feature warm-up, marked not tradable and out of the metrics."""
    sel_from, conf_from, _end = split_bounds(window, selection_share=selection_share, rule=rule)
    first = int(cast(int, panel.frame["decision_ns"].min()))
    tf = panel.config.timeframe_ns
    cap = max_warmup_bars * tf
    selection = slice_panel(panel, sel_from, conf_from - tf, warmup_ns=min(sel_from - first, cap))
    confirmation = slice_panel(panel, conf_from, window.end_ns - tf, warmup_ns=min(conf_from - first, cap))
    return selection, confirmation


def evaluation_span(
    panel: Panel,
    window: Window,
    *,
    selection_share: float = 0.7,
    max_warmup_bars: int = MAX_WARMUP_BARS,
    rule: SplitRule | None = None,
) -> Panel:
    """ADR-085 C1: the whole evaluation span of a window panel, from the selection start to the window end
    (`split_window`'s selection and confirmation in one panel, the bar between them included). The window's first
    `warmup_months` stay warm-up only, and the span keeps up to `max_warmup_bars` of them as feature warm-up, marked
    not tradable and out of the metrics. No purge at the window's edges (the two research windows lie 23 months
    apart; fixed at the registration)."""
    sel_from, _conf_from, end = split_bounds(window, selection_share=selection_share, rule=rule)
    first = int(cast(int, panel.frame["decision_ns"].min()))
    tf = panel.config.timeframe_ns
    return slice_panel(panel, sel_from, end - tf, warmup_ns=min(sel_from - first, max_warmup_bars * tf))


@dataclass(frozen=True, slots=True)
class SplitRule:
    """How a research window is cut. v2: one warm-up month. v3 (ADR-051): the first 90 days (three months) are
    warm-up, and the split must leave 9 selection and 4 confirmation months."""

    warmup_months: int = 1
    min_selection_months: int = 1
    min_confirmation_months: int = 1

    @staticmethod
    def of(space_version: int) -> SplitRule:
        return SplitRule(3, 9, 4) if space_version >= 3 else SplitRule()


def split_bounds(
    window: Window, *, selection_share: float = 0.7, rule: SplitRule | None = None
) -> tuple[int, int, int]:
    """(selection start, confirmation start, end) of a research window, all month boundaries: the first
    `warmup_months` are warm-up, the rest splits by `selection_share`. Needs no panel (reports use it)."""
    r = rule or SplitRule()
    if not 0.0 < selection_share < 1.0:
        raise ValueError(f"selection_share must be in (0, 1), got {selection_share}")
    months = window.months()
    if len(months) < r.warmup_months + 2:
        raise ValueError(
            f"window {window} needs at least {r.warmup_months + 2} months (warm-up, selection, confirmation)"
        )
    starts = [_month_start(m) for m in months[r.warmup_months :]] + [window.end_ns]
    cut = max(1, min(len(starts) - 2, round((len(starts) - 1) * selection_share)))
    if cut < r.min_selection_months or len(starts) - 1 - cut < r.min_confirmation_months:
        raise ValueError(
            f"window {window}: {cut} selection and {len(starts) - 1 - cut} confirmation months, the rule needs "
            f"{r.min_selection_months} and {r.min_confirmation_months}"
        )
    return starts[0], starts[cut], window.end_ns


def _month_start(month: str) -> int:
    return int(datetime.strptime(month, "%Y-%m").replace(tzinfo=UTC).timestamp()) * 10**9


def batch_seed(seed: int, cell: Cell, pull: int) -> int:
    return (seed * 1_000_003 + zlib.crc32(cell.key.encode("utf-8")) * 31 + pull) % (2**31)


def _days(panel: Panel) -> int:
    lo = panel.evaluate_from_ns or int(cast(int, panel.frame["decision_ns"].min()))
    hi = int(cast(int, panel.frame["decision_ns"].max()))
    return max(1, (hi - lo) // (86_400 * 10**9))


def run_batch(
    state: CampaignState,
    cell: Cell,
    *,
    ledger: TrialLedger,
    catalog: Catalog,
    panels: PanelProvider,
    config: CampaignConfig,
    prior_s3: Mapping[str, int] | None = None,
    prior_pairs: frozenset[str] = frozenset(),
    calibration: CostCalibration | None = None,
    s1_calibrated: bool = False,
    cross_panels: CrossPanels | None = None,
    bundles: Sequence[PrefixedBundle] | None = None,
    funding: FundingMode = "settle",
) -> tuple[CauseCode, BatchSummary, float]:
    cross_from = cross_provider(config, cross_panels)  # ADR-085 C1: refused before anything is evaluated
    problem = funding_problem(funding, config, calibration)
    if problem is not None or (funding != "settle" and is_prefixed(cell.family)):
        raise ValueError(problem or "funding 'omit' has no pre-fixed bundle batches")
    if is_prefixed(cell.family):  # ADR-085 A2: one pre-fixed spec, no search (`bundles`: a registry, tests)
        return run_prefixed_batch(
            state,
            cell,
            bundle_of(cell, config, bundles),
            ledger=ledger,
            catalog=catalog,
            panels=panels,
            config=config,
            prior_s3=prior_s3 or {},
            calibration=calibration,
            cross_panels=cross_from,
        )
    if infeasible(cell, config.space_version):  # before any panel is loaded: nothing is evaluated, no N
        return "infeasible", BatchSummary(0, 0, 0, 0, None, None, None, None, None, (), infeasible=True), 0.0
    selection, confirmation = panels(cell)
    funded = requires_funding(config)
    missing = tuple(
        dict.fromkeys(
            [
                *missing_data(cell, selection, require_funding=funded),
                *(missing_data(cell, confirmation, require_funding=True) if funded else ()),
            ]
        )
    )
    if missing:
        return "data_missing", BatchSummary(0, 0, 0, 0, None, None, None, None, None, missing), 0.0
    pull = state.pulls.get(cell.key, 0)
    seed = batch_seed(config.seed, cell, pull)
    name = space_name(cell, config.space_version)
    horizon = S1_HORIZON_BARS[cell.timeframe]
    batch_config: dict[str, object] = {"campaign": state.run_id, "cell": cell.key, "pull": pull, "seed": seed}
    if is_model(cell):
        # ADR-053: the weights are estimated on the fit part of selection and the points compete on the validation
        # part, which the weights never saw; nothing is searched, so every point goes to S2
        fit, selection = split_for_reward(selection, MODEL_VALIDATION_SHARE)
        # ADR-085 A3: the ridge cell's alphas and feature subset are the campaign's (the combination reads neither)
        points, fitted = model_points(space_of(name), fit, ridge_alphas=config.ridge_alphas, terms=config.model_terms)
        del fit
        batch_config["model"] = fitted
        if not points:  # nothing could be estimated (no positive IC and no rows): nothing to evaluate
            empty = BatchSummary(0, 0, 0, 0, None, None, None, None, None, ())
            return classify(empty, min_exposure=config.min_exposure), empty, 0.0
        searcher: Searcher = FixedSearcher(space_of(name), points)
        budget = SearchBudget(
            s1_count=len(points),
            top_k=len(points),
            promote_rate=1.0,  # whatever the S1 score: a point without enough S1 events is still backtested
            s3_top=1,
            s3_random_rate=0.0,
            min_s3_exposure=config.min_exposure,
            # ADR-070 addendum (user decision 2026-12-06, 5): the S1 exposure switch is for rule cells only; a
            # model cell sends every point to S2 whatever its S1 result (reported apart)
            min_s1_exposure=0.0,
            sr_metric=SR_METRIC[config.selection_sr],
        )
        bandit = None  # the validation part is already the selection of this batch
    else:
        searcher = RandomSearcher(space_of(name), seed)  # one study per batch: TPE would only see its random start
        budget = SearchBudget(
            s1_count=config.s1_count,
            top_k=config.top_k,
            promote_rate=config.promote_rate,
            s3_top=config.s3_top,
            s3_random_rate=config.s3_random_rate,
            min_s3_exposure=config.min_exposure,
            min_s1_exposure=config.min_s1_exposure,
            sr_metric=SR_METRIC[config.selection_sr],
        )
        bandit = FamilyBandit((name,), BanditPrior(min_pulls=0.0))  # only for the A4 validation run
    s1_config = S1Config(
        horizon_bars=horizon,
        round_trip_by_symbol=s1_round_trips(calibration) if s1_calibrated and calibration is not None else None,
    )
    s2_config = None if calibration is None else stage_config("vector", seed, calibration, funding=funding)
    s3_config = None if calibration is None else stage_config("event", seed, calibration, funding=funding)
    prior = (prior_s3 or {}).get(cell.window, 0)
    threshold = s3_null_threshold(state.history, cell.window, _days(confirmation), prior=prior)
    pick: F1bPick | None = None
    if config.selection_rule == "f1b" and f1b_applies(cell.timeframe, model=is_model(cell)):
        result, pick = run_f1b_search(
            ledger,
            name,
            selection=selection,
            confirmation=confirmation,
            catalog=catalog,
            config=batch_config | {"selection_rule": "f1b"},
            s1=s1_config,
            seed=seed,
            fold=f"{state.run_id}:{cell.key}:{pull}",
            min_exposure=config.min_exposure,
            s2_config=s2_config,
            s3_config=s3_config,
        )
        summary = summarize_f1b(result, pick, min_exposure=config.min_exposure, s3_threshold=threshold)
    else:
        result = run_family_search(
            ledger,
            name,
            searcher,
            selection=selection,
            confirmation=confirmation,
            catalog=catalog,
            config=batch_config,
            s1=s1_config,
            budget=budget,
            seed=seed,
            fold=f"{state.run_id}:{cell.key}:{pull}",
            bandit=bandit,
            s2_config=s2_config,
            s3_config=s3_config,
        )
        summary = summarize(
            result, min_exposure=config.min_exposure, s3_threshold=threshold, sr_metric=SR_METRIC[config.selection_sr]
        )
        compared = summary.s2_done  # the points with an S2 result: the stage where the batch's best is chosen
        if cell.family == RIDGE_SPACE_FAMILY and config.model_choice_n == "candidates" and compared >= 2:
            # ADR-085 A3: a hyperparameter chosen on the selection window. Every compared point enters N: the
            # batch's own bars (here and in `with_cross`) and, through the history, every later one
            counted = s3_null_threshold(state.history, cell.window, _days(confirmation), prior=prior, choice_n=compared)
            summary = replace(summary, choice_n=compared, s3_threshold=counted)
    if config.n_rule == "cell" and summary.s3_sr is not None:
        # ADR-058 re-examination, decision 3: every judged batch says how often its cell group was judged, also
        # one that never reaches the cross step (the bars are set there)
        summary = replace(summary, cell_judged=group_record(state.history, cell)[0] + 1)
    del selection, confirmation  # review (step 4): one window's panels in memory at a time, also for the cross run
    reaches_cross = (summary.best_sr_net or 0.0) > 0 and (summary.s3_sr or 0.0) > 0
    if reaches_cross and summary.s3_trial_id is not None and not summary.diluted:
        own = summary
        summary = guarded_cross(
            own,
            lambda: with_cross(
                own,
                result,
                state,
                cell,
                ledger=ledger,
                catalog=catalog,
                panels=panels,
                seed=seed,
                fold=f"{state.run_id}:{cell.key}:{pull}",
                prior_s3=prior_s3 or {},
                require_funding=funded,
                n_rule=config.n_rule,
                stage1_rule=config.stage1_rule,
                selection_sr=config.selection_sr,
                space_version=config.space_version,
                prior_pairs=prior_pairs,
                calibration=calibration,
                f1b=pick,
                cross_panels=cross_from,
                funding=funding,
            ),
            cell=cell,
        )
    # review of T1-3: the reward is on the selection's scale for every cell kind (model cells reward best_sr_net)
    validation = (
        None if result.validation is None else _number(result.validation.metrics, SR_METRIC[config.selection_sr])
    )
    if is_model(cell):  # its S2 already ran on the validation part of selection
        validation = summary.best_sr_net
    reward = max(0.0, validation or 0.0)
    cause = classify(summary, min_exposure=config.min_exposure)
    if config.selection_sr == "residual":
        cause = residual_cause(summary, min_exposure=config.min_exposure)
        summary = replace(summary, cause_raw=raw_cause(summary, min_exposure=config.min_exposure))
    return cause, summary, reward


PREFIXED_RULE = "prefixed"  # the `selection_rule` tag of a pre-fixed bundle's two S3 trials


def run_prefixed_batch(
    state: CampaignState,
    cell: Cell,
    bundle: PrefixedBundle,
    *,
    ledger: TrialLedger,
    catalog: Catalog,
    panels: PanelProvider,
    config: CampaignConfig,
    prior_s3: Mapping[str, int],
    calibration: CostCalibration | None = None,
    cross_panels: CrossPanels | None = None,
) -> tuple[CauseCode, BatchSummary, float]:
    """ADR-085 A2: the batch of a pre-fixed bundle's cell. The ONE spec `bundle_spec(bundle)` runs as the own S3 on
    the cell's confirmation split and, when that S3 is positive and exposed, as the cross S3 on the other window
    (`with_cross`: the campaign's pooling and bar). N grows by at most 2, counted exactly like a funnel batch
    (`_judged`): the own S3 when it has an SR, the cross S3 when it ran; a refused own S3 is an `error` and adds
    nothing. Nothing is searched or selected: no S1, no S2, no eligibility step, no correlation gate, no choice
    among combiners and no reward run (reward 0; the cell retires after this batch, `CampaignState.record`, and
    no cause moves it to another cell). The pair provider still builds the selection split; it is not evaluated.
    A replayed batch reuses its trials."""
    spec = bundle_spec(bundle)
    confirmation = panels(cell)[1]
    funded = requires_funding(config)
    if missing := spec_missing(spec, confirmation, require_funding=funded):
        return "data_missing", BatchSummary(0, 0, 0, 0, None, None, None, None, None, missing, prefixed=True), 0.0
    pull = state.pulls.get(cell.key, 0)
    seed = batch_seed(config.seed, cell, pull)
    fold = f"{state.run_id}:{cell.key}:{pull}"
    mark: dict[str, object] = {"selection_rule": PREFIXED_RULE, "bundle": bundle.id}
    cfg = stage_config("event", seed, calibration)  # the pipeline's S3 engine
    h, conf = experiment_config(spec, confirmation, catalog, cfg)
    prior = existing_trial(ledger, experiment_key(h, conf), "S3", fold)
    if prior is not None:
        own = outcome_from_trial(ledger, prior)
    else:
        tags = {**mark, "rows": confirmation.frame.height, "ops": spec_ops(spec)}
        own = run_backtest(spec, confirmation, catalog, ledger, cfg, stage="S3", fold=fold, tags=tags)
    threshold = s3_null_threshold(state.history, cell.window, _days(confirmation), prior=prior_s3.get(cell.window, 0))
    del confirmation  # one window's panel in memory at a time, also for the cross run
    metric = SR_METRIC[config.selection_sr]
    residual = config.selection_sr == "residual"
    done = own.status == "done"
    summary = BatchSummary(
        0,
        0,
        0,
        0,
        None,
        None,
        None,
        _number(own.metrics, "gross_exposure") if done else None,  # the own S3's (see BatchSummary.prefixed)
        _number(own.metrics, metric) if done else None,
        (),
        s3_threshold=threshold,
        s3_trial_id=own.trial_id if done else None,
        s3_sr_raw=_number(own.metrics, "sr_daily") if done and residual else None,
        error="" if done else f"prefixed: the bundle's S3 was refused: {own.reason}",
        prefixed=True,
    )
    exposed = (summary.best_gross_exposure or 0.0) >= config.min_exposure
    if done and exposed and (summary.s3_sr or 0.0) > 0:
        judged = summary
        summary = guarded_cross(
            judged,
            lambda: with_cross(
                judged,
                None,
                state,
                cell,
                ledger=ledger,
                catalog=catalog,
                panels=panels,
                seed=seed,
                fold=fold,
                prior_s3=prior_s3,
                require_funding=funded,
                stage1_rule=config.stage1_rule,
                selection_sr=config.selection_sr,
                space_version=config.space_version,
                calibration=calibration,
                cross_panels=cross_panels,
                spec=spec,
                spec_tags=mark,
            ),
            cell=cell,
        )
    cause = classify(summary, min_exposure=config.min_exposure)
    if residual:
        summary = replace(summary, cause_raw=raw_cause(summary, min_exposure=config.min_exposure))
    return cause, summary, 0.0


def raw_cause(summary: BatchSummary, *, min_exposure: float) -> str:
    """ADR-057 decision 3: the cause the raw SRs of the same runs give under the same bar (parallel report; the
    raw selection might have picked another S2, which is not re-run). "not_measured": the raw SRs would have
    reached the cross step, which ran (or not) on the residual ones and did not run (review of T1-3). A pre-fixed
    bundle's batch (ADR-085 A2) has no S2: its own S3 decides whether the cross step is reached, by its SR and its
    exposure (an under-exposed bundle is sparse under the raw SR too, not unmeasured)."""
    if summary.prefixed:
        before_cross = (summary.best_gross_exposure or 0.0) >= min_exposure
    else:
        before_cross = (summary.best_sr_net_raw or 0.0) > 0
    raw_reaches_cross = before_cross and (summary.s3_sr_raw or 0.0) > 0 and summary.s3_trial_id is not None
    if raw_reaches_cross and summary.cross_trial_id is None and not summary.error:
        return "not_measured"
    raw = replace(
        summary,
        best_sr_net=summary.best_sr_net_raw,
        s3_sr=summary.s3_sr_raw,
        cross_sr=summary.cross_sr_raw,
        pooled_sr=summary.pooled_sr_raw,
    )
    return classify(raw, min_exposure=min_exposure)


def residual_cause(summary: BatchSummary, *, min_exposure: float) -> CauseCode:
    """The cause under the residual selection (ADR-057 addendum, review of T1-3): `classify`, except that a
    residual loss is cost_dominated only when the raw SR also loses to costs (raw SR <= 0 with a positive raw
    return before costs). A residual loss with a raw gain is market exposure: no_signal, not a slower bar."""
    cause = classify(summary, min_exposure=min_exposure)
    if cause == "cost_dominated" and not (summary.best_sr_net_raw is not None and summary.best_sr_net_raw <= 0):
        return "no_signal"
    return cause


def guarded_cross(summary: BatchSummary, cross: Callable[[], BatchSummary], *, cell: Cell) -> BatchSummary:
    """Run the cross step; MemoryError / PermissionError propagate (transient: the campaign stops, the replay reuses
    every trial), any other failure keeps the own S3 in the summary (the null N still counts it) as `error`."""
    try:
        return cross()
    except (MemoryError, PermissionError):
        raise
    except Exception as e:  # job-step boundary: logged with the traceback, recorded, never swallowed silently
        log.exception("campaign.cross_failed", cell=cell.key)
        return replace(summary, error=f"cross: {type(e).__name__}: {e}")


def with_cross(
    summary: BatchSummary,
    result: SearchResult | None,
    state: CampaignState,
    cell: Cell,
    *,
    ledger: TrialLedger,
    catalog: Catalog,
    panels: PanelProvider,
    seed: int,
    fold: str,
    prior_s3: Mapping[str, int],
    require_funding: bool = False,
    n_rule: NRule = "raw",
    space_version: int = 2,
    prior_pairs: frozenset[str] = frozenset(),
    stage1_rule: Stage1Rule = "r0",
    selection_sr: SelectionSR = "raw",
    calibration: CostCalibration | None = None,
    f1b: F1bPick | None = None,
    cross_panels: CrossPanels | None = None,
    spec: StrategySpec | None = None,
    spec_tags: Mapping[str, object] | None = None,
    funding: FundingMode = "settle",
) -> BatchSummary:
    """ADR-049 decision 3 for a batch whose best S2 and its own S3 are both positive: the same spec on the other
    window's confirmation split, pooled with the own S3 and judged against the two splits' best-of-N null bar.
    `f1b` (ADR-079): the batch's S3 was the F1b combination, which is what runs on the other window.
    `cross_panels` (ADR-085 C1, `cross_span` "evaluation"): the cross S3 and its missing-data check run on the panel
    this gives for the other window's cell (its whole evaluation span) and `panels` is not asked; the pooling, the
    N of the bar and everything after are the same, on the days that were pooled.
    `spec` (ADR-085 A2): the batch's own S3 was this one pre-fixed spec (no search result, `result` None); it runs
    on the other window, tagged `spec_tags`, and the data it needs is its ingredients'."""
    point: Point | None = None
    cross_spec = spec
    if spec is None:
        if result is None:
            raise ValueError("with_cross needs the batch's search result, or the one spec it ran")
        if f1b is None:
            s3 = next((o for o in result.s3 if o.trial_id == summary.s3_trial_id), None)
            s2_id = None if s3 is None else s3.metrics.get("s2_trial_id")
            source = next((s.source for s in result.s2 if s.outcome.trial_id == s2_id), None)
            if source is None:
                return summary
            point = source.candidate.point
        elif f1b.spec is None:
            return summary
        else:
            cross_spec = f1b.spec
    other = Cell(cell.family, cell.timeframe, cell.top_m, next(w for w in WINDOWS if w != cell.window))
    # the other window's confirmation split, or (ADR-085 C1) its whole evaluation span
    other_panel = panels(other)[1] if cross_panels is None else cross_panels(other)
    if spec is not None:
        lacking = spec_missing(spec, other_panel, require_funding=require_funding)
    else:
        lacking = missing_data(other, other_panel, require_funding=require_funding)
    if lacking:
        # the other window lacks the family's data: no cross run, the cell is below_bar (no_cross); P1a: the
        # summary names the data (a structural no_cross), nothing else changes
        return replace(summary, cross_missing=lacking)
    # the space the batch drew from (None for a pre-fixed spec: it was drawn from none)
    family = point.family if point is not None else None if result is None else result.family
    x = cross_confirm(
        ledger,
        catalog,
        None if family is None else space_of(family),
        point,
        summary.s3_trial_id or 0,
        other_panel,
        fold=fold,
        seed=seed,
        calibration=calibration,
        spec=cross_spec,
        spec_tags=spec_tags,
        funding=funding,
    )
    if x is None:
        return summary
    # ADR-085 A3: the points this batch compared are in the N of its own bar, like its own two trials
    bars = stage1_bars(state.history, prior_s3, x.days, choice_n=summary.choice_n)
    bar = bars["r0"]
    if stage1_rule != "r0" and bars[stage1_rule] > bar:  # review of T1-1: a cumulative N below the fixed N
        log.warning(
            "campaign.stage1_rule_stricter_than_r0",
            rule=stage1_rule,
            n_r0=pooled_n(state.history, prior_s3, choice_n=summary.choice_n),
            fixed_n=STAGE1_FIXED_N[stage1_rule],
        )
    residual = selection_sr == "residual"
    cross_sr, pooled_sr = (x.cross_sr_resid, x.pooled_sr_resid) if residual else (x.cross_sr, x.pooled_sr)
    out = replace(
        summary,
        cross_sr=cross_sr,
        pooled_sr=pooled_sr,
        pooled_threshold=bars[stage1_rule],
        cross_trial_id=x.trial_id,
        pooled_days=x.days,
        pooled_p=None if pooled_sr is None else 1.0 - NormalDist().cdf(pooled_sr * math.sqrt(x.days)),
        bar_r1=bars["r1"],
        bar_r2=bars["r2"],
        cross_sr_raw=x.cross_sr if residual else None,
        pooled_sr_raw=x.pooled_sr if residual else None,
    )
    if n_rule == "raw":
        return out
    # ADR-058 re-examination: the bar of the distinct pairs, the raw-N bar kept beside it, and only the best
    # judgment of the cell group so far in this campaign may be a candidate (a tie is not better)
    n = pooled_n_cell(state.history, space_version, prior_pairs, cell)
    judged, best = group_record(state.history, cell)
    return replace(
        out,
        pooled_threshold=expected_max_sr(n, 1.0 / max(x.days, 1)),
        pooled_threshold_raw=bar,
        cell_judged=judged + 1,
        not_cell_best=best is not None and pooled_sr is not None and pooled_sr <= best,
    )


def run_campaign(
    state: CampaignState,
    bandit: FamilyBandit,
    *,
    ledger: TrialLedger,
    catalog: Catalog,
    panels: PanelProvider,
    config: CampaignConfig,
    gate: Callable[[], tuple[bool, str]],
    stop: Callable[[], bool],
    persist: Callable[[CampaignState, FamilyBandit], None],
    out_of_time: Callable[[], bool] = lambda: False,
    rounds: Rounds | None = None,
    prior_s3: Mapping[str, int] | None = None,
    prior_pairs: frozenset[str] = frozenset(),  # ADR-058 re-examination: earlier campaigns' pairs (cell rule)
    calibration: CostCalibration | None = None,  # ADR-077 decision 8: the stages' calibrated costs (None: priors)
    s1_calibrated: bool = False,  # ADR-077 decision 9: S1's per-symbol round trip from that table (off: the prior)
    cross_panels: CrossPanels | None = None,  # ADR-085 C1: the other window's evaluation span (`cross_span`)
    bundles: Sequence[PrefixedBundle] | None = None,  # ADR-085 A2: another registry than REGISTERED_BUNDLES
    funding: FundingMode = "settle",  # fimpl: "omit" = a harness arm's funding-omission defect (`funding_problem`)
) -> CampaignOutcome:
    """Run batches until the batch or time budget is used, the stop check fires or the gate refuses. When nothing is
    eligible: without `rounds` the campaign is `exhausted`; with them the next ADR-049 round starts (persisted), and
    only a round with nothing to open ends the call as `waiting_data` (the next scheduled tick asks again). The
    state and the bandit are persisted after every batch. A batch that raises is recorded with cause `error` (its
    cell retires, the trials it wrote stay in the ledger) so one bad cell cannot stall the campaign. ValueError
    before any batch when `config.cross_span` is "evaluation" and no `cross_panels` was given, and (ADR-085 A2) when
    a bundle id of `config.prefixed` is not registered or a cell `a2.<id>` of the state is not such a bundle's."""
    cross_provider(config, cross_panels)  # inside a batch the refusal would be recorded as the cell's error
    funding_refused = funding_problem(funding, config, calibration)
    if funding_refused is not None:  # likewise, before any batch
        raise ValueError(funding_refused)
    bundles_of(config.prefixed, bundles)  # likewise: an unregistered bundle is refused, not retired as an error
    for known in state.all_cells():
        if is_prefixed(known.family):
            bundle_of(known, config, bundles)
    ran = 0
    while True:
        if config.max_batches is not None and ran >= config.max_batches:
            return CampaignOutcome("budget", ran, "batch budget used")
        if out_of_time():
            return CampaignOutcome("budget", ran, "time budget used")
        if stop():
            return CampaignOutcome("stopped", ran, "stop requested")
        ok, why = gate()
        if not ok:
            return CampaignOutcome("gate", ran, why)
        if config.n_cap is not None and (n_next := pooled_n(state.history, prior_s3 or {})) > config.n_cap:
            return CampaignOutcome("n_cap", ran, f"the next batch's pooled N {n_next} passes the cap {config.n_cap}")
        blocked = blocked_cells(state, prior_s3 or {}, config)
        cell = state.next_cell(
            bandit, seed=config.seed, seq=len(state.history), first_pull_all=config.first_pull_all, blocked=blocked
        )
        if cell is not None and config.n_cap is not None and (k := own_choice_bound(cell, config)):
            # ADR-085 A3 with ADR-072 decision 1: this batch would be judged at N + its compared points (at most
            # one per alpha), so the cap must hold for that N too. Not started: nothing recorded, no trial
            n_own = pooled_n(state.history, prior_s3 or {}, choice_n=k)
            if n_own > config.n_cap:
                why = f"the next batch ({cell.key}) compares up to {k} points: its pooled N {n_own} passes the cap"
                return CampaignOutcome("n_cap", ran, f"{why} {config.n_cap}")
        if cell is None and blocked and any(k in blocked for k in state.eligible()):
            # every cell left belongs to an area at its budget (ADR-072 decision 2): no new round, a human reviews
            return CampaignOutcome("exhausted", ran, "every eligible area has spent its budget (ADR-072)")
        if cell is None:
            if rounds is None:
                return CampaignOutcome("exhausted", ran, "no eligible cell")
            try:
                available = rounds.available()
            except PermissionError as e:  # the coverage could not be read now (a state file mid-replace): pause
                log.warning("campaign.round_transient", error=str(e))
                return CampaignOutcome("gate", ran, f"transient {type(e).__name__}: {e}")
            plan = next_round(state, available, rounds.groups)
            if plan.empty:
                if state.data_requests != list(plan.waiting):
                    state.data_requests = list(plan.waiting)
                    persist(state, bandit)  # the state file shows what the campaign now waits for
                waiting = ", ".join(plan.waiting) or "no data requested"
                return CampaignOutcome("waiting_data", ran, f"round {state.round} has nothing to open ({waiting})")
            rounds.on_start()
            state.start_round(plan, available)
            bandit.add_arms(c.key for c in state.all_cells())  # cells no transition reaches (1h, top30)
            log.info("campaign.round", round=state.round, reopened=list(plan.reopened), added=len(plan.added))
            persist(state, bandit)
            continue
        try:
            cause, summary, reward = run_batch(
                state,
                cell,
                ledger=ledger,
                catalog=catalog,
                panels=panels,
                config=config,
                prior_s3=prior_s3,
                prior_pairs=prior_pairs,
                calibration=calibration,
                s1_calibrated=s1_calibrated,
                cross_panels=cross_panels,
                bundles=bundles,
                funding=funding,
            )
        except (MemoryError, PermissionError) as e:  # not a property of the cell: stop, nothing recorded, resumable
            log.warning("campaign.batch_transient", cell=cell.key, error=f"{type(e).__name__}: {e}")
            return CampaignOutcome("gate", ran, f"transient {type(e).__name__}: {e}")
        except Exception as e:  # job-runner boundary: record, retire the cell, continue (never swallowed silently)
            log.exception("campaign.batch_failed", cell=cell.key)
            cause, reward = "error", 0.0
            summary = BatchSummary(0, 0, 0, 0, None, None, None, None, None, (), error=f"{type(e).__name__}: {e}")
        state.record(cell, cause, summary, reward=reward)
        bandit.update(cell.key, reward)
        persist(state, bandit)
        ran += 1
