"""powerplan P4b-2 (ADR-084 decision 3): market-level panel columns. A market dataset (one series for the whole
market, DefiLlama's stablecoin supply under the lake symbol `ALL`) is read once through the point-in-time path and
attached to every member row by a backward as-of join on the decision time, never by symbol."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from quant_research.backtest import panel as panel_module
from quant_research.backtest.panel import (
    MARKET_DATASETS,
    PanelConfig,
    assemble,
    bulk_source,
    decision_grid,
    load_panel,
)
from quant_research.backtest.panel_store import DEFAULT_DATASETS, PanelStore, Window
from quant_research.catalog.bootstrap import bootstrap, bootstrap_expansion_1
from quant_research.catalog.store import Catalog, Instrument, LagPolicy
from quant_research.data.access import PointInTime
from quant_research.data.lake import write_frame
from quant_research.strategy.ops import KLINES, MARK, STABLECOINS

M = 60 * 10**9
H = 60 * M
D = 24 * H
JAN = 1_767_225_600 * 10**9  # 2026-01-01 00:00 UTC (inside the epoch-2 research window 2024-12 .. 2026-07)
FEB = JAN + 31 * D
MAR = FEB + 28 * D
RULE = "binance.um.pit_top100.v1"
CONFIG = PanelConfig(H)
GAP_DAYS = range(10, 15)  # no DefiLlama row for 2026-01-11 .. 2026-01-15
LAST_BAR = JAN + 20 * D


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


def _stablecoins(days: range, *, skip: range = range(0)) -> pl.DataFrame:
    """DefiLlama rows as `bulk/external.py` parses them: 00:00 UTC of the day, pegged and total supply."""
    keep = [d for d in days if d not in skip]
    return pl.DataFrame(
        {
            "event_ns": [JAN + d * D for d in keep],
            "pegged_usd": [1_000.0 + d for d in keep],
            "total_usd": [2_000.0 + d for d in keep],
        }
    )


def _lake(root: Path, ds: str, symbol: str, month: str, frame: pl.DataFrame, *, version: str = "v1") -> None:
    write_frame(frame, root / "lake" / ds / month / f"{symbol}-{month}-{version}.parquet", symbol=symbol)


@pytest.fixture
def env(tmp_path: Path) -> Generator[tuple[Catalog, Path]]:
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    bootstrap_expansion_1(catalog)  # registers defillama.stablecoins_1d with its D+2 lag and epoch-2 windows
    for symbol in ("AUSDT", "BUSDT"):
        iid = catalog.add_instrument(Instrument("binance", symbol, symbol[:-4], "USDT", "usdm_perp"))
        catalog.add_membership(iid, RULE, from_ns=JAN, to_ns=None)
    for k, symbol in enumerate(("AUSDT", "BUSDT")):
        _lake(tmp_path, KLINES, symbol, "2026-01", _minutes(JAN, FEB, seed=k))
        _lake(tmp_path, KLINES, symbol, "2026-02", _minutes(FEB, MAR, seed=10 + k))
    _lake(tmp_path, MARK, "AUSDT", "2026-01", _minutes(JAN, FEB, seed=20))
    yield catalog, tmp_path
    catalog.close()


def _with_market(root: Path) -> None:
    _lake(root, STABLECOINS, "ALL", "2026-01", _stablecoins(range(31), skip=GAP_DAYS))


def _load(pit: PointInTime, root: Path, datasets: tuple[str, ...]) -> pl.DataFrame:
    return load_panel(
        pit,
        root,
        ["AUSDT", "BUSDT"],
        first_bar_ns=JAN,
        last_bar_ns=LAST_BAR,
        config=CONFIG,
        rule=RULE,
        datasets=datasets,
    ).frame


# --- a panel without a market dataset is what it was ------------------------------------------------------------

COLUMNS_BEFORE: list[tuple[str, str]] = [
    ("symbol", "String"),
    ("decision_ns", "Int64"),
    ("bar_start_ns", "Int64"),
    ("open", "Float64"),
    ("high", "Float64"),
    ("low", "Float64"),
    ("close", "Float64"),
    ("minutes", "Int64"),
    ("volume", "Float64"),
    ("quote_volume", "Float64"),
    ("bar_stale", "Boolean"),  # ADR-087 addendum 2: a loaded (real) panel marks a carried bar
    ("mark_close", "Float64"),
    ("premium_close", "Float64"),
    ("funding_rate", "Float64"),
    ("exec_open", "Float64"),
    ("exec_high", "Float64"),
    ("exec_low", "Float64"),
    ("exec_close", "Float64"),
    ("exec_minutes", "Int64"),
    ("mark_exec_high", "Float64"),
    ("mark_exec_low", "Float64"),
    ("complete", "Boolean"),
    ("member", "Boolean"),
]


def test_the_shard_key_of_a_panel_without_market_data_is_unchanged(
    env: tuple[Catalog, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog, root = env
    _with_market(root)  # present in the lake, but this panel does not ask for it
    store = PanelStore(root / "cache")

    def key() -> tuple[str, tuple[tuple[str, int], ...]]:
        return store.key(
            PointInTime(catalog), root, "AUSDT", Window(JAN, MAR), CONFIG, rule=RULE, datasets=DEFAULT_DATASETS
        )

    with_device, files = key()
    # the same key with the device switched off (no market dataset known: the code before P4b-2). A digest pinned
    # on Windows failed on the Linux CI (run 50459404086): the key hashes the test's parquet file sizes, which differ
    # by platform, so the comparison is made within one run
    monkeypatch.setattr(panel_module, "MARKET_DATASETS", {})
    without_device, files_without = key()
    assert not any("ALL-" in p for p, _s in files)
    assert files == files_without
    assert with_device == without_device


def test_the_columns_of_a_panel_without_market_data_are_unchanged(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    _with_market(root)
    frame = _load(PointInTime(catalog), root, DEFAULT_DATASETS)
    assert [(c, str(t)) for c, t in frame.schema.items()] == COLUMNS_BEFORE
    assert "stable_usd" not in frame.columns


# --- the market dataset resolves to the ALL files, in the loader and the shard key ---------------------------------


def test_the_stablecoin_dataset_is_a_market_dataset_stored_under_all() -> None:
    assert STABLECOINS == "defillama.stablecoins_1d"
    assert STABLECOINS in MARKET_DATASETS
    source = MARKET_DATASETS[STABLECOINS]
    assert source.lake_symbol == "ALL" and dict(source.columns) == {"pegged_usd": "stable_usd"}
    assert bulk_source("AUSDT", STABLECOINS) == ("ALL", 1.0)
    assert bulk_source("1000SHIBUSDT", STABLECOINS) == ("ALL", 1.0)


def test_the_shard_key_names_the_all_files_and_the_market_lag(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    _with_market(root)
    store = PanelStore(root / "cache")
    pit = PointInTime(catalog)
    window = Window(JAN, MAR)
    plain, _ = store.key(pit, root, "AUSDT", window, CONFIG, rule=RULE, datasets=(KLINES,))
    key, files = store.key(pit, root, "AUSDT", window, CONFIG, rule=RULE, datasets=(KLINES, STABLECOINS))
    assert key != plain
    assert f"lake/{STABLECOINS}/2026-01/ALL-2026-01-v1.parquet" in [p for p, _s in files]
    catalog.add_lag_policy(LagPolicy(STABLECOINS, 3 * D, "test: a re-calibrated, larger lag"))
    lagged, _ = store.key(pit, root, "AUSDT", window, CONFIG, rule=RULE, datasets=(KLINES, STABLECOINS))
    assert lagged != key
    _lake(root, STABLECOINS, "ALL", "2026-01", _stablecoins(range(31)), version="v2")  # a refetch fills the gap
    refetched, files2 = store.key(pit, root, "AUSDT", window, CONFIG, rule=RULE, datasets=(KLINES, STABLECOINS))
    assert refetched != lagged and f"lake/{STABLECOINS}/2026-01/ALL-2026-01-v2.parquet" in [p for p, _s in files2]


def test_a_shard_with_the_market_column_builds_and_reads_back(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    _with_market(root)
    store = PanelStore(root / "cache")
    meta, built = store.shard(
        PointInTime(catalog), root, "AUSDT", Window(JAN, MAR), CONFIG, rule=RULE, datasets=(KLINES, STABLECOINS)
    )
    assert built and any("ALL-2026-01" in p for p, _s in meta.files)
    frame, _funding = store.read(meta)
    assert "stable_usd" in frame.columns and frame["stable_usd"].drop_nulls().len() > 0


# --- point in time: D's value is seen only once the registered lag has passed ------------------------------------


def _first_visible(pit: PointInTime, day: int) -> int:
    """The availability the catalog gives day `day` (interval start + one day + the registered D+2 lag)."""
    row = pit.with_available(_stablecoins(range(day, day + 1)), STABLECOINS)
    return int(row["available_ns"][0])


def test_the_registered_lag_puts_day_d_after_its_end_plus_two_days(env: tuple[Catalog, Path]) -> None:
    catalog, _root = env
    assert _first_visible(PointInTime(catalog), 5) == JAN + 5 * D + D + 2 * D


def test_a_days_value_is_invisible_just_before_its_availability_and_visible_from_it(env: tuple[Catalog, Path]) -> None:
    catalog, _root = env
    pit = PointInTime(catalog)
    rows = pit.rows_visible(_stablecoins(range(31)), STABLECOINS)
    boundary = _first_visible(pit, 5)
    decisions = pl.Series("decision_ns", [boundary - 1, boundary, boundary + H])
    klines = _minutes(JAN, FEB, seed=0).with_columns(
        pl.lit("AUSDT").alias("symbol"), (pl.col("event_ns") + 2 * M).alias("available_ns")
    )
    out = assemble(decisions, ["AUSDT"], klines, CONFIG, market={STABLECOINS: rows}).sort("decision_ns")
    assert out["stable_usd"].to_list() == [1_004.0, 1_005.0, 1_005.0]  # day 4 just before, day 5 from the boundary


def test_load_panel_attaches_one_value_per_decision_to_every_member(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    _with_market(root)
    pit = PointInTime(catalog)
    frame = _load(pit, root, (KLINES, STABLECOINS))
    per_decision = frame.group_by("decision_ns").agg(pl.col("stable_usd").n_unique().alias("n"), pl.len().alias("rows"))
    assert per_decision["rows"].min() == 2 and per_decision["n"].max() == 1  # both symbols carry the same value
    by_time = dict(frame.filter(pl.col("symbol") == "AUSDT").select("decision_ns", "stable_usd").iter_rows())
    day0 = _first_visible(pit, 0)
    assert by_time[day0 - H + M] is None  # the hour before day 0 is available: nothing yet
    assert by_time[day0 + M] == 1_000.0
    assert by_time[_first_visible(pit, 9) + M] == 1_009.0
    assert decision_grid(JAN, LAST_BAR, CONFIG).len() == frame.height // 2


def test_a_gap_in_the_market_series_is_null_not_the_last_value(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    _with_market(root)
    pit = PointInTime(catalog)
    frame = _load(pit, root, (KLINES, STABLECOINS)).filter(pl.col("symbol") == "AUSDT")
    by_time = dict(frame.select("decision_ns", "stable_usd").iter_rows())
    day9 = _first_visible(pit, 9)
    assert by_time[day9 + D - H + M] == 1_009.0  # day 9 is the newest value for one interval
    stale = [v for t, v in by_time.items() if day9 + D < t < _first_visible(pit, 15)]
    assert stale and all(v is None for v in stale)  # days 10..14 are missing: no stale day-9 value
    assert by_time[_first_visible(pit, 15) + M] == 1_015.0


def test_a_market_dataset_without_files_gives_a_null_column(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    panel = load_panel(
        PointInTime(catalog),
        root,
        ["AUSDT"],
        first_bar_ns=JAN,
        last_bar_ns=LAST_BAR,
        config=CONFIG,
        rule=RULE,
        datasets=(KLINES, STABLECOINS),
    )
    assert panel.frame["stable_usd"].null_count() == panel.frame.height
    assert not any("ALL-" in p for p, _s in panel.files)


def test_a_window_starting_on_the_first_of_a_month_sees_the_previous_month_s_last_value(
    env: tuple[Catalog, Path],
) -> None:
    """Review follow-up: a row becomes visible days after its event (D+3), so the first decisions of a month read
    the previous month's file; the loader and the shard key both list it."""
    catalog, root = env
    _with_market(root)
    _lake(root, STABLECOINS, "ALL", "2026-02", _stablecoins(range(31, 59)))
    pit = PointInTime(catalog)
    panel = load_panel(
        pit,
        root,
        ["AUSDT"],
        first_bar_ns=FEB,
        last_bar_ns=FEB + 5 * D,
        config=CONFIG,
        rule=RULE,
        datasets=(KLINES, STABLECOINS),
    )
    first = panel.frame.sort("decision_ns").row(0, named=True)
    assert first["decision_ns"] < _first_visible(pit, 29)  # before any February-file row is visible
    assert first["stable_usd"] == 1_028.0  # January 29, visible from February 1 00:00
    assert f"lake/{STABLECOINS}/2026-01/ALL-2026-01-v1.parquet" in [p for p, _s in panel.files]
    _key, files = PanelStore(root / "cache").key(
        pit, root, "AUSDT", Window(FEB, MAR), CONFIG, rule=RULE, datasets=(KLINES, STABLECOINS)
    )
    assert f"lake/{STABLECOINS}/2026-01/ALL-2026-01-v1.parquet" in [p for p, _s in files]


def test_the_loader_lists_the_all_files_once_in_the_data_version(env: tuple[Catalog, Path]) -> None:
    catalog, root = env
    _with_market(root)
    panel = load_panel(
        PointInTime(catalog),
        root,
        ["AUSDT", "BUSDT"],
        first_bar_ns=JAN,
        last_bar_ns=LAST_BAR,
        config=CONFIG,
        rule=RULE,
        datasets=(KLINES, STABLECOINS),
    )
    assert [p for p, _s in panel.files].count(f"lake/{STABLECOINS}/2026-01/ALL-2026-01-v1.parquet") == 1
