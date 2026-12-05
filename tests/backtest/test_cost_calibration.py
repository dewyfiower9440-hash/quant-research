"""D4-1 (ADR-077): the cost calibration table, pure functions (hand-computed and synthetic cases)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from quant_research.backtest import cost_calibration as cc
from quant_research.backtest.costs import abdi_ranaldo, corwin_schultz

HOUR = 3_600 * 10**9
DAY = 24 * HOUR
T0 = 1_794_009_600 * 10**9  # 2026-11-07 00:00:00Z, an hour boundary


def _quotes(symbol: str, hour_start: int, n: int, half: float) -> tuple[list[str], np.ndarray, np.ndarray, np.ndarray]:
    """n one-second samples with mid 100 and the given relative half spread."""
    t = hour_start + np.arange(n, dtype=np.int64) * 10**9
    bid = np.full(n, 100.0 * (1 - half))
    ask = np.full(n, 100.0 * (1 + half))
    return [symbol] * n, t, bid, ask


def test_sample_half_spread_is_the_relative_half_spread_and_bad_quotes_are_nan() -> None:
    hs = cc.sample_half_spreads(np.array([99.9, 100.0, 0.0, 101.0]), np.array([100.1, 100.0, 1.0, 100.0]))
    assert hs[0] == pytest.approx(0.001) and hs[1] == 0.0
    assert math.isnan(hs[2]) and math.isnan(hs[3])  # a zero bid, a crossed book


def test_an_hour_counts_only_with_at_least_3240_valid_samples() -> None:
    s1, t1, b1, a1 = _quotes("AAAUSDT", T0, 3_240, 0.0005)
    s2, t2, b2, a2 = _quotes("AAAUSDT", T0 + HOUR, 3_239, 0.0005)
    stats = cc.hourly_half_spreads(
        s1 + s2, np.concatenate([t1, t2]), np.concatenate([b1, b2]), np.concatenate([a1, a2])
    )
    assert [(s.symbol, s.hour_start_ns, s.samples) for s in stats] == [("AAAUSDT", T0, 3_240)]
    assert stats[0].median == pytest.approx(0.0005)


def test_empty_quotes_are_an_error() -> None:
    with pytest.raises(ValueError, match="no quote"):
        cc.hourly_half_spreads([], np.zeros(0, np.int64), np.zeros(0), np.zeros(0))


def _hours(symbol: str, hours: list[int], half: float, *, day0: int = 0) -> list[cc.HourStat]:
    return [cc.HourStat(symbol, T0 + (day0 + d) * DAY + h * HOUR, half, 3_600) for d, h in enumerate(hours)]


def test_a_cell_needs_ten_valid_hours_else_the_lookup_falls_back_one_level() -> None:
    # symbol level = median of every hour; hour 3 has 10 valid hours at 4 bp, hour 5 only 9 at 8 bp
    stats = _hours("AAAUSDT", [3] * 10, 0.0004) + _hours("AAAUSDT", [5] * 9, 0.0008, day0=20)
    stats += _hours("AAAUSDT", [7] * 11, 0.0002, day0=40)
    vols = {(s.symbol, s.hour_start_ns): 0.03 for s in stats}
    table = cc.build_calibration(stats, vols, adv={"AAAUSDT": 1e8}, impact_k={})
    level = table.symbol_level["AAAUSDT"]
    assert level == pytest.approx(float(np.median([s.median for s in stats])))
    assert table.lookup("AAAUSDT", T0 + 3 * HOUR, sigma_daily=0.03, adv=1e8) == pytest.approx(0.0004)
    assert table.lookup("AAAUSDT", T0 + 5 * HOUR, sigma_daily=0.03, adv=1e8) == pytest.approx(level)  # 9 hours
    assert table.steps("AAAUSDT", T0 + 5 * HOUR, sigma_daily=0.03, adv=1e8) == "symbol"


def test_the_fallback_runs_cell_then_hour_then_symbol_then_adv_decile_then_the_prior() -> None:
    # 30 hours at UTC hour 2 on three different weeks: calm (1 bp), middle (2 bp), volatile (6 bp)
    stats: list[cc.HourStat] = []
    vols: dict[tuple[str, int], float] = {}
    for week, (vol, half) in enumerate(((0.01, 0.0001), (0.02, 0.0002), (0.04, 0.0006))):
        for d in range(10):
            start = T0 + (week * 10 + d) * DAY + 2 * HOUR
            stats.append(cc.HourStat("AAAUSDT", start, half, 3_600))
            vols[("AAAUSDT", start)] = vol
    table = cc.build_calibration(stats, vols, adv={"AAAUSDT": 1e8, "BBBUSDT": 2e8}, impact_k={})
    at = T0 + 2 * HOUR
    assert table.steps("AAAUSDT", at, sigma_daily=0.005, adv=1e8) == "symbol_hour_vol"
    assert table.lookup("AAAUSDT", at, sigma_daily=0.005, adv=1e8) == pytest.approx(0.0001)
    assert table.lookup("AAAUSDT", at, sigma_daily=0.09, adv=1e8) == pytest.approx(0.0006)
    assert table.steps("AAAUSDT", at, sigma_daily=math.nan, adv=1e8) == "symbol_hour"  # no vol: no bucket
    assert table.steps("AAAUSDT", T0 + 9 * HOUR, sigma_daily=0.02, adv=1e8) == "symbol"
    assert table.steps("BBBUSDT", at, sigma_daily=0.02, adv=2e8) == "adv_decile"  # no quotes for BBB
    assert table.steps("CCCUSDT", at, sigma_daily=0.02, adv=None) == "prior"
    assert math.isnan(table.lookup("CCCUSDT", at, sigma_daily=0.02, adv=None))  # NaN -> CostModel's prior


def test_a_month_level_from_the_bar_estimators_replaces_the_level_and_keeps_the_hour_shape() -> None:
    stats = _hours("AAAUSDT", [3] * 10, 0.0004) + _hours("AAAUSDT", [7] * 10, 0.0002, day0=20)
    vols = {(s.symbol, s.hour_start_ns): 0.03 for s in stats}
    table = cc.build_calibration(
        stats, vols, adv={"AAAUSDT": 1e8}, impact_k={}, month_level={"AAAUSDT": {"2021-03": 0.0012}}
    )
    level = table.symbol_level["AAAUSDT"]
    march = 1_614_556_800 * 10**9 + 3 * HOUR  # 2021-03-01 03:00Z
    assert table.lookup("AAAUSDT", march, sigma_daily=0.03, adv=1e8) == pytest.approx(0.0012 * 0.0004 / level)
    assert table.steps("AAAUSDT", march, sigma_daily=0.03, adv=1e8) == "month_symbol_hour_vol"


def test_the_estimator_check_accepts_a_rank_correlation_of_at_least_one_half() -> None:
    measured = {f"S{i}": float(i) for i in range(50)}
    good = {f"S{i}": float(i) + (3.0 if i % 7 == 0 else 0.0) for i in range(50)}
    rng = np.random.default_rng(0)
    bad = {f"S{i}": float(v) for i, v in enumerate(rng.permutation(50))}
    ok = cc.estimator_check(measured, good, seed=1)
    assert ok.accepted and ok.rho >= 0.5 and ok.ci_low <= ok.rho <= ok.ci_high and ok.n == 50
    assert not cc.estimator_check(measured, bad, seed=1).accepted
    assert cc.spearman([1.0, 2.0, 3.0], [10.0, 30.0, 20.0]) == pytest.approx(0.5)
    with pytest.raises(ValueError, match="at least 3"):
        cc.estimator_check({"A": 1.0, "B": 2.0}, {"A": 1.0, "B": 2.0}, seed=1)


def test_the_table_round_trips_through_json_and_its_id_is_its_content() -> None:
    stats = _hours("AAAUSDT", [3] * 10, 0.0004)
    vols = {(s.symbol, s.hour_start_ns): 0.03 for s in stats}
    table = cc.build_calibration(stats, vols, adv={"AAAUSDT": 1e8}, impact_k={"AAAUSDT": 0.8})
    again = cc.build_calibration(stats, vols, adv={"AAAUSDT": 1e8}, impact_k={"AAAUSDT": 0.8})
    assert table.version_id == again.version_id and table.version_id.startswith("cost-cal-v1:")
    other = cc.build_calibration(stats, vols, adv={"AAAUSDT": 1e8}, impact_k={"AAAUSDT": 0.9})
    assert other.version_id != table.version_id
    text = cc.to_json(table)
    assert cc.from_json(text) == table and cc.from_json(text).impact_k["AAAUSDT"] == 0.8
    tampered = text.replace("0.8", "0.7")
    with pytest.raises(ValueError, match="sha"):
        cc.from_json(tampered)


def test_calibration_arrays_look_every_bar_and_symbol_up() -> None:
    stats = _hours("AAAUSDT", [3] * 10, 0.0004) + _hours("AAAUSDT", [7] * 10, 0.0002, day0=20)
    vols = {(s.symbol, s.hour_start_ns): 0.03 for s in stats}
    table = cc.build_calibration(stats, vols, adv={"AAAUSDT": 1e8}, impact_k={"AAAUSDT": 0.8})
    decisions = np.array([T0 + 3 * HOUR, T0 + 7 * HOUR], dtype=np.int64)
    sigma = np.full((2, 2), 0.03)
    adv = np.array([[1e8, math.nan], [1e8, math.nan]])
    half, k = cc.calibration_arrays(table, ["AAAUSDT", "ZZZUSDT"], decisions, sigma, adv)
    assert half.shape == (2, 2) and k.shape == (2,)
    assert half[0, 0] == pytest.approx(0.0004) and half[1, 0] == pytest.approx(0.0002)
    assert math.isnan(half[0, 1]) and k[0] == 0.8 and math.isnan(k[1])  # no quotes, no ADV: the priors


def test_a_month_level_also_serves_a_symbol_without_quotes_before_the_adv_decile() -> None:
    """Review finding 1 (ADR-077 decisions 1-2): a symbol outside the J-block top 50 gets its bar-estimator month
    level; only without one does it fall to the ADV decile. A symbol with quotes but no value for an old month
    keeps its J-block level (the tool fills every month it can)."""
    stats = _hours("AAAUSDT", [3] * 10, 0.0004) + _hours("AAAUSDT", [7] * 10, 0.0002, day0=20)
    vols = {(s.symbol, s.hour_start_ns): 0.03 for s in stats}
    table = cc.build_calibration(
        stats, vols, adv={"AAAUSDT": 1e8}, impact_k={}, month_level={"XYZUSDT": {"2021-03": 0.0015}}
    )
    march = 1_614_556_800 * 10**9 + 3 * HOUR
    assert table.lookup("XYZUSDT", march, sigma_daily=0.03, adv=5e7) == pytest.approx(0.0015)
    assert table.steps("XYZUSDT", march, sigma_daily=0.03, adv=5e7) == "month_symbol"
    april = march + 31 * DAY
    assert table.steps("XYZUSDT", april, sigma_daily=0.03, adv=5e7) == "adv_decile"
    assert table.steps("AAAUSDT", april, sigma_daily=0.03, adv=1e8) == "symbol_hour_vol"


def test_a_zero_symbol_level_does_not_divide_by_zero() -> None:
    table = cc.CostCalibration(
        symbol_level={"AAAUSDT": 0.0},
        cells={"AAAUSDT|3": 0.0001},
        vol_edges={},
        adv_edges=(),
        adv_levels=(),
        month_level={"AAAUSDT": {"2021-03": 0.0015}},
    )
    march = 1_614_556_800 * 10**9 + 3 * HOUR
    assert table.lookup("AAAUSDT", march, sigma_daily=0.03, adv=1e8) == pytest.approx(0.0015)  # shape 1


def test_the_vectorised_arrays_equal_the_lookup_cell_by_cell() -> None:
    """Review finding 2: `calibration_arrays` is vectorised; it must give exactly `lookup`'s value everywhere."""
    rng = np.random.default_rng(7)
    stats: list[cc.HourStat] = []
    vols: dict[tuple[str, int], float] = {}
    for s_i, sym in enumerate(("AAAUSDT", "BBBUSDT")):
        for d in range(40):
            for h in (1, 2, 3):
                start = T0 + d * DAY + h * HOUR
                stats.append(cc.HourStat(sym, start, 0.0001 * (1 + s_i) + 0.00002 * h + 0.00001 * (d % 3), 3_600))
                vols[(sym, start)] = 0.01 * (1 + d % 3)
    table = cc.build_calibration(
        stats,
        vols,
        adv={"AAAUSDT": 1e8, "BBBUSDT": 3e8},
        impact_k={"BBBUSDT": 1.3},
        month_level={"AAAUSDT": {"2026-10": 0.0003}, "CCCUSDT": {"2026-11": 0.0009}},
    )
    symbols = ["AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT"]
    decisions = T0 - 40 * DAY + np.arange(0, 2_000, dtype=np.int64) * HOUR  # 2026-09-28 .. 2026-12-20
    sigma = rng.uniform(0.005, 0.05, (len(decisions), len(symbols)))
    sigma[rng.random(sigma.shape) < 0.1] = math.nan
    adv = rng.uniform(5e7, 5e8, sigma.shape)
    adv[:, 3] = math.nan
    half, k = cc.calibration_arrays(table, symbols, decisions, sigma, adv)

    def one(t: int, ts: int, i: int, s: str) -> float:
        return table.lookup(s, ts, sigma_daily=float(sigma[t, i]), adv=float(adv[t, i]))

    expected = np.array([[one(t, ts, i, s) for i, s in enumerate(symbols)] for t, ts in enumerate(decisions.tolist())])
    np.testing.assert_array_equal(half, expected)
    assert np.isfinite(half[:, :3]).all() and np.isnan(half[:, 3]).all() and k.tolist()[1] == 1.3


def test_a_table_refuses_non_finite_numbers() -> None:
    """Re-review finding 1: a NaN month level made `lookup` and the arrays disagree; the table refuses it."""
    with pytest.raises(ValueError, match="finite"):
        cc.CostCalibration({}, {}, {}, (), (), month_level={"XUSDT": {"2026-09": math.nan}})
    with pytest.raises(ValueError, match="finite"):
        cc.CostCalibration({"XUSDT": math.inf}, {}, {}, (), ())


def test_the_vectorised_arrays_equal_the_lookup_on_every_branch() -> None:
    """Re-review finding 2: a hand-made table that reaches every branch (zero level, no edges, missing bucket
    cells, empty and present ADV deciles, ADV <= 0 / inf, sigma exactly on an edge, NaN sigma)."""
    rng = np.random.default_rng(11)
    cells: dict[str, float] = {}
    for sym in ("AAAUSDT", "ZEROUSDT", "NOEDGEUSDT"):
        for h in range(24):
            if rng.random() < 0.7:
                cells[f"{sym}|{h}"] = float(rng.uniform(1e-5, 5e-4))
            for b in range(3):
                if rng.random() < 0.5:
                    cells[f"{sym}|{h}|{b}"] = float(rng.uniform(1e-5, 5e-4))
    months = {"AAAUSDT": {"2026-10": 3e-4}, "ZEROUSDT": {"2026-11": 2e-4}, "MONTHONLYUSDT": {"2026-12": 9e-4}}
    with_deciles = cc.CostCalibration(
        symbol_level={"AAAUSDT": 2e-4, "ZEROUSDT": 0.0, "NOEDGEUSDT": 1e-4},
        cells=cells,
        vol_edges={"AAAUSDT": (0.01, 0.02), "ZEROUSDT": (0.015, 0.015)},
        adv_edges=tuple(float(x) for x in np.linspace(1e8, 9e8, 9)),
        adv_levels=tuple(float(x) for x in np.linspace(1e-4, 1e-3, 10)),
        month_level=months,
    )
    no_deciles = cc.CostCalibration(
        symbol_level=with_deciles.symbol_level,
        cells=cells,
        vol_edges=with_deciles.vol_edges,
        adv_edges=(),
        adv_levels=(),
        month_level=months,
    )
    symbols = ["AAAUSDT", "ZEROUSDT", "NOEDGEUSDT", "MONTHONLYUSDT", "NONEUSDT"]
    decisions = T0 - 40 * DAY + np.arange(0, 2_400, dtype=np.int64) * HOUR
    sigma = rng.choice([0.005, 0.01, 0.015, 0.02, 0.03, math.nan], size=(len(decisions), len(symbols)))
    adv = rng.choice([math.nan, math.inf, -1.0, 0.0, 1e8, 5e8, 9e8, 2e9], size=sigma.shape)
    for table in (with_deciles, no_deciles):
        half, _ = cc.calibration_arrays(table, symbols, decisions, sigma, adv)
        expected = np.array(
            [
                [
                    table.lookup(s, ts, sigma_daily=float(sigma[t, i]), adv=float(adv[t, i]))
                    for i, s in enumerate(symbols)
                ]
                for t, ts in enumerate(decisions.tolist())
            ]
        )
        np.testing.assert_array_equal(half, expected)
    steps = {
        with_deciles.steps(s, ts, sigma_daily=float(sigma[t, i]), adv=float(adv[t, i]))
        for t, ts in enumerate(decisions.tolist())
        for i, s in enumerate(symbols)
    }
    assert {"symbol_hour_vol", "symbol_hour", "symbol", "month_symbol", "adv_decile", "prior"} <= steps


# --- step 6: the pieces the calibration tool computes -----------------------------------------------------------


def test_hourly_mid_vol_is_the_daily_scaled_std_of_minute_mid_returns() -> None:
    """One sample per second for an hour; the mid alternates +-0.1 % each minute: std of minute log returns
    times sqrt(1440)."""
    n = 3_600
    t = T0 + np.arange(n, dtype=np.int64) * 10**9
    minute = np.arange(n) // 60
    mid = np.where(minute % 2 == 0, 100.0, 100.1)
    vols = cc.hourly_mid_vol(["AAAUSDT"] * n, t, mid * 0.9999, mid * 1.0001)
    r = np.diff(np.log(np.where(np.arange(60) % 2 == 0, 100.0, 100.1)))
    assert vols[("AAAUSDT", T0)] == pytest.approx(float(np.std(r, ddof=1)) * math.sqrt(1_440), rel=1e-9)
    few = cc.hourly_mid_vol(["AAAUSDT"] * 120, t[:120], mid[:120], mid[:120])
    assert few == {}  # fewer than 30 minutes: no estimate


def test_bar_estimators_are_half_spreads_from_hourly_bars() -> None:
    highs = [101.0, 101.2, 100.9, 101.1]
    lows = [99.0, 99.3, 99.1, 99.2]
    closes = [100.0, 100.5, 99.8, 100.3]
    cs, ar = cc.bar_half_spreads(highs, lows, closes)
    pairs = [corwin_schultz(highs[i], lows[i], highs[i + 1], lows[i + 1]) for i in range(3)]
    assert cs == pytest.approx(float(np.mean(pairs)) / 2)
    assert ar == pytest.approx(abdi_ranaldo(closes, highs, lows) / 2)
    one = cc.bar_half_spreads([101.0], [99.0], [100.0])  # one bar: no pair, no estimate
    assert math.isnan(one[0]) and math.isnan(one[1])


def test_month_levels_scale_the_estimator_by_the_adv_decile_ratio_of_the_j_block() -> None:
    measured = {"AAAUSDT": 0.0002, "BBBUSDT": 0.0004}
    estimated_j = {"AAAUSDT": 0.0004, "BBBUSDT": 0.0008}  # ratio 0.5 for both
    adv_j = {"AAAUSDT": 1e9, "BBBUSDT": 1e8}
    history = {"AAAUSDT": {"2021-03": 0.001}, "CCCUSDT": {"2021-03": 0.002}}
    adv_hist = {"AAAUSDT": {"2021-03": 1e9}, "CCCUSDT": {"2021-03": 5e7}}
    levels, ratio = cc.month_levels(measured, estimated_j, adv_j, history, adv_hist)
    assert ratio == pytest.approx(0.5)
    assert levels["AAAUSDT"]["2021-03"] == pytest.approx(0.0005)
    assert levels["CCCUSDT"]["2021-03"] == pytest.approx(0.001)  # outside the measured: same decile ratio


def test_depth_impact_k_inverts_the_square_root_law_on_a_linear_book() -> None:
    """A book holding 1e6 notional per 1 % on the buy side: a 1e5 order moves the price 0.1 %."""
    pcts = np.array([0.2, 1.0, 2.0, 3.0, 4.0, 5.0])
    notional = pcts * 1e6
    k = cc.depth_impact_k(pcts, notional, q=1e5, sigma_daily=0.02, adv=1e8, impact_y=0.7)
    assert k == pytest.approx(0.001 / (0.7 * 0.02 * math.sqrt(1e5 / 1e8)), rel=1e-9)
    assert math.isnan(cc.depth_impact_k(pcts, notional, q=1e7, sigma_daily=0.02, adv=1e8, impact_y=0.7))  # beyond 5 %


def test_repriced_sr_moves_the_cost_difference_evenly_over_the_days() -> None:
    pnl = np.array([0.01, -0.005, 0.008, 0.002, -0.001])
    same = cc.repriced_sr(pnl, costs_fraction=0.01, ratio=1.0)
    assert same == pytest.approx(float(np.mean(pnl) / np.std(pnl, ddof=1)))
    dearer = cc.repriced_sr(pnl, costs_fraction=0.01, ratio=2.0)  # 1 % more cost spread over 5 days
    assert dearer == pytest.approx(float(np.mean(pnl - 0.002) / np.std(pnl, ddof=1)))


# --- step 6 review fixes -------------------------------------------------------------------------------------------


def test_level_is_the_month_or_symbol_level_without_the_hour_shape_and_uses_the_adv_decile() -> None:
    """Review finding 1: re-pricing a whole run needs the symbol's level, not one UTC hour's cell."""
    table = cc.CostCalibration(
        symbol_level={"AAAUSDT": 2e-4},
        cells={"AAAUSDT|3": 9e-4},
        vol_edges={},
        adv_edges=tuple(float(x) for x in np.linspace(1e8, 9e8, 9)),
        adv_levels=tuple(float(x) for x in np.linspace(1e-4, 1e-3, 10)),
        month_level={"AAAUSDT": {"2021-03": 5e-4}, "XYZUSDT": {"2021-03": 7e-4}},
    )
    march = 1_614_556_800 * 10**9 + 3 * HOUR
    assert table.level("AAAUSDT", T0 + 3 * HOUR, adv=None) == pytest.approx(2e-4)  # not the 9 bp cell
    assert table.level("AAAUSDT", march, adv=None) == pytest.approx(5e-4)
    assert table.level("XYZUSDT", march, adv=None) == pytest.approx(7e-4)
    assert table.level("ZZZUSDT", march, adv=5e8) == pytest.approx(table.adv_levels[5])
    assert math.isnan(table.level("ZZZUSDT", march, adv=None))


def test_breakeven_multiple_is_where_the_mean_pnl_after_scaled_costs_is_zero() -> None:
    """Review finding 2: total pnl 0.01 net of costs 0.02 (fractions of capital) breaks even at 1.5x the costs."""
    pnl = np.array([0.004, 0.003, 0.003])
    assert cc.breakeven_multiple(pnl, costs_fraction=0.02) == pytest.approx(1.5)
    assert cc.repriced_sr(pnl, costs_fraction=0.02, ratio=1.5) == pytest.approx(0.0, abs=1e-12)
    assert cc.breakeven_multiple(np.array([-0.01, -0.01]), costs_fraction=0.01) is None  # loses before costs
    assert cc.breakeven_multiple(pnl, costs_fraction=0.0) is None


def test_impact_k_is_fitted_by_least_squares_per_adv_decile() -> None:
    """Review finding 3 (ADR-077 decision 3): y = k x per ADV decile, k = sum(xy) / sum(xx); deciles without
    points take the overall fit."""
    rng = np.random.default_rng(5)
    points: list[tuple[float, float, float]] = []
    for adv, k in ((1e7, 2.0), (1e9, 0.5)):
        for _ in range(50):
            x = float(rng.uniform(1e-4, 1e-3))
            points.append((adv, x, k * x))
    edges, ks = cc.fit_impact_k_by_adv_decile(points)
    assert len(edges) == 9 and len(ks) == 10
    assign = cc.assign_impact_k({"LOW": 1e7, "HIGH": 1e9}, edges, ks)
    assert assign["LOW"] == pytest.approx(2.0) and assign["HIGH"] == pytest.approx(0.5)
    with pytest.raises(ValueError, match="no impact"):
        cc.fit_impact_k_by_adv_decile([])


def test_hourly_mid_vol_uses_only_consecutive_minutes() -> None:
    """Review finding 5: a gap of several minutes is not one minute's return."""
    minutes = [m for m in range(60) if not 20 <= m < 30]  # a 10-minute collector gap
    t = np.asarray([T0 + m * 60 * 10**9 for m in minutes], dtype=np.int64)
    mid = np.asarray([100.0 if m < 25 else 105.0 for m in minutes])  # the jump falls inside the gap
    vols = cc.hourly_mid_vol(["AAAUSDT"] * len(t), t, mid, mid)
    assert vols[("AAAUSDT", T0)] == pytest.approx(0.0, abs=1e-12)  # no consecutive-minute move at all


def test_month_levels_use_each_decile_its_own_ratio() -> None:
    """Review finding 4: two ADV deciles with different measured / estimated ratios."""
    measured = {f"L{i}": 0.0004 for i in range(5)} | {f"H{i}": 0.0001 for i in range(5)}
    estimated = {f"L{i}": 0.0002 for i in range(5)} | {f"H{i}": 0.0002 for i in range(5)}  # ratio 2 vs 0.5
    adv_j = {f"L{i}": 1e7 * (1 + i / 100) for i in range(5)} | {f"H{i}": 1e9 * (1 + i / 100) for i in range(5)}
    history = {"LOWX": {"2021-03": 0.001}, "HIGHX": {"2021-03": 0.001}}
    adv_hist = {"LOWX": {"2021-03": 1e7}, "HIGHX": {"2021-03": 2e9}}
    levels, _ = cc.month_levels(measured, estimated, adv_j, history, adv_hist)
    assert levels["LOWX"]["2021-03"] == pytest.approx(0.002) and levels["HIGHX"]["2021-03"] == pytest.approx(0.0005)


def test_an_hour_with_too_few_consecutive_minute_returns_has_no_vol() -> None:
    """Re-review finding 1: 30 minutes every other minute have no consecutive pair (the std was None and the tool
    crashed); two 15-minute blocks have 28 returns, below the 29 an hour of 30 minutes gives."""
    alternate = [T0 + m * 120 * 10**9 for m in range(30)]
    t = np.asarray(alternate, dtype=np.int64)
    mid = 100.0 + np.arange(30, dtype=np.float64)
    assert cc.hourly_mid_vol(["AAAUSDT"] * 30, t, mid, mid) == {}
    blocks = [T0 + m * 60 * 10**9 for m in [*range(15), *range(30, 45)]]
    t2 = np.asarray(blocks, dtype=np.int64)
    assert cc.hourly_mid_vol(["AAAUSDT"] * 30, t2, mid, mid) == {}


def test_impact_k_deciles_are_cut_on_one_adv_per_symbol() -> None:
    """Re-review finding 2: a symbol with many points must not move the decile edges (one ADV per symbol, as
    the spread deciles)."""
    points = [(1e7, 1e-3, 2e-3)] * 500 + [(float(a), 1e-3, 1e-3) for a in np.linspace(1e8, 1e9, 9)]
    edges, _ = cc.fit_impact_k_by_adv_decile(points)
    expected = np.quantile(np.asarray([1e7, *np.linspace(1e8, 1e9, 9)]), np.arange(1, 10) / 10)
    np.testing.assert_allclose(edges, expected)
