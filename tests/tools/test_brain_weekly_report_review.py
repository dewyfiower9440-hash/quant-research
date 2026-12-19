"""ADR-084 self-review metrics in the weekly report (powerplan P4b-1, step 5): usage from the campaign's start N,
the source closing table (the campaign tick's functions, the same information barrier), the incomplete families and
the previous campaigns' data_missing / no_cross / infeasible counts only."""

from __future__ import annotations

import json
import runpy
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from quant_research.search.campaign import CampaignState, Cell
from quant_research.search.campaign_runner import CampaignConfig, pooled_n
from quant_research.strategy.templates import ALL_FAMILIES

TOOL_PATH = Path(__file__).resolve().parents[2] / "tools" / "brain_weekly_report.py"
TOOL = runpy.run_path(str(TOOL_PATH))
campaign_review = cast(Callable[[Path, Path | None], str], TOOL["campaign_review"])
cause_comparison = cast(Callable[[Path], str], TOOL["cause_comparison"])
SOURCES = ("price_volume", "perp_spot_gap", "positioning", "order_flow")


def _cells() -> list[Cell]:
    return [Cell(f, "4h", 100, "w2") for f in ALL_FAMILIES]


def _write_state(run: Path, run_id: str, *, candidate: str | None = None, n_cap: int = 400) -> CampaignState:
    config = CampaignConfig(space_version=5, n_cap=n_cap)
    state = CampaignState.new(run_id, _cells(), max_pulls=3)
    state.settings = json.loads(
        json.dumps({"grid": [c.key for c in _cells()], "grid_mode": "cli", "max_pulls": 3, "config": config.identity()})
    )
    for i, cell in enumerate(_cells()):
        cause = "candidate" if cell.family == candidate else "no_signal"
        summary: dict[str, object] = {"s3_sr": 0.5}
        if cause == "candidate":
            summary = {"s3_sr": 1.5, "s3_trial_id": 900 + i}
            state.candidates.append(cell.key)
        state.history.append({"cell": cell.key, "cause": cause, "reward": 0.0, "summary": summary})
        state.pulls[cell.key] = 1
        state.retired.append(cell.key)
    (run / f"campaign-{run_id}.json").write_text(json.dumps({"state": state.to_json(), "bandit": {}}), encoding="utf-8")
    return state


def _research_db(path: Path, run_id: str) -> Path:
    conn = sqlite3.connect(path)
    conn.execute("create table trial (trial_id integer primary key, fold text, finished_ns integer)")
    for i, cell in enumerate(_cells()):
        conn.execute("insert into trial values (?, ?, ?)", (i + 1, f"{run_id}:{cell.key}:1", 100 + i))
    for i in range(len(_cells())):
        conn.execute("insert into trial values (?, ?, ?)", (900 + i, "candidate", 10_000))
    conn.commit()
    conn.close()
    return path


def test_the_review_gives_the_usage_from_the_campaign_s_start_n(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    state = _write_state(run, "c9")
    start, now = pooled_n([], {}), pooled_n(state.history, {})
    text = campaign_review(run, _research_db(tmp_path / "research.db", "c9"))
    assert f"{(now - start) / (400 - start):.3f}" in text
    assert f"시작 {start}" in text


def test_the_review_lists_the_closed_sources_and_the_incomplete_families(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    _write_state(run, "c9")
    text = campaign_review(run, _research_db(tmp_path / "research.db", "c9"))
    assert "review" in text  # every family ended: three testable sources closed
    assert all(s in text for s in SOURCES)
    assert "spot_basis" in text and "taker_flow" in text and "oi_positioning" in text  # incomplete / partial


@pytest.mark.parametrize(("over", "stop"), [(0, False), (-1, True)])
def test_the_n_cap_stop_follows_the_runner_s_rule_at_the_boundary(tmp_path: Path, over: int, stop: bool) -> None:
    """Review item 4: the runner stops when the next batch's pooled N (`pooled_n`, which already holds the next
    batch's 2) passes the cap (`campaign_runner.run_campaign`): N == cap goes on, cap = N - 1 stops."""
    run = tmp_path / "run"
    run.mkdir()
    probe = _write_state(run, "c9")
    now = pooled_n(probe.history, {})  # 14 judged S3 + the next batch's 2
    assert now == 16
    _write_state(run, "c9", n_cap=now + over)
    text = campaign_review(run, _research_db(tmp_path / "research.db", "c9"))
    assert ("판정: stop" in text) is stop


def test_with_an_r0_candidate_the_review_gives_no_family_or_source_table(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    _write_state(run, "c9", candidate="momentum")
    text = campaign_review(run, _research_db(tmp_path / "research.db", "c9"))
    table = text.split("시험 불완전")[0]  # the incomplete list is a code fact, printed whatever the candidates
    assert "정보 차단" in table
    assert not [s for s in SOURCES if s in table]
    assert "| momentum |" not in table and "| trend |" not in table


def test_without_a_research_db_the_closing_is_left_out_and_the_usage_stays(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    _write_state(run, "c9")
    text = campaign_review(run, None)
    assert "research.db" in text and "사용률" in text
    assert "price_volume" not in text.split("시험 불완전")[0]


def test_an_unreadable_or_bare_state_file_is_named_and_skipped(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    (run / "campaign-c8.json").write_text(json.dumps({"state": {"history": [], "candidates": []}}), encoding="utf-8")
    text = campaign_review(run, None)
    assert "campaign-c8" in text and "생략" in text


def test_the_cause_comparison_gives_only_data_missing_no_cross_and_infeasible(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    state = CampaignState.new("c7", _cells(), max_pulls=3)
    state.history = [
        {"cell": "trend@4h|top100|w2", "cause": "data_missing", "summary": {}},
        {"cell": "trend@4h|top100|w1", "cause": "below_bar", "below_bar_reason": "no_cross", "summary": {}},
        {"cell": "trend@1d|top100|w1", "cause": "below_bar", "below_bar_reason": "pooled_below", "summary": {}},
        {"cell": "trend@1d|top100|w2", "cause": "sparse", "summary": {}},
        {"cell": "momentum@1d|top100|w2", "cause": "candidate", "summary": {"s3_sr": 2.0}},
    ]
    (run / "campaign-c7.json").write_text(json.dumps({"state": state.to_json()}), encoding="utf-8")
    text = cause_comparison(run)
    assert "| campaign-c7 | 1 | 1 | 0 |" in text
    for word in ("below_bar", "pooled_below", "sparse", "candidate", "momentum", "s3_sr"):
        assert word not in text


def test_the_weekly_report_carries_the_review_sections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run, out = tmp_path / "run", tmp_path / "out"
    run.mkdir()
    out.mkdir()
    _write_state(run, "c9")
    db = _research_db(tmp_path / "research.db", "c9")
    argv = [
        str(TOOL_PATH),
        "--run",
        str(run),
        "--out",
        str(out),
        "--direction-share-min",
        "0.3",
        "--research-db",
        str(db),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(TOOL_PATH), run_name="__main__")
    assert int(done.value.code or 0) == 0
    report = next(p for p in out.glob("*.md")).read_text(encoding="utf-8")
    assert "캠페인 복기 지표" in report and "직전 캠페인 원인 대조" in report
