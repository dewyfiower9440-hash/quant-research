"""ADR-083 decision 4 (addendum 1), ADR-085 C2: experiment E2, the effective-N bar M-rho. One arm (the rule in force:
the funnel under the residual selection at the calibrated costs) on the synthetic markets of harness v2.1
(`validator/paired_harness.py`); every batch is read at the current R0 bar and at the M-rho bar
`expected_max_sr(N, 1 / pooled_days, rho=rho_bar)` (`validator/e2_effective_n.py`).

    uv run python tools/measure_e2.py --check-only
    uv run python tools/measure_e2.py signal --alpha slow_reversion
    uv run python tools/measure_e2.py signal --alpha cross
    uv run python tools/measure_e2.py null --kind neutral
    uv run python tools/measure_e2.py null --kind bootstrap
    uv run python tools/measure_e2.py --report
    (trials: add --trial --rho-bar R [--seed S] [--limit N]; never a registered seed 56..90, never judged)

REGISTERED 2026-12-22 (ADR-083 addendum 9, `docs/measurements/2026-12-22-e2-registration.md`): rho-bar
0.09191609165990049 (`e2_effective_n.RHO_BAR`, once from `tools/compute_rho_bar.py` on c1 / c2), the document and the
harness setup file pinned below. A registered call runs only in the fixed work tree `/home/csh/dev/auto/code-e2` at
the registration commit, as csh, with `--root /home/csh/dev/qr-data`; stdout goes to a file nobody reads before
`--report`. A trial names its own `--rho-bar`.

One signal batch = one synthetic market (shaped like w2 and w1, the alpha planted at z 4) on which the arm runs one
campaign batch of the alpha's rule cell (`<family>@1d|top100|w2`; space v5, raw N, `selection_sr` residual,
`s3_random_rate` 0). The runner judges R0; the row keeps what the M-rho rule reads (cause, cross SR, the cell-best
flag, pooled SR, pooled days, the pooled N) and its flags at rho-bar. The validator (C4, the batch's own synthetic
holdout, max(calibrated, prior)) judges a batch whose R1 flag is set or whose pooled SR is over the M-rho bar at
min(rho-bar + 0.1, 0.95): every batch over the lower bar, and every batch the sensitivity report (rho-bar +- 0.1)
needs. A null batch = the same on a market without alpha (444 markets x the two rule families, per null kind).

State: `<root>/run/e2-effective-n/{signal,null-neutral,null-bootstrap}.jsonl` (trials: `e2-effective-n-trial`), one
JSON line per key with code_sha, settings digest (`e2_effective_n.digest_e2`, rho-bar in it), seed, the registration
sha256 and the trial flag. Before every market: free memory >= 3,000 MB, otherwise exit 3 (call again: finished
keys are skipped). `--report` judges the rows only when the registered key set is whole and every candidate has its
verdict (`e2_effective_n.report_problems`). While a run goes, stdout names keys and seconds only."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.validator.e2_effective_n import (
    ALPHAS,
    ARM_KEY,
    CELL_FAMILY,
    JUDGED_ON,
    MCNEMAR_ALPHA,
    MIN_FREE_MB,
    MIN_GAIN,
    NULL_MARKETS,
    NULL_MAX_CANDIDATES,
    NULL_MAX_PASS,
    NULL_SEED,
    NULLS,
    PAIRS_PER_ALPHA,
    REGISTRATION_DOC,
    RHO_BAR,
    SIGNAL_SEED,
    STATE_DIR,
    TRIAL_SEED,
    Judgment,
    RhoResult,
    Z,
    arm_flags,
    cover_rho,
    digest_e2,
    judgment,
    m_rho_bar,
    null_key,
    registration_problems,
    report_problems,
    rho_problem,
    signal_key,
)
from quant_research.validator.funnel_power import trial_seed_problem
from quant_research.validator.paired_harness import (
    EXIT_REFUSED,
    HOLDOUT_DAYS,
    REGISTERED_SHAPES,
    SMALL_HOLDOUT,
    SMALL_SHAPES,
    ArmRead,
    ArmSpec,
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
# sha256 of E2's registration document and of the harness setup file it registers (start N, strengths, volumes: they
# decide the bars and the planted signal and are in no settings digest). Empty would mean "not registered": every
# non-trial call exits 3. Both were pinned by the registration commit, with `e2_effective_n.RHO_BAR`
REGISTRATION_SHA256 = "53acc60f92cc79d393f3a6ddd7aeab54fed2efb23ed22aa881b52c44c51080ea"
SETUP_SHA256 = "70a0df42c08a617554c6feef3ed34552086e2c5086dfecd3acaf3bd0600833d4"
ARM = ArmSpec("e2", "funnel", "residual", "calibrated")
STATE_FILES: tuple[str, ...] = ("signal", *(f"null-{kind}" for kind in NULLS))


def registered_call_problems(root: Path) -> list[str]:
    """Why a non-trial call may not start: the document's start checks, the pinned setup file, the open rho-bar."""
    out = start_problems(REPO, REGISTRATION_DOC, REGISTRATION_SHA256)
    if not SETUP_SHA256:
        out.append("SETUP_SHA256 is empty: the harness setup file is not pinned yet")
    else:
        out += setup_problems(root, SETUP_SHA256)
    return out + registration_problems(RHO_BAR)


def guard() -> None:
    problem = memory_problem(free_mb(), MIN_FREE_MB)
    if problem is not None:
        print(f"STOP: {problem}", flush=True)
        raise SystemExit(EXIT_REFUSED)


def arm_record(h: Harness, read: ArmRead, alpha: str, strength: float, seed: int, rho: float) -> dict[str, object]:
    """The arm's part of a row: the shared decision fields, what the M-rho rule reads and its flags at `rho`, and
    the validator's verdict when the R1 flag or the coverage flag is set."""
    s = read.summary
    n = h.pooled_n()
    days, r0_bar = s.get("pooled_days"), s.get("pooled_threshold")
    if isinstance(days, int) and isinstance(r0_bar, float):
        mine = m_rho_bar(n, days, 0.0)
        if not math.isclose(mine, r0_bar, rel_tol=1e-12):  # the M-rho bar must shrink the bar the runner judged at
            raise RuntimeError(f"{read.fold}: the runner's R0 bar {r0_bar!r} is not the bar of N {n}, {days} days")
    facts: dict[str, object] = {
        "cross_sr": s.get("cross_sr"),
        "not_cell_best": s.get("not_cell_best") is True,
        "pooled_n": n,
    }
    flags = arm_flags({"cause": read.cause, "pooled_sr": s.get("pooled_sr"), "pooled_days": days} | facts, rho)
    out = arm_row(h, replace(read, flags={**read.flags, **flags}), alpha, strength, seed, judge_on=JUDGED_ON)
    out |= facts
    out["bar_m_rho"] = m_rho_bar(n, days, rho) if isinstance(days, int) else None
    out["bar_cover"] = m_rho_bar(n, days, cover_rho(rho)) if isinstance(days, int) else None
    out["cause_raw"] = s.get("cause_raw")
    out["pooled_sr_raw"] = s.get("pooled_sr_raw")
    return out


# ---- runs


def _row(
    key: str, fields: dict[str, object], arm: dict[str, object], rho: float, prov: Provenance, t0: float
) -> dict[str, object]:
    return {
        "key": key,
        **fields,
        ARM_KEY: arm,
        "rho_bar": rho,
        **asdict(prov),
        "seconds": round(time.perf_counter() - t0, 1),
        "peak_mb": round(peak_mb()),
        "free_mb": round(free_mb()),
    }


def signal_run(
    h: Harness,
    alpha: str,
    *,
    rho: float,
    base_seed: int,
    state: Path,
    prov: Provenance,
    limit: int | None,
    deadline: float | None,
) -> int:
    family = CELL_FAMILY[alpha]
    strength = h.strengths[f"{alpha}:{Z}"]
    have = {str(r.get("key")) for r in read_rows(state)}
    written = 0
    for k in range(PAIRS_PER_ALPHA):
        key = signal_key(alpha, k)
        if key in have:
            continue
        if (limit is not None and written >= limit) or (deadline is not None and time.time() > deadline):
            break
        guard()
        t0 = time.perf_counter()
        seed = seed_of(base_seed, "signal", alpha, k)
        m = h.markets(alpha, strength, seed)
        read = run_arm(h, m, family, ARM, seed + 3, run_id=f"e2-{alpha}-{k}")
        fields: dict[str, object] = {"kind": "signal", "alpha": alpha, "k": k, "seed": seed}
        row = _row(key, fields, arm_record(h, read, alpha, strength, seed, rho), rho, prov, t0)
        note(append_row(state, row), state)
        written += 1
        print(key, row["seconds"], "s", flush=True)
    return written


def null_run(
    h: Harness,
    kind: str,
    *,
    rho: float,
    base_seed: int,
    state: Path,
    prov: Provenance,
    limit: int | None,
    deadline: float | None,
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
            read = run_arm(h, m, family, ARM, seed + 3, run_id=f"e2n-{family}-{k}")
            fields: dict[str, object] = {"kind": f"null_{kind}", "family": family, "k": k, "seed": seed}
            row = _row(key, fields, arm_record(h, read, "none", 0.0, seed, rho), rho, prov, t0)
            note(append_row(state, row), state)
            written += 1
            print(key, row["seconds"], "s", flush=True)
    return written


def note(dropped: int, state: Path) -> None:
    if dropped:
        print(f"note: dropped an unfinished last line of {state.name} ({dropped} bytes)", flush=True)


# ---- report


def _met(ok: bool) -> str:
    return "충족" if ok else "불충족"


def _reading(r: RhoResult) -> list[str]:
    lines = [
        f"  - M-rho 문턱 = R0 문턱 x {r.factor:.4f}" + ("" if r.bar is None else f" = {r.bar:.6f} (일 SR)"),
        f"  - 신호 {r.pairs}배치: 1단 후보 현행 {r.candidates_current} / M-rho {r.candidates_m_rho}, C4 통과 현행 "
        f"{r.pass_current} / M-rho {r.pass_m_rho} (M-rho만 {r.gained}, 현행만 {r.lost})",
        f"  - 통과율 이득 {r.gain:+.4f} (기준 >= {float(MIN_GAIN):.2f}), 정확 McNemar 단측 p (M-rho가 많음) "
        f"{r.p_gain:.4g}, (현행이 많음) {r.p_loss:.4g} (기준 <= {MCNEMAR_ALPHA})",
    ]
    for kind, n in r.nulls.items():
        lines.append(
            f"  - 귀무 {kind}: 배치 {n.batches}, 거짓 후보 현행 {n.current} / M-rho {n.m_rho} (Wilson 상한 "
            f"{n.wilson_upper:.4f}; (a) <= {NULL_MAX_CANDIDATES}, (c) <= {n.limit_c}), 통과 현행 "
            f"{n.passes_current} / M-rho {n.passes_m_rho} ((a) <= {NULL_MAX_PASS}), R1 {n.r1}: "
            f"(a) {_met(n.gate_a)}, (c) {_met(n.gate_c)}"
        )
    lines.append(f"  - 관문 (a) {_met(r.gate_a)}, (b) {_met(r.gate_b)}, (c) {_met(r.gate_c)}")
    return lines


def render(j: Judgment) -> str:
    """The judgment as text: rho-bar's reading decides, the two sensitivity readings are beside it."""
    lines = [
        "# E2 (유효 N 문턱 M-rho) 측정 판정 (ADR-083 결정 4·보강 1; 등록 문서 " + REGISTRATION_DOC + ")",
        "",
        f"- 판정: **{j.verdict}** (rho-bar = {j.rho_bar:g} 하나로만 판정한다)",
        f"- rho-bar = {j.rho_bar:g}",
        *_reading(j.main),
    ]
    for r in j.sensitivity:
        lines.append(f"- 민감도(보고용, 판정 아님) rho ={r.rho:g}: 이 값이었다면 {r.verdict}")
        lines += _reading(r)
    lines.append(
        "- 귀무 관문의 검정력은 낮다(진짜 율 0.0045에서 통과 확률 0.43, ADR-075). "
        "미채택이면 raw N을 유지하고 'R0가 쓸데없이 엄격하지 않다'는 근거로 기록한다."
    )
    return "\n".join(lines) + "\n"


# ---- main


def state_dir(root: Path, trial: bool) -> Path:
    return root / "run" / (STATE_DIR + ("-trial" if trial else ""))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", nargs="?", choices=("signal", "null"))
    ap.add_argument("--alpha", choices=ALPHAS)
    ap.add_argument("--kind", choices=NULLS)
    ap.add_argument("--root", type=Path, default=DATA_ROOT)
    ap.add_argument("--check-only", action="store_true", help="the start checks only")
    ap.add_argument("--report", action="store_true", help="judge the rows (the whole registered design only)")
    ap.add_argument("--limit", type=int, default=None, help="stop after this many new rows (resume later)")
    ap.add_argument("--max-hours", type=float, default=None, help="stop starting new markets after this long")
    ap.add_argument("--trial", action="store_true", help="an unregistered run: state of its own, never judged")
    ap.add_argument("--seed", type=int, default=TRIAL_SEED, help="--trial only: the base seed (never 56..90)")
    ap.add_argument("--small", action="store_true", help="--trial only: short markets (tests)")
    ap.add_argument("--rho-bar", type=float, default=None, help="--trial only: the trial's rho-bar, in [0, 0.95]")
    a = ap.parse_args(argv)
    if not a.trial and (a.seed != TRIAL_SEED or a.small or a.rho_bar is not None):
        ap.error("--seed, --small and --rho-bar are for --trial (a registered run reads the registered rho-bar)")
    if a.trial and (problem := trial_seed_problem(a.seed, trial=True)):
        ap.error(problem)
    if a.trial and a.report:
        ap.error("a trial is never judged: --report reads the registered rows only")
    if a.trial and a.rho_bar is not None and (problem := rho_problem(a.rho_bar)):
        ap.error(problem)
    if a.what == "signal" and a.alpha is None:
        ap.error("signal needs --alpha")
    if a.what == "null" and a.kind is None:
        ap.error("null needs --kind")
    if a.report:
        sd = state_dir(a.root, False)
        rows = [r for name in STATE_FILES for r in read_rows(sd / f"{name}.jsonl")]
        digest = digest_e2(RHO_BAR)
        if problems := report_problems(rows, digest, RHO_BAR):
            print("not judged: " + "; ".join(problems), flush=True)
            return EXIT_REFUSED
        text = render(judgment(rows, rho_bar=RHO_BAR, settings_digest=digest))
        (sd / "report.md").write_bytes(text.encode("utf-8"))
        print(text, flush=True)
        return 0
    if not a.trial and (problems := registered_call_problems(a.root)):
        print("refused: " + "; ".join(problems), flush=True)
        return EXIT_REFUSED
    if a.check_only:
        print("start checks passed" if not a.trial else "trial: no start checks", flush=True)
        return 0
    if a.what is None:
        ap.error("name signal or null (or --check-only / --report)")
    rho = a.rho_bar if a.trial else RHO_BAR
    if rho is None:
        ap.error("a trial names its --rho-bar (the registered one is not a trial's)")
    limit_polars_threads(2, program=__file__)  # Polars is loaded by now: the variable alone would change nothing
    os.environ.setdefault("NUMBA_NUM_THREADS", "2")
    prov = provenance(REPO, REGISTRATION_DOC, digest_e2(rho), trial=a.trial)
    sd = state_dir(a.root, a.trial)
    deadline = None if a.max_hours is None else time.time() + 3_600 * a.max_hours
    guard()  # before the inputs are read: nothing starts on a machine that is already short
    inputs = load_inputs(a.root)
    shapes, holdout = (SMALL_SHAPES, SMALL_HOLDOUT) if a.small else (REGISTERED_SHAPES, HOLDOUT_DAYS)
    if a.what == "signal":
        h = Harness(inputs, sd / "tmp" / f"signal-{a.alpha}", shapes=shapes, holdout_days=holdout, ledger_tag="e2")
        n = signal_run(
            h,
            a.alpha,
            rho=rho,
            base_seed=a.seed if a.trial else SIGNAL_SEED,
            state=sd / "signal.jsonl",
            prov=prov,
            limit=a.limit,
            deadline=deadline,
        )
    else:
        h = Harness(
            inputs, sd / "tmp" / f"null-{a.kind}", null=a.kind, shapes=shapes, holdout_days=holdout, ledger_tag="e2"
        )
        n = null_run(
            h,
            a.kind,
            rho=rho,
            base_seed=a.seed if a.trial else NULL_SEED[a.kind],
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
