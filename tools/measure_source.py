"""The harness recovery floor of a source card (srcloop2, ADR-094 addendum 1; `validator/source_recovery.py`): source
5's measurement for a family of the market-level frame, one card a run.

    uv run python tools/measure_source.py --card <id> --trial --root <root> setup --draws D --iters I --zero-draws Z
    uv run python tools/measure_source.py --card <id> --trial --root <root> signal --condition z4|z6 [--limit N]
    uv run python tools/measure_source.py --card <id> --trial --root <root> null --kind neutral|bootstrap [--limit N]

NOT REGISTERED: no card has a spec (`source_recovery.SPECS`), so every call without --trial exits 3, `--report`
included. The registered paths (the pinned registration document and setup files, the fixed work tree, the report)
are added with a card's registration (srcloop2b); until then this tool only runs trials: seed 9 (never a registered
seed 56..92 or 101..112), never judged, state of their own under `<root>/run/source-trial-<card>/` (the setup in
`setup.json`, rows in `signal-<condition>.jsonl` / `null-<kind>.jsonl`), 20 rows a call unless --limit says otherwise.

A trial reads the registered card list (`docs/source-cards/2026-12-30-cards-r1.json`), the harness v2.1 setup file
(read only, pinned) and the base panel; it plants the market shape under the card's column name and frame
(`source_recovery.draft_spec`) and runs the card's family on the cell `<family>@1d|top100|w2`. Before every market:
free memory >= 3,000 MB, otherwise exit 3. stdout names keys and seconds only."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

import numpy as np

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.search.campaign_runner import CrossSpan
from quant_research.search.source_cards import SourceCardError, load, problems
from quant_research.validator.e2_effective_n import m_rho_bar
from quant_research.validator.funnel_power import TRIAL_SEED, oracle_stage, trial_seed_problem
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
)
from quant_research.validator.source5_recovery import (
    ARM_KEY,
    CONDITIONS,
    NULL_BATCHES,
    NULLS,
    SIGNAL_BATCHES,
    Z_OF,
    null_key,
    setup_fit_problems,
    signal_key,
)
from quant_research.validator.source_recovery import (
    SHAPE,
    CardSpec,
    CardSpecError,
    digest,
    draft_spec,
    oracle_tail,
    registration_problems,
    trial_dir,
)

REPO = Path(__file__).resolve().parents[1]
DATA_ROOT = Path("/home/csh/dev/qr-data")
CARDS = "docs/source-cards/2026-12-30-cards-r1.json"
# the harness v2.1 setup every measurement since E1 pins (start N, volumes); read only
HARNESS_SETUP_SHA256 = "70a0df42c08a617554c6feef3ed34552086e2c5086dfecd3acaf3bd0600833d4"
REGISTRATION_DOC = "docs/measurements/source-{card}-registration.md"  # written at a card's registration
TRIAL_LIMIT = 20
JUDGED_ON = ("r0",)


def guard() -> None:
    problem = memory_problem(free_mb(), MIN_FREE_MB)
    if problem is not None:
        print(f"STOP: {problem}", flush=True)
        raise SystemExit(EXIT_REFUSED)


def note(dropped: int, state: Path) -> None:
    if dropped:
        print(f"note: dropped an unfinished last line of {state.name} ({dropped} bytes)", flush=True)


def annual_sr_of(z: float, days: int) -> float:
    return z * math.sqrt(365.0 / days)


def fit_setup(
    inputs: Inputs, spec: CardSpec, *, days: int, draws: int, iters: int, zero_draws: int, base_seed: int
) -> dict[str, object]:
    """The planted shape's strength of every condition under the card's frame, and the strength-0 check (as source
    5's setup: neutral null, the harness blocks, prefix-stable markets)."""
    closes = hourly_closes(inputs.base)[2]
    common: dict[str, Any] = {"block_len": BLOCK_DAYS, "null": "neutral", "prefix_stable": True}
    common |= {"timeframe_ns": DAY_NS, "market_frame": spec.frame}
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


def read_strengths(path: Path, spec: CardSpec, days: int) -> dict[str, float]:
    if not path.exists():
        print(f"refused: the setup file {path.name} is missing; run setup first", flush=True)
        raise SystemExit(EXIT_REFUSED)
    raw = cast(dict[str, Any], json.loads(path.read_bytes().decode("utf-8")))
    if raw.get("spec_digest") != digest(spec) or raw.get("trial") is not True:
        print(f"refused: {path.name} was fitted for another spec or run kind", flush=True)
        raise SystemExit(EXIT_REFUSED)
    fitted = cast(Mapping[str, object], raw.get("fit") or {}).get("days")
    if fitted != days:  # a --small setup's strengths are not those of the full holdout, and the reverse
        print(f"refused: {path.name} was fitted on {fitted} holdout days, this run uses {days}", flush=True)
        raise SystemExit(EXIT_REFUSED)
    return {str(c): float(v) for c, v in cast(Mapping[str, float], raw["strengths"]).items()}


def bar_days(h: Harness, cross_span: CrossSpan) -> int:
    others = [(sel, conf) for w, (sel, conf) in h.shapes.items() if w != OWN_WINDOW]
    other = sum(conf if cross_span == "confirmation" else sel + conf for sel, conf in others)
    return h.shapes[OWN_WINDOW][1] + other


def oracle_joined(h: Harness, m: Markets, spec: CardSpec) -> F64:
    """The planted shape's oracle pnl on the days the arm pools (as `tools/measure_source5.py` `oracle_joined`)."""
    own: list[F64] = []
    rest: list[F64] = []
    for i, (w, (sel, conf)) in enumerate(h.shapes.items()):
        days = conf if w == OWN_WINDOW or spec.arm.cross_span == "confirmation" else sel + conf
        closes = m.closes[w]
        series = null_stable_supply(closes.shape[0], seed=m.seed + i, timeframe_ns=DAY_NS)
        (own if w == OWN_WINDOW else rest).append(oracle_tail(closes, series, days, spec.frame))
    return np.concatenate([*own, *rest])


def same_bar_oracle(h: Harness, m: Markets, plants: tuple[Plant, ...], seed: int, spec: CardSpec) -> dict[str, object]:
    joined = oracle_joined(h, m, spec)
    n, days = h.pooled_n(), bar_days(h, spec.arm.cross_span)
    bar = m_rho_bar(n, days, 0.0)
    long = h.long_closes("none", 0.0, seed + 7, plants=plants)
    series = null_stable_supply(long.shape[0], seed=seed + 7, timeframe_ns=DAY_NS)
    hold = oracle_tail(long, series, h.holdout_days, spec.frame)
    passed = oracle_stage(joined, hold, bar=bar, rule=h.rule) == "pass"
    out: dict[str, object] = {"oracle_pass": passed, "oracle_days": int(joined.shape[0]), "bar_days": days}
    return out | {"oracle_n": n, "oracle_bar": bar}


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


def _batch(h: Harness, m: Markets, spec: CardSpec, seed: int, *, run_id: str) -> dict[str, object]:
    read = run_arm(h, m, spec.family, spec.arm, seed + 3, run_id=run_id)
    return arm_row(h, read, "none", 0.0, seed, judge_on=JUDGED_ON) | {"arm_settings": spec.arm.settings()}


def run(
    h: Harness,
    spec: CardSpec,
    what: str,
    name: str,
    strength: float,
    *,
    base_seed: int,
    state: Path,
    prov: Provenance,
    limit: int,
) -> int:
    """`what` "signal": the batches of condition `name` planted at `strength`, each with its same-bar oracle;
    "null": the batches of null `name`, nothing planted."""
    have = {str(r.get("key")) for r in read_rows(state)}
    plants = (Plant(SHAPE, strength),) if what == "signal" else ()
    total = SIGNAL_BATCHES[name] if what == "signal" else NULL_BATCHES
    written = 0
    for k in range(total):
        key = signal_key(name, k) if what == "signal" else null_key(name, k)
        if key in have:
            continue
        if written >= limit:
            break
        guard()
        t0 = time.perf_counter()
        seed = seed_of(base_seed, what, name, k)
        m = h.markets("none", 0.0, seed, plants=plants)
        arm = _batch(h, m, spec, seed, run_id=f"src-{spec.card}-{what[0]}-{name}-{k}")
        fields: dict[str, object] = {"card": spec.card, "k": k, "seed": seed, "family": spec.family}
        if what == "signal":
            fields |= {"kind": "signal", "condition": name, "strength": strength, "plants": {SHAPE: strength}}
            fields |= same_bar_oracle(h, m, plants, seed, spec)
        else:
            fields |= {"kind": f"null_{name}"}
        row = _row(key, fields, arm, prov, t0)
        note(append_row(state, row), state)
        written += 1
        print(key, row["seconds"], "s", flush=True)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", nargs="?", choices=("setup", "signal", "null"))
    ap.add_argument("--card", required=True, help="the card's id in the registered list")
    ap.add_argument("--condition", choices=CONDITIONS)
    ap.add_argument("--kind", choices=NULLS)
    ap.add_argument("--draws", type=int, help="setup: markets per strength fit (no default)")
    ap.add_argument("--iters", type=int, help="setup: halvings of each fit (no default)")
    ap.add_argument("--zero-draws", type=int, help="setup: markets of the strength-0 check (no default)")
    ap.add_argument("--root", type=Path, default=DATA_ROOT)
    ap.add_argument("--report", action="store_true", help="judge a registered card's rows (no card is registered)")
    ap.add_argument("--limit", type=int, default=TRIAL_LIMIT, help="stop after this many new rows (resume later)")
    ap.add_argument("--trial", action="store_true", help="an unregistered run: state of its own, never judged")
    ap.add_argument("--seed", type=int, default=TRIAL_SEED, help="--trial only: the base seed (never a registered one)")
    ap.add_argument("--small", action="store_true", help="--trial only: short markets (tests)")
    a = ap.parse_args(argv)
    if a.trial and (problem := trial_seed_problem(a.seed, trial=True)):
        ap.error(problem)
    if a.trial and a.report:
        ap.error("a trial is never judged: --report reads the registered rows only")
    if not a.trial:  # nothing is registered: the registered paths come with a card's registration (srcloop2b)
        if a.seed != TRIAL_SEED or a.small:
            ap.error("--seed and --small are for --trial")
        print("refused: " + "; ".join(registration_problems(a.card) or ["no registered path exists yet"]), flush=True)
        return EXIT_REFUSED
    if a.what is None:
        ap.error("name setup, signal or null")
    if a.what == "signal" and a.condition is None:
        ap.error("signal needs --condition")
    if a.what == "null" and a.kind is None:
        ap.error("null needs --kind")
    if a.what == "setup" and (a.draws is None or a.iters is None or a.zero_draws is None):
        ap.error("setup needs --draws, --iters and --zero-draws (no default)")
    try:
        cards = load(REPO / CARDS)
        if found := problems(cards):
            raise SourceCardError("; ".join(found))
        spec = draft_spec(cards, a.card)
    except (SourceCardError, CardSpecError, OSError) as e:
        print(f"refused: {e}", flush=True)
        return EXIT_REFUSED
    if bad := setup_problems(a.root, HARNESS_SETUP_SHA256):
        print("refused: " + "; ".join(bad), flush=True)
        return EXIT_REFUSED
    limit_polars_threads(2, program=__file__)  # Polars is loaded by now: the variable alone would change nothing
    os.environ.setdefault("NUMBA_NUM_THREADS", "2")
    guard()
    sd = a.root / "run" / trial_dir(spec.card)
    holdout = SMALL_HOLDOUT if a.small else HOLDOUT_DAYS
    setup = sd / "setup.json"
    if a.what == "setup":
        if setup.exists():
            print(f"refused: {setup.name} exists; a setup is never overwritten", flush=True)
            return EXIT_REFUSED
        t0 = time.perf_counter()
        fitted = fit_setup(
            load_inputs(a.root),
            spec,
            days=holdout,
            draws=a.draws,
            iters=a.iters,
            zero_draws=a.zero_draws,
            base_seed=a.seed,
        )
        body = {"spec_digest": digest(spec), "trial": True, "seed": a.seed, "card": spec.card, **fitted}
        body |= {"problems": setup_fit_problems(fitted), "seconds": round(time.perf_counter() - t0, 1)}
        setup.parent.mkdir(parents=True, exist_ok=True)
        setup.write_bytes((json.dumps(body, sort_keys=True, indent=1) + "\n").encode("utf-8"))
        print(f"setup written: {setup.name}", flush=True)
        return 0
    prov = provenance(REPO, REGISTRATION_DOC.format(card=spec.card), digest(spec), trial=True)
    strengths = read_strengths(setup, spec, holdout) if a.what == "signal" else {}
    name = str(a.condition) if a.what == "signal" else str(a.kind)
    null = "neutral" if a.what == "signal" else name
    h = Harness(
        load_inputs(a.root),
        sd / "tmp" / f"{a.what}-{name}",
        null=null,
        shapes=SMALL_SHAPES if a.small else REGISTERED_SHAPES,
        holdout_days=holdout,
        ledger_tag=f"src-{spec.card}",
        market_inputs=True,
        market_column=spec.column,
        market_frame=spec.frame,
    )
    n = run(
        h,
        spec,
        a.what,
        name,
        strengths.get(name, 0.0),
        base_seed=a.seed,
        state=sd / f"{a.what}-{name}.jsonl",
        prov=prov,
        limit=a.limit,
    )
    shutil.rmtree(h.work, ignore_errors=True)
    print(json.dumps({"written": n, "state": str(sd)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
