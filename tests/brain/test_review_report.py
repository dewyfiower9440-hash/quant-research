from datetime import UTC, datetime
from pathlib import Path

import pytest

from quant_research.brain.failure_types import Finding
from quant_research.brain.review_report import (
    CampaignView,
    MeasurementView,
    build_report,
    primary_counts,
    recurring,
    write_copy,
)


def test_running_measurement_shows_no_report_and_complete_one_does() -> None:
    text = build_report(
        week="2026-W49",
        campaigns=[CampaignView("campaign-c2", 384, 0, {"unstable": 200}, {"unstable": 200})],
        measurements=[
            MeasurementView("funnel-power-3.jsonl", 100, 960, 0, 11.4, False, "x.md"),
            MeasurementView("funnel-power-2.jsonl", 1809, 1809, 0, 9.0, True, "funnel-power-2.md"),
            MeasurementView("funnel-power.jsonl", 1849, None, 0, 14.1, False, "funnel-power.md"),
        ],
        recurring_types=[],
        generated=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert "| funnel-power-3.jsonl | 100/960 | 0 | 11.4 | 진행 중 | - |" in text
    assert "| funnel-power-2.jsonl | 1809/1809 | 0 | 9.0 | 완료 | funnel-power-2.md |" in text
    assert "| funnel-power.jsonl | 1849 | 0 | 14.1 | 목표 미등록 | - |" in text
    assert "AI는 이 문서를 입력으로 쓰지 않는다" in text
    assert "2026-12-01 00:00 UTC" in text


def test_recurring_and_primary_counts() -> None:
    assert recurring({"a": 3, "b": 1, "c": 2}, {"a": 1, "c": 5}) == [
        recurring({"a": 3}, {"a": 1})[0],
        recurring({"c": 2}, {"c": 5})[0],
    ]
    f = [[Finding("weak_signal", "")], [Finding("weak_signal", ""), Finding("capacity", "")], []]
    assert primary_counts(f) == {"weak_signal": 2}


def test_write_copy_writes_one_file(tmp_path: Path) -> None:
    p = write_copy("# x", tmp_path / "vault", week="2026-W49")
    assert p.name == "2026-W49-research-review.md"
    assert p.read_text(encoding="utf-8") == "# x"
    assert [q.name for q in (tmp_path / "vault").iterdir()] == [p.name]


@pytest.mark.parametrize("week", ["", "../2026-W49", "..", "a/b", "a\\b", "2026-W49/..", "C:\\x", "/abs"])
def test_write_copy_refuses_path_characters_in_the_week(tmp_path: Path, week: str) -> None:
    dest = tmp_path / "vault"
    with pytest.raises(ValueError, match="week"):
        write_copy("# x", dest, week=week)
    assert not dest.exists()  # refused before anything is created


def test_write_copy_accepts_plain_week_labels(tmp_path: Path) -> None:
    for week in ("2026-W49", "2026-12-01", "w49.v2"):
        assert write_copy("# x", tmp_path, week=week).parent == tmp_path
