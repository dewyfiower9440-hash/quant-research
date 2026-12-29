"""srcloop1b step 7: the per-symbol sources of `docs/measurements/2026-12-30-source-columns.md` (table 2). A source
stored under another name (COIN-M `BTCUSD_PERP`, Coinbase `BTC-USD`) is matched to the contract in one place; its 1m
rows are gathered into the decision's own bar (a close, or a sum); a symbol or a bar without data is null."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.panel import SYMBOL_DATASETS, PanelConfig, assemble, bulk_source, lake_symbols, load_panel
from quant_research.backtest.panel_store import DEFAULT_DATASETS, PanelStore, Window
from quant_research.bulk import external, flow
from quant_research.bulk.extras import MARKET_KINDS
from quant_research.catalog.bootstrap import bootstrap, bootstrap_expansion_1
from quant_research.catalog.store import Catalog, Instrument
from quant_research.data.access import PointInTime
from quant_research.data.lake import write_frame
from quant_research.strategy.ops import AGG_FLOW, BYBIT_FLOW, CM_KLINES, COINBASE, KLINES

M = 60 * 10**9
H = 60 * M
D = 24 * H
JAN = 1_767_225_600 * 10**9  # 2026-01-01 00:00 UTC, inside the research window 2024-12 .. 2026-07
FEB = JAN + 31 * D
RULE = "binance.um.pit_top100.v1"
CONFIG = PanelConfig(H)
LAST_BAR = JAN + 2 * D

# table 2: panel column -> dataset, lake name pattern, lake column, how the bar gathers it, scaled by the contract
EXPECTED: dict[str, tuple[str, str, str, str, bool]] = {
    "cm_close": (CM_KLINES, "{base}USD_PERP", "close", "close", True),
    "flow_buy_quote": (AGG_FLOW, "", "buy_quote", "sum", False),
    "flow_sell_quote": (AGG_FLOW, "", "sell_quote", "sum", False),
    "flow_large_buy_quote": (AGG_FLOW, "", "large_buy_quote", "sum", False),
    "flow_large_sell_quote": (AGG_FLOW, "", "large_sell_quote", "sum", False),
    "coinbase_close": (COINBASE, "{base}-USD", "close", "close", True),
    "bybit_buy_quote": (BYBIT_FLOW, "", "buy_quote", "sum", False),
    "bybit_sell_quote": (BYBIT_FLOW, "", "sell_quote", "sum", False),
}


def test_the_registry_is_the_fixed_list() -> None:
    got: dict[str, tuple[str, str, str, str, bool]] = {}
    for dataset_id, source in SYMBOL_DATASETS.items():
        for lake, panel, how in source.columns:
            assert panel not in got
            got[panel] = (dataset_id, source.pattern, lake, how, source.scaled)
    assert got == EXPECTED


def test_the_dataset_ids_are_the_ones_the_download_code_writes() -> None:
    assert (COINBASE, BYBIT_FLOW) == (external.COINBASE_DATASET, external.BYBIT_FLOW_DATASET)
    assert AGG_FLOW == flow.AGG_FLOW_DATASET
    assert MARKET_KINDS["cmKlines"].dataset_id == CM_KLINES


def test_a_contract_is_matched_to_the_name_its_source_is_stored_under() -> None:
    assert bulk_source("BTCUSDT", CM_KLINES) == ("BTCUSD_PERP", 1.0)
    assert bulk_source("1000SHIBUSDT", CM_KLINES) == ("SHIBUSD_PERP", 1000.0)
    assert bulk_source("ETHUSDT", COINBASE) == ("ETH-USD", 1.0)
    assert bulk_source("1000PEPEUSDT", COINBASE) == ("PEPE-USD", 1000.0)
    assert bulk_source("BTCUSDT", AGG_FLOW) == ("BTCUSDT", 1.0)
    assert bulk_source("1000SHIBUSDT", BYBIT_FLOW) == ("1000SHIBUSDT", 1.0)  # a notional, stored under the same name
    assert lake_symbols("BTCUSDT", COINBASE) == ["BTC-USD"]
    assert external.lake_symbol("BTC-USD") == "BTC-USD"  # the name the fetch tool writes


def _minutes(start: int, end: int, *, seed: int) -> pl.DataFrame:
    n = (end - start) // M
    rng = np.random.default_rng(seed)
    price = 100.0 * np.exp(np.cumsum(0.001 * rng.standard_normal(n)))
    return pl.DataFrame(
        {
            "event_ns": start + np.arange(n, dtype=np.int64) * M,
            "open": price,
            "high": price * 1.001,
            "low": price * 0.999,
            "close": price,
            "volume": np.ones(n),
            "quote_volume": np.full(n, 1_000.0),
        }
    )


def _visible(frame: pl.DataFrame, symbol: str, *, lag: int = M) -> pl.DataFrame:
    """Rows as the point-in-time path hands them over: the contract's name and when each minute is known."""
    return frame.with_columns(pl.lit(symbol).alias("symbol"), (pl.col("event_ns") + M + lag).alias("available_ns"))


def _closes(minutes: list[int], base: float) -> pl.DataFrame:
    return pl.DataFrame({"event_ns": [JAN + m * M for m in minutes], "close": [base + m for m in minutes]})


def _flows(minutes: list[int]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "event_ns": [JAN + m * M for m in minutes],
            "buy_quote": [1.0 for _ in minutes],
            "sell_quote": [2.0 for _ in minutes],
            "large_buy_quote": [0.5 for _ in minutes],
            "large_sell_quote": [0.25 for _ in minutes],
        }
    )


KLINES_A = _visible(_minutes(JAN, JAN + D, seed=0), "AUSDT", lag=0)
DECISIONS = pl.Series("decision_ns", [JAN + k * H + M for k in (1, 2, 3, 4)])  # the bars of hours 0..3


def _assembled(extras: dict[str, pl.DataFrame], *, multiplier: float = 1.0) -> pl.DataFrame:
    return assemble(DECISIONS, ["AUSDT"], KLINES_A, CONFIG, extras=extras, spot_multiplier=multiplier).sort(
        "decision_ns"
    )


# --- gathering into the decision's own bar ------------------------------------------------------------------------


def test_a_close_is_the_last_minute_of_the_decisions_own_bar() -> None:
    rows = _visible(_closes(list(range(240)), 10.0), "AUSDT", lag=0)
    out = _assembled({COINBASE: rows})
    assert out["coinbase_close"].to_list() == [69.0, 129.0, 189.0, 249.0]


def test_a_scaled_source_is_brought_to_the_contracts_price_level_and_a_notional_is_not() -> None:
    out = _assembled(
        {
            CM_KLINES: _visible(_closes(list(range(240)), 10.0), "AUSDT", lag=0),
            AGG_FLOW: _visible(_flows(list(range(240))), "AUSDT", lag=0),
        },
        multiplier=1000.0,
    )
    assert out["cm_close"].to_list() == [69_000.0, 129_000.0, 189_000.0, 249_000.0]
    assert out["flow_buy_quote"].to_list() == [60.0] * 4


def test_a_flow_is_the_sum_over_the_minutes_the_bar_has() -> None:
    minutes = [*range(60), *range(60, 90), *range(180, 240)]  # hour 1 has half its minutes, hour 2 none
    out = _assembled({AGG_FLOW: _visible(_flows(minutes), "AUSDT", lag=0)})
    assert out["flow_buy_quote"].to_list() == [60.0, 30.0, None, 60.0]
    assert out["flow_sell_quote"].to_list() == [120.0, 60.0, None, 120.0]
    assert out["flow_large_buy_quote"].to_list() == [30.0, 15.0, None, 30.0]
    assert out["flow_large_sell_quote"].to_list() == [15.0, 7.5, None, 15.0]


def test_a_bar_without_minutes_is_null_and_never_the_bar_before() -> None:
    minutes = [*range(60), *range(120, 240)]  # no minute in hour 1
    out = _assembled({COINBASE: _visible(_closes(minutes, 10.0), "AUSDT", lag=0)})
    assert out["coinbase_close"].to_list() == [69.0, None, 189.0, 249.0]


def test_a_bar_whose_last_minute_is_not_known_yet_is_null() -> None:
    late = _visible(_closes(list(range(240)), 10.0), "AUSDT", lag=5 * M)  # known five minutes after the minute ends
    out = _assembled({COINBASE: late})
    assert out["coinbase_close"].null_count() == out.height


def test_a_sum_over_null_values_is_null_and_a_partly_null_bar_sums_what_it_has() -> None:
    """Review of step 7: polars sums an all-null group to 0; the bar must stay null."""
    nulled = pl.when(pl.col("event_ns") < JAN + H + 30 * M).then(None).otherwise(pl.col("buy_quote"))
    flows = _flows(list(range(240))).with_columns(nulled.alias("buy_quote"))  # hour 0 all null, hour 1 half
    out = _assembled({AGG_FLOW: _visible(flows, "AUSDT", lag=0)})
    assert out["flow_buy_quote"].to_list() == [None, 30.0, 60.0, 60.0]
    assert out["flow_sell_quote"].to_list() == [120.0] * 4


def test_a_bar_with_one_minute_known_late_is_null_although_its_last_minute_is_known() -> None:
    """Review of step 7: a bar is known when its LATEST-known minute is, not when its last minute is."""
    late = JAN + 3 * H  # minute 65 (hour 1) becomes known after the decision of hour 1 (JAN + 2h + 1m)
    known = pl.when(pl.col("event_ns") == JAN + 65 * M).then(late).otherwise(pl.col("available_ns"))
    rows = _visible(_closes(list(range(240)), 10.0), "AUSDT", lag=0).with_columns(known.alias("available_ns"))
    out = _assembled({COINBASE: rows})
    assert out["coinbase_close"].to_list() == [69.0, None, 189.0, 249.0]


@pytest.mark.parametrize(("timeframe", "count"), [(4 * H, 3), (D, 1)])
def test_a_longer_bar_gathers_its_own_minutes(timeframe: int, count: int) -> None:
    minutes = list(range(1_440))
    extras = {
        COINBASE: _visible(_closes(minutes, 10.0), "AUSDT", lag=0),
        AGG_FLOW: _visible(_flows(minutes), "AUSDT", lag=0),
    }
    decisions = pl.Series("decision_ns", [JAN + k * timeframe + M for k in range(1, count + 1)])
    out = assemble(decisions, ["AUSDT"], KLINES_A, PanelConfig(timeframe), extras=extras).sort("decision_ns")
    per_bar = timeframe // M
    assert out["coinbase_close"].to_list() == [10.0 + k * per_bar - 1 for k in range(1, count + 1)]
    assert out["flow_buy_quote"].to_list() == [float(per_bar)] * count


def test_a_source_asked_for_without_rows_gives_null_columns_of_the_right_type() -> None:
    out = _assembled({AGG_FLOW: pl.DataFrame(), BYBIT_FLOW: pl.DataFrame()})
    for column in ("flow_buy_quote", "flow_large_sell_quote", "bybit_buy_quote", "bybit_sell_quote"):
        assert out[column].null_count() == out.height and out.schema[column] == pl.Float64


def test_a_panel_that_asks_for_no_symbol_source_has_the_columns_it_had() -> None:
    plain = assemble(DECISIONS, ["AUSDT"], KLINES_A, CONFIG)
    assert not {panel for source in SYMBOL_DATASETS.values() for _l, panel, _h in source.columns} & set(plain.columns)
    assert plain.equals(assemble(DECISIONS, ["AUSDT"], KLINES_A, CONFIG, extras=None))


# --- the loader and the shard key ---------------------------------------------------------------------------------


def _lake(root: Path, ds: str, symbol: str, month: str, frame: pl.DataFrame) -> None:
    write_frame(frame, root / "lake" / ds / month / f"{symbol}-{month}-v1.parquet", symbol=symbol)


@pytest.fixture
def env(tmp_path: Path) -> Generator[tuple[Catalog, Path]]:
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    bootstrap_expansion_1(catalog)
    for k, symbol in enumerate(("AUSDT", "1000BUSDT")):
        iid = catalog.add_instrument(Instrument("binance", symbol, symbol[:-4], "USDT", "usdm_perp"))
        catalog.add_membership(iid, RULE, from_ns=JAN, to_ns=None)
        _lake(tmp_path, KLINES, symbol, "2026-01", _minutes(JAN, FEB, seed=k))
    _lake(tmp_path, COINBASE, "B-USD", "2026-01", _closes(list(range(3 * 24 * 60)), 10.0))
    _lake(tmp_path, COINBASE, "C-USD", "2026-01", _closes(list(range(60)), 500.0))  # no such contract in the panel
    yield catalog, tmp_path
    catalog.close()


def test_load_panel_reads_the_source_under_its_own_name_and_scales_it(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    panel = load_panel(
        PointInTime(catalog),
        root,
        ["AUSDT", "1000BUSDT"],
        first_bar_ns=JAN,
        last_bar_ns=LAST_BAR,
        config=CONFIG,
        rule=RULE,
        datasets=(KLINES, COINBASE),
    )
    frame = panel.frame
    a = frame.filter(pl.col("symbol") == "AUSDT")
    b = frame.filter(pl.col("symbol") == "1000BUSDT").sort("decision_ns")
    assert a["coinbase_close"].null_count() == a.height  # no A-USD file: null, not another symbol's value
    first = b.filter(pl.col("decision_ns") == JAN + H + CONFIG.decision_delay_ns).row(0, named=True)
    assert first["coinbase_close"] == 1000.0 * (10.0 + 59)  # the close of 00:59, at the 1000x contract's level
    assert b["coinbase_close"].drop_nulls().len() > 40
    names = [p for p, _s in panel.files if COINBASE in p]
    assert names == [f"lake/{COINBASE}/2026-01/B-USD-2026-01-v1.parquet"]


def test_the_shard_key_lists_the_files_the_loader_opens(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    pit = PointInTime(catalog)
    loaded = load_panel(
        pit,
        root,
        ["1000BUSDT"],
        first_bar_ns=JAN,
        last_bar_ns=FEB - 2 * H,
        config=CONFIG,
        rule=RULE,
        datasets=(KLINES, COINBASE),
    ).files
    store = PanelStore(root / "cache")
    _key, files = store.key(pit, root, "1000BUSDT", Window(JAN, FEB), CONFIG, rule=RULE, datasets=(KLINES, COINBASE))
    assert sorted(p for p, _s in files if COINBASE in p) == sorted(p for p, _s in loaded if COINBASE in p)
    assert any("B-USD-2026-01" in p for p, _s in files)
    plain, plain_files = store.key(
        pit, root, "1000BUSDT", Window(JAN, FEB), CONFIG, rule=RULE, datasets=DEFAULT_DATASETS
    )
    assert not any(COINBASE in p for p, _s in plain_files) and plain != _key


def test_a_shard_with_a_symbol_source_builds_and_reads_back(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    store = PanelStore(root / "cache")
    meta, built = store.shard(
        PointInTime(catalog), root, "1000BUSDT", Window(JAN, FEB), CONFIG, rule=RULE, datasets=(KLINES, COINBASE)
    )
    frame, _funding = store.read(meta)
    assert built and frame["coinbase_close"].drop_nulls().len() > 0
