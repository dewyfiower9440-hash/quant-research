"""ADR-084 decision 6 and addendum 1: the pre-registration check's pure rules (powerplan P4b-1, step 4)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

import polars as pl
import pytest

from quant_research.backtest.panel import Panel, PanelConfig
from quant_research.backtest.panel_store import Window
from quant_research.brain.sources import C3_SOURCES, InfoSourceSet
from quant_research.search import preregistration as pr
from quant_research.search.campaign_runner import CampaignConfig, SplitRule, split_window
from quant_research.search.preregistration import CoverageRow, Registration

D = 86_400 * 10**9
JAN = 1_767_225_600 * 10**9  # 2026-01-01
FEB = JAN + 31 * D
MAR = FEB + 28 * D
APR = MAR + 31 * D
EXAMPLE = Path(__file__).resolve().parents[2] / "docs" / "examples" / "preregistration.example.json"


def _campaign() -> dict[str, object]:
    return {"space_version": 5, "n_cap": 1000, "family_budget": 1.5, "harness_recovery": [2, 60], "universe": "v2"}


def _identity_sha(campaign: Mapping[str, object]) -> str:
    return pr.identity_digest(pr.campaign_config(dict(campaign)).identity())


def _reg(**over: object) -> Registration:
    body: dict[str, object] = {
        "registration_id": "test",
        "families": ["trend", "premium_basis"],
        "timeframes": ["1d"],
        "top_ms": [100],
        "windows": ["w1", "w2"],
        "campaign": _campaign(),
        "identity_sha256": _identity_sha(_campaign()),
        "reserved_seeds": [93, 94],  # fresh: 56..92 are registered (92 since fimpl, 2026-12-27)
        "info_source_digest": C3_SOURCES.digest(),
        "excluded_cells": [],
        "previous_campaign": "c3",
        "prefixed": [],
        "ridge_settings": [],
        "power": {f: 1 for f in pr.POWER_FIELDS},
    }
    body.update(over)
    return pr.parse_registration(json.dumps(body).encode("utf-8"))


def _row(family: str, window: str, split: str, cov: float | None) -> CoverageRow:
    return CoverageRow(family, window, split, 100, "1d", None if cov is None else {"ds": cov}, "")


def _rows(**cov: float | None) -> list[CoverageRow]:
    """Rows for trend and premium_basis in both windows; `cov` overrides `<family>_<window>_<split>`."""
    out: list[CoverageRow] = []
    for family in ("trend", "premium_basis"):
        for window in ("w1", "w2"):
            for split in ("selection", "confirmation"):
                out.append(_row(family, window, split, cov.get(f"{family}_{window}_{split}", 1.0)))
    return out


# ----- registration file


def test_the_example_registration_parses() -> None:
    reg = pr.parse_registration(EXAMPLE.read_bytes())
    assert reg.registration_id and reg.previous_campaign == "c3"
    assert set(reg.power) == set(pr.POWER_FIELDS)


def test_an_unknown_field_or_a_missing_one_is_refused() -> None:
    with pytest.raises(ValueError, match="registration"):
        pr.parse_registration(b'{"registration_id": "x"}')
    good = json.loads(EXAMPLE.read_bytes())
    with pytest.raises(ValueError, match="registration"):
        pr.parse_registration(json.dumps({**good, "surprise": 1}).encode("utf-8"))
    with pytest.raises(ValueError, match="registration"):
        pr.parse_registration(b"not json")


# ----- C1 coverage


def _panel(premium: Sequence[float | None], *, members: Sequence[bool] | None = None) -> Panel:
    n = len(premium)
    frame = pl.DataFrame(
        {
            "decision_ns": [JAN + i * D for i in range(n)],
            "symbol": ["AUSDT"] * n,
            "member": list(members) if members is not None else [True] * n,
            "complete": [True] * n,
            "premium_close": list(premium),
            "funding_rate": [0.0] * n,
        },
        schema={
            "decision_ns": pl.Int64,
            "symbol": pl.String,
            "member": pl.Boolean,
            "complete": pl.Boolean,
            "premium_close": pl.Float64,
            "funding_rate": pl.Float64,
        },
    )
    funding = pl.DataFrame(
        {"symbol": ["AUSDT"], "event_ns": [FEB + D]}, schema={"symbol": pl.String, "event_ns": pl.Int64}
    )
    return Panel(frame, funding, [], PanelConfig(D))


def test_coverage_is_the_share_of_member_rows_with_a_value_per_dataset() -> None:
    panel = _panel([1.0, 1.0, 1.0, None], members=[True, True, True, True])
    cov = pr.input_coverage("premium_basis", panel, require_funding=False)
    assert cov == {"binance.um.bulk.premium_klines_1m": pytest.approx(0.75, rel=1e-12)}
    assert pr.input_coverage("trend", panel, require_funding=False) == {}


def test_coverage_counts_only_member_rows() -> None:
    panel = _panel([1.0, None, 1.0], members=[True, False, True])
    assert pr.input_coverage("premium_basis", panel, require_funding=False) == {
        "binance.um.bulk.premium_klines_1m": pytest.approx(1.0, rel=1e-12)
    }


def test_funding_is_required_with_a_settlement_when_the_campaign_requires_it() -> None:
    panel = _panel([1.0, 1.0])
    assert pr.input_coverage("trend", panel, require_funding=True) == {
        "binance.um.bulk.funding": pytest.approx(1.0, rel=1e-12)
    }
    no_settlement = Panel(panel.frame, panel.funding.clear(), [], panel.config)
    assert pr.input_coverage("trend", no_settlement, require_funding=True) == {"binance.um.bulk.funding": 0.0}


def test_coverage_counts_the_warm_up_rows_before_the_split() -> None:
    """ADR-082 addendum 3: the rows of a split plus its warm-up (up to MAX_WARMUP_BARS). January null, February
    full: the selection split alone is covered, with its January warm-up it is 28 / 59 < 0.8."""
    days = (APR - JAN) // D
    premium = [None if JAN + i * D < FEB else 1.0 for i in range(days)]
    selection, confirmation = split_window(_panel(premium), Window(JAN, APR), rule=SplitRule())
    sel = pr.input_coverage("premium_basis", selection, require_funding=False)
    assert sel["binance.um.bulk.premium_klines_1m"] == pytest.approx(28 / 59, rel=1e-12)
    conf = pr.input_coverage("premium_basis", confirmation, require_funding=False)
    assert conf["binance.um.bulk.premium_klines_1m"] == pytest.approx(59 / 90, rel=1e-12)  # Jan + Feb warm-up


def test_a_row_passes_at_exactly_the_threshold_and_fails_below_and_holds_without_a_cache() -> None:
    assert pr.MIN_COVERAGE == 0.8
    assert _row("trend", "w1", "selection", 0.8).status == "pass"
    assert _row("trend", "w1", "selection", 0.7999).status == "fail"
    assert _row("trend", "w1", "selection", None).status == "hold"
    assert pr.check_coverage(_rows()).status == "pass"
    assert pr.check_coverage(_rows(trend_w1_selection=0.5)).status == "pass"  # a fail is C3's to exclude
    assert pr.check_coverage(_rows(trend_w1_selection=None)).status == "hold"


# ----- C3 exclusions


def test_a_cell_whose_own_split_is_short_is_data_missing_and_one_whose_cross_is_short_is_no_cross() -> None:
    rows = _rows(premium_basis_w2_selection=0.7, premium_basis_w1_confirmation=0.6)
    cells = pr.grid(_reg())
    out = pr.untestable(rows, cells)
    assert out == {
        "premium_basis@1d|top100|w2": "data_missing",
        "premium_basis@1d|top100|w1": "data_missing",  # w1's own confirmation is short
    }
    assert pr.untestable(_rows(premium_basis_w1_confirmation=0.6), cells)["premium_basis@1d|top100|w2"] == "no_cross"
    assert pr.untestable(_rows(trend_w2_confirmation=None), cells)["trend@1d|top100|w2"] == "hold"


def test_c3_passes_only_when_every_untestable_cell_is_excluded_and_marks_partial_families() -> None:
    rows = _rows(premium_basis_w1_confirmation=0.6)
    reg = _reg()
    result = pr.check_exclusions(reg, rows)
    assert result.status == "fail"
    assert any("premium_basis@1d|top100|w2" in p for p in result.problems)
    declared = _reg(excluded_cells=["premium_basis@1d|top100|w1", "premium_basis@1d|top100|w2"])
    ok = pr.check_exclusions(declared, rows)
    assert ok.status == "pass"
    assert ok.detail["partial"] == []
    partial = pr.check_exclusions(
        _reg(excluded_cells=["premium_basis@1d|top100|w2"]), _rows(premium_basis_w2_selection=0.1)
    )
    assert partial.status == "pass" and partial.detail["partial"] == ["premium_basis"]
    assert pr.check_exclusions(reg, _rows(trend_w1_selection=None)).status == "hold"


def _evaluation_rows(**cov: float | None) -> list[CoverageRow]:
    """`_rows` plus an `evaluation` row per family and window (ADR-085 C1's cross span)."""
    out = _rows(**cov)
    for family in ("trend", "premium_basis"):
        for window in ("w1", "w2"):
            out.append(_row(family, window, "evaluation", cov.get(f"{family}_{window}_evaluation", 1.0)))
    return out


def test_under_the_evaluation_cross_span_the_cross_is_judged_on_the_other_window_s_whole_span() -> None:
    """Review fix 1: with `cross_span` "evaluation" the runner checks the cross on the other window's whole
    evaluation span (`campaign_runner.with_cross` -> `cross_panels`), not its confirmation split."""
    campaign = {**_campaign(), "cross_span": "evaluation"}
    reg = _reg(campaign=campaign, identity_sha256=_identity_sha(campaign))
    # w1: selection 0.6, confirmation 0.9 -> its whole evaluation span is short (0.7)
    rows = _evaluation_rows(premium_basis_w1_selection=0.6, premium_basis_w1_evaluation=0.7)
    assert pr.untestable(rows, pr.grid(reg), cross_split="evaluation")["premium_basis@1d|top100|w2"] == "no_cross"
    result = pr.check_exclusions(reg, rows)
    assert result.status == "fail" and any("premium_basis@1d|top100|w2 is no_cross" in p for p in result.problems)
    # the default span: the same rows judge the cross on w1's confirmation split (0.9): w2 is testable
    assert "premium_basis@1d|top100|w2" not in pr.untestable(rows, pr.grid(_reg()))
    assert "premium_basis@1d|top100|w2" not in pr.untestable(
        _evaluation_rows(premium_basis_w1_selection=0.6), pr.grid(reg), cross_split="evaluation"
    )
    # no evaluation row (not cached): hold
    assert pr.untestable(_rows(), pr.grid(reg), cross_split="evaluation")["trend@1d|top100|w2"] == "hold"


# ----- C2 previous campaign


def _history() -> list[dict[str, object]]:
    return [
        {"cell": "premium_basis@1d|top100|w2", "cause": "data_missing", "summary": {}},
        {"cell": "trend@1d|top100|w1", "cause": "below_bar", "below_bar_reason": "no_cross", "summary": {}},
        {"cell": "trend@1d|top100|w2", "cause": "below_bar", "below_bar_reason": "pooled_below", "summary": {}},
        {"cell": "trend@4h|top100|w2", "cause": "infeasible", "summary": {}},
        {"cell": "trend@1d|top30|w2", "cause": "sparse", "summary": {}},
        {"cell": "momentum@1d|top100|w2", "cause": "candidate", "summary": {"s3_sr": 2.0}},
        {"cell": "momentum@1d|top100|w1", "cause": "data_missing", "summary": {}},
    ]


def test_c2_reports_only_data_missing_no_cross_and_infeasible() -> None:
    """ADR-084 addendum 1: performance causes (below_bar, sparse, ...) are never printed; a previous candidate's
    cell never appears."""
    result = pr.check_previous(_history(), ["momentum@1d|top100|w2", "momentum@1d|top100|w1"], _reg(), _rows())
    causes = cast(list[dict[str, object]], result.detail["causes"])
    assert [c["cause"] for c in causes] == ["data_missing", "no_cross", "infeasible"]
    assert {c["cause"]: c["count"] for c in causes} == {"data_missing": 1, "no_cross": 1, "infeasible": 1}
    text = json.dumps(result.detail) + " ".join(result.problems)
    for word in ("below_bar", "pooled_below", "sparse", "candidate", "momentum", "s3_sr"):
        assert word not in text


def test_c2_passes_when_the_new_coverage_or_the_exclusions_explain_the_previous_causes() -> None:
    # premium_basis w2 data_missing before, covered now; trend w1 no_cross before, covered now: explained
    assert pr.check_previous(_history(), [], _reg(), _rows()).status == "pass"
    reg = _reg(timeframes=["1d", "4h"])  # trend@4h was infeasible: coverage does not explain it
    rows = [*_rows(), *(CoverageRow(r.family, r.window, r.split, 100, "4h", r.coverage, "") for r in _rows())]
    failed = pr.check_previous(_history(), [], reg, rows)
    assert failed.status == "fail" and any("trend@4h|top100|w2" in p for p in failed.problems)
    assert pr.check_previous(
        _history(), [], _reg(excluded_cells=[]), _rows(premium_basis_w2_selection=None)
    ).status == ("hold")


# ----- C4 sources


def test_c4_compares_the_registration_digest_with_the_code_constant() -> None:
    assert pr.check_sources(_reg(), {5: C3_SOURCES}).status == "pass"
    assert pr.check_sources(_reg(info_source_digest="0" * 64), {5: C3_SOURCES}).status == "fail"
    assert pr.check_sources(_reg(), {5: None}).status == "hold"  # e.g. V6_SOURCES before its registration
    small = InfoSourceSet(groups={"a": ("trend",)}, incomplete={}, partial={}, source_doc="t")
    result = pr.check_sources(_reg(info_source_digest=small.digest()), {5: small})
    assert result.status == "fail" and any("premium_basis" in p for p in result.problems)


# ----- C5 power statement


def test_c5_holds_when_a_power_field_is_missing_or_empty() -> None:
    assert pr.check_power(_reg()).status == "pass"
    fields = {f: 1 for f in pr.POWER_FIELDS}
    assert pr.check_power(_reg(power={**fields, "pooled_bar": None})).status == "hold"
    del fields["null_gate_power"]
    result = pr.check_power(_reg(power=fields))
    assert result.status == "hold" and any("null_gate_power" in p for p in result.problems)


# ----- C6 identity, seeds, reserved arguments


def test_c6_passes_for_a_matching_identity_and_fresh_seeds() -> None:
    assert pr.check_identity(_reg()).status == "pass"


def test_c6_fails_on_another_identity() -> None:
    result = pr.check_identity(_reg(identity_sha256="0" * 64))
    assert result.status == "fail" and any("identity" in p for p in result.problems)


def test_c6_fails_on_a_registered_seed() -> None:
    assert pr.check_identity(_reg(reserved_seeds=[90, 91])).status == "fail"
    campaign = {**_campaign(), "seed": 56}
    assert pr.check_identity(_reg(campaign=campaign, identity_sha256=_identity_sha(campaign))).status == "fail"
    assert pr.check_identity(_reg(reserved_seeds=[91, 91])).status == "fail"
    assert pr.check_identity(_reg(reserved_seeds=[92, 93])).status == "fail"  # 92: the funding-omission defect


def test_c6_fails_without_a_reserved_argument_or_on_a_refused_config() -> None:
    campaign = {k: v for k, v in _campaign().items() if k not in ("family_budget",)}
    result = pr.check_identity(_reg(campaign=campaign, identity_sha256=_identity_sha(campaign)))
    assert result.status == "fail" and any("family_budget" in p for p in result.problems)
    bad = {**_campaign(), "space_version": 99}
    assert pr.check_identity(_reg(campaign=bad)).status == "fail"


# ----- A2 bundles, A3 ridge settings


def test_a2_refuses_three_bundles_an_unregistered_bundle_and_another_hash() -> None:
    assert pr.check_prefixed(_reg(), registry=()).status == "pass"
    three = [{"id": f"b{i}", "sha256": "0" * 64} for i in range(3)]
    result = pr.check_prefixed(_reg(prefixed=three), registry=())
    assert result.status == "fail" and any("at most 2" in p for p in result.problems)
    one = [{"id": "b0", "sha256": "0" * 64}]
    assert pr.check_prefixed(_reg(prefixed=one), registry=()).status == "fail"  # not registered


def test_a2_fails_when_the_bundle_content_hash_differs(monkeypatch: pytest.MonkeyPatch) -> None:
    from quant_research.search.prefixed import PrefixedBundle
    from quant_research.strategy.space import Point, build_point, space_of
    from quant_research.strategy.spec import Combiner, StrategySpec

    struct: dict[str, str | int] = {
        "band": 500,
        "rebalance": 72,
        "side": "long_short",
        "sizing": "vol_target:96",
        "smooth": 6,
        "time_stop": 0,
        "universe_n": 10,
    }

    def point(space: str, params: dict[str, float]) -> StrategySpec:
        s = space_of(space)
        return build_point(s, Point.of(s.family, params, struct))

    bundle = PrefixedBundle(
        id="pv-flow",
        components=(  # the ingredients of tests/search/test_prefixed.py
            point("momentum@1h", {"lookback": 72.0, "quantile": 0.7}),
            point("premium_basis@1h", {"quantile": 0.7, "window": 16.0}),
        ),
        sources=("price", "derivatives"),
        combiner=Combiner(kind="fixed", weights=(0.6, 0.4)),
        timeframe="1h",
        top_m=30,
        window="w2",
        source_doc="test",
    )
    digest = pr.bundle_digest(bundle)
    assert len(digest) == 64 and digest == pr.bundle_digest(bundle)
    campaign = {**_campaign(), "prefixed": ["pv-flow"]}
    good = _reg(
        campaign=campaign, identity_sha256=_identity_sha(campaign), prefixed=[{"id": "pv-flow", "sha256": digest}]
    )
    assert pr.check_prefixed(good, registry=(bundle,)).status == "pass"
    other = _reg(campaign=campaign, prefixed=[{"id": "pv-flow", "sha256": "f" * 64}])
    result = pr.check_prefixed(other, registry=(bundle,))
    assert result.status == "fail" and any("sha256" in p for p in result.problems)
    unnamed = _reg(prefixed=[{"id": "pv-flow", "sha256": digest}])  # the campaign does not run it
    assert pr.check_prefixed(unnamed, registry=(bundle,)).status == "fail"


DEFAULT_RIDGE = {"alphas": [1.0, 10.0, 100.0], "terms": None, "choice_n": "s3"}  # CampaignConfig's defaults


def test_a3_allows_at_most_three_ridge_settings() -> None:
    others = [{"alphas": [a], "terms": None, "choice_n": "s3"} for a in (3.0, 30.0, 300.0)]
    assert pr.check_ridge(_reg(ridge_settings=[DEFAULT_RIDGE, *others[:2]])).status == "pass"
    result = pr.check_ridge(_reg(ridge_settings=[DEFAULT_RIDGE, *others]))
    assert result.status == "fail" and any("at most 3" in p for p in result.problems)


def test_a3_the_campaign_s_ridge_setting_must_be_a_registered_one() -> None:
    """Review fix 2: the config's (ridge_alphas, model_terms, model_choice_n) is one of `ridge_settings`; a
    campaign with ridge cells and no registered setting fails."""
    families = ["trend", "premium_basis", "ridge"]
    assert pr.check_ridge(_reg(families=families, ridge_settings=[])).status == "fail"
    assert pr.check_ridge(_reg(families=families, ridge_settings=[DEFAULT_RIDGE])).status == "pass"
    other = {"alphas": [10.0], "terms": None, "choice_n": "s3"}
    result = pr.check_ridge(_reg(families=families, ridge_settings=[other]))
    assert result.status == "fail" and any("not one of the registered" in p for p in result.problems)
    campaign = {**_campaign(), "ridge_alphas": [10.0]}
    assert pr.check_ridge(_reg(families=families, campaign=campaign, ridge_settings=[other])).status == "pass"
    choice = {**_campaign(), "ridge_alphas": [10.0], "model_choice_n": "candidates"}
    assert pr.check_ridge(_reg(families=families, campaign=choice, ridge_settings=[other])).status == "fail"
    # without ridge cells and without settings there is nothing to compare
    assert pr.check_ridge(_reg(ridge_settings=[])).status == "pass"
    # settings listed although the campaign has no ridge cells: still compared
    assert pr.check_ridge(_reg(ridge_settings=[other])).status == "fail"


# ----- C7 output and the exit status


def test_the_output_keys_are_a_fixed_whitelist_without_sr() -> None:
    assert (
        frozenset(
            {
                "registration",
                "result",
                "checks",
                "check",
                "status",
                "problems",
                "rows",
                "family",
                "window",
                "split",
                "top_m",
                "timeframe",
                "inputs",
                "dataset",
                "coverage",
                "note",
                "causes",
                "cause",
                "count",
                "cells",
                "excluded",
                "cell",
                "reason",
                "partial",
            }
        )
        == pr.OUTPUT_KEYS
    )
    assert not [k for k in pr.OUTPUT_KEYS if "sr" in k.lower()]


def test_c7_fails_on_a_key_outside_the_whitelist_or_a_previous_candidate_cell() -> None:
    results = [pr.check_power(_reg())]
    out = pr.output(_reg(), results)
    assert pr.check_output(out, forbidden=["momentum@1d|top100|w2"]).status == "pass"
    leaked = {**out, "s3_sr": 1.2}
    result = pr.check_output(leaked, forbidden=[])
    assert result.status == "fail" and any("s3_sr" in p for p in result.problems)
    cell = {**out, "checks": [{"check": "C2", "status": "pass", "problems": ["momentum@1d|top100|w2"]}]}
    result = pr.check_output(cell, forbidden=["momentum@1d|top100|w2"])
    assert result.status == "fail" and "momentum" not in " ".join(result.problems)


def test_the_check_passes_with_exit_0_only_when_every_item_passes() -> None:
    ok = pr.CheckResult("C5", "pass", (), {})
    assert pr.exit_code([ok, ok]) == 0
    assert pr.exit_code([ok, pr.CheckResult("C1", "hold", ("x",), {})]) == 3
    assert pr.exit_code([ok, pr.CheckResult("C6", "fail", ("x",), {})]) == 3
    assert pr.output(_reg(), [ok])["result"] == "pass"
    assert pr.output(_reg(), [ok, pr.CheckResult("C1", "hold", ("x",), {})])["result"] == "hold"


def test_the_identity_digest_is_the_sorted_json_sha256() -> None:
    identity = CampaignConfig(space_version=5).identity()
    text = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    assert pr.identity_digest(identity) == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_a_registration_may_name_universe_v3() -> None:
    """univ3: the check reads the universe through `UNIVERSE_RULES`, so a v3 registration parses and its identity
    differs from the v2 one."""
    v3 = {**_campaign(), "universe": "v3"}
    reg = _reg(campaign=v3, identity_sha256=_identity_sha(v3))
    assert pr.campaign_config(reg.campaign).universe == "v3"
    assert _identity_sha(v3) != _identity_sha(_campaign())
