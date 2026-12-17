"""ADR-079 decision 5: the F1b confirmation measurement (registration docs/measurements/2026-12-09-f1b-confirm-
registration.md). Arm A = the funnel, arm B = F1b, paired on the same synthetic markets of harness v2.1.

    uv run python tools/measure_f1b_confirm.py --check-only
    uv run python tools/measure_f1b_confirm.py signal --alpha slow_reversion
    uv run python tools/measure_f1b_confirm.py signal --alpha cross
    uv run python tools/measure_f1b_confirm.py null --kind neutral
    uv run python tools/measure_f1b_confirm.py null --kind bootstrap
    uv run python tools/measure_f1b_confirm.py --report
    (trials: add --trial [--seed S] [--limit N]; never a registered seed, never judged)
    (another experiment of the same design: add --experiment e1 to every call; default f1b)

`--experiment e1` (ADR-083 decision 5, powerplan P2) runs the same pairs on E1's seeds (71 / 71 / 72) into its own
state folder (`run/e1-f1b-r0`), under its own registration document, sha256 and settings digest, and its report
judges at the stage-1 rule R0 with the reproduction check (c). The run path is the same for both.

One signal pair = one synthetic market (shaped like w2 and w1, the alpha planted at z 4) on which BOTH arms run one
campaign batch of the alpha's rule cell (`<family>@1d|top100|w2`) with the real runner (space version 5, raw N,
the calibrated costs, `s3_random_rate` 0); a batch whose stage-1 flags (`funnel_power.rule_candidates`) make it an R1
candidate is judged by the validator (`holdout_evaluation`, `DecisionRule()` = C4) on its own synthetic holdout. The
true SR of each arm's chosen spec is measured on 7 ruler markets of 700 days; arm B's = the members' mean ruler pnl
(an equal combination's pnl is that mean, f1bdesign 2-0). A null batch = the same on a market without alpha.

Everything a batch left that is needed later (the S3 spec, the stage-1 flags, F1b's members) is read while the
batch's session is open: a session deletes its databases on close (the 2-1 bug of 2026-12-09).

Before a registered call: the work tree is clean, the registration document's sha256 is REGISTRATION_SHA256's, and
HEAD is the commit that last changed that document (the registration commit); otherwise exit 3. Before every market:
free memory >= 3,000 MB, otherwise exit 3 (resume by calling again: finished keys are skipped). Every row carries
its code_sha, settings digest (`f1b_confirm.digest` of the experiment), seed and the registration sha256. `--report`
judges the rows only when the registered key set is whole (`f1b_confirm.report_problems`)."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
import zlib
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import numpy as np

from quant_research.backtest.cost_calibration import CostCalibration
from quant_research.backtest.panel import Panel, PanelConfig, load_panel, slice_panel
from quant_research.backtest.run import run_backtest, unblob
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog
from quant_research.data.access import PointInTime
from quant_research.research.ledger import TrialLedger
from quant_research.research.store import ResearchStore
from quant_research.search.bandit import BanditPrior, FamilyBandit
from quant_research.search.campaign import CampaignState, Cell
from quant_research.search.campaign_runner import CampaignConfig, SelectionRule, run_campaign, stage_config
from quant_research.search.pipeline import point_from_json
from quant_research.search.residual import sr_of
from quant_research.strategy.ops import KLINES, MARK
from quant_research.strategy.space import build_point, signal_grid, space_of
from quant_research.strategy.spec import StrategySpec, parse_spec
from quant_research.validator.f1b_confirm import (
    ALPHAS,
    CELL_FAMILY,
    EXPERIMENTS,
    F1B,
    MIN_FREE_MB,
    NULL_MARKETS,
    NULLS,
    PAIRS_PER_ALPHA,
    RULER_MARKETS,
    TRIAL_SEED,
    Experiment,
    NullName,
    Z,
    digest,
    judgment,
    null_key,
    report_problems,
    signal_key,
)
from quant_research.validator.funnel_power import REGISTERED_SEEDS, in_sample_sr_of, oracle_tail, rule_candidates
from quant_research.validator.null_pipeline import (
    DAY_NS,
    NullKind,
    SyntheticSpec,
    holdout_evaluation,
    hourly_closes,
    parse_alpha,
    synthetic_panel,
)
from quant_research.validator.process import load_validator_calibration
from quant_research.validator.verdict import DecisionRule

F64 = np.ndarray[Any, np.dtype[np.float64]]
REPO = Path(__file__).resolve().parents[1]
DATA_ROOT = Path("C:/dev/qr-data")
SETUP_NAME = "funnel-power-m4v21.setup.json"  # the harness v2.1 setup (symbols, volumes, strengths, start N); read only
# sha256 of each experiment's registration document, pinned with the document's registration (F1b: ADR-079, in the
# code commit just before the document's own commit). Empty = not registered yet: every non-trial call exits 3
REGISTRATION_SHA256: dict[str, str] = {
    "f1b": "6cc6ddce79f66fa28a008d5469bcc00ad8869e96a3b473a0f92ad14a95e73cc7",
    "e1": "897eca7d399b8eee392307ee61b9006d6ee66e09c91811c686da85a29f88a649",
}
# sha256 of the harness setup file an experiment registered (start N, strengths, volumes: they decide the R0 bar and
# the planted signal, and they are in no settings digest). F1b registered none; E1's is in its registration document
SETUP_SHA256: dict[str, str] = {"e1": "70a0df42c08a617554c6feef3ed34552086e2c5086dfecd3acaf3bd0600833d4"}
EXIT_REFUSED = 3
COST_ID = "cost-cal-v1:ecb38effb8f1"
ENV_ID = "ENV-2026.11.09"
WARMUP_DAYS, HOLDOUT_DAYS, BLOCK_DAYS = 90, 700, 5
REGISTERED_SHAPES: dict[str, tuple[int, int]] = {"w2": (330, 149), "w1": (700, 305)}
SMALL_SHAPES: dict[str, tuple[int, int]] = {"w2": (150, 60), "w1": (150, 60)}  # --trial --small only (tests)
SMALL_HOLDOUT = 150
S1_COUNT, TOP_K, PROMOTE_RATE = 60, 5, 0.05  # the budget of campaign c2
PRECHECK_UNITS = 13  # t5-r1's spec units in the pooled N (ADR-073 addendum; N 466 + 13 + 2 = 481)
BASE_FROM, BASE_TO = (2022, 4), (2022, 10)


def month_ns(y: int, m: int) -> int:
    return int(datetime(y, m, 1, tzinfo=UTC).timestamp()) * 10**9


def seed_of(*parts: object) -> int:
    """A sub-seed of the registered seed (the rule of tools/measure_funnel_power.py)."""
    return zlib.crc32("|".join(str(p) for p in parts).encode("utf-8")) % (2**31)


# ---- process boundaries (tests replace these)


def free_mb() -> float:
    from quant_research.adapters.jobhost import memory_sample

    return memory_sample()["available_ram"] / 2**20


def peak_mb() -> float:
    from quant_research.adapters.jobhost import memory_sample

    return memory_sample()["peak_working_set"] / 2**20


def run_git(repo: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise SystemExit("git is not on PATH: the rows must name the code's commit")
    out = subprocess.run(  # noqa: S603 - fixed git subcommands, no shell
        [git, "-C", str(repo), *args], capture_output=True, text=True, check=True, timeout=30
    )
    return out.stdout.strip()


@dataclass(frozen=True, slots=True)
class Inputs:
    base: Panel
    setup: Mapping[str, Any]
    table: CostCalibration | None


def load_inputs(root: Path) -> Inputs:
    """The registered base span (daily bars of the setup's symbols), the setup, and the cost table."""
    setup = cast(dict[str, Any], json.loads((root / "run" / SETUP_NAME).read_text(encoding="utf-8")))
    catalog = Catalog.open(root / "meta" / "catalog.db")
    try:
        base = load_panel(
            PointInTime(catalog),
            root,
            list(setup["symbols"]),
            first_bar_ns=month_ns(*BASE_FROM),
            last_bar_ns=month_ns(*BASE_TO) - DAY_NS,
            config=PanelConfig(DAY_NS),
            datasets=(KLINES, MARK),
        )
    finally:
        catalog.close()
    return Inputs(base, setup, load_validator_calibration(root, COST_ID))


# ---- start checks


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def start_problems(repo: Path, doc_name: str, expected_sha: str, git: Callable[..., str] = run_git) -> list[str]:
    """Why a registered call may not start (ADR-079): the measured code must be the registration commit of the
    experiment's own document `doc_name`, unchanged."""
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


def setup_problems(root: Path, experiment: str) -> list[str]:
    """Why a registered call may not start: the harness setup file is not the one the experiment registered."""
    expected = SETUP_SHA256.get(experiment)
    if expected is None:
        return []
    path = root / "run" / SETUP_NAME
    if not path.exists():
        return [f"the harness setup {SETUP_NAME} is missing under {root.as_posix()}/run"]
    if sha256_file(path) != expected:
        return [f"{SETUP_NAME} does not hash to the registered sha256 {expected[:12]}..."]
    return []


# ---- the harness


@dataclass
class Markets:
    panels: dict[str, tuple[Panel, Panel]]
    closes: dict[str, F64]
    seed: int
    alpha: str
    strength: float


class Harness:
    def __init__(
        self,
        inputs: Inputs,
        work: Path,
        *,
        null: str = "neutral",
        shapes: Mapping[str, tuple[int, int]] = REGISTERED_SHAPES,
        holdout_days: int = HOLDOUT_DAYS,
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
        self._n = 0

    def spec(self, alpha: str, strength: float, days: int) -> SyntheticSpec:
        kind = alpha if strength else "none"
        return SyntheticSpec(
            alpha=parse_alpha(kind),
            strength=strength,
            block_len=BLOCK_DAYS,
            hours=days + 1,
            null=cast(NullKind, self.null),  # one of NULLS; SyntheticSpec checks it
            prefix_stable=True,
        )

    def _split(self, panel: Panel, sel_days: int) -> tuple[Panel, Panel]:
        warm = WARMUP_DAYS * DAY_NS
        grid = sorted(set(panel.frame["decision_ns"].to_list()))
        t0 = int(grid[0]) + warm
        s1 = t0 + sel_days * DAY_NS
        return slice_panel(panel, t0, s1 - DAY_NS, warmup_ns=warm), slice_panel(
            panel, s1, int(grid[-1]) - DAY_NS, warmup_ns=warm
        )

    def markets(self, alpha: str, strength: float, seed: int) -> Markets:
        panels: dict[str, tuple[Panel, Panel]] = {}
        closes: dict[str, F64] = {}
        for i, (w, (sel, conf)) in enumerate(self.shapes.items()):
            full = synthetic_panel(
                self.base,
                self.spec(alpha, strength, WARMUP_DAYS + sel + conf),
                seed=seed + i,
                inputs=True,
                quote_volume=self.volumes,
            )
            panels[w] = self._split(full, sel)
            closes[w] = hourly_closes(full)[2]
        return Markets(panels, closes, seed, alpha, strength)

    def long_market(self, alpha: str, strength: float, seed: int) -> tuple[Panel, F64]:
        full = synthetic_panel(
            self.base,
            self.spec(alpha, strength, WARMUP_DAYS + self.holdout_days),
            seed=seed,
            inputs=True,
            quote_volume=self.volumes,
        )
        warm = WARMUP_DAYS * DAY_NS
        grid = sorted(set(full.frame["decision_ns"].to_list()))
        panel = slice_panel(full, int(grid[0]) + warm, int(grid[-1]) - DAY_NS, warmup_ns=warm)
        return panel, hourly_closes(full)[2]

    def holdout(self, alpha: str, strength: float, seed: int, latency_ns: int | None = None) -> Panel:
        spec = self.spec(alpha, strength, WARMUP_DAYS + self.holdout_days)
        panel = synthetic_panel(
            self.base, spec, seed=seed, inputs=True, latency_ns=latency_ns, quote_volume=self.volumes
        )
        warm = WARMUP_DAYS * DAY_NS
        grid = sorted(set(panel.frame["decision_ns"].to_list()))
        return slice_panel(panel, int(grid[0]) + warm, int(grid[-1]) - DAY_NS, warmup_ns=warm)

    @contextmanager
    def session(self) -> Generator[Session]:
        self._n += 1
        ses = Session(self, self.work / f"s{self._n}")
        try:
            yield ses
        finally:
            ses.close()


class Session:
    """One temporary catalog + research store + ledger, deleted on close."""

    def __init__(self, h: Harness, folder: Path) -> None:
        self.h = h
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.cat = Catalog.open(folder / "c.db")
        bootstrap(self.cat)
        self.store = ResearchStore.open(folder / "r.db")
        self.ledger = TrialLedger(self.store, env_id=ENV_ID, code_sha="f1b-confirm")
        self.closed = False

    def close(self) -> None:
        self.store.close()
        self.cat.close()
        shutil.rmtree(self.folder, ignore_errors=True)
        self.closed = True

    def evaluate(self, spec: StrategySpec, panel: Panel, *, seed: int, fold: str) -> F64:
        """The daily pnl of one event-engine backtest (S3 costs)."""
        out = run_backtest(
            spec, panel, self.cat, self.ledger, stage_config("event", seed, self.h.table), stage="S3", fold=fold
        )
        if out.status != "done":
            return np.zeros(0)
        return self.pnl(int(out.trial_id))

    def pnl(self, trial_id: int) -> F64:
        row = self.store.conn.execute("select pnl_daily from backtest_run where trial_id = ?", (trial_id,)).fetchone()
        return unblob(bytes(row[0])) if row is not None and row[0] is not None else np.zeros(0)

    def spec_of(self, trial_id: int) -> StrategySpec:
        """The spec a trial ran (its experiment row): only while this session is open."""
        if self.closed:
            raise RuntimeError("the session is closed: its databases are gone (read inside the batch session)")
        row = self.store.conn.execute(
            "select e.spec_json from trial t join experiment e on e.experiment_key = t.experiment_key "
            "where t.trial_id = ?",
            (trial_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"trial {trial_id} is not in this session")
        return parse_spec(str(row[0]))

    def tags_of(self, trial_id: int) -> Mapping[str, object]:
        if self.closed:
            raise RuntimeError("the session is closed: its databases are gone (read inside the batch session)")
        row = self.store.conn.execute("select metrics_json from trial where trial_id = ?", (trial_id,)).fetchone()
        return cast(Mapping[str, object], json.loads(str(row[0]))) if row is not None and row[0] else {}


@dataclass(frozen=True, slots=True)
class BatchRead:
    """Everything a batch left that the pair needs, read before its session closed."""

    cause: str
    summary: dict[str, object]
    flags: dict[str, bool]
    spec: StrategySpec | None  # the S3 spec (arm A: the best S2's point; arm B: the combination)
    members: tuple[int, ...]  # F1b: the combined grid indices (empty for the funnel)


def run_arm(h: Harness, family: str, m: Markets, *, seed: int, run_id: str, rule: SelectionRule) -> BatchRead:
    config = CampaignConfig(
        seed=seed,
        s1_count=S1_COUNT,
        top_k=TOP_K,
        promote_rate=PROMOTE_RATE,
        s3_top=1,
        s3_random_rate=0.0,
        space_version=5,
        n_rule="raw",
        max_batches=1,
        selection_sr="raw",
        min_s1_exposure=0.0,
        selection_rule=rule,
    )
    cell = Cell(family, "1d", 100, "w2")
    with h.session() as ses:
        state = CampaignState.new(run_id, [cell], max_pulls=1)
        run_campaign(
            state,
            FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0)),
            ledger=ses.ledger,
            catalog=ses.cat,
            panels=lambda c: m.panels[c.window],
            config=config,
            gate=lambda: (True, ""),
            stop=lambda: False,
            persist=lambda _s, _b: None,
            prior_s3=h.prior,
            calibration=h.table,
            s1_calibrated=True,
        )
        if not state.history:
            raise RuntimeError(f"{run_id}: the batch did not run")
        record = state.history[0]
        summary = dict(cast(Mapping[str, object], record["summary"]))
        cause = str(record["cause"])
        tid = summary.get("s3_trial_id")
        spec = ses.spec_of(int(cast(int, tid))) if tid is not None else None
        members: tuple[int, ...] = ()
        if rule == "f1b" and tid is not None:
            grid = signal_grid(space_of(f"{family}@1d/v5"))
            tags = ses.tags_of(int(cast(int, tid)))
            points = [point_from_json(cast(Mapping[str, object], p)) for p in cast(list[object], tags["members"])]
            members = tuple(grid.index(p) for p in points)
    return BatchRead(cause, summary, rule_candidates(summary, cause), spec, members)


def judge(h: Harness, read: BatchRead, alpha: str, strength: float, seed: int) -> dict[str, object]:
    """The validator's C4 verdict on the batch's S3 spec, on the pair's own synthetic holdout."""
    if read.spec is None:
        raise ValueError("an R1 candidate without an S3 spec")
    spec = read.spec
    with h.session() as ses:
        hold = h.holdout(alpha, strength, seed + 7)
        v = holdout_evaluation(
            spec,
            hold,
            ses.cat,
            ses.ledger,
            h.rule,
            in_sample_sr=in_sample_sr_of(read.summary),
            seed=seed,
            panel_at_latency=lambda lat: h.holdout(alpha, strength, seed + 7, lat),
            calibration=h.table,
        )
    return {"passed": bool(v.passed), "reasons": list(v.reasons), "insufficient": bool(v.insufficient)}


def arm_row(h: Harness, read: BatchRead, alpha: str, strength: float, seed: int) -> dict[str, object]:
    s = read.summary
    out: dict[str, object] = {
        "cause": read.cause,
        **read.flags,
        "pooled_sr": s.get("pooled_sr"),
        "pooled_threshold": s.get("pooled_threshold"),
        "s3_sr": s.get("s3_sr"),
        "spec_family": None if read.spec is None else read.spec.family,
        "components": None if read.spec is None else len(read.spec.components),
    }
    if s.get("f1b_members") is not None:
        out |= {"members": list(read.members), "combo_off_share": s.get("combo_off_share"), "diluted": s.get("diluted")}
    if read.flags.get("r1"):
        out["verdict"] = judge(h, read, alpha, strength, seed)
    return out


# ---- the ruler (true SR)


@dataclass(frozen=True, slots=True)
class Ruler:
    true: F64  # grid point x day, the ruler markets joined
    oracle_sr: float
    markets: list[tuple[Panel, F64]] | None  # None when read from the cache


def ruler_cache(folder: Path, exp: Experiment, alpha: str, trial: bool) -> Path:
    """The ruler's cache file: F1b's names as they were, another experiment's with its id in the name."""
    own = "" if exp.id == "f1b" else f"{exp.id}_"
    return folder / f"ruler_{own}{alpha}{'_trial' if trial else ''}.npz"


def ruler(h: Harness, alpha: str, base_seed: int, cache: Path, exp: Experiment = F1B) -> Ruler:
    family = CELL_FAMILY[alpha]
    seeds = [seed_of(base_seed, "ruler", alpha, j) for j in range(RULER_MARKETS)]
    fingerprint = f"{alpha}|{seeds}|{h.holdout_days}|{digest(exp)}"
    if cache.exists():
        d = np.load(cache)
        if str(d["fingerprint"]) == fingerprint:
            return Ruler(np.asarray(d["true"], dtype=np.float64), float(d["oracle_sr"]), None)
    strength = h.strengths[f"{alpha}:{Z}"]
    markets = [h.long_market(alpha, strength, s) for s in seeds]
    space = space_of(f"{family}@1d/v5")
    rows: list[F64] = []
    with h.session() as ses:
        for i, p in enumerate(signal_grid(space)):
            spec = build_point(space, p)
            rows.append(
                np.concatenate(
                    [
                        ses.evaluate(spec, mk, seed=s, fold=f"r{i}-{j}")
                        for j, ((mk, _c), s) in enumerate(zip(markets, seeds, strict=True))
                    ]
                )
            )
    n = min(r.shape[0] for r in rows)
    true = np.stack([r[:n] for r in rows])
    oracle = np.concatenate([oracle_tail(parse_alpha(alpha), closes, h.holdout_days) for _p, closes in markets])
    oracle_sr = sr_of(oracle) or math.nan
    cache.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache, true=true, oracle_sr=oracle_sr, fingerprint=fingerprint)
    return Ruler(true, oracle_sr, markets)


def true_sr_of_spec(
    h: Harness, spec: StrategySpec, markets: Sequence[tuple[Panel, F64]], seeds: Sequence[int]
) -> float:
    with h.session() as ses:
        parts = [
            ses.evaluate(spec, mk, seed=s, fold=f"ta-{j}")
            for j, ((mk, _c), s) in enumerate(zip(markets, seeds, strict=True))
        ]
    return sr_of(np.concatenate(parts)) or math.nan


# ---- rows and state


def read_rows(path: Path) -> list[dict[str, object]]:
    """The finished rows. A last line without its newline is a row a killed process was still writing: it is not
    a finished row (its key runs again, `append_row` cuts it). A damaged line WITH its newline raises."""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    if text and not text.endswith("\n"):
        text = text[: text.rfind("\n") + 1]
    return [cast(dict[str, object], json.loads(line)) for line in text.splitlines() if line.strip()]


def append_row(path: Path, row: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        data = path.read_bytes()
        if data and not data.endswith(b"\n"):  # a cut last line (see read_rows): drop it before appending
            print(f"note: dropping an unfinished last line of {path.name} ({len(data) - data.rfind(b'\n') - 1} bytes)")
            path.write_bytes(data[: data.rfind(b"\n") + 1])
    with path.open("ab") as f:
        f.write((json.dumps(row, default=float) + "\n").encode("utf-8"))


@dataclass(frozen=True, slots=True)
class Provenance:
    code_sha: str
    settings_digest: str
    registration_sha256: str
    trial: bool


def guard() -> None:
    free = free_mb()
    if free < MIN_FREE_MB:
        print(f"STOP: free memory {free:.0f} MB < {MIN_FREE_MB} MB; run the same command again later", flush=True)
        raise SystemExit(EXIT_REFUSED)


def signal_run(
    h: Harness,
    alpha: str,
    *,
    base_seed: int,
    state: Path,
    prov: Provenance,
    limit: int | None,
    deadline: float | None,
    exp: Experiment = F1B,
) -> int:
    family = CELL_FAMILY[alpha]
    strength = h.strengths[f"{alpha}:{Z}"]
    have = {str(r.get("key")) for r in read_rows(state)}
    todo = [k for k in range(PAIRS_PER_ALPHA) if signal_key(alpha, k) not in have]
    if not todo:
        return 0
    guard()
    rl = ruler(h, alpha, base_seed, ruler_cache(state.parent, exp, alpha, prov.trial), exp)
    rseeds = [seed_of(base_seed, "ruler", alpha, j) for j in range(RULER_MARKETS)]
    markets = rl.markets
    written = 0
    for k in todo:
        if (limit is not None and written >= limit) or (deadline is not None and time.time() > deadline):
            break
        guard()
        t0 = time.perf_counter()
        seed = seed_of(base_seed, "signal", alpha, k)
        m = h.markets(alpha, strength, seed)
        a = run_arm(h, family, m, seed=seed + 3, run_id=f"a-{alpha}-{k}", rule="funnel")
        b = run_arm(h, family, m, seed=seed + 3, run_id=f"b-{alpha}-{k}", rule="f1b")
        if markets is None:
            markets = [h.long_market(alpha, strength, s) for s in rseeds]
        true_a = None if a.spec is None else true_sr_of_spec(h, a.spec, markets, rseeds)
        true_b = None if not b.members else (sr_of(np.mean(rl.true[list(b.members)], axis=0)) or math.nan)
        row: dict[str, object] = {
            "key": signal_key(alpha, k),
            "kind": "signal",
            "alpha": alpha,
            "k": k,
            "seed": seed,
            "a": arm_row(h, a, alpha, strength, seed),
            "b": arm_row(h, b, alpha, strength, seed),
            "true_a": true_a,
            "true_b": true_b,
            "oracle_true_sr": rl.oracle_sr,
            **asdict(prov),
            "seconds": round(time.perf_counter() - t0, 1),
            "peak_mb": round(peak_mb()),
            "free_mb": round(free_mb()),
        }
        append_row(state, row)
        written += 1
        print(row["key"], row["seconds"], "s", "A", a.cause, "B", b.cause, flush=True)
    return written


def null_run(
    h: Harness, kind: str, *, base_seed: int, state: Path, prov: Provenance, limit: int | None, deadline: float | None
) -> int:
    have = {str(r.get("key")) for r in read_rows(state)}
    written = 0
    for k in range(NULL_MARKETS):
        keys = {f: null_key(kind, f, k) for f in CELL_FAMILY.values()}
        if all(key in have for key in keys.values()):
            continue
        if (limit is not None and written >= limit) or (deadline is not None and time.time() > deadline):
            break
        guard()
        seed = seed_of(base_seed, "null", kind, k)
        m = h.markets("none", 0.0, seed)
        for family, key in keys.items():
            if key in have:
                continue
            t0 = time.perf_counter()
            a = run_arm(h, family, m, seed=seed + 3, run_id=f"na-{family}-{k}", rule="funnel")
            b = run_arm(h, family, m, seed=seed + 3, run_id=f"nb-{family}-{k}", rule="f1b")
            row: dict[str, object] = {
                "key": key,
                "kind": f"null_{kind}",
                "family": family,
                "k": k,
                "seed": seed,
                "a": arm_row(h, a, "none", 0.0, seed),
                "b": arm_row(h, b, "none", 0.0, seed),
                **asdict(prov),
                "seconds": round(time.perf_counter() - t0, 1),
                "peak_mb": round(peak_mb()),
                "free_mb": round(free_mb()),
            }
            append_row(state, row)
            written += 1
            print(key, row["seconds"], "s", "A", a.cause, "B", b.cause, flush=True)
    return written


# ---- report


def render(rows: Sequence[Mapping[str, object]], exp: Experiment = F1B) -> str:
    """The judgment as text. F1b's report is the text it always was; another experiment names its ADR and rule and
    adds its reproduction check (c) and the two shares ADR-083 addendum 2 reads after E3."""
    j = judgment(rows, exp)
    rule = exp.rule.upper()
    first = exp.id == "f1b"
    lines = [
        "# F1b 확인 측정 판정 (ADR-079, 등록 문서 " + exp.registration_doc + ")"
        if first
        else f"# {exp.id.upper()} (F1b + {rule}) 측정 판정 ({exp.adr}, 1단 규칙 {rule}, 등록 문서 "
        + exp.registration_doc
        + ")",
        "",
        f"- 판정: **{j.verdict}**",
        f"- 짝 {j.pairs}: 통과 A {j.pass_a} / B {j.pass_b}, 둘 다 {j.both}, B만 {j.b_only}, A만 {j.a_only}",
        f"- 통과율 이득 {j.gain:+.4f} (기준 >= 0.05), 정확 McNemar 단측 p (B가 많음) {j.p_b_more:.4g}, "
        f"(A가 많음) {j.p_a_more:.4g}",
        f"- 관문 (a) {'충족' if j.gate_a else '불충족'}, (b) {'충족' if j.gate_b else '불충족'}"
        + ("" if j.gate_c is None else f", (c) {'충족' if j.gate_c else '불충족'}"),
        "- 진짜 SR 비율 짝 차이(보고용) "
        + (
            "계산 불가(두 팔 모두 진짜 SR이 있는 짝이 2개 미만)"
            if j.ratio_diff is None
            else f"{j.ratio_diff.mean:+.4f} [{j.ratio_diff.lo:+.4f}, {j.ratio_diff.hi:+.4f}], 짝 {j.ratio_diff.n}"
        )
        + f", 뺀 짝 {j.ratio_excluded}(진짜 SR 비율이 정의되지 않음: S3 spec 없음, 분산 0 등)",
        f"- R0 후보 A {j.r0['a']} / B {j.r0['b']}, R1 후보 A {j.r1['a']} / B {j.r1['b']}",
    ]
    for kind, n in j.nulls.items():
        lines.append(
            f"- 귀무 {kind}: 배치 {n.batches}, 팔 B {rule} {n.candidates} / 통과 {n.passes} "
            f"(Wilson 상한 {n.wilson_upper:.4f}), "
            f"팔 A {rule} {n.a_candidates} / 통과 {n.a_passes}, 관문 {'충족' if n.holds else '불충족'}"
            + ("" if first else f"; 참고 팔 B R1 {n.r1}, 팔 A R1 {n.a_r1}")
        )
    if j.reproduction is not None:
        c = j.reproduction
        lines.append(
            f"- (c) 재현 점검: 팔 A {rule} 통과 {c.passes}/{c.pairs} Wilson 95 % [{c.lo:.4f}, {c.hi:.4f}] 대 비교값 "
            f"{c.reference_passes}/{c.reference_pairs} [{c.reference_lo:.4f}, {c.reference_hi:.4f}] "
            "(F1b 확인 측정 뒤에 센 사후 수치, ADR-083 보강 1): "
            + ("겹침" if c.overlap else "겹치지 않음: 판정하지 않고 원인을 조사한다(판정 보류)")
        )
    if exp.id == "e1":
        lines.append(
            f"- 보고용(판정 아님, ADR-083 보강 2의 입력): 팔 B만 {rule} 후보인 짝의 C4 통과 "
            f"{j.share_b_only.passes}/{j.share_b_only.n}{share_text(j.share_b_only.rate)}, "
            f"팔 A {rule} 후보의 C4 통과 {j.share_a.passes}/{j.share_a.n}{share_text(j.share_a.rate)}"
        )
        lines.append("- 이 판정은 E3가 끝날 때까지 잠정이다(ADR-083 보강 2: 다시 읽기는 채택을 철회하는 방향으로만).")
    return "\n".join(lines) + "\n"


def share_text(rate: float | None) -> str:
    return "" if rate is None else f" ({rate:.3f})"


# ---- main


def state_dir(root: Path, trial: bool, exp: Experiment = F1B) -> Path:
    return root / "run" / exp.state_name(trial=trial)


def base_seed(exp: Experiment, what: str, kind: NullName | None, trial_seed: int | None) -> int:
    """The base seed of a run: a trial's own seed, otherwise the experiment's registered seed for that part."""
    if trial_seed is not None:
        return trial_seed
    if what == "signal":
        return exp.seeds.signal
    if kind is None:
        raise ValueError("a null run names its kind")
    return exp.seeds.null(kind)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", nargs="?", choices=("signal", "null"))
    ap.add_argument("--alpha", choices=ALPHAS)
    ap.add_argument("--kind", choices=NULLS)
    ap.add_argument(
        "--experiment",
        choices=tuple(EXPERIMENTS),
        default=F1B.id,
        help="which registered measurement: f1b (ADR-079, judged at R1) or e1 (ADR-083, judged at R0)",
    )
    ap.add_argument("--root", type=Path, default=DATA_ROOT)
    ap.add_argument("--check-only", action="store_true", help="the start checks only")
    ap.add_argument("--report", action="store_true", help="judge the rows (the whole registered design only)")
    ap.add_argument("--limit", type=int, default=None, help="stop after this many new rows (resume later)")
    ap.add_argument("--max-hours", type=float, default=None, help="stop starting new markets after this long")
    ap.add_argument("--trial", action="store_true", help="an unregistered run: state of its own, never judged")
    ap.add_argument("--seed", type=int, default=TRIAL_SEED, help="--trial only: the base seed (never 56..90)")
    ap.add_argument("--small", action="store_true", help="--trial only: short markets (tests)")
    a = ap.parse_args(argv)
    exp = EXPERIMENTS[a.experiment]
    if not a.trial and (a.seed != TRIAL_SEED or a.small):
        ap.error("--seed and --small are for --trial")
    if a.trial and a.seed in REGISTERED_SEEDS:
        ap.error(f"seed {a.seed} is registered (56..90); a trial uses another seed ({exp.adr})")
    if a.what == "signal" and a.alpha is None:
        ap.error("signal needs --alpha")
    if a.what == "null" and a.kind is None:
        ap.error("null needs --kind")
    if a.report:
        sd = state_dir(a.root, False, exp)
        rows = [r for name in ("signal", "null-neutral", "null-bootstrap") for r in read_rows(sd / f"{name}.jsonl")]
        if problems := report_problems(rows, exp):
            print("not judged: " + "; ".join(problems), flush=True)
            return EXIT_REFUSED
        text = render(rows, exp)
        (sd / "report.md").write_bytes(text.encode("utf-8"))
        print(text, flush=True)
        return 0
    if not a.trial and (
        problems := start_problems(REPO, exp.registration_doc, REGISTRATION_SHA256[exp.id])
        + setup_problems(a.root, exp.id)
    ):
        print("refused: " + "; ".join(problems), flush=True)
        return EXIT_REFUSED
    if a.check_only:
        print("start checks passed" if not a.trial else "trial: no start checks", flush=True)
        return 0
    if a.what is None:
        ap.error("name signal or null (or --check-only / --report)")
    os.environ.setdefault("POLARS_MAX_THREADS", "2")
    os.environ.setdefault("NUMBA_NUM_THREADS", "2")
    head = run_git(REPO, "rev-parse", "HEAD")
    dirty = run_git(REPO, "status", "--porcelain", "--", "src", "tools")
    doc = REPO / exp.registration_doc
    prov = Provenance(
        code_sha=head + ("+dirty" if dirty else ""),
        settings_digest=digest(exp),
        registration_sha256=sha256_file(doc) if doc.exists() else "",
        trial=a.trial,
    )
    sd = state_dir(a.root, a.trial, exp)
    deadline = None if a.max_hours is None else time.time() + 3_600 * a.max_hours
    inputs = load_inputs(a.root)
    shapes, holdout = (SMALL_SHAPES, SMALL_HOLDOUT) if a.small else (REGISTERED_SHAPES, HOLDOUT_DAYS)
    if a.what == "signal":
        h = Harness(inputs, sd / "tmp" / f"signal-{a.alpha}", shapes=shapes, holdout_days=holdout)
        n = signal_run(
            h,
            a.alpha,
            base_seed=base_seed(exp, "signal", None, a.seed if a.trial else None),
            state=sd / "signal.jsonl",
            prov=prov,
            limit=a.limit,
            deadline=deadline,
            exp=exp,
        )
    else:
        h = Harness(inputs, sd / "tmp" / f"null-{a.kind}", null=a.kind, shapes=shapes, holdout_days=holdout)
        n = null_run(
            h,
            a.kind,
            base_seed=base_seed(exp, "null", a.kind, a.seed if a.trial else None),
            state=sd / f"null-{a.kind}.jsonl",
            prov=prov,
            limit=a.limit,
            deadline=deadline,
        )
    shutil.rmtree(h.work, ignore_errors=True)
    print(json.dumps({"written": n, "state": str(sd)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
