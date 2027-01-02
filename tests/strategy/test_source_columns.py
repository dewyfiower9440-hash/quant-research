"""srcloop1b step 8: the columns of `backtest.panel.MARKET_DATASETS` / `SYMBOL_DATASETS` are readable by a strategy:
each is a data operator of its dataset (so the experiment carries the dataset's lag version) and a data need the
input rule can check. No family reads them yet: the specs of every existing family keep their hash and datasets."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.panel import MARKET_DATASETS, SYMBOL_DATASETS, Panel, PanelConfig, assemble, decision_grid
from quant_research.backtest.run import RunConfig, run_backtest, spec_datasets
from quant_research.catalog.bootstrap import bootstrap, bootstrap_expansion_1
from quant_research.catalog.store import Catalog
from quant_research.data.access import PointInTime
from quant_research.paper.support import unsupported_reasons
from quant_research.research.ledger import TrialLedger
from quant_research.research.store import ResearchStore
from quant_research.search.pipeline import DATA_COLUMNS, missing_inputs
from quant_research.search.precheck import data_columns
from quant_research.strategy import ops
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.compile import evaluate, order
from quant_research.strategy.ops import AGG_FLOW, FNG, OPS, STABLECOINS
from quant_research.strategy.s0 import check
from quant_research.strategy.spec import Node, StrategySpec
from quant_research.strategy.templates import ALL_FAMILIES, GRID, MARKET_BETA, REQUIRED_DATA, build

M = 60 * 10**9
DAY = 1_440 * M
T0 = 1_767_225_600 * 10**9  # 2026-01-01 00:00 UTC
DAYS = 80
SYMBOLS = {"AUSDT": 2.0, "BUSDT": 1.0, "CUSDT": 0.5, "DUSDT": 1.5}

# panel column -> dataset, for every column of the two registries
REGISTRY: dict[str, str] = {
    **{p: d for d, s in MARKET_DATASETS.items() for _sym, cols in s.series for _lake, p in cols},
    **{p: d for d, s in SYMBOL_DATASETS.items() for _lake, p, _how in s.columns},
}
NEW = {column: dataset for column, dataset in REGISTRY.items() if dataset != STABLECOINS}


def test_the_registries_hold_the_columns_this_step_opens() -> None:
    # table 1 (16, the stablecoin column among them, less the four option flow columns srcaudit took out) and
    # table 2 (8)
    assert len(REGISTRY) == 20 and len(NEW) == 19


def test_the_option_flow_columns_are_gone_from_every_registry() -> None:
    """srcaudit step 5: no family read them, so no spec hash moves (the pins below)."""
    for names in (REGISTRY, OPS, DATA_COLUMNS):
        assert not [name for name in names if name.startswith("deribit_opt")]
    assert "deribit.trades_flow_1h" not in {d for op in OPS.values() for d in op.datasets}


@pytest.mark.parametrize("column", sorted(NEW))
def test_a_registry_column_is_a_data_operator_of_its_dataset(column: str) -> None:
    op = OPS[column]
    assert (op.kind, op.column, op.datasets) == ("data", column, (NEW[column],))
    assert (op.min_args, op.max_args, op.window) == (0, 0, False)


@pytest.mark.parametrize("column", sorted(NEW))
def test_a_registry_column_is_a_data_need_of_its_own_name(column: str) -> None:
    assert DATA_COLUMNS[column] == (column, NEW[column])


def test_no_data_operator_reads_a_source_dataset_outside_the_registries() -> None:
    sources = {*MARKET_DATASETS, *SYMBOL_DATASETS}
    reads = {name: op.datasets[0] for name, op in OPS.items() if op.kind == "data" and op.datasets[0] in sources}
    assert reads == REGISTRY


def _built() -> dict[str, StrategySpec]:
    return {family: build(family, dict(point), n=4) for family in ALL_FAMILIES for point in GRID[family][:1]}


def test_no_existing_family_reads_a_new_column() -> None:
    built = _built()
    assert len(built) == len(ALL_FAMILIES) == 14
    for family, spec in built.items():
        assert not data_columns(spec) & set(NEW), family
    # srcloop2: only the families of the market-level frame name such a need
    assert not {n for family, needs in REQUIRED_DATA.items() if family not in MARKET_BETA for n in needs} & set(NEW)


def test_existing_specs_keep_their_hash_and_datasets_without_the_new_operators(monkeypatch: pytest.MonkeyPatch) -> None:
    built = _built()
    now = {family: (spec_hash(spec), spec_datasets(spec)) for family, spec in built.items()}
    for column in NEW:  # the registry as it was before this step
        monkeypatch.delitem(ops.OPS, column)
    assert not set(NEW) & set(OPS)
    before = {family: (spec_hash(spec), spec_datasets(spec)) for family, spec in built.items()}
    assert now == before


# --- a spec that reads the new columns -----------------------------------------------------------------------------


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
    """Four symbols on daily bars with the fear-and-greed column (market level) and the trade-flow columns (per
    symbol; DUSDT has no flow rows)."""
    n = DAYS * 1_440
    rng = np.random.default_rng(5)
    factor = np.repeat(0.01 * rng.standard_normal(DAYS * 24), 60) / 24.0
    stamps = T0 + np.arange(n, dtype=np.int64) * M
    klines: list[pl.DataFrame] = []
    flows: list[pl.DataFrame] = []
    for k, (symbol, beta) in enumerate(SYMBOLS.items()):
        price = 100.0 * np.cumprod(1.0 + beta * factor)
        klines.append(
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
        )
        if symbol != "DUSDT":
            buy = 1_000.0 * (1.0 + 0.5 * np.sin(np.arange(n) / (700.0 + 300.0 * k)))
            flows.append(
                pl.DataFrame(
                    {
                        "symbol": [symbol] * n,
                        "event_ns": stamps,
                        "buy_quote": buy,
                        "sell_quote": 2_000.0 - buy,
                        "large_buy_quote": buy / 4,
                        "large_sell_quote": (2_000.0 - buy) / 4,
                        "available_ns": stamps + 2 * M,
                    }
                )
            )
    days = np.arange(DAYS)
    index = pl.DataFrame({"event_ns": T0 + days * DAY, "value": 50.0 + 30.0 * np.sin(days / 5.0)})
    visible = PointInTime(catalog).rows_visible(index, FNG)
    config = PanelConfig(DAY)
    decisions = decision_grid(T0, T0 + (DAYS - 2) * DAY, config)
    frame = assemble(
        decisions,
        list(SYMBOLS),
        pl.concat(klines),
        config,
        market={FNG: visible},
        extras={AGG_FLOW: pl.concat(flows)},
    )
    return Panel(frame, pl.DataFrame(), [("lake/x.parquet", 1)], config)


def _spec() -> StrategySpec:
    """`momentum` with its ranked feature replaced: the taker buy share of the bar's trade flow, traded only while
    the fear-and-greed index is under its 20-day mean."""
    body = build("momentum", dict(GRID["momentum"][0]), n=4).model_dump(mode="json")
    body["timeframe"] = "1d"
    flow = {"op": "add", "args": [{"op": "flow_buy_quote"}, {"op": "flow_sell_quote"}]}
    share = {"op": "div", "args": [{"op": "flow_buy_quote"}, flow]}
    calm = {"op": "lt", "args": [{"op": "fng"}, {"op": "sma", "args": [{"op": "fng"}], "window": 20}]}
    body["features"] = {"r": {"op": "rank_xs", "args": [share]}}
    body["entry"] = {
        "long": {"op": "and", "args": [{"op": "gt", "args": ["signal", 0.6]}, calm]},
        "short": {"op": "and", "args": [{"op": "lt", "args": ["signal", 0.4]}, calm]},
    }
    body["sizing"]["vol_window"] = 20
    return StrategySpec.model_validate(body)


def test_the_new_columns_evaluate_on_an_assembled_panel(env: tuple[Catalog, TrialLedger]) -> None:
    catalog, _ledger = env
    frame = order(_daily_panel(catalog).frame)
    assert frame["fng"].drop_nulls().len() > 0
    share = evaluate(
        frame,
        Node.model_validate(
            {
                "op": "div",
                "args": [
                    {"op": "flow_buy_quote"},
                    {"op": "add", "args": [{"op": "flow_buy_quote"}, {"op": "flow_sell_quote"}]},
                ],
            }
        ),
    )
    with_share = frame.with_columns(share.alias("share"))
    have = with_share.filter(pl.col("symbol") != "DUSDT")["share"].drop_nulls()
    values = [float(v) for v in have.to_list()]
    assert values and min(values) > 0.2 and max(values) < 0.8  # buy / 2000 of a bar's minutes
    absent = with_share.filter(pl.col("symbol") == "DUSDT")["share"]
    assert absent.len() > 0 and absent.null_count() == absent.len()  # a symbol without rows is null, never 0
    gated = evaluate(frame, Node.model_validate({"op": "lt", "args": [{"op": "fng"}, 50.0]}))
    per_decision = frame.with_columns(gated.alias("g")).group_by("decision_ns").agg(pl.col("g").n_unique())
    assert per_decision["g"].max() == 1  # a market value: the same on every row of a decision


def test_a_spec_reading_the_new_columns_names_their_datasets() -> None:
    spec = _spec()
    assert {FNG, AGG_FLOW} <= set(spec_datasets(spec))
    assert {"fng", "flow_buy_quote", "flow_sell_quote"} <= data_columns(spec)
    assert check(spec) == []
    # the paper process cannot reproduce such a spec: it is reported, never traded on other data
    assert any("fng" in reason for reason in unsupported_reasons(spec, lookback_days=140))


def test_one_backtest_runs_on_a_panel_with_the_new_columns(env: tuple[Catalog, TrialLedger]) -> None:
    catalog, ledger = env
    spec = _spec()
    panel = _daily_panel(catalog)
    out = run_backtest(spec, panel, catalog, ledger, RunConfig(engine="vector"))
    assert out.status == "done" and out.result is not None
    config = ledger.store.conn.execute("select config_json from experiment").fetchone()[0]
    assert FNG in config and AGG_FLOW in config  # both datasets' lag versions are part of the experiment


def test_the_input_rule_counts_a_new_column_over_the_member_rows(env: tuple[Catalog, TrialLedger]) -> None:
    catalog, _ledger = env
    panel = _daily_panel(catalog)
    # three of four symbols carry the flow: 0.75 of the member rows, under the unchanged 0.8
    assert missing_inputs("momentum", panel, also=("flow_buy_quote",)) == (AGG_FLOW,)
    assert missing_inputs("momentum", panel, also=("fng",)) == ()
    assert missing_inputs("momentum", panel, also=("coinbase_close",)) == (DATA_COLUMNS["coinbase_close"][1],)
