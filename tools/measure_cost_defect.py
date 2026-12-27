"""ADR-084 decision 1 ("의심 ≥ 8"; run rules: ADR-083 common block; powerplan P4b-3): the cost-underestimate defect
measurement. Batches of a defect arm (`paired_harness.ArmSpec.cost_defect` "under": the campaign's stages and S1 cost
with the harness table scaled down) on planted synthetic markets; the validator judges every stage-1 candidate with
the harness table and its prior floor. Design and judgment: `validator/defect_cost.py`.
fimpl (ADR-084 addendum 2026-12-27): when `defect_cost.SPEC`'s arm carries `funding_defect` "omit" the same tool runs
the funding-omission defect: markets that settle funding coupled to the planted tilt, a campaign that pays none, the
validator pays them; seed 92 (`funnel_power.DEFECT_FUNDING_SEED`), state `<root>/run/funding-defect/`.

    uv run python tools/measure_cost_defect.py --check-only
    uv run python tools/measure_cost_defect.py run
    uv run python tools/measure_cost_defect.py --report
    (trials: add --trial [--seed S] [--small] [--limit N]; never a registered seed 56..92, never judged)

NOT REGISTERED: `defect_cost.SPEC` is None (every call exits 3, trials too) and `REGISTRATION_SHA256` and
`HARNESS_SETUP_SHA256` (the harness v2.1 setup it reads) are None, so every non-trial call exits 3.

run: one market a batch, one JSON line per key (`defect|k`), on seed 91 (cost defect) or 92 (funding defect;
`defect_cost.seed_of_spec`; trials on 9). State: `<root>/run/cost-defect/defect.jsonl` or `run/funding-defect/` (trials:
`...-trial/`), one JSON line per key with
code_sha, the settings digest (`defect_cost.digest`), the seed, the registration sha256 and the trial flag. Before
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
from pathlib import Path

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.search.campaign import choice_count
from quant_research.search.campaign_runner import pooled_n
from quant_research.validator.defect_cost import (
    ARM_KEY,
    M_RHO_FLAG,
    REGISTRATION_DOC,
    SPEC,
    STATE_NAME,
    DefectSpec,
    DefectVerdict,
    defect_judgment,
    defect_key,
    digest,
    registration_problems,
    report_problems,
    seed_of_spec,
    state_dir_of,
)
from quant_research.validator.e2_effective_n import m_rho_bar, m_rho_candidate
from quant_research.validator.funnel_power import TRIAL_SEED, trial_seed_problem
from quant_research.validator.null_pipeline import Plant
from quant_research.validator.paired_harness import (
    EXIT_REFUSED,
    HOLDOUT_DAYS,
    MIN_FREE_MB,
    REGISTERED_SHAPES,
    SMALL_HOLDOUT,
    SMALL_SHAPES,
    Harness,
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

REPO = Path(__file__).resolve().parents[1]
DATA_ROOT = Path("C:/dev/qr-data")
# sha256 of the registration document and of the harness v2.1 setup it reads (start N, volumes). None = not
# registered yet: every non-trial call exits 3
REGISTRATION_SHA256: str | None = None
HARNESS_SETUP_SHA256: str | None = None
TRIAL_LIMIT = 20  # the trial: one run of 20 rows on seed 9 (its timing and reach), as E7's
JUDGED_ON = ("r0",)


def guard() -> None:
    problem = memory_problem(free_mb(), MIN_FREE_MB)
    if problem is not None:
        print(f"STOP: {problem}", flush=True)
        raise SystemExit(EXIT_REFUSED)


def registered_call_problems(root: Path, spec: DefectSpec | None) -> list[str]:
    """Why a non-trial call may not start: the spec, the document's start checks, the pinned harness setup."""
    out = registration_problems(spec)
    out += start_problems(REPO, REGISTRATION_DOC, REGISTRATION_SHA256 or "")
    if HARNESS_SETUP_SHA256 is None:
        out.append("HARNESS_SETUP_SHA256 is None: the harness setup file is not pinned yet")
    else:
        out += setup_problems(root, HARNESS_SETUP_SHA256)
    return out


def state_dir(root: Path, trial: bool, spec: DefectSpec) -> Path:
    """`run/cost-defect` or `run/funding-defect` by the spec's defect (`-trial` for a trial)."""
    return root / "run" / (state_dir_of(spec) + ("-trial" if trial else ""))


def note(dropped: int, state: Path) -> None:
    if dropped:
        print(f"note: dropped an unfinished last line of {state.name} ({dropped} bytes)", flush=True)


# ---- runs


def _batch(h: Harness, plants: tuple[Plant, ...], spec: DefectSpec, seed: int, *, run_id: str) -> dict[str, object]:
    """One batch's arm record on its planted market. Stage 1 "r0": judged at R0. Stage 1 "m_rho": the batch also
    records what E2's rule reads and is judged exactly when it is a stage-1 candidate at rho_bar (flag M_RHO_FLAG),
    as tools/measure_source5.py."""
    m = h.markets("none", 0.0, seed, plants=plants)
    read = run_arm(h, m, spec.family, spec.arm, seed + 3, run_id=run_id)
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
    rho = float(spec.rho_bar or 0.0)
    flag = m_rho_candidate({"cause": read.cause, "pooled_sr": s.get("pooled_sr"), "pooled_days": days} | facts, rho)
    flagged = replace(read, flags={**read.flags, M_RHO_FLAG: flag})
    out = arm_row(h, flagged, "none", 0.0, seed, judge_on=(M_RHO_FLAG,)) | facts | settings
    out["bar_m_rho"] = m_rho_bar(n, days, rho) if isinstance(days, int) else None
    return out


def defect_run(
    h: Harness,
    spec: DefectSpec,
    *,
    base_seed: int,
    state: Path,
    prov: Provenance,
    limit: int | None,
    deadline: float | None,
) -> int:
    have = {str(r.get("key")) for r in read_rows(state)}
    plants = (Plant(spec.shape, spec.strength),)
    written = 0
    for k in range(spec.batches):
        key = defect_key(k)
        if key in have:
            continue
        if (limit is not None and written >= limit) or (deadline is not None and time.time() > deadline):
            break
        guard()
        t0 = time.perf_counter()
        seed = seed_of(base_seed, "defect", k)
        arm = _batch(h, plants, spec, seed, run_id=f"cd-{k}")
        row: dict[str, object] = {"key": key, "kind": "defect", "k": k, "seed": seed, "family": spec.family}
        row |= {"plants": {spec.shape: spec.strength}, ARM_KEY: arm, **asdict(prov)}
        row |= {"seconds": round(time.perf_counter() - t0, 1), "peak_mb": round(peak_mb()), "free_mb": round(free_mb())}
        note(append_row(state, row), state)
        written += 1
        print(key, row["seconds"], "s", flush=True)
    return written


# ---- the report


def render(v: DefectVerdict, spec: DefectSpec) -> str:
    title = "Funding-omission defect" if spec.kind == "funding" else "Cost-underestimate defect"
    lines = [
        f"# {title} (ADR-084 decision 1)",
        "",
        f"batches {v.batches}, reached {v.reached}, caught {v.caught}, missed {v.missed}",
        "caught by (a batch counts in every bucket of its reasons): "
        + ", ".join(f"{b} {n}" for b, n in v.reasons.items()),
        "caught by one bucket alone: " + ", ".join(f"{b} {n}" for b, n in v.sole.items()),
        "",
        f"verdict: {v.verdict}",
        "",
    ]
    return "\n".join(lines)


def registration_row_problems(rows: Sequence[Mapping[str, object]]) -> list[str]:
    if REGISTRATION_SHA256 is None:
        return ["REGISTRATION_SHA256 is None: the measurement is not registered, nothing is judged"]
    if other := [str(r.get("key")) for r in rows if r.get("registration_sha256") != REGISTRATION_SHA256]:
        return [f"{len(other)} rows carry another registration_sha256 than the registered one, e.g. {other[0]}"]
    return []


def report(root: Path, spec: DefectSpec) -> int:
    rows = read_rows(state_dir(root, False, spec) / f"{STATE_NAME}.jsonl")
    d = digest(spec)
    if problems := registration_row_problems(rows) or report_problems(rows, spec, d):
        print("not judged: " + "; ".join(problems), flush=True)
        return EXIT_REFUSED
    text = render(defect_judgment(rows, spec, d), spec)
    (state_dir(root, False, spec) / "report.md").write_bytes(text.encode("utf-8"))
    print(text, flush=True)
    return 0


# ---- main


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", nargs="?", choices=("run",))
    ap.add_argument("--root", type=Path, default=DATA_ROOT)
    ap.add_argument("--check-only", action="store_true", help="the start checks only")
    ap.add_argument("--report", action="store_true", help="judge the rows (the whole registered design only)")
    ap.add_argument("--limit", type=int, default=None, help="stop after this many new rows (resume later)")
    ap.add_argument("--max-hours", type=float, default=None, help="stop starting new markets after this long")
    ap.add_argument("--trial", action="store_true", help="an unregistered run: state of its own, never judged")
    ap.add_argument("--seed", type=int, default=TRIAL_SEED, help="--trial only: the base seed (never 56..92)")
    ap.add_argument("--small", action="store_true", help="--trial only: short markets (tests)")
    a = ap.parse_args(argv)
    if not a.trial and (a.seed != TRIAL_SEED or a.small):
        ap.error("--seed and --small are for --trial")
    if a.trial and (problem := trial_seed_problem(a.seed, trial=True)):
        ap.error(problem)
    if a.trial and a.report:
        ap.error("a trial is never judged: --report reads the registered rows only")
    spec = SPEC
    if spec is None:
        print("refused: " + "; ".join(registration_problems(spec)), flush=True)
        if not a.trial:  # name everything a registered call still lacks
            print("refused: " + "; ".join(registered_call_problems(a.root, spec)[1:]), flush=True)
        return EXIT_REFUSED
    if a.report:
        return report(a.root, spec)
    if not a.trial and (problems := registered_call_problems(a.root, spec)):
        print("refused: " + "; ".join(problems), flush=True)
        return EXIT_REFUSED
    if a.check_only:
        print("start checks passed" if not a.trial else "trial: no start checks", flush=True)
        return 0
    if a.what is None:
        ap.error("name run (or --check-only / --report)")
    limit_polars_threads(2, program=__file__)  # Polars is loaded by now: the variable alone would change nothing
    os.environ.setdefault("NUMBA_NUM_THREADS", "2")
    guard()  # before the inputs are read: nothing starts on a machine that is already short
    sd = state_dir(a.root, a.trial, spec)
    limit = a.limit if a.limit is not None or not a.trial else TRIAL_LIMIT
    prov = provenance(REPO, REGISTRATION_DOC, digest(spec), trial=a.trial)
    deadline = None if a.max_hours is None else time.time() + 3_600 * a.max_hours
    small = a.small
    h = Harness(
        load_inputs(a.root),
        sd / "tmp" / STATE_NAME,
        shapes=SMALL_SHAPES if small else REGISTERED_SHAPES,
        holdout_days=SMALL_HOLDOUT if small else HOLDOUT_DAYS,
        ledger_tag=state_dir_of(spec),
        settle_funding=spec.kind == "funding",  # the funding defect's markets pay funding, coupled to the plant
        funding_coupling=spec.funding_coupling,
    )
    n = defect_run(
        h,
        spec,
        base_seed=a.seed if a.trial else seed_of_spec(spec),
        state=sd / f"{STATE_NAME}.jsonl",
        prov=prov,
        limit=limit,
        deadline=deadline,
    )
    shutil.rmtree(h.work, ignore_errors=True)
    print(json.dumps({"written": n, "state": str(sd)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
