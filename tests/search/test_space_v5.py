"""v2.5 step 8a (ADR-061): space version 5. The v4 spaces with a per-name cap on equal weights, the cross-sectional
families long-short only (their long-only points in directional spaces of their own), everything earlier untouched."""

from __future__ import annotations

import numpy as np
import pytest
from search_fixtures import DAYS, NAMES, T0, H, walk_klines

from quant_research.backtest.market import NAME_CAP, prepare
from quant_research.backtest.panel import PanelConfig, assemble, decision_grid, select_top_liquidity, settlements
from quant_research.search.campaign import Cell
from quant_research.search.campaign_runner import CampaignConfig, SplitRule, requires_funding, space_name
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.compile import compile_spec
from quant_research.strategy.space import (
    DIRECTIONAL_SPACES,
    MODEL_SPACES,
    SPACES_V3,
    SPACES_V4,
    SPACES_V5,
    Point,
    Space,
    build_point,
    cross_sectional,
    generate,
    space_of,
)
from quant_research.strategy.spec import StrategySpec

# ADR-061 decision 4.1: the families whose template ranks the universe
CROSS_SECTIONAL = {
    "momentum",
    "xs_reversal",
    "low_vol",
    "liquidity",
    "funding_basis",
    "funding_carry",
    "premium_basis",
    "oi_positioning",
    "taker_flow",
    "spot_basis",
}
TIME_SERIES = {"trend", "mean_reversion", "breakout", "volatility"}


def _axis(space: Space, name: str) -> tuple[str, ...]:
    return tuple(str(v) for v in next((a.choices for a in space.struct if a.name == name), ()))


def test_the_cross_sectional_families_are_those_whose_template_ranks_the_universe() -> None:
    families = {s.template_family for s in SPACES_V4.values()} - {"combo", "ridge"}
    assert {f for f in families if cross_sectional(f)} == CROSS_SECTIONAL
    assert {f for f in families if not cross_sectional(f)} == TIME_SERIES
    assert cross_sectional("xs_reversal~regime") and not cross_sectional("trend~regime")
    assert not cross_sectional("no_such_family")


def test_every_v4_space_has_a_v5_twin_that_differs_in_equal_sizing_and_the_cross_sectional_side_only() -> None:
    # t5fix1 (ADR-073 addendum) and P4b-2 (ADR-084 decision 3): the v5-only spaces without a v4 twin
    assert set(SPACES_V5) - {n.removesuffix("/v4") + "/v5" for n in SPACES_V4} == {
        "taker_share@1d/v5",
        "stable_beta@1d/v5",
        "fng_beta@1d/v5",  # srcloop2 (ADR-094 addendum 1): the market-level frame's other families
        "dfund_beta@1d/v5",
        "onchain_beta@1d/v5",
    }
    assert len(SPACES_V5) == len(SPACES_V4) + 5 and len(SPACES_V4) > 0
    for name, v4 in SPACES_V4.items():
        v5 = SPACES_V5[name.removesuffix("/v4") + "/v5"]
        assert (v5.params, v5.timeframe, v5.warmup_bars, v5.template_family) == (
            v4.params,
            v4.timeframe,
            v4.warmup_bars,
            v4.template_family,
        )
        assert [a.name for a in v5.struct] == [a.name for a in v4.struct]
        for a4, a5 in zip(v4.struct, v5.struct, strict=True):
            if a4.name == "sizing":
                assert a5.choices == tuple("equal_capped" if v == "equal" else v for v in a4.choices)
            elif a4.name == "side" and cross_sectional(v4.template_family):
                assert a5.choices == ("long_short",)  # no long-only point in a cross-sectional cell
            else:
                assert a5 == a4  # the model spaces keep their band and rebalance interval (ADR-061 addendum)
    assert _axis(SPACES_V5["xs_reversal@1d/v5"], "side") == ("long_short",)
    assert _axis(SPACES_V5["low_vol~regime@4h/v5"], "side") == ("long_short",)
    assert _axis(SPACES_V5["mean_reversion@1d/v5"], "side") == ("long_short", "long_only")  # time series: unchanged
    assert _axis(SPACES_V5["mean_reversion@1d/v5"], "sizing")[-1] == "equal_capped"
    assert _axis(SPACES_V5["ridge@1d/v5"], "band") == ("200",) and _axis(SPACES_V5["ridge@1d/v5"], "rebalance") == (
        "1",
    )
    assert "equal" not in {v for s in SPACES_V5.values() for v in _axis(s, "sizing")}


def test_no_point_drawn_from_a_cross_sectional_v5_space_is_long_only() -> None:
    for name in ("xs_reversal@1d/v5", "low_vol@1d/v5", "momentum@4h/v5"):
        specs = [c.spec for c in generate(SPACES_V5[name], seed=5, count=150) if c.spec is not None]
        assert len(specs) > 50, name
        assert all(s.entry.short is not None for s in specs), name
    # precondition of the test above: the same draw from the v4 space does hold long-only points
    v4 = [c.spec for c in generate(SPACES_V4["xs_reversal@1d/v4"], seed=5, count=150) if c.spec is not None]
    assert any(s.entry.short is None for s in v4)


def test_the_long_only_points_of_the_cross_sectional_families_are_directional_spaces_of_their_own() -> None:
    split = [n for n, s in SPACES_V4.items() if cross_sectional(s.template_family) and "long_only" in _axis(s, "side")]
    assert len(DIRECTIONAL_SPACES) == len(split) > 0
    for name in split:
        cell, _, rest = name.removesuffix("/v4").partition("@")
        directional = DIRECTIONAL_SPACES[f"{cell}~long@{rest}/v5"]
        assert _axis(directional, "side") == ("long_only",)
        twin = SPACES_V5[name.removesuffix("/v4") + "/v5"]
        assert [a for a in directional.struct if a.name != "side"] == [a for a in twin.struct if a.name != "side"]
        assert (directional.params, directional.template_family) == (twin.params, twin.template_family)
    assert "trend~long@1h/v5" not in DIRECTIONAL_SPACES and "combo~long@1d/v5" not in DIRECTIONAL_SPACES
    space = space_of("xs_reversal~long@1d/v5")
    specs = [c.spec for c in generate(space, seed=5, count=100) if c.spec is not None]
    assert len(specs) > 30 and all(s.entry.short is None and s.entry.long is not None for s in specs)
    assert not set(DIRECTIONAL_SPACES) & set(SPACES_V5)


def test_the_specs_of_the_earlier_spaces_keep_their_hashes() -> None:
    """ADR-061 decision 8. The values are the hashes on the commit before the change (d27e5cc; the v3 ones are
    those of tests/search/test_space_v4.py)."""
    params = {"window": 24.0, "threshold": 1.5}
    v3 = SPACES_V3["mean_reversion@1d/v3"]
    v4 = SPACES_V4["mean_reversion@1d/v4"]
    struct = {a.name: a.choices[0] for a in v4.struct}
    assert {
        "v3 vol_target:20": spec_hash(
            build_point(v3, Point.of(v3.family, params, struct | {"sizing": "vol_target:20"}))
        ),
        "v3 equal": spec_hash(build_point(v3, Point.of(v3.family, params, struct | {"sizing": "equal"}))),
        "v4 equal": spec_hash(build_point(v4, Point.of(v4.family, params, struct | {"sizing": "equal"}))),
    } == {
        "v3 vol_target:20": "d16029706923e290d013f86a3f28ab1fcc33356016366ac48ff3df3dd679befe",
        "v3 equal": "7b084c41bd06a65247a9831d1efd0c9e634365c94367c90527de883321a20a50",
        "v4 equal": "7b084c41bd06a65247a9831d1efd0c9e634365c94367c90527de883321a20a50",
    }
    model = MODEL_SPACES["combo@1d/v3"]
    fixed = {a.name: a.values()[0] for a in model.params}
    combo = build_point(model, Point.of(model.family, fixed, {a.name: a.choices[0] for a in model.struct}))
    assert spec_hash(combo) == "d5ec0f0990719b023abc7ff134fe915393fdefffeb492b37939dd214d9d93b90"
    # the same point under v4 and v5 with the portfolio target is one strategy: one hash
    v5 = SPACES_V5["mean_reversion@1d/v5"]
    sized = struct | {"sizing": "portfolio_vol_target:40"}
    assert spec_hash(build_point(v5, Point.of(v5.family, params, sized))) == spec_hash(
        build_point(v4, Point.of(v4.family, params, sized))
    )
    capped = build_point(v5, Point.of(v5.family, params, struct | {"sizing": "equal_capped"}))
    assert capped.sizing.method == "equal_capped"
    assert spec_hash(capped) != "7b084c41bd06a65247a9831d1efd0c9e634365c94367c90527de883321a20a50"  # its own name
    with pytest.raises(ValueError, match="not on the registered axis"):
        build_point(v5, Point.of(v5.family, params, struct | {"sizing": "equal"}))


def _weights(spec: StrategySpec) -> np.ndarray:
    cfg = PanelConfig(H)
    frame = assemble(decision_grid(T0, T0 + (DAYS * 24 - 2) * H, cfg), NAMES, walk_klines(NAMES, DAYS, drift=2e-6), cfg)
    frame = select_top_liquidity(frame, spec.universe.n)
    _market, targets = prepare(
        spec, compile_spec(spec, frame), frame, settlements(None, None), fidelity="L1", config_latency_ns=0
    )
    return np.abs(np.nan_to_num(np.asarray(targets.weight, dtype=np.float64)))


@pytest.mark.parametrize(("universe", "capped", "plain"), [(5, NAME_CAP, 0.2), (10, 0.1, 0.1), (20, 0.05, 0.05)])
def test_equal_capped_holds_a_tenth_per_name_at_most_and_equal_does_not(
    universe: int, capped: float, plain: float
) -> None:
    """ADR-061 decision 3: `min(max_leverage / n, 0.10)`. A universe of 5 held 0.20 per name under `equal`."""
    space = SPACES_V5["trend@1h/v5"]
    struct = {a.name: a.choices[0] for a in space.struct} | {"universe_n": universe, "sizing": "equal_capped"}
    spec = build_point(space, Point.of(space.family, {"fast": 6.0, "slow": 48.0}, struct))
    assert (spec.sizing.method, spec.universe.n) == ("equal_capped", universe)
    w = _weights(spec)
    assert np.count_nonzero(w) > 0  # precondition: the spec holds positions on this panel
    assert np.allclose(w[w > 0], capped, rtol=0, atol=1e-12)
    earlier = spec.model_copy(update={"sizing": spec.sizing.model_copy(update={"method": "equal"})})
    assert np.allclose(_weights(earlier)[w > 0], plain, rtol=0, atol=1e-12)


def test_a_version_5_campaign_keeps_the_rules_of_version_3() -> None:
    cell = Cell("momentum", "4h", 100, "w2")
    assert space_name(cell, 5) == "momentum@4h/v5" and space_name(Cell("combo", "1d", 100, "w2"), 5) == "combo@1d/v5"
    assert space_name(Cell("momentum~regime", "4h", 100, "w2"), 5) == "momentum~regime@4h/v5"
    assert space_of(space_name(cell, 5)) is SPACES_V5["momentum@4h/v5"]
    assert requires_funding(CampaignConfig(space_version=5)) and SplitRule.of(5) == SplitRule.of(3)
    assert CampaignConfig(space_version=5).identity()["space_version"] == 5
    with pytest.raises(ValueError, match="space_version"):
        CampaignConfig(space_version=6)
