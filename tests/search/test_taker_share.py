"""t5fix1 (ADR-073 addendum): the flow family `taker_share@1d/v5` from the futures klines' taker buy quote volume,
and the pins that adding it leaves every existing v5 space and spec hash as it was."""

from __future__ import annotations

import hashlib

import polars as pl
import pytest

from quant_research.backtest.panel import Panel, PanelConfig, bars
from quant_research.search.pipeline import missing_inputs, panel_datasets
from quant_research.search.precheck import PrecheckError, PrecheckList, plan
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.compile import compile_spec, evaluate, order
from quant_research.strategy.ops import KLINES
from quant_research.strategy.s0 import check
from quant_research.strategy.space import (
    DIRECTIONAL_SPACES,
    SPACES_V5,
    Point,
    build_point,
    generate,
    neighbours,
    s0_context,
    space_of,
)
from quant_research.strategy.spec import Node
from quant_research.strategy.templates import ALL_FAMILIES, MARKET_BETA

NEW = "taker_share@1d/v5"
STABLE_BETA = "stable_beta@1d/v5"  # P4b-2, registered after this family
LATER = tuple(f"{family}@1d/v5" for family in MARKET_BETA)  # P4b-2 and srcloop2
DAY = PanelConfig(86_400 * 10**9)
# computed on main 662af33 before the family existed (scratch script, t5fix1 step 4a)
EXISTING_DIGEST = "f27d7fbf74ddc44b17fccd8f82b0be06dcf5ca69ef1947e8c34e967a1ce97a7d"
DRAFT_STRUCT: dict[str, str | int] = {
    "side": "long_short",
    "smooth": 0,
    "universe_n": 20,
    "sizing": "portfolio_vol_target:40",
    "time_stop": 0,
    "rebalance": 7,
    "band": 200,
}
DRAFT_POINTS = {  # the two ingredients of the draft list `t5-r1-draft` (C:\dev\auto\working, 2026-12-07)
    ("funding_carry@1d/v5", "window", 16): "fbf041b9b3b0e0134482347f4aaba63c987eac3909ad30a772450153580cccaf",
    ("momentum@1d/v5", "lookback", 48): "c8b97c9daa981516fb88f5d661c07fabbda2a4662b22bd83f6dcc898e272c24c",
}


def existing_digest() -> str:
    lines: list[str] = []
    for registry in (SPACES_V5, DIRECTIONAL_SPACES):
        for name in sorted(registry):
            if name in (NEW, *LATER):
                continue
            for c in generate(registry[name], seed=7, count=3):
                lines.append(f"{name} {'-' if c.spec is None else spec_hash(c.spec)}")
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def test_the_existing_v5_and_directional_spaces_draw_the_same_specs_as_before() -> None:
    assert existing_digest() == EXISTING_DIGEST
    # one new space here, and P4b-2 adds `stable_beta@1d/v5`; the 87 keys from before stay as they were
    # srcloop2 adds the other families of the market-level frame (`templates.MARKET_BETA`)
    assert len(SPACES_V5) == 86 + 1 + len(LATER) and NEW in SPACES_V5 and STABLE_BETA in LATER
    assert len(LATER) == 4 and set(LATER) <= set(SPACES_V5)
    assert len(set(SPACES_V5) - set(LATER)) == 87
    assert len(DIRECTIONAL_SPACES) == 60 and not any(n.startswith("taker_share") for n in DIRECTIONAL_SPACES)


def test_the_draft_ingredient_points_keep_their_spec_hashes() -> None:
    for (space, axis, value), expected in DRAFT_POINTS.items():
        s = space_of(space)
        spec = build_point(s, Point.of(s.family, {axis: value, "quantile": 0.8}, DRAFT_STRUCT))
        assert spec_hash(spec) == expected


# --- the family (t5fix1 step 4c) ---


def share_panel(shares: dict[str, float], days: int = 30) -> pl.DataFrame:
    """Five members, constant taker buy share per symbol, rising closes; decisions 0..days-1."""
    rows: list[dict[str, object]] = []
    for sym, share in shares.items():
        for t in range(days):
            close = 100.0 + t
            rows.append(
                {
                    "symbol": sym,
                    "decision_ns": t,
                    "member": True,
                    "open": close,
                    "high": close + 1,
                    "low": close - 1,
                    "close": close,
                    "volume": 1.0,
                    "quote_volume": 1000.0,
                    "taker_buy_quote_volume": 1000.0 * share,
                }
            )
    return order(pl.DataFrame(rows))


def test_bars_sum_the_taker_buy_quote_volume_and_an_all_null_bar_stays_null() -> None:
    m = 60 * 10**9
    minutes = pl.DataFrame(
        {
            "symbol": ["A"] * 6,
            "event_ns": [i * m for i in range(6)],
            "open": [1.0] * 6,
            "high": [1.0] * 6,
            "low": [1.0] * 6,
            "close": [1.0] * 6,
            "volume": [1.0] * 6,
            "quote_volume": [10.0] * 6,
            "taker_buy_quote_volume": [4.0, 6.0, None, None, None, 0.0],
        },
        schema_overrides={"taker_buy_quote_volume": pl.Float64},
    )
    b = bars(minutes, 2 * m)
    assert b["taker_buy_quote_volume"].to_list() == [10.0, None, 0.0]  # not 0.0 for the bar without a value
    assert "taker_buy_quote_volume" not in bars(minutes.drop("taker_buy_quote_volume"), 2 * m).columns


def test_the_family_buys_the_names_with_the_most_taker_buying_like_taker_flow() -> None:
    """User decision 2026-12-08: the same hypothesis as `taker_flow` (persistent taker buying continues), read
    from the klines column instead of the metrics ratio: long the highest share, short the lowest."""
    space = space_of(NEW)
    point = Point.of(space.family, {"window": 8, "quantile": 0.8}, {**DRAFT_STRUCT, "universe_n": 5})
    spec = build_point(space, point)
    assert spec.family == "taker_share" and spec.timeframe == "1d"
    out = compile_spec(spec, share_panel({"A": 0.40, "B": 0.45, "C": 0.50, "D": 0.55, "E": 0.60})).frame
    last = out.filter(pl.col("decision_ns") == 29).sort("symbol")
    assert last["long"].to_list() == [False, False, False, False, True]
    assert last["short"].to_list() == [True, False, False, False, False]


def test_a_bar_without_quote_volume_has_no_share() -> None:
    frame = share_panel({"A": 0.5}, days=3).with_columns(
        pl.when(pl.col("decision_ns") == 1).then(0.0).otherwise(pl.col("quote_volume")).alias("quote_volume")
    )
    node = Node.model_validate({"op": "div", "args": [{"op": "taker_buy_quote_volume"}, {"op": "quote_volume"}]})
    share = evaluate(frame, node)
    assert share.to_list() == [0.5, None, 0.5]


def test_the_space_is_v5_long_short_and_its_points_pass_s0_with_neighbours() -> None:
    space = space_of(NEW)
    flow = space_of("taker_flow@1d/v5")
    assert (space.params, space.struct, space.warmup_bars) == (flow.params, flow.struct, flow.warmup_bars)
    assert {a.name: a.choices for a in space.struct}["side"] == ("long_short",)
    point = Point.of(space.family, {"window": 8, "quantile": 0.8}, DRAFT_STRUCT)
    assert check(build_point(space, point), s0_context(space)) == []
    around = neighbours(space, point, ("window", "quantile"))
    assert len(around) == 4 and all(n.point is not None for n in around)
    assert NEW not in [f"{f}@1d/v5" for f in ALL_FAMILIES]  # campaigns do not draw it (ADR-073 addendum)


def test_the_input_rule_reads_the_klines_taker_column() -> None:
    frame = share_panel({"A": 0.5, "B": 0.5})
    panel = Panel(frame=frame, funding=pl.DataFrame(), files=[], config=DAY)
    assert panel_datasets("taker_share") == panel_datasets("momentum")  # no extra dataset: it is in the klines
    assert missing_inputs("taker_share", panel) == ()
    gone = Panel(frame=frame.drop("taker_buy_quote_volume"), funding=pl.DataFrame(), files=[], config=DAY)
    assert missing_inputs("taker_share", gone) == (KLINES,)


def ingredient(space: str, source: str, params: dict[str, float]) -> dict[str, object]:
    return {"id": "x", "source": source, "space": space, "params": params, "struct": DRAFT_STRUCT}


def test_the_source_check_reads_the_columns_of_the_spec() -> None:
    """A flow ingredient must read a flow column; a price ingredient reads price columns only. The taker share
    lives in the klines dataset, so a dataset check alone could not tell it from a price spec."""
    share = {"window": 8, "quantile": 0.8}
    momentum = {"lookback": 48, "quantile": 0.8}

    def listed(*entries: dict[str, object]) -> PrecheckList:
        return PrecheckList.model_validate(
            {
                "precheck_id": "s",
                "space_version": 5,
                "top_m": 30,
                "stage1_rule": "r0",
                "selection_sr": "raw",
                "cost_calibration": "",
                "correlation_limit": 0.2,
                "diluted_limit": 0.5,
                "ingredients": list(entries),
                "combiners": [{"kind": "equal"}],
            }
        )

    assert len(plan(listed(ingredient(NEW, "flow", share)))) == 1
    with pytest.raises(PrecheckError, match="source flow"):
        plan(listed(ingredient("momentum@1d/v5", "flow", momentum)))
    with pytest.raises(PrecheckError, match="source price"):
        plan(listed(ingredient(NEW, "price", share)))
    assert len(plan(listed(ingredient("momentum@1d/v5", "price", momentum)))) == 1
