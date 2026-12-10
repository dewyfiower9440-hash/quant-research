"""c3prep H3-a (audit §5a-1 ~ 3): find missing funding settlements in the bulk lake (`binance.um.bulk.funding`).

    uv run python tools/funding_scan.py [--write] [--symbols A B ...] [--min-free-mb 5000]

The bulk funding is downloaded without a QA grid (`grid_ns=None`: its interval is per symbol and changes), and
gapscan only scans the live 1 Hz raw sources, so a settlement time missing from a monthly file was never found
(2026-06-24 04:00 UTC: 108 of 113 symbols on the 4h interval). This scan reads the newest file of every
(symbol, month), joins each symbol's months (a hole across a month edge is found too) and applies
`bulk.extras.missing_settlements`. It complements gapscan: gapscan finds receive silences of live streams, this
finds expected bulk events that are not in the lake; they share only the catalog `gap` table.
Default: a dry run that prints a summary (gaps per day, symbols, interval-change boundaries) and writes nothing.
`--write` records each gap in the catalog (source `binance.um.bulk.funding`, cause `unknown`, detail
"<SYMBOL> missing funding settlement (<count>)"); the gap table's identity index keeps a re-run idempotent.
Exit codes: 0 done, 3 less free memory than --min-free-mb before the lake is read, 1 error."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DATASET = "binance.um.bulk.funding"
DETAIL = "{symbol} missing funding settlement ({count})"


def newest_files(data_root: Path, symbols: Sequence[str] | None = None) -> dict[str, list[Path]]:
    """symbol -> the newest version of each of its month files, oldest month first (the lake's own rule:
    `<symbol>-<YYYY-MM>-<version>.parquet`, the reader takes the newest version)."""
    latest: dict[tuple[str, str], Path] = {}
    for f in sorted((data_root / "lake" / DATASET).glob("*/*.parquet")):
        head, _, version = f.stem.rpartition("-")  # head = <symbol>-<YYYY-MM>
        month = f.parent.name
        if not head.endswith(f"-{month}"):
            raise ValueError(f"unexpected funding file name {f.name} in {month}")
        symbol = head.removesuffix(f"-{month}")
        key = (symbol, month)
        if symbols is not None and symbol not in symbols:
            continue
        if key not in latest or version > latest[key].stem.rpartition("-")[2]:
            latest[key] = f
    out: dict[str, list[Path]] = {}
    for (symbol, _month), f in sorted(latest.items()):
        out.setdefault(symbol, []).append(f)
    return out


def month_of(t: int) -> str:
    return datetime.fromtimestamp(t / 1e9, UTC).strftime("%Y-%m")


def months_between(a: int, b: int) -> list[str]:
    """The calendar months strictly between the months of a and b."""
    y, m = (int(x) for x in month_of(a).split("-"))
    end = month_of(b)
    out: list[str] = []
    while True:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        if f"{y:04d}-{m:02d}" >= end:
            return out
        out.append(f"{y:04d}-{m:02d}")


def scan(data_root: Path, symbols: Sequence[str] | None = None) -> dict[str, Any]:
    """Every missing settlement and every interval-change boundary in the lake (one symbol in memory at a time).
    A span across months the symbol has no file for is `uncovered` (the download takes a symbol's universe months
    only), not a gap: only holes inside the months that were downloaded are missing settlements."""
    import polars as pl

    from quant_research.bulk.extras import interval_boundaries, missing_settlements

    gaps: list[tuple[str, int, int, int]] = []
    uncovered: list[tuple[str, int, int, list[str]]] = []
    boundaries: list[tuple[str, int]] = []
    rows = 0
    files = newest_files(data_root, symbols)
    for symbol, paths in files.items():
        have = {p.parent.name for p in paths}
        frame = (
            pl.concat(
                [pl.read_parquet(p, columns=["event_ns", "funding_interval_hours"]) for p in paths],
                how="diagonal_relaxed",
            )
            .unique(subset="event_ns", keep="last")
            .sort("event_ns")
        )
        times = [int(t) for t in frame["event_ns"].to_list()]
        hours = [int(h) for h in frame["funding_interval_hours"].to_list()]
        rows += len(times)
        for a, b, n in missing_settlements(times, hours):
            absent = [m for m in months_between(a, b) if m not in have]
            if absent:
                uncovered.append((symbol, a, b, absent))
            else:
                gaps.append((symbol, a, b, n))
        boundaries += [(symbol, t) for t in interval_boundaries(times, hours)]
    return {"symbols": len(files), "rows": rows, "gaps": gaps, "uncovered": uncovered, "boundaries": boundaries}


def record_gaps(catalog: Any, gaps: list[tuple[str, int, int, int]], now_ns: int) -> int:
    """Write the gaps to the catalog `gap` table (insert or ignore: the identity index keeps a re-run idempotent);
    returns how many were new."""
    before = int(catalog.conn.execute("select count(*) from gap where source = ?", (DATASET,)).fetchone()[0])
    with catalog.transaction():
        for symbol, lo, hi, count in gaps:
            catalog.conn.execute(
                "insert or ignore into gap(source, start_ns, end_ns, cause, detail, recorded_ns) values (?,?,?,?,?,?)",
                (DATASET, lo, hi, "unknown", DETAIL.format(symbol=symbol, count=count), now_ns),
            )
    after = int(catalog.conn.execute("select count(*) from gap where source = ?", (DATASET,)).fetchone()[0])
    return after - before


def day(t: int) -> str:
    return datetime.fromtimestamp(t / 1e9, UTC).strftime("%Y-%m-%d")


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--write", action="store_true", help="record the gaps in the catalog (default: dry run)")
    ap.add_argument("--symbols", nargs="*", default=None)
    ap.add_argument("--min-free-mb", type=float, default=5000.0, help="refuse to read the lake below this")
    a = ap.parse_args(argv)
    from quant_research.adapters.jobhost import memory_sample
    from quant_research.config import load_settings

    free = memory_sample()["available_ram"] / 2**20
    if free < a.min_free_mb:
        print(json.dumps({"refused": f"free memory {free:.0f} MB < {a.min_free_mb:.0f} MB"}))
        return 3
    root = load_settings().data_root
    found = scan(root, a.symbols)
    missing = sum(n for *_x, n in found["gaps"])
    by_day = Counter(day(lo + 1) for _s, lo, _hi, _n in found["gaps"])
    summary: dict[str, object] = {
        "symbols": found["symbols"],
        "rows": found["rows"],
        "gaps": len(found["gaps"]),
        "missing_settlements": missing,
        "gap_days_top": by_day.most_common(10),
        "uncovered_spans": len(found["uncovered"]),  # months outside the download's scope: not recorded
        "boundaries": len(found["boundaries"]),
        "free_mb": round(free),
    }
    if a.write:
        from quant_research.catalog.store import Catalog

        catalog = Catalog.open(root / "meta" / "catalog.db")
        try:
            summary["recorded"] = record_gaps(catalog, found["gaps"], time.time_ns())
        finally:
            catalog.close()
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
