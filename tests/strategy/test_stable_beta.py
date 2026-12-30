"""powerplan P4b-2 (ADR-084 decision 3): the operators `xs_mean` / `beta` and the family `stable_beta` (source 5,
stablecoin inflow): a beta-conditioned long-short spread whose direction is the sign of the stablecoin net issuance
z-score, fixed before any result ("net issuance up -> risk-on": long high beta, short low beta)."""

from __future__ import annotations

import hashlib
import itertools
import math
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
from quant_research.search.pipeline import missing_inputs, panel_datasets
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.compile import compile_spec, evaluate, order
from quant_research.strategy.ops import OPS, STABLECOINS, lookback
from quant_research.strategy.s0 import check, tree_lookback, warmup_bars
from quant_research.strategy.space import (
    DIRECTIONAL_SPACES,
    MODEL_SPACES,
    REGIME_SPACES,
    SPACES,
    SPACES_V2,
    SPACES_V3,
    SPACES_V4,
    SPACES_V5,
    Point,
    build_point,
    generate,
    s0_context,
    signal_grid,
    space_of,
)
from quant_research.strategy.spec import Node, StrategySpec
from quant_research.strategy.templates import ALL_FAMILIES, GRID, MARKET_BETA, REQUIRED_DATA, build

FAMILY = "stable_beta"
BETAS = {"AUSDT": 2.0, "BUSDT": 1.0, "CUSDT": 0.5}
# deltas of the stablecoin supply (k = 1): with a z window of 3 they give z > 0, z < 0, z == 0 exactly and z null
DELTAS = [1.0, 1.0, 1.0, 5.0, 2.0, -4.0, 1.0, 3.0, 2.0, 6.0, -1.0, -7.0, 2.0, 2.0, 2.0, 0.5, 4.0, -3.0, 1.0, 3.0]
SMALL = {"delta": 1.0, "z_window": 3.0, "beta_window": 5.0, "quantile": 0.6}


def _node(body: dict[str, object]) -> Node:
    return Node.model_validate(body)


CLOSE = {"op": "close"}
RET1 = {"op": "ret", "args": [CLOSE], "window": 1}


def _factor(n: int) -> np.ndarray:
    t = np.arange(n, dtype=np.float64)
    return 0.01 * np.sin(1.3 * t) + 0.004 * np.cos(0.7 * t)


def _frame(
    *, rows: int = len(DELTAS) + 1, member: dict[str, list[bool]] | None = None, betas: dict[str, float] = BETAS
) -> pl.DataFrame:
    """Decisions 0..rows-1; each symbol's close follows beta x a common factor; one stablecoin series."""
    f = _factor(rows)
    supply = np.concatenate([[1.0e11], 1.0e11 + np.cumsum(DELTAS[: rows - 1])])
    parts: list[pl.DataFrame] = []
    for symbol, b in betas.items():
        close = 100.0 * np.cumprod(1.0 + b * f)
        parts.append(
            pl.DataFrame(
                {
                    "symbol": [symbol] * rows,
                    "decision_ns": np.arange(rows, dtype=np.int64),
                    "member": (member or {}).get(symbol, [True] * rows),
                    "close": close,
                    "stable_usd": supply,
                }
            )
        )
    return order(pl.concat(parts))


# --- xs_mean ------------------------------------------------------------------------------------------------------


def test_xs_mean_is_the_equal_weight_mean_of_the_members_at_the_decision() -> None:
    frame = _frame(rows=4, member={"CUSDT": [True, False, True, True]})
    values = frame.with_columns(
        pl.when(pl.col("symbol") == "BUSDT").then(None).otherwise(pl.col("close")).alias("close")
    )
    out = values.with_columns(evaluate(values, _node({"op": "xs_mean", "args": [CLOSE]})).alias("m"))
    for d in range(4):
        rows = out.filter(pl.col("decision_ns") == d)
        members = rows.filter(pl.col("member") & pl.col("close").is_not_null())
        expected = float(np.mean(members["close"].to_numpy()))
        assert rows["m"].to_list() == pytest.approx([expected] * 3, rel=1e-12)  # every row, members or not


def test_xs_mean_at_a_decision_does_not_move_with_later_values() -> None:
    frame = _frame()
    node = _node({"op": "xs_mean", "args": [RET1]})
    before = evaluate(frame, node)
    later = frame.with_columns(
        pl.when(pl.col("decision_ns") > 10).then(pl.col("close") * 3.0).otherwise(pl.col("close")).alias("close")
    )
    after = evaluate(later, node)
    keep = (frame["decision_ns"] <= 10).to_list()
    assert [v for v, k in zip(before.to_list(), keep, strict=True) if k] == [
        v for v, k in zip(after.to_list(), keep, strict=True) if k
    ]


# --- beta -------------------------------------------------------------------------------------------------------


def test_beta_is_the_rolling_cov_over_var_of_the_last_w_bars() -> None:
    frame = _frame()
    w = 5
    node = _node({"op": "beta", "args": [RET1, {"op": "xs_mean", "args": [RET1]}], "window": w})
    out = frame.with_columns(evaluate(frame, node).alias("b"))
    f = _factor(len(DELTAS) + 1)
    mean_beta = float(np.mean(list(BETAS.values())))
    for symbol, b in BETAS.items():
        got = out.filter(pl.col("symbol") == symbol)["b"].to_list()
        assert got[:w] == [None] * w  # ret needs one bar, the window w more
        assert got[w:] == pytest.approx([b / mean_beta] * (len(got) - w), rel=1e-9)
    # a non-proportional pair against numpy on one window
    x = frame.filter(pl.col("symbol") == "AUSDT")["close"].to_numpy()
    m = 50.0 + np.cumsum(f)
    pair = pl.DataFrame({"symbol": ["A"] * len(x), "decision_ns": range(len(x)), "member": True, "close": x, "open": m})
    b4 = evaluate(pair, _node({"op": "beta", "args": [CLOSE, {"op": "open"}], "window": 4})).to_list()
    xs, ms = x[6:10], m[6:10]
    assert b4[9] == pytest.approx(float(np.cov(xs, ms)[0, 1] / np.var(ms, ddof=1)), rel=1e-9)


def test_beta_at_a_bar_does_not_move_with_later_values() -> None:
    frame = _frame()
    node = _node({"op": "beta", "args": [RET1, {"op": "xs_mean", "args": [RET1]}], "window": 5})
    before = evaluate(frame, node)
    rng = np.random.default_rng(3)
    later = frame.with_columns(
        pl.when(pl.col("decision_ns") > 12)
        .then(pl.col("close") * pl.Series(rng.uniform(0.5, 2.0, frame.height)))
        .otherwise(pl.col("close"))
        .alias("close")
    )
    after = evaluate(later, node)
    keep = (frame["decision_ns"] <= 12).to_list()
    assert [v for v, k in zip(before.to_list(), keep, strict=True) if k] == [
        v for v, k in zip(after.to_list(), keep, strict=True) if k
    ]


def test_beta_is_null_while_either_series_is_missing_inside_the_window() -> None:
    """Review follow-up: a null in only ONE of the two series inside the window makes the beta null (the pair is
    dropped together, never the moments of different bars mixed)."""
    rng = np.random.default_rng(5)
    x, m = rng.normal(0.0, 1.0, 14), rng.normal(0.0, 1.0, 14)
    w = 4
    for hole in ("close", "open"):
        values = {"close": list(x), "open": list(m)}
        values[hole][6] = None
        pair = pl.DataFrame(
            {"symbol": ["A"] * 14, "decision_ns": range(14), "member": True, **values},
            schema_overrides={"close": pl.Float64, "open": pl.Float64},
        )
        got = evaluate(pair, _node({"op": "beta", "args": [CLOSE, {"op": "open"}], "window": w})).to_list()
        assert got[6 : 6 + w] == [None] * w, hole  # every window that holds bar 6
        assert got[5] == pytest.approx(float(np.cov(x[2:6], m[2:6])[0, 1] / np.var(m[2:6], ddof=1)), rel=1e-9)
        assert got[10] == pytest.approx(float(np.cov(x[7:11], m[7:11])[0, 1] / np.var(m[7:11], ddof=1)), rel=1e-9)


def test_the_operators_are_registered_with_their_lookback() -> None:
    assert (OPS["xs_mean"].kind, OPS["xs_mean"].min_args, OPS["xs_mean"].window) == ("xs", 1, False)
    assert (OPS["beta"].kind, OPS["beta"].min_args, OPS["beta"].max_args, OPS["beta"].window) == ("ts", 2, 2, True)
    assert lookback("beta", 60, [1, 1]) == 61
    assert tree_lookback(_node({"op": "beta", "args": [RET1, {"op": "xs_mean", "args": [RET1]}], "window": 60})) == 61
    assert OPS["stable_usd"].datasets == (STABLECOINS,)


# --- the family -------------------------------------------------------------------------------------------------


def _expected_g() -> list[float | None]:
    """sign(zscore(delta_1(supply), 3)) per decision, computed here without the DSL."""
    supply = np.concatenate([[1.0e11], 1.0e11 + np.cumsum(DELTAS)])
    out: list[float | None] = [None] * len(supply)
    d = np.diff(supply)  # d[i] is the delta at decision i + 1
    for t in range(3, len(supply)):
        win = d[t - 3 : t]
        sd = float(np.std(win, ddof=1))
        out[t] = None if sd == 0 else float(np.sign((win[-1] - win.mean()) / sd))
    return out


def test_the_signal_direction_follows_the_sign_of_net_issuance_and_flat_issuance_holds_nothing() -> None:
    spec = build(FAMILY, SMALL, n=3)
    assert spec.family == FAMILY
    out = compile_spec(spec, _frame()).frame
    g = _expected_g()
    seen: set[float | None] = set()
    for t in range(6, len(DELTAS) + 1):  # beta needs 1 + 5 bars
        rows = out.filter(pl.col("decision_ns") == t)
        longs = set(rows.filter(pl.col("long"))["symbol"].to_list())
        shorts = set(rows.filter(pl.col("short"))["symbol"].to_list())
        seen.add(g[t])
        if g[t] == 1.0:  # inflow: risk-on, long the highest beta, short the lowest
            assert (longs, shorts) == ({"AUSDT"}, {"CUSDT"}), t
        elif g[t] == -1.0:  # outflow: the reverse
            assert (longs, shorts) == ({"CUSDT"}, {"AUSDT"}), t
        else:  # g == 0 or null: no position
            assert (longs, shorts) == (set(), set()), t
    assert {1.0, -1.0, 0.0} <= seen  # every case was met


def test_flat_issuance_holds_nothing_also_with_a_negative_beta_symbol() -> None:
    """Review follow-up: at g == 0 a negative beta gives g x beta = -0.0 beside the others' 0.0; the ranks still tie,
    so neither side holds anything. With g != 0 the negative-beta symbol is the lowest beta."""
    betas = {**BETAS, "DUSDT": -1.0}
    out = compile_spec(build(FAMILY, SMALL, n=4), _frame(betas=betas)).frame
    g = _expected_g()
    days = range(6, len(DELTAS) + 1)
    assert [t for t in days if g[t] == 0.0] and [t for t in days if g[t] == 1.0]
    for t in days:
        rows = out.filter(pl.col("decision_ns") == t)
        longs = set(rows.filter(pl.col("long"))["symbol"].to_list())
        shorts = set(rows.filter(pl.col("short"))["symbol"].to_list())
        if g[t] == 0.0:
            assert (longs, shorts) == (set(), set()), t
        elif g[t] == 1.0:
            assert "DUSDT" in shorts and "DUSDT" not in longs, t
        elif g[t] == -1.0:
            assert "DUSDT" in longs and "DUSDT" not in shorts, t


def test_the_template_reads_the_stablecoin_column_and_its_warm_up_adds_up() -> None:
    spec = build(FAMILY, {"delta": 7.0, "z_window": 55.0, "beta_window": 60.0, "quantile": 0.8}, n=50)
    text = spec.model_dump_json()
    assert '"stable_usd"' in text and '"xs_mean"' in text and '"beta"' in text
    # nested windows add up (the template's own sizing window, 168 bars, is replaced by the space's axis)
    assert {k: tree_lookback(v) for k, v in spec.features.items()} == {"g": 7 + 55, "b": 1 + 60}
    longer = build(FAMILY, {"delta": 30.0, "z_window": 55.0, "beta_window": 30.0, "quantile": 0.8}, n=50)
    assert {k: tree_lookback(v) for k, v in longer.features.items()} == {"g": 30 + 55, "b": 1 + 30}
    assert check(spec) == []  # S0 without a warm-up limit
    assert REQUIRED_DATA[FAMILY] == ("klines", "stablecoin_supply")  # klines first, as every other family
    assert panel_datasets(FAMILY)[-1] == STABLECOINS


SPACE = "stable_beta@1d/v5"


def test_the_space_is_v5_1d_on_the_low_vol_structure_with_the_amended_grid() -> None:
    """Plan amendment 1 (user decision 2026-12-19, before any real data): k 7 / 30, z 55, beta 30 / 60, the
    quantile axis and structure of `low_vol@1d/v5`."""
    space = space_of(SPACE)
    sibling = space_of("low_vol@1d/v5")
    assert (space.template_family, space.timeframe, space.warmup_bars) == (FAMILY, "1d", 90)
    choices = {a.name: a.choices for a in space.struct}
    assert choices["smooth"] == (0, 3)  # 6 / 12 would push 30 + 55 past the 90-bar cap
    assert [a for a in space.struct if a.name != "smooth"] == [a for a in sibling.struct if a.name != "smooth"]
    assert choices["side"] == ("long_short",)
    axes = {a.name: a.values() for a in space.params}
    quantiles = next(a for a in sibling.params if a.name == "quantile").values()
    assert axes == {
        "delta": (7.0, 30.0),
        "z_window": (55.0,),
        "beta_window": (30.0, 60.0),
        "quantile": quantiles,
    }
    assert len(signal_grid(space)) == 2 * 1 * 2 * len(quantiles) == 32
    assert space.size() == 32 * math.prod(len(a.values()) for a in space.struct)


def test_every_grid_point_passes_s0_under_the_v5_1d_warm_up_cap() -> None:
    space = space_of(SPACE)
    grid = signal_grid(space)  # every signal point at the reference structure (no smoothing)
    assert len(grid) == 32
    for point in grid:
        spec = build_point(space, point)
        assert spec.family == FAMILY and spec.timeframe == "1d"
        assert check(spec, s0_context(space)) == [], point
    assert max(warmup_bars(build_point(space, p)) for p in grid) == 30 + 55  # the longest chain, below 90


def test_no_point_of_the_whole_space_is_refused_by_s0() -> None:
    """Plan: every point of the grid passes S0. The whole space (every structure x every signal point)."""
    space = space_of(SPACE)
    names = [a.name for a in space.struct]
    refused: list[tuple[dict[str, float], dict[str, object]]] = []
    checked = 0
    for point in signal_grid(space):
        for combo in itertools.product(*(a.values() for a in space.struct)):
            struct = dict(zip(names, combo, strict=True))
            spec = build_point(space, Point.of(space.family, point.params_dict(), struct))
            checked += 1
            if check(spec, s0_context(space)):
                refused.append((point.params_dict(), dict(struct)))
    assert checked == space.size()
    assert refused == []


def test_campaigns_never_draw_the_family() -> None:
    assert FAMILY not in ALL_FAMILIES
    assert SPACE in SPACES_V5 and not any(n.startswith(FAMILY) for n in DIRECTIONAL_SPACES)
    assert all(not n.startswith(FAMILY) for reg in (SPACES_V3, SPACES_V4, REGIME_SPACES) for n in reg)


def test_a_panel_without_the_stablecoin_column_is_data_missing_for_the_family() -> None:
    frame = _frame()
    config = PanelConfig(86_400 * 10**9)
    assert missing_inputs(FAMILY, Panel(frame, pl.DataFrame(), [], config)) == ()
    gone = Panel(frame.drop("stable_usd"), pl.DataFrame(), [], config)
    assert missing_inputs(FAMILY, gone) == (STABLECOINS,)


# --- nothing that existed moves ---------------------------------------------------------------------------------

# captured on main ff5bfd8 before the family existed (every template grid point, two draws of every space)
EXISTING_DIGEST = "fdf69666e9adccfc9c850998bac44aa32007abb8bd42c603f72b4acdfb3ead65"
EXISTING_LINES = 804


def test_existing_families_spaces_and_spec_hashes_are_unchanged() -> None:
    assert ALL_FAMILIES == (
        "trend",
        "mean_reversion",
        "momentum",
        "funding_basis",
        "volatility",
        "xs_reversal",
        "funding_carry",
        "premium_basis",
        "low_vol",
        "liquidity",
        "breakout",
        "oi_positioning",
        "taker_flow",
        "spot_basis",
    )
    lines = [f"{f} {i} {spec_hash(build(f, p))}" for f in ALL_FAMILIES for i, p in enumerate(GRID[f])]
    for registry in (
        SPACES,
        SPACES_V2,
        SPACES_V3,
        MODEL_SPACES,
        REGIME_SPACES,
        SPACES_V4,
        SPACES_V5,
        DIRECTIONAL_SPACES,
    ):
        for name in sorted(registry):
            if name.split("@")[0] in MARKET_BETA:  # srcloop2: the frame's other families came later
                continue
            for c in generate(registry[name], seed=11, count=2):
                lines.append(f"{name} {'-' if c.spec is None else spec_hash(c.spec)}")
    assert len(lines) == EXISTING_LINES
    assert hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest() == EXISTING_DIGEST


# --- one backtest on a small synthetic daily panel with the market column ----------------------------------------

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
    f = np.repeat(_factor(DAYS * 24), 60) / 24.0  # an hourly factor, flat inside the hour
    parts: list[pl.DataFrame] = []
    for symbol, b in {**BETAS, "DUSDT": 1.5}.items():
        price = 100.0 * np.cumprod(1.0 + b * f)
        parts.append(
            pl.DataFrame(
                {
                    "symbol": [symbol] * n,
                    "event_ns": T0 + np.arange(n, dtype=np.int64) * M,
                    "open": price,
                    "high": price * 1.001,
                    "low": price * 0.999,
                    "close": price,
                    "volume": np.full(n, 10.0),
                    "quote_volume": np.full(n, 1.0e7),
                    "available_ns": T0 + np.arange(n, dtype=np.int64) * M + 2 * M,
                }
            )
        )
    minutes = pl.concat(parts)
    days = np.arange(DAYS)
    supply = pl.DataFrame(
        {"event_ns": T0 + days * DAY, "pegged_usd": 1.0e11 + np.cumsum(1.0e8 * np.sin(days / 6.0)), "total_usd": 0.0}
    )
    visible = PointInTime(catalog).rows_visible(supply, STABLECOINS)
    config = PanelConfig(DAY)
    decisions = decision_grid(T0, T0 + (DAYS - 2) * DAY, config)
    frame = assemble(decisions, list({**BETAS, "DUSDT": 1.5}), minutes, config, market={STABLECOINS: visible})
    return Panel(frame, pl.DataFrame(), [("lake/x.parquet", 1)], config)


def test_one_backtest_runs_on_a_daily_panel_with_the_stablecoin_column(env: tuple[Catalog, TrialLedger]) -> None:
    catalog, ledger = env
    body = build(FAMILY, {"delta": 3.0, "z_window": 10.0, "beta_window": 10.0, "quantile": 0.6}, n=4).model_dump(
        mode="json"
    )
    body["timeframe"] = "1d"
    spec = StrategySpec.model_validate(body)
    panel = _daily_panel(catalog)
    assert panel.frame["stable_usd"].drop_nulls().len() > 0
    compiled = compile_spec(spec, panel.frame).frame
    assert compiled["long"].any() and compiled["short"].any()  # the spread trades both sides
    out = run_backtest(spec, panel, catalog, ledger, RunConfig(engine="vector"))
    assert out.status == "done" and out.result is not None
    config = ledger.store.conn.execute("select config_json from experiment").fetchone()[0]
    assert STABLECOINS in config  # the market dataset's lag version is part of the experiment
