"""ADR-084 decision 3 (run rules: ADR-083 common block; powerplan P4b-2): the source-5 recovery measurement. The
stablecoin supply's planted signal (`stable_beta`) recovered by the adopted funnel arm on the cell
`stable_beta@1d|top100|w2`, against its same-bar oracle, and the two null gates (`validator/source5_recovery.py`; the
markets and the arm of `validator/paired_harness.py`, with the market-level supply in every market).

    uv run python tools/measure_source5.py --check-only
    uv run python tools/measure_source5.py setup --registered-setup --draws N --iters N --zero-draws N
    uv run python tools/measure_source5.py signal --condition <z4 | z6>
    uv run python tools/measure_source5.py null --kind <neutral | bootstrap>
    uv run python tools/measure_source5.py --report
    (trials: add --trial [--seed S] [--small] [--limit N]; never a registered seed 56..91, never judged)

REGISTERED (task s5reg, 2026-12-25, `docs/measurements/2026-12-25-source5-registration.md`): `REGISTRATION_SHA256`
(that document), `SETUP_SHA256` (the measurement's own setup file, fitted once on seed 79) and `HARNESS_SETUP_SHA256`
(the harness v2.1 setup it reads) are set. A non-trial call runs only in the fixed work tree at the registration
commit (`/home/csh/dev/auto/code-s5`), as csh, with `--root /home/csh/dev/qr-data`. Trials (seed 9) run anywhere.

The registered setup (task s5reg): `setup` without `--trial` fits on the registered seed 79 and its file can never be
overwritten, so it runs only with `--registered-setup` (a forgotten `--trial` exits 3 and writes nothing). Every
setup records `problems` (`source5_recovery.setup_fit_problems`: both strengths positive and z6's above z4's, the
strength-0 check of the harness v2.1 on 4,000 draws); a registered setup with any exits 3 (the file stays, as the
record), and no registered call starts on a pinned setup that has one, is a trial's, of another spec or of another seed.

setup: fits the stable_beta strength of z4 and of z6 (`null_pipeline.calibrate_plant`: the oracle's gross z over the
holdout days, as the harness z of the single alphas) and records `plant_zero`, into the measurement's OWN setup file
`run/source5-recovery.setup.json` (trials: `run/source5-recovery-trial/setup.json`); it never overwrites one and never
writes the harness setup, which every call only reads.

signal / null: one market a batch, one JSON line per key (`signal|<condition>|k`, `null|<kind>|k`). A signal row keeps
the same-bar oracle (`oracle_pass`, its pnl days, the bar's days, N and the bar). State:
`<root>/run/source5-recovery/{signal-<condition>,null-<kind>}.jsonl` (trials: `...-trial`), one JSON line per key with
code_sha, the settings digest (`source5_recovery.digest`), the seed, the registration sha256 and the trial flag. Before
every market: free memory >= 3,000 MB, otherwise exit 3 (call again: finished keys are skipped). `--limit` counts rows
(a trial without one stops after 20). `--report` judges only the whole registered key set, and only rows written under
REGISTRATION_SHA256. While a run goes, stdout names keys and seconds only (information blackout)."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, replace
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import numpy as np

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.search.campaign import choice_count
from quant_research.search.campaign_runner import CrossSpan, pooled_n
from quant_research.validator.e2_effective_n import m_rho_bar, m_rho_candidate
from quant_research.validator.funnel_power import STRENGTH_ZERO_DRAWS, TRIAL_SEED, oracle_stage, trial_seed_problem
from quant_research.validator.null_pipeline import (
    DAY_NS,
    Plant,
    calibrate_plant,
    hourly_closes,
    null_stable_supply,
    plant_zero,
)
from quant_research.validator.paired_harness import (
    BLOCK_DAYS,
    EXIT_REFUSED,
    F64,
    HOLDOUT_DAYS,
    MIN_FREE_MB,
    OWN_WINDOW,
    REGISTERED_SHAPES,
    SMALL_HOLDOUT,
    SMALL_SHAPES,
    Harness,
    Inputs,
    Markets,
    Provenance,
    append_row,
    arm_row,
    free_mb,
    load_inputs,
    memory_problem,
    peak_mb,
    provenance,
    read_rows,
    run_arm,
    seed_of,
    setup_problems,
    start_problems,
)
from quant_research.validator.source5_recovery import (
    ARM_KEY,
    CONDITIONS,
    FAMILY,
    M_RHO_FLAG,
    NULL_BATCHES,
    NULLS,
    REGISTRATION_DOC,
    SEEDS,
    SETUP_NAME,
    SHAPE,
    SIGNAL_BATCHES,
    SPEC,
    STATE_DIR,
    Z_OF,
    Source5Spec,
    Source5Verdict,
    digest,
    judgment,
    null_key,
    oracle_rho,
    registration_problems,
    report_problems,
    setup_fit_problems,
    signal_key,
    stable_oracle_tail,
)

REPO = Path(__file__).resolve().parents[1]
DATA_ROOT = Path("C:/dev/qr-data")
# sha256 of the registration document, of the measurement's own setup file (the fitted strengths) and of the harness
# v2.1 setup it reads (start N, volumes). Registered 2026-12-25 (task s5reg). With the first two None (the state
# before) every non-trial call but the registered setup exits 3
REGISTRATION_SHA256: str | None = "2bd153ab9d31d1338a8ac4c7da5cba914edfc9cb67009e3fff23330ab1dd2823"
SETUP_SHA256: str | None = "a6d08ff9155cd598cc97871cb0c916c92010f4286a105788a87112931aea9369"
HARNESS_SETUP_SHA256: str | None = (
    "70a0df42c08a617554c6feef3ed34552086e2c5086dfecd3acaf3bd0600833d4"  # as E1 / E3 / E2 / E7 pin it
)
TRIAL_LIMIT = 20  # the trial: one run of 20 rows on seed 9 (its timing), as E7's
JUDGED_ON = ("r0",)


def guard() -> None:
    problem = memory_problem(free_mb(), MIN_FREE_MB)
    if problem is not None:
        print(f"STOP: {problem}", flush=True)
        raise SystemExit(EXIT_REFUSED)


def harness_problems(root: Path) -> list[str]:
    if HARNESS_SETUP_SHA256 is None:
        return ["HARNESS_SETUP_SHA256 is None: the harness setup file is not pinned yet"]
    return setup_problems(root, HARNESS_SETUP_SHA256)


def registered_call_problems(root: Path, spec: Source5Spec | None) -> list[str]:
    """Why a non-trial run may not start: the spec, the document's start checks, both pinned setup files."""
    out = registration_problems(spec)
    out += start_problems(REPO, REGISTRATION_DOC, REGISTRATION_SHA256 or "")
    if SETUP_SHA256 is None:
        out.append("SETUP_SHA256 is None: the measurement's setup file is not pinned yet")
    else:
        out += setup_problems(root, SETUP_SHA256, setup_name=SETUP_NAME)
        if spec is not None:
            out += pinned_setup_problems(root, spec)
    return out + harness_problems(root)


def pinned_setup_problems(root: Path, spec: Source5Spec) -> list[str]:
    """Why the pinned setup file is not the registered fit: another spec's, a trial's, another seed's, or one whose
    fit check has (or does not record) problems. A missing file is `setup_problems`' to name."""
    path = setup_path(root, False)
    if not path.exists():
        return []
    raw = cast(dict[str, Any], json.loads(path.read_bytes().decode("utf-8")))
    out: list[str] = []
    if raw.get("spec_digest") != digest(spec):
        out.append(f"{path.name} was fitted for another spec")
    if raw.get("trial") is not False:
        out.append(f"{path.name} is a trial's setup")
    if raw.get("seed") != SEEDS["signal"]:
        out.append(f"{path.name} was not fitted on the registered seed {SEEDS['signal']}")
    if raw.get("problems") != []:
        out.append(f"{path.name} records problems (or no `problems` field): {raw.get('problems')}")
    return out + setup_fit_problems(raw)


def state_dir(root: Path, trial: bool) -> Path:
    return root / "run" / (STATE_DIR + ("-trial" if trial else ""))


def setup_path(root: Path, trial: bool) -> Path:
    return state_dir(root, True) / "setup.json" if trial else root / "run" / SETUP_NAME


def note(dropped: int, state: Path) -> None:
    if dropped:
        print(f"note: dropped an unfinished last line of {state.name} ({dropped} bytes)", flush=True)


# ---- the setup


def annual_sr_of(z: float, days: int) -> float:
    """The annual SR whose z over `days` daily bars is `z` (the inverse of `annual_sr_to_z`)."""
    return z * math.sqrt(365.0 / days)


def fit_setup(
    inputs: Inputs, *, days: int, draws: int, iters: int, zero_draws: int, base_seed: int
) -> dict[str, object]:
    """The stable_beta strength of every condition (its oracle's gross z over `days` holdout days), and the
    strength-0 check. Neutral null, the harness blocks, prefix-stable markets with the market-level supply."""
    closes = hourly_closes(inputs.base)[2]
    common: dict[str, Any] = {"block_len": BLOCK_DAYS, "null": "neutral", "prefix_stable": True, "timeframe_ns": DAY_NS}
    strengths = {
        c: calibrate_plant(
            SHAPE,
            annual_sr_of(Z_OF[c], days),
            closes,
            days=days,
            draws=draws,
            seed=seed_of(base_seed, "calibration", c),
            iters=iters,
            **common,
        )
        for c in CONDITIONS
    }
    z0 = plant_zero(SHAPE, closes, days=days, draws=zero_draws, seed=seed_of(base_seed, "zero"), **common)
    return {
        "strengths": strengths,
        "zero": {"mean": z0.mean, "se": z0.se, "draws": z0.draws},
        "fit": {"days": days, "draws": draws, "iters": iters, "zero_draws": zero_draws},
    }


def read_strengths(path: Path, spec: Source5Spec, *, trial: bool) -> dict[str, float]:
    if not path.exists():
        print(f"refused: the setup file {path.name} is missing; run setup first", flush=True)
        raise SystemExit(EXIT_REFUSED)
    raw = cast(dict[str, Any], json.loads(path.read_bytes().decode("utf-8")))
    if raw.get("spec_digest") != digest(spec) or raw.get("trial") is not trial:
        print(f"refused: {path.name} was fitted for another spec or run kind", flush=True)
        raise SystemExit(EXIT_REFUSED)
    if not trial and (problems := setup_fit_problems(raw)):  # recomputed: the file's own `problems` is not trusted
        print(f"refused: {path.name}: " + "; ".join(problems), flush=True)
        raise SystemExit(EXIT_REFUSED)
    return {str(c): float(v) for c, v in cast(Mapping[str, float], raw["strengths"]).items()}


# ---- the oracle


def bar_days(h: Harness, cross_span: CrossSpan) -> int:
    """The days the arm's pooled S3 covers on the harness shapes: its own confirmation split and the other window's
    confirmation split, or (C1, `cross_span` "evaluation") the other window's selection + confirmation days."""
    others = [(sel, conf) for w, (sel, conf) in h.shapes.items() if w != OWN_WINDOW]
    other = sum(conf if cross_span == "confirmation" else sel + conf for sel, conf in others)
    return h.shapes[OWN_WINDOW][1] + other


def oracle_joined(h: Harness, m: Markets, cross_span: CrossSpan) -> F64:
    """The stable_beta oracle's daily pnl on the days the arm pools (own confirmation split, then the other window's
    confirmation split or, C1, its evaluation span). Window i's market was drawn on seed `m.seed + i` (the order of
    the shapes, `Harness.markets`), its supply on the same seed (`synthetic_panel`)."""
    own: list[F64] = []
    rest: list[F64] = []
    for i, (w, (sel, conf)) in enumerate(h.shapes.items()):
        days = conf if w == OWN_WINDOW or cross_span == "confirmation" else sel + conf
        closes = m.closes[w]
        stable = null_stable_supply(closes.shape[0], seed=m.seed + i, timeframe_ns=DAY_NS)
        (own if w == OWN_WINDOW else rest).append(stable_oracle_tail(closes, stable, days))
    return np.concatenate([*own, *rest])


def same_bar_oracle(
    h: Harness, m: Markets, plants: tuple[Plant, ...], seed: int, *, cross_span: CrossSpan, rho: float
) -> dict[str, object]:
    """The same-bar oracle of a signal market: its pnl on the days the arm pools over the arm's stage-1 bar (the
    pair's one-batch N, `bar_days`, rho 0 or E2's rho_bar), then the validator's significance part on the synthetic
    holdout (seed + 7, planted like the batch's markets)."""
    joined = oracle_joined(h, m, cross_span)
    n, days = h.pooled_n(), bar_days(h, cross_span)
    bar = m_rho_bar(n, days, rho)
    long = h.long_closes("none", 0.0, seed + 7, plants=plants)
    hold = stable_oracle_tail(
        long, null_stable_supply(long.shape[0], seed=seed + 7, timeframe_ns=DAY_NS), h.holdout_days
    )
    passed = oracle_stage(joined, hold, bar=bar, rule=h.rule) == "pass"
    out: dict[str, object] = {"oracle_pass": passed, "oracle_days": int(joined.shape[0]), "bar_days": days}
    return out | {"oracle_n": n, "oracle_bar": bar}


# ---- runs


def _row(
    key: str, fields: Mapping[str, object], arm: Mapping[str, object], prov: Provenance, t0: float
) -> dict[str, object]:
    return {
        "key": key,
        **fields,
        ARM_KEY: dict(arm),
        **asdict(prov),
        "seconds": round(time.perf_counter() - t0, 1),
        "peak_mb": round(peak_mb()),
        "free_mb": round(free_mb()),
    }


def _stop(written: int, limit: int | None, deadline: float | None) -> bool:
    return (limit is not None and written >= limit) or (deadline is not None and time.time() > deadline)


def _batch(h: Harness, m: Markets, spec: Source5Spec, seed: int, *, run_id: str) -> dict[str, object]:
    """One batch's arm record. Stage 1 "r0": judged at R0. Stage 1 "m_rho": the batch also records what E2's rule
    reads and is judged exactly when it is a stage-1 candidate at rho_bar (flag M_RHO_FLAG), as tools/measure_e7.py."""
    read = run_arm(h, m, FAMILY, spec.arm, seed + 3, run_id=run_id)
    settings = {"arm_settings": spec.arm.settings()}
    if spec.stage1 == "r0":
        return arm_row(h, read, "none", 0.0, seed, judge_on=JUDGED_ON) | settings
    s = read.summary
    n = pooled_n([], h.prior, choice_n=choice_count(s))
    days, r0_bar = s.get("pooled_days"), s.get("pooled_threshold")
    if isinstance(days, int) and isinstance(r0_bar, float):
        mine = m_rho_bar(n, days, 0.0)
        if not math.isclose(mine, r0_bar, rel_tol=1e-12):
            raise RuntimeError(f"{read.fold}: the runner's R0 bar {r0_bar!r} is not the bar of N {n}, {days} days")
    facts: dict[str, object] = {"cross_sr": s.get("cross_sr"), "not_cell_best": s.get("not_cell_best") is True}
    facts["pooled_n"] = n
    rho = oracle_rho(spec)
    flag = m_rho_candidate({"cause": read.cause, "pooled_sr": s.get("pooled_sr"), "pooled_days": days} | facts, rho)
    flagged = replace(read, flags={**read.flags, M_RHO_FLAG: flag})
    out = arm_row(h, flagged, "none", 0.0, seed, judge_on=(M_RHO_FLAG,)) | facts | settings
    out["bar_m_rho"] = m_rho_bar(n, days, rho) if isinstance(days, int) else None
    return out


def signal_run(
    h: Harness,
    spec: Source5Spec,
    cond: str,
    strength: float,
    *,
    base_seed: int,
    state: Path,
    prov: Provenance,
    limit: int | None,
    deadline: float | None,
) -> int:
    have = {str(r.get("key")) for r in read_rows(state)}
    plants = (Plant(SHAPE, strength),)
    written = 0
    for k in range(SIGNAL_BATCHES[cond]):
        key = signal_key(cond, k)
        if key in have:
            continue
        if _stop(written, limit, deadline):
            break
        guard()
        t0 = time.perf_counter()
        seed = seed_of(base_seed, "signal", cond, k)
        m = h.markets("none", 0.0, seed, plants=plants)
        arm = _batch(h, m, spec, seed, run_id=f"s5-{cond}-{k}")
        oracle = same_bar_oracle(h, m, plants, seed, cross_span=spec.arm.cross_span, rho=oracle_rho(spec))
        fields: dict[str, object] = {"kind": "signal", "condition": cond, "k": k, "seed": seed, "family": FAMILY}
        fields |= {"strength": strength, "plants": {SHAPE: strength}} | oracle
        row = _row(key, fields, arm, prov, t0)
        note(append_row(state, row), state)
        written += 1
        print(key, row["seconds"], "s", flush=True)
    return written


def null_run(
    h: Harness,
    spec: Source5Spec,
    kind: str,
    *,
    base_seed: int,
    state: Path,
    prov: Provenance,
    limit: int | None,
    deadline: float | None,
) -> int:
    have = {str(r.get("key")) for r in read_rows(state)}
    written = 0
    for k in range(NULL_BATCHES):
        key = null_key(kind, k)
        if key in have:
            continue
        if _stop(written, limit, deadline):
            break
        guard()
        t0 = time.perf_counter()
        seed = seed_of(base_seed, "null", kind, k)
        m = h.markets("none", 0.0, seed)
        arm = _batch(h, m, spec, seed, run_id=f"s5n-{kind}-{k}")
        fields: dict[str, object] = {"kind": f"null_{kind}", "k": k, "seed": seed, "family": FAMILY}
        row = _row(key, fields, arm, prov, t0)
        note(append_row(state, row), state)
        written += 1
        print(key, row["seconds"], "s", flush=True)
    return written


# ---- the report


def _frac(x: Fraction | None) -> str:
    return "-" if x is None else f"{float(x):.4f}"


def _met(ok: bool) -> str:
    return "met" if ok else "NOT met"


def render(v: Source5Verdict) -> str:
    z4, z6 = v.z4, v.z6
    lines = [
        "# Source 5 (stablecoin supply): harness recovery (ADR-084 decision 3)",
        "",
        f"z4: {z4.recovered} / {z4.batches} recovered, oracle {z4.oracle_hits} / {z4.oracle_markets}",
        f"- (a) recovery / oracle rate {_frac(z4.ratio)} >= 0.12: {_met(v.gate_a)}",
        f"- (b) Wilson 95 % lower bound {z4.lower:.4f} > 0.01: {_met(v.gate_b)}",
        f"- (c) oracle pass rate {_frac(z4.oracle_rate)} >= 0.30: {_met(v.gate_c)}",
        f"z6 (reported): {z6.recovered} / {z6.batches} recovered, oracle {z6.oracle_hits} / {z6.oracle_markets}",
        "",
    ]
    for kind, n in v.nulls.items():
        lines.append(
            f"null {kind}: {n.candidates} / {n.batches} stage-1 candidates (<= 3), {n.passes} final passes (<= 1):"
            f" {_met(n.passed)}"
        )
    lines += ["", f"testable source: {'yes' if v.testable else 'no'}", ""]
    return "\n".join(lines)


def _rows(root: Path) -> list[dict[str, object]]:
    sd = state_dir(root, False)
    names = [f"signal-{c}" for c in CONDITIONS] + [f"null-{k}" for k in NULLS]
    return [r for name in names for r in read_rows(sd / f"{name}.jsonl")]


def registration_row_problems(rows: Sequence[Mapping[str, object]]) -> list[str]:
    if REGISTRATION_SHA256 is None:
        return ["REGISTRATION_SHA256 is None: the measurement is not registered, nothing is judged"]
    if other := [str(r.get("key")) for r in rows if r.get("registration_sha256") != REGISTRATION_SHA256]:
        return [f"{len(other)} rows carry another registration_sha256 than the registered one, e.g. {other[0]}"]
    return []


def report(root: Path, spec: Source5Spec) -> int:
    rows = _rows(root)
    d = digest(spec)
    if problems := registration_row_problems(rows) or report_problems(rows, spec, d):
        print("not judged: " + "; ".join(problems), flush=True)
        return EXIT_REFUSED
    text = render(judgment(rows, spec, d))
    (state_dir(root, False) / "report.md").write_bytes(text.encode("utf-8"))
    print(text, flush=True)
    return 0


# ---- main


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", nargs="?", choices=("setup", "signal", "null"))
    ap.add_argument("--condition", choices=CONDITIONS)
    ap.add_argument("--kind", choices=NULLS)
    ap.add_argument("--draws", type=int, help="setup: markets per strength fit (no default)")
    ap.add_argument("--iters", type=int, help="setup: halvings of each fit (no default)")
    ap.add_argument("--zero-draws", type=int, help="setup: markets of the strength-0 check (no default)")
    ap.add_argument(
        "--registered-setup",
        action="store_true",
        help="setup without --trial: yes, the one registered fit on seed 79 (its file is never overwritten)",
    )
    ap.add_argument("--root", type=Path, default=DATA_ROOT)
    ap.add_argument("--check-only", action="store_true", help="the start checks only")
    ap.add_argument("--report", action="store_true", help="judge the rows (the whole registered design only)")
    ap.add_argument("--limit", type=int, default=None, help="stop after this many new rows (resume later)")
    ap.add_argument("--max-hours", type=float, default=None, help="stop starting new markets after this long")
    ap.add_argument("--trial", action="store_true", help="an unregistered run: state of its own, never judged")
    ap.add_argument("--seed", type=int, default=TRIAL_SEED, help="--trial only: the base seed (never 56..91)")
    ap.add_argument("--small", action="store_true", help="--trial only: short markets (tests)")
    a = ap.parse_args(argv)
    if not a.trial and (a.seed != TRIAL_SEED or a.small):
        ap.error("--seed and --small are for --trial")
    if a.trial and (problem := trial_seed_problem(a.seed, trial=True)):
        ap.error(problem)
    if a.registered_setup and (a.trial or a.what != "setup"):
        ap.error("--registered-setup is for setup without --trial")
    if a.trial and a.report:
        ap.error("a trial is never judged: --report reads the registered rows only")
    if a.what == "signal" and a.condition is None:
        ap.error("signal needs --condition")
    if a.what == "null" and a.kind is None:
        ap.error("null needs --kind")
    if a.what == "setup" and (a.draws is None or a.iters is None or a.zero_draws is None):
        ap.error("setup needs --draws, --iters and --zero-draws (the registration's numbers; no default)")
    spec = SPEC
    if spec is None:
        print("refused: " + "; ".join(registration_problems(spec)), flush=True)
        if not a.trial:  # name everything a registered call still lacks
            print("refused: " + "; ".join(registered_call_problems(a.root, spec)[1:]), flush=True)
        return EXIT_REFUSED
    if a.report:
        return report(a.root, spec)
    if a.what == "setup" and not a.trial:
        if not a.registered_setup:  # a forgotten --trial must not fit on the registered seed
            print(
                "refused: setup without --trial is the registered fit (seed 79, never overwritten): "
                "pass --registered-setup, or --trial for a trial",
                flush=True,
            )
            return EXIT_REFUSED
        if a.zero_draws != STRENGTH_ZERO_DRAWS:  # it could only end in a problem, after using up the one fit
            print(
                f"refused: the registered setup needs --zero-draws {STRENGTH_ZERO_DRAWS} (ADR-071 addendum 4)",
                flush=True,
            )
            return EXIT_REFUSED
        if problems := harness_problems(a.root):  # the setup is what SETUP_SHA256 later pins
            print("refused: " + "; ".join(problems), flush=True)
            return EXIT_REFUSED
    elif not a.trial and (problems := registered_call_problems(a.root, spec)):
        print("refused: " + "; ".join(problems), flush=True)
        return EXIT_REFUSED
    if a.check_only:
        print("start checks passed" if not a.trial else "trial: no start checks", flush=True)
        return 0
    if a.what is None:
        ap.error("name setup, signal or null (or --check-only / --report)")
    limit_polars_threads(2, program=__file__)  # Polars is loaded by now: the variable alone would change nothing
    os.environ.setdefault("NUMBA_NUM_THREADS", "2")
    guard()  # before the inputs are read: nothing starts on a machine that is already short
    sd = state_dir(a.root, a.trial)
    holdout = SMALL_HOLDOUT if a.small else HOLDOUT_DAYS
    if a.what == "setup":
        path = setup_path(a.root, a.trial)
        if path.exists():
            print(f"refused: {path.name} exists; a setup is never overwritten", flush=True)
            return EXIT_REFUSED
        base_seed = a.seed if a.trial else SEEDS["signal"]
        fitted = fit_setup(
            load_inputs(a.root),
            days=holdout,
            draws=a.draws,
            iters=a.iters,
            zero_draws=a.zero_draws,
            base_seed=base_seed,
        )
        problems = setup_fit_problems(fitted)
        body = {"spec_digest": digest(spec), "trial": a.trial, "seed": base_seed, **fitted, "problems": problems}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((json.dumps(body, sort_keys=True, indent=1) + "\n").encode("utf-8"))
        print(f"setup written: {path.name}", flush=True)
        if problems and not a.trial:  # the file stays as the record; no registered call reads it
            print("refused: the registered setup is outside its fit check: " + "; ".join(problems), flush=True)
            return EXIT_REFUSED
        return 0
    limit = a.limit if a.limit is not None or not a.trial else TRIAL_LIMIT
    prov = provenance(REPO, REGISTRATION_DOC, digest(spec), trial=a.trial)
    deadline = None if a.max_hours is None else time.time() + 3_600 * a.max_hours
    strengths = read_strengths(setup_path(a.root, a.trial), spec, trial=a.trial) if a.what == "signal" else {}
    inputs = load_inputs(a.root)
    shapes = SMALL_SHAPES if a.small else REGISTERED_SHAPES
    null = "neutral" if a.what == "signal" else str(a.kind)
    name = f"signal-{a.condition}" if a.what == "signal" else f"null-{a.kind}"
    h = Harness(
        inputs, sd / "tmp" / name, null=null, shapes=shapes, holdout_days=holdout, ledger_tag="s5", market_inputs=True
    )
    common: dict[str, Any] = {"state": sd / f"{name}.jsonl", "prov": prov, "limit": limit, "deadline": deadline}
    if a.what == "signal":
        base = a.seed if a.trial else SEEDS["signal"]
        n = signal_run(h, spec, a.condition, strengths[a.condition], base_seed=base, **common)
    else:
        n = null_run(h, spec, a.kind, base_seed=a.seed if a.trial else SEEDS[a.kind], **common)
    shutil.rmtree(h.work, ignore_errors=True)
    print(json.dumps({"written": n, "state": str(sd)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
