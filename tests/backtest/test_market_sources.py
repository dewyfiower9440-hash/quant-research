"""srcloop1b step 6: the market-level sources of `docs/measurements/2026-12-30-source-columns.md`. A market dataset
may hold several lake symbols (BTC and ETH of one dataset), each with its own panel columns; the loader and the
shard key list the same files; a panel that does not ask for them is what it was."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from quant_research.backtest import panel as panel_module
from quant_research.backtest.panel import MARKET_DATASETS, PanelConfig, assemble, lake_symbols, load_panel
from quant_research.backtest.panel_store import PanelStore, Window
from quant_research.bulk import external
from quant_research.catalog.bootstrap import bootstrap, bootstrap_expansion_1
from quant_research.catalog.store import Catalog, Instrument
from quant_research.data.access import PointInTime, SealViolationError
from quant_research.data.lake import write_frame
from quant_research.strategy.ops import (
    COINMETRICS,
    DERIBIT_FUNDING,
    DERIBIT_TRADES,
    DVOL,
    FNG,
    KLINES,
    STABLECOINS,
)

M = 60 * 10**9
H = 60 * M
D = 24 * H
JAN = 1_767_225_600 * 10**9  # 2026-01-01 00:00 UTC, inside the research window 2024-12 .. 2026-07
FEB = JAN + 31 * D
DEC24 = 1_733_011_200 * 10**9  # 2024-12-01 00:00 UTC, the first instant of that window
RULE = "binance.um.pit_top100.v1"
CONFIG = PanelConfig(H)
LAST_BAR = JAN + 6 * D

# the fixed list (docs/measurements/2026-12-30-source-columns.md, table 1): panel column -> dataset, lake symbol,
# lake column, the oldest a value may be
EXPECTED: dict[str, tuple[str, str, str, int]] = {
    "stable_usd": (STABLECOINS, "ALL", "pegged_usd", D),
    "fng": (FNG, "MARKET", "value", D),
    "cm_mvrv_btc": (COINMETRICS, "BTC", "CapMVRVCur", D),
    "cm_mvrv_eth": (COINMETRICS, "ETH", "CapMVRVCur", D),
    "cm_addr_btc": (COINMETRICS, "BTC", "AdrActCnt", D),
    "cm_addr_eth": (COINMETRICS, "ETH", "AdrActCnt", D),
    "cm_tx_btc": (COINMETRICS, "BTC", "TxCnt", D),
    "cm_tx_eth": (COINMETRICS, "ETH", "TxCnt", D),
    "dvol_btc": (DVOL, "BTC", "close", 2 * H),
    "dvol_eth": (DVOL, "ETH", "close", 2 * H),
    "deribit_funding_btc": (DERIBIT_FUNDING, "BTC", "interest_8h", 2 * H),
    "deribit_funding_eth": (DERIBIT_FUNDING, "ETH", "interest_8h", 2 * H),
    "deribit_opt_call_btc": (DERIBIT_TRADES, "BTC-OPTION", "call_notional_usd", 2 * H),
    "deribit_opt_put_btc": (DERIBIT_TRADES, "BTC-OPTION", "put_notional_usd", 2 * H),
    "deribit_opt_call_eth": (DERIBIT_TRADES, "ETH-OPTION", "call_notional_usd", 2 * H),
    "deribit_opt_put_eth": (DERIBIT_TRADES, "ETH-OPTION", "put_notional_usd", 2 * H),
}


def test_the_registry_is_the_fixed_list() -> None:
    got: dict[str, tuple[str, str, str, int]] = {}
    for dataset_id, source in MARKET_DATASETS.items():
        for symbol, columns in source.series:
            for lake, panel in columns:
                assert panel not in got  # one panel column, one source
                got[panel] = (dataset_id, symbol, lake, source.max_age_ns)
    assert got == EXPECTED


def test_the_dataset_ids_are_the_ones_the_fetch_code_writes() -> None:
    assert (FNG, COINMETRICS, DVOL) == (external.FNG_DATASET, external.COINMETRICS_DATASET, external.DVOL_DATASET)
    assert (DERIBIT_FUNDING, DERIBIT_TRADES) == (external.DERIBIT_FUNDING_DATASET, external.DERIBIT_TRADES_DATASET)
    assert set(external.COINMETRICS_METRICS) >= {"CapMVRVCur", "AdrActCnt", "TxCnt"}


def test_lake_symbols_names_every_series_of_a_market_dataset_and_the_contract_otherwise() -> None:
    assert lake_symbols("AUSDT", COINMETRICS) == ["BTC", "ETH"]
    assert lake_symbols("AUSDT", STABLECOINS) == ["ALL"]
    assert lake_symbols("AUSDT", DERIBIT_TRADES) == ["BTC-OPTION", "ETH-OPTION"]
    assert lake_symbols("AUSDT", KLINES) == ["AUSDT"]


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


def _hourly(start: int, hours: list[int], base: float) -> pl.DataFrame:
    """DVOL candles as `bulk/external.py` `parse_dvol` gives them: the hour's start and its OHLC."""
    close = [base + h for h in hours]
    return pl.DataFrame(
        {"event_ns": [start + h * H for h in hours], "open": close, "high": close, "low": close, "close": close}
    )


def _daily_metrics(start: int, days: range, base: float) -> pl.DataFrame:
    """Coin Metrics rows as `parse_coinmetrics` gives them (without the symbol, which the lake writer adds)."""
    return pl.DataFrame(
        {
            "event_ns": [start + d * D for d in days],
            "PriceUSD": [1.0 for _ in days],
            "CapMrktCurUSD": [1.0 for _ in days],
            "CapMVRVCur": [base + d for d in days],
            "AdrActCnt": [10 * base + d for d in days],
            "TxCnt": [100 * base + d for d in days],
        }
    )


def _lake(root: Path, ds: str, symbol: str, month: str, frame: pl.DataFrame, *, version: str = "v1") -> None:
    write_frame(frame, root / "lake" / ds / month / f"{symbol}-{month}-{version}.parquet", symbol=symbol)


@pytest.fixture
def env(tmp_path: Path) -> Generator[tuple[Catalog, Path]]:
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    bootstrap_expansion_1(catalog)
    for symbol in ("AUSDT", "BUSDT"):
        iid = catalog.add_instrument(Instrument("binance", symbol, symbol[:-4], "USDT", "usdm_perp"))
        catalog.add_membership(iid, RULE, from_ns=DEC24, to_ns=None)
    for k, symbol in enumerate(("AUSDT", "BUSDT")):
        _lake(tmp_path, KLINES, symbol, "2026-01", _minutes(JAN, FEB, seed=k))
    yield catalog, tmp_path
    catalog.close()


def _load(pit: PointInTime, root: Path, datasets: tuple[str, ...], *, last: int = LAST_BAR) -> panel_module.Panel:
    return load_panel(
        pit, root, ["AUSDT", "BUSDT"], first_bar_ns=JAN, last_bar_ns=last, config=CONFIG, rule=RULE, datasets=datasets
    )


def _klines_for_assemble() -> pl.DataFrame:
    return _minutes(JAN, JAN + 3 * D, seed=0).with_columns(
        pl.lit("AUSDT").alias("symbol"), (pl.col("event_ns") + 2 * M).alias("available_ns")
    )


# --- one dataset, two lake symbols -------------------------------------------------------------------------------


def test_each_lake_symbol_of_a_dataset_fills_its_own_columns() -> None:
    hours = list(range(48))
    rows = pl.concat(
        [
            _hourly(JAN, hours, 50.0).with_columns(pl.lit("BTC").alias("symbol")),
            _hourly(JAN, hours, 70.0).with_columns(pl.lit("ETH").alias("symbol")),
        ]
    ).with_columns((pl.col("event_ns") + H + 5 * M).alias("available_ns"))
    decisions = pl.Series("decision_ns", [JAN + 10 * H + 6 * M, JAN + 20 * H + 6 * M])
    out = assemble(decisions, ["AUSDT"], _klines_for_assemble(), CONFIG, market={DVOL: rows}).sort("decision_ns")
    # at hh:06 the newest visible candle is the one that started an hour and six minutes ago
    assert out["dvol_btc"].to_list() == [59.0, 69.0]
    assert out["dvol_eth"].to_list() == [79.0, 89.0]


def test_a_lake_symbol_without_rows_gives_null_columns_and_the_other_keeps_its_values() -> None:
    rows = _hourly(JAN, list(range(48)), 50.0).with_columns(
        pl.lit("BTC").alias("symbol"), (pl.col("event_ns") + H + 5 * M).alias("available_ns")
    )
    decisions = pl.Series("decision_ns", [JAN + 10 * H + 6 * M])
    out = assemble(decisions, ["AUSDT"], _klines_for_assemble(), CONFIG, market={DVOL: rows})
    assert out["dvol_btc"].to_list() == [59.0]
    assert out["dvol_eth"].to_list() == [None]
    assert out.schema["dvol_eth"] == pl.Float64


def test_rows_of_a_several_symbol_dataset_without_a_symbol_column_are_refused() -> None:
    rows = _hourly(JAN, [0, 1], 50.0).with_columns((pl.col("event_ns") + H).alias("available_ns"))
    decisions = pl.Series("decision_ns", [JAN + 3 * H])
    with pytest.raises(ValueError, match="symbol"):
        assemble(decisions, ["AUSDT"], _klines_for_assemble(), CONFIG, market={DVOL: rows})


def test_an_hourly_value_older_than_two_hours_is_null_not_carried() -> None:
    hours = [h for h in range(48) if not 10 <= h <= 14]  # no candle for hours 10..14
    rows = _hourly(JAN, hours, 50.0).with_columns(
        pl.lit("BTC").alias("symbol"), (pl.col("event_ns") + H + 5 * M).alias("available_ns")
    )
    visible9 = JAN + 9 * H + H + 5 * M  # the candle of hour 9
    decisions = pl.Series("decision_ns", [visible9, visible9 + 2 * H, visible9 + 2 * H + 1, JAN + 16 * H + 5 * M])
    out = assemble(decisions, ["AUSDT"], _klines_for_assemble(), CONFIG, market={DVOL: rows}).sort("decision_ns")
    assert out["dvol_btc"].to_list() == [59.0, 59.0, None, 65.0]


# --- the loader and the shard key ---------------------------------------------------------------------------------


def _with_coinmetrics(root: Path) -> None:
    _lake(root, COINMETRICS, "BTC", "2026-01", _daily_metrics(JAN, range(31), 2.0))
    _lake(root, COINMETRICS, "ETH", "2026-01", _daily_metrics(JAN, range(31), 3.0))
    _lake(root, COINMETRICS, "SOL", "2026-01", _daily_metrics(JAN, range(31), 9.0))  # not a registered series


def test_load_panel_reads_both_series_and_gives_every_member_the_same_value(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    _with_coinmetrics(root)
    pit = PointInTime(catalog)
    panel = _load(pit, root, (KLINES, COINMETRICS))
    frame = panel.frame
    for column in ("cm_mvrv_btc", "cm_mvrv_eth", "cm_addr_btc", "cm_addr_eth", "cm_tx_btc", "cm_tx_eth"):
        per_decision = frame.group_by("decision_ns").agg(pl.col(column).n_unique().alias("n"))
        assert per_decision["n"].max() == 1
        assert frame[column].drop_nulls().len() > 0
    visible = int(pit.with_available(_daily_metrics(JAN, range(2, 3), 2.0), COINMETRICS)["available_ns"][0])
    at = frame.filter((pl.col("symbol") == "AUSDT") & (pl.col("decision_ns") == visible + M)).row(0, named=True)
    assert (at["cm_mvrv_btc"], at["cm_mvrv_eth"]) == (4.0, 5.0)  # day 2 of each series
    assert (at["cm_addr_btc"], at["cm_tx_eth"]) == (22.0, 302.0)
    names = [p for p, _s in panel.files if COINMETRICS in p]
    assert names == [
        f"lake/{COINMETRICS}/2026-01/BTC-2026-01-v1.parquet",
        f"lake/{COINMETRICS}/2026-01/ETH-2026-01-v1.parquet",
    ]  # once each, and never the series the registry does not name


def test_the_shard_key_lists_the_files_the_loader_opens(env: tuple[Catalog, Path]) -> None:
    """Review of 2026-12-30: one dataset with two lake symbols must name the same files in both paths."""
    catalog, root = env
    _with_coinmetrics(root)
    pit = PointInTime(catalog)
    loaded = sorted(p for p, _s in _load(pit, root, (KLINES, COINMETRICS), last=FEB - 2 * H).files if COINMETRICS in p)
    _key, files = PanelStore(root / "cache").key(
        pit, root, "AUSDT", Window(JAN, FEB), CONFIG, rule=RULE, datasets=(KLINES, COINMETRICS)
    )
    assert sorted(p for p, _s in files if COINMETRICS in p) == loaded
    assert len(loaded) == 2


def test_a_shard_with_two_series_builds_and_reads_back(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    _with_coinmetrics(root)
    store = PanelStore(root / "cache")
    meta, built = store.shard(
        PointInTime(catalog), root, "AUSDT", Window(JAN, FEB), CONFIG, rule=RULE, datasets=(KLINES, COINMETRICS)
    )
    frame, _funding = store.read(meta)
    assert built
    assert frame["cm_mvrv_btc"].drop_nulls().len() > 0 and frame["cm_mvrv_eth"].drop_nulls().len() > 0


def test_the_key_of_the_stablecoin_panel_is_what_it_was_before_the_new_sources(
    env: tuple[Catalog, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compared within one run (a pinned digest differs by platform): the registry cut back to the one entry it
    had gives the same key and files."""
    catalog, root = env
    _with_coinmetrics(root)
    _lake(
        root,
        STABLECOINS,
        "ALL",
        "2026-01",
        pl.DataFrame({"event_ns": [JAN + d * D for d in range(31)], "pegged_usd": [1.0] * 31}),
    )
    store = PanelStore(root / "cache")

    def key() -> tuple[str, tuple[tuple[str, int], ...]]:
        return store.key(
            PointInTime(catalog), root, "AUSDT", Window(JAN, FEB), CONFIG, rule=RULE, datasets=(KLINES, STABLECOINS)
        )

    now = key()
    monkeypatch.setattr(panel_module, "MARKET_DATASETS", {STABLECOINS: MARKET_DATASETS[STABLECOINS]})
    assert key() == now
    assert any("ALL-2026-01" in p for p, _s in now[1])


def test_a_market_dataset_without_files_gives_null_columns(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    panel = _load(PointInTime(catalog), root, (KLINES, DVOL, FNG))
    for column in ("dvol_btc", "dvol_eth", "fng"):
        assert panel.frame[column].null_count() == panel.frame.height


# --- research reads research-window months only -------------------------------------------------------------------


def test_a_holdout_month_of_a_market_dataset_is_never_opened(tmp_path: Path) -> None:
    """The window starts on 2024-12-01: a market dataset is read from 7 days earlier, which is a holdout month. Its
    file is not opened and not named; the panel is built from the window's own rows."""
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    bootstrap_expansion_1(catalog)
    iid = catalog.add_instrument(Instrument("binance", "AUSDT", "A", "USDT", "usdm_perp"))
    catalog.add_membership(iid, RULE, from_ns=DEC24, to_ns=None)
    jan25 = DEC24 + 31 * D
    _lake(tmp_path, KLINES, "AUSDT", "2024-12", _minutes(DEC24, jan25, seed=0))
    _lake(tmp_path, COINMETRICS, "BTC", "2024-12", _daily_metrics(DEC24, range(31), 2.0))
    held = tmp_path / "lake" / COINMETRICS / "2024-11"
    held.mkdir(parents=True)
    for series in ("BTC", "ETH"):  # both series: the second one is not opened either (review)
        (held / f"{series}-2024-11-v1.parquet").write_bytes(b"not a parquet file: opening it would fail")
    pit = PointInTime(catalog)
    try:
        panel = load_panel(
            pit,
            tmp_path,
            ["AUSDT"],
            first_bar_ns=DEC24,
            last_bar_ns=DEC24 + 6 * D,
            config=CONFIG,
            rule=RULE,
            datasets=(KLINES, COINMETRICS),
        )
        assert not any("2024-11" in p for p, _s in panel.files)
        assert panel.frame["cm_mvrv_btc"].drop_nulls().len() > 0
        _key, files = PanelStore(tmp_path / "cache").key(
            pit, tmp_path, "AUSDT", Window(DEC24, jan25), CONFIG, rule=RULE, datasets=(KLINES, COINMETRICS)
        )
        assert not any("2024-11" in p for p, _s in files)
        with pytest.raises(SealViolationError):  # the klines refuse a span reaching into the holdout (any panel does)
            load_panel(
                pit,
                tmp_path,
                ["AUSDT"],
                first_bar_ns=DEC24 - D,
                last_bar_ns=DEC24 + 6 * D,
                config=CONFIG,
                rule=RULE,
                datasets=(KLINES, COINMETRICS),
            )
    finally:
        catalog.close()
