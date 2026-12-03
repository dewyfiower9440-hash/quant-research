"""The values the brain copied from the repository still equal their originals.

The brain modules stay free of measurement imports (importing `validator.funnel_power` pulls polars and optuna and
takes seconds), so family names, causes and harness constants are copies. These tests are the link: a renamed
family or cause fails here instead of drifting silently.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import get_args

from quant_research.brain import calibration_set as cs
from quant_research.brain import failure_types as ft
from quant_research.research import memory
from quant_research.search import campaign
from quant_research.strategy import templates
from quant_research.validator import funnel_power as fp


def test_known_families_are_the_template_families_and_the_model_cells() -> None:
    assert set(templates.ALL_FAMILIES) | set(fp.MODEL_CELLS) == cs.KNOWN_FAMILIES
    assert len(templates.ALL_FAMILIES) + len(fp.MODEL_CELLS) == len(cs.KNOWN_FAMILIES)  # no name is in both


def test_failed_causes_are_the_harness_failed_causes() -> None:
    assert frozenset(fp.FAILED_CAUSES) == cs.FAILED_CAUSES


def test_failed_causes_are_campaign_causes() -> None:
    assert set(get_args(campaign.CauseCode)) >= cs.FAILED_CAUSES


def test_reaching_the_validator_is_a_campaign_cause() -> None:
    # `calibration_set.outcome_of` reads "reached the validator" from `cause == "candidate"`
    assert "candidate" in get_args(campaign.CauseCode)
    reached: dict[str, object] = {"cause": "candidate", "stages": {"candidate": False}, "validated": True}
    assert cs.outcome_of("case", 0, reached).candidate is True
    dropped: dict[str, object] = {"cause": "below_bar", "stages": {"candidate": True}, "validated": None}
    assert cs.outcome_of("case", 0, dropped).candidate is False


def test_proposed_set_runs_the_expressible_family_of_each_planted_alpha() -> None:
    for case in cs.PROPOSED_SET.cases:
        if case.alpha == "none":
            continue
        assert fp.PAIRS[case.alpha][0] == case.family, case


def test_fine_failure_types_refine_real_campaign_and_memory_causes() -> None:
    campaign_causes = set(get_args(campaign.CauseCode))
    memory_causes = set(get_args(memory.CauseCode)) | {"-"}  # "-": no memory cause corresponds
    for fine, (cause, memory_cause) in ft.MAPPING.items():
        assert cause in campaign_causes | {"any"}, fine  # "any": the fine type can sit under every campaign cause
        assert memory_cause in memory_causes, fine
    assert {cause for cause, _ in ft.MAPPING.values()} - {"any"} == campaign_causes  # every campaign cause is refined


TOOLS = Path(__file__).resolve().parents[2] / "tools"


def _module(name: str) -> ast.Module:
    return ast.parse((TOOLS / name).read_text(encoding="utf-8"))


def _assigned(tree: ast.Module) -> dict[str, str]:
    """Module-level `NAME = value` and `A, B = x, y` assignments, each value as its AST dump."""
    out: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target, value = node.targets[0], node.value
        if isinstance(target, ast.Name):
            out[target.id] = ast.dump(value)
        elif isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple) and len(target.elts) == len(value.elts):
            for name, item in zip(target.elts, value.elts, strict=True):
                if isinstance(name, ast.Name):
                    out[name.id] = ast.dump(item)
    return out


def _function(tree: ast.Module, name: str) -> str:
    return next(ast.dump(n) for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _keywords(tree: ast.Module, names: set[str]) -> dict[str, str]:
    """The values of the keyword arguments `names` of the one call that passes all of them."""
    calls = [
        {k.arg: ast.dump(k.value) for k in node.keywords if k.arg in names}
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and names <= {k.arg for k in node.keywords}
    ]
    assert len(calls) == 1, calls
    return {str(k): v for k, v in calls[0].items()}


def test_replay_tool_keeps_the_harness_constants() -> None:
    """tools/brain_replay.py rebuilds a batch of the funnel power harness: same windows, seeds and budget."""
    replay, harness = _module("brain_replay.py"), _module("measure_funnel_power.py")
    mine, theirs = _assigned(replay), _assigned(harness)
    for name in ("DAY_NS", "WARMUP_DAYS", "SHAPES", "BLOCK_DAYS"):
        assert mine[name] == theirs[name], name
    assert _function(replay, "seed_of") == _function(harness, "seed_of")
    budget = _keywords(replay, {"s1_count", "top_k", "promote_rate"})
    assert budget == {"s1_count": theirs["S1_COUNT"], "top_k": theirs["TOP_K"], "promote_rate": theirs["PROMOTE_RATE"]}
    assert _keywords(replay, {"env_id", "code_sha"})["env_id"] == theirs["ENV_ID"]
