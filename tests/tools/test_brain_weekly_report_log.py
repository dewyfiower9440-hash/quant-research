"""H7 (c3reg step h): the weekly review writes its output to --log-file (its scheduled pythonw run has no console)."""

import json
import runpy
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "brain_weekly_report.py"


def test_the_weekly_review_appends_its_output_to_the_log_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run, out, log = tmp_path / "run", tmp_path / "out", tmp_path / "logs" / "weekly-review.log"
    run.mkdir()
    out.mkdir()
    (run / "campaign-c9.json").write_text(json.dumps({"state": {"history": [], "candidates": []}}), encoding="utf-8")
    argv = [str(TOOL), "--run", str(run), "--out", str(out), "--direction-share-min", "0.3", "--log-file", str(log)]
    monkeypatch.setattr("sys.argv", argv)
    stdout, stderr = sys.stdout, sys.stderr
    try:
        with pytest.raises(SystemExit) as done:
            runpy.run_path(str(TOOL), run_name="__main__")
    finally:
        sink = sys.stdout
        sys.stdout, sys.stderr = stdout, stderr
        if sink is not stdout:
            sink.close()
    assert int(done.value.code or 0) == 0
    lines = log.read_text(encoding="utf-8").splitlines()
    assert "start" in json.loads(lines[0])
    written = Path(lines[-1])
    assert written.parent == out and written.exists()  # the report path, as printed without --log-file


def test_the_backup_section_counts_the_backups_and_warns_under_50_gb() -> None:
    """H6 (user decision 2026-12-11): count, total size, free space; a warning below 50 GB; nothing is deleted."""
    tool = runpy.run_path(str(TOOL))
    section = tool["backup_section"]
    assert callable(section)
    files = [("research-20261212T000000Z.db", 250 * 10**6), ("research-20261219T000000Z.db", 260 * 10**6)]
    ok = str(section(files, 120 * 10**9))
    assert "파일 2개" in ok and "0.51 GB" in ok and "120.0 GB" in ok and "research-20261219" in ok
    assert "경고" not in ok
    low = str(section(files, 49 * 10**9))
    assert "경고" in low and "49.0 GB < 50 GB" in low
    assert "파일 0개" in str(section([], 60 * 10**9))


def test_the_weekly_review_shows_the_backups_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run, out, backups = tmp_path / "run", tmp_path / "out", tmp_path / "backups"
    for d in (run, out, backups):
        d.mkdir()
    (backups / "research-20261212T000000Z.db").write_bytes(b"x" * 1000)
    (backups / "catalog-before-x.db").write_bytes(b"not a research backup")
    argv = [str(TOOL), "--run", str(run), "--out", str(out), "--direction-share-min", "0.3", "--backups", str(backups)]
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(TOOL), run_name="__main__")
    assert int(done.value.code or 0) == 0
    report = next(out.glob("*.md")).read_text(encoding="utf-8")
    assert "## research.db 백업" in report and "파일 1개" in report


def test_the_report_and_the_weekly_review_show_no_cross_apart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P1a item E: a below_bar batch shows its sub-reason in the campaign report's cause cell and in the weekly
    review's cause distribution; an entry saved before the key existed (c1 / c2 / c3) is read from its summary."""
    from quant_research.search.campaign import BatchSummary, CampaignState, Cell

    no_cross = BatchSummary(30, 20, 5, 3, 0.08, 0.10, 0.02, 0.6, 0.05, ())  # a positive own S3, no cross run
    mismatch = BatchSummary(30, 20, 5, 3, 0.08, 0.10, 0.02, 0.6, 0.05, (), cross_sr=-0.01, pooled_sr=0.02)
    cell = Cell("trend", "4h", 100, "w2")
    state = CampaignState.new("c9", [cell], max_pulls=9)
    state.record(cell, "below_bar", no_cross, reward=0.0)
    state.record(cell, "below_bar", no_cross, reward=0.0)
    state.record(cell, "below_bar", mismatch, reward=0.0)
    state.record(cell, "no_signal", BatchSummary(30, 0, 0, 0, None, None, None, None, None, ()), reward=0.0)
    del state.history[0]["below_bar_reason"]  # an entry saved before the key existed

    cause_cell = runpy.run_path(str(TOOL.parent / "run_campaign.py"))["cause_cell"]
    assert callable(cause_cell)
    assert [str(cause_cell(h)) for h in state.history] == [
        "below_bar(no_cross)",
        "below_bar(no_cross)",
        "below_bar(sign_mismatch)",
        "no_signal",
    ]

    run, out = tmp_path / "run", tmp_path / "out"
    run.mkdir()
    out.mkdir()
    (run / "campaign-c9.json").write_text(json.dumps({"state": state.to_json()}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", [str(TOOL), "--run", str(run), "--out", str(out), "--direction-share-min", "0.3"])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(TOOL), run_name="__main__")
    assert int(done.value.code or 0) == 0
    report = next(out.glob("*.md")).read_text(encoding="utf-8")
    assert "below_bar(no_cross) 2" in report and "below_bar(sign_mismatch) 1" in report and "no_signal 1" in report
