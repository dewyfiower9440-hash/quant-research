"""`tools/submit_candidates.py` (univ3b): the hand-run way into the validator outbox asks the same question as the
campaign tick. Only a campaign that searched on the universe the validator judges on may submit."""

from __future__ import annotations

import json
import runpy
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from quant_research.search.campaign import CampaignState
from quant_research.validator.process import VALIDATOR_UNIVERSE, submit_problem

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "submit_candidates.py"))
MAIN = cast(Callable[[], int], TOOL["main"])
assert isinstance(MAIN, types.FunctionType)


def _campaign(root: Path, run_id: str, config: dict[str, object]) -> None:
    state = CampaignState(run_id, 3, ["cell"])
    state.settings = {"config": config}
    state.history = [{"cause": "candidate", "summary": {"s3_trial_id": 7}}]
    (root / "run").mkdir(parents=True, exist_ok=True)
    (root / "run" / f"campaign-{run_id}.json").write_text(json.dumps({"state": state.to_json()}), encoding="utf-8")


def _run(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *argv: str
) -> tuple[int, dict[str, object]]:
    monkeypatch.setenv("DATA_ROOT", str(root))
    monkeypatch.setattr(sys, "argv", ["submit_candidates.py", *argv])
    code = MAIN()
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_the_validator_judges_on_v3_and_only_a_v3_search_may_submit() -> None:
    assert VALIDATOR_UNIVERSE == "v3"
    assert submit_problem("v3") is None
    for other in ("v1", "v2", "v9"):
        why = submit_problem(other)
        assert why is not None and other in why and "not submitted" in why


@pytest.mark.parametrize("config", [{}, {"universe": "v2"}])
def test_a_campaign_of_another_universe_is_refused_before_research_db_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], config: dict[str, object]
) -> None:
    """A v1 campaign's identity names no universe. Neither it nor a v2 one reaches the outbox, a dry run included:
    the validator would judge the candidate on v3 members it was not found on."""
    _campaign(tmp_path, "cx", config)
    for argv in (("--run-id", "cx"), ("--run-id", "cx", "--dry-run")):
        code, out = _run(tmp_path, monkeypatch, capsys, *argv)
        assert code == 3 and "not submitted" in str(out["refused"])
    assert not (tmp_path / "meta").exists() and not (tmp_path / "run" / "research.lock").exists()


def test_a_v3_campaign_s_dry_run_lists_its_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _campaign(tmp_path, "cy", {"universe": "v3"})
    code, out = _run(tmp_path, monkeypatch, capsys, "--run-id", "cy", "--dry-run")
    assert code == 0 and out["dry_run"] is True and "refused" not in out
