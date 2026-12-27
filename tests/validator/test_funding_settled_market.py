"""fimpl (ADR-084 addendum 2026-12-27, the funding-omission defect): a synthetic market that SETTLES its funding
(`SyntheticSpec.settle_funding`) and couples the settled rate to a planted price tilt (`funding_coupling`).

Off (the default) the market is the one it always was: the pins of `test_plants`, `test_market_harness` and
`test_synthetic_m1` hold that, untouched. Here: what the switches add, and only that."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

import numpy as np
import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.market import prepare
from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, select_top_liquidity, settlements
from quant_research.strategy.compile import compile_spec
from quant_research.strategy.space import build_point, signal_grid, space_of
from quant_research.validator.null_pipeline import (
    CROSS_VOL_BARS,
    Plant,
    SyntheticSpec,
    hourly_closes,
    stress_latencies,
    synthetic_panel,
    synthetic_returns,
)

NAMES = [f"S{k}USDT" for k in range(6)]
VOLUMES = {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)}
BARS = 120
SEED = 3
STRENGTH = 0.004
C = 0.0005  # 5 bp a day at a full rank: a test value, not a design value (the plan fixes none)
SPEC = SyntheticSpec(block_len=5, null="neutral", hours=BARS, prefix_stable=True, plants=(Plant("cross", STRENGTH),))
SETTLED = replace(SPEC, settle_funding=True)
COUPLED = replace(SETTLED, funding_coupling=("cross", C))
LAG_RATIO = {"lag+1": 0.904, "lagx2": 0.844}  # the coupling a tilt holder pays under a lag stress / unlagged
FULL_ROW = sum((0.5 - j / (len(NAMES) - 1)) ** 2 for j in range(len(NAMES)))  # sum of squares of a full rank row


@pytest.fixture(scope="module")
def base() -> Panel:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    return Panel(frame, settlements(None, None), [("lake/funding-settled.parquet", 1)], cfg)


def _panel(base: Panel, spec: SyntheticSpec, latency_ns: int | None = None) -> Panel:
    return synthetic_panel(base, spec, seed=SEED, inputs=True, quote_volume=VOLUMES, latency_ns=latency_ns)


def _wide(panel: Panel, column: str) -> np.ndarray:
    """The settlements' `column` as a (grid points x symbols) matrix, NaN where null."""
    wide = panel.funding.pivot(on="symbol", index="event_ns", values=column).sort("event_ns")
    return np.column_stack([wide[s].fill_null(float("nan")).to_numpy().astype(np.float64) for s in NAMES])


def _null_and_tilt(base: Panel) -> tuple[np.ndarray, np.ndarray]:
    """(the market's null log returns, the cross tilt read from them BY HAND): row k ranks the symbols by the
    volatility of rows k - CROSS_VOL_BARS .. k - 1, calmest first, 0.5 - rank / (n - 1)."""
    _, _, closes = hourly_closes(base)
    null = synthetic_returns(closes, replace(SPEC, plants=(Plant("cross", 0.0),)), np.random.default_rng(SEED))
    tilt = np.zeros(null.shape)
    for k in range(CROSS_VOL_BARS, null.shape[0]):
        vol = null[k - CROSS_VOL_BARS : k].std(axis=0)
        rank = np.argsort(np.argsort(vol, kind="stable"), kind="stable")
        tilt[k] = 0.5 - rank / (len(NAMES) - 1)
    return null, tilt


def _funding_matrix(panel: Panel) -> tuple[np.ndarray, np.ndarray]:
    """(`Market.funding` (decisions x symbols), fill prices) of the panel as the engines get them."""
    space = space_of("low_vol@1d/v5")
    spec = build_point(space, signal_grid(space)[0])
    frame = select_top_liquidity(panel.frame, spec.universe.n)
    market, _ = prepare(
        spec,
        compile_spec(spec, frame),
        frame,
        panel.funding,
        fidelity="L1",
        config_latency_ns=panel.config.latency_ns,
    )
    assert market.symbols == NAMES and len(market.decisions) == BARS
    return market.funding, market.price


# ---- off: nothing moved


def test_the_switches_are_off_by_default_and_leave_the_identity_alone(base: Panel) -> None:
    assert SPEC.settle_funding is False and SPEC.funding_coupling is None
    plain = _panel(base, SPEC)
    assert ":settled" not in plain.files[0][0] and ":fc[" not in plain.files[0][0]
    assert plain.funding["mark"].null_count() == plain.funding.height  # no price: nothing can be paid
    fund, _ = _funding_matrix(plain)
    assert not fund.any()


# ---- settled: the same market, its settlements priced


def test_a_settled_market_is_the_same_market_with_priced_settlements(base: Panel) -> None:
    plain, settled = _panel(base, SPEC), _panel(base, SETTLED)
    assert settled.frame.equals(plain.frame)  # prices and inputs: not one value moved
    assert settled.funding.select("symbol", "event_ns", "rate").equals(
        plain.funding.select("symbol", "event_ns", "rate")
    )
    assert "price_source" not in settled.funding.columns  # never read as real data (`run.real_settlements`)
    assert settled.files == [(plain.files[0][0].removesuffix(":inputs") + ":settled:inputs", SEED)]
    marks = _wide(settled, "mark")
    assert marks.shape == (BARS, len(NAMES))
    assert np.isfinite(marks[:-1]).all() and np.isnan(marks[-1]).all()  # no bar opens at the last grid point


def test_a_settlement_is_paid_at_the_fill_price_of_the_interval_that_pays_it(base: Panel) -> None:
    """Grid point k's settlement falls in the interval of decision k - 1, whose position was filled at the bar that
    opens there: mark / price is 1, so the engine's funding cell is the rate itself."""
    settled = _panel(base, SETTLED)
    rate = _wide(settled, "rate")
    fund, price = _funding_matrix(settled)
    assert np.isfinite(price[: BARS - 2]).all()
    for k in range(1, BARS - 1):
        assert fund[k - 1] == pytest.approx(rate[k], rel=1e-12, abs=1e-18)
    assert np.abs(fund[: BARS - 2]).sum() > 0.0
    assert not fund[BARS - 2 :].any()  # the last settlement has no price and the last decision no interval


def test_settle_funding_needs_the_inputs_in_the_panel(base: Panel) -> None:
    with pytest.raises(ValueError, match="settle_funding needs inputs=True"):
        synthetic_panel(base, SETTLED, seed=SEED)


# ---- coupled: the settled rate follows the planted tilt, and only the settled rate


def test_the_by_hand_tilt_is_the_one_the_prices_carry(base: Panel) -> None:
    """The premise of the coupling test: planted log returns = null log returns + strength x the tilt."""
    null, tilt = _null_and_tilt(base)
    _, _, closes = hourly_closes(base)
    planted = synthetic_returns(closes, SPEC, np.random.default_rng(SEED))
    assert planted - null == pytest.approx(STRENGTH * tilt, abs=1e-15)
    assert tilt[CROSS_VOL_BARS:].any(axis=1).all() and not tilt[:CROSS_VOL_BARS].any()


def test_the_coupling_adds_twice_c_times_the_next_bars_tilt_to_the_settled_rate_only(base: Panel) -> None:
    settled, coupled = _panel(base, SETTLED), _panel(base, COUPLED)
    assert coupled.frame.equals(settled.frame)  # the funding INPUT column too: the signal a strategy can read
    assert coupled.files == [(settled.files[0][0].removesuffix(":inputs") + f":fc[cross={C!r}]:inputs", SEED)]
    assert np.array_equal(_wide(coupled, "mark"), _wide(settled, "mark"), equal_nan=True)
    _, tilt = _null_and_tilt(base)
    assert tilt.shape[0] == BARS - 1
    added = _wide(coupled, "rate") - _wide(settled, "rate")
    for k in range(BARS):
        want = 2.0 * C * tilt[k + 1] if k + 1 < tilt.shape[0] else np.zeros(len(NAMES))
        assert added[k] == pytest.approx(want, abs=1e-18)
    assert np.abs(added).max() == pytest.approx(C)  # a full rank row: the extremes pay c, with opposite signs
    assert added[CROSS_VOL_BARS:-1].sum(axis=1) == pytest.approx(0.0, abs=1e-18)  # no market-wide funding drift


def test_the_holder_of_the_planted_tilt_pays_the_coupling(base: Panel) -> None:
    """Decision t (at grid point t + 1) holds tilt row t + 2 and pays the settlement of grid point t + 1, which
    carries 2c x tilt row t + 2: per bar the coupling costs the tilt holder 2c x the row's sum of squares."""
    _, tilt = _null_and_tilt(base)
    plain, _ = _funding_matrix(_panel(base, SETTLED))
    fund, _ = _funding_matrix(_panel(base, COUPLED))
    flows: list[float] = []
    for t in range(CROSS_VOL_BARS - 2, BARS - 3):  # decisions whose tilt row t + 2 is a full rank row
        held = tilt[t + 2]
        flows.append(-float(np.dot(held, fund[t] - plain[t])))  # the engines' sign: -w . funding
    assert flows == pytest.approx([-2.0 * C * FULL_ROW] * len(flows), rel=1e-9)
    total = -float(np.sum(tilt[2 : BARS - 1] * fund[: BARS - 3]))
    drawn = -float(np.sum(tilt[2 : BARS - 1] * plain[: BARS - 3]))
    assert total - drawn == pytest.approx(sum(flows), rel=1e-9) and total < 0.0


@pytest.mark.parametrize("stress", ["lag+1", "lagx2"])
def test_under_a_lag_stress_the_tilt_holder_still_pays_but_one_bar_off(base: Panel, stress: str) -> None:
    """Measured, not tuned: at a stressed latency the settlement of grid point k falls in an EARLIER decision's
    interval, whose position holds an older tilt row than the one the settlement carries. The volatility ranks move
    slowly, so the holder pays most of the unlagged amount (the ratio is recorded in the implementation note)."""
    latency = stress_latencies(0, D)[stress]
    bars_late = latency // D
    _, tilt = _null_and_tilt(base)
    plain, _ = _funding_matrix(_panel(base, SETTLED, latency))
    fund, price = _funding_matrix(_panel(base, COUPLED, latency))
    added = fund - plain
    rows = range(CROSS_VOL_BARS - 2, BARS - 3 - bars_late)
    assert all(np.isfinite(price[t]).all() for t in rows)
    paid = sum(-float(np.dot(tilt[t + 2], added[t])) for t in rows)
    unlagged = -2.0 * C * FULL_ROW * len(rows)
    assert paid < 0.0
    ratio = paid / unlagged
    assert ratio == pytest.approx(LAG_RATIO[stress], abs=0.005)  # measured on this market (seed 3, 120 bars)
    # the settlement an interval pays carries the tilt of the bar `bars_late` after the one its position holds
    for t in (CROSS_VOL_BARS, BARS // 2):
        k = t + 1 + bars_late  # the grid point whose settlement falls in decision t's interval
        marks = added[t] / (2.0 * C * tilt[k + 1])
        assert marks == pytest.approx(np.full(len(NAMES), marks[0]), rel=0.2)  # mark / fill price, near 1


# ---- what a coupling may not be


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"settle_funding": False}, "needs settle_funding"),
        ({"funding_coupling": ("cross", 0.0)}, "finite positive"),
        ({"funding_coupling": ("cross", -0.001)}, "finite positive"),
        ({"funding_coupling": ("cross", float("nan"))}, "finite positive"),
        ({"funding_coupling": ("xs_momentum", C)}, "not planted"),
        ({"funding_coupling": ("slow_reversion", C)}, "reads returns only"),
        ({"funding_coupling": ("funding_tilt", C)}, "reads returns only"),
        ({"plants": (Plant("cross", STRENGTH), Plant("funding_tilt", 0.01))}, "input-bound plant"),
        ({"plants": (Plant("cross", STRENGTH), Plant("xs_momentum", 0.01)), "plant_corr": 0.5}, "plant_corr must be 0"),
        ({"plants": ()}, "not planted"),
    ],
)
def test_a_coupling_that_is_not_one_unmixed_return_tilt_of_the_market_is_refused(
    changes: dict[str, object], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        cast(Any, replace)(COUPLED, **changes)
