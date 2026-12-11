"""c3prep (audit §2d-6): the weekly report reads the registered pre-check predictions into the calibration curve,
kind by kind, with the curve's numbers as explicit arguments (brain rule: no threshold is a default)."""

from __future__ import annotations

import json
import runpy
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "brain_weekly_report.py"))
section = cast(Callable[..., str], TOOL["precheck_calibration"])

RECORD = {
    "precheck_id": "t5-r1",
    "trial": False,
    "list_sha256": "22fc6b17",
    "ingredients": [{"id": "a", "eligible": False}, {"id": "b", "eligible": False}, {"id": "c", "eligible": False}],
    "judgement": None,
    "predictions": {"eligible": {"a": 0.1, "b": 0.13, "c": 0.09}, "r0": 0.005},
}


def test_the_weekly_report_shows_the_calibration_of_the_precheck_predictions(tmp_path: Path) -> None:
    (tmp_path / "precheck-t5-r1.json").write_text(json.dumps(RECORD), encoding="utf-8")
    (tmp_path / "trial-precheck-x.json").write_text(json.dumps(RECORD | {"trial": True}), encoding="utf-8")
    (tmp_path / "precheck-t5-r1.md").write_text("the report, not a record", encoding="utf-8")
    text = section(tmp_path, n_bins=10, min_count=5, max_ece_pp=10.0, min_dense_share=0.5)
    assert "사전 점검 예측의 보정" in text
    assert "eligible: 예측 3개" in text and "r0: 예측 1개" in text
    assert text.count("판정: undetermined") == 2  # four points cannot judge a curve
    assert "t5-r1" in text


def test_a_re_run_replaces_its_original_in_the_weekly_calibration(tmp_path: Path) -> None:
    """c3fix2: t5-r1b (rerun_of t5-r1) supersedes t5-r1; the report counts the re-run's four points once and names
    the superseded record."""
    (tmp_path / "precheck-t5-r1.json").write_text(json.dumps(RECORD), encoding="utf-8")
    rerun = RECORD | {"precheck_id": "t5-r1b", "rerun_of": "t5-r1"}
    (tmp_path / "precheck-t5-r1b.json").write_text(json.dumps(rerun), encoding="utf-8")
    text = section(tmp_path, n_bins=None, min_count=None, max_ece_pp=None, min_dense_share=None)
    assert "예측 4개" in text and "기록: t5-r1b," in text
    assert "t5-r1: superseded_by t5-r1b" in text


def test_without_the_curves_numbers_the_section_says_so(tmp_path: Path) -> None:
    (tmp_path / "precheck-t5-r1.json").write_text(json.dumps(RECORD), encoding="utf-8")
    text = section(tmp_path, n_bins=None, min_count=None, max_ece_pp=None, min_dense_share=None)
    assert "인자 없음" in text and "예측 4개" in text


def test_an_unreadable_precheck_record_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "precheck-bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="precheck-bad"):
        section(tmp_path, n_bins=10, min_count=5, max_ece_pp=10.0, min_dense_share=0.5)
