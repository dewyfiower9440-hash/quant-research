"""The harness recovery floor of a source card (srcloop2 / srcloop2b, ADR-094 addenda 1 and 2;
`validator/source_recovery.py`): source 5's measurement for a family of the market-level frame, one card a run.

    uv run python tools/measure_source.py --card <id> --trial --root <root> setup --draws D --iters I --zero-draws Z
    uv run python tools/measure_source.py --card <id> --trial --root <root> signal --condition z4|z6 [--limit N]
    uv run python tools/measure_source.py --card <id> --trial --root <root> null --kind neutral|bootstrap [--limit N]

    uv run python tools/measure_source.py --card <id> --root <root> setup --registered-setup --draws D --iters I \
        --zero-draws 4000
    uv run python tools/measure_source.py --card <id> --root <root> --check-only | signal ... | null ... | --report
    (signal / null also take --max-hours H: no new market is started after it; the same call resumes)

REGISTRATION (srcloop2b): the specs are fixed (`source_recovery.SPECS`, what the card list and the code give). A
call without --trial runs only in the registration commit of the one document `REGISTRATION_DOC` (its sha256 in
`REGISTRATION_SHA256`, the work tree unchanged), with the card's own setup file `<root>/run/source-<card>.setup.json`
pinned in `SETUP_SHA256[card]` and the harness setup file pinned; while a pin is None every such call exits 3,
except the fit that the pin is made from:
the card's setup is fitted ONCE on its registered seed by `setup --registered-setup` (never overwritten; a fit
outside its check is kept as the record, exits 3 and is not refitted: that card is not registered). Rows go to
`<root>/run/source-<card>/`; `--report` judges only the whole registered key set of rows that carry this
registration and the card's digest, by source 5's floors, and writes `report.md` there.

Trials: seed 9 (never a registered seed 56..92 or 101..112), never judged, state of their own under
`<root>/run/source-trial-<card>/` (the setup in `setup.json`, rows in `signal-<condition>.jsonl` /
`null-<kind>.jsonl`), 20 rows a call unless --limit says otherwise.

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
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import numpy as np

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.search.campaign_runner import CrossSpan
from quant_research.search.source_cards import SourceCardError, load, problems
from quant_research.validator.e2_effective_n import m_rho_bar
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
    NULL_BATCHES,
    NULLS,
    SIGNAL_BATCHES,
    Z_OF,
    Source5Verdict,
    null_key,
    setup_fit_problems,
    signal_key,
)
from quant_research.validator.source_recovery import (
    SHAPE,
    SPECS,
    CardSpec,
    CardSpecError,
    digest,
    draft_spec,
    judgment,
    oracle_tail,
    registration_problems,
    report_problems,
    seeds_of,
    state_dir,
    trial_dir,
)

REPO = Path(__file__).resolve().parents[1]
DATA_ROOT = Path("/home/csh/dev/qr-data")
CARDS = "docs/source-cards/2026-12-30-cards-r1.json"
# the harness v2.1 setup every measurement since E1 pins (start N, volumes); read only
HARNESS_SETUP_SHA256 = "70a0df42c08a617554c6feef3ed34552086e2c5086dfecd3acaf3bd0600833d4"
REGISTRATION_DOC = "docs/measurements/2026-12-31-source-cards-registration.md"  # one document for the cards
# set by the registration commit: the document's sha256 and each card's own setup file (fitted once on its seed)
REGISTRATION_SHA256: str | None = "4d42b4fbdf96b1f05255dbaa55ca8f6bd08b9673d19df2deea363af735faddb8"
SETUP_SHA256: dict[str, str | None] = {
    "fng": "3787bce65ea24a920536e2141472455fee1b8453bd3ceb7607c79e85f169a907",
    "dfund": "8b340f1d69f20dc67c6f4367907798e8826513effe9747e876e97bbb7be4f749",
    "onchain": "67287e14ec9a6676295330ec74393e23e6a1e390997955cb05f7bed52ed7726d",
}
TRIAL_LIMIT = 20
JUDGED_ON = ("r0",)


def guard() -> None:
    problem = memory_problem(free_mb(), MIN_FREE_MB)
    if problem is not None:
        print(f"STOP: {problem}", flush=True)
        raise SystemExit(EXIT_REFUSED)


def setup_name(card: str) -> str:
    return f"{state_dir(card)}.setup.json"


def setup_path(root: Path, card: str, trial: bool) -> Path:
    return root / "run" / trial_dir(card) / "setup.json" if trial else root / "run" / setup_name(card)


def pinned_setup_problems(root: Path, spec: CardSpec) -> list[str]:
    """Why the card's pinned setup file is not its registered fit: another spec's, a trial's, another seed's, or one
    whose fit check has (or does not record) problems. A missing file is `setup_problems`' to name."""
    path = setup_path(root, spec.card, False)
    if not path.exists():
        return []
    raw = cast(dict[str, Any], json.loads(path.read_bytes().decode("utf-8")))
    seed = seeds_of(spec)["signal"]
    out: list[str] = []
    if raw.get("spec_digest") != digest(spec):
        out.append(f"{path.name} was fitted for another spec")
    if raw.get("trial") is not False:
        out.append(f"{path.name} is a trial's setup")
    if raw.get("seed") != seed:
        out.append(f"{path.name} was not fitted on the registered seed {seed}")
    if raw.get("problems") != []:
        out.append(f"{path.name} records problems (or no `problems` field): {raw.get('problems')}")
    return out + setup_fit_problems(raw)


def registered_call_problems(root: Path, card: str) -> list[str]:
    """Why a non-trial run of `card` may not start: its spec, the document's start checks (the registration commit,
    unchanged), the card's own pinned setup file and the harness setup file."""
    out = registration_problems(card)
    out += start_problems(REPO, REGISTRATION_DOC, REGISTRATION_SHA256 or "")
    pinned = SETUP_SHA256.get(card)
    if pinned is None:
        out.append(f"SETUP_SHA256[{card!r}] is None: the card's setup file is not pinned (the card is not registered)")
    else:
        out += setup_problems(root, pinned, setup_name=setup_name(card))
        spec = SPECS.get(card)
        if spec is not None:
            out += pinned_setup_problems(root, spec)
    return out + setup_problems(root, HARNESS_SETUP_SHA256)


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


def read_strengths(path: Path, spec: CardSpec, days: int, *, trial: bool) -> dict[str, float]:
    if not path.exists():
        print(f"refused: the setup file {path.name} is missing; run setup first", flush=True)
        raise SystemExit(EXIT_REFUSED)
    raw = cast(dict[str, Any], json.loads(path.read_bytes().decode("utf-8")))
    if raw.get("spec_digest") != digest(spec) or raw.get("trial") is not trial:
        print(f"refused: {path.name} was fitted for another spec or run kind", flush=True)
        raise SystemExit(EXIT_REFUSED)
    fitted = cast(Mapping[str, object], raw.get("fit") or {}).get("days")
    if fitted != days:  # a --small setup's strengths are not those of the full holdout, and the reverse
        print(f"refused: {path.name} was fitted on {fitted} holdout days, this run uses {days}", flush=True)
        raise SystemExit(EXIT_REFUSED)
    if not trial and (found := setup_fit_problems(raw) or list(raw.get("problems") or [])):
        # a registered run recomputes the fit check: the file's own `problems` is not taken on trust
        print(f"refused: {path.name} is outside its fit check: " + "; ".join(map(str, found)), flush=True)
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
    limit: int | None,
    deadline: float | None = None,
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
        if (limit is not None and written >= limit) or (deadline is not None and time.time() > deadline):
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


def _met(ok: bool) -> str:
    return "met" if ok else "NOT met"


def _frac(x: Fraction | None) -> str:
    return "-" if x is None else f"{float(x):.4f}"


def render(spec: CardSpec, v: Source5Verdict) -> str:
    z4, z6 = v.z4, v.z6
    out = [
        f"# Source card {spec.card} ({spec.family}, column {spec.column}): harness recovery (ADR-094, ADR-084 3)",
        "",
        f"z4: {z4.recovered} / {z4.batches} recovered, oracle {z4.oracle_hits} / {z4.oracle_markets}",
        f"- (a) recovery / oracle rate {_frac(z4.ratio)} >= 0.12: {_met(v.gate_a)}",
        f"- (b) Wilson 95 % lower bound {z4.lower:.4f} > 0.01: {_met(v.gate_b)}",
        f"- (c) oracle pass rate {_frac(z4.oracle_rate)} >= 0.30: {_met(v.gate_c)}",
        f"z6 (reported): {z6.recovered} / {z6.batches} recovered, oracle {z6.oracle_hits} / {z6.oracle_markets}",
        "",
    ]
    for kind, n in v.nulls.items():
        out.append(
            f"null {kind}: {n.candidates} / {n.batches} stage-1 candidates (<= 3), {n.passes} final passes (<= 1):"
            f" {_met(n.passed)}"
        )
    out += ["", f"testable source: {'yes' if v.testable else 'no'}", ""]
    return "\n".join(out)


def registration_row_problems(rows: Sequence[Mapping[str, object]]) -> list[str]:
    if REGISTRATION_SHA256 is None:
        return ["REGISTRATION_SHA256 is None: no card is registered, nothing is judged"]
    if other := [str(r.get("key")) for r in rows if r.get("registration_sha256") != REGISTRATION_SHA256]:
        return [f"{len(other)} rows carry another registration_sha256 than the registered one, e.g. {other[0]}"]
    return []


def report(root: Path, spec: CardSpec) -> int:
    """Judge the card's registered rows: only the whole registered key set, every row of this registration."""
    sd = root / "run" / state_dir(spec.card)
    names = [f"signal-{c}" for c in CONDITIONS] + [f"null-{k}" for k in NULLS]
    rows = [r for name in names for r in read_rows(sd / f"{name}.jsonl")]
    d = digest(spec)
    if SETUP_SHA256.get(spec.card) is None:
        print(f"not judged: card {spec.card!r} is not registered (no pinned setup)", flush=True)
        return EXIT_REFUSED
    if found := registration_row_problems(rows) or report_problems(rows, spec, d):
        print("not judged: " + "; ".join(found), flush=True)
        return EXIT_REFUSED
    text = render(spec, judgment(rows, spec, d))
    (sd / "report.md").write_bytes(text.encode("utf-8"))
    print(text, flush=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", nargs="?", choices=("setup", "signal", "null"))
    ap.add_argument("--card", required=True, help="the card's id in the registered list")
    ap.add_argument("--condition", choices=CONDITIONS)
    ap.add_argument("--kind", choices=NULLS)
    ap.add_argument("--draws", type=int, help="setup: markets per strength fit (no default)")
    ap.add_argument("--iters", type=int, help="setup: halvings of each fit (no default)")
    ap.add_argument("--zero-draws", type=int, help="setup: markets of the strength-0 check (no default)")
    ap.add_argument(
        "--registered-setup",
        action="store_true",
        help="setup without --trial: yes, the card's one registered fit on its seed (never overwritten)",
    )
    ap.add_argument("--root", type=Path, default=DATA_ROOT)
    ap.add_argument("--check-only", action="store_true", help="the start checks only")
    ap.add_argument("--report", action="store_true", help="judge the card's rows (the whole registered design only)")
    ap.add_argument("--limit", type=int, default=None, help="stop after this many new rows (resume later)")
    ap.add_argument("--max-hours", type=float, default=None, help="stop starting new markets after this long")
    ap.add_argument("--trial", action="store_true", help="an unregistered run: state of its own, never judged")
    ap.add_argument("--seed", type=int, default=TRIAL_SEED, help="--trial only: the base seed (never a registered one)")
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
        ap.error("setup needs --draws, --iters and --zero-draws (no default)")
    try:  # the card list is held to the code, and the card's spec is what the list and the code give
        cards = load(REPO / CARDS)
        if found := problems(cards):
            raise SourceCardError("; ".join(found))
        spec = draft_spec(cards, a.card)
    except (SourceCardError, CardSpecError, OSError) as e:
        print(f"refused: {e}", flush=True)
        return EXIT_REFUSED
    if not a.trial:
        fixed = SPECS.get(a.card)
        if fixed is None or fixed != spec:  # a registered call runs the fixed spec, and it is the card's
            why = registration_problems(a.card) or [f"the fixed spec of card {a.card!r} is not the card list's"]
            print("refused: " + "; ".join(why), flush=True)
            return EXIT_REFUSED
    if a.report:
        return report(a.root, spec)
    if a.what == "setup" and not a.trial:
        if not a.registered_setup:  # a forgotten --trial must not fit on the registered seed
            print(
                "refused: setup without --trial is the card's registered fit (never overwritten): "
                "pass --registered-setup, or --trial for a trial",
                flush=True,
            )
            return EXIT_REFUSED
        if a.zero_draws != STRENGTH_ZERO_DRAWS:  # it could only end in a problem, after using up the one fit
            print(f"refused: the registered setup needs --zero-draws {STRENGTH_ZERO_DRAWS}", flush=True)
            return EXIT_REFUSED
        if bad := setup_problems(a.root, HARNESS_SETUP_SHA256):  # the setup is what SETUP_SHA256 later pins
            print("refused: " + "; ".join(bad), flush=True)
            return EXIT_REFUSED
    elif not a.trial:
        if bad := registered_call_problems(a.root, a.card):
            print("refused: " + "; ".join(bad), flush=True)
            return EXIT_REFUSED
    elif bad := setup_problems(a.root, HARNESS_SETUP_SHA256):
        print("refused: " + "; ".join(bad), flush=True)
        return EXIT_REFUSED
    if a.check_only:
        print("start checks passed" if not a.trial else "trial: no start checks", flush=True)
        return 0
    if a.what is None:
        ap.error("name setup, signal or null (or --check-only / --report)")
    limit_polars_threads(2, program=__file__)  # Polars is loaded by now: the variable alone would change nothing
    os.environ.setdefault("NUMBA_NUM_THREADS", "2")
    guard()
    sd = a.root / "run" / (trial_dir(spec.card) if a.trial else state_dir(spec.card))
    holdout = SMALL_HOLDOUT if a.small else HOLDOUT_DAYS
    setup = setup_path(a.root, spec.card, a.trial)
    seeds = seeds_of(spec)
    if a.what == "setup":
        if setup.exists():
            print(f"refused: {setup.name} exists; a setup is never overwritten", flush=True)
            return EXIT_REFUSED
        t0 = time.perf_counter()
        base_seed = a.seed if a.trial else seeds["signal"]
        fitted = fit_setup(
            load_inputs(a.root),
            spec,
            days=holdout,
            draws=a.draws,
            iters=a.iters,
            zero_draws=a.zero_draws,
            base_seed=base_seed,
        )
        found = setup_fit_problems(fitted)
        body = {"spec_digest": digest(spec), "trial": a.trial, "seed": base_seed, "card": spec.card, **fitted}
        body |= {"problems": found, "seconds": round(time.perf_counter() - t0, 1)}
        setup.parent.mkdir(parents=True, exist_ok=True)
        setup.write_bytes((json.dumps(body, sort_keys=True, indent=1) + "\n").encode("utf-8"))
        print(f"setup written: {setup.name}", flush=True)
        if found and not a.trial:  # the file stays as the record; no registered call reads it, and it is not refitted
            print("refused: the registered setup is outside its fit check: " + "; ".join(found), flush=True)
            return EXIT_REFUSED
        return 0
    limit = a.limit if a.limit is not None or not a.trial else TRIAL_LIMIT
    deadline = None if a.max_hours is None else time.time() + 3_600 * a.max_hours
    prov = provenance(REPO, REGISTRATION_DOC, digest(spec), trial=a.trial)
    strengths = read_strengths(setup, spec, holdout, trial=a.trial) if a.what == "signal" else {}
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
        base_seed=a.seed if a.trial else seeds["signal" if a.what == "signal" else name],
        state=sd / f"{a.what}-{name}.jsonl",
        prov=prov,
        limit=limit,
        deadline=deadline,
    )
    shutil.rmtree(h.work, ignore_errors=True)
    print(json.dumps({"written": n, "state": str(sd)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
