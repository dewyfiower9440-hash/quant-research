"""Phase 4 step 3: S1 IC screening (pure part). Labels start at the first fill after the decision
(exec_open at d + latency), cross-sectional Spearman IC, Newey-West HAC t, event-conditional return."""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.search.s1 import (
    IcFeatureEvaluator,
    S1Config,
    S1Result,
    evaluate_s1,
    expected_weight,
    exposure_proxy,
    forward_labels,
    hac_t,
    ic_by_decision,
)
from quant_research.strategy.space import SPACES, Point, build_point
from quant_research.strategy.spec import Node, StrategySpec

M = 60 * 10**9
H = 60 * M
T0 = 1_767_225_600 * 10**9


def _mean(s: pl.Series) -> float:
    values = [float(v) for v in s.to_list()]
    return sum(values) / len(values)


def _reference_hac_t(x: list[float], lags: int) -> float:
    """Textbook Newey-West (Bartlett kernel) t of the mean, written as plain loops."""
    t = len(x)
    m = sum(x) / t
    d = [v - m for v in x]
    s = sum(v * v for v in d) / t
    for lag in range(1, lags + 1):
        g = sum(d[i] * d[i - lag] for i in range(lag, t)) / t
        s += 2 * (1 - lag / (lags + 1)) * g
    return m / math.sqrt(s / t)


@pytest.mark.parametrize("lags", [0, 1, 3])
def test_hac_t_matches_the_textbook_formula_on_a_fixed_case(lags: int) -> None:
    x = [0.3, -0.1, 0.4, 0.2, -0.05, 0.25, 0.1, -0.2, 0.35, 0.05]
    got = hac_t(np.asarray(x), lags)
    assert got is not None
    assert got == pytest.approx(_reference_hac_t(x, lags), rel=1e-12)


def test_hac_t_is_undefined_for_too_few_or_constant_samples() -> None:
    assert hac_t(np.asarray([0.1]), 0) is None
    assert hac_t(np.asarray([0.2, 0.2, 0.2]), 1) is None
    with pytest.raises(ValueError, match="lags"):
        hac_t(np.asarray([0.1, 0.2]), -1)


def test_ic_reproduces_a_known_rank_correlation_on_synthetic_data() -> None:
    rng = np.random.default_rng(42)
    t, n, rho = 600, 60, 0.3
    s = rng.standard_normal((t, n))
    y = rho * s + math.sqrt(1 - rho**2) * rng.standard_normal((t, n))
    frame = pl.DataFrame(
        {
            "decision_ns": np.repeat(np.arange(t), n),
            "signal": s.ravel(),
            "label": y.ravel(),
        }
    )
    ic = ic_by_decision(frame, min_cross_section=3)
    expected = 6 / math.pi * math.asin(rho / 2)  # Spearman of a bivariate normal with Pearson rho
    assert ic.height == t
    assert _mean(ic["ic"]) == pytest.approx(expected, abs=0.02)


def test_ic_skips_decisions_with_too_small_a_cross_section_or_a_constant_signal() -> None:
    frame = pl.DataFrame(
        {
            "decision_ns": [1, 1, 2, 2, 2, 3, 3, 3],
            "signal": [1.0, 2.0, 1.0, 2.0, 3.0, 5.0, 5.0, 5.0],
            "label": [0.1, 0.2, 0.3, 0.1, 0.2, 0.1, 0.2, 0.3],
        }
    )
    ic = ic_by_decision(frame, min_cross_section=3)
    assert ic["decision_ns"].to_list() == [2]
    assert ic["ic"].to_list() == pytest.approx([-0.5])


def test_the_label_is_the_return_from_the_first_fill_after_the_decision() -> None:
    frame = pl.DataFrame(
        {
            "symbol": ["A"] * 4 + ["B"] * 4,
            "decision_ns": [1, 2, 3, 4] * 2,
            "exec_open": [100.0, 110.0, 121.0, 133.1, 50.0, 40.0, 30.0, 20.0],
        }
    )
    lab = forward_labels(frame, 2).sort(["symbol", "decision_ns"])
    got = lab["label"].to_list()
    assert got[:2] == pytest.approx([0.21, 0.21])
    assert got[4:6] == pytest.approx([-0.4, -0.5])
    assert got[2] is None and got[3] is None and got[6] is None  # no label past the panel end


def _random_walk_panel(symbols: int, days: int, seed: int) -> Panel:
    rng = np.random.default_rng(seed)
    n = days * 1_440
    frames: list[pl.DataFrame] = []
    names = [f"S{k:02d}USDT" for k in range(symbols)]
    for name in names:
        price = 100.0 * np.exp(np.cumsum(0.001 * rng.standard_normal(n)))
        frames.append(
            pl.DataFrame(
                {
                    "symbol": [name] * n,
                    "event_ns": T0 + np.arange(n) * M,
                    "open": price,
                    "high": price * 1.0005,
                    "low": price * 0.9995,
                    "close": price,
                    "volume": np.full(n, 10.0),
                    "quote_volume": np.full(n, 1_000.0),
                    "available_ns": T0 + np.arange(n) * M + 2 * M,
                }
            )
        )
    minutes = pl.concat(frames)
    cfg = PanelConfig(H)
    decisions = decision_grid(T0, T0 + (days * 24 - 2) * H, cfg)
    frame = assemble(decisions, names, minutes, cfg)
    return Panel(frame, settlements(None, None), [("lake/rw.parquet", 1)], cfg)


@pytest.fixture(scope="module")
def rw_panel() -> Panel:
    return _random_walk_panel(symbols=16, days=20, seed=9)


def test_a_past_only_feature_has_no_ic_on_a_random_walk_while_a_leaky_label_would(rw_panel: Panel) -> None:
    feature = Node(op="ret", args=(Node(op="close"),), window=1)
    rec = IcFeatureEvaluator(S1Config(horizon_bars=1)).evaluate(feature, 1, rw_panel)
    assert rec.ic is not None and abs(rec.ic) < 0.03
    assert rec.samples > 400
    # the detector works: a label that starts at the feature bar's own open overlaps the feature
    frame = rw_panel.frame.sort(["symbol", "decision_ns"])
    leaky = frame.with_columns(
        (pl.col("close") / pl.col("open") - 1).alias("signal"),
        (pl.col("close") / pl.col("open") - 1).alias("label"),
    )
    leaky_ic = ic_by_decision(leaky.select("decision_ns", "signal", "label"), min_cross_section=3)
    assert _mean(leaky_ic["ic"]) > 0.9


def test_a_feature_equal_to_the_future_return_is_detected_as_perfect_ic(rw_panel: Panel) -> None:
    labels = forward_labels(rw_panel.frame, 3).rename({"label": "signal"})
    both = labels.join(forward_labels(rw_panel.frame, 3), on=["symbol", "decision_ns"])
    ic = ic_by_decision(both.select("decision_ns", "signal", "label"), min_cross_section=3)
    assert _mean(ic["ic"]) == pytest.approx(1.0)


def test_evaluate_s1_reports_ic_event_return_net_of_cost_and_flags(rw_panel: Panel) -> None:
    point = Point.of(
        "momentum",
        {"lookback": 24, "quantile": 0.8},
        {"side": "long_short", "smooth": 0, "universe_n": 8, "sizing": "equal", "time_stop": 0},
    )
    spec = build_point(SPACES["momentum"], point)
    res = evaluate_s1(spec, rw_panel, S1Config(horizon_bars=6, round_trip_cost=0.0016))
    assert res.horizon_bars == 6
    assert res.ic_samples > 300 and res.event_samples > 300
    assert res.ic_mean is not None and abs(res.ic_mean) < 0.05  # random walk: no edge
    assert res.event_mean is not None and res.event_mean_net is not None
    assert res.event_mean_net == pytest.approx(res.event_mean - 0.0016)
    assert "funding_not_modelled" in res.flags and "cost_uncalibrated" in res.flags
    m = res.metrics()
    assert m["horizon_bars"] == 6 and m["score"] == res.score()


def _momentum_spec() -> StrategySpec:
    point = Point.of(
        "momentum",
        {"lookback": 24, "quantile": 0.8},
        {"side": "long_short", "smooth": 0, "universe_n": 8, "sizing": "equal", "time_stop": 0},
    )
    return build_point(SPACES["momentum"], point)


def test_per_symbol_round_trips_equal_to_the_prior_give_the_prior_result(rw_panel: Panel) -> None:
    """D4-1 (ADR-077 decision 9): the switch off, or every symbol at the prior, is the S1 of before."""
    spec = _momentum_spec()
    base = evaluate_s1(spec, rw_panel, S1Config(horizon_bars=6))
    syms = sorted(set(rw_panel.frame["symbol"].to_list()))
    same = evaluate_s1(spec, rw_panel, S1Config(horizon_bars=6, round_trip_by_symbol=dict.fromkeys(syms, 0.0016)))
    assert base.event_mean is not None and same.event_mean is not None
    assert same.event_mean == pytest.approx(base.event_mean, rel=1e-12, abs=1e-15)
    assert same.event_mean_net == pytest.approx(base.event_mean_net, rel=1e-12, abs=1e-15)


def test_per_symbol_round_trips_charge_each_position_its_own_cost(rw_panel: Panel) -> None:
    """A dearer symbol lowers the net event return; symbols left out keep the scalar prior."""
    spec = _momentum_spec()
    base = evaluate_s1(spec, rw_panel, S1Config(horizon_bars=6))
    syms = sorted(set(rw_panel.frame["symbol"].to_list()))
    dear = evaluate_s1(spec, rw_panel, S1Config(horizon_bars=6, round_trip_by_symbol={syms[0]: 0.05}))
    cheap = evaluate_s1(spec, rw_panel, S1Config(horizon_bars=6, round_trip_by_symbol=dict.fromkeys(syms, 0.0)))
    assert base.event_mean_net is not None and dear.event_mean_net is not None and cheap.event_mean_net is not None
    assert dear.event_mean_net < base.event_mean_net < cheap.event_mean_net
    assert dear.event_mean == pytest.approx(base.event_mean)  # the gross return does not change
    assert cheap.event_mean_net == pytest.approx(base.event_mean, rel=1e-9)  # zero cost: net = gross


def _sized(method: str, n: int, lev: float) -> StrategySpec:
    spec = _momentum_spec()
    sizing = spec.sizing.model_copy(update={"method": method, "max_leverage": lev})
    return spec.model_copy(update={"sizing": sizing, "universe": spec.universe.model_copy(update={"n": n})})


def test_the_exposure_proxy_averages_every_decisions_gross_capped_at_the_leverage() -> None:
    """ADR-070 decision 1: a decision without a position counts 0 (share of active decisions x their gross)."""
    spec = _sized("equal", 8, 1.0)
    assert exposure_proxy(spec, [0.0, 0.0, 0.25, 0.5]) == pytest.approx(0.75 / 4)
    assert exposure_proxy(spec, [0.0, 0.0]) == 0.0
    assert exposure_proxy(spec, [3.0, 0.0]) == pytest.approx(0.5)  # 3.0 capped at lev 1.0
    assert exposure_proxy(spec, []) is None


@pytest.mark.parametrize(
    ("method", "n", "lev", "sigma", "weight"),
    [
        ("equal", 8, 1.0, 0.8, 1.0 / 8),
        ("equal_capped", 8, 1.0, 0.8, 0.1),  # lev / n = 0.125 is above the per-name cap
        ("equal_capped", 20, 1.0, 0.8, 1.0 / 20),  # below the cap: as equal
        ("vol_target", 8, 1.0, 0.6, (0.15 / 0.6) / 8),  # S2's min(target / sigma, lev) / n
        ("vol_target", 8, 1.0, 0.05, 1.0 / 8),  # a calm name: capped at lev / n
        ("vol_target", 8, 1.0, float("nan"), 0.0),  # no volatility estimate yet: no position (as S2)
        ("portfolio_vol_target", 8, 1.0, 0.6, 0.1),  # its per-name cap: an upper bound
    ],
)
def test_the_expected_weight_of_a_name_follows_s2s_sizing_rule(
    method: str, n: int, lev: float, sigma: float, weight: float
) -> None:
    spec = _sized(method, n, lev)
    out = pl.DataFrame({"s": [sigma]}).select(expected_weight(spec, pl.col("s")).alias("w"))["w"][0]
    assert out == pytest.approx(weight)


def _proxy_by_hand(spec: StrategySpec, panel: Panel) -> float:
    """S2's tradable names (the daily top n by liquidity), each with lev / n (equal sizing), per decision of the S1
    rows, averaged over every decision."""
    from quant_research.backtest.panel import select_top_liquidity
    from quant_research.strategy.compile import compile_spec, order

    full = order(panel.frame)
    sig = compile_spec(spec, full).frame
    chosen = select_top_liquidity(full, spec.universe.n).select("symbol", "decision_ns", "selected", "member")
    rows = sig.join(chosen, on=["symbol", "decision_ns"]).filter(pl.col("member"))
    gross: dict[int, float] = {}
    for d, long_, short_, sel in rows.select("decision_ns", "long", "short", "selected").iter_rows():
        traded = bool(sel) and bool(long_) != bool(short_)
        gross[int(d)] = gross.get(int(d), 0.0) + (spec.sizing.max_leverage / spec.universe.n if traded else 0.0)
    return sum(min(g, spec.sizing.max_leverage) for g in gross.values()) / len(gross)


@pytest.mark.parametrize("n", [8, 3])
def test_evaluate_s1_counts_only_the_names_s2_would_trade(rw_panel: Panel, n: int) -> None:
    """Review of step 3: S2 trades the daily top-n by liquidity, not every member; counting all 16 members against
    lev / n made a sparse point look exposed (0.71 against 0.33 here at n = 8)."""
    spec = _sized("equal", n, 1.0)
    res = evaluate_s1(spec, rw_panel, S1Config(horizon_bars=6))
    expected = _proxy_by_hand(spec, rw_panel)
    assert res.exposure_proxy == pytest.approx(expected)
    assert 0.0 < expected < 1.0  # precondition: some decisions trade, not all at full gross


def test_the_exposure_proxy_round_trips_through_the_trial_metrics(rw_panel: Panel) -> None:
    res = evaluate_s1(_momentum_spec(), rw_panel, S1Config(horizon_bars=6))
    assert res.exposure_proxy is not None
    assert S1Result.from_metrics(res.metrics()) == res  # the proxy survives a resume
    old = {k: v for k, v in res.metrics().items() if k != "exposure_proxy"}
    assert S1Result.from_metrics(old).exposure_proxy is None  # an S1 trial recorded before the proxy


def test_a_volatility_sized_proxy_is_below_the_equal_one_on_volatile_names(rw_panel: Panel) -> None:
    """`vol_target` weights min(0.15 / sigma_ann, lev) / n: on the random-walk panel (hourly sigma about 1 %, annual
    about 0.9) a name holds about a sixth of lev / n, and nothing before the volatility window is full."""
    equal = evaluate_s1(_sized("equal", 8, 1.0), rw_panel, S1Config(horizon_bars=6)).exposure_proxy
    vol = evaluate_s1(_sized("vol_target", 8, 1.0), rw_panel, S1Config(horizon_bars=6)).exposure_proxy
    assert equal is not None and vol is not None
    assert 0.0 < vol < equal / 2


def test_s1_ignores_warm_up_rows(rw_panel: Panel) -> None:
    decisions = sorted(set(rw_panel.frame["decision_ns"].to_list()))
    late = Panel(rw_panel.frame, rw_panel.funding, rw_panel.files, rw_panel.config, decisions[len(decisions) // 2])
    feature = Node(op="ret", args=(Node(op="close"),), window=1)
    full = IcFeatureEvaluator(S1Config(horizon_bars=1)).evaluate(feature, 1, rw_panel)
    half = IcFeatureEvaluator(S1Config(horizon_bars=1)).evaluate(feature, 1, late)
    assert half.samples < full.samples * 0.6


@pytest.mark.parametrize(
    "make",
    [
        lambda: S1Config(horizon_bars=0),
        lambda: S1Config(round_trip_cost=-0.1),
        lambda: S1Config(min_cross_section=1),
        lambda: S1Config(round_trip_by_symbol={"AAA": -0.001}),
        lambda: S1Config(round_trip_by_symbol={"AAA": math.nan}),
    ],
)
def test_malformed_s1_settings_are_rejected(make: Callable[[], object]) -> None:
    with pytest.raises(ValueError):
        make()


def test_s1_score_needs_30_events_and_shrinks_small_samples() -> None:
    """v2.2 B1 (root-cause 1-b, ADR-046): an S1 trial with 3 events reached HAC t = 35 and was promoted top-k in
    every batch. Below 30 events (or 30 IC decisions) the score is -inf; above, t * n / (n + 30)."""
    from quant_research.search.s1 import MIN_S1_SAMPLES, S1Result

    def result(events: int, ic: int, t: float | None) -> S1Result:
        return S1Result(24, 0.01, 1.0, ic, 0.02, 0.022, t, events, ())

    assert MIN_S1_SAMPLES == 30
    assert result(3, 500, 35.08).score() == -math.inf  # the real case (trial 3741)
    assert result(500, 12, 4.0).score() == -math.inf  # too few IC decisions
    assert result(30, 30, 4.0).score() == pytest.approx(4.0 * 30 / 60)
    assert result(970, 1_000, 4.0).score() == pytest.approx(4.0 * 970 / 1_000)
    assert result(500, 500, None).score() == -math.inf


def test_the_selection_does_not_depend_on_the_row_order_of_the_frame(rw_panel: Panel) -> None:
    """perf1: S1 reads the selection of the panel's own frame object, not of its re-ordered copy."""
    from quant_research.backtest.panel import compute_top_liquidity
    from quant_research.strategy.compile import order

    keys = ["symbol", "decision_ns"]
    for n in (3, 8):
        held = compute_top_liquidity(rw_panel.frame, n).filter(pl.col("selected")).select(keys).sort(keys)
        ordered = compute_top_liquidity(order(rw_panel.frame), n).filter(pl.col("selected")).select(keys).sort(keys)
        shuffled = (
            compute_top_liquidity(rw_panel.frame.sample(fraction=1.0, shuffle=True, seed=n), n)
            .filter(pl.col("selected"))
            .select(keys)
            .sort(keys)
        )
        assert held.height > 0 and held.equals(ordered) and held.equals(shuffled)


def test_the_candidates_of_a_batch_share_one_selection(rw_panel: Panel) -> None:
    from quant_research.backtest.panel import selection_cache_info

    panel = Panel(rw_panel.frame.clone(), rw_panel.funding, rw_panel.files, rw_panel.config)  # a frame of its own
    spec = _sized("equal", 3, 1.0)
    before = selection_cache_info()
    first = evaluate_s1(spec, panel, S1Config(horizon_bars=6))
    second = evaluate_s1(_sized("vol_target", 3, 1.0), panel, S1Config(horizon_bars=6))
    again = evaluate_s1(spec, panel, S1Config(horizon_bars=6))
    after = selection_cache_info()
    assert (after.misses - before.misses, after.hits - before.hits) == (1, 2)
    assert again == first and second.exposure_proxy is not None
