"""powerplan P5c step 2 (ADR-085 decision 3, E7): several planted signals in one synthetic market.

The first test is the stop condition of the plan: a market without `plants` is the market it always was (returns,
panel frames, data identity), so every registered measurement keeps its markets."""

from __future__ import annotations

import hashlib
import inspect
import math
from typing import cast, get_args

import numpy as np
import polars as pl
import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.validator.null_pipeline import (
    CROSS_VOL_BARS,
    FUNDING_TILT_BARS,
    INPUT_SHAPES,
    PLANT_EACH_DAMP,
    PLANT_SCALE_LIMIT,
    PLANT_SCALE_START,
    PLANT_STRENGTH_LIMIT,
    PLANT_STRENGTH_START,
    PLANT_WARMUP,
    PREMIUM_TILT_BARS,
    SLOW_BARS,
    TILT_SHAPES,
    XS_MOMENTUM_BARS,
    XS_REVERSAL_BARS,
    Alpha,
    Plant,
    PlantFitError,
    PlantInputs,
    PlantsEach,
    PlantShape,
    SyntheticSpec,
    annual_sr_to_z,
    calibrate_plant,
    calibrate_plants_each,
    calibrate_plants_scale,
    combined_oracle_pnl,
    mixing_weight,
    null_inputs,
    null_plant_inputs,
    oracle_pnl,
    plant_inputs,
    plant_oracle_pnl,
    plant_oracle_pnls,
    plant_tilts,
    plant_zero,
    planted_check,
    strength_zero,
    strength_zero_valid,
    synthetic_panel,
    synthetic_returns,
)

NAMES = [f"S{k}USDT" for k in range(6)]
VOLUMES = {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)}
LEGACY_STRENGTHS = {"none": 0.0, "slow_reversion": 0.2, "cross": 0.02}
SHAPES: tuple[PlantShape, ...] = get_args(PlantShape)
# one plant of every shape, listed against the planting order on purpose
ALL_PLANTS = (
    Plant("premium_tilt", 0.004),
    Plant("slow_reversion", 0.1),
    Plant("funding_tilt", 0.005),
    Plant("xs_short_reversal", 0.003),
    Plant("xs_momentum", 0.006),
    Plant("cross", 0.002),
)


def _pin_closes() -> np.ndarray:
    rng = np.random.default_rng(123)
    market = rng.normal(0.0, 0.02, 60)
    own = rng.normal(0.0, 0.01, (60, 4))
    rets = market[:, None] * np.array([1.0, 1.2, 0.8, 1.5]) + own
    return 100.0 * np.exp(np.cumsum(rets, axis=0))


def _digest(arr: np.ndarray) -> str:
    """Rounded to 1e-9 before hashing (as `test_synthetic_m1._digest`): exp / log1p differ in the last bits between
    platforms, and the pin is about which draws and which code path a market is made of, not about libm."""
    rounded = np.round(np.asarray(arr, dtype=np.float64), 9) + 0.0  # + 0.0: -0.0 and 0.0 hash alike
    return hashlib.sha256(np.ascontiguousarray(rounded, dtype="<f8").tobytes()).hexdigest()[:16]


PRICE_COLUMNS = frozenset({"open", "high", "low", "close", "exec_open", "exec_high", "exec_low", "exec_close"})


def _frame_digest(frame: pl.DataFrame, keys: list[str]) -> str:
    """Every column of the frame sorted by `keys`: floats rounded (null = NaN), integers and booleans as they are,
    anything else as text. A price (about 100, built with exp over a cumulative sum) is hashed as its log rounded
    to 1e-6: a difference of an ulp or two between platforms' libm would cross a 1e-9 step of the price itself
    often enough to matter over thousands of cells, and never moves a log of about 4.6 over a 1e-6 step in practice.
    The other floats (premium, funding rate: plain arithmetic; volumes: constants) are rounded to 1e-9."""
    h = hashlib.sha256()
    ordered = frame.sort(keys)
    for name in sorted(ordered.columns):
        col = ordered[name]
        h.update(name.encode("utf-8"))
        if col.dtype.is_float():
            values = col.fill_null(float("nan")).to_numpy().astype(np.float64)
            rounded = (np.round(np.log(values), 6) if name in PRICE_COLUMNS else np.round(values, 9)) + 0.0
            h.update(np.ascontiguousarray(rounded, dtype="<f8").tobytes())
        elif col.dtype.is_integer():
            h.update(np.ascontiguousarray(col.fill_null(-1).to_numpy(), dtype="<i8").tobytes())
        elif col.dtype == pl.Boolean:
            h.update(np.ascontiguousarray(col.fill_null(False).to_numpy(), dtype="u1").tobytes())
        else:
            h.update("\n".join(str(v) for v in col.to_list()).encode("utf-8"))
    return h.hexdigest()[:16]


@pytest.fixture(scope="module")
def base() -> Panel:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    return Panel(frame, settlements(None, None), [("lake/plants.parquet", 1)], cfg)


# Recorded on main `ccf9cc8` BEFORE `plants` existed (2026-12-18, scratch script; rounded, see `_digest`):
# `<alpha>:<seed>:<draw order>` -> synthetic_returns of `_pin_closes()`, null neutral, block 5, 40 bars
LEGACY_RETURNS = {
    "none:3:default": "8962ef54e4df1300",
    "none:3:stable": "494444d01d39dcd5",
    "none:7:default": "d911aa9ea9d74e83",
    "none:7:stable": "fb8a305b3e9aeba0",
    "slow_reversion:3:default": "d065f2d57e7c0622",
    "slow_reversion:3:stable": "0c3e62932b7283e0",
    "slow_reversion:7:default": "420abcad7a2936b3",
    "slow_reversion:7:stable": "c3002bdd8a8f5324",
    "cross:3:default": "ca88845663fc1494",
    "cross:3:stable": "10afa6fd7008d624",
    "cross:7:default": "18779f380d21e6b5",
    "cross:7:stable": "8303d1090b20e5d9",
}
# `<alpha>:<seed>` -> (panel frame, funding settlements, data identity, frame rows, settlement rows) of the harness's
# kind of market: neutral, block 5, 50 bars, prefix_stable, inputs and real-size quote volumes. Computed from the
# module text of HEAD `ccf9cc8` (`git show`, run as a module object by a scratch script; see `_frame_digest`).
LEGACY_PANELS = {
    "none:3": (
        "117633903f31cc45",
        "850f28dd9a50f6e2",
        "synthetic:none:0.0:5:neutral:50:prefix-stable:qv07a11e8b:inputs",
        300,
        300,
    ),
    "none:7": (
        "a7bcef905e84ca66",
        "a6c78e91c4576a23",
        "synthetic:none:0.0:5:neutral:50:prefix-stable:qv07a11e8b:inputs",
        300,
        300,
    ),
    "slow_reversion:3": (
        "3a0836940ba3881e",
        "850f28dd9a50f6e2",
        "synthetic:slow_reversion:0.2:5:neutral:50:prefix-stable:qv07a11e8b:inputs",
        300,
        300,
    ),
    "slow_reversion:7": (
        "ed9b4ab3bc6cfda2",
        "a6c78e91c4576a23",
        "synthetic:slow_reversion:0.2:5:neutral:50:prefix-stable:qv07a11e8b:inputs",
        300,
        300,
    ),
    "cross:3": (
        "7cc82e4dd7580395",
        "850f28dd9a50f6e2",
        "synthetic:cross:0.02:5:neutral:50:prefix-stable:qv07a11e8b:inputs",
        300,
        300,
    ),
    "cross:7": (
        "b135f408750a0b1b",
        "a6c78e91c4576a23",
        "synthetic:cross:0.02:5:neutral:50:prefix-stable:qv07a11e8b:inputs",
        300,
        300,
    ),
}
# the oldest kind of market (bootstrap, block 24, no inputs, the old quote volumes): cross 0.02, seed 3, 50 bars
LEGACY_PLAIN = ("6a99d7f61b0fe76a", "ffce95dc17c12fa1", "synthetic:cross:0.02:24:bootstrap:50", 300, 0)


def _panel_pins(panel: Panel) -> tuple[str, str, str, int, int]:
    assert len(panel.files) == 1
    return (
        _frame_digest(panel.frame, ["symbol", "decision_ns"]),
        _frame_digest(panel.funding, ["symbol", "event_ns"]),
        panel.files[0][0],
        panel.frame.height,
        panel.funding.height,
    )


def test_an_empty_plants_market_keeps_the_draws_and_the_code_path_of_the_single_alpha_market(base: Panel) -> None:
    """Rounded digests (returns, panel frame, settlements), the data identity and the row counts of markets without
    plants, as the code before `plants` made them. Rounded, not byte for byte: the pins must hold on another libm.
    The byte-for-byte comparison with the old module was run in one process by a scratch script (step report)."""
    closes = _pin_closes()
    for key, pinned in LEGACY_RETURNS.items():
        alpha, seed, order = key.split(":")
        spec = SyntheticSpec(
            alpha=cast(Alpha, alpha),
            strength=LEGACY_STRENGTHS[alpha],
            block_len=5,
            null="neutral",
            hours=40,
            prefix_stable=order == "stable",
            plants=(),
        )
        assert spec.plants == () and spec.plant_corr == 0.0
        assert _digest(synthetic_returns(closes, spec, np.random.default_rng(int(seed)))) == pinned, key
    for key, pins in LEGACY_PANELS.items():
        alpha, seed = key.split(":")
        spec = SyntheticSpec(
            alpha=cast(Alpha, alpha),
            strength=LEGACY_STRENGTHS[alpha],
            block_len=5,
            null="neutral",
            hours=50,
            prefix_stable=True,
            plants=(),
        )
        panel = synthetic_panel(base, spec, seed=int(seed), inputs=True, quote_volume=VOLUMES)
        assert _panel_pins(panel) == pins, key
    plain = synthetic_panel(base, SyntheticSpec(alpha="cross", strength=0.02, hours=50), seed=3)
    assert _panel_pins(plain) == LEGACY_PLAIN  # the default spec has no plants


# ---- helpers of the plant tests


def _closes(symbols: int = 12, bars: int = 300, seed: int = 0) -> np.ndarray:
    """Random walks with different volatilities (0.5 % to 4 % a bar): the base only supplies returns to resample."""
    rng = np.random.default_rng(seed)
    vol = np.linspace(0.005, 0.04, symbols)
    return 100.0 * np.exp(np.cumsum(rng.standard_normal((bars, symbols)) * vol, axis=0))


def _inputs(symbols: int, rows: int, seed: int, *, stable: bool = False) -> PlantInputs:
    return null_plant_inputs(symbols, rows, seed=seed, timeframe_ns=D, prefix_stable=stable)


def _spec(plants: tuple[Plant, ...], *, hours: int = 301, corr: float = 0.0, stable: bool = False) -> SyntheticSpec:
    return SyntheticSpec(block_len=5, null="neutral", hours=hours, prefix_stable=stable, plants=plants, plant_corr=corr)


def _market(spec: SyntheticSpec, seed: int, closes: np.ndarray | None = None) -> tuple[np.ndarray, PlantInputs]:
    """The returns of a planted market and the inputs it was planted with (drawn as `synthetic_panel` draws them)."""
    base = _closes() if closes is None else closes
    assert spec.hours is not None
    inputs = _inputs(base.shape[1], spec.hours, seed, stable=spec.prefix_stable)
    return synthetic_returns(base, spec, np.random.default_rng(seed), inputs=inputs), inputs


def _z(pnl: np.ndarray) -> float:
    return float(np.mean(pnl) / np.std(pnl, ddof=1) * math.sqrt(pnl.shape[0]))


def _mean_oracle_zs(shape: PlantShape, strengths: tuple[float, ...], *, markets: int = 16) -> list[float]:
    """Per strength the mean oracle z over the same `markets` markets of 300 bars (one null draw and one set of
    inputs per seed, whatever the strength)."""
    closes = _closes()
    zs: list[list[float]] = [[] for _ in strengths]
    for seed in range(100, 100 + markets):
        inputs = _inputs(closes.shape[1], 301, seed) if shape in INPUT_SHAPES else None
        for k, strength in enumerate(strengths):
            spec = _spec((Plant(shape, strength),))
            rets = synthetic_returns(closes, spec, np.random.default_rng(seed), inputs=inputs)
            zs[k].append(_z(plant_oracle_pnl(shape, rets, inputs=inputs)))
    return [float(np.mean(z)) for z in zs]


# ---- the specification


def test_a_plant_and_a_spec_refuse_what_they_cannot_plant() -> None:
    with pytest.raises(ValueError, match="unknown plant shape"):
        Plant(cast(PlantShape, "liquidity"), 0.1)
    for bad in (-0.001, math.nan, math.inf):
        with pytest.raises(ValueError, match="strength"):
            Plant("cross", bad)
    assert Plant("cross", 0.0).strength == 0.0  # strength 0 is a plant that changes nothing
    with pytest.raises(ValueError, match="more than once"):
        SyntheticSpec(plants=(Plant("cross", 0.1), Plant("cross", 0.2)))
    with pytest.raises(ValueError, match="plants and alpha"):
        SyntheticSpec(alpha="cross", strength=0.01, plants=(Plant("xs_momentum", 0.1),))
    with pytest.raises(ValueError, match="plants and alpha"):
        SyntheticSpec(strength=0.01, plants=(Plant("xs_momentum", 0.1),))  # `strength` belongs to `alpha`
    for bad in (-0.1, 1.0, math.nan):
        with pytest.raises(ValueError, match="plant_corr"):
            SyntheticSpec(plants=(Plant("cross", 0.1),), plant_corr=bad)
    with pytest.raises(ValueError, match="plant_corr"):
        SyntheticSpec(plant_corr=0.5)  # nothing to mix: never silently ignored
    spec = SyntheticSpec(plants=(Plant("cross", 0.1), Plant("xs_momentum", 0.0)), plant_corr=0.5)
    assert spec == SyntheticSpec(plants=(Plant("cross", 0.1), Plant("xs_momentum", 0.0)), plant_corr=0.5)
    assert len({spec, SyntheticSpec()}) == 2  # hashable, as the spec always was


def test_the_shapes_are_the_two_old_alphas_and_four_new_ones_with_their_windows() -> None:
    assert set(SHAPES) == {
        "slow_reversion",
        "cross",
        "xs_momentum",
        "xs_short_reversal",
        "funding_tilt",
        "premium_tilt",
        "stable_beta",  # powerplan P4b-2 (tests/validator/test_market_harness.py)
    }
    assert set(TILT_SHAPES) == set(SHAPES) - {"slow_reversion"}  # every other shape is a cross-sectional tilt
    assert set(INPUT_SHAPES) == {"funding_tilt", "premium_tilt", "stable_beta"}
    assert PLANT_WARMUP == {
        "stable_beta": 62,
        "slow_reversion": SLOW_BARS,
        "cross": CROSS_VOL_BARS,
        "xs_momentum": XS_MOMENTUM_BARS,
        "xs_short_reversal": XS_REVERSAL_BARS,
        "funding_tilt": FUNDING_TILT_BARS,
        "premium_tilt": PREMIUM_TILT_BARS,
    }
    assert all(bars >= 1 for bars in PLANT_WARMUP.values())


# ---- the market


def test_the_planting_order_does_not_depend_on_the_listing_order(base: Panel) -> None:
    listed = _spec(ALL_PLANTS, corr=0.5)
    other = _spec(tuple(reversed(ALL_PLANTS)), corr=0.5)
    again = _spec((*ALL_PLANTS[3:], *ALL_PLANTS[:3]), corr=0.5)
    rets, _ = _market(listed, 11)
    assert np.array_equal(_market(other, 11)[0], rets)
    assert np.array_equal(_market(again, 11)[0], rets)
    null, _ = _market(_spec(()), 11)
    assert not np.allclose(rets, null)
    one = synthetic_panel(base, _spec(ALL_PLANTS, hours=50, corr=0.5), seed=4, inputs=True)
    two = synthetic_panel(base, _spec(tuple(reversed(ALL_PLANTS)), hours=50, corr=0.5), seed=4, inputs=True)
    assert one.frame.equals(two.frame) and one.funding.equals(two.funding)
    assert one.files == two.files  # one market, one data identity


def test_the_tilts_come_from_the_null_returns_and_the_autoregression_is_applied_last() -> None:
    plants = (Plant("slow_reversion", 0.3), Plant("xs_momentum", 0.006), Plant("cross", 0.002))
    rets, _ = _market(_spec(plants), 12)
    null, _ = _market(_spec(()), 12)
    tilts = plant_tilts(["cross", "xs_momentum"], null)  # read from the market before anything is planted
    expected = null + (0.002 * tilts["cross"] + 0.006 * tilts["xs_momentum"])
    for k in range(SLOW_BARS, expected.shape[0]):  # the slow reversion leans against what the tilts already moved
        expected[k] -= 0.3 * expected[k - SLOW_BARS : k].mean(axis=0)
    assert np.allclose(rets, expected, rtol=0.0, atol=1e-15)


@pytest.mark.parametrize(("shape", "strength"), [("cross", 0.02), ("slow_reversion", 0.2)])
def test_one_plant_of_an_old_shape_is_the_single_alpha_market(shape: PlantShape, strength: float) -> None:
    closes = _closes()
    for stable in (False, True):
        old = SyntheticSpec(
            alpha=cast(Alpha, shape), strength=strength, block_len=5, null="neutral", hours=301, prefix_stable=stable
        )
        legacy = synthetic_returns(closes, old, _rng(13))
        planted = synthetic_returns(closes, _spec((Plant(shape, strength),), stable=stable), _rng(13))
        assert np.array_equal(planted, legacy)
        assert np.array_equal(plant_oracle_pnl(shape, planted), oracle_pnl(cast(Alpha, shape), legacy))


def _rng(seed: int) -> np.random.Generator:
    return np.random.default_rng(seed)


def test_a_plant_of_strength_zero_is_the_null_market() -> None:
    null, _ = _market(_spec(()), 14)
    zero, _ = _market(_spec(tuple(Plant(s, 0.0) for s in SHAPES), corr=0.5), 14)
    assert np.array_equal(zero, null)


@pytest.mark.parametrize("shape", TILT_SHAPES)
def test_a_cross_sectional_plant_adds_no_market_drift(shape: PlantShape) -> None:
    """Every bar's additions sum to zero across symbols, and nothing is added before the shape's window is full."""
    null, _ = _market(_spec(()), 15)
    rets, _ = _market(_spec((Plant(shape, 0.01),)), 15)
    added = rets - null
    assert np.allclose(added.sum(axis=1), 0.0, atol=1e-12)
    assert np.array_equal(rets[: PLANT_WARMUP[shape]], null[: PLANT_WARMUP[shape]])
    live = np.abs(added).sum(axis=1) > 0
    assert live[PLANT_WARMUP[shape] + 1 :].all()  # the input shapes start one bar later: every first input is 0
    assert np.allclose(np.abs(added[live]).max(axis=1), 0.01 * 0.5)  # the extreme rank gets strength x 0.5


def test_the_mixed_tilts_still_sum_to_zero_and_keep_the_size_of_a_rank_tilt() -> None:
    null, inputs = _market(_spec(()), 16)
    raw = plant_tilts(TILT_SHAPES, null, inputs=inputs)
    mixed = plant_tilts(TILT_SHAPES, null, inputs=inputs, plant_corr=0.5)
    full = np.sqrt((raw["cross"][CROSS_VOL_BARS] ** 2).sum())  # the norm of every full rank row
    for shape in TILT_SHAPES:
        assert np.allclose(mixed[shape].sum(axis=1), 0.0, atol=1e-12), shape
        live = np.abs(raw[shape]).sum(axis=1) > 0
        assert np.array_equal(np.abs(mixed[shape]).sum(axis=1) > 0, live), shape  # no tilt before the own window
        assert np.allclose(np.sqrt((mixed[shape][live] ** 2).sum(axis=1)), full), shape
        assert not np.allclose(mixed[shape], raw[shape]), shape
    alone = plant_tilts(["xs_momentum"], null, plant_corr=0.5)  # one tilt has nothing to be mixed with
    assert np.array_equal(alone["xs_momentum"], raw["xs_momentum"])
    assert np.array_equal(plant_tilts(TILT_SHAPES, null, inputs=inputs, plant_corr=0.0)["cross"], raw["cross"])


def test_the_mixing_weight_gives_uncorrelated_tilts_the_target_correlation() -> None:
    """`plant_corr` is the TARGET: the weight x of the common part is the one at which K tilts of one size that
    are uncorrelated with each other end up with exactly that cosine, (x + a) / (1 + a), a = 2 sqrt(x (1 - x) / K)."""
    assert mixing_weight(0.5, 4) == pytest.approx((5.0 - math.sqrt(5.0)) / 10.0, rel=1e-12)
    for tilts in (2, 3, 4, 5, 6):
        assert mixing_weight(0.0, tilts) == 0.0
        last = 0.0
        for target in (0.1, 0.3, 0.5, 0.7, 0.9):
            x = mixing_weight(target, tilts)
            a = 2.0 * math.sqrt(x * (1.0 - x) / tilts)
            assert (x + a) / (1.0 + a) == pytest.approx(target, rel=1e-9), (tilts, target)
            assert last < x < target  # more of the common part for a higher target, never more than the target
            last = x
    # as the first version (b - sqrt(b^2 - 4ac)) / 2a returned them, where that form is still accurate
    assert mixing_weight(0.5, 2) == pytest.approx(0.21132486540518713, rel=1e-12)
    assert mixing_weight(0.5, 4) == pytest.approx(0.276393202250021, rel=1e-12)
    assert mixing_weight(0.5, 5) == pytest.approx(0.2958758547680685, rel=1e-12)
    assert mixing_weight(0.9, 2) == pytest.approx(0.849422559377052, rel=1e-12)
    # the ends, where b^2 - 4ac and b - sqrt(...) cancel: a target next to 1 and next to 0, two tilts
    near = 1.0 - 1e-9
    x = mixing_weight(near, 2)
    a = 2.0 * math.sqrt(x * (1.0 - x) / 2)
    assert 0.999 < x < near
    assert 1.0 - (x + a) / (1.0 + a) == pytest.approx(1e-9, rel=1e-6)
    # for a small target c the weight is K c^2 / 4 to first order (x + a = c with a = 2 sqrt(x / K))
    assert mixing_weight(1e-7, 2) == pytest.approx(2 * 1e-14 / 4, rel=1e-6)
    with pytest.raises(ValueError, match="plant_corr"):
        mixing_weight(1.0, 4)
    with pytest.raises(ValueError, match="two"):
        mixing_weight(0.5, 1)
    # exactly orthogonal rows of one length, mixed by hand as `plant_tilts` mixes: the cosine is the target
    rows = np.eye(4)
    x = mixing_weight(0.5, 4)
    unit = rows.mean(axis=0) / np.linalg.norm(rows.mean(axis=0))
    mixed = [math.sqrt(1.0 - x) * row + math.sqrt(x) * unit for row in rows]
    cosine = float(mixed[0] @ mixed[1] / (np.linalg.norm(mixed[0]) * np.linalg.norm(mixed[1])))
    assert cosine == pytest.approx(0.5, rel=1e-9)


def test_a_tilt_reads_only_the_bars_before_it() -> None:
    """Causality: whatever happens from bar k on (returns and inputs) leaves the tilts up to bar k as they were."""
    null, inputs = _market(_spec(()), 17)
    k = 150
    later = null.copy()
    later[k:] = np.random.default_rng(1).standard_normal(later[k:].shape) * 0.05
    assert inputs.stable is not None
    moved = PlantInputs(inputs.premium.copy(), inputs.funding.copy(), inputs.stable.copy())
    assert moved.stable is not None
    moved.premium[k:] += 0.01 * np.arange(moved.premium.shape[1])
    moved.funding[k:] -= 0.01 * np.arange(moved.funding.shape[1])
    moved.stable[k:] *= np.exp(np.arange(1, moved.stable.shape[0] - k + 1, dtype=np.float64) * -0.01)
    for corr in (0.0, 0.5):
        before = plant_tilts(TILT_SHAPES, null, inputs=inputs, plant_corr=corr)
        after = plant_tilts(TILT_SHAPES, later, inputs=moved, plant_corr=corr)
        for shape in TILT_SHAPES:
            assert np.array_equal(after[shape][: k + 1], before[shape][: k + 1]), (shape, corr)
            assert not np.array_equal(after[shape][k + 1 :], before[shape][k + 1 :]), (shape, corr)


def test_the_tilts_follow_their_families_direction() -> None:
    """momentum: the past winner earns; xs_reversal: the past loser; funding_carry: the lowest funding;
    premium_basis: the cheapest premium; low_vol: the calmest (`_calm_tilt`, tested in test_cross_alpha)."""
    rets = np.zeros((30, 3))
    rets[:, 0], rets[:, 2] = 0.01, -0.01
    level = np.tile(np.array([0.3, 0.2, 0.1]), (31, 1))
    supply = np.full(31, 1.0e11)  # stable_beta's own direction: test_market_harness.py
    tilts = plant_tilts(TILT_SHAPES, rets, inputs=PlantInputs(premium=level, funding=-level, stable=supply))
    assert tilts["xs_momentum"][-1].tolist() == [0.5, 0.0, -0.5]
    assert tilts["xs_short_reversal"][-1].tolist() == [-0.5, 0.0, 0.5]
    assert tilts["premium_tilt"][-1].tolist() == [-0.5, 0.0, 0.5]
    assert tilts["funding_tilt"][-1].tolist() == [0.5, 0.0, -0.5]
    flat = plant_tilts(["xs_momentum", "premium_tilt"], np.zeros((30, 3)), inputs=PlantInputs(level * 0.0, level))
    assert not flat["xs_momentum"].any() and not flat["premium_tilt"].any()  # a bar of ties carries no tilt
    assert not plant_tilts(["xs_momentum"], np.ones((30, 1)))["xs_momentum"].any()  # one symbol has no cross-section


def test_a_longer_prefix_stable_market_starts_with_the_shorter_one() -> None:
    """The harness builds its markets `prefix_stable` (T1 design §F.2, M1b: a longer confirmation shares the first
    part of the shorter market). Plants keep that: every tilt reads only the bars before it."""
    short, short_in = _market(_spec(ALL_PLANTS, hours=101, corr=0.5, stable=True), 18)
    long, long_in = _market(_spec(ALL_PLANTS, hours=201, corr=0.5, stable=True), 18)
    assert np.array_equal(long[:100], short)
    assert np.array_equal(long_in.premium[:101], short_in.premium)
    assert np.array_equal(long_in.funding[:101], short_in.funding)
    loose, _ = _market(_spec(ALL_PLANTS, hours=101, corr=0.5), 18)
    assert not np.array_equal(loose, short)  # the default draw order is another market, as it always was


# ---- the data identity


def test_the_data_tag_lists_every_plant(base: Panel) -> None:
    def tag(spec: SyntheticSpec) -> str:
        return synthetic_panel(base, spec, seed=5, inputs=True).files[0][0]

    listed = tag(_spec(ALL_PLANTS, hours=50, corr=0.5))
    names = ",".join(f"{p.shape}={p.strength!r}" for p in sorted(ALL_PLANTS, key=lambda p: p.shape))
    assert listed == f"synthetic:none:0.0:5:neutral:50:plants[{names}]:corr0.5:inputs"
    for p in ALL_PLANTS:
        assert f"{p.shape}={p.strength!r}" in listed
    assert tag(_spec((), hours=50)) == "synthetic:none:0.0:5:neutral:50:inputs"  # no plants: the tag it always was
    stronger = (Plant("premium_tilt", 0.0041), *ALL_PLANTS[1:])
    fewer = ALL_PLANTS[1:]
    tags = {
        listed,
        tag(_spec(stronger, hours=50, corr=0.5)),
        tag(_spec(fewer, hours=50, corr=0.5)),
        tag(_spec(ALL_PLANTS, hours=50, corr=0.0)),
        tag(_spec(ALL_PLANTS, hours=50, corr=0.5, stable=True)),
        tag(_spec((), hours=50)),
    }
    assert len(tags) == 6  # another strength, list, correlation or draw order is another market
    assert tag(_spec((Plant("cross", 1),), hours=50)) == tag(_spec((Plant("cross", 1.0),), hours=50))


# ---- the inputs


def test_an_input_plant_keeps_the_inputs_of_the_same_seed(base: Panel) -> None:
    plants = (Plant("funding_tilt", 0.01), Plant("premium_tilt", 0.01))
    spec = SyntheticSpec(block_len=5, null="neutral", hours=50, prefix_stable=True)
    plain = synthetic_panel(base, spec, seed=3, inputs=True, quote_volume=VOLUMES)
    planted = synthetic_panel(
        base,
        SyntheticSpec(block_len=5, null="neutral", hours=50, prefix_stable=True, plants=plants),
        seed=3,
        inputs=True,
        quote_volume=VOLUMES,
    )
    assert planted.funding.equals(plain.funding)
    assert _frame_digest(planted.funding, ["symbol", "event_ns"]) == LEGACY_PANELS["none:3"][1]  # as before plants
    for column in ("premium_close", "funding_rate"):
        assert planted.frame[column].equals(plain.frame[column]), column
    assert not planted.frame["close"].equals(plain.frame["close"])  # the prices do carry the plants
    # what the prices were planted with is what the panel shows: the inputs of the stream [seed, 1]
    decisions = np.sort(planted.frame["decision_ns"].unique().to_numpy()).astype(np.int64)
    grid = decisions - D  # the panel's k-th decision is made one bar after the k-th grid point
    premium, funding = null_inputs(NAMES, grid, D, np.random.default_rng([3, 1]), prefix_stable=True)
    drawn = plant_inputs(premium, funding, NAMES, grid)
    again = null_plant_inputs(len(NAMES), 50, seed=3, timeframe_ns=D, prefix_stable=True)
    assert np.array_equal(drawn.premium, again.premium) and np.array_equal(drawn.funding, again.funding)
    shown = plant_inputs(premium, funding, NAMES, decisions)  # the newest value available at each decision
    later = np.minimum(np.arange(50) + 1, 49)
    assert np.array_equal(shown.premium, drawn.premium[later]) and np.array_equal(shown.funding, drawn.funding[later])
    for j, name in enumerate(NAMES):
        rows = planted.frame.filter(pl.col("symbol") == name).sort("decision_ns")
        assert np.array_equal(rows["premium_close"].to_numpy(), shown.premium[:, j])
        assert np.array_equal(rows["funding_rate"].to_numpy(), shown.funding[:, j])


def test_a_decision_sees_every_bar_and_input_its_next_bars_tilt_was_read_from(base: Panel) -> None:
    """The timing the tilts rely on, read off a panel: the tilt of bar k reads return rows < k and input rows < k.
    The panel's decision j sees closes up to price row j + 2 (return rows <= j + 1) and input row j + 1, and is
    filled at price row j + 2, so the first bar it earns is return row j + 2: everything bar j + 2's tilt read."""
    spec = _spec((Plant("premium_tilt", 0.01), Plant("funding_tilt", 0.01)), hours=30)
    panel = synthetic_panel(base, spec, seed=6, inputs=True)
    given = null_plant_inputs(len(NAMES), 30, seed=6, timeframe_ns=D, prefix_stable=False)
    closes = np.column_stack(
        [panel.frame.filter(pl.col("symbol") == s).sort("decision_ns")["close"].to_numpy() for s in NAMES]
    )
    fills = np.column_stack(
        [panel.frame.filter(pl.col("symbol") == s).sort("decision_ns")["exec_open"].to_numpy() for s in NAMES]
    )
    seen = np.column_stack(
        [panel.frame.filter(pl.col("symbol") == s).sort("decision_ns")["premium_close"].to_numpy() for s in NAMES]
    )
    rets = np.diff(np.log(closes[:-2]), axis=0)  # row i = return row i + 2 of the market (the last closes repeat)
    assert np.allclose(fills[:-2], closes[:-2])  # filled at the close the decision just saw
    assert np.array_equal(seen[:-1], given.premium[1:])  # decision j sees input row j + 1
    # decision j holds the tilt of return row j + 2; that row of the market is rets[j] here (decision j -> j + 1)
    tilts = plant_tilts(["premium_tilt"], np.zeros((29, len(NAMES))), inputs=given)["premium_tilt"]
    held = tilts[2:29]  # the tilt rows 2 .. 28 = what decisions 0 .. 26 hold
    assert held.shape == rets.shape
    assert np.array_equal(held, _lowest_first(seen[:27]))  # exactly the ranks of what the decision sees
    assert float((held * rets).mean()) > 0.0  # and the plant pays that position


def _lowest_first(values: np.ndarray) -> np.ndarray:
    order = np.argsort(np.argsort(values, axis=1, kind="stable"), axis=1, kind="stable")
    return 0.5 - order / (values.shape[1] - 1)


def test_the_inputs_of_a_decision_are_the_last_values_available_at_it() -> None:
    hour = D // 24
    grid = np.arange(20, dtype=np.int64) * hour  # hourly bars: a funding rate every eighth bar
    premium, funding = null_inputs(["a", "b"], grid, hour, np.random.default_rng([9, 1]))
    drawn = plant_inputs(premium, funding, ["a", "b"], grid)
    rates = funding.filter(pl.col("symbol") == "b")["last_funding_rate"].to_numpy()
    assert drawn.funding.shape == drawn.premium.shape == (20, 2)
    assert np.array_equal(drawn.funding[:, 1], np.repeat(rates, 8)[:20])  # held until the next settlement
    assert np.array_equal(drawn.premium[:, 0], premium.filter(pl.col("symbol") == "a")["close"].to_numpy())
    with pytest.raises(ValueError, match="no premium"):
        plant_inputs(premium, funding, ["a", "b"], grid - hour)  # a decision before the first value


def test_an_input_plant_needs_its_inputs(base: Panel) -> None:
    spec = _spec((Plant("funding_tilt", 0.01),), hours=50)
    with pytest.raises(ValueError, match="inputs"):
        synthetic_panel(base, spec, seed=3)  # the panel would not carry what its prices follow
    with pytest.raises(ValueError, match="inputs"):
        synthetic_returns(_closes(), spec, _rng(3))
    short = _inputs(12, 20, 3)
    with pytest.raises(ValueError, match="inputs"):
        synthetic_returns(_closes(), spec, _rng(3), inputs=short)  # fewer rows than the market has bars
    with pytest.raises(ValueError, match="inputs"):
        synthetic_returns(_closes(), spec, _rng(3), inputs=_inputs(5, 50, 3))  # another number of symbols
    with pytest.raises(ValueError, match="inputs"):
        synthetic_returns(_closes(), spec, _rng(3), inputs=_inputs(12, 51, 3))  # the inputs of a longer market
    assert synthetic_returns(_closes(), spec, _rng(3), inputs=_inputs(12, 50, 3)).shape == (49, 12)
    price_only = _spec((Plant("xs_momentum", 0.01),), hours=50)
    assert synthetic_panel(base, price_only, seed=3).funding.height == 0  # a price shape needs none


# ---- the oracles


@pytest.mark.parametrize(
    ("shape", "weak", "strong"),
    [
        ("slow_reversion", 0.1, 0.3),
        ("cross", 0.004, 0.012),
        ("xs_momentum", 0.004, 0.012),
        ("xs_short_reversal", 0.004, 0.012),
        ("funding_tilt", 0.004, 0.012),
        ("premium_tilt", 0.004, 0.012),
    ],
)
def test_a_plants_oracle_z_grows_with_its_strength_and_is_near_zero_without_it(
    shape: PlantShape, weak: float, strong: float
) -> None:
    """Mean oracle z over 16 markets of 300 bars and 12 symbols. One market's z has a standard deviation of about 1,
    so the mean's is about 0.25: |z| < 0.8 at strength 0 is three of those, and the planted strengths (about z 2.5
    and 7 a market) are far apart on that scale. The three strengths share their markets, so the steps between
    them carry less noise than the level."""
    zero, low, high = _mean_oracle_zs(shape, (0.0, weak, strong))
    assert abs(zero) < 0.8, zero
    assert low > zero + 0.8, (zero, low)
    assert high > low + 0.8, (low, high)


def test_the_oracle_refuses_an_unknown_shape_and_missing_inputs() -> None:
    rets, _ = _market(_spec(()), 19)
    with pytest.raises(ValueError, match="unknown plant shape"):
        plant_oracle_pnl(cast(PlantShape, "random"), rets)
    with pytest.raises(ValueError, match="inputs"):
        plant_oracle_pnl("premium_tilt", rets)
    assert plant_oracle_pnl("xs_momentum", rets).shape == (rets.shape[0] - XS_MOMENTUM_BARS,)


def test_the_oracle_of_a_mixed_market_needs_the_markets_own_list() -> None:
    rets, _ = _market(_spec(()), 19)
    both: tuple[PlantShape, ...] = ("xs_momentum", "xs_short_reversal")
    with pytest.raises(ValueError, match="unknown plant shape"):
        plant_oracle_pnl("xs_momentum", rets, planted=("xs_momentum", cast(PlantShape, "liquidity")))
    # without its own shape in the list the call would quietly score the unmixed tilt
    with pytest.raises(ValueError, match="planted"):
        plant_oracle_pnl("xs_momentum", rets, plant_corr=0.5)
    with pytest.raises(ValueError, match="planted"):
        plant_oracle_pnl("xs_momentum", rets, planted=("xs_short_reversal",), plant_corr=0.5)
    with pytest.raises(ValueError, match="planted"):
        plant_oracle_pnl("slow_reversion", rets, planted=both, plant_corr=0.5)
    mixed = plant_oracle_pnl("xs_momentum", rets, planted=both, plant_corr=0.5)
    plain = plant_oracle_pnl("xs_momentum", rets, planted=both)
    assert np.array_equal(plain, plant_oracle_pnl("xs_momentum", rets))  # no mixing: the list changes nothing
    assert mixed.shape == plain.shape and not np.allclose(mixed, plain)
    alone = plant_oracle_pnl("xs_momentum", rets, planted=("xs_momentum", "slow_reversion"), plant_corr=0.5)
    assert np.array_equal(alone, plain)  # one tilt in the market: nothing to be mixed with


def test_the_combined_oracle_is_the_fixed_weighted_sum_of_the_plants_oracles() -> None:
    a = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    b = np.array([10.0, 20.0, 30.0])
    combined = combined_oracle_pnl({"cross": a, "xs_momentum": b}, {"cross": 0.25, "xs_momentum": 0.75})
    # aligned on the last bar: the longer warm-up decides where the sum starts
    assert combined.tolist() == [0.25 * 3.0 + 0.75 * 10.0, 0.25 * 4.0 + 0.75 * 20.0, 0.25 * 5.0 + 0.75 * 30.0]
    with pytest.raises(ValueError, match="one weight per plant"):
        combined_oracle_pnl({"cross": a, "xs_momentum": b}, {"cross": 1.0})
    with pytest.raises(ValueError, match="one weight per plant"):
        combined_oracle_pnl({"cross": a}, {"cross": 0.5, "xs_momentum": 0.5})
    with pytest.raises(ValueError, match="sum to 1"):
        combined_oracle_pnl({"cross": a, "xs_momentum": b}, {"cross": 0.5, "xs_momentum": 0.6})
    with pytest.raises(ValueError, match="weight"):
        combined_oracle_pnl({"cross": a, "xs_momentum": b}, {"cross": math.nan, "xs_momentum": 0.5})
    with pytest.raises(ValueError, match="weight"):
        combined_oracle_pnl({"cross": a, "xs_momentum": b}, {"cross": 1.5, "xs_momentum": -0.5})
    with pytest.raises(ValueError, match="no plant"):
        combined_oracle_pnl({}, {})


# ---- fitting the strengths


def test_an_annual_sr_becomes_the_z_of_that_many_days_on_365_day_years() -> None:
    assert annual_sr_to_z(1.0, 365) == pytest.approx(1.0, rel=1e-12)
    assert annual_sr_to_z(0.5, 700) == pytest.approx(0.5 * math.sqrt(700 / 365), rel=1e-12)
    assert round(annual_sr_to_z(0.5, 700), 2) == 0.69  # the design note's table: 0.69 / 1.04 / 1.38
    assert round(annual_sr_to_z(0.75, 700), 2) == 1.04
    assert round(annual_sr_to_z(1.0, 700), 2) == 1.38
    for bad in (0, -5):
        with pytest.raises(ValueError, match="days"):
            annual_sr_to_z(1.0, bad)
    with pytest.raises(ValueError, match="annual_sr"):
        annual_sr_to_z(math.nan, 700)


def _fit(shape: PlantShape, annual_sr: float, closes: np.ndarray, *, draws: int, iters: int = 20) -> float:
    return calibrate_plant(
        shape,
        annual_sr,
        closes,
        days=400,
        draws=draws,
        seed=1,
        block_len=5,
        null="neutral",
        prefix_stable=True,
        timeframe_ns=D,
        iters=iters,
    )


# `_fit(shape, 3.0, _closes(), draws=12)` as the first version of `calibrate_plant` returned it (2026-12-18): it
# built every market anew at every bisection step. Drawing the null returns once must not move the fit.
FITTED: dict[str, float] = {
    "xs_momentum": 0.003975543975830078,
    "funding_tilt": 0.003544788360595703,
    "slow_reversion": 0.1752700805664062,
}


def test_the_fit_of_the_slow_reversion_is_what_it_was_before_the_draws_were_kept() -> None:
    """The slow reversion changes its returns in place: a kept null market must come out of every step untouched."""
    assert _fit("slow_reversion", 3.0, _closes(), draws=12) == pytest.approx(FITTED["slow_reversion"], rel=1e-12)


def test_the_fits_take_no_default_number_of_markets_or_steps() -> None:
    for fit in (calibrate_plant, calibrate_plants_scale):
        parameters = inspect.signature(fit).parameters
        for name in ("draws", "iters", "seed", "timeframe_ns"):
            assert parameters[name].default is inspect.Parameter.empty, (fit.__name__, name)
    assert (PLANT_STRENGTH_START, PLANT_STRENGTH_LIMIT) == (0.01, 1.0)  # named: a settings digest can carry them
    assert (PLANT_SCALE_START, PLANT_SCALE_LIMIT) == (1.0, 64.0)


@pytest.mark.parametrize("shape", ["xs_momentum", "funding_tilt"])
def test_calibrate_plant_hits_the_target_annual_sr(shape: PlantShape) -> None:
    """Annual SR 3 on 400 daily bars is an oracle z of 3.14. Fitted on 12 markets (the fit's own error is about
    1 / sqrt(12) = 0.29) and measured on 24 fresh ones (0.2): within +-1.2 of the target is about three of the two
    errors together. A realistic 0.5 to 1 needs hundreds of markets (the registration's number), not a unit test."""
    closes = _closes()
    strength = _fit(shape, 3.0, closes, draws=12)
    assert strength == pytest.approx(FITTED[shape], rel=1e-12)
    target = annual_sr_to_z(3.0, 400)
    zs: list[float] = []
    for seed in range(500, 524):
        spec = _spec((Plant(shape, strength),), hours=401, stable=True)
        rets, inputs = _market(spec, seed, closes)
        zs.append(_z(plant_oracle_pnl(shape, rets, inputs=inputs)))
    assert abs(float(np.mean(zs)) - target) < 1.2, (float(np.mean(zs)), target)


def test_calibrate_plant_refuses_a_target_it_cannot_fit() -> None:
    closes = _closes()
    for bad in (0.0, -1.0, math.nan):
        with pytest.raises(ValueError, match="annual_sr"):
            _fit("cross", bad, closes, draws=4)
    with pytest.raises(ValueError, match="cannot reach"):
        _fit("xs_short_reversal", 1.0e9, closes, draws=2)  # no strength below 1 brackets it
    with pytest.raises(ValueError, match="draws"):
        _fit("cross", 1.0, closes, draws=0)
    with pytest.raises(ValueError, match="unknown plant shape"):
        _fit(cast(PlantShape, "mechanism"), 1.0, closes, draws=4)


def test_plant_zero_measures_a_shapes_oracle_on_markets_with_nothing_planted() -> None:
    closes = _closes()
    cross = plant_zero(
        "cross", closes, days=300, draws=8, seed=5, block_len=5, null="neutral", prefix_stable=False, timeframe_ns=D
    )
    old = strength_zero("cross", closes, holdout_hours=300, draws=8, seed=5, block_len=5, null="neutral")
    assert cross.mean == pytest.approx(old.mean, rel=1e-12)  # the same markets and the same oracle
    assert cross.se == pytest.approx(old.se, rel=1e-12)
    assert (cross.shape, cross.null, cross.draws) == ("cross", "neutral", 8)
    funding = plant_zero(
        "funding_tilt",
        closes,
        days=300,
        draws=16,
        seed=5,
        block_len=5,
        null="neutral",
        prefix_stable=True,
        timeframe_ns=D,
    )
    assert abs(funding.mean) < 1.0 and 0.1 < funding.se < 0.6  # 16 markets with a z of sd about 1: se about 0.25
    # as the first version measured it (every draw's inputs kept in a list); now a draw is built and dropped
    assert funding.mean == pytest.approx(-0.33935552168698424, rel=1e-12)
    assert funding.se == pytest.approx(0.23340769448229873, rel=1e-12)
    low, high = funding.interval(2.0)
    assert low == pytest.approx(funding.mean - 2.0 * funding.se, rel=1e-12)
    assert high == pytest.approx(funding.mean + 2.0 * funding.se, rel=1e-12)
    assert funding.valid(limit=10.0, q=2.0) and not funding.valid(limit=1e-9, q=2.0)
    assert funding.valid(limit=0.5, q=2.5) == strength_zero_valid(funding.mean, funding.se, limit=0.5, q=2.5)
    with pytest.raises(ValueError, match="draws"):
        plant_zero(
            "cross", closes, days=300, draws=1, seed=5, block_len=5, null="neutral", prefix_stable=False, timeframe_ns=D
        )


CHECKED = (
    Plant("cross", 0.004),
    Plant("xs_momentum", 0.004),
    Plant("funding_tilt", 0.004),
    Plant("premium_tilt", 0.004),
    Plant("slow_reversion", 0.3),
)


def test_planted_check_measures_every_plant_the_combination_and_the_pairwise_correlation() -> None:
    closes = _closes()
    weights: dict[PlantShape, float] = {p.shape: 0.2 for p in CHECKED}
    loose = planted_check(closes, _spec(CHECKED), draws=12, seed=40, weights=weights, timeframe_ns=D)
    tight = planted_check(closes, _spec(CHECKED, corr=0.5), draws=12, seed=40, weights=weights, timeframe_ns=D)
    assert loose.shapes == ("cross", "xs_momentum", "funding_tilt", "premium_tilt", "slow_reversion")  # as planted
    assert loose.draws == 12 and set(loose.mean_z) == set(loose.se_z) == set(loose.shapes)
    for shape in loose.shapes:  # the mean of 12 markets has an error of about 0.3
        assert 0.0 < loose.se_z[shape] < 1.0, shape
        if shape != "xs_momentum":
            assert loose.mean_z[shape] > 1.0, (shape, loose.mean_z[shape])
    assert loose.combined_mean > 1.0 and loose.combined_se > 0.0
    # The plants of one market are not independent, which is what this check is there to show: the slow reversion
    # leans against the last bars and takes back part of what momentum was given.
    alone = planted_check(
        closes, _spec(CHECKED[:-1]), draws=12, seed=40, weights={p.shape: 0.25 for p in CHECKED[:-1]}, timeframe_ns=D
    )
    assert alone.shapes == loose.shapes[:-1]
    assert alone.mean_z["xs_momentum"] > loose.mean_z["xs_momentum"] + 0.5
    # two markets by hand: seed and seed + 1, each with the inputs of its own seed
    two = planted_check(closes, _spec(CHECKED), draws=2, seed=40, weights=weights, timeframe_ns=D)
    single: list[float] = []
    combined: list[float] = []
    for seed in (40, 41):
        rets, inputs = _market(_spec(CHECKED), seed)
        pnls: dict[PlantShape, np.ndarray] = {p.shape: plant_oracle_pnl(p.shape, rets, inputs=inputs) for p in CHECKED}
        single.append(_z(pnls["funding_tilt"]))
        combined.append(_z(combined_oracle_pnl(pnls, weights)))
    assert two.mean_z["funding_tilt"] == pytest.approx(float(np.mean(single)), rel=1e-9)
    assert two.combined_mean == pytest.approx(float(np.mean(combined)), rel=1e-9)
    # the correlation matrix: symmetric, ones on the diagonal, and the tilts move together when a common part is mixed
    k = len(loose.shapes)
    for check in (loose, tight):
        assert len(check.corr) == k and all(len(row) == k for row in check.corr)
        for a in range(k):
            assert check.corr[a][a] == pytest.approx(1.0, rel=1e-9)
            for b in range(k):
                assert check.corr[a][b] == pytest.approx(check.corr[b][a], rel=1e-9, abs=1e-12)
    tilts = [a for a, shape in enumerate(loose.shapes) if shape != "slow_reversion"]
    pairs = [(a, b) for a in tilts for b in tilts if a < b]
    for a, b in pairs:  # four tilts read from different things: near 0 apart, near the target 0.5 when mixed
        assert abs(loose.corr[a][b]) < 0.2, (a, b, loose.corr[a][b])
        assert 0.3 < tight.corr[a][b] < 0.7, (a, b, tight.corr[a][b])
    # measured, not promised: the correlation is the target only as far as the unmixed tilts are uncorrelated
    assert float(np.mean([tight.corr[a][b] for a, b in pairs])) == pytest.approx(0.5, abs=0.1)
    slow = loose.shapes.index("slow_reversion")
    for a in tilts:  # the slow reversion is not mixed: its correlations stay where they were
        assert abs(tight.corr[a][slow] - loose.corr[a][slow]) < 0.2, (a, tight.corr[a][slow], loose.corr[a][slow])


def test_planted_check_refuses_what_it_cannot_measure() -> None:
    closes = _closes()
    weights: dict[PlantShape, float] = {p.shape: 0.2 for p in CHECKED}
    with pytest.raises(ValueError, match="draws"):
        planted_check(closes, _spec(CHECKED), draws=1, seed=40, weights=weights, timeframe_ns=D)
    with pytest.raises(ValueError, match="no plant"):
        planted_check(closes, _spec(()), draws=4, seed=40, weights={}, timeframe_ns=D)
    with pytest.raises(ValueError, match="one weight per plant"):
        planted_check(closes, _spec(CHECKED[:2]), draws=4, seed=40, weights=weights, timeframe_ns=D)


# ---- one common multiplier for a market with every plant in it

PAIR = (Plant("xs_momentum", 0.004), Plant("premium_tilt", 0.004))  # two tilts read from different things


def _pair_targets() -> dict[PlantShape, float]:
    """Each plant's annual SR when it is planted ALONE at its strength (16 markets of 300 bars)."""
    return {
        p.shape: _mean_oracle_zs(p.shape, (p.strength,))[0] * math.sqrt(365 / 300)  # the inverse of annual_sr_to_z
        for p in PAIR
    }


def _mean_ratio(z: dict[PlantShape, float], targets: dict[PlantShape, float]) -> float:
    return float(np.mean([z[s] / annual_sr_to_z(targets[s], 300) for s in targets]))


def test_one_multiplier_brings_the_plants_of_a_mixed_market_back_to_their_targets() -> None:
    """Finding of step 2: in a market mixed with `plant_corr` every oracle also earns part of what the other plants
    pay, so strengths fitted alone give too high a z. One common multiplier takes the mean of z / target back to 1.
    Tolerances: a target is a mean of 16 markets (error 0.25 on a z of about 2.5, 10 %), the fit a mean of 12
    (12 %), a check on 16 fresh markets another 10 %: +-0.4 is more than two of those together."""
    closes = _closes()
    targets = _pair_targets()
    loose = calibrate_plants_scale(_spec(PAIR), targets, closes, draws=12, seed=700, iters=12, timeframe_ns=D)
    tight = calibrate_plants_scale(_spec(PAIR, corr=0.5), targets, closes, draws=12, seed=700, iters=12, timeframe_ns=D)
    assert 0.6 < loose.multiplier < 1.6  # independent plants, no mixing: about what they were fitted to alone
    assert tight.multiplier < 0.85 * loose.multiplier  # two tilts at 0.5: each oracle earns about 1.5 times as much
    for fit in (loose, tight):  # the solution on its own markets, to the bisection's resolution
        assert set(fit.mean_z) == set(fit.target_z) == set(targets)
        assert fit.target_z == {s: annual_sr_to_z(targets[s], 300) for s in targets}
        assert _mean_ratio(fit.mean_z, targets) == pytest.approx(1.0, abs=0.02)
        assert fit.ratios() == {s: fit.mean_z[s] / fit.target_z[s] for s in targets}
    # fresh markets with the scaled strengths
    scaled = tuple(Plant(p.shape, p.strength * tight.multiplier) for p in PAIR)
    weights: dict[PlantShape, float] = {p.shape: 0.5 for p in PAIR}
    fresh = planted_check(closes, _spec(scaled, corr=0.5), draws=16, seed=900, weights=weights, timeframe_ns=D)
    assert _mean_ratio(fresh.mean_z, targets) == pytest.approx(1.0, abs=0.4)
    unscaled = planted_check(closes, _spec(PAIR, corr=0.5), draws=16, seed=900, weights=weights, timeframe_ns=D)
    assert _mean_ratio(unscaled.mean_z, targets) > _mean_ratio(fresh.mean_z, targets) + 0.2  # what it corrected


def test_the_common_multiplier_refuses_what_it_cannot_fit() -> None:
    closes = _closes()
    targets: dict[PlantShape, float] = {"xs_momentum": 3.0, "premium_tilt": 3.0}

    def fit(spec: SyntheticSpec, wanted: dict[PlantShape, float], draws: int = 4) -> float:
        return calibrate_plants_scale(spec, wanted, closes, draws=draws, seed=700, iters=8, timeframe_ns=D).multiplier

    with pytest.raises(ValueError, match="no plant"):
        fit(_spec(()), {})
    with pytest.raises(ValueError, match="one target per plant"):
        fit(_spec(PAIR), {"xs_momentum": 3.0})
    for bad in (0.0, -1.0, math.nan):
        with pytest.raises(ValueError, match="annual_sr"):
            fit(_spec(PAIR), {"xs_momentum": 3.0, "premium_tilt": bad})
    with pytest.raises(ValueError, match="draws"):
        fit(_spec(PAIR), targets, draws=0)
    with pytest.raises(ValueError, match="hours"):
        fit(SyntheticSpec(block_len=5, null="neutral", plants=PAIR), targets)  # the days of the target z
    with pytest.raises(ValueError, match="cannot reach"):
        fit(_spec(PAIR), {"xs_momentum": 1.0e9, "premium_tilt": 1.0e9})  # no multiplier up to the limit brackets it
    with pytest.raises(ValueError, match="cannot reach"):
        fit(_spec(tuple(Plant(p.shape, 0.0) for p in PAIR)), targets)  # nothing to scale


def test_the_fits_refuse_bars_that_are_not_days() -> None:
    """The target z counts one bar a day (`annual_sr_to_z` of the market's bars): on hourly bars the same number of
    bars is 1/24 of the days, and the fit would aim at a z 4.9 times too high without saying so."""
    closes = _closes()
    hourly = D // 24
    with pytest.raises(ValueError, match="daily bars"):
        calibrate_plant(
            "cross",
            1.0,
            closes,
            days=300,
            draws=2,
            seed=1,
            block_len=5,
            null="neutral",
            prefix_stable=False,
            timeframe_ns=hourly,
            iters=2,
        )
    with pytest.raises(ValueError, match="daily bars"):
        targets: dict[PlantShape, float] = {"xs_momentum": 1.0, "premium_tilt": 1.0}
        calibrate_plants_scale(_spec(PAIR), targets, closes, draws=2, seed=700, iters=2, timeframe_ns=hourly)


# the plants of the mixed-market pins: a tilt read with the per-bar loop (cross), one read from the prices, one from
# the inputs, and the autoregression; listed against the planting order
MIXED = (Plant("slow_reversion", 0.2), Plant("funding_tilt", 0.004), Plant("xs_momentum", 0.004), Plant("cross", 0.004))


def _mixed_spec(plants: tuple[Plant, ...] = MIXED) -> SyntheticSpec:
    return _spec(plants, corr=0.5, stable=True)


def test_the_mixed_market_fit_and_check_are_what_they_were_before_the_tilts_were_shared() -> None:
    """Values the module gave before the oracles of a market shared one tilt computation and a fit kept every
    market's null tilts (2026-12-18, `74c9c0f`): neither may move a digit."""
    closes = _closes()
    targets: dict[PlantShape, float] = {p.shape: 2.0 for p in MIXED}
    fit = calibrate_plants_scale(_mixed_spec(), targets, closes, draws=3, seed=300, iters=6, timeframe_ns=D)
    assert fit.multiplier == 0.46875  # a bisection step: exact
    pinned_fit: dict[PlantShape, float] = {
        "cross": 2.2784153449632516,
        "xs_momentum": 1.1764572407039735,
        "funding_tilt": 3.01748344623593,
        "slow_reversion": 1.0201556992839793,
    }
    for shape, value in pinned_fit.items():
        assert fit.mean_z[shape] == pytest.approx(value, rel=1e-12), shape
    weights: dict[PlantShape, float] = {p.shape: 0.25 for p in MIXED}
    check = planted_check(closes, _mixed_spec(), draws=3, seed=300, weights=weights, timeframe_ns=D)
    pinned_check: dict[PlantShape, float] = {
        "cross": 4.335889116880645,
        "xs_momentum": 3.0191222522121506,
        "funding_tilt": 5.437862367934013,
        "slow_reversion": 1.1885803217675162,
    }
    for shape, value in pinned_check.items():
        assert check.mean_z[shape] == pytest.approx(value, rel=1e-12), shape
    assert check.combined_mean == pytest.approx(4.649231715551715, rel=1e-12)
    assert check.combined_se == pytest.approx(0.05271005324406866, rel=1e-12)
    assert check.corr[0][1] == pytest.approx(0.635513916764569, rel=1e-12)
    assert check.corr[1][2] == pytest.approx(0.49469689174543247, rel=1e-12)


@pytest.mark.parametrize("corr", [0.0, 0.5])
def test_the_oracles_of_one_market_from_one_tilt_computation_are_each_plants_own_oracle(corr: float) -> None:
    """`plant_oracle_pnls` reads the market's tilts once and gives every plant its oracle: bit for bit what
    `plant_oracle_pnl` gives one shape at a time (which reads every listed tilt again for each shape)."""
    for plants in (MIXED, (Plant("cross", 0.004), Plant("premium_tilt", 0.004)), (Plant("cross", 0.004),)):
        spec = _spec(plants, corr=corr if len(plants) > 1 else 0.0)
        rets, inputs = _market(spec, 21)
        shapes: tuple[PlantShape, ...] = tuple(p.shape for p in plants)
        every = plant_oracle_pnls(rets, shapes, inputs=inputs, plant_corr=spec.plant_corr)
        assert set(every) == set(shapes)
        for shape in shapes:
            own = plant_oracle_pnl(shape, rets, inputs=inputs, planted=shapes, plant_corr=spec.plant_corr)
            assert every[shape].dtype == own.dtype and np.array_equal(every[shape], own), (shape, corr)
    with pytest.raises(ValueError, match="unknown plant shape"):
        plant_oracle_pnls(rets, (cast(PlantShape, "liquidity"),))
    with pytest.raises(ValueError, match="plant_corr"):
        plant_oracle_pnls(rets, ("cross", "xs_momentum"), plant_corr=1.0)
    with pytest.raises(ValueError, match="needs the market's inputs"):
        plant_oracle_pnls(rets, ("funding_tilt",))
    with pytest.raises(ValueError, match="more than once"):
        plant_oracle_pnls(rets, ("cross", "cross"))


def test_the_common_multiplier_scores_the_market_planted_check_builds() -> None:
    """`calibrate_plants_scale` plants on null returns it drew once (`_draw`) with the inputs of the seed; the mean z
    it reports at its multiplier must be what `planted_check` measures on the markets `synthetic_returns` builds
    with the strengths x that multiplier: the same seeds, the same draws, the same mixing."""
    closes = _closes()
    targets: dict[PlantShape, float] = {p.shape: 2.0 for p in MIXED}
    fit = calibrate_plants_scale(_mixed_spec(), targets, closes, draws=3, seed=310, iters=5, timeframe_ns=D)
    scaled = tuple(Plant(p.shape, p.strength * fit.multiplier) for p in MIXED)
    weights: dict[PlantShape, float] = {p.shape: 0.25 for p in MIXED}
    check = planted_check(closes, _mixed_spec(scaled), draws=3, seed=310, weights=weights, timeframe_ns=D)
    assert set(check.mean_z) == set(fit.mean_z)
    for shape in check.shapes:
        assert fit.mean_z[shape] == pytest.approx(check.mean_z[shape], rel=1e-12), shape


# ---- the fit of every plant to its own target (task e7fit, 2026-12-23)


def _each(spec: SyntheticSpec, targets: dict[PlantShape, float], *, draws: int = 12, iters: int = 80) -> PlantsEach:
    return calibrate_plants_each(
        spec, targets, _closes(), draws=draws, seed=700, iters=iters, tolerance=0.05, timeframe_ns=D
    )


def test_the_fit_of_each_plant_brings_every_plant_to_its_own_target() -> None:
    """The common multiplier only brings the MEAN ratio to 1 (E7's first trial setup: three plants far above their
    target, one negative). This fit moves every strength by itself until every plant's mean z is within the
    tolerance of its own target on the fit's markets."""
    targets = _pair_targets()
    uneven: dict[PlantShape, float] = {
        "xs_momentum": 2 * targets["xs_momentum"],
        "premium_tilt": targets["premium_tilt"],
    }
    for wanted in (targets, uneven):
        fit = _each(_spec(PAIR, corr=0.5), wanted)
        assert fit.target_z == {s: annual_sr_to_z(wanted[s], 300) for s in wanted}
        assert set(fit.strengths) == set(fit.mean_z) == set(wanted)
        for shape, ratio in fit.ratios().items():
            assert ratio == pytest.approx(1.0, abs=0.05), (shape, wanted)
        assert 1 <= fit.iterations <= 40  # damped steps
        # the mean z it reports is what `planted_check` measures on the same markets with the fitted strengths
        fitted = tuple(Plant(s, fit.strengths[s]) for s in sorted(fit.strengths))
        weights: dict[PlantShape, float] = {p.shape: 0.5 for p in PAIR}
        check = planted_check(_closes(), _spec(fitted, corr=0.5), draws=12, seed=700, weights=weights, timeframe_ns=D)
        for shape in check.shapes:
            assert fit.mean_z[shape] == pytest.approx(check.mean_z[shape], rel=1e-12), shape
    # the common multiplier cannot do this: with uneven targets its ratios stay apart
    common = calibrate_plants_scale(
        _spec(PAIR, corr=0.5), uneven, _closes(), draws=12, seed=700, iters=12, timeframe_ns=D
    )
    assert max(common.ratios().values()) - min(common.ratios().values()) > 0.3


def test_the_fit_of_each_plant_refuses_what_it_cannot_fit() -> None:
    targets: dict[PlantShape, float] = {"xs_momentum": 3.0, "premium_tilt": 3.0}
    with pytest.raises(ValueError, match="no plant"):
        _each(_spec(()), {})
    with pytest.raises(ValueError, match="one target per plant"):
        _each(_spec(PAIR), {"xs_momentum": 3.0})
    for bad in (0.0, -1.0, math.nan):
        with pytest.raises(ValueError, match="annual_sr"):
            _each(_spec(PAIR), {"xs_momentum": 3.0, "premium_tilt": bad})
    with pytest.raises(ValueError, match="draws"):
        _each(_spec(PAIR), targets, draws=0)
    with pytest.raises(ValueError, match="hours"):
        _each(SyntheticSpec(block_len=5, null="neutral", plants=PAIR), targets)
    with pytest.raises(ValueError, match="tolerance"):
        calibrate_plants_each(_spec(PAIR), targets, _closes(), draws=2, seed=1, iters=2, tolerance=0.0, timeframe_ns=D)
    with pytest.raises(ValueError, match="cannot reach"):
        _each(_spec(PAIR), {"xs_momentum": 1.0e9, "premium_tilt": 1.0e9})  # no strength under the limit reaches it
    with pytest.raises(ValueError, match="cannot reach"):
        _each(_spec(tuple(Plant(p.shape, 0.0) for p in PAIR)), targets)  # a strength of 0 cannot be moved
    own = _pair_targets()
    # mixed at 0.5 the premium plant alone pays the momentum oracle more than the momentum target: no strength of
    # the momentum plant, however small, brings it down (the finding a setup has to report, not hide)
    with pytest.raises(ValueError, match=r"cannot reach.*xs_momentum.*below"):
        _each(_spec(PAIR, corr=0.5), {"xs_momentum": own["xs_momentum"], "premium_tilt": 2 * own["premium_tilt"]})
    with pytest.raises(ValueError, match="did not converge in 2 steps"):
        _each(
            _spec(PAIR, corr=0.5), {"xs_momentum": 2 * own["xs_momentum"], "premium_tilt": own["premium_tilt"]}, iters=2
        )
    parameters = inspect.signature(calibrate_plants_each).parameters
    for name in ("draws", "iters", "seed", "timeframe_ns", "tolerance"):  # no default, as the other fits
        assert parameters[name].default is inspect.Parameter.empty, name


CLASH: tuple[PlantShape, ...] = ("slow_reversion", "xs_momentum")  # the reversion works against the momentum tilt


def _clash_spec() -> SyntheticSpec:
    """Both plants at the strength fitted ALONE to an annual SR of 2 (16 markets of 300 bars)."""
    alone = {
        s: calibrate_plant(
            s,
            2.0,
            _closes(),
            days=300,
            draws=16,
            seed=40,
            block_len=5,
            null="neutral",
            prefix_stable=False,
            timeframe_ns=D,
            iters=14,
        )
        for s in CLASH
    }
    return _spec(tuple(Plant(s, alone[s]) for s in CLASH))


def test_the_fit_of_each_plant_is_damped_so_two_plants_that_work_against_each_other_still_meet() -> None:
    """Review finding of 2026-12-23: with full steps on all strengths at once the slow reversion and the momentum
    tilt overshoot each other and cycle between two points for ever (ratios 2.06 / 0.21 and -0.40 / 2.32 here),
    although a solution exists. The damped step (the square root of the full one) reaches it."""
    targets: dict[PlantShape, float] = dict.fromkeys(CLASH, 2.0)
    fit = calibrate_plants_each(
        _clash_spec(), targets, _closes(), draws=16, seed=700, iters=20, tolerance=0.05, timeframe_ns=D
    )
    assert PLANT_EACH_DAMP == 0.5
    for shape, ratio in fit.ratios().items():
        assert ratio == pytest.approx(1.0, abs=0.05), shape
    assert 2 <= fit.iterations <= 12
    start = {p.shape: p.strength for p in _clash_spec().plants}
    assert all(fit.strengths[s] > start[s] for s in CLASH)  # each has to pay for what the other takes
    # the trace: one entry per evaluation, the last one the result
    assert len(fit.trace) == fit.iterations + 1 and [t.step for t in fit.trace] == list(range(fit.iterations + 1))
    assert fit.trace[-1].ratios == fit.ratios()
    assert fit.trace[-1].over_start == {s: fit.strengths[s] / start[s] for s in CLASH}
    assert fit.trace[0].over_start == dict.fromkeys(CLASH, 1.0)


def test_a_fit_of_each_plant_that_fails_says_how_it_went() -> None:
    targets: dict[PlantShape, float] = dict.fromkeys(CLASH, 2.0)
    with pytest.raises(PlantFitError, match="did not converge in 2 steps") as failed:
        calibrate_plants_each(
            _clash_spec(), targets, _closes(), draws=16, seed=700, iters=2, tolerance=0.05, timeframe_ns=D
        )
    assert isinstance(failed.value, ValueError)  # callers that catch the fits' ValueError still do
    assert [t.step for t in failed.value.trace] == [0, 1, 2]
    text = str(failed.value)
    assert "step 0" in text and "step 2" in text and "xs_momentum" in text  # the path, not only its end
    with pytest.raises(PlantFitError, match="cannot reach") as unreachable:
        _each(_spec(PAIR), {"xs_momentum": 1.0e9, "premium_tilt": 1.0e9})
    assert len(unreachable.value.trace) >= 2
    # a refused input is a plain ValueError: it is not a fit that failed
    with pytest.raises(ValueError, match="no plant") as plain:
        _each(_spec(()), {})
    assert not isinstance(plain.value, PlantFitError)
