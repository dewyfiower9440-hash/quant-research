"""ADR-085 decision 3 (seeds: decision 4; run rules: ADR-083 common block): experiment E7, the realistic-size
signal harness. Several weak signals planted in one synthetic market, every arm of the spec on the same markets,
the per-arm null gates, the gain over the baseline, C1's leakage-defect arm, the combined gate and the finding floor
(`validator/e7_realistic.py`; the markets and arms of `validator/paired_harness.py`).

    uv run python tools/measure_e7.py --check-only
    uv run python tools/measure_e7.py setup --draws N --iters N --zero-draws N
    uv run python tools/measure_e7.py signal --condition <weak-c0 | weak-c0.5 | z4>
    uv run python tools/measure_e7.py null --kind <neutral | bootstrap>
    uv run python tools/measure_e7.py --report
    uv run python tools/measure_e7.py combined --round N --arms a2,a3,c1
    (trials: add --trial [--seed S] [--small] [--limit N]; never a registered seed 56..90, never judged)

REGISTERED (task e7reg, 2026-12-24, `docs/measurements/2026-12-24-e7-registration.md`): `REGISTRATION_SHA256` (that
document), `SETUP_SHA256` (E7's own setup file, fitted once on the spec's seeds) and `HARNESS_SETUP_SHA256` (the
harness v2.1 setup it reads) are set. A non-trial call runs only in the fixed work tree at the registration commit
(`/home/csh/dev/auto/code-e7`), as csh, with `--root /home/csh/dev/qr-data`.

setup: fits the plant strengths (`null_pipeline.calibrate_plant` alone, then per weak condition the spec's `fit`:
`calibrate_plants_each`, every plant to its own target, or `calibrate_plants_scale`), and records `plant_zero` and
`planted_check`. The file carries `problems` (`e7_realistic.setup_fit_problems`: a plant outside the spec's
tolerances); with any, the setup exits 3 and no run reads the file. A fit that cannot be made writes nothing and
exits 3. The file is E7's OWN setup file `run/e7-realistic.setup.json`
(trials: `run/e7-realistic-trial/setup.json`); it never overwrites one and never writes the harness setup
`run/funnel-power-m4v21.setup.json`, which every call only reads. A registered setup needs the spec and the pinned
harness setup (its result is what SETUP_SHA256 pins).

signal / null: one market at a time (`e7_realistic.FAMILY_RULE`), every arm of the spec on it, one JSON line per
key. combined --round n: the configuration the rule gives (`e7_realistic.expected_round`; any other is refused),
on seed E7_COMBINED_SEEDS[n - 1]: the z4 condition (with the same-bar oracle), then the two nulls.

State: `<root>/run/e7-realistic/{signal-<condition>,null-<kind>}.jsonl` and `<root>/run/e7-combined-<n>/{z4,
null-neutral,null-bootstrap}.jsonl` (trials: `...-trial`), one JSON line per key with code_sha, the settings digest
(`e7_realistic.digest`), the seed, the registration sha256 and the trial flag. Before every market: free memory >=
3,000 MB, otherwise exit 3 (call again: finished keys are skipped). `--limit` counts rows (a trial without one stops
after 20). `--report` judges only the whole registered key set, and only rows written under REGISTRATION_SHA256
(refused while it is empty). A z4 row of a combined round keeps its oracle's days, N and bar (`z4_oracle`: the bar of
the configuration's arm, C1's evaluation span and E2's rho_bar included); under stage1 "m_rho" a combined batch is
judged when it is an M-rho candidate. While a run goes, stdout names keys and seconds only (information blackout; a
trial prints no rate or cause)."""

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
from typing import Any, cast

import numpy as np

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.search.campaign import choice_count
from quant_research.search.campaign_runner import CrossSpan, pooled_n
from quant_research.validator.e2_effective_n import m_rho_bar, m_rho_candidate
from quant_research.validator.e7_realistic import (
    ARM_KEY,
    DEFECT,
    JUDGED_ON,
    M_RHO_FLAG,
    MIN_FREE_MB,
    NULL_BATCHES,
    NULLS,
    REGISTRATION_DOC,
    SETUP_NAME,
    SPEC,
    STATE_DIR,
    Z4,
    Combined,
    E7Spec,
    E7Verdict,
    Z,
    combined_arm,
    combined_dir,
    combined_families,
    combined_key,
    combined_report_problems,
    digest,
    expected_round,
    family_of_batch,
    judgment,
    null_key,
    null_market,
    oracle_rho,
    registration_problems,
    report_problems,
    setup_fit_problems,
    signal_key,
    z4_alpha,
    z4_family,
)
from quant_research.validator.funnel_power import (
    E7_COMBINED_SEEDS,
    TRIAL_SEED,
    oracle_stage,
    oracle_tail,
    trial_seed_problem,
)
from quant_research.validator.null_pipeline import (
    DAY_NS,
    Plant,
    PlantFitError,
    PlantShape,
    SyntheticSpec,
    calibrate_plant,
    calibrate_plants_each,
    calibrate_plants_scale,
    hourly_closes,
    parse_alpha,
    plant_zero,
    planted_check,
)
from quant_research.validator.paired_harness import (
    BLOCK_DAYS,
    EXIT_REFUSED,
    F64,
    HOLDOUT_DAYS,
    OWN_WINDOW,
    REGISTERED_SHAPES,
    SMALL_HOLDOUT,
    SMALL_SHAPES,
    ArmSpec,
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

REPO = Path(__file__).resolve().parents[1]
DATA_ROOT = Path("C:/dev/qr-data")
# sha256 of E7's registration document, of E7's own setup file (the fitted plant strengths) and of the harness v2.1
# setup it reads (start N, z4 strengths, volumes). Registered 2026-12-24 (task e7reg); empty = a non-trial call exits 3
REGISTRATION_SHA256 = "516c3a28fd1941d39158121d38ae17a5867d8695b4f73e9537b9b8baf3401199"
SETUP_SHA256 = "e3795d678ad11d7d304ee438743b6c4943c935d5e0ec78c7d4230c97499f01cd"
HARNESS_SETUP_SHA256 = "70a0df42c08a617554c6feef3ed34552086e2c5086dfecd3acaf3bd0600833d4"  # as E1 / E3 / E2 pin it
TRIAL_LIMIT = 20  # ADR-085 decision 3: the trial after the spec is fixed is one run of 20 batches (its timing)
COMBINED_PARTS: tuple[str, ...] = (Z4, *NULLS)


def guard() -> None:
    problem = memory_problem(free_mb(), MIN_FREE_MB)
    if problem is not None:
        print(f"STOP: {problem}", flush=True)
        raise SystemExit(EXIT_REFUSED)


def harness_problems(root: Path) -> list[str]:
    if not HARNESS_SETUP_SHA256:
        return ["HARNESS_SETUP_SHA256 is empty: the harness setup file is not pinned yet"]
    return setup_problems(root, HARNESS_SETUP_SHA256)


def registered_call_problems(root: Path, spec: E7Spec | None) -> list[str]:
    """Why a non-trial run may not start: the spec, the document's start checks, both pinned setup files."""
    out = registration_problems(spec)
    out += start_problems(REPO, REGISTRATION_DOC, REGISTRATION_SHA256)
    if not SETUP_SHA256:
        out.append("SETUP_SHA256 is empty: E7's setup file is not pinned yet")
    else:
        pinned = setup_problems(root, SETUP_SHA256, setup_name=SETUP_NAME)
        out += pinned
        file = setup_path(root, False)
        # a pinned file outside the tolerances stops every run, not only the weak signal ones (a missing or other
        # file is already a problem above)
        if not pinned and spec is not None and file.is_file():
            raw = cast(dict[str, object], json.loads(file.read_bytes().decode("utf-8")))
            # the pinned file must be THIS spec's registered fit: only `read_strengths` looked before task e7reg
            if raw.get("spec_digest") != digest(spec):
                out.append(f"{SETUP_NAME}: was fitted for another spec (its spec_digest is not this spec's)")
            if raw.get("trial") is not False:
                out.append(f"{SETUP_NAME}: is a trial's setup file (trial is not false)")
            out += [f"{SETUP_NAME}: {p}" for p in setup_fit_problems(spec, raw)]
    return out + harness_problems(root)


def state_dir(root: Path, trial: bool) -> Path:
    return root / "run" / (STATE_DIR + ("-trial" if trial else ""))


def round_dir(root: Path, n: int, trial: bool) -> Path:
    return root / "run" / (combined_dir(n) + ("-trial" if trial else ""))


def setup_path(root: Path, trial: bool) -> Path:
    return state_dir(root, True) / "setup.json" if trial else root / "run" / SETUP_NAME


def note(dropped: int, state: Path) -> None:
    if dropped:
        print(f"note: dropped an unfinished last line of {state.name} ({dropped} bytes)", flush=True)


# ---- the setup


def fit_setup(
    inputs: Inputs, spec: E7Spec, *, days: int, draws: int, iters: int, zero_draws: int, base_seed: int
) -> dict[str, object]:
    """The plant strengths of every weak condition: each plant fitted alone to its annual SR on `days` daily bars,
    then per correlation level, with all plants together, the spec's `fit` ("each": every plant to its own target;
    "scale": one common multiplier); beside them the strength-0 check and the planted check of every condition on
    markets of other seeds. Neutral null, the harness blocks, prefix-stable markets. A fit that cannot be made
    raises ValueError (`calibrate_plants_each`: cannot reach / did not converge)."""
    closes = hourly_closes(inputs.base)[2]
    common: dict[str, Any] = {"block_len": BLOCK_DAYS, "null": "neutral", "prefix_stable": True, "timeframe_ns": DAY_NS}
    alone: dict[PlantShape, float] = {
        p.shape: calibrate_plant(
            p.shape,
            p.annual_sr,
            closes,
            days=days,
            draws=draws,
            seed=seed_of(base_seed, "calibration", p.shape),
            iters=iters,
            **common,
        )
        for p in spec.plants
    }
    targets: dict[PlantShape, float] = {p.shape: p.annual_sr for p in spec.plants}
    shapes = sorted(alone)
    conditions: dict[str, object] = {}
    for cond, level in zip(spec.weak_conditions(), spec.corr_levels, strict=True):
        bare = SyntheticSpec(
            block_len=BLOCK_DAYS,
            hours=days + 1,
            null="neutral",
            prefix_stable=True,
            plants=tuple(Plant(s, alone[s]) for s in shapes),
            plant_corr=level,
        )
        fit_seed = seed_of(base_seed, "scale", cond)
        fitted: dict[str, object]
        if spec.fit == "each":
            try:
                each = calibrate_plants_each(
                    bare,
                    targets,
                    closes,
                    draws=draws,
                    seed=fit_seed,
                    iters=spec.fit_steps,
                    tolerance=spec.fit_tolerance,
                    timeframe_ns=DAY_NS,
                )
            except PlantFitError as e:
                # which condition failed: the second trial setup (2026-12-23) failed in the second one, and its
                # message, which did not say so, was read as the first one's
                e.add_note(f"condition {cond} (plant_corr {level:g})")
                raise
            strengths = dict(each.strengths)
            fitted = {
                "iterations": each.iterations,
                "mean_z": each.mean_z,
                "target_z": each.target_z,
                "trace": [{"step": t.step, "ratios": t.ratios, "over_start": t.over_start} for t in each.trace],
            }
        else:
            scale = calibrate_plants_scale(
                bare, targets, closes, draws=draws, seed=fit_seed, iters=iters, timeframe_ns=DAY_NS
            )
            strengths = {s: alone[s] * scale.multiplier for s in shapes}
            fitted = {"multiplier": scale.multiplier, "mean_z": scale.mean_z, "target_z": scale.target_z}
        check = planted_check(
            closes,
            replace(bare, plants=tuple(Plant(s, strengths[s]) for s in shapes)),
            draws=max(draws, 2),
            seed=seed_of(base_seed, "check", cond),
            weights=dict.fromkeys(shapes, 1.0 / len(shapes)),
            timeframe_ns=DAY_NS,
        )
        conditions[cond] = {
            "plant_corr": level,
            "fit": spec.fit,
            **fitted,
            "strengths": strengths,
            "over_alone": {s: strengths[s] / alone[s] for s in shapes},  # how far the mixed market moved each one
            "check": {
                "mean_z": check.mean_z,
                "se_z": check.se_z,
                "combined": [check.combined_mean, check.combined_se],
                "corr": [list(r) for r in check.corr],
                "shapes": list(check.shapes),
            },
        }
    zero: dict[str, object] = {}
    for p in spec.plants:
        z0 = plant_zero(
            p.shape, closes, days=days, draws=zero_draws, seed=seed_of(base_seed, "zero", p.shape), **common
        )
        zero[p.shape] = {"mean": z0.mean, "se": z0.se, "draws": z0.draws}
    return {
        "alone": alone,
        "conditions": conditions,
        "zero": zero,
        "fit": {"days": days, "draws": draws, "iters": iters, "zero_draws": zero_draws},
    }


def read_strengths(path: Path, spec: E7Spec, *, trial: bool) -> dict[str, tuple[Plant, ...]]:
    """The plants of every weak condition from E7's setup file, which must be the spec's (its digest)."""
    if not path.exists():
        print(f"refused: E7's setup file {path.name} is missing; run setup first", flush=True)
        raise SystemExit(EXIT_REFUSED)
    raw = cast(dict[str, Any], json.loads(path.read_bytes().decode("utf-8")))
    if raw.get("spec_digest") != digest(spec) or raw.get("trial") is not trial:
        print(f"refused: {path.name} was fitted for another spec or run kind", flush=True)
        raise SystemExit(EXIT_REFUSED)
    if problems := setup_fit_problems(spec, raw):  # recomputed: what the file says of itself is not trusted
        print(f"refused: {path.name} is outside the spec's tolerances: " + "; ".join(problems), flush=True)
        raise SystemExit(EXIT_REFUSED)
    conds = cast(Mapping[str, Mapping[str, Any]], raw["conditions"])
    return {
        cond: tuple(Plant(cast(PlantShape, s), float(v)) for s, v in sorted(conds[cond]["strengths"].items()))
        for cond in spec.weak_conditions()
    }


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
    """Checked before every row (the limit counts rows: a trial is 20 batches, ADR-085) and before every market
    (the deadline stops new markets; a market started finishes its rows unless the limit is reached)."""
    return (limit is not None and written >= limit) or (deadline is not None and time.time() > deadline)


def _full(written: int, limit: int | None) -> bool:
    return limit is not None and written >= limit


def _batch(
    h: Harness,
    m: Markets,
    arm: ArmSpec,
    family: str,
    seed: int,
    spec: E7Spec,
    *,
    alpha: str,
    strength: float,
    run_id: str,
    combined: bool = False,
) -> dict[str, object]:
    """One batch's arm record. The arm stage judges at R0; a combined batch under stage1 "m_rho" (E2 adopted) also
    records what E2's rule reads (cross_sr, not_cell_best, the runner's pooled N with the batch's compared points)
    and is judged exactly when it is a stage-1 candidate at rho_bar (flag M_RHO_FLAG), as tools/measure_e2.py."""
    read = run_arm(h, m, family, arm, seed + 3, run_id=run_id, bundles=spec.bundles)
    settings = {"arm_settings": arm.settings()}
    if not combined or spec.stage1 == "r0":
        return arm_row(h, read, alpha, strength, seed, judge_on=JUDGED_ON) | settings
    s = read.summary
    n = pooled_n([], h.prior, choice_n=choice_count(s))  # the runner's N of this one batch (`with_cross`)
    days, r0_bar = s.get("pooled_days"), s.get("pooled_threshold")
    if isinstance(days, int) and isinstance(r0_bar, float):
        mine = m_rho_bar(n, days, 0.0)
        if not math.isclose(mine, r0_bar, rel_tol=1e-12):  # the M-rho bar must shrink the bar the runner judged at
            raise RuntimeError(f"{read.fold}: the runner's R0 bar {r0_bar!r} is not the bar of N {n}, {days} days")
    facts: dict[str, object] = {"cross_sr": s.get("cross_sr"), "not_cell_best": s.get("not_cell_best") is True}
    facts["pooled_n"] = n
    rho = oracle_rho(spec)
    flag = m_rho_candidate({"cause": read.cause, "pooled_sr": s.get("pooled_sr"), "pooled_days": days} | facts, rho)
    flagged = replace(read, flags={**read.flags, M_RHO_FLAG: flag})
    out = arm_row(h, flagged, alpha, strength, seed, judge_on=(M_RHO_FLAG,)) | facts | settings
    out["bar_m_rho"] = m_rho_bar(n, days, rho) if isinstance(days, int) else None
    return out


def signal_run(
    h: Harness,
    spec: E7Spec,
    cond: str,
    plants: Mapping[str, tuple[Plant, ...]],
    *,
    base_seed: int,
    state: Path,
    prov: Provenance,
    limit: int | None,
    deadline: float | None,
) -> int:
    have = {str(r.get("key")) for r in read_rows(state)}
    written = 0
    for k in range(spec.pairs(cond)):
        keys = {p.name: signal_key(cond, p.name, k) for p in spec.arms}
        if all(key in have for key in keys.values()):
            continue
        if _stop(written, limit, deadline):
            break
        guard()
        seed = seed_of(base_seed, "signal", cond, k)
        fields: dict[str, object] = {"kind": "signal", "condition": cond, "k": k, "seed": seed}
        if cond == Z4:
            alpha = z4_alpha(k)
            strength = h.strengths[f"{alpha}:{Z}"]
            m = h.markets(alpha, strength, seed)
            fields |= {"alpha": alpha, "strength": strength}
        else:
            alpha, strength = "none", 0.0
            corr = spec.corr_of(cond)
            m = h.markets("none", 0.0, seed, plants=plants[cond], plant_corr=corr)
            fields |= {"plants": {p.shape: p.strength for p in plants[cond]}, "plant_corr": corr}
        for plan in spec.arms:
            key = keys[plan.name]
            if key in have:
                continue
            if _full(written, limit):
                return written
            t0 = time.perf_counter()
            family = family_of_batch(plan, k)
            arm = _batch(
                h, m, plan.arm, family, seed, spec, alpha=alpha, strength=strength, run_id=f"e7-{plan.name}-{k}"
            )
            row = _row(key, fields | {"arm_name": plan.name, "family": family}, arm, prov, t0)
            note(append_row(state, row), state)
            written += 1
            print(key, row["seconds"], "s", flush=True)
    return written


def null_run(
    h: Harness,
    spec: E7Spec,
    kind: str,
    *,
    base_seed: int,
    state: Path,
    prov: Provenance,
    limit: int | None,
    deadline: float | None,
) -> int:
    have = {str(r.get("key")) for r in read_rows(state)}
    by_market: dict[int, list[tuple[str, str, ArmSpec, int]]] = {}
    for plan in spec.arms:
        for k in range(NULL_BATCHES):
            family = family_of_batch(plan, k)
            by_market.setdefault(null_market(plan, k), []).append(
                (null_key(kind, plan.name, family, k), family, plan.arm, k)
            )
    written = 0
    for j in sorted(by_market):
        todo = [b for b in by_market[j] if b[0] not in have]
        if not todo:
            continue
        if _stop(written, limit, deadline):
            break
        guard()
        seed = seed_of(base_seed, "null", kind, j)
        m = h.markets("none", 0.0, seed)
        for key, family, arm, k in todo:
            if _full(written, limit):
                return written
            t0 = time.perf_counter()
            rec = _batch(h, m, arm, family, seed, spec, alpha="none", strength=0.0, run_id=f"e7n-{arm.name}-{k}")
            fields: dict[str, object] = {"kind": f"null_{kind}", "arm_name": arm.name, "family": family, "k": k}
            row = _row(key, fields | {"market": j, "seed": seed}, rec, prov, t0)
            note(append_row(state, row), state)
            written += 1
            print(key, row["seconds"], "s", flush=True)
    return written


def oracle_joined(h: Harness, m: Markets, cross_span: CrossSpan) -> F64:
    """The z4 oracle's daily pnl on the days the configuration's arm pools: its own confirmation split, then the
    other window's confirmation split (`Harness.oracle_confirmation`) or, C1 on (`cross_span` "evaluation"), the
    other window's whole evaluation span, where the C1 arm's cross S3 runs (`paired_harness.cross_panels_of`)."""
    if cross_span == "confirmation":
        return h.oracle_confirmation(m)
    alpha = parse_alpha(m.alpha)
    parts = [oracle_tail(alpha, m.closes[OWN_WINDOW], h.shapes[OWN_WINDOW][1])]
    parts += [oracle_tail(alpha, m.closes[w], sel + conf) for w, (sel, conf) in h.shapes.items() if w != OWN_WINDOW]
    return np.concatenate(parts)


def z4_oracle(
    h: Harness, m: Markets, alpha: str, strength: float, seed: int, *, cross_span: CrossSpan, rho: float
) -> dict[str, object]:
    """The same-bar oracle of a z4 market (as E3's keep record): its pnl on the days the configuration's arm pools
    (`oracle_joined`) over that arm's stage-1 bar: the pair's one-batch N and the days the arm's pooled S3 covers
    (`bar_days`: the own confirmation split plus the other window's confirmation split or, C1 on, its evaluation
    span, the runner's `pooled_days`), at rho 0 (R0) or E2's rho_bar; then the validator's significance part on the
    synthetic holdout. The row keeps the oracle's pnl days, the bar's days, N and the bar."""
    joined = oracle_joined(h, m, cross_span)
    n, days = h.pooled_n(), bar_days(h, cross_span)
    bar = m_rho_bar(n, days, rho)
    passed = oracle_stage(joined, h.oracle_holdout(alpha, strength, seed + 7), bar=bar, rule=h.rule) == "pass"
    out: dict[str, object] = {"oracle_pass": passed, "oracle_days": int(joined.shape[0]), "bar_days": days}
    return out | {"oracle_n": n, "oracle_bar": bar}


def bar_days(h: Harness, cross_span: CrossSpan) -> int:
    """The days an arm's pooled S3 covers on the harness shapes: its own confirmation split and the other window's
    confirmation split, or (C1, `cross_span` "evaluation") the other window's selection + confirmation days."""
    others = [(sel, conf) for w, (sel, conf) in h.shapes.items() if w != OWN_WINDOW]
    other = sum(conf if cross_span == "confirmation" else sel + conf for sel, conf in others)
    return h.shapes[OWN_WINDOW][1] + other


def combined_run(
    harnesses: Mapping[str, Harness],
    spec: E7Spec,
    arms: tuple[str, ...],
    round_n: int,
    *,
    base_seed: int,
    folder: Path,
    prov: Provenance,
    limit: int | None,
    deadline: float | None,
) -> int:
    """Round `round_n` of the combined gate: the z4 condition (each pair with its oracle), then the two nulls, the
    configuration's arm for each family (`combined_arm`)."""
    fams = combined_families(spec, arms)
    written = 0
    for part in COMBINED_PARTS:
        state = folder / part_file(part)
        have = {str(r.get("key")) for r in read_rows(state)}
        h = harnesses[part]
        plan: dict[int, list[tuple[str, str, int]]] = {}
        if part == Z4:
            for k in range(spec.z4_pairs):
                plan[k] = [(combined_key(round_n, Z4, z4_family(k), k), z4_family(k), k)]
        else:
            for k in range(NULL_BATCHES):
                family = fams[k % len(fams)]
                plan.setdefault(k // len(fams), []).append((combined_key(round_n, part, family, k), family, k))
        for j in sorted(plan):
            todo = [b for b in plan[j] if b[0] not in have]
            if not todo:
                continue
            if _stop(written, limit, deadline):
                return written
            guard()
            seed = seed_of(base_seed, "combined", part, j)
            fields: dict[str, object] = {"kind": f"combined_{part}", "round": round_n, "arms": list(arms), "seed": seed}
            if part == Z4:
                alpha = z4_alpha(j)
                strength = h.strengths[f"{alpha}:{Z}"]
                m = h.markets(alpha, strength, seed)
                span = combined_arm(spec, arms, z4_family(j)).cross_span  # the bar of the arm the market's batch runs
                oracle = z4_oracle(h, m, alpha, strength, seed, cross_span=span, rho=oracle_rho(spec))
                fields |= {"alpha": alpha, "strength": strength, **oracle}
            else:
                alpha, strength = "none", 0.0
                m = h.markets("none", 0.0, seed)
            for key, family, k in todo:
                if _full(written, limit):
                    return written
                t0 = time.perf_counter()
                arm = combined_arm(spec, arms, family)
                run_id = f"e7c{round_n}-{part}-{k}"
                rec = _batch(
                    h, m, arm, family, seed, spec, alpha=alpha, strength=strength, run_id=run_id, combined=True
                )
                row = _row(key, fields | {"family": family, "k": k, "market": j}, rec, prov, t0)
                note(append_row(state, row), state)
                written += 1
                print(key, row["seconds"], "s", flush=True)
    return written


# ---- report


def _yes(ok: bool) -> str:
    return "예" if ok else "아니오"


def _met(ok: bool) -> str:
    return "충족" if ok else "불충족"


def _combined_lines(c: Combined) -> list[str]:
    lines: list[str] = []
    for r in c.rounds:
        f = r.floor
        ratio = "없음(오라클 통과 0)" if f.ratio is None else f"{float(f.ratio):.4f}"
        lines.append(
            f"  - {r.round_n}차 (씨앗 {r.seed}, 팔 {list(r.arms)}): R0 후보 neutral {r.candidates['neutral']} / "
            f"bootstrap {r.candidates['bootstrap']}, 최종 통과 neutral {r.passes['neutral']} / bootstrap "
            f"{r.passes['bootstrap']}: {'통과' if r.passed else '실패'}; z4 회수 {f.recovered}/{f.batches}, 오라클 "
            f"{f.oracle}/{f.oracle_markets}, 비 {ratio} (찾는 눈 >= 0.12: {_met(f.passed)})"
        )
    if c.status == "adopted":
        head = f"- 합성 관문: 채택 {list(c.arms)}"
    elif c.status == "none":
        head = "- 합성 관문: 채택 없음 (뺄 팔 또는 씨앗이 남지 않음)"
    else:
        n = cast(int, c.next_round)
        head = f"- 합성 관문: 대기 (다음 {n}차, 팔 {list(c.next_arms or ())}, 씨앗 {E7_COMBINED_SEEDS[n - 1]})"
    return [head, *lines]


def render(v: E7Verdict) -> str:
    """The verdict as text: every count and the rule that decided it."""
    s = v.stage
    lines = [
        "# E7 (현실 크기 신호 하네스) 측정 판정 (ADR-085 결정 3; 등록 문서 " + REGISTRATION_DOC + ")",
        "",
        f"- 후보 팔 m = {s.m}, 귀무별 합계 한도 3 + (m - 1) = {s.null.limit}",
        f"- 귀무별 후보 팔 R0 거짓 후보 합계: neutral {s.null.sums['neutral']} / bootstrap {s.null.sums['bootstrap']}"
        f" ({_met(s.null.sum_ok['neutral'])} / {_met(s.null.sum_ok['bootstrap'])})",
    ]
    for name, r in s.arms.items():
        lines.append(f"- 팔 {name}: 채택 후보 {_yes(r.adopted)} ({r.rule})")
        for kind, n in s.null.arms[name].counts.items():
            lines.append(
                f"  - 귀무 {kind}: 배치 {n.batches}, R0 거짓 후보 {n.candidates} "
                f"(Wilson 상한 {n.wilson_upper:.4f}; <= 3), 최종 통과 {n.passes} (<= 1)"
            )
        if any(g.families for g in r.gain.readings):
            lines.append("  - 이득은 아래 두 읽기 모두가 기준을 채워야 한다(같은 기준, p 한계를 나누지 않음)")
        for g in r.gain.readings:
            only = f", 기준 팔의 계열 {list(g.families)}인 짝만" if g.families else ""
            lines.append(
                f"  - 이득 {list(g.conditions)}{only}: 짝 {g.pairs}, C4 통과 팔 {g.arm_passes} / "
                f"기준({r.gain.baseline}) {g.base_passes} (팔만 {g.gained}, 기준만 {g.lost}), "
                f"이득 {g.gain:+.4f} (기준 >= 0.05), "
                f"McNemar 단측 p {g.p:.4g} (기준 <= {g.p_limit:.4g}): {_met(g.passed)}"
            )
    if s.defect is None:
        lines.append(f"- {DEFECT}: 사양에 없음 (C1은 판정할 수 없다)")
    else:
        d = s.defect
        lines.append(
            f"- {DEFECT}: R0 후보 neutral {d.candidates['neutral']} / bootstrap {d.candidates['bootstrap']}, "
            f"최종 통과 neutral {d.passes['neutral']} / bootstrap {d.passes['bootstrap']} "
            "(후보 수는 보고용; 최종 통과가 0이어야 C1이 산다)"
        )
    lines.append(f"- z4 대조 C4 통과: {s.z4.passes}; 기준보다 나빠진 팔(기록만): {list(s.z4.worse) or '없음'}")
    lines.append(f"- 1단계 채택 후보: {list(s.adopted) or '없음'}")
    lines += _combined_lines(v.combined)
    lines += [
        "",
        "관문 통과 확률 (정확 이항; 최종 통과 부분 제외)",
        "",
        "| 진짜 율 | 팔·귀무 하나 | 두 귀무 | 합계 |",
        "|---|---|---|---|",
    ]
    for row in v.gate_table.rows:
        lines.append(f"| {row.rate:g} | {row.arm:.3f} | {row.both_nulls:.3f} | {row.summed:.3f} |")
    lines += ["", *(f"- {n}" for n in v.gate_table.notes)]
    lines.append("- 관문의 검정력은 낮다(진짜 율 0.0045에서 팔·귀무 하나의 통과 확률 약 0.43, ADR-075).")
    return "\n".join(lines) + "\n"


# ---- main


def _arm_rows(root: Path, spec: E7Spec) -> list[dict[str, object]]:
    sd = state_dir(root, False)
    names = [f"signal-{c}" for c in spec.conditions()] + [f"null-{k}" for k in NULLS]
    return [r for name in names for r in read_rows(sd / f"{name}.jsonl")]


def part_file(part: str) -> str:
    return f"{part}.jsonl" if part == Z4 else f"null-{part}.jsonl"


def _round_rows(root: Path, n: int) -> list[dict[str, object]]:
    folder = round_dir(root, n, False)
    return [r for part in COMBINED_PARTS for r in read_rows(folder / part_file(part))]


def _rounds(root: Path, below: int) -> dict[int, list[dict[str, object]]]:
    return {n: _round_rows(root, n) for n in range(1, below) if round_dir(root, n, False).exists()}


def registration_row_problems(rows: Sequence[Mapping[str, object]]) -> list[str]:
    """Why rows cannot be judged under this registration: none is set yet (REGISTRATION_SHA256 empty), or a row
    was written under another one."""
    if not REGISTRATION_SHA256:
        return ["REGISTRATION_SHA256 is empty: E7 is not registered, nothing is judged"]
    if other := [str(r.get("key")) for r in rows if r.get("registration_sha256") != REGISTRATION_SHA256]:
        return [f"{len(other)} rows carry another registration_sha256 than the registered one, e.g. {other[0]}"]
    return []


def report(root: Path, spec: E7Spec) -> int:
    rows = _arm_rows(root, spec)
    d = digest(spec)
    rounds = _rounds(root, len(E7_COMBINED_SEEDS) + 1)
    every = [*rows, *(r for part in rounds.values() for r in part)]
    if problems := registration_row_problems(every) or report_problems(rows, spec, d):
        print("not judged: " + "; ".join(problems), flush=True)
        return EXIT_REFUSED
    try:
        verdict = judgment(rows, spec, d, rounds)
    except ValueError as e:
        print(f"not judged: {e}", flush=True)
        return EXIT_REFUSED
    text = render(verdict)
    (state_dir(root, False) / "report.md").write_bytes(text.encode("utf-8"))
    print(text, flush=True)
    return 0


def combined_problem(root: Path, spec: E7Spec, n: int, arms: tuple[str, ...]) -> str | None:
    """Why a registered combined round may not run with `arms`: the arm stage is not whole, the rule gives another
    configuration (or no round n), or a measured round is not clean."""
    rows = _arm_rows(root, spec)
    d = digest(spec)
    if problems := report_problems(rows, spec, d):
        return "the arm measurements are not whole: " + "; ".join(problems)
    rounds = _rounds(root, n)
    own = _round_rows(root, n) if round_dir(root, n, False).exists() else []  # round n's own rows (a resume)
    if problems := registration_row_problems([*rows, *(r for part in rounds.values() for r in part), *own]):
        return "; ".join(problems)
    try:
        stage = judgment(rows, spec, d, rounds).stage
    except ValueError as e:
        return str(e)
    want = expected_round(spec, stage.adopted, rounds, n)
    if isinstance(want, str):
        return want
    if arms != want:
        return f"the rule gives round {n} the arms {list(want)}, not {list(arms)}"
    if not round_dir(root, n, False).exists():
        return None
    bad = combined_report_problems(_round_rows(root, n), spec, want, n, d)
    other = [p for p in bad if "no row yet" not in p]  # an unfinished round resumes; anything else stops
    return "; ".join(other) if other else None


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", nargs="?", choices=("setup", "signal", "null", "combined"))
    ap.add_argument("--condition", help="signal: a condition of the spec (weak-c<level> or z4)")
    ap.add_argument("--kind", choices=NULLS)
    ap.add_argument("--round", type=int, dest="round_n", help="combined: the round, 1..5")
    ap.add_argument("--arms", help="combined: the configuration, comma separated (the rule's; refused otherwise)")
    ap.add_argument("--draws", type=int, help="setup: markets per strength fit (no default)")
    ap.add_argument(
        "--iters",
        type=int,
        help="setup: halvings of each bisection fit (no default; the fit of each plant takes the spec's fit_steps)",
    )
    ap.add_argument("--zero-draws", type=int, help="setup: markets of the strength-0 check (no default)")
    ap.add_argument("--root", type=Path, default=DATA_ROOT)
    ap.add_argument("--check-only", action="store_true", help="the start checks only")
    ap.add_argument("--report", action="store_true", help="judge the rows (the whole registered design only)")
    ap.add_argument("--limit", type=int, default=None, help="stop after this many new rows (resume later)")
    ap.add_argument("--max-hours", type=float, default=None, help="stop starting new markets after this long")
    ap.add_argument("--trial", action="store_true", help="an unregistered run: state of its own, never judged")
    ap.add_argument("--seed", type=int, default=TRIAL_SEED, help="--trial only: the base seed (never 56..90)")
    ap.add_argument("--small", action="store_true", help="--trial only: short markets (tests)")
    a = ap.parse_args(argv)
    if not a.trial and (a.seed != TRIAL_SEED or a.small):
        ap.error("--seed and --small are for --trial")
    if a.trial and (problem := trial_seed_problem(a.seed, trial=True)):
        ap.error(problem)
    if a.trial and a.report:
        ap.error("a trial is never judged: --report reads the registered rows only")
    if a.what == "signal" and a.condition is None:
        ap.error("signal needs --condition")
    if a.what == "null" and a.kind is None:
        ap.error("null needs --kind")
    if a.what == "combined" and (a.round_n is None or not a.arms):
        ap.error("combined needs --round and --arms")
    if a.what == "combined" and not 1 <= a.round_n <= len(E7_COMBINED_SEEDS):
        ap.error(f"--round is 1..{len(E7_COMBINED_SEEDS)} (one combined seed a round)")
    if a.what == "setup" and (a.draws is None or a.iters is None or a.zero_draws is None):
        ap.error("setup needs --draws, --iters and --zero-draws (the registration's numbers; no default)")
    spec = SPEC
    if spec is None:
        print("refused: " + "; ".join(registration_problems(spec)), flush=True)
        if not a.trial:  # name everything a registered call still lacks
            print("refused: " + "; ".join(registered_call_problems(a.root, spec)[1:]), flush=True)
        return EXIT_REFUSED
    if a.what == "signal" and a.condition not in spec.conditions():
        ap.error(f"--condition is one of {list(spec.conditions())}")
    arms: tuple[str, ...] = ()
    if a.what == "combined":
        arms = tuple(x.strip() for x in str(a.arms).split(",") if x.strip())
        try:
            combined_families(spec, arms)
        except ValueError as e:
            ap.error(str(e))
    if a.report:
        return report(a.root, spec)
    if a.what == "setup" and not a.trial:
        if problems := harness_problems(a.root):  # the setup is what SETUP_SHA256 pins
            print("refused: " + "; ".join(problems), flush=True)
            return EXIT_REFUSED
    elif not a.trial and (problems := registered_call_problems(a.root, spec)):
        print("refused: " + "; ".join(problems), flush=True)
        return EXIT_REFUSED
    if a.check_only:
        print("start checks passed" if not a.trial else "trial: no start checks", flush=True)
        return 0
    if a.what is None:
        ap.error("name setup, signal, null or combined (or --check-only / --report)")
    if a.what == "combined" and not a.trial and (problem := combined_problem(a.root, spec, a.round_n, arms)):
        print(f"refused: {problem}", flush=True)
        return EXIT_REFUSED
    limit_polars_threads(2, program=__file__)  # Polars is loaded by now: the variable alone would change nothing
    os.environ.setdefault("NUMBA_NUM_THREADS", "2")
    guard()  # before the inputs are read: nothing starts on a machine that is already short
    sd = state_dir(a.root, a.trial)
    if a.what == "setup":
        path = setup_path(a.root, a.trial)
        if path.exists():
            print(f"refused: {path.name} exists; a setup is never overwritten", flush=True)
            return EXIT_REFUSED
        days = SMALL_HOLDOUT if a.small else HOLDOUT_DAYS
        base_seed = a.seed if a.trial else spec.seeds[spec.weak_conditions()[0]]
        try:
            fitted = fit_setup(
                load_inputs(a.root),
                spec,
                days=days,
                draws=a.draws,
                iters=a.iters,
                zero_draws=a.zero_draws,
                base_seed=base_seed,
            )
        # a fit that cannot be made: nothing is written; the reason and its path are the result
        except PlantFitError as e:
            where = "".join(f"{note}: " for note in cast(list[str], getattr(e, "__notes__", [])))
            print(f"setup failed, nothing written: {where}{e}", flush=True)
            return EXIT_REFUSED
        body: dict[str, object] = {"spec_digest": digest(spec), "trial": a.trial, "seed": base_seed, **fitted}
        problems = setup_fit_problems(spec, body)
        body["problems"] = problems
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((json.dumps(body, sort_keys=True, indent=1) + "\n").encode("utf-8"))
        if problems:
            print(f"setup written but REFUSED ({path.name}, no run reads it): " + "; ".join(problems), flush=True)
            return EXIT_REFUSED
        print(f"setup written: {path.name}", flush=True)
        return 0
    limit = a.limit if a.limit is not None or not a.trial else TRIAL_LIMIT
    prov = provenance(REPO, REGISTRATION_DOC, digest(spec), trial=a.trial)
    deadline = None if a.max_hours is None else time.time() + 3_600 * a.max_hours
    plants: dict[str, tuple[Plant, ...]] = {}
    if a.what == "signal" and a.condition != Z4:
        plants = read_strengths(setup_path(a.root, a.trial), spec, trial=a.trial)
    inputs = load_inputs(a.root)
    shapes, holdout = (SMALL_SHAPES, SMALL_HOLDOUT) if a.small else (REGISTERED_SHAPES, HOLDOUT_DAYS)

    def harness(work: Path, null: str = "neutral") -> Harness:
        return Harness(inputs, work, null=null, shapes=shapes, holdout_days=holdout, ledger_tag="e7")

    work: list[Path] = []
    if a.what == "signal":
        h = harness(sd / "tmp" / f"signal-{a.condition}")
        work.append(h.work)
        base = a.seed if a.trial else spec.seeds[a.condition]
        n = signal_run(
            h,
            spec,
            a.condition,
            plants,
            base_seed=base,
            state=sd / f"signal-{a.condition}.jsonl",
            prov=prov,
            limit=limit,
            deadline=deadline,
        )
        state = sd
    elif a.what == "null":
        h = harness(sd / "tmp" / f"null-{a.kind}", a.kind)
        work.append(h.work)
        n = null_run(
            h,
            spec,
            a.kind,
            base_seed=a.seed if a.trial else spec.seeds[a.kind],
            state=sd / f"null-{a.kind}.jsonl",
            prov=prov,
            limit=limit,
            deadline=deadline,
        )
        state = sd
    else:
        state = round_dir(a.root, a.round_n, a.trial)
        hs = {part: harness(state / "tmp" / part, "neutral" if part == Z4 else part) for part in COMBINED_PARTS}
        work += [h.work for h in hs.values()]
        n = combined_run(
            hs,
            spec,
            arms,
            a.round_n,
            base_seed=int(a.seed) if a.trial else E7_COMBINED_SEEDS[int(a.round_n) - 1],
            folder=state,
            prov=prov,
            limit=limit,
            deadline=deadline,
        )
    for folder in work:
        shutil.rmtree(folder, ignore_errors=True)
    print(json.dumps({"written": n, "state": str(state)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
