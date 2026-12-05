"""D4-1 (ADR-077): the cost calibration table, pure functions (hand-computed and synthetic cases)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from quant_research.backtest import cost_calibration as cc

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
