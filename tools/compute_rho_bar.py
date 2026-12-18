"""ADR-083 decision 4: rho-bar of experiment E2, the mean pairwise correlation of the daily pnl of the S3 runs that
were judged on the SAME confirmation split. READ-ONLY: research.db is opened with mode=ro, no lock is taken, nothing
is written anywhere; the result is one JSON document on stdout. (research.db is a WAL database: when its `-wal` /
`-shm` sidecar files are absent, SQLite creates them empty for the read and a read-only connection cannot remove
them. The database file itself stays byte for byte what it was; "no lock" means the research lock file.)

    uv run python tools/compute_rho_bar.py --research-db <research.db> \
        --state <campaign-c1.json> --state <campaign-c2.json>

There is no default path: the database and the campaign state files are always named (at E2's registration, by the
user, on c1 and c2; never c3: ADR-083 decision 4).

Which runs: every history entry of a state file with an S3 judgment (`campaign_runner._judged` reads the same two
fields). Its own S3 (`summary.s3_sr` set) was judged on the confirmation split of the cell's window; its cross S3
(`summary.cross_sr` set) on the OTHER window's. The trial is `summary.s3_trial_id` / `cross_trial_id`, checked
against the batch's fold `<run id>:<cell>:<pull>` (cross: `...:x`); when the summary names no id, the one done S3
trial of that fold (the pull = the cell's earlier entries in the history). A run that cannot be read is left out and
counted: no such trial, a trial of another fold, not a done S3, or days that cannot be re-aligned.

Alignment: `backtest_run.pnl_daily` holds one value per UTC day but no dates, so value i is put on day
`window_from_ns // day + i`. That holds only when the run has a value for every day of its window: a run whose
length is not `window_to_ns // day - window_from_ns // day + 1` is left out (`misaligned_days`).

rho-bar = the mean of the Pearson correlations over all pairs of runs on the same split that share at least 60
days (every pair weighs the same, whatever its split); a pair without variance on its shared days has no
correlation and is counted. A negative mean is clipped to 0 and the output says so. Beside it: the value per split,
the pair counts, the value over the cells' own runs only, and the same over `resid_daily` (runs written before that
column existed have none and are left out of that variant)."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

import numpy as np

from quant_research.backtest.run import unblob
from quant_research.search.campaign import WINDOWS, Cell

F64 = np.ndarray[Any, np.dtype[np.float64]]
Role = Literal["own", "cross"]
DAY_NS = 86_400 * 10**9
MIN_OVERLAP_DAYS = 60  # ADR-083 decision 4
FLAT_SD = 1e-15  # as search.residual.sr_of: no variance below this
E2_RHO_MAX = 0.95  # e2_effective_n.RHO_MAX: a larger rho-bar is outside what E2 accepts


@dataclass(frozen=True, slots=True)
class Judged:
    """One S3 judgment a campaign history names."""

    run_id: str
    cell: str
    role: Role
    split: str  # the window whose confirmation split the run was judged on
    fold: str
    trial_id: int | None  # None: the summary names no id, the fold decides


@dataclass(frozen=True, slots=True)
class Series:
    trial_id: int
    role: Role
    split: str
    first_day: int
    pnl: F64
    resid: F64 | None


def _other_window(window: str) -> str:
    return next(w for w in WINDOWS if w != window)


def _trial_id(value: object) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def judged_runs(state: Mapping[str, object]) -> list[Judged]:
    """The S3 judgments of one campaign state, in history order."""
    run_id = str(state["run_id"])
    out: list[Judged] = []
    pulls: Counter[str] = Counter()
    for entry in cast(Sequence[Mapping[str, object]], state.get("history", [])):
        key = str(entry["cell"])
        pull = pulls[key]
        pulls[key] += 1  # every batch is one pull of its cell (`CampaignState.record`)
        summary = entry.get("summary")
        if not isinstance(summary, Mapping):
            continue
        s = cast(Mapping[str, object], summary)
        cell = Cell.parse(key)
        fold = f"{run_id}:{key}:{pull}"
        if s.get("s3_sr") is not None:
            out.append(Judged(run_id, key, "own", cell.window, fold, _trial_id(s.get("s3_trial_id"))))
        if s.get("cross_sr") is not None:
            split = _other_window(cell.window)
            out.append(Judged(run_id, key, "cross", split, f"{fold}:x", _trial_id(s.get("cross_trial_id"))))
    return out


_SELECT = (
    "select t.trial_id, t.stage, t.status, t.fold, b.window_from_ns, b.window_to_ns, b.pnl_daily, b.resid_daily "
    "from trial t join backtest_run b using (trial_id) "
)
BY_ID = _SELECT + "where t.trial_id = ?"
BY_FOLD = _SELECT + "where t.fold = ? and t.stage = 'S3' and t.status = 'done' order by t.trial_id"


def _fold_fits(j: Judged, fold: str) -> bool:
    """A trial named by id belongs to the batch's cell and role: `<run id>:<cell>:<pull>` or `...:x`."""
    return fold.startswith(f"{j.run_id}:{j.cell}:") and fold.endswith(":x") == (j.role == "cross")


def load_series(conn: sqlite3.Connection, j: Judged) -> Series | str:
    """The run's daily series on calendar days, or why it is left out."""
    if j.trial_id is not None:
        rows = conn.execute(BY_ID, (j.trial_id,)).fetchall()
        if not rows:
            return "missing"
        if not _fold_fits(j, str(rows[0][3])):
            return "other_fold"
        if (str(rows[0][1]), str(rows[0][2])) != ("S3", "done"):
            return "not_a_done_s3"
    else:
        rows = conn.execute(BY_FOLD, (j.fold,)).fetchall()
        if not rows:
            return "missing"
        if len(rows) > 1:
            return "ambiguous_fold"
    trial_id, _stage, _status, _fold, from_ns, to_ns, pnl_blob, resid_blob = rows[0]
    pnl = unblob(bytes(pnl_blob))
    first_day, last_day = int(from_ns) // DAY_NS, int(to_ns) // DAY_NS
    if pnl.shape[0] != last_day - first_day + 1:
        return "misaligned_days"
    resid = None if resid_blob is None else unblob(bytes(resid_blob))
    if resid is not None and resid.shape[0] != pnl.shape[0]:
        resid = None
    return Series(int(trial_id), j.role, j.split, first_day, pnl, resid)


# ---- pairs


@dataclass(frozen=True, slots=True)
class Pairs:
    correlations: list[float]
    short: int  # pairs sharing fewer than the minimum days
    flat: int  # pairs without variance on their shared days


def correlation(a: F64, b: F64) -> float | None:
    """Pearson correlation of two equally long series; None without variance in either."""
    x = np.asarray(a - np.mean(a), dtype=np.float64)
    y = np.asarray(b - np.mean(b), dtype=np.float64)
    sx, sy = math.sqrt(float(np.dot(x, x)) / len(x)), math.sqrt(float(np.dot(y, y)) / len(y))
    if not (sx > FLAT_SD and sy > FLAT_SD):
        return None
    return float(np.dot(x, y)) / (len(x) * sx * sy)


def pairwise(series: Sequence[tuple[int, F64]], min_overlap: int = MIN_OVERLAP_DAYS) -> Pairs:
    """Every pair of (first day, daily values) on the days both have (each series covers every day of its span)."""
    out: list[float] = []
    short = flat = 0
    for i, (first_a, a) in enumerate(series):
        for first_b, b in series[i + 1 :]:
            lo, hi = max(first_a, first_b), min(first_a + len(a), first_b + len(b))
            if hi - lo < min_overlap:
                short += 1
                continue
            c = correlation(a[lo - first_a : hi - first_a], b[lo - first_b : hi - first_b])
            if c is None:
                flat += 1
            else:
                out.append(c)
    return Pairs(out, short, flat)


def _mean(values: Sequence[float]) -> float | None:
    return math.fsum(values) / len(values) if values else None


def variant(runs: Sequence[Series], *, resid: bool = False) -> dict[str, object]:
    """One reading of rho-bar over `runs`: per split and over all pairs, on `pnl_daily` or on `resid_daily`."""
    per_split: dict[str, object] = {}
    every: list[float] = []
    short = flat = 0
    sizes: list[int] = []
    for split in WINDOWS:
        mine = [r for r in runs if r.split == split]
        series = [(r.first_day, r.resid if resid else r.pnl) for r in mine]
        usable = [(d, v) for d, v in series if v is not None]
        pairs = pairwise(usable)
        per_split[split] = {
            "runs": len(usable),
            "pairs": len(pairs.correlations),
            "mean_correlation": _mean(pairs.correlations),
        }
        every += pairs.correlations
        short += pairs.short
        flat += pairs.flat
        sizes.append(len(usable))
    mean = _mean(every)
    clipped = mean is not None and mean < 0.0
    if mean is None:
        note = "no pair of runs on the same split shares enough days: there is no rho-bar"
    elif clipped:
        note = f"the mean correlation {mean:.6f} is negative: rho-bar is clipped to 0"
    elif mean > E2_RHO_MAX:
        note = f"the mean correlation {mean:.6f} is above {E2_RHO_MAX}: outside the range E2 accepts"
    else:
        note = "rho-bar is the mean correlation as it is"
    return {
        # a mean above the range has no rho-bar either: E2 would refuse the number at registration
        "rho_bar": None if mean is None or mean > E2_RHO_MAX else max(mean, 0.0),
        "mean_correlation": mean,
        "clipped_to_zero": clipped,
        "note": note,
        "pairs": len(every),
        "excluded_pairs": {"overlap_under_60_days": short, "no_variance": flat, "total": short + flat},
        "pairs_on_different_splits_not_compared": math.prod(sizes) if len(sizes) == 2 else None,
        "per_split": per_split,
    }


def compute(conn: sqlite3.Connection, states: Sequence[Mapping[str, object]]) -> dict[str, object]:
    judged = [j for state in states for j in judged_runs(state)]
    runs: dict[int, Series] = {}
    excluded: Counter[str] = Counter()
    for j in judged:
        got = load_series(conn, j)
        if isinstance(got, str):
            excluded[got] += 1
        elif got.trial_id in runs:
            excluded["same_trial_twice"] += 1  # a replayed batch reuses its trial: one run, counted once
        else:
            runs[got.trial_id] = got
    used = [runs[k] for k in sorted(runs)]
    out = variant(used)
    own = variant([r for r in used if r.role == "own"])
    residual = variant(used, resid=True)
    residual["runs_without_resid_daily"] = sum(r.resid is None for r in used)
    out["own_only"] = own
    out["resid_daily"] = residual
    out["runs"] = {
        "judged": len(judged),
        "used": len(used),
        "own": sum(r.role == "own" for r in used),
        "cross": sum(r.role == "cross" for r in used),
        "excluded": dict(sorted(excluded.items())),
    }
    out["campaigns"] = [
        {"run_id": str(s["run_id"]), "batches": len(cast(Sequence[object], s.get("history", [])))} for s in states
    ]
    out["min_overlap_days"] = MIN_OVERLAP_DAYS
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--research-db", type=Path, required=True, help="research.db, opened read-only (mode=ro)")
    ap.add_argument(
        "--state", type=Path, action="append", required=True, help="a campaign state file (repeat: one per run id)"
    )
    a = ap.parse_args(argv)
    db: Path = a.research_db
    paths: list[Path] = a.state
    if not db.is_file():
        ap.error(f"no such database: {db.as_posix()} (a missing file is never created)")
    if missing := [p.as_posix() for p in paths if not p.is_file()]:
        ap.error(f"no such state file: {missing[0]}")
    states: list[dict[str, object]] = []
    for p in paths:
        # `tools/run_campaign.py` persists {"state": <CampaignState>, "bandit": ...}
        body = cast(object, json.loads(p.read_bytes().decode("utf-8")))
        state = cast(dict[str, object], body).get("state") if isinstance(body, dict) else None
        if not isinstance(state, dict):
            ap.error(f'not a campaign state file (no "state" object): {p.as_posix()}')
        s = cast(dict[str, object], state)
        if not isinstance(s.get("run_id"), str) or not isinstance(s.get("history"), list):
            ap.error(f"the campaign state names no run_id / history: {p.as_posix()}")
        states.append(s)
    ids = [str(s.get("run_id")) for s in states]
    if len(set(ids)) != len(ids):
        ap.error(f"one state file per run id (a stale copy would count its runs twice), got {ids}")
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        out = compute(conn, states)
    finally:
        conn.close()
    out["research_db"] = db.as_posix()
    out["states"] = [p.as_posix() for p in paths]
    print(json.dumps(out, ensure_ascii=True, indent=2), flush=True)
    return 0 if out["rho_bar"] is not None else 1


if __name__ == "__main__":
    sys.exit(main())
