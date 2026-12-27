"""fcal (ADR-084 addendum 2026-12-27): the estimator of the real funding coupling and the rule that fixes `c`.

The estimator's definition is held to the synthetic coupling itself: on a market that couples its settled rate to a
planted tilt with size C, the day's slope moves by C, and by nothing like it for another shape."""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import polars as pl
import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.validator import funding_coupling as fc
from quant_research.validator.funding_coupling import Estimate, Matrices
from quant_research.validator.null_pipeline import (
    PLANT_WARMUP,
    Plant,
    PlantShape,
    SyntheticSpec,
    plant_tilts,
    synthetic_panel,
)

N = 24
BARS = 200
NAMES = [f"S{k:02d}USDT" for k in range(N)]
VOLUMES = {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)}
C = 0.0005  # a test value, not a design value
H4 = D // 6


@pytest.fixture(scope="module")
def base() -> Panel:
    days = BARS // 2
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    return Panel(frame, settlements(None, None), [("lake/funding-coupling.parquet", 1)], cfg)


def _pair(base: Panel, shape: PlantShape) -> tuple[Matrices, Matrices]:
    """The same market settled without and with the coupling to `shape`."""
    spec = SyntheticSpec(block_len=5, null="neutral", hours=BARS, prefix_stable=True, plants=(Plant(shape, 0.004),))
    settled = replace(spec, settle_funding=True)
    coupled = replace(settled, funding_coupling=(shape, C))
    return (
        fc.matrices(synthetic_panel(base, settled, seed=3, inputs=True, quote_volume=VOLUMES)),
        fc.matrices(synthetic_panel(base, coupled, seed=3, inputs=True, quote_volume=VOLUMES)),
    )


@pytest.mark.parametrize("shape", fc.SHAPES)
def test_the_slope_recovers_the_planted_coupling_and_only_for_its_shape(base: Panel, shape: PlantShape) -> None:
    plain, coupled = _pair(base, shape)
    np.testing.assert_allclose(plain.rets, coupled.rets, equal_nan=True)  # the coupling moves no price
    for other in fc.SHAPES:
        moved = fc.daily_slopes(coupled, other, min_names=2) - fc.daily_slopes(plain, other, min_names=2)
        moved = moved[np.isfinite(moved)]
        assert moved.shape[0] > BARS // 2
        ratio = float(moved.mean()) / C
        if other == shape:
            # never above C: the planted tilt reads the null returns, the estimator the planted prices
            assert 0.96 <= ratio <= 1.0 and float(moved.max()) / C == pytest.approx(1.0, abs=0.01)
        else:
            assert abs(ratio) < 0.6


def test_an_uncoupled_market_has_no_slope_to_speak_of(base: Panel) -> None:
    plain, _ = _pair(base, "cross")
    for shape in fc.SHAPES:
        slopes = fc.daily_slopes(plain, shape, min_names=2)
        assert abs(float(np.nanmean(slopes))) < 0.1 * C


@pytest.mark.parametrize("shape", fc.SHAPES)
def test_the_tilt_is_the_synthetic_markets_tilt_on_a_full_matrix(shape: PlantShape) -> None:
    rets = np.random.default_rng(7).normal(0.0, 0.02, size=(60, 9))
    m = Matrices(np.arange(60, dtype=np.int64), tuple("abcdefghi"), rets, np.zeros((60, 9)), np.ones((60, 9), bool))
    bars = PLANT_WARMUP[shape]
    mine = fc.daily_tilts(m, shape)
    assert np.isnan(mine[:bars]).all()
    np.testing.assert_allclose(mine[bars:], plant_tilts([shape], np.log1p(rets))[shape][bars:], atol=1e-12)


def test_a_symbol_that_is_not_valid_on_the_day_is_left_out_of_the_ranking() -> None:
    rets = np.random.default_rng(8).normal(0.0, 0.02, size=(30, 6))
    funding = np.random.default_rng(9).normal(0.0, 1e-4, size=(30, 6))
    member = np.ones((30, 6), bool)
    member[25, 0] = False  # not a member on day 25
    rets[22, 1] = np.nan  # a return missing inside day 25's window (3 bars: 22..24)
    funding[25, 2] = np.nan  # no settled rate on day 25
    m = Matrices(np.arange(30, dtype=np.int64), tuple("abcdef"), rets, funding, member)
    tilt = fc.daily_tilts(m, "xs_short_reversal")
    assert np.isnan(tilt[25, :3]).all() and np.isfinite(tilt[25, 3:]).all()
    assert sorted(tilt[25, 3:].tolist()) == [-0.5, 0.0, 0.5]  # ranked among the three valid symbols
    assert np.isfinite(fc.daily_tilts(m, "xs_short_reversal", need_funding=False)[25, 2])
    assert np.isfinite(fc.daily_slopes(m, "xs_short_reversal", min_names=3)[25])
    assert np.isnan(fc.daily_slopes(m, "xs_short_reversal", min_names=4)[25])  # too few valid symbols: no slope
    assert np.isnan(fc.daily_slopes(m, "xs_short_reversal")).all()  # the default asks for 20
    with pytest.raises(ValueError, match="not a return-reading tilt"):
        fc.daily_tilts(m, "funding_tilt")


def test_the_slope_of_a_day_is_the_regression_of_funding_on_twice_the_tilt() -> None:
    rets = np.random.default_rng(10).normal(0.0, 0.02, size=(10, 5))
    m0 = Matrices(np.arange(10, dtype=np.int64), tuple("abcde"), rets, np.zeros((10, 5)), np.ones((10, 5), bool))
    tilt = fc.daily_tilts(m0, "xs_short_reversal")
    funding = np.where(np.isfinite(tilt), 0.0003 + 0.0002 * 2.0 * tilt, 0.0)  # a level plus the coupling
    slopes = fc.daily_slopes(replace(m0, funding=funding), "xs_short_reversal", min_names=2)
    assert np.isnan(slopes[:3]).all()
    np.testing.assert_allclose(slopes[3:], 0.0002, rtol=1e-12)


def _hand_panel() -> Panel:
    frame = pl.DataFrame(
        {
            "decision_ns": [T0, T0, T0 + D, T0 + D, T0 + 2 * D, T0 + 2 * D],
            "symbol": ["AUSDT", "BUSDT"] * 3,
            "exec_open": [100.0, 10.0, 110.0, None, 121.0, 12.0],
            "member": [True, False, True, True, True, True],
        }
    )
    events = [
        ("AUSDT", T0 - 1, 0.9),  # before the first interval: not counted
        ("AUSDT", T0, 0.0001),  # exactly at decision 0: interval 0
        ("AUSDT", T0 + D // 3, 0.0002),
        ("AUSDT", T0 + D, 0.0004),  # exactly at decision 1: interval 1, not 0
        ("AUSDT", T0 + 2 * D, 0.9),  # at the last decision: no interval
        *[("BUSDT", T0 + j * H4, 0.00001 * (j + 1)) for j in range(6)],  # a 4-hour payer: six in interval 0
        ("BUSDT", T0 + D + H4, None),  # an unknown rate makes interval 1 unknown
        ("BUSDT", T0 + D + 2 * H4, 0.0005),
    ]
    funding = pl.DataFrame(
        {
            "symbol": [e[0] for e in events],
            "event_ns": [e[1] for e in events],
            "rate": [e[2] for e in events],
            "mark": [1.0] * len(events),
        },
        schema={"symbol": pl.String, "event_ns": pl.Int64, "rate": pl.Float64, "mark": pl.Float64},
    )
    return Panel(frame, funding, [("lake/hand.parquet", 1)], PanelConfig(D))


def test_matrices_assign_settlements_to_the_interval_that_holds_them() -> None:
    m = fc.matrices(_hand_panel())
    assert m.symbols == ("AUSDT", "BUSDT") and m.starts.tolist() == [T0, T0 + D]
    np.testing.assert_allclose(m.rets[:, 0], [0.1, 0.1])
    assert np.isnan(m.rets[:, 1]).all()  # a missing fill price leaves both intervals without a return
    assert m.funding[0, 0] == pytest.approx(0.0003) and m.funding[1, 0] == pytest.approx(0.0004)
    assert m.funding[0, 1] == pytest.approx(0.00021) and math.isnan(m.funding[1, 1])
    assert m.member.tolist() == [[True, False], [True, True]]


def test_matrices_refuse_a_panel_without_an_interval() -> None:
    panel = _hand_panel()
    one = replace(panel, frame=panel.frame.filter(pl.col("decision_ns") == T0))
    with pytest.raises(ValueError, match="no interval"):
        fc.matrices(one)


def test_a_windows_value_is_the_mean_of_its_monthly_means() -> None:
    slopes = np.array([1.0, 3.0, float("nan"), 4.0, 6.0, 9.0])
    months = ["2020-01", "2020-01", "2020-01", "2020-02", "2020-02", "2020-03"]
    e = fc.window_estimate(slopes, months)
    assert e.months == 3 and e.days == 5 and e.mean == pytest.approx((2.0 + 5.0 + 9.0) / 3)
    assert e.se == pytest.approx(float(np.std([2.0, 5.0, 9.0], ddof=1)) / math.sqrt(3))
    assert e.t == pytest.approx(e.mean / e.se)
    single = fc.window_estimate(slopes[:2], months[:2])
    assert single.mean == 2.0 and single.months == 1 and math.isnan(single.se) and math.isnan(single.t)
    empty = fc.window_estimate(np.array([float("nan")]), ["2020-01"])
    assert empty.months == 0 and empty.days == 0 and math.isnan(empty.mean)
    with pytest.raises(ValueError, match="2 slopes for 1 days"):
        fc.window_estimate(slopes[:2], months[:1])


@pytest.mark.parametrize(
    ("value", "cut"),
    [(0.000129, 0.00012), (0.00012, 0.00012), (0.000999, 0.00099), (1.99e-6, 1.9e-6), (0.5, 0.5), (123.0, 120.0)],
)
def test_round_down_never_rounds_up(value: float, cut: float) -> None:
    assert fc.round_down(value) == cut and fc.round_down(value) <= value


@pytest.mark.parametrize("bad", [0.0, -1e-4, float("nan"), float("inf")])
def test_round_down_refuses_what_is_not_a_positive_number(bad: float) -> None:
    with pytest.raises(ValueError, match="finite positive"):
        fc.round_down(bad)


def _e(mean: float, t: float) -> Estimate:
    return Estimate(mean, abs(mean / t) if t else float("nan"), t, 30, 900)


def test_the_rule_takes_the_smaller_window_of_a_shape_with_evidence_in_both() -> None:
    estimates: dict[PlantShape, dict[str, Estimate]] = {
        "xs_momentum": {"w1": _e(0.000237, 5.0), "w2": _e(0.000158, 2.0)},  # both positive, t at the limit
        "cross": {"w1": _e(0.0003, 6.0), "w2": _e(0.0002, 1.99)},  # one window short of t 2
        "xs_short_reversal": {"w1": _e(0.0003, 6.0), "w2": _e(-0.0001, -3.0)},  # one window negative
    }
    assert fc.fixed_c(estimates) == {"xs_momentum": 0.00015}
    assert fc.grounded(estimates["xs_momentum"]) and not fc.grounded(estimates["cross"])


def test_the_rule_gives_nothing_without_evidence() -> None:
    nan = float("nan")
    estimates: dict[PlantShape, dict[str, Estimate]] = {
        "cross": {"w1": Estimate(0.0002, nan, nan, 1, 20), "w2": _e(0.0002, 9.0)},  # one month: no t
        "xs_momentum": {},  # no window at all
    }
    assert fc.fixed_c(estimates) == {}


def test_the_tilt_ranks_log_returns_as_the_synthetic_market_does() -> None:
    """The synthetic tilt reads log returns (its prices are exp(cumsum)); the panel's returns are simple. Symbol a
    loses more than b over the window (0.75 against 0.81 of the price) although its simple returns sum higher."""
    rets = np.array([[0.5, -0.1], [-0.5, -0.1], [0.0, 0.0], [0.0, 0.0]])
    m = Matrices(np.arange(4, dtype=np.int64), ("a", "b"), rets, np.zeros((4, 2)), np.ones((4, 2), bool))
    assert fc.daily_tilts(m, "xs_short_reversal")[3].tolist() == [0.5, -0.5]  # the lower past return gets +0.5
    np.testing.assert_allclose(
        fc.daily_tilts(m, "xs_short_reversal")[3],
        plant_tilts(["xs_short_reversal"], np.log1p(rets))["xs_short_reversal"][3],
    )
