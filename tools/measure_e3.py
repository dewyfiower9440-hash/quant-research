"""ADR-083 decision 3 (addendum 1) and ADR-084 decision 2: experiment E3, the cost-prior pairs with the keep-loss
record. Arm C = the funnel under the residual selection at the calibrated costs, arm P = the same at the prior
costs, paired on the same synthetic markets of harness v2.1 (`validator/paired_harness.py`). A decomposition, NOT an
adoption verdict: research keeps costing max(calibrated, prior) whatever it says (ADR-077).

    uv run python tools/measure_e3.py --check-only
    uv run python tools/measure_e3.py signal --alpha slow_reversion
    uv run python tools/measure_e3.py signal --alpha cross
    uv run python tools/measure_e3.py null
    uv run python tools/measure_e3.py --report
    (trials: add --trial [--seed S] [--limit N]; never a registered seed 56..90, never read as E3)

REGISTERED 2026-12-21 (ADR-083 addendum 7, `docs/measurements/2026-12-21-e3-registration.md`): `REGISTRATION_SHA256`
pins that document, `SETUP_SHA256` the harness v2.1 setup file, and the cost share's reference count 후보_v1 is 50
(`e3_decompose.CANDIDATES_V1`). A non-trial call starts only in the fixed work tree at the registration commit
(`/home/csh/dev/auto/code-e3`), always with `--root /home/csh/dev/qr-data` (the default below is the Windows path).

One signal pair = one synthetic market (shaped like w2 and w1, the alpha planted at z 4) on which both arms run one
campaign batch of the alpha's rule cell (`<family>@1d|top100|w2`; space v5, raw N, `selection_sr` residual,
`s3_random_rate` 0). A batch that is an R1 candidate (`funnel_power.rule_candidates`; an R0 candidate is one) is
judged by the validator (C4) on its own synthetic holdout at max(calibrated, prior), whatever the arm. A null batch
= the same on a `neutral` market without alpha (444 markets x the two rule families).

The keep record (signal pairs): while arm C's batch session is open its S2 trials are read, and every S2 point is
run again on the two confirmation splits, without costs and at arm C's costs, in a session of its own, so the arm's
trials and pooled N are what they are without the record (`paired_harness.run_arm` refuses anything else; a test
holds the decision fields to the same values with the record off). With the oracle's pnl on the same splits these
give t_O, t_G*, t_N(p*), t_S(raw) and t_S (`e3_decompose.keep_record`) and the place the oracle itself fell
(`funnel_power.oracle_stage`). Arm P records the t of its own pick at its own costs only.

State: `<root>/run/e3-cost-prior/{signal,null-neutral}.jsonl` (trials: `e3-cost-prior-trial`), one JSON line per key
with code_sha, settings digest (`e3_decompose.digest_e3`), seed, the registration sha256 and the trial flag. Before
every market: free memory >= 3,000 MB, otherwise exit 3 (call again: finished keys are skipped). `--report` reads
the rows only when the registered key set is whole (`e3_decompose.report_problems`)."""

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
from typing import cast

from quant_research.backtest.costs import CostModel
from quant_research.backtest.run import RunConfig
from quant_research.search.campaign_runner import stage_config
from quant_research.search.multiplicity import expected_max_sr
from quant_research.search.pipeline import point_from_json
from quant_research.strategy.space import build_point, space_of
from quant_research.validator.e3_decompose import (
    ALPHAS,
    ARMS,
    BAND_TEXT,
    CANDIDATES_V1,
    CELL_FAMILY,
    JUDGED_ON,
    MIN_FREE_MB,
    NULL_KIND,
    NULL_MARKETS,
    NULL_SEED,
    PAIRS_PER_ALPHA,
    REGISTRATION_DOC,
    SHARES,
    SIGNAL_SEED,
    STATE_DIR,
    TRIAL_SEED,
    E3Result,
    PointT,
    Z,
    decomposition,
    digest_e3,
    keep_record,
    null_key,
    pick,
    registration_problems,
    report_problems,
    signal_key,
    t_stat,
)
from quant_research.validator.funnel_power import oracle_stage, stages, trial_seed_problem
from quant_research.validator.paired_harness import (
    EXIT_REFUSED,
    HOLDOUT_DAYS,
    REGISTERED_SHAPES,
    SMALL_HOLDOUT,
    SMALL_SHAPES,
    ArmRead,
    ArmSpec,
    Harness,
    Markets,
    Provenance,
    RecordHook,
    Session,
    append_row,
    arm_row,
    campaign_config,
    free_mb,
    joined_confirmation,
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
# sha256 of E3's registration document and of the harness setup file it registers (start N, strengths, volumes: they
# decide the R0 bar and the planted signal and are in no settings digest). Empty = not registered yet: every
# non-trial call exits 3. Both are pinned by the registration commit, with `e3_decompose.CANDIDATES_V1`
REGISTRATION_SHA256 = "d181f70c1907fc390a10ab66f6b9c7369af0aee5caf6e097e373a21e3c1490d1"
SETUP_SHA256 = "70a0df42c08a617554c6feef3ed34552086e2c5086dfecd3acaf3bd0600833d4"
RECORD_KEEP = True  # tests only: False runs the pairs without the keep record (the decision fields must not move)
ARM_C = ArmSpec("c", "funnel", "residual", "calibrated")
ARM_P = ArmSpec("p", "funnel", "residual", "prior")
if {arm.name: arm.settings() for arm in (ARM_C, ARM_P)} != ARMS:  # the arms the settings digest names
    raise RuntimeError("the tool's arms are not the arms of e3_decompose.ARMS")
SHARE_NAMES: dict[str, str] = {
    "expression": "표현(+S1 거르기)",
    "cost": "비용",
    "s3_noise": "S3 잡음 선택",
    "residual_selection": "잔차 선택",
}


def registered_call_problems(root: Path) -> list[str]:
    """Why a non-trial call may not start: the document's start checks, the pinned setup file, the open constants."""
    out = start_problems(REPO, REGISTRATION_DOC, REGISTRATION_SHA256)
    if not SETUP_SHA256:
        out.append("SETUP_SHA256 is empty: the harness setup file is not pinned yet")
    else:
        out += setup_problems(root, SETUP_SHA256)
    return out + registration_problems(CANDIDATES_V1)


def guard() -> None:
    problem = memory_problem(free_mb(), MIN_FREE_MB)
    if problem is not None:
        print(f"STOP: {problem}", flush=True)
        raise SystemExit(EXIT_REFUSED)


# ---- the keep record (ADR-084 decision 2)


def _number(metrics: Mapping[str, object], key: str) -> float | None:
    v = metrics.get(key)
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(float(v)):
        return None
    return float(v)


def keep_hook(h: Harness, m: Markets, alpha: str, strength: float, seed: int) -> RecordHook:
    """Arm C's record: every S2 point of the batch on the joined confirmation, without costs and at the arm's costs,
    evaluated in a session of its own; the five t values and the oracle's own stage."""

    def hook(ses: Session, read: ArmRead) -> Mapping[str, object]:
        minimum = campaign_config(ARM_C, 0).min_exposure
        free = RunConfig(engine="event", seed=read.batch_seed, cost=CostModel(stress=0.0))
        net = stage_config("event", read.batch_seed, ARM_C.table(h))
        points: list[PointT] = []
        trials = ses.s2_trials(read.fold)
        with h.session() as side:
            for t in trials:
                raw_point = t.metrics.get("point")
                if t.status != "done" or not isinstance(raw_point, Mapping):
                    points.append(PointT(t.trial_id, False, None, None, None, None))
                    continue
                point = point_from_json(cast(Mapping[str, object], raw_point))
                spec = build_point(space_of(point.family), point)
                points.append(
                    PointT(
                        t.trial_id,
                        (_number(t.metrics, "gross_exposure") or 0.0) >= minimum,
                        _number(t.metrics, "sr_daily"),
                        _number(t.metrics, "sr_residual_daily"),
                        t_stat(joined_confirmation(side, m, spec, free, tag=f"g{t.trial_id}")),
                        t_stat(joined_confirmation(side, m, spec, net, tag=f"n{t.trial_id}")),
                    )
                )
        s3 = read.summary.get("s3_trial_id")
        chosen = pick(points, "residual")
        if s3 is not None:  # the record's pick must be the point the batch's S3 really ran
            ran = ses.tags_of(int(cast(int, s3))).get("s2_trial_id")
            if chosen is None or chosen.trial_id != ran:
                raise RuntimeError(f"{read.fold}: the keep record picks {chosen} but the S3 ran S2 trial {ran}")
        joined = h.oracle_confirmation(m)
        stage = oracle_stage(
            joined,
            h.oracle_holdout(alpha, strength, seed + 7),
            bar=expected_max_sr(h.pooled_n(), 1.0 / max(int(joined.shape[0]), 1)),
            rule=h.rule,
        )
        return {"keep": keep_record(joined, points, stage=stage)}

    return hook


def pick_hook(h: Harness, m: Markets) -> RecordHook:
    """Arm P's record: the t of its own pick on the joined confirmation at its own (prior) costs."""

    def hook(_ses: Session, read: ArmRead) -> Mapping[str, object]:
        if read.spec is None:
            return {"t_s": None}
        with h.session() as side:
            pnl = joined_confirmation(
                side, m, read.spec, stage_config("event", read.batch_seed, ARM_P.table(h)), tag="p"
            )
        return {"t_s": t_stat(pnl)}

    return hook


def arm_part(h: Harness, read: ArmRead, alpha: str, strength: float, seed: int) -> dict[str, object]:
    """The arm's part of a row: the shared decision fields and verdict, the raw readings the residual selection
    keeps beside its own, the funnel stages, and what the arm's record hook returned."""
    out = arm_row(h, read, alpha, strength, seed, judge_on=JUDGED_ON)
    out["cause_raw"] = read.summary.get("cause_raw")
    out["pooled_sr_raw"] = read.summary.get("pooled_sr_raw")
    verdict = out.get("verdict")
    validated = bool(cast(Mapping[str, object], verdict)["passed"]) if isinstance(verdict, Mapping) else None
    out["stages"] = stages(read.summary, read.cause, validated=validated)
    return out | read.recorded


# ---- runs


def signal_run(
    h: Harness, alpha: str, *, base_seed: int, state: Path, prov: Provenance, limit: int | None, deadline: float | None
) -> int:
    family = CELL_FAMILY[alpha]
    strength = h.strengths[f"{alpha}:{Z}"]
    have = {str(r.get("key")) for r in read_rows(state)}
    written = 0
    for k in range(PAIRS_PER_ALPHA):
        if signal_key(alpha, k) in have:
            continue
        if (limit is not None and written >= limit) or (deadline is not None and time.time() > deadline):
            break
        guard()
        t0 = time.perf_counter()
        seed = seed_of(base_seed, "signal", alpha, k)
        m = h.markets(alpha, strength, seed)
        c = run_arm(
            h,
            m,
            family,
            ARM_C,
            seed + 3,
            keep_hook(h, m, alpha, strength, seed) if RECORD_KEEP else None,
            run_id=f"c-{alpha}-{k}",
        )
        p = run_arm(h, m, family, ARM_P, seed + 3, pick_hook(h, m) if RECORD_KEEP else None, run_id=f"p-{alpha}-{k}")
        row: dict[str, object] = {
            "key": signal_key(alpha, k),
            "kind": "signal",
            "alpha": alpha,
            "k": k,
            "seed": seed,
            "c": arm_part(h, c, alpha, strength, seed),
            "p": arm_part(h, p, alpha, strength, seed),
            **asdict(prov),
            "seconds": round(time.perf_counter() - t0, 1),
            "peak_mb": round(peak_mb()),
            "free_mb": round(free_mb()),
        }
        note(append_row(state, row), state)
        written += 1
        print(row["key"], row["seconds"], "s", "C", c.cause, "P", p.cause, flush=True)
    return written


def null_run(
    h: Harness, *, base_seed: int, state: Path, prov: Provenance, limit: int | None, deadline: float | None
) -> int:
    have = {str(r.get("key")) for r in read_rows(state)}
    written = 0
    for k in range(NULL_MARKETS):
        keys = {f: null_key(f, k) for f in CELL_FAMILY.values()}
        if all(key in have for key in keys.values()):
            continue
        if (limit is not None and written >= limit) or (deadline is not None and time.time() > deadline):
            break
        guard()
        seed = seed_of(base_seed, "null", NULL_KIND, k)
        m = h.markets("none", 0.0, seed)
        for family, key in keys.items():
            if key in have:
                continue
            t0 = time.perf_counter()
            c = run_arm(h, m, family, ARM_C, seed + 3, run_id=f"nc-{family}-{k}")
            p = run_arm(h, m, family, ARM_P, seed + 3, run_id=f"np-{family}-{k}")
            row: dict[str, object] = {
                "key": key,
                "kind": f"null_{NULL_KIND}",
                "family": family,
                "k": k,
                "seed": seed,
                "c": arm_part(h, c, "none", 0.0, seed),
                "p": arm_part(h, p, "none", 0.0, seed),
                **asdict(prov),
                "seconds": round(time.perf_counter() - t0, 1),
                "peak_mb": round(peak_mb()),
                "free_mb": round(free_mb()),
            }
            note(append_row(state, row), state)
            written += 1
            print(key, row["seconds"], "s", "C", c.cause, "P", p.cause, flush=True)
    return written


def note(dropped: int, state: Path) -> None:
    if dropped:
        print(f"note: dropped an unfinished last line of {state.name} ({dropped} bytes)", flush=True)


# ---- report


def _share(value: float | None, interval: tuple[float, float] | None) -> str:
    if value is None:
        return "정의되지 않음"
    return f"{value:.4f}" + ("" if interval is None else f" [{interval[0]:.4f}, {interval[1]:.4f}]")


def render(r: E3Result, reference: Fraction | None) -> str:
    """The decomposition as text (a report, not a verdict)."""
    cost, keep, null = r.cost, r.keep, r.null
    lines = [
        "# E3 (비용 사전값 짝 + keep 분해) 보고 (ADR-083 결정 3·보강 1, ADR-084 결정 2; 등록 문서 "
        + REGISTRATION_DOC
        + ")",
        "",
        "- 이 보고는 원인 분해다. 채택 판정이 아니다. 결과와 무관하게 연구 비용은 max(보정, 사전)을 유지한다(ADR-077).",
        f"- R0 후보 팔 C {r.candidates['c']} / 팔 P {r.candidates['p']} ({r.pairs}짝), 후보_v1 "
        + ("미정" if reference is None else str(reference)),
        "- 비용 몫: " + ("" if cost.value is None else f"S = {cost.value:.4f}, ") + BAND_TEXT[cost.band],
        f"- C4 통과 팔 C {r.passes['c']} / 팔 P {r.passes['p']}",
        f"- keep 분해(팔 C): 배치 {keep.batches} (제외 {keep.excluded}: 다섯 t 중 하나가 없음), "
        f"합 t_O {keep.t_o:.2f}, 합 t_S {keep.t_s:.2f}, 손실 L {keep.loss:.2f}",
    ]
    for name in SHARES:
        s = keep.shares[name]
        lines.append(
            f"  - {SHARE_NAMES[name]} {_share(s.of_oracle, s.interval)} (합 {s.total:+.2f}; "
            f"L의 {_share(s.of_loss, s.loss_interval)})"
        )
    lines.append(
        "  - 몫 = 부분의 합 / 합 t_O (네 몫의 합 = 1 - 합 t_S / 합 t_O), 괄호는 같은 부분 / L; "
        "구간은 배치 블록 부트스트랩 95 %, 음수 몫은 그대로다"
    )
    lines.append(f"- 팔 P 대조: t_S가 있는 짝 {r.t_s_p[0]}, 합 t_S {r.t_s_p[1]:.2f} (자기 비용 기준)")
    lines.append(
        "- 오라클 단계: "
        + ", ".join(
            f"{stage} {row.batches} (R0 후보 C {row.candidates_c} / 통과 C {row.passes_c} / 후보 P {row.candidates_p})"
            for stage, row in r.oracle.items()
        )
    )
    lines.append(
        f"- 귀무 neutral: 배치 {null.batches}, R0 거짓 후보 팔 C {null.candidates_c} / 팔 P {null.candidates_p} "
        f"(증가 {null.increase:+d}), R1 팔 C {null.r1_c} / 팔 P {null.r1_p}, 통과 팔 C {null.passes_c} / "
        f"팔 P {null.passes_p}"
    )
    for arm, label in (("c", "팔 C"), ("p", "팔 P")):
        lines.append(f"- 단계 생존 {label}: " + ", ".join(f"{name} {n}" for name, n in r.survival[arm].items()))
    return "\n".join(lines) + "\n"


# ---- main


def state_dir(root: Path, trial: bool) -> Path:
    return root / "run" / (STATE_DIR + ("-trial" if trial else ""))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", nargs="?", choices=("signal", "null"))
    ap.add_argument("--alpha", choices=ALPHAS)
    ap.add_argument("--root", type=Path, default=DATA_ROOT)
    ap.add_argument("--check-only", action="store_true", help="the start checks only")
    ap.add_argument("--report", action="store_true", help="read the rows (the whole registered design only)")
    ap.add_argument("--limit", type=int, default=None, help="stop after this many new rows (resume later)")
    ap.add_argument("--max-hours", type=float, default=None, help="stop starting new markets after this long")
    ap.add_argument("--trial", action="store_true", help="an unregistered run: state of its own, never read as E3")
    ap.add_argument("--seed", type=int, default=TRIAL_SEED, help="--trial only: the base seed (never 56..90)")
    ap.add_argument("--small", action="store_true", help="--trial only: short markets (tests)")
    a = ap.parse_args(argv)
    if not a.trial and (a.seed != TRIAL_SEED or a.small):
        ap.error("--seed and --small are for --trial")
    if a.trial and (problem := trial_seed_problem(a.seed, trial=True)):
        ap.error(problem)
    if a.what == "signal" and a.alpha is None:
        ap.error("signal needs --alpha")
    digest = digest_e3(CANDIDATES_V1)
    if a.report:
        sd = state_dir(a.root, False)
        rows = [r for name in ("signal", f"null-{NULL_KIND}") for r in read_rows(sd / f"{name}.jsonl")]
        if problems := report_problems(rows, digest):
            print("not read: " + "; ".join(problems), flush=True)
            return EXIT_REFUSED
        text = render(decomposition(rows, settings_digest=digest, candidates_v1=CANDIDATES_V1), CANDIDATES_V1)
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
    os.environ.setdefault("POLARS_MAX_THREADS", "2")
    os.environ.setdefault("NUMBA_NUM_THREADS", "2")
    prov = provenance(REPO, REGISTRATION_DOC, digest, trial=a.trial)
    sd = state_dir(a.root, a.trial)
    deadline = None if a.max_hours is None else time.time() + 3_600 * a.max_hours
    guard()  # before the inputs are read: nothing starts on a machine that is already short
    inputs = load_inputs(a.root)
    shapes, holdout = (SMALL_SHAPES, SMALL_HOLDOUT) if a.small else (REGISTERED_SHAPES, HOLDOUT_DAYS)
    if a.what == "signal":
        h = Harness(inputs, sd / "tmp" / f"signal-{a.alpha}", shapes=shapes, holdout_days=holdout, ledger_tag="e3")
        n = signal_run(
            h,
            a.alpha,
            base_seed=a.seed if a.trial else SIGNAL_SEED,
            state=sd / "signal.jsonl",
            prov=prov,
            limit=a.limit,
            deadline=deadline,
        )
    else:
        h = Harness(
            inputs,
            sd / "tmp" / f"null-{NULL_KIND}",
            null=NULL_KIND,
            shapes=shapes,
            holdout_days=holdout,
            ledger_tag="e3",
        )
        n = null_run(
            h,
            base_seed=a.seed if a.trial else NULL_SEED,
            state=sd / f"null-{NULL_KIND}.jsonl",
            prov=prov,
            limit=a.limit,
            deadline=deadline,
        )
    shutil.rmtree(h.work, ignore_errors=True)
    print(json.dumps({"written": n, "state": str(sd)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
