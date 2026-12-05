"""D2 joint calendar (ADR-065): R30/H60 blocks after the T0 epoch-1 boundaries, appended as bulk epoch 3 and
T0 epoch 2 (INSERT only), registered only while no holdout query exists."""

from __future__ import annotations

import json
import runpy
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from quant_research.catalog import calendar as cal
from quant_research.catalog.bootstrap import T0_DATASETS, T0_START_NS, bootstrap
from quant_research.catalog.epochs import EPOCH2_WINDOWS
from quant_research.catalog.store import Catalog, CatalogError, Dataset, LagPolicy, SealEpoch
from quant_research.data.access import PointInTime, SealViolationError

DAY = 86_400 * 10**9


def _ns(y: int, m: int, d: int = 1) -> int:
    return int(datetime(y, m, d, tzinfo=UTC).timestamp()) * 10**9


def _utc(ns: int) -> str:
    return datetime.fromtimestamp(ns // 10**9, tz=UTC).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def catalog(tmp_path: Path) -> Iterator[Catalog]:
    c = Catalog.open(tmp_path / "catalog.db")
    bootstrap(c)  # the T0 datasets on epoch 1 and every bulk dataset on epoch 2, like the operational catalog
    yield c
    c.close()


def _bulk_ids(c: Catalog) -> list[str]:
    t0 = {d.dataset_id for d in T0_DATASETS}
    rows = c.conn.execute("select distinct dataset_id from seal_policy order by 1").fetchall()
    return [str(r[0]) for r in rows if str(r[0]) not in t0]


def test_t0_start_is_the_bootstrap_constant_at_10_21_50z() -> None:
    assert cal.JOINT_T0_NS == T0_START_NS
    assert _utc(cal.JOINT_T0_NS) == "2026-11-08 10:21:50"  # ADR-011 wrote "about 10:05"


def test_joint_blocks_are_the_registered_r30_h60_table() -> None:
    blocks = cal.joint_blocks()
    t = cal.JOINT_T0_NS
    assert len(blocks) == 22
    assert [b.role for b in blocks] == ["research", "holdout_fwd"] * 11
    assert (blocks[0].from_ns, blocks[0].to_ns) == (t, t + 60 * DAY)  # T0 epoch 1 research
    assert (blocks[1].from_ns, blocks[1].to_ns) == (t + 60 * DAY, t + 90 * DAY)  # T0 epoch 1 holdout
    for i in range(1, 11):
        r, h = blocks[2 * i], blocks[2 * i + 1]
        start = t + (90 * i) * DAY
        assert (r.from_ns, r.to_ns, h.from_ns, h.to_ns) == (start, start + 30 * DAY, start + 30 * DAY, start + 90 * DAY)
    for a, b in pairwise(blocks):
        assert a.to_ns == b.from_ns  # contiguous, no gap, no overlap
    assert _utc(blocks[-2].to_ns) == "2029-05-26 10:21:50"  # research_until
    assert _utc(blocks[-1].to_ns) == "2029-07-25 10:21:50"  # holdout_until
    assert cal.holdout_days(blocks) == 630
    assert _utc(cal.holdout_reached_ns(blocks, 600)) == "2029-06-25 10:21:50"


def test_joint_blocks_refuse_non_positive_lengths() -> None:
    with pytest.raises(CatalogError, match="positive"):
        cal.joint_blocks(research_days=0)
    with pytest.raises(CatalogError, match="never reach"):
        cal.holdout_reached_ns(cal.joint_blocks(), 631)


def test_plan_moves_bulk_epoch_2_to_3_and_t0_epoch_1_to_2(catalog: Catalog) -> None:
    regs = cal.plan_registration(catalog)
    bulk = _bulk_ids(catalog)
    by_ds = {r.epoch.dataset_id: r for r in regs}
    assert len(bulk) == 13 and len(regs) == 13 + 16
    for ds in bulk:
        r = by_ds[ds]
        assert r.epoch.epoch == 3 and r.windows == (*EPOCH2_WINDOWS, *cal.joint_blocks())
        assert r.epoch.rationale.startswith("ADR-065")
    for d in T0_DATASETS:
        r = by_ds[d.dataset_id]
        assert r.epoch.epoch == 2 and r.windows == cal.joint_blocks()
    assert cal.row_counts(regs) == (29, 13 * 26 + 16 * 22)  # 29 policies, 690 windows
    assert catalog.seal(bulk[0]).epoch == 2  # planning writes nothing


def test_registration_appends_rows_and_leaves_every_existing_row_as_it_was(catalog: Catalog) -> None:
    keys = cal.existing_keys(catalog)
    before = cal.seal_rows_digest(catalog, keys)
    counts = cal.seal_row_counts(catalog)
    moved = cal.apply_registration(catalog, cal.plan_registration(catalog))
    assert len(moved) == 29
    assert cal.seal_rows_digest(catalog, keys) == before
    assert cal.seal_row_counts(catalog) == (counts[0] + 29, counts[1] + 690)
    assert cal.plan_registration(catalog) == []  # a rerun has nothing to do
    assert cal.apply_registration(catalog, []) == []


def test_bulk_research_windows_keep_w1_w2_and_add_only_the_joint_research_blocks(catalog: Catalog) -> None:
    ds = _bulk_ids(catalog)[0]
    old = catalog.research_windows(ds)
    cal.apply_registration(catalog, cal.plan_registration(catalog))
    new = catalog.research_windows(ds)
    assert new[:2] == old == [(_ns(2020, 1), _ns(2023, 1)), (_ns(2024, 12), _ns(2026, 7))]
    assert new[2:] == [(b.from_ns, b.to_ns) for b in cal.joint_blocks() if b.role == "research"]


def test_t0_epoch_2_keeps_the_epoch_1_boundaries_as_its_first_block(catalog: Catalog) -> None:
    ds = T0_DATASETS[0].dataset_id
    e1 = catalog.seal(ds)
    cal.apply_registration(catalog, cal.plan_registration(catalog))
    assert catalog.research_windows(ds)[0] == (cal.JOINT_T0_NS, e1.research_until_ns)
    blocks = cal.joint_blocks()
    assert blocks[1].to_ns == e1.holdout_until_ns


def test_an_explicit_dataset_list_registers_only_those_and_refuses_unknown_shapes(catalog: Catalog) -> None:
    ds = _bulk_ids(catalog)[0]
    regs = cal.plan_registration(catalog, datasets=[ds])
    assert [r.epoch.dataset_id for r in regs] == [ds]
    catalog.register_dataset(Dataset("x.odd", "external", "snapshot", None, "t"))
    catalog.add_lag_policy(LagPolicy("x.odd", 0, "t"))
    catalog.add_seal_epoch(SealEpoch("x.odd", 1, _ns(2026, 1), _ns(2026, 2), "something else"))
    with pytest.raises(CatalogError, match=r"x\.odd"):
        cal.plan_registration(catalog, datasets=["x.odd"])
    assert cal.plan_registration(catalog) != []  # the default selection skips shapes it does not know


def test_a_lost_race_is_accepted_only_when_the_epoch_now_exists(catalog: Catalog) -> None:
    regs = cal.plan_registration(catalog)
    cal.apply_registration(catalog, regs[:1])
    assert cal.apply_registration(catalog, regs[:2]) == [regs[1].epoch.dataset_id]  # first one: already there


def test_an_error_that_is_not_a_lost_race_propagates(catalog: Catalog) -> None:
    r = cal.plan_registration(catalog)[0]
    skipped = cal.Registration(
        SealEpoch(r.epoch.dataset_id, r.epoch.epoch + 1, r.epoch.research_until_ns, r.epoch.holdout_until_ns, "x"),
        r.windows,
    )
    with pytest.raises(CatalogError):
        cal.apply_registration(catalog, [skipped])  # epoch 4 before 3: refused, and epoch 3 does not exist
    assert cal.seal_row_counts(catalog) == (42, 52)


def test_registration_opens_a_current_catalog_without_migrating_it(tmp_path: Path) -> None:
    path = tmp_path / "catalog.db"
    Catalog.open(path).close()
    c = cal.open_for_registration(path)
    c.close()
    conn = sqlite3.connect(path)
    conn.execute("pragma user_version = 9")  # a migration newer than this catalog
    conn.close()
    with pytest.raises(CatalogError, match="schema"):
        cal.open_for_registration(path)
    conn = sqlite3.connect(path)
    assert conn.execute("pragma user_version").fetchone()[0] == 9  # refused, not migrated
    conn.close()


def _validator_db(path: Path, *, used: int = 0, access: int = 0, verdicts: int = 0) -> Path:
    conn = sqlite3.connect(path)
    conn.execute("create table query_budget (epoch integer primary key, k integer, used integer)")
    conn.execute("create table holdout_access_log (seq integer primary key)")
    conn.execute("create table verdict (verdict_id integer primary key)")
    conn.execute("insert into query_budget values (2, 20, ?)", (used,))
    conn.executemany("insert into holdout_access_log default values", [()] * access)
    conn.executemany("insert into verdict default values", [()] * verdicts)
    conn.commit()
    conn.close()
    return path


def test_holdout_queries_are_counted_read_only_and_a_missing_validator_db_is_zero(tmp_path: Path) -> None:
    assert cal.holdout_query_counts(tmp_path / "missing.db") == {"used": 0, "access_log": 0, "verdicts": 0}
    path = _validator_db(tmp_path / "v.db", used=1, access=2, verdicts=1)
    assert cal.holdout_query_counts(path) == {"used": 1, "access_log": 2, "verdicts": 1}
    cal.require_no_queries({"used": 0, "access_log": 0, "verdicts": 0})
    for key in ("used", "access_log", "verdicts"):
        counts = {"used": 0, "access_log": 0, "verdicts": 0} | {key: 1}
        with pytest.raises(CatalogError, match="holdout"):
            cal.require_no_queries(counts)


def test_backup_is_a_byte_checked_copy_with_the_same_seal_rows(catalog: Catalog, tmp_path: Path) -> None:
    dest = tmp_path / "backup" / "catalog-pre-d2.db"
    info = cal.backup_catalog(catalog, dest)
    assert info.path == dest and info.size == dest.stat().st_size and len(info.sha256) == 64
    copy = Catalog(sqlite3.connect(f"file:{dest.as_posix()}?mode=ro", uri=True))
    try:
        keys = cal.existing_keys(catalog)
        assert cal.seal_rows_digest(copy, keys) == cal.seal_rows_digest(catalog, keys)
    finally:
        copy.close()
    with pytest.raises(CatalogError, match="exists"):
        cal.backup_catalog(catalog, dest)  # never overwrite a backup


def test_catalog_activity_reports_files_and_latest_writes(catalog: Catalog, tmp_path: Path) -> None:
    act = cal.catalog_activity(catalog, tmp_path / "catalog.db")
    assert set(act) >= {"db_mtime_utc", "wal_mtime_utc", "bulk_file_last_fetch_utc", "gap_last_recorded_utc"}


def _run_tool(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str]
) -> tuple[int, dict[str, object]]:
    tool = Path(__file__).resolve().parents[2] / "tools" / "register_joint_calendar.py"
    monkeypatch.setattr("sys.argv", [str(tool), *args])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(tool), run_name="__main__")
    out = cast(dict[str, object], json.loads(capsys.readouterr().out))
    return int(cast(int, done.value.code)), out


def test_the_tool_dry_run_writes_nothing_and_apply_passes_every_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    (tmp_path / "meta").mkdir()
    c = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(c)
    keys, digest = cal.existing_keys(c), cal.seal_rows_digest(c, cal.existing_keys(c))
    c.close()
    code, dry = _run_tool(monkeypatch, capsys, [])
    assert code == 0 and dry["applied"] is False and dry["would_append"] == [29, 690]
    assert dry["holdout_600_reached"] == "2029-06-25T10:21:50Z" and dry["queries"] == {
        "used": 0,
        "access_log": 0,
        "verdicts": 0,
    }
    assert not (tmp_path / "backup").exists()
    c = Catalog.open(tmp_path / "meta" / "catalog.db")
    assert cal.seal_rows_digest(c, keys) == digest and cal.seal_row_counts(c) == (42, 52)  # dry run wrote nothing
    c.close()
    tool = Path(__file__).resolve().parents[2] / "tools" / "register_joint_calendar.py"
    monkeypatch.setattr("sys.argv", [str(tool), "--apply"])
    with pytest.raises(SystemExit) as refused:  # --apply without the download confirmation: argparse error
        runpy.run_path(str(tool), run_name="__main__")
    assert refused.value.code == 2 and "--downloads-stopped" in capsys.readouterr().err
    code, done = _run_tool(monkeypatch, capsys, ["--apply", "--downloads-stopped"])
    checks = cast(dict[str, bool], done["checks"])
    assert code == 0 and all(checks.values()) and len(checks) == 5
    backup = cast(dict[str, object], done["backup"])
    assert Path(str(backup["path"])).exists() and done["rows_after"] == [42 + 29, 52 + 690]


def test_the_tool_refuses_to_apply_after_a_holdout_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    (tmp_path / "meta").mkdir()
    Catalog.open(tmp_path / "meta" / "catalog.db").close()
    _validator_db(tmp_path / "meta" / "validator.db", used=1)
    tool = Path(__file__).resolve().parents[2] / "tools" / "register_joint_calendar.py"
    monkeypatch.setattr("sys.argv", [str(tool), "--apply", "--downloads-stopped"])
    with pytest.raises(CatalogError, match="holdout"):
        runpy.run_path(str(tool), run_name="__main__")
    assert not (tmp_path / "backup").exists()


@pytest.fixture(scope="module")
def registered(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Catalog]:
    c = Catalog.open(tmp_path_factory.mktemp("prop") / "catalog.db")
    bootstrap(c)
    cal.apply_registration(c, cal.plan_registration(c))
    yield c
    c.close()


def _readable(t: int, *, bulk: bool) -> bool:
    """Expected from the ADR texts, not from the catalog: the bulk epoch-2 research windows (bulk only) and the
    joint research blocks; never the H_fwd-A, the embargo [2026-11-01, T0_START) or a joint holdout block."""
    if bulk and (_ns(2020, 1) <= t < _ns(2023, 1) or _ns(2024, 12) <= t < _ns(2026, 7)):
        return True
    t0 = cal.JOINT_T0_NS
    if t0 <= t < t0 + 60 * DAY:
        return True
    k, offset = divmod(t - (t0 + 90 * DAY), 90 * DAY)
    return t >= t0 + 90 * DAY and k < 10 and offset < 30 * DAY


@settings(max_examples=400, deadline=None)
@given(t=st.integers(min_value=_ns(2026, 6, 1), max_value=cal.JOINT_T0_NS + 1000 * DAY))
def test_research_reads_a_time_only_inside_a_research_block(registered: Catalog, t: int) -> None:
    pit = PointInTime(registered, role="research")
    for ds, bulk in ((_bulk_ids(registered)[0], True), (T0_DATASETS[0].dataset_id, False)):
        if _readable(t, bulk=bulk):
            pit.check_span(ds, t, t)
        else:
            with pytest.raises(SealViolationError):
                pit.check_span(ds, t, t)


@pytest.mark.parametrize(
    "t",
    [
        _ns(2026, 11, 1),  # embargo start
        cal.JOINT_T0_NS - 1,  # embargo end
        cal.JOINT_T0_NS + 60 * DAY,  # T0 epoch-1 holdout start
        cal.JOINT_T0_NS + 990 * DAY - 1,  # last holdout block end
    ],
)
def test_embargo_and_holdout_edges_are_refused(registered: Catalog, t: int) -> None:
    pit = PointInTime(registered, role="research")
    with pytest.raises(SealViolationError):
        pit.check_span(_bulk_ids(registered)[0], t, t)


# --- ADR-063: the data expansion datasets, registered once onto the joint calendar ---------------------------------


def _calendared(path: Path) -> Catalog:
    """A catalog like the operational one after ADR-065: bootstrap, then the joint calendar."""
    c = Catalog.open(path)
    bootstrap(c)
    cal.apply_registration(c, cal.plan_registration(c))
    return c


def test_expansion_puts_every_adr_063_dataset_on_the_joint_calendar(tmp_path: Path) -> None:
    c = _calendared(tmp_path / "catalog.db")
    ids = cal.expansion_ids()
    assert len(ids) == 22 and len(set(ids)) == 22
    rows = cal.catalog_row_counts(c)
    result = cal.register_expansion(c)
    assert (result.datasets_added, result.lag_policies_added, result.seal_epochs_added) == (22, 22, 44)
    assert sorted(result.moved_to_calendar) == sorted(ids)
    added = {k: cal.catalog_row_counts(c)[k] - rows[k] for k in rows}
    assert (
        added
        == cal.expected_expansion_rows(22)
        == {
            "dataset": 22,
            "lag_policy": 22,
            "seal_policy": 66,
            "seal_window": 22 * 4 + 22 * 26,
        }
    )
    research = [(b.from_ns, b.to_ns) for b in cal.joint_blocks() if b.role == "research"]
    for ds in ids:
        seal = c.seal(ds)
        assert seal.epoch == 3 and seal.rationale == cal.BULK_RATIONALE
        assert c.research_windows(ds) == [(_ns(2020, 1), _ns(2023, 1)), (_ns(2024, 12), _ns(2026, 7)), *research]
    c.close()


def test_expansion_leaves_every_existing_row_alone_and_a_rerun_adds_nothing(tmp_path: Path) -> None:
    c = _calendared(tmp_path / "catalog.db")
    keys = cal.existing_keys(c)
    digest = cal.seal_rows_digest(c, keys)
    before = cal.catalog_row_counts(c)
    assert cal.pending_expansion(c) == cal.expansion_ids()
    cal.register_expansion(c)
    assert cal.seal_rows_digest(c, keys) == digest
    assert cal.pending_expansion(c) == []
    after = cal.catalog_row_counts(c)
    again = cal.register_expansion(c)
    assert (again.datasets_added, again.lag_policies_added, again.seal_epochs_added) == (0, 0, 0)
    assert again.moved_to_calendar == () and cal.catalog_row_counts(c) == after
    checks = cal.expansion_checks(
        c, keys=keys, digest=digest, before=before, expected=cal.expected_expansion_rows(22), queries={"used": 0}
    )
    assert checks and all(checks.values())
    c.close()


def test_expansion_checks_fail_on_a_changed_row_count_or_a_holdout_query(tmp_path: Path) -> None:
    c = _calendared(tmp_path / "catalog.db")
    keys = cal.existing_keys(c)
    digest = cal.seal_rows_digest(c, keys)
    before = cal.catalog_row_counts(c)
    cal.register_expansion(c)
    full = cal.expected_expansion_rows(22)
    ok = cal.expansion_checks(c, keys=keys, digest=digest, before=before, expected=full, queries={"used": 0})
    assert all(ok.values())
    queried = cal.expansion_checks(c, keys=keys, digest=digest, before=before, expected=full, queries={"used": 1})
    assert queried["still_no_queries"] is False
    short = cal.expected_expansion_rows(21)
    fewer = cal.expansion_checks(c, keys=keys, digest=digest, before=before, expected=short, queries={})
    assert fewer["rows_added"] is False  # one dataset more was added than the plan expected
    c.close()


def test_a_registration_cut_off_half_way_is_counted_for_what_it_still_lacks(tmp_path: Path) -> None:
    """Review finding: `bootstrap_expansion_1` commits insert by insert, so an interrupted --apply can leave a
    dataset row without its lag and seal rows; the rerun completes it and the checks must count it as expected."""
    from quant_research.catalog.bootstrap import EXPANSION_1_DATASETS

    c = _calendared(tmp_path / "catalog.db")
    c.register_dataset(EXPANSION_1_DATASETS[0])  # the dataset row only: lag and seals missing
    keys = cal.existing_keys(c)
    digest = cal.seal_rows_digest(c, keys)
    before = cal.catalog_row_counts(c)
    todo = cal.expansion_todo(c)
    assert todo == {**cal.expected_expansion_rows(22), "dataset": 21} and len(cal.pending_expansion(c)) == 21
    cal.register_expansion(c)
    checks = cal.expansion_checks(c, keys=keys, digest=digest, before=before, expected=todo, queries={"used": 0})
    assert all(checks.values())
    assert cal.expansion_todo(c) == dict.fromkeys(cal.ROW_TABLES, 0)
    c.close()


def _run_expansion_tool(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str]
) -> tuple[int, dict[str, object]]:
    tool = Path(__file__).resolve().parents[2] / "tools" / "register_expansion_1.py"
    monkeypatch.setattr("sys.argv", [str(tool), *args])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(tool), run_name="__main__")
    out = cast(dict[str, object], json.loads(capsys.readouterr().out))
    return int(cast(int, done.value.code)), out


def test_the_expansion_tool_dry_run_writes_nothing_and_apply_passes_every_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    (tmp_path / "meta").mkdir()
    db = tmp_path / "meta" / "catalog.db"
    c = _calendared(db)
    keys, digest, rows = cal.existing_keys(c), cal.seal_rows_digest(c, cal.existing_keys(c)), cal.catalog_row_counts(c)
    c.close()
    code, dry = _run_expansion_tool(monkeypatch, capsys, [])
    assert code == 0 and dry["applied"] is False
    assert dry["would_add"] == cal.expected_expansion_rows(22) and dry["pending"] == cal.expansion_ids()
    assert all(cast(dict[str, bool], dry["checks"]).values())  # the checks ran on the throwaway copy
    datasets = cast(dict[str, dict[str, object]], dry["datasets"])
    assert set(datasets) == set(cal.expansion_ids()) and datasets["defillama.stablecoins_1d"]["lag_hours"] == 48.0
    assert not (tmp_path / "backup").exists()
    c = Catalog.open(db)
    assert cal.seal_rows_digest(c, keys) == digest and cal.catalog_row_counts(c) == rows  # the dry run wrote nothing
    assert cal.pending_expansion(c) == cal.expansion_ids()
    c.close()
    tool = Path(__file__).resolve().parents[2] / "tools" / "register_expansion_1.py"
    monkeypatch.setattr("sys.argv", [str(tool), "--apply"])
    with pytest.raises(SystemExit) as refused:  # --apply without the download confirmation: argparse error
        runpy.run_path(str(tool), run_name="__main__")
    assert refused.value.code == 2 and "--downloads-stopped" in capsys.readouterr().err
    code, done = _run_expansion_tool(monkeypatch, capsys, ["--apply", "--downloads-stopped"])
    checks = cast(dict[str, bool], done["checks"])
    assert code == 0 and done["applied"] is True and all(checks.values()) and len(checks) == 5
    assert Path(str(cast(dict[str, object], done["backup"])["path"])).exists()
    code, rerun = _run_expansion_tool(monkeypatch, capsys, [])  # afterwards a dry run has nothing to add
    assert code == 0 and rerun["pending"] == [] and set(cast(dict[str, int], rerun["would_add"]).values()) == {0}


def test_the_expansion_tool_refuses_to_apply_after_a_holdout_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    (tmp_path / "meta").mkdir()
    _calendared(tmp_path / "meta" / "catalog.db").close()
    _validator_db(tmp_path / "meta" / "validator.db", used=1)
    tool = Path(__file__).resolve().parents[2] / "tools" / "register_expansion_1.py"
    monkeypatch.setattr("sys.argv", [str(tool), "--apply", "--downloads-stopped"])
    with pytest.raises(CatalogError, match="holdout"):
        runpy.run_path(str(tool), run_name="__main__")
    assert not (tmp_path / "backup").exists()
