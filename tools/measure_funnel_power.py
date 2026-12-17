"""v2.5 steps 5-6 (ADR-056): recovery of a planted alpha through the whole campaign funnel.

    uv run python tools/measure_funnel_power.py [--z 6,4] [--null] [--reps 43] [--max-minutes 18]
        [--max-batches N] [--state C:/dev/qr-data/run/funnel-power.jsonl]
        [--report C:/dev/qr-data/run/funnel-power.md]

One replication of an (alpha, z) pair = three independent synthetic DAILY markets with that alpha planted (shaped
like w2, like w1, and a holdout as long as H_hist), rebuilt from real research-window returns of 100 symbols
(stationary block bootstrap, per-symbol demeaned). Each of the pair's cells runs ONE campaign batch on the w2
market with the real runner at campaign c2's budget (space version 3, 60 S1 proposals, top 5 + 5 % to S2, the 5 %
exposure floor, S3, the cross confirmation on the w1 market, the pooled best-of-N bar). A batch that ends as a
candidate is then judged on the synthetic holdout by the validator's rule (ADR-042). The row keeps how far the
batch got (`validator.funnel_power.stages`).

The bar uses the N fixed when the measurement first started (decision 7) and the alpha strengths calibrated then;
both are kept in `<state>.setup.json`. Every replication uses its own temporary catalog / research.db: nothing is
written to the research databases and no holdout data is read. Finished rows are appended to `--state` and skipped
on the next call. A measurement, not a performance claim.

ADR-060 (the re-measurement after step 8a): `--space-version 4 --n-rule cell --null-reps 111 --seed 57` with
`--state .../funnel-power-2.jsonl`, and the "before" run of the four criterion cells with `--only-criterion
--state .../funnel-power-2-before.jsonl --setup .../funnel-power-2.setup.json` (one setup file for both: the
same N snapshot and alpha strengths). Such a run prints batch counts, failures and time only; the report is
written when both state files hold their whole registered design (the after run given `--before-state`, or
`--report-only --state <after> --before-state <before>`), to `<state>.md` unless `--report` says otherwise.
A command line that is none of the registered runs is refused; `--trial` runs it anyway, on a state file
of its own, without a report and without pass counts.

ADR-062 (V0' and V1, seed 58, space version 5, raw N, the base panel's median quote volume per symbol):
`--funnel v0p --null --seed 58 --state .../funnel-power-3-v0p.jsonl` first (it fixes the setup), then
`--funnel v1 --null --seed 58 --state .../funnel-power-3-v1.jsonl --setup .../funnel-power-3-v0p.setup.json`
(V1 sends every S0-passing candidate to S2 and refuses to start without V0''s setup). The report is written
when both state files hold their whole design: by `--funnel v0p --report-only --state <v0p> --v1-state <v1>`,
or at the end of a V0' call that was given `--v1-state`."""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import runpy
import shutil
import tempfile
import time
import zlib
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

ENV_ID = "ENV-2026.11.09"
DAY_NS = 86_400 * 10**9
WARMUP_DAYS = 90  # ADR-051
SHAPES = {"w2": (330, 149), "w1": (700, 305)}  # selection, confirmation days of campaign c2's windows
HOLDOUT_DAYS = 700  # H_hist [2023-01, 2024-12)
BLOCK_DAYS = 5
# research window w1; the longest span for which 100 symbols have every month of klines (105 have these six)
BASE_FROM, BASE_TO = (2022, 4), (2022, 10)
SYMBOLS = 100
S1_COUNT, TOP_K, PROMOTE_RATE = 60, 5, 0.05  # the budget of campaign c2


def month_ns(y: int, m: int) -> int:
    return int(datetime(y, m, 1, tzinfo=UTC).timestamp()) * 10**9


MIN_DIAGNOSTIC_SYMBOLS = 20  # ADR-071 decision 7: another base span may hold fewer symbols, not too few


def base_window(text: str | None) -> tuple[tuple[int, int], tuple[int, int]]:
    """The base span (first month, month after the last): the registered one, or a diagnostic `YYYY-MM:YYYY-MM`
    (ADR-071 decision 7; the second month is exclusive, as BASE_TO)."""
    if text is None:
        return BASE_FROM, BASE_TO
    try:
        first, last = (datetime.strptime(part, "%Y-%m") for part in text.split(":"))
    except ValueError as e:
        raise ValueError(f"--base-window must be YYYY-MM:YYYY-MM, got {text!r}") from e
    if not first < last:
        raise ValueError(f"--base-window: {text!r} is empty (the second month is exclusive)")
    return (first.year, first.month), (last.year, last.month)


def m4b_report(
    off: Path | None,
    on: Path | None,
    on_boot: Path | None,
    off_boot: Path | None,
    out: Path | None,
    setup: Path | None = None,
) -> int:
    """`--m4b-report`: the M4b judgment (ADR-070 decision 4) from finished state files. Each file must hold one
    harness variant, and the four must be what their names say (neutral without / with the switch, bootstrap with /
    without it): a wrong file would judge another comparison. Every row is checked (`m4b_row_problem`: no trial
    row, m1a, the registered v2 settings hash, seed, cost table and S1 budget, the named source and switch); one
    row that differs, a batch written twice or one outside the design refuses the judgment. The hash is the one
    the M4b runs were registered and measured under (`M4B_SETTINGS_DIGEST`), not the current one: the settings hash
    changed with the validator rule (ADR-076 addendum 2) after those rows were written."""
    from quant_research.validator.funnel_power import (
        M4B_SETTINGS_DIGEST,
        V2_COST,
        V2_SEEDS,
        m4b_judgment,
        m4b_row_problem,
        render_calibration_check,
        render_m4b,
    )

    if off is None or on is None or on_boot is None:
        raise SystemExit("--m4b-report needs --off-state, --on-state and --on-boot-state (--off-boot-state optional)")
    digest = M4B_SETTINGS_DIGEST

    def rows_of(path: Path, source: str, switch: str | None) -> list[dict[str, object]]:
        if not path.exists():
            raise SystemExit(f"{path}: no such state file")
        rows: list[dict[str, object]] = []
        problems: list[str] = []  # each names its line of the file
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError as e:
                raise SystemExit(f"{path}:{number}: not JSON ({e.msg})") from e
            if not isinstance(parsed, dict):
                raise SystemExit(f"{path}:{number}: not a JSON object")
            row = cast(dict[str, object], parsed)
            why = m4b_row_problem(row, source=source, switch=switch, digest=digest, seed=V2_SEEDS["m4"], cost=V2_COST)
            if why is not None:
                problems.append(f"{path}:{number}: {why}")
            rows.append(row)
        if problems:
            raise SystemExit(f"{problems[0]} ({len(problems)} of {len(rows)} rows are not of that run)")
        return rows

    try:
        result = m4b_judgment(
            rows_of(off, "neutral", None),
            rows_of(on, "neutral", "s1_exposure"),
            rows_of(on_boot, "bootstrap", "s1_exposure"),
            None if off_boot is None else rows_of(off_boot, "bootstrap", None),
        )
    except (ValueError, KeyError, TypeError) as e:  # a doubled or foreign batch, or a row without its batch key
        raise SystemExit(f"--m4b-report: {e}") from e
    target = out or on.with_name(on.stem + ".m4b.md")
    text = render_m4b(result)
    if setup is not None:  # the M4 setup's calibration check: target z beside the measured z (not judged)
        if not setup.exists():
            raise SystemExit(f"{setup}: no such setup file")
        check = render_calibration_check(cast(dict[str, object], json.loads(setup.read_text(encoding="utf-8"))))
        if check:
            text += "\n" + "\n".join(check) + "\n"
    target.write_bytes(text.encode("utf-8"))
    print(json.dumps({"m4b": result.verdict, "waiting": list(result.waiting), "report": str(target)}))
    return 0


def seed_of(*parts: object) -> int:
    return zlib.crc32("|".join(str(p) for p in parts).encode("utf-8")) % (2**31)


async def _git(git: str, repo: Path, *args: str) -> str:
    """One git command (no shell, fixed flags, the executable from `shutil.which`), 10 s at most."""
    proc = await asyncio.create_subprocess_exec(
        git, "-C", str(repo), *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=10.0)
    except TimeoutError:
        proc.kill()
        raise
    if proc.returncode != 0:
        raise OSError(f"git {' '.join(args)} exited {proc.returncode}: {err.decode('utf-8', 'replace').strip()}")
    return out.decode("utf-8", "replace").strip()


def code_sha(repo: Path) -> str:
    """ADR-067 addendum 2: the commit the measuring code is, with `+dirty` when src/ or tools/ hold uncommitted
    changes (the rows were then written by code no commit holds)."""
    git = shutil.which("git")
    if git is None:
        raise SystemExit("git is not on PATH: the rows must name the code's commit (ADR-067 addendum 2)")
    try:
        head = asyncio.run(_git(git, repo, "rev-parse", "HEAD"))
        dirty = asyncio.run(_git(git, repo, "status", "--porcelain", "--", "src", "tools"))
    except (OSError, TimeoutError) as e:
        raise SystemExit(f"cannot read the code's git commit in {repo} (ADR-067 addendum 2): {e}") from e
    return head + ("+dirty" if dirty else "")


def settings_digest(*, v2: bool = False) -> str:
    """ADR-067 addendum 2: the sha256 of the registered M1 / M2 settings (`tools/m1_settings.py`); for a harness v2
    run the v2 settings hash (so v1 and v2 rows never share a state file)."""
    tool = runpy.run_path(str(Path(__file__).with_name("m1_settings.py")))
    return str(tool["digest_v2" if v2 else "digest"]())


def resolve_seed(seed: int | None, *, trial: bool) -> int:
    """The run's seed: a trial without `--seed` runs on the trial seed; a registered run names its seed (the old
    default 56 was itself a registered seed, ADR-070..078 corrections addendum 5 item 7)."""
    from quant_research.validator.funnel_power import TRIAL_SEED

    if seed is not None:
        return seed
    if trial:
        return TRIAL_SEED
    raise ValueError("a registered run names its seed with --seed (a trial without --seed uses the trial seed)")


def free_mb() -> float:
    """Free physical memory in MB (a process boundary: tests replace it)."""
    from quant_research.adapters.jobhost import memory_sample

    return memory_sample()["available_ram"] / 2**20


def guard() -> None:
    """ADR-083 (common rule; ADR-084 code bundle A): below 3,000 MB of free memory no replication starts. Exit 3;
    the rows already appended stay and the same command resumes by key. The floor is `f1b_confirm.MIN_FREE_MB`:
    an operating stop, in no settings digest and on no row."""
    from quant_research.validator.f1b_confirm import MIN_FREE_MB

    free = free_mb()
    if free < MIN_FREE_MB:
        print(f"STOP: free memory {free:.0f} MB < {MIN_FREE_MB} MB; run the same command again later", flush=True)
        raise SystemExit(3)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--z", default="6,4", help="oracle z values, in running order")
    ap.add_argument("--null", action="store_true", help="also (first) the null condition")
    ap.add_argument("--reps", type=int, default=None, help="replications per condition (default: ADR-056's 43)")
    ap.add_argument("--max-minutes", type=float, default=18.0)
    ap.add_argument("--max-batches", type=int, default=None, help="stop after this many new batches (timing run)")
    ap.add_argument("--seed", type=int, default=None, help="registered runs name it; a trial defaults to 9")
    ap.add_argument("--state", type=Path, default=None)
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--null-reps", type=int, default=None, help="replications of the null (default: --reps)")
    ap.add_argument(
        "--space-version", type=int, choices=(3, 4, 5), default=None, help="default: 5 with --funnel, else 3"
    )
    ap.add_argument("--funnel", choices=("v0p", "v1"), default=None, help="a run of ADR-062 (V0' or V1)")
    ap.add_argument("--v1-state", type=Path, default=None, help="rows of the V1 run, for the ADR-062 report")
    ap.add_argument("--n-rule", choices=("raw", "cell"), default="raw")
    ap.add_argument("--only-criterion", action="store_true", help="only the cells the branch reads (ADR-060)")
    ap.add_argument("--setup", type=Path, default=None, help="setup file shared by two runs (ADR-060)")
    ap.add_argument("--before-state", type=Path, default=None, help="rows of the before run, for the report")
    ap.add_argument("--report-only", action="store_true", help="write the ADR-060 / ADR-062 report, run nothing")
    ap.add_argument("--trial", action="store_true", help="an unregistered run: no report, no pass counts")
    ap.add_argument("--m1", choices=("m1a", "m1b", "m1c"), default=None, help="a run of T1's M1 (design §F.1)")
    ap.add_argument("--m2", choices=("precise", "fast"), default=None, help="M2: a calibration set (design §F.3)")
    # harness v2 (t1impl2; ADR-070, 071, 074, 077 decision 8): unregistered until the v2 settings hash is registered,
    # so every v2 option needs --trial for now
    ap.add_argument("--source", choices=("bootstrap", "neutral"), default="bootstrap", help="ADR-071 null source")
    ap.add_argument("--cost", default="prior", help="'prior' or a calibration table id (ADR-077 decision 8)")
    ap.add_argument("--strength-zero", action="store_true", help="M4-0: the strength-0 oracle z, then stop")
    ap.add_argument("--switch", choices=("s1_exposure",), default=None, help="ADR-070 decision 1 switch on")
    ap.add_argument("--budget-probe", action="store_true", help="ADR-070 decision 3: S1 at twice the budget")
    ap.add_argument("--probe", default=None, help="ADR-074: the fixed-spec probe of a family (low_vol), 4 nulls")
    ap.add_argument("--repeat", action="store_true", help="ADR-072 decision 5: markets x search seeds, z 4")
    ap.add_argument("--base-window", default=None, help="diagnostic base span YYYY-MM:YYYY-MM (ADR-071 decision 7)")
    # M4b (ADR-070 decision 4): a report from four finished state files, nothing is run
    ap.add_argument("--m4b-report", action="store_true", help="judge the S1 exposure switch off against on")
    ap.add_argument("--m4b-pairs", action="store_true", help="M4b: the z 4 rule cells up to 129 replications")
    ap.add_argument("--off-state", type=Path, default=None, help="M4b: the neutral run without the switch")
    ap.add_argument("--on-state", type=Path, default=None, help="M4b: the neutral run with the switch")
    ap.add_argument("--on-boot-state", type=Path, default=None, help="M4b: the switched run's bootstrap null")
    ap.add_argument("--off-boot-state", type=Path, default=None, help="M4b: the bootstrap null without the switch")
    ap.add_argument("--m2-baseline", type=Path, default=None, help="rows of the baseline M2 (calibration feedback)")
    ap.add_argument(
        "--m2-tolerance",
        default=None,
        help="--trial only: recovery drop,false-candidate rise,failed share,defect reach share in place of the "
        "registered tolerance (ADR-076 addendum 2)",
    )
    ap.add_argument(
        "--overfit-x2",
        action="store_true",
        help="M2 only (ADR-076 addendum 2): the overfit case's replications doubled once, after a run in which "
        "none of them reached the validator",
    )
    ap.add_argument(
        "--lookahead-x2",
        action="store_true",
        help="M2 only (ADR-076 addendum): the lookahead case's replications doubled once, after a run without a "
        "leaked candidate",
    )
    a = ap.parse_args()
    if a.lookahead_x2 and a.m2 is None:
        ap.error("--lookahead-x2 extends an M2 run: add --m2")
    if a.overfit_x2 and a.m2 is None:
        ap.error("--overfit-x2 extends an M2 run: add --m2")
    if a.m2_tolerance is not None and not a.trial:
        ap.error("--m2-tolerance is for --trial: a registered M2 is compared under the registered tolerance")
    if a.probe is not None and a.repeat:
        ap.error("--probe and --repeat are different measurements")
    if (a.probe is not None or a.repeat) and (a.m2 is not None or a.funnel is not None or a.m1 is None):
        ap.error("--probe / --repeat run on the M1 harness: add --m1 m1a and drop --m2 / --funnel")
    if a.base_window is not None and not a.trial:
        ap.error("--base-window is a diagnostic (ADR-071 decision 7), never a registered run: add --trial")
    try:
        base_from, base_to = base_window(a.base_window)
    except ValueError as e:
        ap.error(str(e))
    if sum(x is not None for x in (a.m1, a.m2, a.funnel)) > 1:
        ap.error("--m1, --m2 and --funnel are different measurements")
    if a.m2 == "fast" and not a.trial:  # review L7: the fast set is a trial, never the registered M2
        ap.error("--m2 fast is a trial set: add --trial")
    if a.space_version is None:  # a trial of an ADR-062, M1 or M2 run is a v5 run unless it says otherwise
        a.space_version = 3 if a.funnel is None and a.m1 is None and a.m2 is None else 5
    os.environ.setdefault("POLARS_MAX_THREADS", "2")
    os.environ.setdefault("NUMBA_NUM_THREADS", "2")

    from quant_research.validator.funnel_power import (
        M1_SEED,
        V2_SEEDS,
        harness_v2_design,
        harness_v2_variant,
        trial_seed_problem,
        v2_registered_problem,
        v2_variant_problem,
    )

    if a.m4b_report:  # ADR-070 decision 4: read the four runs, judge, write; nothing else of this tool runs (no seed)
        return m4b_report(a.off_state, a.on_state, a.on_boot_state, a.off_boot_state, a.report, a.setup)

    try:
        a.seed = resolve_seed(a.seed, trial=a.trial)
    except ValueError as e:
        ap.error(str(e))
    if (why := trial_seed_problem(a.seed, trial=a.trial)) is not None:  # ADR-079 decision 5, corrections 5 (7)
        ap.error(why)

    v2 = harness_v2_design(
        source=a.source, cost=a.cost, switch=a.switch, budget_probe=a.budget_probe, strength_zero=a.strength_zero
    )
    is_v2 = v2 is not None or a.probe is not None or a.repeat
    if is_v2 and not a.trial:  # the registered v2 runs (settings v2, user decisions 2026-12-06), or a trial
        unregistered = v2_registered_problem(
            m2=a.m2 is not None,
            probe=a.probe is not None,
            source=a.source,
            cost=a.cost,
            seed=a.seed,
            reps=a.reps,
            base_window=a.base_window is not None,
        )
        if unregistered is not None:
            ap.error(f"not a registered harness v2 run: {unregistered}; add --trial otherwise")
    v2_seed = V2_SEEDS["probe" if a.probe is not None else "m2" if a.m2 is not None else "m4"]
    m1_registered = v2_seed if is_v2 else M1_SEED  # the M1 run's own registered seed (c3 to-do (3))
    if v2 is not None and (a.funnel is not None or a.report_only):
        ap.error("the harness v2 options go with an M1 / M2 run, not with --funnel or --report-only")
    if a.m4b_pairs:  # user decision 2026-12-06: 258 pairs for (c), by more replications of the judged batches only
        alone = a.m1 == "m1a" and a.source == "neutral" and not (a.null or a.budget_probe or a.strength_zero)
        if (
            not alone
            or a.reps is not None
            or a.probe is not None
            or a.repeat
            or [x.strip() for x in a.z.split(",")] != ["4"]
        ):
            ap.error("--m4b-pairs goes with --m1 m1a --source neutral --z 4 only (no --null, --reps or another mode)")
    if a.budget_probe and (a.null or a.m2 is not None):  # ADR-070 decision 3: M1-style signal replications only
        ap.error("--budget-probe re-runs signal replications only: drop --null / --m2")
    if a.strength_zero and a.source != "neutral":  # ADR-071 decision 5: the check of the neutral source
        ap.error("--strength-zero checks the neutral source: add --source neutral")
    v2_variant = (
        None
        if v2 is None
        else harness_v2_variant(source=a.source, cost=a.cost, switch=a.switch, budget_probe=a.budget_probe)
    )

    import math
    import sqlite3
    from contextlib import closing

    import numpy as np

    from quant_research.backtest.costs import CostModel
    from quant_research.backtest.panel import Panel, PanelConfig, load_panel, slice_panel
    from quant_research.backtest.run import RunConfig, run_backtest
    from quant_research.brain.calibration_set import PRECISE_SET, PROPOSED_SET, Tolerance
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog
    from quant_research.config import load_settings
    from quant_research.data.access import PointInTime, SealViolationError
    from quant_research.research.ledger import TrialLedger
    from quant_research.research.store import ResearchStore
    from quant_research.search.bandit import BanditPrior, FamilyBandit
    from quant_research.search.campaign import CampaignState, Cell
    from quant_research.search.campaign_runner import (
        CampaignConfig,
        earlier_pairs,
        judged_s3_counts,
        run_campaign,
    )
    from quant_research.search.multiplicity import expected_max_sr
    from quant_research.search.pipeline import point_from_json, point_json
    from quant_research.strategy.ops import KLINES, MARK
    from quant_research.strategy.space import build_point, space_of
    from quant_research.validator.funnel_power import (
        BUDGET_PROBE_S1,
        CALIBRATION_CHECK_DRAWS,
        M1_KINDS,
        M1_N_RULE,
        M1_NULL_REPS,
        M1_REPS,
        M1_SPACE_VERSION,
        M2_SEED,
        M2_TOLERANCE,
        M4B_REPS,
        MODEL_CELLS,
        NULL_REPS_REMEASURE,
        PAIRED_KINDS,
        PAIRED_NULL_REPS,
        PROBE_MARGIN,
        PROBE_REPS,
        PROBE_SIZING,
        PROBE_VARIANTS,
        REPEAT_ALPHAS,
        REPEAT_MARKETS,
        REPEAT_SEEDS,
        REPEAT_Z,
        REPS,
        S1_EXPOSURE_BAR,
        STRENGTH_ZERO_ALPHAS,
        STRENGTH_ZERO_DRAWS,
        VARIANTS,
        Condition,
        Key,
        RunKind,
        budget_probed,
        calibration_check_record,
        calibration_draws,
        closing_line,
        conditions,
        crash_level_of,
        criterion_conditions,
        defect_plan,
        funnel_columns,
        grid_centre,
        holdout_tail,
        in_sample_sr_of,
        key_of,
        lookahead_doubled_in,
        lookahead_x2_problem,
        loose_candidate,
        m1_fields,
        m1_report_problems,
        m1_run_kind,
        m1_variant,
        m2_regression_lines,
        m2_report,
        m2_reps,
        market_alpha,
        null_conditions,
        oracle_passes,
        oracle_tail,
        overfit_doubled_in,
        overfit_x2_problem,
        paired_conditions,
        paired_null_conditions,
        paired_report_problems,
        paired_run_kind,
        paired_variant,
        probe_summary,
        provenance_problem,
        render,
        render_m1,
        render_paired,
        render_remeasure,
        repeat_cells,
        repetition_summary,
        report_problems,
        row_of,
        run_kind,
        save_setup,
        strength_zero_problem,
        strength_zero_record,
        v1_setup_problem,
        variant_problem,
        verdict_columns,
    )
    from quant_research.validator.null_pipeline import (
        SyntheticSpec,
        calibrate_strength,
        holdout_evaluation,
        hourly_closes,
        leak_next_bar,
        median_quote_volume,
        parse_alpha,
        parse_null,
        planted_z,
        probe_z,
        strength_zero,
        synthetic_panel,
    )
    from quant_research.validator.process import ValidatorError, load_validator_calibration
    from quant_research.validator.verdict import DecisionRule

    null_kind = parse_null(a.source)  # ADR-071: every synthetic market of the run (v1 runs: bootstrap, as before)

    def read_rows(path: Path) -> list[dict[str, object]]:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    zs = [float(z) for z in a.z.split(",") if z]
    root = load_settings().data_root
    # ADR-077 decision 8: a v2 run with a table id costs every stage with it (the validator never below the priors)
    cost_table = None
    if a.cost != "prior":
        try:
            cost_table = load_validator_calibration(root, a.cost)
        except ValidatorError as e:
            raise SystemExit(f"--cost: {e}") from e
    state_path = a.state or root / "run" / "funnel-power.jsonl"
    setup_path = a.setup or state_path.with_suffix(".setup.json")
    rows = read_rows(state_path)
    # the calibration feedback of an M2 run: a baseline, compared under the registered tolerance (ADR-076 addendum
    # 2); a trial may name another one
    if (a.m2_baseline is None and a.m2_tolerance is not None) or (a.m2_baseline is not None and a.m2 is None):
        raise SystemExit("--m2-tolerance needs --m2-baseline, and --m2-baseline goes with --m2")
    baseline_rows = None if a.m2_baseline is None else read_rows(a.m2_baseline)
    m2_tolerance = None if a.m2_baseline is None else M2_TOLERANCE
    if a.m2_tolerance is not None:
        try:
            m2_tolerance = Tolerance(*(float(x) for x in str(a.m2_tolerance).split(",")))
        except (TypeError, ValueError) as e:  # CalibrationError is a ValueError
            raise SystemExit(f"--m2-tolerance needs four shares in [0, 1] (drop,rise,failed,reach): {e}") from e
    loaded_setup: dict[str, object] | None = None  # what the file held when this run started (None: no file)
    if setup_path.exists():
        loaded_setup = json.loads(setup_path.read_text(encoding="utf-8"))
    setup: dict[str, object] = copy.deepcopy(loaded_setup) if loaded_setup is not None else {}
    kind: RunKind
    if a.report_only:  # a report from finished files: the variant is the first run's (after / V0'), not a flag
        kind = "after" if a.funnel is None else "v0p"
        seed = int(cast(int, cast(Mapping[str, object], setup.get("design", {})).get("seed", -1)))
    elif a.m2 is not None:  # T1's M2: a calibration set with its planted defects (design §F.3)
        m2_seed = v2_seed if is_v2 else M2_SEED  # the v2 re-run has its own registered seed
        if not a.trial and a.seed != m2_seed:
            raise SystemExit(f"the M2 run is registered with seed {m2_seed} (got {a.seed}); use --trial otherwise")
        kind = "trial" if a.trial else "m2"
        seed = a.seed
    elif a.m1 is not None:  # T1's M1 (design §F.1)
        try:
            kind = m1_run_kind(
                m1=a.m1,
                seed=a.seed,
                reps=a.reps,
                null_reps=a.null_reps,
                zs=zs,
                space_version=a.space_version,
                n_rule=a.n_rule,
                trial=a.trial,
                seed_registered=m1_registered,
            )
        except ValueError as e:
            raise SystemExit(str(e)) from e
        seed = a.seed
    elif a.funnel is not None:  # ADR-062
        try:
            kind = paired_run_kind(
                funnel=a.funnel,
                space_version=a.space_version,
                n_rule=a.n_rule,
                only_criterion=a.only_criterion,
                seed=a.seed,
                reps=a.reps,
                null_reps=a.null_reps,
                zs=zs,
                setup_given=a.setup is not None,
                trial=a.trial,
            )
        except ValueError as e:
            raise SystemExit(str(e)) from e
        seed = a.seed
        if kind == "v1" and (why_not := v1_setup_problem(setup)) is not None:  # decision 3: V1 only reads it
            raise SystemExit(f"{setup_path}: {why_not}")
    else:
        try:
            kind = run_kind(
                space_version=a.space_version,
                n_rule=a.n_rule,
                only_criterion=a.only_criterion,
                seed=a.seed,
                reps=a.reps,
                null_reps=a.null_reps,
                zs=zs,
                setup_given=a.setup is not None,
                trial=a.trial,
                null=a.null,
            )
        except ValueError as e:
            raise SystemExit(str(e)) from e
        seed = a.seed
    version, rule_name = VARIANTS.get(kind, (a.space_version, a.n_rule))
    variant: dict[str, object] = {"space_version": version, "n_rule": rule_name}
    if kind in PAIRED_KINDS:
        version, rule_name = cast(int, paired_variant(kind)["space_version"]), str(paired_variant(kind)["n_rule"])
        variant = paired_variant(kind)
    elif a.funnel is not None:  # a trial of an ADR-062 run: its funnel is part of what the rows are
        variant["funnel"] = a.funnel
    if a.m1 is not None:  # T1 M1: its own variant (a trial of it too, marked below)
        version, rule_name = M1_SPACE_VERSION, M1_N_RULE
        variant = m1_variant(a.m1)
    m1k = None if a.m1 is None else M1_KINDS[a.m1]
    m2set = None if a.m2 is None else (PRECISE_SET if a.m2 == "precise" else PROPOSED_SET)
    if m2set is not None:  # its own variant and setup (never an M1 file)
        version, rule_name = M1_SPACE_VERSION, M1_N_RULE
        variant = {"space_version": M1_SPACE_VERSION, "n_rule": M1_N_RULE, "m2": m2set.version}
    # M1b: confirmation x2 (the selection and the market's first part stay those of x1, prefix-stable)
    shapes = SHAPES if m1k is None else {w: (sel, conf * m1k.confirm) for w, (sel, conf) in SHAPES.items()}
    if kind == "trial":  # marked on every row: a trial never shares a state file with a registered run
        variant["trial"] = True
    if (why := variant_problem(rows, kind, variant)) is not None:  # ADR-060 decision 5: never a mixed file
        raise SystemExit(f"{state_path}: {why}; use another --state")
    # ADR-067 addendum 2: every M1 / M2 row names the code commit and the registered settings it ran under, and a
    # run never appends to rows of other settings (nor to rows written before the addendum)
    provenance: dict[str, object] = {}
    if (m1k is not None or m2set is not None) and not a.report_only:
        digest = settings_digest(v2=is_v2)
        provenance = {"code_sha": code_sha(Path(__file__).resolve().parents[1]), "settings_digest": digest}
        if is_v2:  # a v2 row names its seed: the M4b report pairs two files only when both ran the same markets
            provenance["seed"] = seed
        if (why := provenance_problem(rows, str(provenance["settings_digest"]))) is not None:
            raise SystemExit(f"{state_path}: {why}; use another --state")
    mixed = None if a.report_only else v2_variant_problem(rows, v2_variant)  # one harness variant per state file
    if mixed is not None:
        raise SystemExit(f"{state_path}: {mixed}; use another --state")
    reps = a.reps or REPS
    null_reps = a.null_reps or (NULL_REPS_REMEASURE if kind == "after" else reps)
    if kind in PAIRED_KINDS:
        null_reps = PAIRED_NULL_REPS
    if m1k is not None:  # T1 design §F.1 / §B.3: 43 signal and 222 null replications (a trial may give its own)
        reps, null_reps = a.reps or M1_REPS, a.null_reps or M1_NULL_REPS
    if a.m4b_pairs:  # the z 4 rule cells up to 129 replications (the first 43 are the run's own, already there)
        reps = M4B_REPS
    # ADR-062 decision 1: V1 sends every S0-passing candidate to S2 (as a model cell always does)
    top_k, promote_rate = (S1_COUNT, 1.0) if a.funnel == "v1" else (TOP_K, PROMOTE_RATE)
    # outside the repository while the measurement runs: a rewritten tracked file would void the gate evidence.
    # ADR-060 decision 1: a run of the re-measurement never writes the first measurement's report
    report = a.report or state_path.with_suffix(".md")  # (the first measurement's default is its funnel-power.md)
    done = {key_of(r) for r in rows}
    design: dict[str, object] = {
        "seed": seed,
        "shapes": {w: list(v) for w, v in shapes.items()},
        "warmup_days": WARMUP_DAYS,
        "holdout_days": HOLDOUT_DAYS,
        "block_days": BLOCK_DAYS,
        "base": [list(base_from), list(base_to)],
        "budget": [S1_COUNT, TOP_K, PROMOTE_RATE],
    }
    if a.funnel is not None:  # one setup for V0' and V1: the budget above is V0''s, V1 differs by its kind only
        design |= {"measurement": "adr-062", "quote_volume": "base panel, median per symbol"}
    if m1k is not None:
        # T1 design §F.1: one setup for m1a..m1c (fixed by m1a, read by m1b / m1c), so their N, strengths and
        # volumes are the same; the base shapes stay x1 here, the kind (confirm, selection) is on every row
        design |= {
            "measurement": "t1-m1",
            "shapes": {w: list(v) for w, v in SHAPES.items()},
            "quote_volume": "base panel, median per symbol",
            "prefix_stable": m1k.prefix_stable,
        }
        if kind in ("m1b", "m1c") and a.setup is None:
            raise SystemExit(f"{a.m1} reads the setup m1a fixed (start N, strengths, volumes): give --setup")
    if m2set is not None:  # T1 design §F.3: one calibration set's markets and defects
        design |= {
            "measurement": f"t1-m2-{m2set.version}",
            "quote_volume": "base panel, median per symbol",
            "cases": {c.id: c.reps for c in m2set.cases},
        }
    if v2 is not None:  # ADR-071 decision 6 / ADR-077 decision 8: a v2 setup names its source, clip, sign and cost
        design |= v2
    if a.base_window is not None:  # ADR-071 decision 7: never read as a verdict
        design["diagnostic"] = "base-window"
    if setup and setup.get("design") != design:
        raise SystemExit(
            f"{setup_path} was fixed with another design or seed: {setup.get('design')} != {design}; "
            "a measurement is not continued under different settings (use another --state)"
        )
    setup["design"] = design
    deadline = time.monotonic() + a.max_minutes * 60.0
    before_rows = [] if a.before_state is None else read_rows(a.before_state)
    v1_rows = [] if a.v1_state is None else read_rows(a.v1_state)

    def write_report() -> None:
        fixed_n = {str(k): int(v) for k, v in cast(Mapping[str, int], setup["start_n"]).items()}
        fixed = {str(k): float(v) for k, v in cast(Mapping[str, float], setup.get("strengths", {})).items()}
        seconds = [float(cast(float, r["seconds"])) for r in rows if r.get("seconds") is not None]
        text = render_remeasure(
            rows,
            before_rows,
            start_n=fixed_n,
            start_pairs=len(cast(list[str], setup["start_pairs"])),
            strengths=fixed,
            seconds_per_batch=sum(seconds) / len(seconds) if seconds else None,
        )
        report.write_bytes(text.encode("utf-8"))

    def write_paired() -> None:
        fixed_n = {str(k): int(v) for k, v in cast(Mapping[str, int], setup["start_n"]).items()}
        fixed = {str(k): float(v) for k, v in cast(Mapping[str, float], setup.get("strengths", {})).items()}

        def pace(some: list[dict[str, object]]) -> float | None:
            took = [float(cast(float, r["seconds"])) for r in some if r.get("seconds") is not None]
            return sum(took) / len(took) if took else None

        text = render_paired(
            rows,
            v1_rows,
            start_n=fixed_n,
            strengths=fixed,
            seconds_per_batch={"V0'": pace(rows), "V1": pace(v1_rows)},
        )
        report.write_bytes(text.encode("utf-8"))

    if a.report_only and m1k is not None:  # ADR-067 addendum 2: an M1 report from a finished state file
        if "start_n" not in setup:
            raise SystemExit(f"{setup_path} has no M1 setup (start_n): nothing to report")
        if waiting := m1_report_problems(rows, str(a.m1), seed=seed, registered_seed=m1_registered):  # once, whole
            raise SystemExit(f"the report of {a.m1} is not written yet: " + "; ".join(waiting))
        took = [float(cast(float, r["seconds"])) for r in rows if r.get("seconds") is not None]
        text = render_m1(
            rows,
            kind=str(a.m1),
            start_n={str(k): int(v) for k, v in cast(Mapping[str, int], setup["start_n"]).items()},
            seconds_per_batch=sum(took) / len(took) if took else None,
            own_days=shapes["w2"][1],
            seed=seed,
        )
        report.write_bytes(text.encode("utf-8"))
        print(json.dumps({"report": str(report), a.m1: len(rows)}))
        return 0
    if a.report_only and a.funnel is not None:  # ADR-062 decision 9: both runs whole, or no table
        if "quote_volume" not in setup:
            raise SystemExit(f"{setup_path} has no ADR-062 setup (quote_volume): nothing to report")
        if waiting := paired_report_problems(rows, v1_rows, seed=seed):
            raise SystemExit("the report of ADR-062 is not written yet: " + "; ".join(waiting))
        write_paired()
        print(json.dumps({"report": str(report), "v0p": len(rows), "v1": len(v1_rows)}))
        return 0
    if a.report_only:
        if "start_pairs" not in setup:
            raise SystemExit(f"{setup_path} has no ADR-060 setup (start_pairs): nothing to report")
        if waiting := report_problems(rows, before_rows, seed=seed):  # decision 9: both runs whole, or no table
            raise SystemExit("the report of ADR-060 is not written yet: " + "; ".join(waiting))
        write_report()
        print(json.dumps({"report": str(report), "after": len(rows), "before": len(before_rows)}))
        return 0

    # ---- the base: daily bars of the symbols that have every month of the span (returns to resample)
    months = [f"{y}-{m:02d}" for y in range(base_from[0], base_to[0] + 1) for m in range(1, 13)]
    months = [m for m in months if f"{base_from[0]}-{base_from[1]:02d}" <= m < f"{base_to[0]}-{base_to[1]:02d}"]
    uri = f"file:{(root / 'meta' / 'catalog.db').as_posix()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        pairs = conn.execute(
            "select distinct symbol, month from bulk_file where dataset_id = ? and month >= ? and month <= ?",
            (KLINES, months[0], months[-1]),
        ).fetchall()
    per_symbol: dict[str, set[str]] = {}
    for s, m in pairs:
        per_symbol.setdefault(str(s), set()).add(str(m))
    complete = sorted(s for s, held in per_symbol.items() if held >= set(months))
    symbols = cast(list[str], setup.get("symbols")) or complete[:SYMBOLS]
    needed = SYMBOLS if a.base_window is None else MIN_DIAGNOSTIC_SYMBOLS  # a diagnostic span may hold fewer
    if len(symbols) < needed:
        raise SystemExit(f"only {len(symbols)} symbols have every month of the base span; {needed} are needed")
    catalog = Catalog.open(root / "meta" / "catalog.db")
    try:
        base = load_panel(
            PointInTime(catalog),
            root,
            symbols,
            first_bar_ns=month_ns(*base_from),
            last_bar_ns=month_ns(*base_to) - DAY_NS,
            config=PanelConfig(DAY_NS),
            datasets=(KLINES, MARK),
        )
    except SealViolationError as e:  # a --base-window outside the research windows: refused, nothing was read
        raise SystemExit(f"the base span is not inside one research window (the holdout stays sealed): {e}") from e
    finally:
        catalog.close()
    closes = hourly_closes(base)[2]
    priced = a.funnel is not None or m1k is not None or m2set is not None
    if priced and "quote_volume" not in setup:  # ADR-061 addendum: fixed with the setup
        setup["quote_volume"] = median_quote_volume(base)
    volumes: dict[str, float] | None = None
    if priced:
        volumes = {str(k): float(v) for k, v in cast(Mapping[str, float], setup["quote_volume"]).items()}
    if m1k is not None and "crash_level" not in setup:  # improvement 4: the base's 1 % worst equal-weight day
        setup["crash_level"] = crash_level_of(closes)
    crash_level = float(cast(float, setup.get("crash_level", -math.inf)))

    # ---- fixed at the first start: the N of the bar (decision 7), the symbols, the alpha strengths
    if "start_n" not in setup:
        earlier: list[CampaignState] = []
        for run in ("c1", "c2"):
            raw = json.loads((root / "run" / f"campaign-{run}.json").read_text(encoding="utf-8"))
            earlier.append(CampaignState.from_json(raw["state"]))
        setup["start_n"] = judged_s3_counts([s.history for s in earlier])
        if kind != "first":  # ADR-060 decision 5: both Ns from the same campaign records, read once
            setup["start_pairs"] = sorted(earlier_pairs(earlier, "funnel-power"))
        setup["symbols"] = symbols
        setup["fixed_utc"] = datetime.now(UTC).isoformat(timespec="seconds")
    start_n = {str(k): int(v) for k, v in cast(Mapping[str, int], setup["start_n"]).items()}
    if kind != "first" and "start_pairs" not in setup:  # a setup fixed by the first measurement: its N is older
        raise SystemExit(f"{setup_path} was fixed without the pairs of ADR-060; use another --state / --setup")
    start_pairs = frozenset(str(k) for k in cast(list[str], setup.get("start_pairs", [])))
    strengths = {str(k): float(v) for k, v in cast(Mapping[str, float], setup.get("strengths", {})).items()}
    wanted = criterion_conditions(zs) if a.only_criterion else conditions(zs)
    if a.funnel is not None:
        wanted = paired_conditions(cast(RunKind, a.funnel), zs)
    if m1k is not None:  # the V0' cells of ADR-062 (model cells included, improvement 3)
        wanted = paired_conditions("v0p", zs)
    if a.m4b_pairs:  # the judged pairs only: the switch never acts on a model cell
        wanted = [c for c in wanted if c.family not in MODEL_CELLS]
    if m2set is not None:  # every planted (alpha, z) of the set (slow_reversion z 6 also serves the overfit)
        wanted = [Condition(c.alpha, c.z, c.family, c.role) for c in m2set.cases if c.alpha != "none"]
    for alpha, z in dict.fromkeys((c.alpha, c.z) for c in wanted):
        key = f"{alpha}:{z:g}"
        if key not in strengths:
            strengths[key] = calibrate_strength(
                parse_alpha(alpha),
                z,
                closes,
                holdout_hours=HOLDOUT_DAYS,
                draws=calibration_draws(v2),  # 8 for a v1 run (unchanged), 32 for a harness v2 run
                seed=seed_of(a.seed, "calibration", key),
                block_len=BLOCK_DAYS,
                null=null_kind,  # ADR-071 decision 5: v2 recalibrates on its own source
            )
    setup["strengths"] = strengths
    if v2 is not None:  # the calibration check (user decision 2026-12-06): the fitted strengths measured on fresh
        # markets and written beside their targets. A record for the reports, never a gate.
        checked = dict(cast(Mapping[str, object], setup.get("calibration_check", {})))
        for alpha, z in dict.fromkeys((c.alpha, c.z) for c in wanted):
            key = f"{alpha}:{z:g}"
            if key not in checked:
                mean, se = planted_z(
                    parse_alpha(alpha),
                    closes,
                    strength=strengths[key],
                    holdout_hours=HOLDOUT_DAYS,
                    draws=CALIBRATION_CHECK_DRAWS,
                    seed=seed_of(a.seed, "calibration-check", key),
                    block_len=BLOCK_DAYS,
                    null=null_kind,
                    prefix_stable=m1k is not None and m1k.prefix_stable,
                )
                checked[key] = calibration_check_record(z, mean, se, CALIBRATION_CHECK_DRAWS)
        setup["calibration_check"] = checked
    if a.strength_zero and "strength_zero" not in setup:  # M4-0 (ADR-071 decision 5): fixed with the setup
        setup["strength_zero"] = {
            alpha: strength_zero_record(
                strength_zero(
                    parse_alpha(alpha),
                    closes,
                    holdout_hours=HOLDOUT_DAYS,
                    draws=STRENGTH_ZERO_DRAWS,
                    seed=seed_of(a.seed, "strength-zero", alpha),
                    block_len=BLOCK_DAYS,
                    null=null_kind,
                    prefix_stable=m1k is not None and m1k.prefix_stable,
                )
            )
            for alpha in STRENGTH_ZERO_ALPHAS
        }
    if v2 is not None and not a.strength_zero and (why := strength_zero_problem(setup, trial=a.trial)) is not None:
        raise SystemExit(f"{setup_path}: {why}")
    if loaded_setup is None and provenance:  # ADR-067 addendum 2: a new setup names what fixed it (never added later)
        setup["provenance"] = provenance
    try:  # written only when this run changed it; never by V1 (a restart leaves bytes and mtime alone)
        save_setup(setup_path, setup, loaded=loaded_setup, kind=kind)
    except ValueError as e:
        raise SystemExit(f"{setup_path}: {e}") from e
    if a.strength_zero:  # M4-0 measures, prints and stops: no batch runs in this mode
        check = setup.get("calibration_check", {})
        print(
            json.dumps({"strength_zero": setup["strength_zero"], "calibration_check": check, "setup": str(setup_path)})
        )
        return 0

    config = CampaignConfig(
        seed=a.seed,
        s1_count=BUDGET_PROBE_S1 if a.budget_probe else S1_COUNT,  # ADR-070 decision 3: twice the S1 budget
        top_k=top_k,
        promote_rate=promote_rate,
        s3_top=1,
        s3_random_rate=0.0,
        space_version=version,
        n_rule="cell" if rule_name == "cell" else "raw",
        max_batches=1,
        selection_sr="residual" if m1k is not None and m1k.selection_sr == "residual" else "raw",
        min_s1_exposure=S1_EXPOSURE_BAR if a.switch == "s1_exposure" else 0.0,  # ADR-070 decision 1
    )
    rule = DecisionRule()
    warm = WARMUP_DAYS * DAY_NS

    def market(panel: Panel, sel_days: int) -> tuple[Panel, Panel]:
        grid = sorted(set(panel.frame["decision_ns"].to_list()))
        t0 = int(grid[0]) + warm
        s1 = t0 + sel_days * DAY_NS
        return slice_panel(panel, t0, s1 - DAY_NS, warmup_ns=warm), slice_panel(
            panel, s1, int(grid[-1]) - DAY_NS, warmup_ns=warm
        )

    def holdout(spec: SyntheticSpec, seed: int, latency_ns: int | None = None) -> Panel:
        panel = synthetic_panel(base, spec, seed=seed, inputs=True, latency_ns=latency_ns, quote_volume=volumes)
        grid = sorted(set(panel.frame["decision_ns"].to_list()))
        return slice_panel(panel, int(grid[0]) + warm, int(grid[-1]) - DAY_NS, warmup_ns=warm)

    if a.probe is not None:  # ADR-074: one fixed spec on four nulls, paired by replication; no search, no verdict
        probe_reps = a.reps or PROBE_REPS
        point = grid_centre(space_of(f"{a.probe}@1d/v5"), sizing=PROBE_SIZING)
        probe_spec = build_point(space_of(point.family), point)
        have = {(str(r.get("null")), int(cast(int, r["rep"]))) for r in rows if r.get("mode") == "probe"}
        if len(have) != len(rows):
            raise SystemExit(f"{state_path} holds rows of another run: the probe needs a --state of its own")
        mine = (a.probe, point_json(point), a.seed)  # a resumed probe continues the same family, point and seed
        if any((r.get("family"), r.get("point"), r.get("seed")) != mine for r in rows):
            raise SystemExit(f"{state_path} holds a probe of another family, point or seed: use another --state")
        probe_dir = Path(tempfile.mkdtemp(prefix="qr-funnel-probe-"))
        probed = 0
        took: list[float] = []
        try:
            for rep in range(probe_reps):
                for probe_null in PROBE_VARIANTS:
                    out_of_budget = a.max_batches is not None and probed >= a.max_batches
                    if (probe_null, rep) in have or out_of_budget or time.monotonic() > deadline:
                        continue
                    guard()
                    t0 = time.perf_counter()
                    probe_seed = seed_of(a.seed, "probe", rep)  # the same for the four variants: a pair
                    hold = holdout(
                        SyntheticSpec(
                            block_len=BLOCK_DAYS,
                            hours=WARMUP_DAYS + HOLDOUT_DAYS + 1,
                            null=parse_null(probe_null),
                            prefix_stable=True,
                        ),
                        probe_seed,
                    )
                    run_dir = probe_dir / f"{probe_null}-{rep}"
                    run_dir.mkdir(parents=True, exist_ok=True)
                    cat = Catalog.open(run_dir / "c.db")
                    bootstrap(cat)
                    store = ResearchStore.open(run_dir / "r.db")
                    try:
                        ledger = TrialLedger(store, env_id=ENV_ID, code_sha="funnel-power")
                        res = probe_z(probe_spec, hold, cat, ledger, seed=probe_seed, calibration=cost_table)
                    finally:
                        store.close()
                        cat.close()
                        shutil.rmtree(run_dir, ignore_errors=True)
                    seconds = round(time.perf_counter() - t0, 2)
                    row: dict[str, object] = {
                        "mode": "probe",
                        "alpha": "none",
                        "z": 0.0,
                        "family": a.probe,
                        "rep": rep,
                        "null": probe_null,
                        "seed": a.seed,
                        "status": res.status,
                        "probe_z": res.z,
                        "days": res.days,
                        "point": point_json(point),
                        "seconds": seconds,
                    }
                    row = row | (variant or {}) | (v2_variant or {}) | provenance
                    with state_path.open("a", encoding="utf-8", newline="\n") as f:
                        f.write(json.dumps(row) + "\n")
                    rows.append(row)
                    have.add((probe_null, rep))
                    took.append(seconds)
                    probed += 1
        finally:
            shutil.rmtree(probe_dir, ignore_errors=True)
        summary_line = probe_summary(rows, reps=probe_reps, margin=PROBE_MARGIN)
        pace = round(sum(took) / len(took), 2) if took else None
        print(json.dumps({"probe": summary_line, "ran": probed, "seconds_per_run": pace, "trial": a.trial}))
        return 0

    groups: list[tuple[str, float, list[Condition]]] = []
    if a.null:
        nulls = null_conditions() if a.funnel is None else paired_null_conditions(cast(RunKind, a.funnel))
        if m1k is not None:  # the four V0' null families (888 batches at 222 replications)
            nulls = paired_null_conditions("v0p")
        groups.append(("none", 0.0, nulls))
    for alpha, z in dict.fromkeys((c.alpha, c.z) for c in wanted):
        groups.append((alpha, z, [c for c in wanted if (c.alpha, c.z) == (alpha, z)]))

    ran = 0
    spent: list[float] = [float(cast(float, r["seconds"])) for r in rows if r.get("seconds") is not None]
    work = Path(tempfile.mkdtemp(prefix="qr-funnel-power-"))

    def replicate(
        alpha: str,
        z: float,
        strength: float,
        rep: int,
        todo: list[Condition],
        defect: str | None = None,
        search: int | None = None,
    ) -> list[dict[str, object]]:
        """One replication of an (alpha, z) pair: its three markets, one batch per cell, the holdout verdict.
        `defect` (M2, T1 design §F.2-5): the planted defect's market plan (leak, research-only alpha, short
        holdout)."""
        seed = seed_of(a.seed, alpha, z, rep) if defect is None else seed_of(a.seed, alpha, z, rep, defect)
        plan = defect_plan(defect)

        def spec_of(days: int, *, research: bool = False) -> SyntheticSpec:
            kind_, size = market_alpha(alpha, strength, plan, strengths, research=research)
            return SyntheticSpec(
                alpha=parse_alpha(kind_),
                strength=size,
                block_len=BLOCK_DAYS,
                hours=days + 1,
                null=null_kind,
                prefix_stable=m1k is not None and m1k.prefix_stable,
            )

        def leaked(panel: Panel) -> Panel:
            return leak_next_bar(panel) if plan.leak else panel

        def hold_at(spec: SyntheticSpec, s: int, lat: int | None = None) -> Panel:
            return leaked(holdout(spec, s, lat))

        markets: dict[str, tuple[Panel, Panel]] = {}
        confirmed: list[np.ndarray] = []
        planted = kind != "first" and alpha != "none" and defect is None
        for i, (w, (sel, conf)) in enumerate(shapes.items()):
            full = synthetic_panel(
                base,
                spec_of(WARMUP_DAYS + sel + conf, research=True),
                seed=seed + i,
                inputs=True,
                quote_volume=volumes,
            )
            markets[w] = market(leaked(full), sel)
            if planted:
                confirmed.append(oracle_tail(parse_alpha(alpha), hourly_closes(full)[2], conf))
            del full
        hold_spec = spec_of(WARMUP_DAYS + plan.holdout_days)
        hold = hold_at(hold_spec, seed + 7)
        oracle: bool | None = None
        if planted:  # the same for every cell of the replication: the bar of a batch with nothing judged yet
            joined = np.concatenate(confirmed)
            n_bar = (len(start_pairs) if rule_name == "cell" else sum(start_n.values())) + 2
            held = synthetic_panel(base, hold_spec, seed=seed + 7, inputs=True, quote_volume=volumes)
            oracle = oracle_passes(
                joined,
                oracle_tail(parse_alpha(alpha), hourly_closes(held)[2], HOLDOUT_DAYS),
                bar=expected_max_sr(n_bar, 1.0 / joined.shape[0]),
                rule=rule,
            )
        tail = ("" if defect is None else f"-{defect}") + ("" if search is None else f"-s{search}")
        rep_dir = work / f"{alpha}-{z:g}-{rep}{tail}"
        rep_dir.mkdir(parents=True, exist_ok=True)
        cat = Catalog.open(rep_dir / "c.db")
        bootstrap(cat)
        store = ResearchStore.open(rep_dir / "r.db")
        out: list[dict[str, object]] = []
        try:
            ledger = TrialLedger(store, env_id=ENV_ID, code_sha="funnel-power")
            for cond in todo:
                t0 = time.perf_counter()
                cell = Cell(cond.family, "1d", 100, "w2")
                state = CampaignState.new(f"power-{alpha}-{z:g}-{rep}-{cond.family}", [cell], max_pulls=1)
                outcome = run_campaign(
                    state,
                    FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0)),
                    ledger=ledger,
                    catalog=cat,
                    panels=lambda c: markets[c.window],
                    # ADR-072 decision 5: the same markets, another search seed
                    config=config if search is None else replace(config, seed=seed_of(a.seed, "search", search)),
                    gate=lambda: (True, ""),
                    stop=lambda: False,
                    persist=lambda _s, _b: None,
                    prior_s3=start_n,
                    prior_pairs=start_pairs,
                    calibration=cost_table,
                    s1_calibrated=cost_table is not None,  # v2 only (user decision 2026-12-06, 3)
                )
                if not state.history:  # the runner stopped before the batch (gate, memory): not a result
                    raise SystemExit(f"batch {cond} rep {rep} did not run: {outcome.status} ({outcome.reason})")
                h = state.history[0]
                summary = cast(Mapping[str, object], h["summary"])
                cause = str(h["cause"])
                validated: bool | None = None
                verdict_detail: Mapping[str, object] | None = None  # ADR-076 decision 2: kept on the row
                reasons: tuple[str, ...] = ()
                insufficient = False
                # T1 design §F.2-1: under M1 the validator also judges every batch a relaxed rule passes
                loose = m1k is not None and loose_candidate(summary, cause)
                if cause == "candidate" or loose:
                    trial_id = int(cast(int, summary["s3_trial_id"]))
                    raw = store.conn.execute(
                        "select metrics_json from trial where trial_id = ?", (trial_id,)
                    ).fetchone()
                    point = point_from_json(json.loads(str(raw[0]))["point"])
                    verdict = holdout_evaluation(
                        build_point(space_of(point.family), point),
                        hold,
                        cat,
                        ledger,
                        rule,
                        # the validator judges raw SR: under the residual selection (m1c) its shrink floor is
                        # read against the raw pooled SR of the same runs (ADR-057 decision 5)
                        in_sample_sr=in_sample_sr_of(summary),
                        seed=seed,
                        panel_at_latency=lambda lat: hold_at(hold_spec, seed + 7, lat),
                        calibration=cost_table,  # the validator's max(calibrated, prior) (ADR-077 decision 6)
                    )
                    validated, reasons, insufficient = verdict.passed, verdict.reasons, verdict.insufficient
                    verdict_detail = verdict.detail
                loose_columns: dict[str, object] = {}
                if m1k is not None:
                    # the loose columns are this one verdict, so an R0 candidate's equal its R0 verdict
                    loose_verdict = validated if loose else None
                    if cause != "candidate":  # the R0 columns: no candidate, no verdict
                        validated, reasons_r0, insufficient_r0 = None, (), False
                    else:
                        reasons_r0, insufficient_r0 = reasons, insufficient
                    gross = None
                    if summary.get("s3_trial_id") is not None:  # improvement 5: the S3 again without costs
                        found = store.conn.execute(
                            "select metrics_json from trial where trial_id = ?",
                            (int(cast(int, summary["s3_trial_id"])),),
                        ).fetchone()
                        point = point_from_json(json.loads(str(found[0]))["point"])
                        free = run_backtest(
                            build_point(space_of(point.family), point),
                            markets[cell.window][1],
                            cat,
                            ledger,
                            RunConfig(engine="event", seed=seed, cost=CostModel(stress=0.0)),
                            stage="S3",
                            fold=f"{state.run_id}:gross",
                        )
                        value = free.metrics.get("sr_daily")
                        gross = float(value) if isinstance(value, float) and math.isfinite(value) else None
                    _syms, hold_grid, hold_closes = hourly_closes(hold)  # one row a day in this harness
                    warm_rows = 0 if hold.evaluate_from_ns is None else int(np.sum(hold_grid < hold.evaluate_from_ns))
                    kurt, crashes = holdout_tail(hold_closes, crash=crash_level, skip=warm_rows)
                    loose_columns = m1_fields(
                        summary,
                        cause,
                        validated_loose=loose_verdict,
                        insufficient_loose=insufficient if loose else False,
                        reasons_loose=reasons if loose else (),
                        s3_sr_gross=gross,
                        holdout_kurtosis=kurt,
                        crash_days=crashes,
                    )
                    reasons, insufficient = reasons_r0, insufficient_r0
                funnel_cols: dict[str, object] = {}
                if v2_variant is not None:  # ADR-070 decision 2: the batch's funnel on the row (harness v2 rows only)
                    fold = f"{state.run_id}:{cell.key}:0"
                    found_rows = store.conn.execute(
                        "select stage, status, trial_id, metrics_json from trial where fold = ? and stage in "
                        "('S1', 'S2')",
                        (fold,),
                    ).fetchall()
                    no_metrics: Mapping[str, object] = {}
                    loaded = [
                        (
                            str(st),
                            str(status),
                            int(tid),
                            cast(Mapping[str, object], json.loads(str(mj))) if mj is not None else no_metrics,
                        )
                        for st, status, tid, mj in found_rows
                    ]
                    s3_point = None
                    if summary.get("s3_trial_id") is not None:
                        got = store.conn.execute(
                            "select metrics_json from trial where trial_id = ?",
                            (int(cast(int, summary["s3_trial_id"])),),
                        ).fetchone()
                        s3_point = None if got is None or got[0] is None else json.loads(str(got[0])).get("point")
                    funnel_cols = v2_variant | funnel_columns(
                        [(tid, m) for st, _status, tid, m in loaded if st == "S1"],
                        [(status, m) for st, status, _tid, m in loaded if st == "S2"],
                        s3_point,
                    )
                if search is not None:  # the same-market repetition: which search seed this row is
                    funnel_cols = funnel_cols | {"search_seed": search}
                sizing: str | None = None
                if kind != "first" and summary.get("s3_trial_id") is not None:  # ADR-059: which sizing was judged
                    found = store.conn.execute(
                        "select metrics_json from trial where trial_id = ?", (int(cast(int, summary["s3_trial_id"])),)
                    ).fetchone()
                    if found is not None and found[0] is not None:
                        struct = point_from_json(json.loads(str(found[0]))["point"]).struct_dict()
                        sizing = str(struct.get("sizing", "")).partition(":")[0] or None
                seconds = round(time.perf_counter() - t0, 2)
                out.append(
                    row_of(
                        cond,
                        rep,
                        cause,
                        summary,
                        validated=validated,
                        insufficient=insufficient,
                        reasons=reasons,
                        seconds=seconds,
                        variant=None if kind == "first" else variant,
                        sizing=sizing,
                        oracle=oracle,
                    )
                    | loose_columns
                    | verdict_columns(verdict_detail)
                    | funnel_cols
                    | provenance
                )
        finally:
            store.close()
            cat.close()
            shutil.rmtree(rep_dir, ignore_errors=True)
        return out

    if m2set is not None:  # M2: case by case (a defect case shares its alpha, z and family with a planted one)
        groups = []
        m2_done = {(str(r.get("case")), int(cast(int, r["rep"]))) for r in rows}
        if a.lookahead_x2:  # once, and only after the registered set ran without a leaked candidate
            try:
                refused = lookahead_x2_problem(rows, m2set.cases, alpha_per_query=rule.alpha_per_query)
            except ValueError as e:
                raise SystemExit(f"--lookahead-x2: {e}") from e
            if refused is not None:
                raise SystemExit(f"--lookahead-x2: {refused}")
        doubled = a.lookahead_x2 or lookahead_doubled_in(rows, m2set.cases)  # a doubled run stays doubled
        if a.overfit_x2:  # once, and only after the set ran without an overfit batch at the validator
            try:
                refused = overfit_x2_problem(rows, m2set.cases)
            except ValueError as e:
                raise SystemExit(f"--overfit-x2: {e}") from e
            if refused is not None:
                raise SystemExit(f"--overfit-x2: {refused}")
        over_doubled = a.overfit_x2 or overfit_doubled_in(rows, m2set.cases)
        try:
            for case in m2set.cases:
                strength = 0.0 if case.alpha == "none" else strengths[f"{case.alpha}:{case.z:g}"]
                for rep in range(m2_reps(case, lookahead_doubled=doubled, overfit_doubled=over_doubled)):
                    out_of_budget = a.max_batches is not None and ran >= a.max_batches
                    if (case.id, rep) in m2_done or out_of_budget or time.monotonic() > deadline:
                        continue
                    guard()
                    cond = Condition(case.alpha, case.z, case.family, case.role)
                    tag = {"case": case.id, "defect": None if case.defect is None else case.defect.id}
                    new_rows = [
                        r | tag for r in replicate(case.alpha, case.z, strength, rep, [cond], defect=tag["defect"])
                    ]
                    with state_path.open("a", encoding="utf-8", newline="\n") as f:
                        for r in new_rows:
                            f.write(json.dumps(r) + "\n")
                    rows.extend(new_rows)
                    spent.extend(float(cast(float, r["seconds"])) for r in new_rows)
                    ran += len(new_rows)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    if a.repeat:  # ADR-072 decision 5: the same markets under several search seeds, the representative cells, z 4
        markets_n = a.reps or REPEAT_MARKETS
        cells_of = repeat_cells()
        repeated = {
            (str(r["alpha"]), int(cast(int, r["rep"])), int(cast(int, r["search_seed"])))
            for r in rows
            if r.get("search_seed") is not None
        }
        if len(repeated) != len(rows):
            raise SystemExit(f"{state_path} holds rows of another run: the repetition needs a --state of its own")
        try:
            for alpha in REPEAT_ALPHAS:
                key = f"{alpha}:{REPEAT_Z:g}"
                if key not in strengths:
                    raise SystemExit(f"--repeat runs at z {REPEAT_Z:g}: add --z {REPEAT_Z:g}")
                cond = Condition(alpha, REPEAT_Z, cells_of[alpha], "expressible")
                for rep in range(markets_n):
                    for k in range(REPEAT_SEEDS):
                        out_of_budget = a.max_batches is not None and ran >= a.max_batches
                        if (alpha, rep, k) in repeated or out_of_budget or time.monotonic() > deadline:
                            continue
                        guard()
                        new_rows = replicate(alpha, REPEAT_Z, strengths[key], rep, [cond], search=k)
                        with state_path.open("a", encoding="utf-8", newline="\n") as f:
                            for r in new_rows:
                                f.write(json.dumps(r) + "\n")
                        rows.extend(new_rows)
                        spent.extend(float(cast(float, r["seconds"])) for r in new_rows)
                        ran += len(new_rows)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        report_line = repetition_summary(rows, markets=markets_n, seeds=REPEAT_SEEDS)
        pace = round(sum(spent) / len(spent), 2) if spent else None
        print(json.dumps({"repeat": report_line, "ran": ran, "seconds_per_batch": pace, "trial": a.trial}))
        return 0
    try:
        for alpha, z, cells in groups:
            strength = 0.0 if alpha == "none" else strengths[f"{alpha}:{z:g}"]
            for rep in range(null_reps if alpha == "none" else reps):
                if a.budget_probe and not budget_probed(rep):  # ADR-070 decision 3: the pre-assigned third only
                    continue
                todo = [c for c in cells if (c.alpha, c.z, c.family, rep) not in done]
                out_of_budget = a.max_batches is not None and ran >= a.max_batches
                if not todo or out_of_budget or time.monotonic() > deadline:
                    continue
                guard()
                new_rows = replicate(alpha, z, strength, rep, todo)
                with state_path.open("a", encoding="utf-8", newline="\n") as f:
                    for r in new_rows:
                        f.write(json.dumps(r) + "\n")
                rows.extend(new_rows)
                spent.extend(float(cast(float, r["seconds"])) for r in new_rows)
                ran += len(new_rows)
                done |= {(c.alpha, c.z, c.family, rep) for c in todo}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    per_batch = sum(spent) / len(spent) if spent else None
    wanted_keys: list[Key] = [
        (c.alpha, c.z, c.family, rep)
        for alpha, _z, cells in groups
        for c in cells
        for rep in range(null_reps if alpha == "none" else reps)
    ]
    written: str | None = None
    waiting: list[str] = []
    if kind == "first":
        report.write_bytes(
            render(rows, start_n=start_n, strengths=strengths, seconds_per_batch=per_batch).encode("utf-8")
        )
        written = str(report)
    elif kind == "v0p":  # ADR-062 decision 9: the table only when both runs hold their whole design
        waiting = paired_report_problems(rows, v1_rows, seed=seed)
        if not waiting:
            write_paired()
            written = str(report)
    elif kind == "v1":
        waiting = ["the report of ADR-062 is written by --funnel v0p --report-only with --v1-state"]
    elif kind in M1_KINDS:  # T1 M1: the table once every registered batch is in (a trial never writes one)
        waiting = m1_report_problems(rows, str(a.m1), seed=seed, registered_seed=m1_registered)  # whole, once
        if not waiting:
            report.write_bytes(
                render_m1(
                    rows,
                    kind=str(a.m1),
                    start_n=start_n,
                    seconds_per_batch=per_batch,
                    own_days=shapes["w2"][1],
                    seed=seed,
                ).encode("utf-8")
            )
            written = str(report)
    elif kind == "after":  # ADR-060 decision 9: the table only when both runs hold their whole design
        waiting = report_problems(rows, before_rows, seed=seed)
        if not waiting:
            write_report()
            written = str(report)
    line = closing_line(
        kind,
        rows,
        ran=ran,
        wanted=wanted_keys,
        seconds_per_batch=per_batch,
        report=written,
        waiting=waiting,
    )
    if m2set is not None:  # the M2 batches are keyed by (case, rep): what is still to run, by that key
        line.pop("this_call_missing", None)  # counted by (alpha, z, family, rep), always 0 here: misleading
        have = {(str(r.get("case")), int(cast(int, r["rep"]))) for r in rows}
        line["m2_missing"] = sum(
            1
            for c in m2set.cases
            for rep in range(
                m2_reps(
                    c,
                    lookahead_doubled=lookahead_doubled_in(rows, m2set.cases),
                    overfit_doubled=overfit_doubled_in(rows, m2set.cases),
                )
            )
            if (c.id, rep) not in have
        )
        if kind == "m2" and line["m2_missing"] == 0:  # the whole registered set: its report (a trial writes none)
            try:
                text = m2_report(
                    rows,
                    m2set.cases,
                    title=f"M2 {m2set.version}",
                    alpha_per_query=rule.alpha_per_query,
                )
            except ValueError as e:  # rows validated before ADR-076 decision 2 hold no stress numbers
                line["report_waits_for"] = [f"M2 report: {e}"]
            else:
                if baseline_rows is not None and m2_tolerance is not None:  # the calibration feedback
                    text += "\n".join(m2_regression_lines(baseline_rows, rows, m2set.cases, m2_tolerance)) + "\n"
                report.write_bytes(text.encode("utf-8"))
                line["report"] = str(report)
    print(json.dumps(line))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
