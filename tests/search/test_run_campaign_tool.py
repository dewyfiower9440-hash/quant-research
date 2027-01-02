"""tools/run_campaign.py: the c3 options of t1impl2 (ADR-072 N cap and area budget, ADR-077 costs)."""

from __future__ import annotations

import argparse
import ast
import json
import runpy
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import pytest

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "run_campaign.py"))
parse_recovery = cast(Callable[[str | None], tuple[int, int] | None], TOOL["parse_recovery"])
resumable = cast(Callable[[Mapping[str, object], Mapping[str, object], Sequence[str]], bool], TOOL["resumable"])


def test_the_harness_recovery_is_found_over_planted() -> None:
    assert parse_recovery(None) is None
    assert parse_recovery("30/258") == (30, 258)
    for bad in ("30", "a/b", "31/30", "0/0", "-1/5", "0/258"):
        with pytest.raises(ValueError, match="harness-recovery"):
            parse_recovery(bad)


def test_a_resume_must_keep_the_costs_and_a_campaign_without_them_resumes_as_before() -> None:
    """The cost table defines the evaluations (ADR-077): a campaign started on the priors (no `cost` key, as c1 and
    c2) resumes only without one, and one started with a table only with the same table and S1 setting."""
    grid = ["momentum@1h|top30|w2"]
    base: dict[str, object] = {"grid": grid, "grid_mode": "cli", "max_pulls": 3, "config": {"seed": 0}}
    priced = base | {"cost": {"calibration": "cost-cal-v1:ecb38effb8f1", "s1_calibrated": True}}
    other = base | {"cost": {"calibration": "cost-cal-v1:ecb38effb8f1", "s1_calibrated": False}}
    assert resumable(base, base, grid)
    assert resumable(priced, priced, grid)
    assert not resumable(base, priced, grid)
    assert not resumable(priced, base, grid)
    assert not resumable(priced, other, grid)


def test_the_tool_registers_the_adr_072_numbers_it_judges_by() -> None:
    assert (TOOL["MAX_UNDETERMINED_SHARE"], TOOL["MIN_ABSENCE_POWER"], TOOL["HOLDOUT_DAYS"]) == (0.3, 0.8, 700)


def test_the_trials_of_the_pre_checks_join_the_prior_n_and_an_unreadable_record_is_an_error(tmp_path: Path) -> None:
    """ADR-073 decision 3: `run/precheck-*.json` records count in every campaign's pooled N; trial runs count 0."""
    from quant_research.search.campaign_runner import PRECHECK_PRIOR, pooled_n
    from quant_research.search.precheck import PrecheckError

    precheck_prior = TOOL["precheck_prior"]
    assert precheck_prior(tmp_path) == 0  # no pre-check ran: the prior N is what it was
    assert pooled_n([], {"w1": 3, "w2": 4}) == 9
    (tmp_path / "precheck-a.json").write_text(json.dumps({"precheck_id": "a", "trials": {PRECHECK_PRIOR: 31}}))
    (tmp_path / "precheck-b.json").write_text(
        json.dumps({"precheck_id": "b", "trial": True, "trials": {PRECHECK_PRIOR: 0}})
    )
    (tmp_path / "precheck-a.md").write_text("the report of a, not a record")
    assert precheck_prior(tmp_path) == 31
    assert pooled_n([], {"w1": 3, "w2": 4, PRECHECK_PRIOR: 31}) == 9 + 31
    (tmp_path / "precheck-c.json").write_text("{not json")
    with pytest.raises(PrecheckError, match="unreadable pre-check file precheck-c"):
        precheck_prior(tmp_path)
    (tmp_path / "precheck-c.json").write_text(json.dumps({"precheck_id": "c"}))
    with pytest.raises(PrecheckError, match="no trial count"):
        precheck_prior(tmp_path)


# c3prep (2026-12-10): the c3 options of the campaign tool (c3 to-do (2), (4), (5); ADR-078, ADR-079)
build_parser = cast(Callable[[], argparse.ArgumentParser], TOOL["build_parser"])
campaign_config = cast(Callable[[argparse.Namespace], Any], TOOL["campaign_config"])
round_groups = cast(Callable[[Sequence[str], int], list[list[Any]]], TOOL["round_groups"])
resume_hint = cast(Callable[[Mapping[str, object], Mapping[str, object]], str | None], TOOL["resume_hint"])


def _args(*extra: str) -> argparse.Namespace:
    return build_parser().parse_args(["--run-id", "c9", *extra])


def test_the_campaign_tool_selects_by_the_residual_sr_unless_told_otherwise() -> None:
    """ADR-078: c3 selects by the residual SR; the tool's default is residual, raw only when asked for."""
    config = campaign_config(_args("--space-version", "5"))
    assert (config.selection_sr, config.stage1_rule, config.selection_rule) == ("residual", "r0", "funnel")
    assert config.identity()["selection_sr"] == "residual"
    assert campaign_config(_args("--selection-sr", "raw")).selection_sr == "raw"


def test_the_stage1_and_selection_rules_reach_the_config() -> None:
    config = campaign_config(
        _args("--space-version", "5", "--stage1-rule", "r1", "--selection-rule", "f1b", "--selection-sr", "raw")
    )
    assert (config.stage1_rule, config.selection_rule, config.selection_sr, config.space_version) == (
        "r1",
        "f1b",
        "raw",
        5,
    )


def test_f1b_without_an_explicit_selection_sr_or_off_version_5_is_refused() -> None:
    """F1b only takes the raw selection (campaign_runner: f1b refuses residual): the tool never turns the residual
    default into raw silently, and F1b needs the v5 spaces."""
    with pytest.raises(ValueError, match="--selection-sr"):
        campaign_config(_args("--space-version", "5", "--selection-rule", "f1b"))
    with pytest.raises(ValueError, match="raw SR"):
        campaign_config(_args("--space-version", "5", "--selection-rule", "f1b", "--selection-sr", "residual"))
    with pytest.raises(ValueError, match="space_version 5"):
        campaign_config(_args("--space-version", "3", "--selection-rule", "f1b", "--selection-sr", "raw"))


@pytest.mark.parametrize("version", ["4", "6"])
def test_space_version_5_is_accepted_and_others_outside_2_3_5_are_refused(version: str) -> None:
    assert _args("--space-version", "5").space_version == 5
    with pytest.raises(SystemExit) as stop:
        _args("--space-version", version)
    assert stop.value.code == 2


def test_a_version_5_campaign_gets_the_v3_round_groups() -> None:
    """The round order of ADR-055 (model cells, regime gates, infeasible cells out) holds for every v3+ space."""
    from quant_research.search.campaign import preregistered_groups, preregistered_groups_v3
    from quant_research.strategy.templates import ALL_FAMILIES

    families = list(ALL_FAMILIES)
    assert round_groups(families, 5) == preregistered_groups_v3(families)
    assert round_groups(families, 3) == preregistered_groups_v3(families)
    assert round_groups(families, 2) == preregistered_groups(families)


def test_a_v2_campaign_refuses_to_resume_as_v1() -> None:
    """c3reg: the universe rule is part of what defines the batches; a v2 campaign resumed without --universe v2
    (or the reverse) is refused, and the identity names the rule only when it is not v1."""
    from quant_research.search.campaign_runner import CampaignConfig

    v2 = CampaignConfig(space_version=5, selection_sr="residual", universe="v2").identity()
    v1 = CampaignConfig(space_version=5, selection_sr="residual").identity()
    assert v2["universe"] == "v2" and "universe" not in v1
    run: dict[str, object] = {"grid_mode": "cli", "grid": []}
    assert not resumable(run | {"config": v2}, run | {"config": v1}, [])
    assert not resumable(run | {"config": v1}, run | {"config": v2}, [])
    assert resumable(run | {"config": v2}, run | {"config": v2}, [])


def test_a_v2_campaign_needs_the_catalog_s_v2_rows(tmp_path: Path) -> None:
    """c3reg review: without the v2 rows (or with stale ones) a v2 tick would record every cell whose panel cannot be
    built as `error` and retire it; the tool names the problem instead, like the validator."""
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import load_universe, load_universe_v2
    from quant_research.catalog.universe_v2 import EXCLUSIONS_FILE, EXCLUSIONS_SHA256, load_exclusions

    problem = cast(Callable[[Path], str | None], TOOL["v2_catalog_problem"])
    path = tmp_path / "catalog.db"
    c = Catalog.open(path)
    bootstrap(c)
    c.close()
    assert "has no binance.um.pit_top100.v2" in (problem(path) or "")
    frozen = load_exclusions(
        (Path(__file__).resolve().parents[2] / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256
    )
    c = Catalog.open(path)
    try:
        load_universe(c, [], {"BTCUSDT": [["2023-01", None]]}, [], [])
        load_universe_v2(c, frozen)
    finally:
        c.close()
    assert problem(path) is None
    c = Catalog.open(path)
    try:
        load_universe(c, [], {"ETHUSDT": [["2024-01", None]]}, [], [])  # a v1 reload without reloading v2
    finally:
        c.close()
    assert "holds stale" in (problem(path) or "")


def test_a_v2_tick_without_v2_rows_is_refused_before_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog

    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    (tmp_path / "meta").mkdir()
    c = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(c)
    c.close()
    tool = str(Path(__file__).resolve().parents[2] / "tools" / "run_campaign.py")
    argv = [tool, "--run-id", "t", "--space-version", "5", "--selection-sr", "residual", "--universe", "v2"]
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as done:
        runpy.run_path(tool, run_name="__main__")
    assert done.value.code == 3
    assert "has no binance.um.pit_top100.v2" in json.loads(capsys.readouterr().out.splitlines()[-1])["refused"]
    assert not (tmp_path / "run" / "research.lock").exists() and not (tmp_path / "meta" / "research.db").exists()


def test_c2_settings_still_resume() -> None:
    """c2's saved settings (state file `campaign-c2.json`): space v3, raw selection, the c2 budget; with the tool's
    c2 flags (`--space-version 3 --selection-sr raw`, no --universe) its identity is still exactly that."""
    campaign_config = cast(Callable[[argparse.Namespace], Any], TOOL["campaign_config"])
    a = cast(Callable[[list[str]], argparse.Namespace], TOOL["build_parser"]().parse_args)(
        ["--run-id", "c2", "--space-version", "3", "--selection-sr", "raw"]
    )
    saved = {
        "seed": 0,
        "s1_count": 60,
        "top_k": 5,
        "promote_rate": 0.05,
        "s3_top": 1,
        "s3_random_rate": 0.05,
        "min_exposure": 0.05,
        "space_version": 3,
    }
    assert campaign_config(a).identity() == saved


def test_n_cap_counts_pooled_n_with_the_precheck_prior() -> None:
    """ADR-072 decision 1 / c3reg: the cap compares the pooled N (earlier campaigns, the pre-check trials, this
    batch's two), not the campaign's own trials: c1 + c2 466, pre-checks 26 -> the first c3 batch is at 494."""
    from quant_research.search.campaign_runner import PRECHECK_PRIOR, pooled_n

    prior = {"w1": 200, "w2": 266, PRECHECK_PRIOR: 26}
    assert pooled_n([], prior) == 494
    assert 957 - pooled_n([], prior) == 463  # what c3 may still spend under --n-cap 957


def test_resuming_a_raw_campaign_without_the_flag_is_refused_with_the_hint() -> None:
    """c1 / c2 ran with the raw selection: resumed under the new default the identity differs, and the refusal says
    which flag resumes them."""
    saved = {"seed": 0, "space_version": 3}
    given = {"seed": 0, "space_version": 3, "selection_sr": "residual"}
    assert not resumable({"config": saved, "grid_mode": "cli", "grid": []}, {"config": given, "grid_mode": "cli"}, [])
    hint = resume_hint(saved, given)
    assert hint is not None and "--selection-sr raw" in hint
    assert resume_hint(given, given) is None


def test_each_area_carries_the_versions_of_the_datasets_its_cells_read() -> None:
    """c3 to-do (1): the ledger entries a campaign writes name the data they hold for, so a data change reopens
    them (ADR-072 decision 6); an area's versions cover every window of the coverage."""
    from quant_research.search.campaign import Cell
    from quant_research.search.pipeline import panel_datasets

    versions_by_area = cast(Callable[..., dict[str, Any]], TOOL["versions_by_area"])
    cells = [Cell("momentum", "1d", 100, "w1"), Cell("momentum", "1d", 100, "w2")]
    datasets = sorted(panel_datasets("momentum"))
    coverage = {"w1": {d: "10:1" for d in datasets}, "w2": {datasets[0]: "20:2"}}
    got = versions_by_area(cells, coverage, {datasets[0]: 3}, {}, harness="harness-v2.1", space="v5")
    assert list(got) == ["momentum"]
    v = got["momentum"]
    assert sorted(v.data) == datasets and (v.harness, v.space) == ("harness-v2.1", "v5")
    assert v.data[datasets[0]] == "w1=10:1;w2=20:2|lag3|sealnone"
    if len(datasets) > 1:
        assert v.data[datasets[1]].startswith("w1=10:1;w2=none|")


def test_each_area_carries_the_evaluation_rules_the_campaign_judges_under() -> None:
    """c3fix1 (ADR-080 addendum 2): the entries also hold for the backtest evaluation rules (funding_rule), so a
    rule change reopens them; the tool's default is the backtest's own `evaluation_rules()`."""
    from quant_research.backtest.run import evaluation_rules
    from quant_research.search.campaign import Cell

    versions_by_area = cast(Callable[..., dict[str, Any]], TOOL["versions_by_area"])
    cells = [Cell("momentum", "1d", 100, "w1")]
    got = versions_by_area(cells, {"w1": {}}, {}, {}, harness="h", space="v5")
    assert got["momentum"].rules == evaluation_rules() == "funding_rule=2,tradable_rule=2"
    other = versions_by_area(cells, {"w1": {}}, {}, {}, harness="h", space="v5", rules="funding_rule=3")
    assert other["momentum"].rules == "funding_rule=3"


def test_every_ledger_versions_the_tools_build_name_the_evaluation_rules() -> None:
    """The fallback `Versions(...)` of run_campaign and the pre-check's `area_versions(...)` pass `rules=`: an entry
    written without them would read as judged before any rule."""
    root = Path(__file__).resolve().parents[2] / "tools"
    for name, func in (("run_campaign.py", "Versions"), ("precheck_ingredients.py", "area_versions")):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        calls = [
            n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == func
        ]
        assert calls, f"{name}: no {func}(...) call"
        for call in calls:
            assert any(k.arg == "rules" for k in call.keywords) or len(call.args) >= 4, f"{name}:{call.lineno}"


def test_the_tool_builds_its_campaign_config_in_one_place() -> None:
    """No path of the tool builds a CampaignConfig outside `campaign_config` (where the residual default lives)."""
    tree = ast.parse((Path(__file__).resolve().parents[2] / "tools" / "run_campaign.py").read_text(encoding="utf-8"))
    owners = [
        fn.name
        for fn in ast.walk(tree)
        if isinstance(fn, ast.FunctionDef)
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "CampaignConfig"
    ]
    assert owners == ["campaign_config"]


# P1a item C (2026-12-17): the harness recovery is part of the campaign identity

# c3's saved settings (state file `campaign-c3.json`, 2026-12-17): no harness_recovery, although every tick ran
# with `--harness-recovery 2/60`
C3_SAVED_CONFIG: dict[str, object] = {
    "seed": 0,
    "s1_count": 60,
    "top_k": 5,
    "promote_rate": 0.05,
    "s3_top": 1,
    "s3_random_rate": 0.05,
    "min_exposure": 0.05,
    "space_version": 5,
    "selection_sr": "residual",
    "n_cap": 957,
    "family_budget": 1.5,
    "universe": "v2",
}
C3_SAVED_COST: dict[str, object] = {"calibration": "cost-cal-v1:ecb38effb8f1", "s1_calibrated": True}
C3_FLAGS = ("--space-version", "5", "--universe", "v2", "--n-cap", "957", "--family-budget", "1.5")


def _settings(config: Mapping[str, object]) -> dict[str, object]:
    raw: dict[str, object] = {
        "grid": [],
        "grid_mode": "preregistered",
        "max_pulls": 3,
        "config": config,
        "cost": C3_SAVED_COST,
    }
    return cast(dict[str, object], json.loads(json.dumps(raw)))  # as a state file gives it back


def test_a_run_saved_without_recovery_refuses_a_resume_with_it_and_names_the_reason() -> None:
    """c3 started before harness_recovery entered the identity and is closed (ADR-082 addendum 4): its registered
    command no longer resumes it, and the refusal says why and what to do."""
    saved = _settings(C3_SAVED_CONFIG)
    assert campaign_config(_args(*C3_FLAGS)).identity() == C3_SAVED_CONFIG  # the saved shape is what the tool built
    given = _settings(campaign_config(_args(*C3_FLAGS, "--harness-recovery", "2/60")).identity())
    assert cast(Mapping[str, object], given["config"])["harness_recovery"] == [2, 60]
    assert resumable(saved, saved, [])
    assert not resumable(saved, given, [])
    hint = resume_hint(C3_SAVED_CONFIG, cast(Mapping[str, object], given["config"]))
    assert hint is not None
    for part in ("before harness_recovery entered the campaign identity", "c3 is closed", "ADR-082", "new run id"):
        assert part in hint
    assert resume_hint(cast(Mapping[str, object], given["config"]), cast(Mapping[str, object], given["config"])) is None


def test_the_refused_resume_exits_1_before_the_lock_and_prints_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The resume refusal keeps its exit code (1) and happens before the research lock and any database."""
    from quant_research.search.campaign import CampaignState, Cell

    flags = ["--space-version", "5", "--n-cap", "957", "--family-budget", "1.5"]
    state = CampaignState.new("t", [Cell("momentum", "1d", 100, "w2")])
    state.settings = {
        "grid": [],
        "grid_mode": "preregistered",
        "max_pulls": 3,
        "config": campaign_config(_args(*flags)).identity(),
    }
    (tmp_path / "run").mkdir()
    saved = json.dumps({"state": state.to_json(), "bandit": {}})
    (tmp_path / "run" / "campaign-t.json").write_bytes(saved.encode("utf-8"))
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    tool = str(Path(__file__).resolve().parents[2] / "tools" / "run_campaign.py")
    monkeypatch.setattr("sys.argv", [tool, "--run-id", "t", *flags, "--harness-recovery", "2/60"])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(tool, run_name="__main__")
    assert done.value.code == 1
    refusal = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert refusal["refused"] == "resume with other settings"
    assert "before harness_recovery entered the campaign identity" in refusal["hint"]
    assert refusal["given"]["config"]["harness_recovery"] == [2, 60]
    assert "harness_recovery" not in refusal["saved"]["config"]
    assert (tmp_path / "run" / "campaign-t.json").read_bytes() == saved.encode("utf-8")  # the state is untouched
    assert not (tmp_path / "run" / "research.lock").exists() and not (tmp_path / "meta" / "research.db").exists()


def test_a_resume_with_another_recovery_is_refused() -> None:
    """The Gotcha of 2026-12-12 closed: a run registered with a recovery resumes only with that recovery."""
    with_2 = _settings(campaign_config(_args(*C3_FLAGS, "--harness-recovery", "2/60")).identity())
    with_3 = _settings(campaign_config(_args(*C3_FLAGS, "--harness-recovery", "3/60")).identity())
    without = _settings(campaign_config(_args(*C3_FLAGS)).identity())
    assert resumable(with_2, with_2, [])
    assert not resumable(with_2, with_3, [])
    assert not resumable(with_2, without, [])  # nor without one
    config_2, config_3 = (cast(Mapping[str, object], s["config"]) for s in (with_2, with_3))
    assert resume_hint(config_2, config_3) is None  # the saved and the given settings say what differs
    with pytest.raises(ValueError, match="harness-recovery"):
        campaign_config(_args(*C3_FLAGS, "--harness-recovery", "61/60"))
    assert campaign_config(_args(*C3_FLAGS, "--harness-recovery", "2/60")).harness_recovery == (2, 60)


# powerplan P4a (2026-12-18), ADR-085 C1: `--cross-span` (the cross S3 on the other window's evaluation span)


def test_the_cross_span_reaches_the_config_and_a_default_run_keeps_its_identity() -> None:
    assert campaign_config(_args(*C3_FLAGS)).cross_span == "confirmation"
    assert campaign_config(_args(*C3_FLAGS)).identity() == C3_SAVED_CONFIG  # c3's saved shape, unchanged
    wide = campaign_config(_args(*C3_FLAGS, "--cross-span", "evaluation"))
    assert wide.cross_span == "evaluation"
    assert wide.identity() == C3_SAVED_CONFIG | {"cross_span": "evaluation"}
    with pytest.raises(SystemExit) as stop:
        _args("--cross-span", "selection")
    assert stop.value.code == 2


def test_a_resume_with_another_cross_span_is_refused() -> None:
    """The span the cross S3 runs on defines the judgment (ADR-085 C1: a new registration): a run started on the
    confirmation split (c1 / c2 / c3, no key) never resumes on the evaluation span, nor the reverse."""
    narrow = _settings(campaign_config(_args(*C3_FLAGS)).identity())
    wide = _settings(campaign_config(_args(*C3_FLAGS, "--cross-span", "evaluation")).identity())
    assert resumable(narrow, narrow, []) and resumable(wide, wide, [])
    assert not resumable(narrow, wide, [])
    assert not resumable(wide, narrow, [])
    config_n, config_w = (cast(Mapping[str, object], s["config"]) for s in (narrow, wide))
    hint = resume_hint(config_n, config_w)
    assert hint is not None and "--cross-span confirmation" in hint and "new run id" in hint
    back = resume_hint(config_w, config_n)
    assert back is not None and "--cross-span evaluation" in back
    assert resume_hint(config_w, config_w) is None


def test_the_reported_pooled_days_are_per_cell_window_under_the_evaluation_span() -> None:
    """The report's pooled days: under the default both windows' cells pool the two confirmation splits (306 + 150
    days on the v3 split); under the evaluation span a cell pools its own confirmation split with the OTHER window's
    whole evaluation span (w2 cell: 150 + 1,005; w1 cell: 306 + 487)."""
    days = cast(Callable[[str, int], dict[str, int]], TOOL["pooled_days_by_window"])
    assert days("confirmation", 3) == {"w1": 456, "w2": 456}
    assert days("evaluation", 3) == {"w1": 793, "w2": 1155}
    assert days("evaluation", 5) == days("evaluation", 3)  # v5 keeps the v3 split rule
    v2 = days("confirmation", 2)
    assert v2["w1"] == v2["w2"] and days("evaluation", 2)["w2"] > v2["w2"]


def test_the_power_report_is_one_table_by_default_and_one_per_cell_window_on_the_evaluation_span() -> None:
    from quant_research.search.campaign_runner import pooled_power

    bar_report = cast(Callable[..., dict[str, Any]], TOOL["bar_report"])
    power_lines = cast(Callable[..., list[str]], TOOL["power_lines"])
    prior = {"w1": 200, "w2": 266}
    n, bar, power = pooled_power([], prior, 456)
    one = {"w1": 456, "w2": 456}
    assert bar_report([], prior, one, "r0") == {
        "pooled_n": n,
        "pooled_days": 456,
        "bar_sr_ann": round(bar, 3),
        "power": power,
    }
    assert "bar_note" in bar_report([], prior, one, "r1")
    assert power_lines([], prior, one) == [  # the report section of every campaign before, line for line
        "## 다음 배치의 결합 기준과 검정력 (보고용, 기준선은 바꾸지 않는다)",
        "",
        f"- 누적 N(두 확인 구간, 다음 배치의 2건 포함): {n}",
        f"- 결합 확인 구간: 456일, 기준: 연 SR {bar:.2f}",
        "",
        "| 참 연 SR | 통과 확률(iid 근사) |",
        "|---|---|",
        *(f"| {level:g} | {p:.2f} |" for level, p in power),
    ]
    two = {"w1": 793, "w2": 1155}
    wide = bar_report([], prior, two, "r0")
    assert wide["pooled_n"] == n and "pooled_days" not in wide
    assert set(wide["by_cell_window"]) == {"w1", "w2"}
    for w, d in two.items():
        _n, bar_w, power_w = pooled_power([], prior, d)
        assert wide["by_cell_window"][w] == {"pooled_days": d, "bar_sr_ann": round(bar_w, 3), "power": power_w}
    assert wide["by_cell_window"]["w2"]["bar_sr_ann"] < wide["by_cell_window"]["w1"]["bar_sr_ann"] < round(bar, 3)
    text = "\n".join(power_lines([], prior, two))
    assert "793일" in text and "1155일" in text and "w1" in text and "w2" in text
    assert text.count("| 참 연 SR | 통과 확률(iid 근사) |") == 2


def test_the_tool_hands_the_campaign_a_cross_provider() -> None:
    """`run_campaign` gets `cross_panels` from the tool (unused on the default span, required on the evaluation
    one), and the span comes from the runner's `evaluation_span`, not from a cut of the tool's own."""
    tree = ast.parse((Path(__file__).resolve().parents[2] / "tools" / "run_campaign.py").read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) == "run_campaign"]
    assert len(calls) == 1 and any(k.arg == "cross_panels" for k in calls[0].keywords)
    assert any(isinstance(n, ast.Call) and ast.unparse(n.func) == "evaluation_span" for n in ast.walk(tree))


# powerplan P4a (2026-12-18), ADR-085 A3: `--ridge-alphas`, `--model-choice-n`, `--model-terms`


def test_the_ridge_settings_reach_the_config_and_a_default_run_keeps_its_identity() -> None:
    plain = campaign_config(_args(*C3_FLAGS))
    assert (plain.ridge_alphas, plain.model_choice_n, plain.model_terms) == ((1.0, 10.0, 100.0), "s3", None)
    assert plain.identity() == C3_SAVED_CONFIG  # c3's saved shape, unchanged
    one = campaign_config(_args(*C3_FLAGS, "--ridge-alphas", "10"))
    assert one.ridge_alphas == (10.0,) and one.identity() == C3_SAVED_CONFIG | {"ridge_alphas": [10.0]}
    three = campaign_config(_args(*C3_FLAGS, "--ridge-alphas", "1, 10,100"))
    assert three.ridge_alphas == (1.0, 10.0, 100.0) and three.identity() == C3_SAVED_CONFIG  # the default, named
    counted = campaign_config(_args(*C3_FLAGS, "--model-choice-n", "candidates"))
    assert counted.model_choice_n == "candidates"
    assert counted.identity() == C3_SAVED_CONFIG | {"model_choice_n": "candidates"}
    terms = campaign_config(_args(*C3_FLAGS, "--model-terms", "ret1,momentum"))
    assert terms.model_terms == ("ret1", "momentum")
    assert terms.identity() == C3_SAVED_CONFIG | {"model_terms": ["momentum", "ret1"]}
    with pytest.raises(SystemExit) as stop:
        _args("--model-choice-n", "points")
    assert stop.value.code == 2
    for flags, message in (
        (("--ridge-alphas", "1,x"), "ridge-alphas"),
        (("--ridge-alphas", ""), "ridge-alphas"),
        (("--ridge-alphas", "1,1"), "ridge_alphas"),
        (("--ridge-alphas", "0"), "ridge_alphas"),
        (("--model-terms", "momentum,sentiment"), "model_terms"),
        (("--model-terms", ""), "model-terms"),
    ):
        with pytest.raises(ValueError, match=message):
            campaign_config(_args(*C3_FLAGS, *flags))
    text = build_parser().format_help()
    for option in ("--ridge-alphas", "--model-choice-n", "--model-terms"):
        assert option in text


def test_the_power_report_says_what_the_candidates_rule_adds_to_n() -> None:
    """Under `--model-choice-n candidates` the report's N line is followed by what that N holds and how much
    higher a ridge batch is judged; without the rule (or with one alpha) the report is what it was."""
    bar_report = cast(Callable[..., dict[str, Any]], TOOL["bar_report"])
    power_lines = cast(Callable[..., list[str]], TOOL["power_lines"])
    ridge_choice = cast(Callable[[Any], int], TOOL["ridge_choice"])
    prior = {"w1": 200, "w2": 266}
    for days_by in ({"w1": 456, "w2": 456}, {"w1": 793, "w2": 1155}):
        plain = power_lines([], prior, days_by)
        assert power_lines([], prior, days_by, ridge_choice=0) == plain
        noted = power_lines([], prior, days_by, ridge_choice=3)
        extra = [line for line in noted if line not in plain]
        assert len(extra) == 1 and "candidates" in extra[0] and "3" in extra[0] and "ridge" in extra[0]
        assert [line for line in noted if line != extra[0]] == plain
        assert noted.index(extra[0]) == 3  # right under the N line
        report = bar_report([], prior, days_by, "r0")
        assert bar_report([], prior, days_by, "r0", ridge_choice=0) == report and "choice_note" not in report
        with_note = bar_report([], prior, days_by, "r0", ridge_choice=3)
        assert {k: v for k, v in with_note.items() if k != "choice_note"} == report
        assert "candidates" in with_note["choice_note"] and "3" in with_note["choice_note"]
    assert ridge_choice(campaign_config(_args(*C3_FLAGS))) == 0
    assert ridge_choice(campaign_config(_args(*C3_FLAGS, "--model-choice-n", "candidates"))) == 3
    single = _args(*C3_FLAGS, "--model-choice-n", "candidates", "--ridge-alphas", "10")
    assert ridge_choice(campaign_config(single)) == 0
    assert ridge_choice(campaign_config(_args(*C3_FLAGS, "--ridge-alphas", "1,10"))) == 0


def test_a_resume_with_another_ridge_setting_is_refused() -> None:
    """Each of the three defines what a ridge batch draws or how it is counted: a run saved without them (every
    campaign before) resumes only without them, and a run saved with a value only with that value."""
    plain = _settings(campaign_config(_args(*C3_FLAGS)).identity())
    assert resumable(plain, plain, [])
    for flags, other in (
        (("--ridge-alphas", "10"), ("--ridge-alphas", "100")),
        (("--model-choice-n", "candidates"), ("--ridge-alphas", "10")),
        (("--model-terms", "momentum,ret1"), ("--model-terms", "momentum,ret5")),
    ):
        changed = _settings(campaign_config(_args(*C3_FLAGS, *flags)).identity())
        another = _settings(campaign_config(_args(*C3_FLAGS, *other)).identity())
        assert resumable(changed, changed, [])
        assert not resumable(plain, changed, []) and not resumable(changed, plain, [])
        assert not resumable(changed, another, [])


def test_v3_is_a_universe_of_its_own_and_v1_v2_identities_stay(tmp_path: Path) -> None:
    """univ3: v3 is named in the identity like v2 (v1 stays left out), so a v2 run never resumes as v3."""
    from quant_research.search.campaign_runner import CampaignConfig

    v1 = CampaignConfig(space_version=5, selection_sr="residual").identity()
    v2 = CampaignConfig(space_version=5, selection_sr="residual", universe="v2").identity()
    v3 = CampaignConfig(space_version=5, selection_sr="residual", universe="v3").identity()
    assert "universe" not in v1 and v2["universe"] == "v2" and v3 == {**v2, "universe": "v3"}
    run = {"grid": ["g"], "grid_mode": "priority", "space_version": 5, "n_rule": "cell", "seed": 1}
    assert not resumable(run | {"config": v2}, run | {"config": v3}, [])
    with pytest.raises(ValueError, match="'v1', 'v2' or 'v3'"):
        CampaignConfig(space_version=5, universe=cast(Any, "v4"))


def test_a_v3_campaign_needs_the_rows_the_last_load_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """univ3: v3 cannot be recomputed by the campaign tool (its days come from the source), so the catalog's v3
    rows must be the ones `tools/universe_v3.py load-catalog --apply` recorded, under the pinned exclusion list."""
    import quant_research.catalog.universe_v3 as u3
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import load_universe_v3, month_start_ns, rule_spans

    problem = cast(Callable[[Path], str | None], TOOL["v3_catalog_problem"])
    root = tmp_path
    (root / "meta").mkdir()
    (root / "run").mkdir()
    spans: dict[str, list[tuple[int, int | None]]] = {"BTCUSDT": [(month_start_ns("2026-01"), None)]}
    c = Catalog.open(root / "meta" / "catalog.db")
    c.close()
    assert "no readable record" in (problem(root) or "")
    record = {"exclusions_sha256": "abc", "rows_sha256": u3.rows_sha256(spans)}
    (root / u3.LOADED_FILE).write_text(json.dumps(record), encoding="utf-8")
    assert "pinned v3 exclusion list" in (problem(root) or "")  # nothing is pinned yet, or another list
    monkeypatch.setattr(u3, "EXCLUSIONS_SHA256_V3", "abc")
    assert "has no binance.um.pit_top100.v3" in (problem(root) or "")
    c = Catalog.open(root / "meta" / "catalog.db")
    try:
        load_universe_v3(c, spans, loaded_until_ns=None)
        assert rule_spans(c, u3.PIT_RULE_V3) == spans
    finally:
        c.close()
    # univ3b: rows a record vouches for are not enough, the rule's past is pinned in the code
    assert "not the pinned ones" in (problem(root) or "")
    monkeypatch.setattr(u3, "V3_PAST_SHA256", u3.past_rows_sha256(spans, u3.V3_PAST_UNTIL_NS))
    assert problem(root) is None
    c = Catalog.open(root / "meta" / "catalog.db")
    try:
        with c.transaction():
            c.conn.execute("update universe_membership set to_ns = ?", (month_start_ns("2026-06"),))
    finally:
        c.close()
    assert "not the pinned ones" in (problem(root) or "")  # a changed past is caught before the record is read
    monkeypatch.setattr(
        u3,
        "V3_PAST_SHA256",
        u3.past_rows_sha256({"BTCUSDT": [(month_start_ns("2026-01"), month_start_ns("2026-06"))]}, u3.V3_PAST_UNTIL_NS),
    )
    assert "did not write" in (problem(root) or "")
    (root / u3.LOADED_FILE).write_text("[]", encoding="utf-8")
    assert "not a load record" in (problem(root) or "")


def test_only_a_v3_campaign_submits_to_the_validator() -> None:
    """univ3 review, univ3b (ADR-096): the validator judges on ONE universe, v3, and a request names none, so a
    v1 or v2 candidate stays in the campaign's history (it would be judged on members it was not found on)."""
    hold = cast(Callable[[str], str | None], TOOL["validator_hold"])
    assert hold("v3") is None
    for other in ("v1", "v2"):
        assert "not submitted" in (hold(other) or "") and other in (hold(other) or "")
    source = (Path(__file__).resolve().parents[2] / "tools" / "run_campaign.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    guarded = [
        ast.unparse(node.test)
        for node in ast.walk(tree)
        if isinstance(node, ast.If) and "submit_campaign_candidates(" in "".join(ast.unparse(s) for s in node.body)
    ]
    assert guarded == ["held is None"]  # the one call sits under the hold
    assert source.count("submit_campaign_candidates(") == 1


def test_a_v3_campaign_waits_until_the_files_it_reads_are_pinned(tmp_path: Path) -> None:
    """Task `vintage` (ADR-097): a campaign reads window months of sources that revise old days. It starts only
    when every such file is pinned and the pinned files are still there; the month still running, which the daily
    fetch rewrites, is outside the windows and never stops it (names and sizes; the tool compares the bytes)."""
    from quant_research.backtest.panel import MARKET_DATASETS
    from quant_research.data.vintage import RECORD_NAME, Entry, render_record

    problem = cast(Callable[[Path], str | None], TOOL["vintage_problem"])
    months = cast(Callable[[], list[str]], TOOL["window_months"])()
    assert months[0] == "2020-01" and "2022-12" in months and "2023-01" not in months
    assert "2024-11" not in months and "2024-12" in months and months[-1] == "2026-06"
    version, dataset = "20261231T091503391423251", "alternative.fng_1d"
    assert dataset in MARKET_DATASETS
    root = tmp_path
    (root / "run").mkdir()
    assert problem(root) is None  # no fetch-stamped file to read
    month = "2021-03"
    path = root / "lake" / dataset / month / f"MARKET-{month}-{version}.parquet"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"abc")
    assert "1 file(s) the campaign reads are not pinned yet" in (problem(root) or "")
    record = root / "run" / RECORD_NAME
    record.write_text(render_record([Entry(dataset, "MARKET", month, version, 3, "0" * 64)]), encoding="utf-8")
    assert problem(root) is None
    running = root / "lake" / dataset / "2027-01"
    running.mkdir()
    for stamp in ("20270102T000000000000000", "20270103T000000000000000"):  # the daily fetch of the running month
        (running / f"MARKET-2027-01-{stamp}.parquet").write_bytes(b"x")
    path.with_name(f"MARKET-{month}-20270105T000000000000000.parquet").write_bytes(b"revised")
    assert problem(root) is None  # neither the running month nor a later revision of a pinned one
    unread = root / "lake" / "defillama.stablecoins_1d" / month
    unread.mkdir(parents=True)
    (unread / f"coin-FDUSD-{month}-{version}.parquet").write_bytes(b"x")  # review: a series no panel reads
    assert problem(root) is None
    (unread / f"ALL-{month}-{version}.parquet").write_bytes(b"x")  # the series the panels read
    assert "defillama.stablecoins_1d ALL 2021-03" in (problem(root) or "")
    (unread / f"ALL-{month}-{version}.parquet").unlink()
    path.write_bytes(b"abcd")
    assert "size 3, now 4" in (problem(root) or "")
    path.unlink()
    assert "is no longer there" in (problem(root) or "")
    record.write_text("{", encoding="utf-8")
    assert "no readable vintage record" in (problem(root) or "")
