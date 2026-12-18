"""Powerplan P3c: tools/compute_rho_bar.py (the rho-bar of E2, ADR-083 decision 4). Read-only: the research.db of
every test is a synthetic one in a temporary folder, and the tool leaves it byte for byte as it was."""

from __future__ import annotations

import hashlib
import json
import runpy
import sqlite3
import types
import zlib
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest

from quant_research.research.store import ResearchStore

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "compute_rho_bar.py"))
DAY = 86_400 * 10**9
DAY0 = 20_000  # a day index: the first day of most series
W2, W1 = "momentum@1d|top100|w2", "momentum@1d|top100|w1"
F64 = np.ndarray[Any, np.dtype[np.float64]]


def _main() -> types.FunctionType:
    fn = TOOL["main"]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _main()


def _blob(values: F64) -> bytes:
    return zlib.compress(np.asarray(values, dtype="<f8").tobytes())


class Db:
    """A synthetic research.db (the real schema, by the store's own migrations) holding S3 runs."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.store = ResearchStore.open(path)
        self.n = 0

    def add(
        self,
        fold: str,
        pnl: F64,
        *,
        first_day: int = DAY0,
        resid: F64 | None = None,
        stage: str = "S3",
        status: str = "done",
        offset_ns: int = 0,
        days: int | None = None,
    ) -> int:
        """One trial with its backtest run: `pnl` is one value per UTC day from `first_day` on (`days` overrides
        the window's length: a run whose days cannot be re-aligned)."""
        self.n += 1
        conn = self.store.conn
        conn.execute("insert into experiment values (?, ?, '{}', '{}', 1)", (f"k{self.n}", f"h{self.n}"))
        tid = conn.execute(
            "insert into trial(experiment_key, spec_hash, stage, fold, status, env_id, code_sha, started_ns, "
            "finished_ns) values (?, ?, ?, ?, ?, 'env', 'sha', 1, 2)",
            (f"k{self.n}", f"h{self.n}", stage, fold, status),
        ).lastrowid
        assert tid is not None
        span = len(pnl) if days is None else days
        conn.execute(
            "insert into backtest_run(trial_id, engine, fidelity, data_version, lag_versions_json, seal_epochs_json, "
            "cost_json, window_from_ns, window_to_ns, pnl_daily, worst_case_pnl_daily, resid_daily, created_ns) "
            "values (?, 'event', 'L1', 'v', '{}', '{}', '{}', ?, ?, ?, ?, ?, 3)",
            (
                tid,
                first_day * DAY + offset_ns,
                (first_day + span - 1) * DAY + offset_ns,
                _blob(pnl),
                _blob(pnl),
                None if resid is None else _blob(resid),
            ),
        )
        return int(tid)

    def close(self) -> Path:
        self.store.close()
        return self.path


def _entry(cell: str, own: int | None = None, cross: int | None = None, **summary: object) -> dict[str, object]:
    s: dict[str, object] = {"s3_sr": None if own is None else 0.1, "cross_sr": None if cross is None else 0.1}
    if own is not None:
        s["s3_trial_id"] = own
    if cross is not None:
        s["cross_trial_id"] = cross
    return {"cell": cell, "cause": "below_bar", "summary": s | summary}


def _state(folder: Path, run_id: str, history: list[dict[str, object]]) -> Path:
    path = folder / f"campaign-{run_id}.json"
    # the shape `tools/run_campaign.py` persists: the campaign state under "state", the bandit beside it
    body = {"state": {"run_id": run_id, "history": history}, "bandit": {}}
    path.write_bytes(json.dumps(body).encode("utf-8"))
    return path


def _run(db: Path, *states: Path, capsys: pytest.CaptureFixture[str], code: int = 0) -> dict[str, Any]:
    argv = ["--research-db", str(db)]
    for s in states:
        argv += ["--state", str(s)]
    capsys.readouterr()
    assert MAIN(argv) == code
    return cast(dict[str, Any], json.loads(capsys.readouterr().out))  # stdout is one JSON document, nothing else


def _series(seed: int, n: int = 200) -> F64:
    return np.asarray(np.random.default_rng(seed).normal(0.0, 0.01, n), dtype=np.float64)


def _corr(a: F64, b: F64) -> float:
    return float(np.corrcoef(a, b)[0, 1])


def test_runs_are_aligned_by_calendar_day_not_by_position(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The second run starts 30 days later and repeats the first on the days they share: correlation 1 by the
    calendar (by position it would be about 0). An intraday start time changes nothing."""
    a = _series(1)
    b = np.concatenate([a[30:], _series(2, 30)])
    db = Db(tmp_path / "research.db")
    ta = db.add(f"c1:{W2}:0", a)
    tb = db.add(f"c1:{W2}:1", b, first_day=DAY0 + 30, offset_ns=7 * 3_600 * 10**9)
    state = _state(tmp_path, "c1", [_entry(W2, ta), _entry(W2, tb)])
    out = _run(db.close(), state, capsys=capsys, code=1)  # a mean of 1 is above E2's range: no rho-bar
    assert abs(_corr(a[:170], b[:170])) < 0.3  # what a positional alignment would have read
    assert out["mean_correlation"] == pytest.approx(1.0) and out["rho_bar"] is None
    assert out["pairs"] == 1 and out["clipped_to_zero"] is False
    assert out["per_split"]["w2"]["pairs"] == 1 and out["per_split"]["w1"]["pairs"] == 0
    assert out["min_overlap_days"] == 60


def test_a_pair_needs_60_overlapping_days(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    a, b, c = _series(1, 100), _series(2, 100), _series(3, 100)
    db = Db(tmp_path / "research.db")
    ta = db.add(f"c1:{W2}:0", a)  # days 0..99
    tb = db.add(f"c1:{W2}:1", b, first_day=DAY0 + 41)  # shares 59 days with a
    tc = db.add(f"c1:{W2}:2", c, first_day=DAY0 + 40)  # shares 60 days with a, 99 with b
    state = _state(tmp_path, "c1", [_entry(W2, ta), _entry(W2, tb), _entry(W2, tc)])
    out = _run(db.close(), state, capsys=capsys)
    assert out["pairs"] == 2 and out["excluded_pairs"] == {"overlap_under_60_days": 1, "no_variance": 0, "total": 1}
    want = (_corr(a[40:], c[:60]) + _corr(b[:99], c[1:])) / 2
    assert out["mean_correlation"] == pytest.approx(want, rel=1e-9)


def test_only_runs_judged_on_the_same_split_are_paired_and_cross_runs_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A w2 cell's own S3 is judged on w2's confirmation split and its cross S3 on w1's; a w1 cell's the other way
    round. Pairs form inside a split only; the own-only value leaves the cross runs out."""
    own2, cross2, own1, cross1, more2 = (_series(k) for k in range(5))
    db = Db(tmp_path / "research.db")
    t_own2 = db.add(f"c1:{W2}:0", own2)
    t_cross2 = db.add(f"c1:{W2}:0:x", cross2, first_day=DAY0 - 900)  # on w1's split
    t_own1 = db.add(f"c2:{W1}:0", own1, first_day=DAY0 - 900)
    t_cross1 = db.add(f"c2:{W1}:0:x", cross1)  # on w2's split
    t_more2 = db.add(f"c2:{W2}:0", more2)
    c1 = _state(tmp_path, "c1", [_entry(W2, t_own2, t_cross2)])
    c2 = _state(tmp_path, "c2", [_entry(W1, t_own1, t_cross1), _entry(W2, t_more2)])
    out = _run(db.close(), c1, c2, capsys=capsys)
    w2 = [_corr(own2, cross1), _corr(own2, more2), _corr(cross1, more2)]
    w1 = [_corr(cross2, own1)]
    assert out["pairs"] == 4 and out["pairs_on_different_splits_not_compared"] == 6
    assert out["per_split"]["w2"] == {"runs": 3, "pairs": 3, "mean_correlation": pytest.approx(float(np.mean(w2)))}
    assert out["per_split"]["w1"] == {"runs": 2, "pairs": 1, "mean_correlation": pytest.approx(w1[0])}
    assert out["mean_correlation"] == pytest.approx(float(np.mean(w2 + w1)))  # every pair weighs the same
    assert out["own_only"]["pairs"] == 1 and out["own_only"]["mean_correlation"] == pytest.approx(_corr(own2, more2))
    assert out["own_only"]["per_split"]["w1"]["pairs"] == 0
    assert out["runs"] == {"judged": 5, "used": 5, "own": 3, "cross": 2, "excluded": {}}
    assert [c["run_id"] for c in out["campaigns"]] == ["c1", "c2"]


def test_the_database_is_opened_read_only_and_left_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Db(tmp_path / "data" / "research.db")
    ta, tb = db.add(f"c1:{W2}:0", _series(1)), db.add(f"c1:{W2}:1", _series(2))
    path = db.close()
    state = _state(tmp_path, "c1", [_entry(W2, ta), _entry(W2, tb)])
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    listing = sorted(p.name for p in path.parent.iterdir())
    state_before = state.read_bytes()
    opened: list[tuple[str, bool]] = []

    def spy(target: str, *args: Any, **kwargs: Any) -> Any:
        opened.append((str(target), bool(kwargs.get("uri"))))
        conn = sqlite3.connect(target, *args, **kwargs)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):  # the connection cannot write
            conn.execute("create table probe (x)")
        return conn

    # the tool's own name only (the real module stays as it is for everything else in the process)
    monkeypatch.setitem(MAIN.__globals__, "sqlite3", types.SimpleNamespace(connect=spy))
    out = _run(path, state, capsys=capsys)
    assert out["pairs"] == 1
    assert opened == [(f"file:{path.as_posix()}?mode=ro", True)]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    # SQLite itself may leave its WAL sidecars beside a WAL database it read (a read-only connection cannot remove
    # them); nothing else appears, and the write-ahead log holds no frame: nothing was written to the database
    sidecars = {"research.db-shm", "research.db-wal"}
    assert listing == ["research.db"] and {p.name for p in path.parent.iterdir()} - sidecars == {"research.db"}
    wal = path.parent / "research.db-wal"
    assert not wal.exists() or wal.stat().st_size == 0
    assert state.read_bytes() == state_before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["campaign-c1.json", "data"]  # nothing written anywhere


def test_a_negative_mean_is_clipped_to_zero_and_said_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    a = _series(1)
    db = Db(tmp_path / "research.db")
    ta, tb = db.add(f"c1:{W2}:0", a), db.add(f"c1:{W2}:1", -a + 0.001)
    state = _state(tmp_path, "c1", [_entry(W2, ta), _entry(W2, tb)])
    out = _run(db.close(), state, capsys=capsys)
    assert out["mean_correlation"] == pytest.approx(-1.0)
    assert out["rho_bar"] == 0.0 and out["clipped_to_zero"] is True
    assert "clipped to 0" in out["note"] and "-1.0" in out["note"]
    assert out["per_split"]["w2"]["mean_correlation"] == pytest.approx(-1.0)  # the parts are reported as they are


def test_the_residual_variant_reads_resid_daily(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    a, b, ra, rb = (_series(k) for k in range(4))
    db = Db(tmp_path / "research.db")
    ta = db.add(f"c1:{W2}:0", a, resid=ra)
    tb = db.add(f"c1:{W2}:1", b, resid=rb)
    tc = db.add(f"c1:{W2}:2", _series(9))  # written before the residual series existed: no resid_daily
    state = _state(tmp_path, "c1", [_entry(W2, ta), _entry(W2, tb), _entry(W2, tc)])
    out = _run(db.close(), state, capsys=capsys)
    assert out["pairs"] == 3
    resid = out["resid_daily"]
    assert resid["pairs"] == 1 and resid["runs_without_resid_daily"] == 1
    assert _corr(ra, rb) > 0 and resid["mean_correlation"] == pytest.approx(_corr(ra, rb))
    assert resid["rho_bar"] == resid["mean_correlation"] and resid["clipped_to_zero"] is False
    assert out["mean_correlation"] != resid["mean_correlation"]  # the main value reads pnl_daily


def test_runs_are_found_by_fold_and_what_cannot_be_read_is_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a trial id in the summary the run is the one done S3 trial of the batch's fold (`<run>:<cell>:<pull>`,
    the pull counted per cell; cross `...:x`). A run whose days cannot be re-aligned, a missing trial, a trial of
    another fold, an unfinished one and a flat series are left out and counted."""
    a, b, c = _series(1), _series(2), _series(3)
    db = Db(tmp_path / "research.db")
    db.add(f"c1:{W2}:0", a)
    db.add(f"c1:{W2}:0", _series(8), stage="S2")  # the batch's S2 trials share its fold
    db.add(f"c1:{W1}:0", _series(7), first_day=DAY0 - 900)  # another cell's pull 0
    db.add(f"c1:{W2}:1", b)
    db.add(f"c1:{W2}:1:x", c, first_day=DAY0 - 900)
    gap = db.add(f"c1:{W2}:2", _series(4), days=230)  # 200 values over 230 days: days were skipped
    other = db.add(f"c9:{W2}:0", _series(5))  # a trial of another run's fold
    failed = db.add(f"c1:{W2}:5", _series(6), status="failed")
    flat = db.add(f"c1:{W2}:6", np.zeros(200))
    history = [
        _entry(W2, None, None, s3_sr=0.1),  # pull 0 of the cell: no ids, found by fold
        _entry(W1, None, None, s3_sr=0.1),  # pull 0 of ANOTHER cell
        _entry(W2, None, None, s3_sr=0.1, cross_sr=0.1),  # pull 1
        _entry(W2, gap),
        _entry(W2, 999_999),
        _entry(W2, other),
        _entry(W2, failed),
        _entry(W2, flat),
        _entry(W2, None, None),  # a batch that judged nothing
        _entry(W2, None, None, s3_sr=0.1),  # pull 8: no such fold
    ]
    out = _run(db.close(), _state(tmp_path, "c1", history), capsys=capsys)
    assert out["runs"]["judged"] == 10 and out["runs"]["used"] == 5
    assert out["runs"]["excluded"] == {"misaligned_days": 1, "missing": 2, "other_fold": 1, "not_a_done_s3": 1}
    assert out["per_split"]["w2"]["runs"] == 3 and out["per_split"]["w1"]["runs"] == 2
    assert out["excluded_pairs"] == {"overlap_under_60_days": 0, "no_variance": 2, "total": 2}
    assert out["pairs"] == 2
    assert out["per_split"]["w2"]["mean_correlation"] == pytest.approx(_corr(a, b))
    assert out["per_split"]["w1"]["mean_correlation"] == pytest.approx(_corr(_series(7), c))


def test_no_pair_is_no_rho_bar(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = Db(tmp_path / "research.db")
    ta = db.add(f"c1:{W2}:0", _series(1))
    out = _run(db.close(), _state(tmp_path, "c1", [_entry(W2, ta)]), capsys=capsys, code=1)
    assert out["rho_bar"] is None and out["mean_correlation"] is None and out["pairs"] == 0
    assert out["clipped_to_zero"] is False and "no pair" in out["note"]


def test_a_mean_above_the_range_e2_accepts_is_no_rho_bar(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    a = _series(1)
    db = Db(tmp_path / "research.db")
    ta, tb = db.add(f"c1:{W2}:0", a), db.add(f"c1:{W2}:1", a * 2.0 + 0.001)
    state = _state(tmp_path, "c1", [_entry(W2, ta), _entry(W2, tb)])
    out = _run(db.close(), state, capsys=capsys, code=1)
    assert out["mean_correlation"] == pytest.approx(1.0)
    assert out["rho_bar"] is None and out["clipped_to_zero"] is False
    assert "outside the range" in out["note"]


def test_a_file_that_is_not_a_campaign_state_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = Db(tmp_path / "research.db")
    ta = db.add(f"c1:{W2}:0", _series(1))
    path = db.close()
    flat = tmp_path / "flat.json"  # the state's fields at the top level: not what the campaign tool writes
    flat.write_bytes(json.dumps({"run_id": "c1", "history": [_entry(W2, ta)]}).encode("utf-8"))
    nameless = tmp_path / "nameless.json"
    nameless.write_bytes(json.dumps({"state": {"history": []}, "bandit": {}}).encode("utf-8"))
    no_history = tmp_path / "no-history.json"
    no_history.write_bytes(json.dumps({"state": {"run_id": "c1"}, "bandit": {}}).encode("utf-8"))
    for bad in (flat, nameless, no_history):
        with pytest.raises(SystemExit) as stop:
            MAIN(["--research-db", str(path), "--state", str(bad)])
        assert stop.value.code == 2, bad.name
    assert capsys.readouterr().out == ""


def test_the_same_run_id_twice_and_missing_paths_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = Db(tmp_path / "research.db")
    ta = db.add(f"c1:{W2}:0", _series(1))
    path = db.close()
    one = _state(tmp_path, "c1", [_entry(W2, ta)])
    (tmp_path / "old").mkdir()
    stale = _state(tmp_path / "old", "c1", [_entry(W2, ta)])
    for argv in (
        ["--research-db", str(path), "--state", str(one), "--state", str(stale)],  # one history per run id
        ["--research-db", str(path)],  # no default state file
        ["--state", str(one)],  # no default database: never the real one by accident
        ["--research-db", str(tmp_path / "absent.db"), "--state", str(one)],
        ["--research-db", str(path), "--state", str(tmp_path / "absent.json")],
    ):
        with pytest.raises(SystemExit) as stop:
            MAIN(argv)
        assert stop.value.code == 2, argv
    assert capsys.readouterr().out == ""
    assert not (tmp_path / "absent.db").exists()  # a missing database is not created
