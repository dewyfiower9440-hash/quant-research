"""srcloop2 step 3 (ADR-094 addendum 1): the market-level frame `market_beta`. `stable_beta` (source 5) is one
call of it and keeps its spec hashes; the new families `fng_beta`, `dfund_beta` and `onchain_beta` read another
market column, by its change or its smoothed level, with the direction their source card fixes. They sit in the v5
1d registry only, outside `ALL_FAMILIES`: no campaign draws them."""

from __future__ import annotations

import itertools
from collections.abc import Generator
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid
from quant_research.backtest.run import RunConfig, run_backtest
from quant_research.catalog.bootstrap import bootstrap, bootstrap_expansion_1
from quant_research.catalog.store import Catalog
from quant_research.data.access import PointInTime
from quant_research.research.ledger import TrialLedger
from quant_research.research.store import ResearchStore
from quant_research.search.pipeline import DATA_COLUMNS, missing_inputs, panel_datasets
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.compile import compile_spec, order
from quant_research.strategy.ops import COINMETRICS, DERIBIT_FUNDING, FNG, STABLECOINS
from quant_research.strategy.s0 import check, tree_lookback
from quant_research.strategy.space import (
    DIRECTIONAL_SPACES,
    REGIME_SPACES,
    SPACES_V3,
    SPACES_V4,
    SPACES_V5,
    Point,
    build_point,
    s0_context,
    signal_grid,
    space_of,
)
from quant_research.strategy.spec import StrategySpec
from quant_research.strategy.templates import ALL_FAMILIES, MARKET_BETA, REQUIRED_DATA, build

BETAS = {"AUSDT": 2.0, "BUSDT": 1.0, "CUSDT": 0.5}
# changes of the market series (k = 1): with a z window of 3 they give z > 0, z < 0 and z == 0
DELTAS = [1.0, 1.0, 1.0, 5.0, 2.0, -4.0, 1.0, 3.0, 2.0, 6.0, -1.0, -7.0, 2.0, 2.0, 2.0, 0.5, 4.0, -3.0, 1.0, 3.0]
NEW = {
    "fng_beta": ("fng", FNG, "delta", None),
    "dfund_beta": ("deribit_funding_btc", DERIBIT_FUNDING, "level", -1),
    "onchain_beta": ("cm_addr_btc", COINMETRICS, "delta", None),
}
# captured at `a2344e6`, before the frame was generalized: delta, beta window -> spec hash (z 55, quantile 0.8, n 100)
STABLE_HASHES = {
    (7, 30): "a7b50badcbf60096503944e8e6cf9e37c43f4bf28fd8f1491754859ca401aa11",
    (7, 60): "5ced2ac114680ca9acd7caa8b39d33d0a7e09154c36da0b0848541bce06b4cc7",
    (30, 30): "ff6fc57348ec96dfe30ca3cb44cf532085126d2810bd5ab165bbf649006945b1",
    (30, 60): "cb06d98f21eedda456988599afcd4f00e665c74b72bb36200d723e02b9791377",
}


def _frame(column: str, series: np.ndarray) -> pl.DataFrame:
    rows = len(series)
    t = np.arange(rows, dtype=np.float64)
    factor = 0.01 * np.sin(1.3 * t) + 0.004 * np.cos(0.7 * t)
    parts = [
        pl.DataFrame(
            {
                "symbol": [symbol] * rows,
                "decision_ns": np.arange(rows, dtype=np.int64),
                "member": [True] * rows,
                "close": 100.0 * np.cumprod(1.0 + b * factor),
                column: series,
            }
        )
        for symbol, b in BETAS.items()
    ]
    return order(pl.concat(parts))


def _sides(family: str, params: dict[str, float], series: np.ndarray) -> dict[int, tuple[set[str], set[str]]]:
    column = MARKET_BETA[family].column
    out = compile_spec(build(family, params, n=3), _frame(column, series)).frame
    sides: dict[int, tuple[set[str], set[str]]] = {}
    for t in range(6, len(series)):  # beta needs 1 + 5 bars
        rows = out.filter(pl.col("decision_ns") == t)
        sides[t] = (
            set(rows.filter(pl.col("long"))["symbol"].to_list()),
            set(rows.filter(pl.col("short"))["symbol"].to_list()),
        )
    return sides


def _delta_g(series: np.ndarray, z: int) -> list[float | None]:
    """sign(zscore(delta_1(series), z)) per decision, computed without the DSL."""
    out: list[float | None] = [None] * len(series)
    d = np.diff(series)
    for t in range(z, len(series)):
        win = d[t - z : t]
        sd = float(np.std(win, ddof=1))
        out[t] = None if sd == 0 else float(np.sign((win[-1] - win.mean()) / sd))
    return out


def _level_g(series: np.ndarray, k: int, z: int) -> list[float | None]:
    """sign(zscore(sma_k(series), z)) per decision, computed without the DSL."""
    out: list[float | None] = [None] * len(series)
    mean = [None if t + 1 < k else float(series[t + 1 - k : t + 1].mean()) for t in range(len(series))]
    for t in range(k - 1 + z - 1, len(series)):
        win = np.array([mean[j] for j in range(t - z + 1, t + 1)], dtype=np.float64)
        sd = float(np.std(win, ddof=1))
        out[t] = None if sd == 0 else float(np.sign((win[-1] - win.mean()) / sd))
    return out


SERIES = np.concatenate([[1.0e3], 1.0e3 + np.cumsum(DELTAS)])
HIGH_BETA, LOW_BETA = {"AUSDT"}, {"CUSDT"}


# --- the frame ----------------------------------------------------------------------------------------------------


def test_stable_beta_is_one_call_of_the_frame_and_keeps_its_spec_hashes() -> None:
    assert MARKET_BETA["stable_beta"].column == "stable_usd"
    assert (MARKET_BETA["stable_beta"].transform, MARKET_BETA["stable_beta"].direction) == ("delta", 1)
    for (delta, beta), expected in STABLE_HASHES.items():
        params = {"delta": float(delta), "z_window": 55.0, "beta_window": float(beta), "quantile": 0.8}
        assert spec_hash(build("stable_beta", params, n=100)) == expected


def test_the_registry_names_each_new_familys_column_transform_and_direction() -> None:
    assert set(MARKET_BETA) == {"stable_beta", *NEW}
    for family, (column, dataset, transform, direction) in NEW.items():
        frame = MARKET_BETA[family]
        assert (frame.column, frame.transform, frame.direction) == (column, transform, direction)
        assert REQUIRED_DATA[family] == ("klines", column) and DATA_COLUMNS[column] == (column, dataset)
        assert panel_datasets(family)[-1] == dataset


def test_a_rising_series_with_direction_plus_one_is_long_the_highest_beta() -> None:
    params = {"delta": 1.0, "z_window": 3.0, "beta_window": 5.0, "quantile": 0.6}
    sides = _sides("stable_beta", params, SERIES)
    g = _delta_g(SERIES, 3)
    seen = {g[t] for t in sides}
    assert {1.0, -1.0, 0.0} <= seen
    for t, (longs, shorts) in sides.items():
        want = {1.0: (HIGH_BETA, LOW_BETA), -1.0: (LOW_BETA, HIGH_BETA)}.get(g[t] or 0.0, (set[str](), set[str]()))
        assert (longs, shorts) == want, t


def test_the_direction_axis_of_fng_beta_flips_the_sides() -> None:
    base = {"delta": 1.0, "z_window": 3.0, "beta_window": 5.0, "quantile": 0.6}
    up = _sides("fng_beta", {**base, "direction": 1.0}, SERIES)
    down = _sides("fng_beta", {**base, "direction": -1.0}, SERIES)
    assert up == _sides("stable_beta", base, SERIES)  # +1 is the plain frame (source 5)
    assert any(longs for longs, _s in up.values())
    for t, (longs, shorts) in up.items():
        assert down[t] == (shorts, longs), t
    with pytest.raises(ValueError, match="direction"):
        build("fng_beta", {**base, "direction": 0.0}, n=3)


def test_a_level_family_reads_the_smoothed_level_and_direction_minus_one_is_short_the_highest_beta() -> None:
    rng = np.random.default_rng(3)
    series = 0.0001 * rng.standard_normal(40).cumsum()
    params = {"level": 2.0, "z_window": 4.0, "beta_window": 5.0, "quantile": 0.6}
    sides = _sides("dfund_beta", params, series)
    g = _level_g(series, 2, 4)
    assert {1.0, -1.0} <= {g[t] for t in sides}
    for t, (longs, shorts) in sides.items():
        want = {1.0: (LOW_BETA, HIGH_BETA), -1.0: (HIGH_BETA, LOW_BETA)}.get(g[t] or 0.0, (set[str](), set[str]()))
        assert (longs, shorts) == want, t


def test_the_warm_up_of_each_new_family_adds_up() -> None:
    delta = build("stable_beta", {"delta": 30.0, "z_window": 55.0, "beta_window": 60.0, "quantile": 0.8}, n=50)
    assert {k: tree_lookback(v) for k, v in delta.features.items()} == {"g": 30 + 55, "b": 1 + 60}
    level = build("dfund_beta", {"level": 30.0, "z_window": 55.0, "beta_window": 30.0, "quantile": 0.8}, n=50)
    assert {k: tree_lookback(v) for k, v in level.features.items()} == {"g": 30 + 55, "b": 1 + 30}
    assert check(delta) == [] and check(level) == []


# --- the spaces ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("family", sorted(NEW))
def test_a_new_family_has_a_v5_1d_space_on_the_stable_beta_structure(family: str) -> None:
    space = space_of(f"{family}@1d/v5")
    sibling = space_of("stable_beta@1d/v5")
    assert (space.template_family, space.timeframe, space.warmup_bars) == (family, "1d", 90)
    assert space.struct == sibling.struct
    axes = {a.name: a.values() for a in space.params}
    window = "level" if MARKET_BETA[family].transform == "level" else "delta"
    expected = {
        window: (7.0, 30.0),
        "z_window": (55.0,),
        "beta_window": (30.0, 60.0),
        "quantile": next(a for a in sibling.params if a.name == "quantile").values(),
    }
    if MARKET_BETA[family].direction is None:  # both signs are grid points: twice the trials, counted in N
        expected["direction"] = (-1.0, 1.0)
    assert axes == expected
    assert len(signal_grid(space)) == (64 if MARKET_BETA[family].direction is None else 32)


@pytest.mark.parametrize("family", sorted(NEW))
def test_no_point_of_a_new_space_is_refused_by_s0(family: str) -> None:
    space = space_of(f"{family}@1d/v5")
    names = [a.name for a in space.struct]
    checked = 0
    for point in signal_grid(space):
        for combo in itertools.product(*(a.values() for a in space.struct)):
            spec = build_point(space, Point.of(space.family, point.params_dict(), dict(zip(names, combo, strict=True))))
            checked += 1
            assert spec.family == family and spec.timeframe == "1d"
            assert check(spec, s0_context(space)) == [], (point, combo)
    assert checked == space.size()


def test_campaigns_never_draw_the_new_families() -> None:
    for family in NEW:
        assert family not in ALL_FAMILIES
        assert f"{family}@1d/v5" in SPACES_V5
        registries = (SPACES_V3, SPACES_V4, REGIME_SPACES, DIRECTIONAL_SPACES)
        assert all(not name.startswith(family) for registry in registries for name in registry)
    assert len(ALL_FAMILIES) == 14


def test_a_panel_without_the_column_is_data_missing_for_the_family() -> None:
    frame = _frame("fng", SERIES)
    config = PanelConfig(86_400 * 10**9)
    assert missing_inputs("fng_beta", Panel(frame, pl.DataFrame(), [], config)) == ()
    assert missing_inputs("fng_beta", Panel(frame.drop("fng"), pl.DataFrame(), [], config)) == (FNG,)
    assert missing_inputs("stable_beta", Panel(frame, pl.DataFrame(), [], config)) == (STABLECOINS,)


# --- one backtest on a small synthetic daily panel with the market column ------------------------------------------

M = 60 * 10**9
DAY = 86_400 * 10**9
T0 = 1_767_225_600 * 10**9  # 2026-01-01
DAYS = 70


@pytest.fixture
def env(tmp_path: Path) -> Generator[tuple[Catalog, TrialLedger]]:
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    bootstrap_expansion_1(catalog)
    store = ResearchStore.open(tmp_path / "r.db")
    yield catalog, TrialLedger(store, env_id="ENV-T", code_sha="sha")
    store.close()
    catalog.close()


def _daily_panel(catalog: Catalog) -> Panel:
    n = DAYS * 1_440
    hours = np.arange(DAYS * 24, dtype=np.float64)
    factor = np.repeat(0.01 * np.sin(1.3 * hours) + 0.004 * np.cos(0.7 * hours), 60) / 24.0
    stamps = T0 + np.arange(n, dtype=np.int64) * M
    parts = [
        pl.DataFrame(
            {
                "symbol": [symbol] * n,
                "event_ns": stamps,
                "open": price,
                "high": price * 1.001,
                "low": price * 0.999,
                "close": price,
                "volume": np.full(n, 10.0),
                "quote_volume": np.full(n, 1.0e7),
                "available_ns": stamps + 2 * M,
            }
        )
        for symbol, price in (
            (symbol, 100.0 * np.cumprod(1.0 + b * factor)) for symbol, b in {**BETAS, "DUSDT": 1.5}.items()
        )
    ]
    days = np.arange(DAYS)
    index = pl.DataFrame({"event_ns": T0 + days * DAY, "value": 50.0 + np.cumsum(3.0 * np.sin(days / 6.0))})
    visible = PointInTime(catalog).rows_visible(index, FNG)
    config = PanelConfig(DAY)
    decisions = decision_grid(T0, T0 + (DAYS - 2) * DAY, config)
    frame = assemble(decisions, [*BETAS, "DUSDT"], pl.concat(parts), config, market={FNG: visible})
    return Panel(frame, pl.DataFrame(), [("lake/x.parquet", 1)], config)


def test_one_backtest_runs_on_a_daily_panel_with_the_fear_and_greed_column(env: tuple[Catalog, TrialLedger]) -> None:
    catalog, ledger = env
    params = {"delta": 3.0, "z_window": 10.0, "beta_window": 10.0, "quantile": 0.6, "direction": -1.0}
    body = build("fng_beta", params, n=4).model_dump(mode="json")
    body["timeframe"] = "1d"
    spec = StrategySpec.model_validate(body)
    panel = _daily_panel(catalog)
    assert panel.frame["fng"].drop_nulls().len() > 0
    compiled = compile_spec(spec, panel.frame).frame
    assert compiled["long"].any() and compiled["short"].any()
    out = run_backtest(spec, panel, catalog, ledger, RunConfig(engine="vector"))
    assert out.status == "done" and out.result is not None
    config = ledger.store.conn.execute("select config_json from experiment").fetchone()[0]
    assert FNG in config  # the market dataset's lag version is part of the experiment
