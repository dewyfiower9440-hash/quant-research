"""datafill (2026-12-27): dead bars at 1h / 4h / 1d, counted straight from the lake's 1m futures klines.

    uv run python tools/count_dead_bars.py --root /home/csh/dev/qr-data            # the plan only, nothing read
    uv run python tools/count_dead_bars.py --root /home/csh/dev/qr-data --write    # read, record, summarise
    uv run python tools/count_dead_bars.py --root /home/csh/dev/qr-data --rule v3  # the members of rule v3

A dead bar (ADR-087) is a bar that has 1m rows and a quote volume of zero. The 1d panels showed how many there are;
this counts them at the shorter timeframes without building 1h shards (`data.value_audit.dead_bar_counts`: no
decision delay, no as-of edges, so an approximation of the panel's count). Only the universe v2 member months of
w1 / w2 are read, one file at a time, under `run/research.lock`; no pnl, no trial.

`--rule v3` reads the member months of universe v3 instead and keeps its own state, `run/dead-bars-v3/rows.jsonl`:
the v2 rows are never mixed with another rule's.

State: `run/dead-bars/rows.jsonl`, one row per (symbol, month), appended as it goes; a second call reads only the
keys the state lacks (`--limit N` stops after N new keys). The summary is printed by a `--write` call once every
key of the plan has a row (then nothing is read). A dead bar is a `tail` when the symbol has no traded bar after it
in the months read of THAT window, else a `live_gap` (a symbol that trades on after its membership ended still
shows a tail: those months are not read). A state line cut off by a crash is dropped and its key read again. Count
AFTER any download: a row is not re-read.
Exit 0 done or more to do, 2 the research lock is held, 3 refused.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import polars as pl

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.catalog.store import Catalog
from quant_research.catalog.universe_load import PIT_RULE_V2, PIT_RULE_V3
from quant_research.data.lake import bulk_files
from quant_research.data.missing_months import Span, member_months
from quant_research.data.value_audit import DAY_NS, MINUTE_NS, dead_bar_counts
from quant_research.errors import AppError

KLINES = "binance.um.bulk.klines_1m"
OUT_DIR = "dead-bars"
STATE = "rows.jsonl"
RULES = {"v2": PIT_RULE_V2, "v3": PIT_RULE_V3}  # `--rule`: the universe membership the tool reads
WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}  # as tools/run_campaign.py
TIMEFRAMES = {"1h": 60 * MINUTE_NS, "4h": 240 * MINUTE_NS, "1d": DAY_NS}
Key = tuple[str, str]  # (symbol, month)
Row = dict[str, object]


def _ns(year: int, month: int) -> int:
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9


def windows_ns() -> dict[str, tuple[int, int]]:
    return {name: (_ns(*first), _ns(*end)) for name, (first, end) in WINDOWS.items()}


def out_dir_of(rule: str) -> str:
    """The folder under `run/` a rule's records go to: v2 keeps the old one, another rule gets its own (`-v3`), so
    the records of two rules are never mixed."""
    return OUT_DIR if rule == PIT_RULE_V2 else f"{OUT_DIR}-{rule.rsplit('.', 1)[-1]}"


def membership(conn: sqlite3.Connection, rule: str = PIT_RULE_V2) -> dict[str, list[Span]]:
    rows = conn.execute(
        "select i.venue_symbol, m.from_ns, m.to_ns from universe_membership m join instrument i using (instrument_id) "
        "where m.rule_version = ? order by 1, 2",
        (rule,),
    ).fetchall()
    out: dict[str, list[Span]] = {}
    for symbol, lo, hi in rows:
        out.setdefault(str(symbol), []).append((int(lo), None if hi is None else int(hi)))
    return out


def plan(spans: Mapping[str, Sequence[Span]]) -> list[Key]:
    """Every key the count names: the member months inside the two windows, from the membership rows alone."""
    windows = list(windows_ns().values())
    return [(symbol, month) for symbol in sorted(spans) for month in member_months(spans[symbol], windows)]


def window_of(month: str) -> str:
    start = _ns(int(month[:4]), int(month[5:7]))
    for name, (lo, hi) in windows_ns().items():
        if lo <= start < hi:
            return name
    raise ValueError(f"month {month} is in no research window")


def count_one(root: Path, symbol: str, month: str, spans: Sequence[Span]) -> Row:
    window_of(month)  # a month outside the windows is refused before any file is opened
    files = bulk_files(root, KLINES, [symbol], [month])
    row: Row = {"symbol": symbol, "month": month, "file": files[-1].name if files else None}
    if not files:
        return row
    frame = pl.read_parquet(files[-1], columns=["event_ns", "quote_volume"])
    for name, tf in TIMEFRAMES.items():
        got = dead_bar_counts(frame, spans, tf)
        row[name] = {
            "member_bars": got.member_bars,
            "dead": list(got.dead_starts),
            "unknown": got.unknown_bars,
            "last_live": got.last_live_ns,
        }
    return row


def whole_lines(data: bytes) -> list[str]:
    """The lines that end with a newline: a last line cut off by a crash is not a row, its key is read again. Cut
    in bytes before decoding, so a line that ends inside a multi-byte character is dropped like any other."""
    return data[: data.rfind(b"\n") + 1].decode("utf-8").splitlines()


def drop_cut_line(path: Path) -> None:
    """Cut a state file back to its last whole line before rows are appended to it."""
    if not path.is_file():
        return
    data = path.read_bytes()
    keep = data.rfind(b"\n") + 1
    if keep != len(data):
        with path.open("r+b") as handle:
            handle.truncate(keep)


def read_state(path: Path) -> dict[Key, Row]:
    out: dict[Key, Row] = {}
    if path.is_file():
        for line in whole_lines(path.read_bytes()):
            if line.strip():
                row = cast("Row", json.loads(line))
                out[(str(row["symbol"]), str(row["month"]))] = row
    return out


def summary(rows: Mapping[Key, Row]) -> list[dict[str, object]]:
    """Per (window, timeframe): member bars, dead bars split into live gaps and tails, the symbol-days and symbols
    with a dead bar, bars without a volume value, member months without a file."""
    out: list[dict[str, object]] = []
    for name in TIMEFRAMES:
        last_live: dict[tuple[str, str], int] = {}  # per (symbol, window): the other window never makes a tail live
        for (symbol, month), row in rows.items():
            cell = cast("dict[str, object] | None", row.get(name))
            if cell is not None and cell["last_live"] is not None:
                at = (symbol, window_of(month))
                last_live[at] = max(last_live.get(at, -1), int(cast("int", cell["last_live"])))
        for window in WINDOWS:
            member = dead = gaps = unknown = no_file = 0
            days: set[tuple[str, int]] = set()
            symbols: set[str] = set()
            gap_symbols: set[str] = set()
            for (symbol, month), row in rows.items():
                if window_of(month) != window:
                    continue
                cell = cast("dict[str, object] | None", row.get(name))
                if cell is None:
                    no_file += 1
                    continue
                member += int(cast("int", cell["member_bars"]))
                unknown += int(cast("int", cell["unknown"]))
                for start in cast("list[int]", cell["dead"]):
                    dead += 1
                    days.add((symbol, start // DAY_NS))
                    symbols.add(symbol)
                    if start < last_live.get((symbol, window), -1):
                        gaps += 1
                        gap_symbols.add(symbol)
            out.append(
                {
                    "window": window,
                    "timeframe": name,
                    "member_bars": member,
                    "dead_bars": dead,
                    "live_gap_bars": gaps,
                    "tail_bars": dead - gaps,
                    "dead_symbol_days": len(days),
                    "dead_symbols": len(symbols),
                    "live_gap_symbols": sorted(gap_symbols),
                    "unknown_bars": unknown,
                    "member_months_without_file": no_file,
                }
            )
    return out


def run(root: Path, *, write: bool, limit: int | None, rule: str = PIT_RULE_V2) -> dict[str, object]:
    from quant_research.capture.lock import InstanceLock

    if limit is not None and limit < 1:
        raise ValueError(f"--limit must be at least 1, got {limit}")

    catalog = Catalog(sqlite3.connect(f"file:{(root / 'meta' / 'catalog.db').as_posix()}?mode=ro", uri=True))
    try:
        research = catalog.research_windows(KLINES)
        for lo, hi in windows_ns().values():
            if not any(a <= lo and hi <= b for a, b in research):
                raise ValueError(f"window [{lo}, {hi}) is not inside a research window of {KLINES}")
        spans = membership(catalog.conn, rule)
    finally:
        catalog.close()
    if not spans:
        raise ValueError(f"the catalog has no rows of {rule}")
    keys = plan(spans)
    state_path = root / "run" / out_dir_of(rule) / STATE
    done = read_state(state_path)
    todo = [key for key in keys if key not in done]
    result: dict[str, object] = {"universe": rule, "keys": len(keys), "done": len(keys) - len(todo)}
    if not write:
        result["to_read"] = len(todo)
        return result
    if todo:
        with InstanceLock(root / "run" / "research.lock"):
            state_path.parent.mkdir(parents=True, exist_ok=True)
            drop_cut_line(state_path)
            with state_path.open("a", encoding="utf-8") as handle:
                for symbol, month in todo[:limit]:
                    row = count_one(root, symbol, month, spans[symbol])
                    handle.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
                    handle.flush()
                    done[(symbol, month)] = row
    missing = [key for key in keys if key not in done]
    result["done"] = len(keys) - len(missing)
    result["complete"] = not missing
    if not missing:  # decided from the plan's keys, never from a row count
        result["summary"] = summary({key: done[key] for key in keys})
    return result


def main(argv: Sequence[str] | None = None) -> int:
    from quant_research.capture.lock import AlreadyRunningError

    parser = argparse.ArgumentParser(description="dead bars at 1h / 4h / 1d from the lake's 1m klines")
    parser.add_argument("--root", type=Path, required=True, help="the data root (qr-data)")
    parser.add_argument("--write", action="store_true", help="read the files and record rows (default: plan only)")
    parser.add_argument("--limit", type=int, default=None, help="stop after this many new keys")
    parser.add_argument("--rule", choices=sorted(RULES), default="v2", help="the universe rule (default v2)")
    args = parser.parse_args(argv)
    root = cast("Path", args.root)
    if not (root / "meta" / "catalog.db").is_file():
        print(json.dumps({"refused": f"no catalog at {root / 'meta' / 'catalog.db'}"}))
        return 3
    try:
        result = run(
            root, write=bool(args.write), limit=cast("int | None", args.limit), rule=RULES[cast("str", args.rule)]
        )
    except AlreadyRunningError as e:
        print(json.dumps({"refused": f"another research process holds run/research.lock: {e}"}))
        return 2
    except (ValueError, AppError, OSError, sqlite3.Error, pl.exceptions.PolarsError) as e:
        print(json.dumps({"refused": f"{type(e).__name__}: {e}"}))
        return 3
    print(json.dumps(result, indent=1, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    limit_polars_threads(2, program=__file__)
    sys.exit(main())
