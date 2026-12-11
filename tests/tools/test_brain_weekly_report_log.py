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
