"""D4-1 (ADR-077) step 6: tools/calibrate_costs.py end to end on a small synthetic lake (quotes in the J0 research
block, bulk 1m klines and book depth in the research windows)."""

from __future__ import annotations

import json
import math
import runpy
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import numpy as np
import polars as pl
import pytest

from quant_research.backtest import cost_calibration as cc
from quant_research.catalog import calendar as cal
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog
from quant_research.data.lake import write_frame
from quant_research.research.store import ResearchStore

S = 10**9
HOUR = 3_600 * S
DAY = 24 * HOUR
SYMBOLS = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
HALF = {"AAAUSDT": 0.0001, "BBBUSDT": 0.0003, "CCCUSDT": 0.0006}
J0 = cal.JOINT_T0_NS
QUOTE_FROM = (J0 // HOUR + 1) * HOUR  # the first whole hour of the J0 block
QUOTE_HOURS = 12


def _ns(y: int, m: int, d: int = 1) -> int:
    return int(datetime(y, m, d, tzinfo=UTC).timestamp()) * S


def _quotes(root: Path) -> None:
    rng = np.random.default_rng(3)
    for h in range(QUOTE_HOURS):
        start = QUOTE_FROM + h * HOUR
        parts: list[pl.DataFrame] = []
        for k, sym in enumerate(SYMBOLS):
            t = start + np.arange(3_600, dtype=np.int64) * S
            mid = 100.0 * (1 + k) * np.exp(np.cumsum(rng.normal(0, 2e-4, 3_600)))
            half = HALF[sym]
            parts.append(
                pl.DataFrame(
                    {
                        "symbol": [sym] * 3_600,
                        "event_ns": t,
                        "received_ns": t + S // 10,
                        "bid_price": mid * (1 - half),
                        "ask_price": mid * (1 + half),
                    }
                )
            )
        day = datetime.fromtimestamp(start // S, tz=UTC).strftime("%Y-%m-%d")
        write_frame(pl.concat(parts), root / "lake" / "binance.um.book_ticker_1s" / day / f"seg{h:02d}.parquet")


def _klines(root: Path, sym: str, first_ns: int, days: int, *, scale: float) -> None:
    rng = np.random.default_rng([zlib.crc32(sym.encode("utf-8")), first_ns // S])  # deterministic per run
    n = days * 1_440
    t = first_ns + np.arange(n, dtype=np.int64) * 60 * S
    close = 100.0 * np.exp(np.cumsum(rng.normal(0, 1e-3, n)))
    spread = scale * close
    month = datetime.fromtimestamp(first_ns // S, tz=UTC).strftime("%Y-%m")
    frame = pl.DataFrame(
        {
            "event_ns": t,
            "open": close,
            "high": close + spread,
            "low": close - spread,
            "close": close + rng.choice([-1.0, 1.0], n) * spread / 2,
            "volume": np.full(n, 10.0),
            "quote_volume": np.full(n, 1e6),
        }
    )
    write_frame(
        frame,
        root / "lake" / "binance.um.bulk.klines_1m" / month / f"{sym}-{month}-20260101T000000000Z.parquet",
        symbol=sym,
    )


def _depth(root: Path, sym: str, month_ns: int) -> None:
    month = datetime.fromtimestamp(month_ns // S, tz=UTC).strftime("%Y-%m")
    rows: list[tuple[int, float, float, float]] = []
    for h in range(48):
        t = month_ns + h * HOUR
        for p in (-5.0, -1.0, 0.2, 1.0, 2.0, 3.0, 4.0, 5.0):
            rows.append((t, p, 1.0, abs(p) * 5e7))
    frame = pl.DataFrame(rows, schema=["event_ns", "percentage", "depth", "notional"], orient="row")
    write_frame(
        frame,
        root / "lake" / "binance.um.bulk.book_depth" / month / f"{sym}-{month}-20260101T000000000Z.parquet",
        symbol=sym,
    )


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    (tmp_path / "meta").mkdir()
    c = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(c)
    cal.apply_registration(c, cal.plan_registration(c))  # the joint calendar, as in production
    c.close()
    ResearchStore.open(tmp_path / "meta" / "research.db").close()
    _quotes(tmp_path)
    for k, sym in enumerate(SYMBOLS):
        _klines(tmp_path, sym, QUOTE_FROM - HOUR, 1, scale=HALF[sym] * (1 + 0.1 * k))  # the J0 hours
        for m in (4, 5, 6):  # the latest research months: ADV, history, impact sigma
            _klines(tmp_path, sym, _ns(2026, m), 12, scale=HALF[sym])
            _depth(tmp_path, sym, _ns(2026, m))
    return tmp_path


def _run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str]) -> dict[str, object]:
    tool = Path(__file__).resolve().parents[2] / "tools" / "calibrate_costs.py"
    monkeypatch.setattr("sys.argv", [str(tool), "--now-ns", str(QUOTE_FROM + QUOTE_HOURS * HOUR), *args])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(tool), run_name="__main__")
    assert done.value.code == 0
    return cast(dict[str, object], json.loads(capsys.readouterr().out))


def test_the_dry_run_measures_every_symbol_and_writes_nothing(
    lake: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run(monkeypatch, capsys, ["--history-months", "1", "--impact-table"])
    assert out["symbols_with_level"] == 3 and out["valid_hours"] == 3 * QUOTE_HOURS
    assert out["adv_month"] == "2026-06" and out["symbols_with_adv"] == 3
    assert out["depth_coverage"] == 1.0 and out["impact"] == "fitted" and out["symbols_with_impact_k"] == 3
    assert out["repriced_trials"] == 0
    estimators = cast(dict[str, object], out["estimators"])
    assert set(estimators) == {"corwin_schultz", "abdi_ranaldo"}
    assert not (lake / "run" / "cost-calibration").exists()


def test_write_stores_the_table_once_and_it_reads_back_with_the_measured_levels(
    lake: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run(monkeypatch, capsys, ["--no-history", "--write"])
    folder = lake / "run" / "cost-calibration"
    tables = sorted(folder.glob("cost-cal-v1-*.json"))
    assert len(tables) == 1 and len(list(folder.glob("*.md"))) == 1
    table = cc.from_json(tables[0].read_text(encoding="utf-8"))
    assert table.version_id == out["version_id"]
    for sym, half in HALF.items():
        assert table.symbol_level[sym] == pytest.approx(half, rel=1e-3)
    monkeypatch.setattr(
        "sys.argv",
        [
            str(Path(__file__).resolve().parents[2] / "tools" / "calibrate_costs.py"),
            "--now-ns",
            str(QUOTE_FROM + QUOTE_HOURS * HOUR),
            "--no-history",
            "--write",
        ],
    )
    with pytest.raises(SystemExit, match="never overwritten"):
        runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "calibrate_costs.py"), run_name="__main__")


def _s3_trial(root: Path, symbols: list[str], pnl: list[float], costs: float) -> None:
    """One finished S3 trial (experiment, trial, backtest_run rows) for the re-pricing table."""
    import sqlite3
    import zlib as z

    conn = sqlite3.connect(root / "meta" / "research.db")
    try:
        window = [_ns(2026, 6, 2), _ns(2026, 6, 28)]
        config = {"symbols": symbols, "window": window, "capital": 10_000.0}
        conn.execute("insert into experiment values (?, ?, ?, ?, ?)", ("key1", "h1", "{}", json.dumps(config), 1))
        conn.execute(
            "insert into trial (trial_id, experiment_key, spec_hash, stage, status, metrics_json, env_id, code_sha, "
            "started_ns, finished_ns) values (1, 'key1', 'h1', 'S3', 'done', ?, 'E', 'sha', 1, 2)",
            (json.dumps({"costs": costs}),),
        )
        blob = z.compress(np.asarray(pnl, dtype="<f8").tobytes())
        conn.execute(
            "insert into backtest_run (trial_id, engine, fidelity, data_version, lag_versions_json, "
            "seal_epochs_json, cost_json, window_from_ns, window_to_ns, pnl_daily, created_ns) "
            "values (1, 'event', 'L1', 'd', '{}', '{}', '{}', ?, ?, ?, 3)",
            (window[0], window[1], blob),
        )
        conn.commit()
    finally:
        conn.close()


def test_the_impact_table_re_prices_a_finished_s3_trial_from_the_symbol_levels(
    lake: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review findings 1-2 and 4: equal weight over the run's symbols at their levels (a symbol without quotes or
    ADV takes the prior), and the break-even multiple 1 + total pnl / total cost."""
    _s3_trial(lake, ["AAAUSDT", "ZZZUSDT"], [0.004, 0.003, 0.003], costs=50.0)  # costs 0.5 % of capital
    out = _run(monkeypatch, capsys, ["--no-history", "--impact-table"])
    assert out["repriced_trials"] == 1
    expected = ((0.0005 + HALF["AAAUSDT"]) + (0.0005 + 0.0003)) / 2 / 0.0008
    assert out["repriced_cost_ratio_median"] == pytest.approx(expected, rel=1e-2)
    assert out["repriced_breakeven_median"] == pytest.approx(1 + 0.01 / 0.005)


def test_every_symbol_with_an_adv_gets_its_decile_impact_k(
    lake: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review finding 3: k is fitted per ADV decile (least squares) and assigned to every symbol with an ADV."""
    out = _run(monkeypatch, capsys, ["--no-history", "--write"])
    table = cc.from_json(next((lake / "run" / "cost-calibration").glob("*.json")).read_text(encoding="utf-8"))
    assert out["symbols_with_impact_k"] == 3 and set(table.impact_k) == set(SYMBOLS)
    assert all(math.isfinite(k) and k > 0 for k in table.impact_k.values())
