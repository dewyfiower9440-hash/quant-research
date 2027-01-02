"""tools/research_vintage.py (task `vintage`, ADR-097): hand-made lake files under a temporary folder only."""

from __future__ import annotations

import contextlib
import io
import json
import runpy
import types
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from quant_research.bulk.external import SETTLED_AFTER_NS
from quant_research.data.lake import bulk_files
from quant_research.data.vintage import RECORD_NAME, read_record

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "research_vintage.py"))
MAIN = TOOL["main"]
assert isinstance(MAIN, types.FunctionType)

DS = "defillama.stablecoins_1d"
COINBASE = "coinbase.candles_1m"
BYBIT = "bybit.trading_flow_1m"
BULK = "binance.um.bulk.klines_1m"
EARLY = "20261204T101501652831800"
REVISED = "20261231T091503391423251"
LATER = "20270105T062001000000000"
DAY_NS = 86_400 * 10**9


def _ns(year: int, month: int, day: int = 1) -> int:
    return int(datetime(year, month, day, tzinfo=UTC).timestamp()) * 10**9


def put(root: Path, dataset: str, symbol: str, month: str, version: str, body: bytes = b"x") -> Path:
    path = root / "lake" / dataset / month / f"{symbol}-{month}-{version}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def log(root: Path, fetched: dict[str, int]) -> None:
    (root / "run").mkdir(parents=True, exist_ok=True)
    (root / "run" / "external-fetched.json").write_text(json.dumps(fetched), encoding="utf-8")


def _run(argv: list[str], monkeypatch: pytest.MonkeyPatch) -> tuple[int, dict[str, Any]]:
    monkeypatch.setattr("sys.argv", ["research_vintage.py", *argv])
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cast(int, MAIN())
    return code, cast(dict[str, Any], json.loads(out.getvalue()))


def test_a_dry_run_counts_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put(tmp_path, DS, "ALL", "2025-03", EARLY)
    put(tmp_path, DS, "ALL", "2026-12", REVISED)
    put(tmp_path, BULK, "BTCUSDT", "2025-03", "20210614T061238000Z")
    log(tmp_path, {f"{DS}|ALL|all": _ns(2026, 12, 31)})
    code, out = _run(["--root", str(tmp_path)], monkeypatch)
    assert code == 0 and out["written"] is False
    assert (out["pinned_before"], out["added"], out["waiting"]) == (0, 1, 1)
    assert out["added_by_dataset"] == {DS: 1} and out["waiting_by_dataset"] == {DS: 1}
    assert not (tmp_path / "run" / RECORD_NAME).exists()


def test_a_whole_history_month_is_pinned_a_week_after_it_ended_and_not_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review's second case: December fetched on its last day lacks that day. It is pinned only by a
    whole-history fetch that began a week after the month ended, at the version that fetch left as the newest."""
    partial = put(tmp_path, DS, "ALL", "2026-12", REVISED, b"without the 31st")
    log(tmp_path, {f"{DS}|ALL|all": _ns(2027, 1, 2)})
    code, out = _run(["--root", str(tmp_path), "--write"], monkeypatch)
    assert (code, out["added"], out["waiting"], out["written"]) == (0, 0, 1, False)
    assert bulk_files(tmp_path, DS, ["ALL"], ["2026-12"]) == [partial]  # not pinned: the newest, still moving
    whole = put(tmp_path, DS, "ALL", "2026-12", LATER, b"the whole month")
    log(tmp_path, {f"{DS}|ALL|all": _ns(2027, 1, 1) + SETTLED_AFTER_NS - 1})
    assert _run(["--root", str(tmp_path), "--write"], monkeypatch)[1]["added"] == 0
    log(tmp_path, {f"{DS}|ALL|all": _ns(2027, 1, 1) + SETTLED_AFTER_NS})
    code, out = _run(["--root", str(tmp_path), "--write"], monkeypatch)
    assert (code, out["added"], out["waiting"], out["written"]) == (0, 1, 0, True)
    (entry,) = read_record(tmp_path)
    assert entry.version == LATER and entry.size == len(b"the whole month")
    put(tmp_path, DS, "ALL", "2026-12", "20270301T000000000000000", b"revised in March")
    code, out = _run(["--root", str(tmp_path), "--write"], monkeypatch)
    assert (code, out["pinned_before"], out["added"], out["written"]) == (0, 1, 0, False)
    assert bulk_files(tmp_path, DS, ["ALL"], ["2026-12"]) == [whole]


def test_a_monthly_source_is_pinned_by_its_own_whole_month_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review's third case: a month fetched with a cut window, or a Bybit month with days still missing, has
    no whole-month record in the fetch log and is not pinned, however old it is."""
    put(tmp_path, COINBASE, "BTC-USD", "2025-03", EARLY)
    put(tmp_path, BYBIT, "BTCUSDT", "2025-03", EARLY)
    log(tmp_path, {f"{COINBASE}|BTC-USD|all": _ns(2027, 1, 1), f"{BYBIT}|BTCUSDT|2025-03": _ns(2026, 1)})
    assert _run(["--root", str(tmp_path), "--write"], monkeypatch)[1]["added"] == 0
    whole = _ns(2025, 4) + DAY_NS
    log(tmp_path, {f"{COINBASE}|BTC-USD|2025-03": whole, f"{BYBIT}|BTCUSDT|2025-03/days": whole})
    code, out = _run(["--root", str(tmp_path), "--write"], monkeypatch)
    assert code == 0 and out["added_by_dataset"] == {BYBIT: 1, COINBASE: 1}


def test_a_changed_pinned_file_is_exit_3_and_nothing_is_added(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = put(tmp_path, DS, "ALL", "2025-03", EARLY, b"abc")
    log(tmp_path, {f"{DS}|ALL|all": _ns(2026, 12, 31)})
    assert _run(["--root", str(tmp_path), "--write"], monkeypatch)[0] == 0
    before = (tmp_path / "run" / RECORD_NAME).read_bytes()
    put(tmp_path, DS, "ALL", "2025-04", EARLY)
    path.write_bytes(b"abd")
    code, out = _run(["--root", str(tmp_path), "--write"], monkeypatch)
    assert code == 3 and out["written"] is False and out["added"] == 0 and out["problem_count"] == 1
    assert "another sha256" in out["problems"][0]
    assert (tmp_path / "run" / RECORD_NAME).read_bytes() == before
    (tmp_path / "run" / RECORD_NAME).write_text("{", encoding="utf-8")
    code, out = _run(["--root", str(tmp_path)], monkeypatch)
    assert code == 3 and "VintageError" in out["problems"][0]


def test_the_tool_needs_a_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["research_vintage.py"])
    with pytest.raises(SystemExit) as stop, contextlib.redirect_stderr(io.StringIO()):
        MAIN()
    assert stop.value.code == 2
