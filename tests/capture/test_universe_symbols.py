"""tradepath2a: T0's futures quote list = the live top N plus the exported universe members, refreshed daily."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx

from quant_research.capture.http import Fetcher
from quant_research.capture.run import (
    Health,
    apply_binance_universe,
    binance_universe,
    rest_main,
    universe_file_symbols,
)
from quant_research.config import Settings

RANKED = [{"symbol": f"S{i}USDT", "quoteVolume": str(100 - i)} for i in range(8)]


def _write(root: Path, obj: object) -> Path:
    path = root / "run" / "universe-symbols.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
    return path


def _fetcher(rows: list[dict[str, Any]]) -> Fetcher:
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=rows)))
    return Fetcher(client, "binance")


def test_the_file_gives_its_names_and_a_missing_or_damaged_file_gives_none(tmp_path: Path) -> None:
    assert universe_file_symbols(tmp_path / "run" / "universe-symbols.json") == []
    path = _write(tmp_path, {"symbols": ["ETHUSDT", "币安人生USDT", "ETHUSDT"]})
    assert universe_file_symbols(path) == ["ETHUSDT", "币安人生USDT"]
    for bad in ("{", "[]", '{"symbols": "ETHUSDT"}', '{"symbols": ["ETHUSDT", 3]}', '{"symbols": [""]}'):
        _write(tmp_path, bad)
        assert universe_file_symbols(path) == []  # the collector goes on with its ranking alone


def test_an_oversized_nested_or_odd_file_gives_none_and_never_raises(tmp_path: Path) -> None:
    path = tmp_path / "run" / "universe-symbols.json"
    for bad in (
        "[" * 100_000,  # RecursionError in the JSON parser: at start it would restart the collector forever
        json.dumps({"symbols": [f"S{i}" for i in range(1_001)]}),
        json.dumps({"symbols": ["A" * 41]}),
        json.dumps({"symbols": ["BTC/USDT"]}),
        " " * 1_000_001,
    ):
        _write(tmp_path, bad)
        assert universe_file_symbols(path) == []


def test_quotes_cover_the_top_n_and_the_file_while_metrics_keep_their_own_top(tmp_path: Path) -> None:
    _write(tmp_path, {"symbols": ["S1USDT", "OLDUSDT"]})
    settings = Settings(data_root=tmp_path, binance_top_n=5, binance_metrics_top_n=2)
    quotes, metrics = asyncio.run(binance_universe(_fetcher(RANKED), settings))
    assert quotes == {"S0USDT", "S1USDT", "S2USDT", "S3USDT", "S4USDT", "OLDUSDT"}
    assert metrics == ["S0USDT", "S1USDT"]  # by rank, never the file's names


def test_without_a_file_the_list_is_the_ranking_as_before(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path, binance_top_n=3)
    quotes, metrics = asyncio.run(binance_universe(_fetcher(RANKED), settings))
    assert quotes == {"S0USDT", "S1USDT", "S2USDT"} and metrics == ["S0USDT", "S1USDT", "S2USDT"]
    assert Settings(data_root=tmp_path).binance_metrics_top_n == 50


def test_a_refresh_replaces_both_lists_in_place_and_an_empty_ranking_changes_nothing() -> None:
    quotes, metrics = {"A", "B"}, ["A", "B"]
    held_quotes, held_metrics = quotes, metrics
    assert apply_binance_universe(quotes, metrics, {"B", "C"}, ["C", "B"]) is True
    assert held_quotes == {"B", "C"} and held_metrics == ["C", "B"]  # the jobs hold these very objects
    assert apply_binance_universe(quotes, metrics, {"B", "C"}, ["C", "B"]) is False  # nothing changed
    assert apply_binance_universe(quotes, metrics, {"X"}, []) is False  # the ranking call gave nothing: keep
    assert held_quotes == {"B", "C"} and held_metrics == ["C", "B"]


def _records(root: Path, source: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in sorted((root / "raw" / source).rglob("*.jsonl")):
        out.extend(json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()[1:])
    return out


def test_the_collector_keeps_the_quotes_of_a_file_symbol_outside_its_ranking(tmp_path: Path) -> None:
    _write(tmp_path, {"symbols": ["FILEUSDT"]})

    def exchange(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/api/v3/time"):
            return httpx.Response(200, json={"serverTime": time.time_ns() // 1_000_000})
        if path.endswith("/fapi/v1/ticker/24hr"):
            return httpx.Response(200, json=[{"symbol": "BTCUSDT", "quoteVolume": "9"}])
        if path.endswith("/fapi/v1/ticker/bookTicker"):
            rows = [
                {"symbol": s, "bidPrice": "1", "askPrice": "2", "time": 3} for s in ("BTCUSDT", "FILEUSDT", "ZUSDT")
            ]
            return httpx.Response(200, json=rows)
        if path.endswith("exchangeInfo"):
            return httpx.Response(200, json={"rateLimits": []})
        return httpx.Response(200, json=[])

    settings = Settings(data_root=tmp_path, binance_top_n=5, upbit_top_n=5)
    health = Health("rest", tmp_path / "run" / "rest.heartbeat.json")

    async def go() -> None:
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(2.5, stop.set)
        await rest_main(settings, stop, health, transport=httpx.MockTransport(exchange))

    asyncio.run(go())
    assert _records(tmp_path, "collector.universe")[0]["payload"]["binance_um"] == ["BTCUSDT", "FILEUSDT"]
    book = _records(tmp_path, "binance.um.book_ticker_1s")[0]["payload"]
    assert [row["symbol"] for row in book] == ["BTCUSDT", "FILEUSDT"]
