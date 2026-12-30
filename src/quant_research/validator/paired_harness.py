"""The shared harness of the paired synthetic-market experiments (powerplan P3c; ADR-083 common block).

`tools/measure_f1b_confirm.py` (the F1b confirmation measurement and E1) is registered and is not touched: what it
does for every pair is repeated here with the SAME behaviour, so that E3, E2 and later experiments run on one
implementation: the sub-seeds, the market shapes and the synthetic markets of harness v2.1, the throwaway session
(a catalog and a research store, removed on close), the validator's C4 judgment with the prior floor, the state
rows (a cut last line is not a row), the free-memory stop, the start checks and the provenance of a row.
`tests/validator/test_paired_harness.py` holds the two implementations to the same row.

New here: an arm is a value (`ArmSpec`: selection rule, selection SR, cost), `run_arm` runs ONE campaign batch of
it and can call a record hook while the batch's session is open, and `judge_at` names the stage-1 flags a batch is
judged on.

Cost of an arm: "calibrated" = the campaign's stages cost with the D4-1 table and S1 with its per-symbol round trip
(ADR-077 decisions 8 and 9); "prior" = the campaign runs on the priors (no table, S1 prior). The validator's judgment
and the holdout always cost max(calibrated, prior) with the table (ADR-077 decision 6), whatever the arm.

The record hook: anything it evaluates must run in ANOTHER session (`Harness.session()`), so that the arm's trials
and pooled N are what they are without the hook. `run_arm` refuses a hook that left a trial in the arm's session.

Process boundaries (git, memory, files, the lake) are the functions of this module that the tools pass on or
replace in tests; nothing here prints."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import zlib
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import numpy as np

from quant_research.backtest.cost_calibration import CostCalibration, scaled
from quant_research.backtest.panel import Panel, PanelConfig, load_panel, slice_panel
from quant_research.backtest.run import RunConfig, run_backtest, unblob
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog
from quant_research.data.access import PointInTime
from quant_research.research.ledger import TrialLedger
from quant_research.research.store import ResearchStore
from quant_research.search.bandit import BanditPrior, FamilyBandit
from quant_research.search.campaign import CampaignState, Cell, choice_count, is_prefixed
from quant_research.search.campaign_runner import (
    RIDGE_SPACE_FAMILY,
    CampaignConfig,
    CrossPanels,
    CrossSpan,
    ModelChoiceN,
    SelectionRule,
    SelectionSR,
    batch_seed,
    pooled_n,
    run_campaign,
    stage_config,
)
from quant_research.search.model_cells import RIDGE_ALPHAS
from quant_research.search.pipeline import point_from_json
from quant_research.search.prefixed import PrefixedBundle, bundle_id_of
from quant_research.strategy.ops import KLINES, MARK
from quant_research.strategy.space import signal_grid, space_of
from quant_research.strategy.spec import StrategySpec, parse_spec
from quant_research.validator.funnel_power import in_sample_sr_of, oracle_tail, rule_candidates
from quant_research.validator.null_pipeline import (
    DAY_NS,
    DEFAULT_MARKET_COLUMN,
    DEFAULT_MARKET_FRAME,
    MARKET_SHAPES,
    MarketFrame,
    NullKind,
    Plant,
    PlantShape,
    SyntheticSpec,
    holdout_evaluation,
    hourly_closes,
    parse_alpha,
    synthetic_panel,
)
from quant_research.validator.process import load_validator_calibration
from quant_research.validator.verdict import DecisionRule

F64 = np.ndarray[Any, np.dtype[np.float64]]
ArmCost = Literal["calibrated", "prior"]
# powerplan P5c (E7): the leakage defect an arm can carry to test that ADR-085 C1's checks catch it. "own_span": the
# cross S3 runs on the OWN window's whole evaluation span (selection + confirmation: data the selection saw)
CrossDefect = Literal["own_span"]
# powerplan P4b-3 (ADR-084, a real-data-type defect): "under" = the campaign's stages and S1 cost with the harness
# table scaled by the arm's `cost_scale` (`cost_calibration.scaled`), while the validator keeps the harness table with
# its prior floor (`judge`)
CostDefect = Literal["under"]
DEFAULT_COST_SCALE = 0.25
# fimpl (ADR-084 addendum 2026-12-27, the other real-data-type defect): "omit" = the campaign's S2, own S3 and cross
# S3 pay no funding settlement (`RunConfig.funding`), while the validator pays them (`judge`). It shows only on a
# harness whose markets settle funding (`Harness.settle_funding`); S1 never had a funding cash flow
FundingDefect = Literal["omit"]
# the arm fields of P5c that reach the campaign (`campaign_config`); left out of the settings at their defaults
CAMPAIGN_FIELDS = ("ridge_alphas", "model_terms", "model_choice_n", "prefixed")

SETUP_NAME = "funnel-power-m4v21.setup.json"  # the harness v2.1 setup (symbols, volumes, strengths, start N); read only
EXIT_REFUSED = 3
MIN_FREE_MB = 3_000  # ADR-083 common block: below this a measurement stops before its next market
COST_ID = "cost-cal-v1:ecb38effb8f1"
ENV_ID = "ENV-2026.11.09"
WARMUP_DAYS, HOLDOUT_DAYS, BLOCK_DAYS = 90, 700, 5
REGISTERED_SHAPES: dict[str, tuple[int, int]] = {"w2": (330, 149), "w1": (700, 305)}
SMALL_SHAPES: dict[str, tuple[int, int]] = {"w2": (150, 60), "w1": (150, 60)}  # trials of the tools' tests only
SMALL_HOLDOUT = 150
S1_COUNT, TOP_K, PROMOTE_RATE = 60, 5, 0.05  # the budget of campaign c2
PRECHECK_UNITS = 13  # t5-r1's spec units in the pooled N (ADR-073 addendum; N 466 + 13 + 2 = 481)
BASE_FROM, BASE_TO = (2022, 4), (2022, 10)
OWN_WINDOW = "w2"  # the cell of every pair is `<family>@1d|top100|w2`; the other window confirms


def month_ns(y: int, m: int) -> int:
    return int(datetime(y, m, 1, tzinfo=UTC).timestamp()) * 10**9


def seed_of(*parts: object) -> int:
    """A sub-seed of the registered seed (the rule of tools/measure_funnel_power.py)."""
    return zlib.crc32("|".join(str(p) for p in parts).encode("utf-8")) % (2**31)


# ---- process boundaries (the tools pass these on; tests replace them)


def free_mb() -> float:
    from quant_research.adapters.jobhost import memory_sample

    return memory_sample()["available_ram"] / 2**20


def peak_mb() -> float:
    from quant_research.adapters.jobhost import memory_sample

    return memory_sample()["peak_working_set"] / 2**20


def memory_problem(free: float, minimum: float = MIN_FREE_MB) -> str | None:
    """Why no further market may start: the free memory is under the minimum (the caller exits 3; the same command
    resumes later, finished keys are skipped)."""
    if free < minimum:
        return f"free memory {free:.0f} MB < {minimum:.0f} MB; run the same command again later"
    return None


def run_git(repo: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git is not on PATH: the rows must name the code's commit")
    out = subprocess.run(  # noqa: S603 - fixed git subcommands, no shell
        [git, "-C", str(repo), *args], capture_output=True, text=True, check=True, timeout=30
    )
    return out.stdout.strip()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True, slots=True)
class Inputs:
    base: Panel
    setup: Mapping[str, Any]
    table: CostCalibration | None


def load_inputs(root: Path, *, setup_name: str = SETUP_NAME, cost_id: str = COST_ID) -> Inputs:
    """The registered base span (daily bars of the setup's symbols), the setup, and the cost table."""
    setup = cast(dict[str, Any], json.loads((root / "run" / setup_name).read_text(encoding="utf-8")))
    catalog = Catalog.open(root / "meta" / "catalog.db")
    try:
        base = load_panel(
            PointInTime(catalog),
            root,
            [str(s) for s in cast(Sequence[object], setup["symbols"])],
            first_bar_ns=month_ns(*BASE_FROM),
            last_bar_ns=month_ns(*BASE_TO) - DAY_NS,
            config=PanelConfig(DAY_NS),
            datasets=(KLINES, MARK),
        )
    finally:
        catalog.close()
    return Inputs(base, setup, load_validator_calibration(root, cost_id))


# ---- start checks


def start_problems(repo: Path, doc_name: str, expected_sha: str, git: Callable[..., str] = run_git) -> list[str]:
    """Why a registered call may not start (ADR-079 form, ADR-083 common block): the measured code must be the
    registration commit of the experiment's own document `doc_name`, unchanged."""
    out: list[str] = []
    if not expected_sha:
        out.append("REGISTRATION_SHA256 is empty: the measurement is not registered yet")
    doc = repo / doc_name
    if not doc.exists():
        out.append(f"the registration document {doc_name} is missing")
    elif expected_sha and sha256_file(doc) != expected_sha:
        out.append(f"{doc_name} does not hash to the registered sha256 {expected_sha[:12]}...")
    if git(repo, "status", "--porcelain"):
        out.append("the work tree has uncommitted changes (git status --porcelain is not empty)")
    head = git(repo, "rev-parse", "HEAD")
    last = git(repo, "log", "-1", "--format=%H", "--", doc_name)
    if head != last:
        out.append(
            f"HEAD {head[:12]} is not the registration commit {last[:12] or '-'} (the last to change the document)"
        )
    return out


def setup_problems(root: Path, expected_sha: str | None, *, setup_name: str = SETUP_NAME) -> list[str]:
    """Why a registered call may not start: the harness setup file is not the one the experiment registered (its
    start N, strengths and volumes decide the R0 bar and the planted signal and are in no settings digest).
    `expected_sha` None: the experiment registered no setup hash."""
    if expected_sha is None:
        return []
    path = root / "run" / setup_name
    if not path.exists():
        return [f"the harness setup {setup_name} is missing under {root.as_posix()}/run"]
    if sha256_file(path) != expected_sha:
        return [f"{setup_name} does not hash to the registered sha256 {expected_sha[:12]}..."]
    return []


# ---- the harness


@dataclass
class Markets:
    panels: dict[str, tuple[Panel, Panel]]
    closes: dict[str, F64]
    seed: int
    alpha: str
    strength: float
    # ADR-085 C1 (powerplan P4a): each window's whole evaluation span (selection + confirmation days, the same
    # warm-up), what an arm with `cross_span` "evaluation" runs its cross S3 on; a default arm never reads it
    spans: dict[str, Panel] = field(default_factory=dict[str, Panel])
    # powerplan P5c (E7): the signals planted in every window's market instead of `alpha` (`SyntheticSpec.plants`,
    # `plant_corr`); empty = today's single-alpha markets
    plants: tuple[Plant, ...] = ()
    plant_corr: float = 0.0


def _grid(panel: Panel) -> list[int]:
    return sorted({int(cast(int, v)) for v in cast(Sequence[object], panel.frame["decision_ns"].to_list())})


class Harness:
    def __init__(
        self,
        inputs: Inputs,
        work: Path,
        *,
        null: str = "neutral",
        shapes: Mapping[str, tuple[int, int]] = REGISTERED_SHAPES,
        holdout_days: int = HOLDOUT_DAYS,
        ledger_tag: str = "paired-harness",
        market_inputs: bool = False,
        market_column: str = DEFAULT_MARKET_COLUMN,
        market_frame: MarketFrame = DEFAULT_MARKET_FRAME,
        settle_funding: bool = False,
        funding_coupling: tuple[PlantShape, float] | None = None,
    ) -> None:
        self.base = inputs.base
        self.table = inputs.table
        setup = inputs.setup
        self.volumes = {str(k): float(v) for k, v in cast(Mapping[str, float], setup["quote_volume"]).items()}
        self.prior = {str(k): int(v) for k, v in cast(Mapping[str, int], setup["start_n"]).items()}
        self.prior["precheck"] = PRECHECK_UNITS
        self.strengths = {str(k): float(v) for k, v in cast(Mapping[str, float], setup["strengths"]).items()}
        self.rule = DecisionRule()
        self.null = null
        self.shapes = dict(shapes)
        self.holdout_days = holdout_days
        self.work = work
        self.ledger_tag = ledger_tag
        # powerplan P4b-2: every market of the harness carries the market-level supply (`SyntheticSpec.market_inputs`),
        # null markets too, so a family that reads it runs on all of them; off = the markets of before
        self.market_inputs = market_inputs
        # srcloop2: the panel column the series is shown as and how a market shape reads it; the defaults are
        # source 5's (the markets of before)
        self.market_column = market_column
        self.market_frame = market_frame
        # fimpl: every market of the harness (research windows, null markets and the holdout alike) settles its
        # funding, and a market that plants the coupling's shape pays the coupled rate (`SyntheticSpec`); off = the
        # markets of before. A coupling without settlement is refused here, as SyntheticSpec would on first use
        if funding_coupling is not None and not settle_funding:
            raise ValueError("funding_coupling needs settle_funding (an unpaid settlement couples nothing)")
        self.settle_funding = settle_funding
        self.funding_coupling = funding_coupling
        self._n = 0

    def spec(
        self, alpha: str, strength: float, days: int, *, plants: tuple[Plant, ...] = (), plant_corr: float = 0.0
    ) -> SyntheticSpec:
        """The market recipe: today's single alpha, or (powerplan P5c, E7) the `plants` with `plant_corr` in place
        of it (`alpha` "none" or a strength of 0; SyntheticSpec refuses both together). The market-level supply is
        in the market when the harness has `market_inputs` or a plant reads it (`MARKET_SHAPES`)."""
        kind = alpha if strength else "none"
        market = self.market_inputs or any(p.shape in MARKET_SHAPES for p in plants)
        coupling = self.funding_coupling  # only a market that plants its shape: a null market just settles
        if coupling is not None and not any(p.shape == coupling[0] for p in plants):
            coupling = None
        return SyntheticSpec(
            alpha=parse_alpha(kind),
            strength=strength,
            block_len=BLOCK_DAYS,
            hours=days + 1,
            null=cast(NullKind, self.null),  # SyntheticSpec checks it
            prefix_stable=True,
            plants=plants,
            plant_corr=plant_corr,
            market_inputs=market,
            market_column=self.market_column,
            market_frame=self.market_frame,
            settle_funding=self.settle_funding,
            funding_coupling=coupling,
        )

    def _split(self, panel: Panel, sel_days: int) -> tuple[Panel, Panel]:
        warm = WARMUP_DAYS * DAY_NS
        grid = _grid(panel)
        t0 = grid[0] + warm
        s1 = t0 + sel_days * DAY_NS
        return slice_panel(panel, t0, s1 - DAY_NS, warmup_ns=warm), slice_panel(
            panel, s1, grid[-1] - DAY_NS, warmup_ns=warm
        )

    def _span(self, panel: Panel) -> Panel:
        """The evaluation span of a window's market: `_split`'s selection start to its confirmation end."""
        warm = WARMUP_DAYS * DAY_NS
        grid = _grid(panel)
        return slice_panel(panel, grid[0] + warm, grid[-1] - DAY_NS, warmup_ns=warm)

    def markets(
        self, alpha: str, strength: float, seed: int, *, plants: tuple[Plant, ...] = (), plant_corr: float = 0.0
    ) -> Markets:
        """Every window's market of the pair (`seed + i` in the order of the shapes). `plants` / `plant_corr`
        (powerplan P5c, E7): the planted signals of every window's market, kept on the result for the judgment."""
        panels: dict[str, tuple[Panel, Panel]] = {}
        closes: dict[str, F64] = {}
        spans: dict[str, Panel] = {}
        for i, (w, (sel, conf)) in enumerate(self.shapes.items()):
            full = synthetic_panel(
                self.base,
                self.spec(alpha, strength, WARMUP_DAYS + sel + conf, plants=plants, plant_corr=plant_corr),
                seed=seed + i,
                inputs=True,
                quote_volume=self.volumes,
            )
            panels[w] = self._split(full, sel)
            spans[w] = self._span(full)
            closes[w] = hourly_closes(full)[2]
        return Markets(panels, closes, seed, alpha, strength, spans, plants, plant_corr)

    def _long(
        self,
        alpha: str,
        strength: float,
        seed: int,
        latency_ns: int | None,
        *,
        plants: tuple[Plant, ...] = (),
        plant_corr: float = 0.0,
    ) -> Panel:
        return synthetic_panel(
            self.base,
            self.spec(alpha, strength, WARMUP_DAYS + self.holdout_days, plants=plants, plant_corr=plant_corr),
            seed=seed,
            inputs=True,
            latency_ns=latency_ns,
            quote_volume=self.volumes,
        )

    def holdout(
        self,
        alpha: str,
        strength: float,
        seed: int,
        latency_ns: int | None = None,
        *,
        plants: tuple[Plant, ...] = (),
        plant_corr: float = 0.0,
    ) -> Panel:
        panel = self._long(alpha, strength, seed, latency_ns, plants=plants, plant_corr=plant_corr)
        warm = WARMUP_DAYS * DAY_NS
        grid = _grid(panel)
        return slice_panel(panel, grid[0] + warm, grid[-1] - DAY_NS, warmup_ns=warm)

    def oracle_confirmation(self, m: Markets) -> F64:
        """The oracle's daily pnl on the two confirmation splits joined (own window first), as
        tools/measure_funnel_power.py's `joined`. A planted market has no single-alpha oracle: refused (its plants'
        oracles are `null_pipeline.plant_oracle_pnls`)."""
        if m.plants:
            raise ValueError("a planted market has no single-alpha oracle (use the plants' oracles)")
        alpha = parse_alpha(m.alpha)
        return np.concatenate([oracle_tail(alpha, m.closes[w], conf) for w, (_sel, conf) in self.shapes.items()])

    def long_closes(
        self, alpha: str, strength: float, seed: int, *, plants: tuple[Plant, ...] = (), plant_corr: float = 0.0
    ) -> F64:
        """The close matrix of the long market `holdout(alpha, strength, seed, plants=...)` is cut from (warm-up and
        holdout days), for a plant's oracle on the synthetic holdout (powerplan P4b-2)."""
        return hourly_closes(self._long(alpha, strength, seed, None, plants=plants, plant_corr=plant_corr))[2]

    def oracle_holdout(self, alpha: str, strength: float, seed: int) -> F64:
        """The oracle's daily pnl on the synthetic holdout `holdout(alpha, strength, seed)` is cut from."""
        closes = hourly_closes(self._long(alpha, strength, seed, None))[2]
        return oracle_tail(parse_alpha(alpha), closes, self.holdout_days)

    def pooled_n(self) -> int:
        """The N of the pooled bar of a pair's one batch (the start N, the pre-check units and its own two)."""
        return pooled_n([], self.prior)

    @contextmanager
    def session(self) -> Generator[Session]:
        self._n += 1
        ses = Session(self, self.work / f"s{self._n}")
        try:
            yield ses
        finally:
            ses.close()


@dataclass(frozen=True, slots=True)
class S2Trial:
    trial_id: int
    status: str
    metrics: Mapping[str, object]


class Session:
    """One temporary catalog + research store + ledger, deleted on close."""

    def __init__(self, h: Harness, folder: Path) -> None:
        self.h = h
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.cat = Catalog.open(folder / "c.db")
        bootstrap(self.cat)
        self.store = ResearchStore.open(folder / "r.db")
        self.ledger = TrialLedger(self.store, env_id=ENV_ID, code_sha=h.ledger_tag)
        self.closed = False

    def close(self) -> None:
        self.store.close()
        self.cat.close()
        shutil.rmtree(self.folder, ignore_errors=True)
        self.closed = True

    def _open(self) -> None:
        if self.closed:
            raise RuntimeError("the session is closed: its databases are gone (read inside the batch session)")

    def evaluate(
        self, spec: StrategySpec, panel: Panel, *, seed: int, fold: str, config: RunConfig | None = None
    ) -> F64:
        """The daily pnl of one event-engine backtest: at the calibrated S3 costs, or under `config`. An empty
        series when the run did not finish."""
        cfg = stage_config("event", seed, self.h.table) if config is None else config
        out = run_backtest(spec, panel, self.cat, self.ledger, cfg, stage="S3", fold=fold)
        if out.status != "done":
            return np.zeros(0)
        return self.pnl(int(out.trial_id))

    def pnl(self, trial_id: int) -> F64:
        row = self.store.conn.execute("select pnl_daily from backtest_run where trial_id = ?", (trial_id,)).fetchone()
        return unblob(bytes(row[0])) if row is not None and row[0] is not None else np.zeros(0)

    def spec_of(self, trial_id: int) -> StrategySpec:
        """The spec a trial ran (its experiment row): only while this session is open."""
        self._open()
        row = self.store.conn.execute(
            "select e.spec_json from trial t join experiment e on e.experiment_key = t.experiment_key "
            "where t.trial_id = ?",
            (trial_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"trial {trial_id} is not in this session")
        return parse_spec(str(row[0]))

    def tags_of(self, trial_id: int) -> Mapping[str, object]:
        self._open()
        row = self.store.conn.execute("select metrics_json from trial where trial_id = ?", (trial_id,)).fetchone()
        return cast(Mapping[str, object], json.loads(str(row[0]))) if row is not None and row[0] else {}

    def trial_count(self) -> int:
        self._open()
        return int(self.store.conn.execute("select count(*) from trial").fetchone()[0])

    def s2_trials(self, fold: str) -> list[S2Trial]:
        """The batch's S2 trials (its fold; the bandit's reward run has a fold of its own), in trial order."""
        self._open()
        rows = self.store.conn.execute(
            "select trial_id, status, metrics_json from trial where fold = ? and stage = 'S2' order by trial_id",
            (fold,),
        ).fetchall()
        return [
            S2Trial(int(tid), str(status), cast(Mapping[str, object], json.loads(str(mj))) if mj is not None else {})
            for tid, status, mj in rows
        ]


@dataclass(frozen=True, slots=True)
class ArmSpec:
    """One arm of a pair: how its campaign batch selects, what its stages cost and (ADR-085 C1) what its cross S3
    runs on. The default cross span is left out of `settings()`, so the digests that hash an arm's settings (E3,
    E2) are what they were.
    Powerplan P5c (E7), each left out of `settings()` and of the arm's row at its default: the ridge cell's
    `ridge_alphas`, `model_terms` and `model_choice_n` and the pre-fixed bundles `prefixed` (ADR-085 A3 / A2),
    passed to the campaign and checked by it as `CampaignConfig` checks them (the alphas are kept in its one form,
    a tuple of floats), and `cross_defect`, the leakage defect of a C1 arm (it needs `cross_span` "evaluation"),
    which stays in the harness: the campaign runs whatever cross panel it is handed.
    Powerplan P4b-3: `cost_defect` "under" with `cost_scale` (in (0, 1)), the cost-underestimate defect of a
    calibrated arm (`table`), also kept in the harness: the campaign gets the calibrated arm's configuration and only
    another table. Both are in `settings()` only when the defect is set. The scaled table lowers the half spreads and
    the impact k; the taker fee is not in the table and stays, and a symbol the table has no estimate for keeps the
    unscaled cost prior.
    fimpl: `funding_defect` "omit", the funding-omission defect of a calibrated funnel arm: its campaign pays no
    funding settlement in S2, the own S3 and the cross S3 (`run_campaign(funding=)`), the validator's judgment pays
    them. In `settings()` only when set. Not with `cost_defect` (one defect an arm), not on a prior-cost, f1b or
    pre-fixed arm (those batches build their stage runs elsewhere)."""

    name: str
    selection_rule: SelectionRule
    selection_sr: SelectionSR
    cost: ArmCost
    cross_span: CrossSpan = "confirmation"
    ridge_alphas: tuple[float, ...] = RIDGE_ALPHAS
    model_terms: tuple[str, ...] | None = None
    model_choice_n: ModelChoiceN = "s3"
    prefixed: tuple[str, ...] = ()
    cross_defect: CrossDefect | None = None
    cost_defect: CostDefect | None = None
    cost_scale: float = DEFAULT_COST_SCALE
    funding_defect: FundingDefect | None = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("an arm has a name")
        if self.cross_span not in ("confirmation", "evaluation"):
            raise ValueError(f"cross_span must be 'confirmation' or 'evaluation', got {self.cross_span!r}")
        if self.selection_rule not in ("funnel", "f1b"):
            raise ValueError(f"selection_rule must be 'funnel' or 'f1b', got {self.selection_rule!r}")
        if self.selection_sr not in ("raw", "residual"):
            raise ValueError(f"selection_sr must be 'raw' or 'residual', got {self.selection_sr!r}")
        if self.cost not in ("calibrated", "prior"):
            raise ValueError(f"cost must be 'calibrated' or 'prior', got {self.cost!r}")
        if self.selection_rule == "f1b" and self.selection_sr != "raw":
            raise ValueError("an f1b arm ranks and judges by the raw SR (ADR-079): selection_sr 'raw'")
        if self.cross_defect not in (None, "own_span"):
            raise ValueError(f"cross_defect must be None or 'own_span', got {self.cross_defect!r}")
        if self.cross_defect is not None and self.cross_span != "evaluation":
            raise ValueError(
                "cross_defect 'own_span' is a C1 arm's defect: it needs cross_span 'evaluation' (the runner asks for a"
                " cross panel only then)"
            )
        if self.cost_defect not in (None, "under"):
            raise ValueError(f"cost_defect must be None or 'under', got {self.cost_defect!r}")
        if self.cost_defect is not None and self.cost != "calibrated":
            raise ValueError("cost_defect 'under' scales the calibration table: it needs cost 'calibrated'")
        scale = cast(object, self.cost_scale)  # boundary: a caller's literal
        if isinstance(scale, bool) or not isinstance(scale, int | float) or not 0 < scale < 1:  # NaN fails too
            raise ValueError(f"cost_scale must be a number in (0, 1), got {self.cost_scale!r}")
        if self.cost_defect is None and self.cost_scale != DEFAULT_COST_SCALE:
            raise ValueError(f"cost_scale {self.cost_scale!r} belongs to a cost_defect arm (none is set)")
        if self.funding_defect not in (None, "omit"):
            raise ValueError(f"funding_defect must be None or 'omit', got {self.funding_defect!r}")
        if self.funding_defect is not None:
            if self.cost_defect is not None:
                raise ValueError("an arm carries one defect: funding_defect 'omit' cannot join cost_defect 'under'")
            if self.cost != "calibrated" or self.selection_rule != "funnel" or self.prefixed:
                raise ValueError(
                    "funding_defect 'omit' is a calibrated funnel arm's defect (cost 'calibrated', selection_rule"
                    " 'funnel', no prefixed bundle): the other batches build their stage runs elsewhere"
                )
        try:  # the campaign's own checks of the fields it receives, and its one form of the alphas
            config = campaign_config(self, 0)
        except ValueError as e:
            raise ValueError(f"arm {self.name}: {e}") from e
        object.__setattr__(self, "ridge_alphas", config.ridge_alphas)

    def extra_settings(self) -> dict[str, object]:
        """The P5c fields that are not at their defaults, as the campaign's identity names them (the bundle ids and
        the terms as sets), and the defects (P4b-3: the cost defect with its scale)."""
        identity = campaign_config(self, 0).identity()
        out: dict[str, object] = {key: identity[key] for key in CAMPAIGN_FIELDS if key in identity}
        if self.cross_defect is not None:
            out["cross_defect"] = self.cross_defect
        if self.cost_defect is not None:
            out["cost_defect"] = self.cost_defect
            out["cost_scale"] = float(self.cost_scale)
        if self.funding_defect is not None:
            out["funding_defect"] = self.funding_defect
        return out

    def settings(self) -> dict[str, object]:
        out: dict[str, object] = {
            "selection_rule": self.selection_rule,
            "selection_sr": self.selection_sr,
            "cost": self.cost,
        }
        if self.cross_span != "confirmation":
            out["cross_span"] = self.cross_span
        return out | self.extra_settings()

    def table(self, h: Harness) -> CostCalibration | None:
        """The table the campaign's stages and S1 cost with: the harness's for a calibrated arm, none for a prior one,
        and for a cost-defect arm the harness's scaled by `cost_scale` (a new table id; refused on a harness without
        a table). The validator's judgment never reads this: it costs with `h.table` (`judge`)."""
        if self.cost != "calibrated":
            return None
        if self.cost_defect is None:
            return h.table
        if h.table is None:
            raise ValueError(f"arm {self.name}: cost_defect 'under' needs the harness's calibration table (none given)")
        return scaled(h.table, self.cost_scale)


@dataclass(frozen=True, slots=True)
class ArmRead:
    """Everything a batch left that the pair needs, read before its session closed."""

    cause: str
    summary: dict[str, object]
    flags: dict[str, bool]
    spec: StrategySpec | None  # the S3 spec (the funnel: the best S2's point; F1b: the combination)
    members: tuple[int, ...]  # F1b: the combined grid indices (empty for the funnel)
    fold: str  # the fold of the batch's S1 / S2 / S3 trials
    batch_seed: int  # the seed the batch's stages ran with
    recorded: dict[str, object] = field(default_factory=dict[str, object])  # what the record hook returned
    # powerplan P5c: the arm's `extra_settings()` (empty for every arm of before) and the recipe of the markets the
    # batch ran on (`Markets.plants`, `plant_corr`), which its judgment must use too
    settings: dict[str, object] = field(default_factory=dict[str, object])
    plants: tuple[Plant, ...] = ()
    plant_corr: float = 0.0


RecordHook = Callable[[Session, ArmRead], Mapping[str, object]]


def campaign_config(arm: ArmSpec, seed: int) -> CampaignConfig:
    """One batch of the c2 budget on the v5 spaces under raw N and R0, as the registered pairs run it."""
    return CampaignConfig(
        seed=seed,
        s1_count=S1_COUNT,
        top_k=TOP_K,
        promote_rate=PROMOTE_RATE,
        s3_top=1,
        s3_random_rate=0.0,
        space_version=5,
        n_rule="raw",
        max_batches=1,
        selection_sr=arm.selection_sr,
        min_s1_exposure=0.0,
        selection_rule=arm.selection_rule,
        cross_span=arm.cross_span,
        ridge_alphas=arm.ridge_alphas,
        model_terms=arm.model_terms,
        model_choice_n=arm.model_choice_n,
        prefixed=arm.prefixed,
    )


def arm_family_problem(arm: ArmSpec, family: str) -> str | None:
    """Why `arm` may not run a batch of the cell family `family` (powerplan P5c review): a prefixed arm (ADR-085 A2)
    runs only the cells `a2.<id>` of its own bundles, an arm with ridge settings that are not the defaults (A3)
    only the ridge cell, and an f1b arm no bundle. None: it may (every arm of before may run any family)."""
    if arm.selection_rule == "f1b" and (arm.prefixed or is_prefixed(family)):
        return f"arm {arm.name}: an f1b arm runs no pre-fixed bundle (ADR-079 rule cells only), asked {family!r}"
    if arm.prefixed:
        if not is_prefixed(family):
            return f"arm {arm.name}: a prefixed arm runs only the cells a2.<id> of its bundles, asked {family!r}"
        if bundle_id_of(family) not in arm.prefixed:
            return f"arm {arm.name}: {family!r} is not one of its bundles {list(arm.prefixed)}"
    ridge = (arm.ridge_alphas != RIDGE_ALPHAS, arm.model_terms is not None, arm.model_choice_n != "s3")
    if any(ridge) and family != RIDGE_SPACE_FAMILY:
        return f"arm {arm.name}: ridge settings belong to the ridge cell ({RIDGE_SPACE_FAMILY!r}), asked {family!r}"
    return None


def cross_panels_of(arm: ArmSpec, m: Markets, cell: Cell) -> CrossPanels:
    """The cross-panel provider of `arm`'s batch of `cell` (the runner asks it only under `cross_span`
    "evaluation", with the OTHER window's cell): that window's evaluation span; under the leakage defect
    (`cross_defect` "own_span") the evaluation span of the batch's OWN window `cell.window`, whatever it is asked
    for. ValueError when the markets hold no such span."""
    if arm.cross_defect == "own_span":
        if cell.window not in m.spans:
            raise ValueError(f"arm {arm.name}: the markets hold no evaluation span of the own window")
        own = m.spans[cell.window]
        return lambda _other: own
    if arm.cross_span == "evaluation" and any(w not in m.spans for w in m.panels if w != cell.window):
        raise ValueError(f"arm {arm.name}: the markets hold no evaluation span of the other window")
    return lambda c: m.spans[c.window]


def run_arm(
    h: Harness,
    m: Markets,
    family: str,
    arm: ArmSpec,
    seed: int,
    record: RecordHook | None = None,
    *,
    run_id: str | None = None,
    bundles: Sequence[PrefixedBundle] | None = None,
) -> ArmRead:
    """ONE campaign batch of `arm` on the cell `<family>@1d|top100|w2` of the markets `m`. `record` is called while
    the batch's session is open (its trials can be read) and what it returns is kept on the read; it evaluates in
    another session, and a hook that left a trial in this one is refused. An arm with `cross_span` "evaluation"
    (ADR-085 C1) runs its cross S3 on `m.spans` of the other window, a defect arm on the own window's
    (`cross_panels_of`); markets without them are refused. `bundles` (powerplan P5c): the registry of pre-fixed
    bundles a `prefixed` arm's cell `a2.<id>` is looked up in (None: `search.prefixed.REGISTERED_BUNDLES`). An arm
    whose fields do not fit `family` (`arm_family_problem`) is refused before anything runs."""
    if (problem := arm_family_problem(arm, family)) is not None:
        raise ValueError(problem)
    config = campaign_config(arm, seed)
    cell = Cell(family, "1d", 100, OWN_WINDOW)
    cross = cross_panels_of(arm, m, cell)
    name = run_id if run_id is not None else f"{arm.name}-{family}-{seed}"
    with h.session() as ses:
        state = CampaignState.new(name, [cell], max_pulls=1)
        run_campaign(
            state,
            FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0)),
            ledger=ses.ledger,
            catalog=ses.cat,
            panels=lambda c: m.panels[c.window],
            cross_panels=cross,  # asked only by an evaluation-span arm
            config=config,
            gate=lambda: (True, ""),
            stop=lambda: False,
            persist=lambda _s, _b: None,
            prior_s3=h.prior,
            calibration=arm.table(h),
            s1_calibrated=arm.cost == "calibrated",
            bundles=bundles,
            funding="settle" if arm.funding_defect is None else arm.funding_defect,
        )
        if not state.history:
            raise RuntimeError(f"{name}: the batch did not run")
        entry = state.history[0]
        summary = dict(cast(Mapping[str, object], entry["summary"]))
        cause = str(entry["cause"])
        tid = summary.get("s3_trial_id")
        spec = ses.spec_of(int(cast(int, tid))) if tid is not None else None
        members: tuple[int, ...] = ()
        if arm.selection_rule == "f1b" and tid is not None:
            grid = signal_grid(space_of(f"{family}@1d/v5"))
            tags = ses.tags_of(int(cast(int, tid)))
            points = [point_from_json(cast(Mapping[str, object], p)) for p in cast(list[object], tags["members"])]
            members = tuple(grid.index(p) for p in points)
        read = ArmRead(
            cause,
            summary,
            rule_candidates(summary, cause),
            spec,
            members,
            fold=f"{name}:{cell.key}:0",
            batch_seed=batch_seed(config.seed, cell, 0),
            settings=arm.extra_settings(),
            plants=m.plants,
            plant_corr=m.plant_corr,
        )
        if record is not None:
            before = ses.trial_count()
            recorded = dict(record(ses, read))
            if ses.trial_count() != before:
                raise RuntimeError(f"{name}: the record hook evaluated in the arm's own session")
            read = replace(read, recorded=recorded)
    return read


def joined_confirmation(ses: Session, m: Markets, spec: StrategySpec, config: RunConfig, *, tag: str) -> F64 | None:
    """The daily pnl of `spec` under `config` on the two confirmation splits joined (own window first), each split
    its own backtest in `ses`; None when a run did not finish. `ses` is a session of the caller's (a record hook's
    side session), never the arm's."""
    parts: list[F64] = []
    for w in ses.h.shapes:
        out = run_backtest(spec, m.panels[w][1], ses.cat, ses.ledger, config, stage="S3", fold=f"{tag}:{w}")
        if out.status != "done":
            return None
        parts.append(ses.pnl(int(out.trial_id)))
    return np.concatenate(parts)


def judge_at(flags: Mapping[str, bool], names: Sequence[str]) -> bool:
    """Whether a batch is judged by the validator: any of the named stage-1 flags is set."""
    return any(flags.get(name) is True for name in names)


def judge(
    h: Harness,
    read: ArmRead,
    alpha: str,
    strength: float,
    seed: int,
    *,
    plants: tuple[Plant, ...] = (),
    plant_corr: float = 0.0,
) -> dict[str, object]:
    """The validator's C4 verdict on the batch's S3 spec, on the pair's own synthetic holdout, at max(calibrated,
    prior) costs whatever the arm's own cost. `plants` / `plant_corr` (powerplan P5c): the recipe of the planted
    markets the batch ran on; the holdout (seed + 7, as for a single alpha) is planted with the same, and a recipe
    that is not the read's own is refused."""
    if read.spec is None:
        raise ValueError("a judged batch without an S3 spec")
    if (plants, plant_corr) != (read.plants, read.plant_corr):
        raise ValueError(
            f"the judgment's plants {plants} / {plant_corr} are not those of the batch's markets"
            f" {read.plants} / {read.plant_corr}"
        )
    spec = read.spec

    def holdout_at(latency_ns: int | None) -> Panel:
        return h.holdout(alpha, strength, seed + 7, latency_ns, plants=plants, plant_corr=plant_corr)

    with h.session() as ses:
        hold = holdout_at(None)
        v = holdout_evaluation(
            spec,
            hold,
            ses.cat,
            ses.ledger,
            h.rule,
            in_sample_sr=in_sample_sr_of(read.summary),
            seed=seed,
            panel_at_latency=holdout_at,
            calibration=h.table,
        )
    return {"passed": bool(v.passed), "reasons": list(v.reasons), "insufficient": bool(v.insufficient)}


def arm_row(
    h: Harness, read: ArmRead, alpha: str, strength: float, seed: int, *, judge_on: Sequence[str] = ("r1",)
) -> dict[str, object]:
    """The arm's part of a row: the decision fields, and the verdict when a flag of `judge_on` is set (on the
    holdout planted like the batch's markets). Powerplan P5c: an arm's settings that are not at their defaults
    (`ArmSpec.extra_settings`) and, under `model_choice_n` "candidates", the points the batch added to its N
    (`choice_n`, 0 when it compared fewer than two); an arm of before gets none of these fields."""
    s = read.summary
    out: dict[str, object] = {
        "cause": read.cause,
        **read.flags,
        "pooled_sr": s.get("pooled_sr"),
        "pooled_threshold": s.get("pooled_threshold"),
        "pooled_days": s.get("pooled_days"),
        "s3_sr": s.get("s3_sr"),
        "spec_family": None if read.spec is None else read.spec.family,
        "components": None if read.spec is None else len(read.spec.components),
    }
    if s.get("f1b_members") is not None:
        out |= {"members": list(read.members), "combo_off_share": s.get("combo_off_share"), "diluted": s.get("diluted")}
    out |= read.settings
    if read.settings.get("model_choice_n") == "candidates":
        out["choice_n"] = choice_count(s)
    if judge_at(read.flags, judge_on):
        if read.plants or read.plant_corr:
            out["verdict"] = judge(h, read, alpha, strength, seed, plants=read.plants, plant_corr=read.plant_corr)
        else:  # the call of before (tools' tests replace `judge` with a function of these five arguments)
            out["verdict"] = judge(h, read, alpha, strength, seed)
    return out


# ---- rows and state


def read_rows(path: Path) -> list[dict[str, object]]:
    """The finished rows. A last line without its newline is a row a killed process was still writing: it is not
    a finished row (its key runs again, `append_row` cuts it). A damaged line WITH its newline raises."""
    if not path.exists():
        return []
    text = path.read_bytes().decode("utf-8")
    if text and not text.endswith("\n"):
        text = text[: text.rfind("\n") + 1]
    return [cast(dict[str, object], json.loads(line)) for line in text.splitlines() if line.strip()]


def append_row(path: Path, row: Mapping[str, object]) -> int:
    """Append one finished row. A cut last line (see `read_rows`) is dropped first; returns the bytes dropped."""
    path.parent.mkdir(parents=True, exist_ok=True)
    dropped = 0
    if path.exists():
        data = path.read_bytes()
        if data and not data.endswith(b"\n"):
            dropped = len(data) - data.rfind(b"\n") - 1
            path.write_bytes(data[: data.rfind(b"\n") + 1])
    with path.open("ab") as f:
        f.write((json.dumps(row, default=float) + "\n").encode("utf-8"))
    return dropped


@dataclass(frozen=True, slots=True)
class Provenance:
    code_sha: str
    settings_digest: str
    registration_sha256: str
    trial: bool


def provenance(
    repo: Path, doc_name: str, settings_digest: str, *, trial: bool, git: Callable[..., str] = run_git
) -> Provenance:
    """What every row carries: HEAD (marked when src or tools differ from it), the settings digest, the sha256 of
    the registration document as it is on disk ("" without one) and whether the run is a trial."""
    head = git(repo, "rev-parse", "HEAD")
    dirty = git(repo, "status", "--porcelain", "--", "src", "tools")
    doc = repo / doc_name
    return Provenance(
        code_sha=head + ("+dirty" if dirty else ""),
        settings_digest=settings_digest,
        registration_sha256=sha256_file(doc) if doc.exists() else "",
        trial=trial,
    )
