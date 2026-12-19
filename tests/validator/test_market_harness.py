"""powerplan P4b-2 step 4 (ADR-084 decision 3): the market-level signal of the synthetic harness.

The first test is the plan's stop condition: a market without `market_inputs` is the market it was before the step
(panel frames, settlements, data identity, the input matrices, planted returns, oracles and tilts), pinned by rounded
digests computed on main `ff5bfd8` and on the work tree before the change (scratch script, the same values)."""

from __future__ import annotations

import hashlib
import math
from dataclasses import replace

import numpy as np
import polars as pl
import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.validator.null_pipeline import (
    HOUR_NS,
    INPUT_SHAPES,
    MARKET_SHAPES,
    PLANT_WARMUP,
    STABLE_BETA_BARS,
    STABLE_DELTA_BARS,
    STABLE_REGIME_DAYS,
    STABLE_Z_BARS,
    TILT_SHAPES,
    Plant,
    PlantInputs,
    SyntheticSpec,
    annual_sr_to_z,
    calibrate_plant,
    null_plant_inputs,
    null_stable_supply,
    plant_oracle_pnl,
    plant_oracle_pnls,
    plant_tilts,
    plant_zero,
    stable_regimes,
    synthetic_panel,
    synthetic_returns,
)

NAMES = [f"S{k}USDT" for k in range(6)]
VOLUMES = {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)}
PRICE_COLUMNS = frozenset({"open", "high", "low", "close", "exec_open", "exec_high", "exec_low", "exec_close"})
EMPTY = np.zeros((0, 0))


def _digest(arr: np.ndarray) -> str:
    """Rounded to 1e-9 before hashing (as `test_plants._digest`): the pins are about draws and code paths, not libm."""
    rounded = np.round(np.asarray(arr, dtype=np.float64), 9) + 0.0
    return hashlib.sha256(np.ascontiguousarray(rounded, dtype="<f8").tobytes()).hexdigest()[:16]


def _frame_digest(frame: pl.DataFrame, keys: list[str]) -> str:
    """As `test_plants._frame_digest`: prices as their log rounded to 1e-6, other floats rounded to 1e-9."""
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


def _pin_closes() -> np.ndarray:
    rng = np.random.default_rng(123)
    market = rng.normal(0.0, 0.02, 60)
    own = rng.normal(0.0, 0.01, (60, 4))
    rets = market[:, None] * np.array([1.0, 1.2, 0.8, 1.5]) + own
    return 100.0 * np.exp(np.cumsum(rets, axis=0))


@pytest.fixture(scope="module")
def base() -> Panel:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    return Panel(frame, settlements(None, None), [("lake/plants.parquet", 1)], cfg)


PLANTED = (Plant("xs_momentum", 0.01), Plant("funding_tilt", 0.02), Plant("slow_reversion", 0.1))
# name -> (spec, inputs, real-size quote volumes); seed 21 + the position
PIN_MARKETS = {
    "plain": (SyntheticSpec(alpha="cross", strength=0.02, hours=50), False, False),
    "harness": (
        SyntheticSpec(alpha="slow_reversion", strength=0.2, block_len=5, null="neutral", hours=80, prefix_stable=True),
        True,
        True,
    ),
    "planted": (
        SyntheticSpec(block_len=5, null="neutral", hours=80, prefix_stable=True, plants=PLANTED, plant_corr=0.3),
        True,
        True,
    ),
    "blocksign": (
        SyntheticSpec(null="blocksign", hours=80, plants=(Plant("premium_tilt", 0.02), Plant("cross", 0.01))),
        True,
        False,
    ),
}
# computed by a scratch script (this module's `_pins`) on main ff5bfd8 and on the work tree before step 4: the same
PINS: dict[str, object] = {
    "blocksign": [
        "e6d4c82844063ff9",
        "e7c9e109796497a8",
        [["synthetic:none:0.0:24:blocksign:80:plants[cross=0.01,premium_tilt=0.02]:corr0.0:inputs", 24]],
        480,
        480,
    ],
    "harness": [
        "fab1f3334d47301d",
        "530ffb7aa15957ae",
        [["synthetic:slow_reversion:0.2:5:neutral:80:prefix-stable:qv07a11e8b:inputs", 22]],
        480,
        480,
    ],
    "inputs": ["2939c25c17f2487e", "d27b9d78002fd81e"],
    "oracles": {
        "funding_tilt": "39ef094a74a84b5d",
        "slow_reversion": "da3bece18a1b0d00",
        "xs_momentum": "5da132bfcdb4ac0a",
    },
    "plain": ["cfc34c9895fb7dd1", "ffce95dc17c12fa1", [["synthetic:cross:0.02:24:bootstrap:50", 21]], 300, 0],
    "planted": [
        "03dc20886266a390",
        "3c2ced457186088c",
        [
            [
                "synthetic:none:0.0:5:neutral:80:plants[funding_tilt=0.02,slow_reversion=0.1,xs_momentum=0.01]"
                ":corr0.3:prefix-stable:qv07a11e8b:inputs",
                23,
            ]
        ],
        480,
        480,
    ],
    "returns": "0ce86350260f19f4",
    "tilts": {
        "cross": "0744e7d907c42cd7",
        "premium_tilt": "5e44e496ccdcc803",
        "xs_short_reversal": "553ee0e976a95301",
    },
}


def _pins(base: Panel) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, (name, (spec, inputs, volumes)) in enumerate(PIN_MARKETS.items()):
        panel = synthetic_panel(base, spec, seed=21 + k, inputs=inputs, quote_volume=VOLUMES if volumes else None)
        out[name] = [
            _frame_digest(panel.frame, ["symbol", "decision_ns"]),
            _frame_digest(panel.funding, ["symbol", "event_ns"]),
            [list(f) for f in panel.files],
            panel.frame.height,
            panel.funding.height,
        ]
    closes = _pin_closes()
    given = null_plant_inputs(4, 41, seed=3, timeframe_ns=D, prefix_stable=False)
    out["inputs"] = [_digest(given.premium), _digest(given.funding)]
    spec = SyntheticSpec(block_len=5, null="neutral", hours=41, plants=PLANTED, plant_corr=0.3)
    rets = synthetic_returns(closes, spec, np.random.default_rng(3), inputs=given)
    out["returns"] = _digest(rets)
    pnls = plant_oracle_pnls(rets, ["xs_momentum", "funding_tilt", "slow_reversion"], inputs=given, plant_corr=0.3)
    out["oracles"] = {s: _digest(p) for s, p in sorted(pnls.items())}
    tilts = plant_tilts(["cross", "xs_short_reversal", "premium_tilt"], np.expm1(rets), inputs=given)
    out["tilts"] = {s: _digest(t) for s, t in sorted(tilts.items())}
    return out


def test_without_market_inputs_the_markets_are_those_of_before(base: Panel) -> None:
    assert SyntheticSpec().market_inputs is False
    assert all(not spec.market_inputs for spec, _i, _v in PIN_MARKETS.values())
    assert _pins(base) == PINS


# ---- the market input


def test_market_inputs_add_one_stable_column_and_mark_the_identity(base: Panel) -> None:
    """The prices, settlements and other columns stay those of the same seed without the input (its own stream
    [seed, 2]); every member of a decision sees the same supply, aligned with the grid as the premium is."""
    spec = SyntheticSpec(block_len=5, null="neutral", hours=50, prefix_stable=True)
    plain = synthetic_panel(base, spec, seed=3, inputs=True, quote_volume=VOLUMES)
    marked = synthetic_panel(base, replace(spec, market_inputs=True), seed=3, inputs=True, quote_volume=VOLUMES)
    assert "stable_usd" not in plain.frame.columns
    assert marked.frame.drop("stable_usd").equals(plain.frame)
    assert marked.funding.equals(plain.funding)
    assert marked.files == [(plain.files[0][0].removesuffix(":inputs") + ":market:inputs", 3)]
    per = (
        marked.frame.group_by("decision_ns")
        .agg(pl.col("stable_usd").n_unique().alias("n"), pl.col("stable_usd").first().alias("v"))
        .sort("decision_ns")
    )
    assert per["n"].to_list() == [1] * per.height and per.height == 50
    level = null_stable_supply(50, seed=3, timeframe_ns=D)
    # as the premium (`PlantInputs`): decision j shows grid row j + 1 (the last decision its own row again)
    assert np.array_equal(per["v"].to_numpy(), np.append(level[1:], level[-1]))
    # no per-symbol inputs needed: the market input stands alone
    alone = synthetic_panel(base, replace(spec, market_inputs=True), seed=3)
    assert alone.frame["stable_usd"].null_count() == 0 and alone.files[0][0].endswith(":market")


def test_the_supply_runs_in_regimes_of_20_to_60_days_each_with_one_sign() -> None:
    lo, hi = STABLE_REGIME_DAYS
    assert (lo, hi) == (20, 60)
    lengths: set[int] = set()
    signs: set[int] = set()
    for seed in range(40):
        regimes = stable_regimes(400, seed=seed, timeframe_ns=D)
        bars = [b for b, _s in regimes]
        assert sum(bars) >= 400 > sum(bars[:-1])  # the last regime covers the end
        assert all(lo <= b <= hi for b in bars)
        assert all(s in (-1, 1) for _b, s in regimes)
        lengths |= set(bars)
        signs |= {s for _b, s in regimes}
        level = null_stable_supply(400, seed=seed, timeframe_ns=D)
        assert level.shape == (400,) and bool((level > 0).all())
        start = 0
        for length, sign in regimes:  # the level follows the sign of its regime
            end = min(start + length - 1, 399)
            if end - start >= lo - 1:
                assert np.sign(level[end] - level[start]) == sign, (seed, start)
            start += length
        assert np.array_equal(null_stable_supply(250, seed=seed, timeframe_ns=D), level[:250])  # prefix stable
        drawn = null_plant_inputs(3, 400, seed=seed, timeframe_ns=D, prefix_stable=True).stable
        assert drawn is not None and np.array_equal(drawn, level)
    assert min(lengths) == lo and max(lengths) == hi and signs == {-1, 1}
    hourly = stable_regimes(24 * 400, seed=1, timeframe_ns=HOUR_NS)  # the regimes are days, whatever the bar
    assert all(24 * lo <= b <= 24 * hi and b % 24 == 0 for b, _s in hourly)


def test_the_supply_draws_from_its_own_stream() -> None:
    """[seed, 2] only: the per-symbol inputs of [seed, 1] are those of before (pinned above), and the supply is
    the same whatever the number of symbols."""
    one = null_plant_inputs(2, 120, seed=8, timeframe_ns=D, prefix_stable=False)
    two = null_plant_inputs(7, 120, seed=8, timeframe_ns=D, prefix_stable=True)
    assert one.stable is not None and two.stable is not None
    assert np.array_equal(one.stable, two.stable)
    assert not np.array_equal(one.stable, null_stable_supply(120, seed=9, timeframe_ns=D))


# ---- the shape


def _null(symbols: int = 12, bars: int = 300, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    market = rng.normal(0.0, 0.02, bars)
    betas = np.linspace(0.3, 2.0, symbols)
    return market[:, None] * betas + rng.normal(0.0, 0.01, (bars, symbols))


def _stable_inputs(stable: np.ndarray) -> PlantInputs:
    return PlantInputs(premium=EMPTY, funding=EMPTY, stable=stable)


def test_the_shape_is_a_tilt_that_reads_the_market_input() -> None:
    assert "stable_beta" in TILT_SHAPES and TILT_SHAPES[-1] == "stable_beta"  # summed last: the old sums keep order
    assert set(MARKET_SHAPES) == {"stable_beta"} and MARKET_SHAPES <= INPUT_SHAPES
    assert (STABLE_DELTA_BARS, STABLE_Z_BARS, STABLE_BETA_BARS) == (7, 55, 60)
    assert PLANT_WARMUP["stable_beta"] == max(STABLE_DELTA_BARS + STABLE_Z_BARS, STABLE_BETA_BARS) == 62


def test_the_stable_beta_tilt_is_causal_and_each_row_sums_to_zero() -> None:
    rets = _null()
    stable = null_stable_supply(301, seed=5, timeframe_ns=D)
    tilt = plant_tilts(["stable_beta"], rets, inputs=_stable_inputs(stable))["stable_beta"]
    warm = PLANT_WARMUP["stable_beta"]
    assert not tilt[:warm].any()
    assert np.allclose(tilt.sum(axis=1), 0.0, atol=1e-12)
    live = np.abs(tilt).sum(axis=1) > 0
    assert live[warm:].mean() > 0.9  # a row without tilt only where the supply's z is exactly 0
    assert np.allclose(np.abs(tilt[live]).max(axis=1), 0.5)  # a rank tilt: the extremes get +-0.5
    k = 150
    later = rets.copy()
    later[k:] = np.random.default_rng(1).standard_normal(later[k:].shape) * 0.05
    moved = stable.copy()
    moved[k:] *= np.exp(np.arange(1, moved.shape[0] - k + 1, dtype=np.float64) * -0.01)
    after = plant_tilts(["stable_beta"], later, inputs=_stable_inputs(moved))["stable_beta"]
    assert np.array_equal(after[: k + 1], tilt[: k + 1])  # row k reads rows < k only
    assert not np.array_equal(after[k + 1 :], tilt[k + 1 :])


def test_the_stable_beta_tilt_takes_the_side_the_supply_trend_names() -> None:
    """A rising net issuance (the supply's change above its own recent mean) favours the high-beta symbols, a
    falling one the low-beta symbols; a supply growing by the same amount every day names no side."""
    rng = np.random.default_rng(2)
    market = rng.normal(0.0, 0.02, 100)
    rets = market[:, None] * np.array([0.5, 1.0, 2.0]) + rng.normal(0.0, 1e-4, (100, 3))
    t = np.arange(101, dtype=np.float64)
    rising = plant_tilts(["stable_beta"], rets, inputs=_stable_inputs(1.0e11 + 1.0e6 * t**2))["stable_beta"]
    falling = plant_tilts(["stable_beta"], rets, inputs=_stable_inputs(1.0e11 - 1.0e6 * t**2))["stable_beta"]
    steady = plant_tilts(["stable_beta"], rets, inputs=_stable_inputs(1.0e11 + 1.0e9 * t))["stable_beta"]
    assert rising[-1].tolist() == [-0.5, 0.0, 0.5]
    assert falling[-1].tolist() == [0.5, 0.0, -0.5]
    assert not steady.any()


def test_a_stable_beta_plant_needs_its_market_input(base: Panel) -> None:
    rets = _null(bars=100)
    with pytest.raises(ValueError, match="stable"):
        plant_tilts(["stable_beta"], rets)
    with pytest.raises(ValueError, match="stable"):
        plant_tilts(["stable_beta"], rets, inputs=PlantInputs(premium=EMPTY, funding=EMPTY))
    with pytest.raises(ValueError, match="grid points"):
        plant_tilts(["stable_beta"], rets, inputs=_stable_inputs(np.ones(100)))  # one row short
    spec = SyntheticSpec(block_len=5, null="neutral", hours=80, plants=(Plant("stable_beta", 0.01),))
    with pytest.raises(ValueError, match="market_inputs"):
        synthetic_panel(base, spec, seed=1, inputs=True)
    planted = synthetic_panel(base, replace(spec, market_inputs=True), seed=1)
    null = synthetic_panel(base, replace(spec, plants=(), market_inputs=True), seed=1)
    assert "stable_beta=0.01" in planted.files[0][0] and planted.files[0][0].endswith(":market")
    assert planted.frame["stable_usd"].equals(null.frame["stable_usd"])  # the plant moves prices, not the supply
    assert not planted.frame["close"].equals(null.frame["close"])


def _closes(symbols: int = 12, bars: int = 300, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vol = np.linspace(0.005, 0.04, symbols)
    return 100.0 * np.exp(np.cumsum(rng.standard_normal((bars, symbols)) * vol, axis=0))


def _spec(strength: float, hours: int = 301) -> SyntheticSpec:
    plants = (Plant("stable_beta", strength),)
    return SyntheticSpec(block_len=5, null="neutral", hours=hours, prefix_stable=True, plants=plants)


def _mean_z(strength: float, *, markets: int = 16, seeds: int = 100, hours: int = 301) -> float:
    closes = _closes()
    zs: list[float] = []
    for seed in range(seeds, seeds + markets):
        inputs = null_plant_inputs(closes.shape[1], hours, seed=seed, timeframe_ns=D, prefix_stable=True)
        rets = synthetic_returns(closes, _spec(strength, hours), np.random.default_rng(seed), inputs=inputs)
        pnl = plant_oracle_pnl("stable_beta", rets, inputs=inputs)
        zs.append(float(np.mean(pnl) / np.std(pnl, ddof=1) * math.sqrt(pnl.shape[0])))
    return float(np.mean(zs))


def test_the_stable_beta_oracle_earns_when_planted_and_not_at_strength_zero() -> None:
    zero, weak, strong = (_mean_z(s) for s in (0.0, 0.001, 0.004))
    assert abs(zero) < 0.5
    assert zero < weak < strong and strong > 2.0
    check = plant_zero(
        "stable_beta",
        _closes(),
        days=300,
        draws=24,
        seed=7,
        block_len=5,
        null="neutral",
        prefix_stable=True,
        timeframe_ns=D,
    )
    assert abs(check.mean) < 0.5 and check.draws == 24


def test_calibrate_plant_fits_a_stable_beta_strength() -> None:
    low, high = (
        calibrate_plant(
            "stable_beta",
            sr,
            _closes(),
            days=200,
            draws=6,
            seed=40,
            block_len=5,
            null="neutral",
            prefix_stable=True,
            timeframe_ns=D,
            iters=12,
        )
        for sr in (1.5, 3.0)
    )
    assert 0.0 < low < high
    target = annual_sr_to_z(1.5, 200)
    assert _mean_z(low, markets=6, seeds=40, hours=201) >= target - 1e-9  # the fitted strength reaches the target
    assert _mean_z(low * 0.9, markets=6, seeds=40, hours=201) < target
