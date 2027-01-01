"""dataval (2026-12-27): the read-only value audit of the research-window data.

    uv run python tools/audit_values.py --root /home/csh/dev/qr-data            # dry run: the keys it would read
    uv run python tools/audit_values.py --root /home/csh/dev/qr-data --run      # read, one state row per key
    uv run python tools/audit_values.py --root /home/csh/dev/qr-data --report   # the totals (all keys needed)
    uv run python tools/audit_values.py --root /home/csh/dev/qr-data --rule v3  # the members of rule v3

Reads, for every (symbol, month) in which the symbol is a member of `binance.um.pit_top100.v2` and the month lies in
a research window (w1 2020-01..2022-12, w2 2024-12..2026-06), the newest lake file of the futures, mark, index and
premium 1m klines, the spot 1m klines, the 5m metrics (w2 only); per (symbol, window) the funding files; and the two
1d research panels. Counts only (`data/value_audit.py`): no statistic about what returns or funding predict, no
trial, nothing changed in the lake. The catalog is opened read-only, every month is checked against the research
windows before a file is opened (a month outside is refused, never trimmed), the panels are read under
`run/research.lock`. Writes only `<root>/run/value-audit/rows.jsonl` (appended; a key already there is not read
again) and, with `--report`, prints the totals. `--rule v3` audits the member months of
`binance.um.pit_top100.v3` instead (its panels are the shards cached under that rule) and keeps its own state,
`<root>/run/value-audit-v3/rows.jsonl`: the v2 rows are never mixed with another rule's.
Exit 0 done, 2 the research lock is held, 3 refused / incomplete."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import polars as pl

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.backtest.panel import Panel, PanelConfig, bulk_source
from quant_research.backtest.panel_store import DEFAULT_DATASETS, PanelStore, ShardMeta, Window, window_symbols
from quant_research.catalog.epochs import EPOCH2_WINDOWS
from quant_research.catalog.universe_load import PIT_RULE_V3
from quant_research.data import value_audit as va
from quant_research.data.access import PointInTime
from quant_research.data.lake import bulk_files
from quant_research.errors import AppError

KLINES = "binance.um.bulk.klines_1m"
MARK = "binance.um.bulk.mark_klines_1m"
INDEX = "binance.um.bulk.index_klines_1m"
PREMIUM = "binance.um.bulk.premium_klines_1m"
SPOT = "binance.spot.bulk.klines_1m"
METRICS = "binance.um.bulk.metrics_5m"
FUNDING = "binance.um.bulk.funding"
BARS = (KLINES, MARK, INDEX, PREMIUM, SPOT, METRICS)
RULE = "binance.um.pit_top100.v2"
RULES = {"v2": RULE, "v3": PIT_RULE_V3}  # `--rule`: the universe membership the tool reads
WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}  # as tools/run_campaign.py
METRICS_WINDOWS = ("w2",)  # w1 has no metrics (a known limit, `brain/sources.py`)
OUT_DIR = "value-audit"
STATE = "rows.jsonl"
Spans = Mapping[str, Sequence[va.Span]]
Key = tuple[str, str, str]  # ("bars", symbol, month) | ("funding", symbol, window) | ("panel", window, "")


def _ns(year: int, month: int) -> int:
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9


def window_ns(name: str) -> tuple[int, int]:
    (y0, m0), (y1, m1) = WINDOWS[name]
    return _ns(y0, m0), _ns(y1, m1)


def month_ns(month: str) -> tuple[int, int]:
    year, mon = int(month[:4]), int(month[5:7])
    return _ns(year, mon), _ns(year + (mon == 12), mon % 12 + 1)


def months_of(name: str) -> list[str]:
    first, end = window_ns(name)
    out: list[str] = []
    t = first
    while t < end:
        out.append(datetime.fromtimestamp(t // 10**9, tz=UTC).strftime("%Y-%m"))
        t = month_ns(out[-1])[1]
    return out


def month_problem(month: str, research: Sequence[tuple[int, int]]) -> str | None:
    """Why a month's files may not be opened: the whole month must lie inside one research period."""
    first, end = month_ns(month)
    if any(lo <= first and end <= hi for lo, hi in research):
        return None
    return f"month {month} reaches outside the research periods"


def member(spans: Sequence[va.Span], first_ns: int, end_ns: int) -> bool:
    return any(lo < end_ns and (hi is None or hi > first_ns) for lo, hi in spans)


def plan(spans: Spans) -> list[Key]:
    """Every key the audit names: the registered design, from the membership rows alone."""
    keys: list[Key] = []
    for window in WINDOWS:
        first, end = window_ns(window)
        for symbol in sorted(spans):
            if member(spans[symbol], first, end):
                keys.append(("funding", symbol, window))
            keys += [("bars", symbol, m) for m in months_of(window) if member(spans[symbol], *month_ns(m))]
        keys.append(("panel", window, ""))
    return keys


def window_of(month: str) -> str:
    for name in WINDOWS:
        if month in months_of(name):
            return name
    raise ValueError(f"month {month} is in no research window")


def read_one(root: Path, dataset: str, symbol: str, months: Iterable[str]) -> pl.DataFrame | None:
    """The newest file of each month (the research path's own rule, `data.lake.bulk_files`), or None without one."""
    files = bulk_files(root, dataset, [bulk_source(symbol, dataset)[0]], months)
    if not files:
        return None
    return pl.concat([pl.read_parquet(f) for f in files], how="diagonal_relaxed")


def audit_bars(root: Path, symbol: str, month: str, spans: Sequence[va.Span]) -> dict[str, object]:
    first, end = month_ns(month)
    frames: dict[str, pl.DataFrame] = {}
    out: dict[str, object] = {}
    wanted = [d for d in BARS if d != METRICS or window_of(month) in METRICS_WINDOWS]
    for dataset in wanted:
        frame = read_one(root, dataset, symbol, [month])
        if frame is None:
            out[dataset] = {"missing": True}
            continue
        frames[dataset] = frame
        if dataset == METRICS:
            counts = asdict(va.kline_counts(frame, first_ns=first, end_ns=end, step_ns=5 * va.MINUTE_NS, spans=spans))
            nulls, negative = va.value_counts(frame, "sum_open_interest")
            counts |= {"oi_null": nulls, "oi_negative": negative}
        else:
            counts = asdict(
                va.kline_counts(frame, first_ns=first, end_ns=end, positive=dataset != PREMIUM, spans=spans)
            )
        if dataset != KLINES:
            del counts["days"]  # only the futures closes are compared with the panel
        out[dataset] = counts
    for name, a, b in (("mark_vs_last", MARK, KLINES), ("index_vs_mark", INDEX, MARK)):
        if a in frames and b in frames:
            both, over = va.divergence(frames[a], frames[b])
            out[name] = {"minutes": both, "over": over}
    return out


def audit_funding(
    root: Path, symbol: str, window: str, spans: Sequence[va.Span], known: Sequence[tuple[int, int]]
) -> dict[str, object]:
    frame = read_one(root, FUNDING, symbol, months_of(window))
    if frame is None:
        return {"missing": True}
    first, end = window_ns(window)
    counts = va.funding_counts(frame, spans)
    outside = int(((frame["event_ns"] < first) | (frame["event_ns"] >= end)).sum())
    recorded = [g for g in counts.wide_gaps if any(lo <= g[1] and hi >= g[0] for lo, hi in known)]
    source = bulk_source(symbol, FUNDING)[0]
    member_months = [m for m in months_of(window) if member(spans, *month_ns(m))]
    return {
        **asdict(counts),
        "missing_months": [m for m in member_months if not bulk_files(root, FUNDING, [source], [m])],
        "outside": outside,
        "gaps_in_catalog": len(recorded),
        "gaps_not_in_catalog": [list(g) for g in counts.wide_gaps if g not in recorded],
    }


def audit_panel(
    panel: Panel, missing: Sequence[str], days: Mapping[str, Mapping[int, tuple[int, float | None]]]
) -> dict[str, object]:
    compared, wrong_close, wrong_minutes = va.close_mismatches(panel.frame, days, panel.config)
    return {
        **va.panel_counts(panel.frame),
        "missing_members": sorted(missing),
        "close_compared": compared,
        "close_mismatch": wrong_close,
        "minutes_mismatch": wrong_minutes,
    }


def key_text(key: Key) -> str:
    return "|".join(key)


def read_state(path: Path) -> dict[str, dict[str, object]]:
    rows: dict[str, dict[str, object]] = {}
    if path.is_file():
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    row = json.loads(line)
                    rows[str(row["key"])] = row
    return rows


def days_of(
    rows: Mapping[str, Mapping[str, object]], months: Sequence[str]
) -> dict[str, dict[int, tuple[int, float | None]]]:
    """symbol -> day -> (minutes, last close) from the futures klines rows of the given months."""
    out: dict[str, dict[int, tuple[int, float | None]]] = {}
    for text, row in rows.items():
        kind, symbol, month = text.split("|")
        klines = row.get(KLINES)
        if kind != "bars" or month not in months or not isinstance(klines, dict):
            continue
        days = cast("list[list[float | None]]", cast("dict[str, object]", klines).get("days", []))
        for day, minutes, close in days:
            out.setdefault(symbol, {})[int(day or 0)] = (int(minutes or 0), None if close is None else float(close))
    return out


def out_dir_of(rule: str) -> str:
    """The folder under `run/` a rule's state goes to: v2 keeps the old one, another rule gets its own (`-v3`), so
    the rows of two rules are never mixed."""
    return OUT_DIR if rule == RULE else f"{OUT_DIR}-{rule.rsplit('.', 1)[-1]}"


def membership(conn: sqlite3.Connection, rule: str = RULE) -> dict[str, list[va.Span]]:
    rows = conn.execute(
        "select i.venue_symbol, m.from_ns, m.to_ns from universe_membership m join instrument i using (instrument_id) "
        "where m.rule_version = ? order by 1, 2",
        (rule,),
    ).fetchall()
    out: dict[str, list[va.Span]] = {}
    for symbol, lo, hi in rows:
        out.setdefault(str(symbol), []).append((int(lo), None if hi is None else int(hi)))
    return out


def known_gaps(conn: sqlite3.Connection) -> dict[str, list[tuple[int, int]]]:
    """symbol -> (start, end) of the funding gaps the catalog already records (`tools/funding_scan.py`)."""
    out: dict[str, list[tuple[int, int]]] = {}
    for lo, hi, detail in conn.execute("select start_ns, end_ns, detail from gap where source = ?", (FUNDING,)):
        if lo is not None and detail:
            out.setdefault(str(detail).split(" ", 1)[0], []).append((int(lo), int(hi)))
    return out


def cached_only(state: Mapping[str, tuple[bool, bool]]) -> tuple[list[str], list[str]]:
    """symbol -> (its shard is in the panel cache, it has kline files) -> (symbols to read, members without klines).
    A shard that would have to be BUILT is refused: the audit only reads. (When this was written, building opened
    the lake files of the month after the window, a holdout month: value audit F2, fixed by datafix, F-032.)"""
    build = sorted(s for s, (cached, klines) in state.items() if not cached and klines)
    if build:
        raise ValueError(
            f"{len(build)} shards are not in the panel cache (first: {build[0]}); the audit never builds one"
        )
    return sorted(s for s, (cached, _k) in state.items() if cached), sorted(
        s for s, (cached, klines) in state.items() if not cached and not klines
    )


def read_cached(
    pit: PointInTime, root: Path, store: PanelStore, window: Window, config: PanelConfig, rule: str
) -> tuple[Panel, list[str]]:
    """The window's panel from the shards ALREADY in the cache, and the members without kline files. The keys are
    computed once (`PanelStore.key`: a glob and file sizes, no lake file is opened); a shard is then read through
    its own meta file, never through `PanelStore.shard`, which would build a missing one. As
    `load_universe_panel(top_m=None)`: a shard without a member row is left out."""
    state: dict[str, tuple[bool, bool]] = {}
    paths: dict[str, Path] = {}
    for symbol in window_symbols(pit, rule, window):
        key, files = store.key(pit, root, symbol, window, config, rule=rule, datasets=DEFAULT_DATASETS)
        paths[symbol] = store.root / f"{key}.json"
        has_klines = any(path.startswith(f"lake/{KLINES}/") for path, _size in files)
        state[symbol] = (paths[symbol].exists(), has_klines)
    symbols, missing = cached_only(state)
    frames: list[pl.DataFrame] = []
    for symbol in symbols:
        raw = cast("dict[str, object]", json.loads(paths[symbol].read_text(encoding="utf-8")))
        rows, member_rows = raw.get("rows"), raw.get("member_rows")
        if not isinstance(rows, int) or not isinstance(member_rows, int) or raw.get("symbol") != symbol:
            raise ValueError(f"shard meta {paths[symbol].name} of {symbol} is not readable")
        if member_rows:
            meta = ShardMeta(str(raw["key"]), symbol, (), {}, rows, member_rows)
            frames.append(store.read(meta)[0])
    if not frames:
        raise ValueError("the panel cache holds no shard with a member row for this window")
    frame = pl.concat(frames, how="diagonal_relaxed").sort(["decision_ns", "symbol"])
    return Panel(frame, pl.DataFrame(), [], config), missing


def load_panels(root: Path, *, rule: str = RULE) -> dict[str, tuple[Panel, list[str]]]:
    """The two 1d research panels (the keys and datasets of `load_universe_panel`), under the research lock.
    Nothing is built (`read_cached`), so no lake file is opened here."""
    from quant_research.capture.lock import InstanceLock
    from quant_research.catalog.store import Catalog

    out: dict[str, tuple[Panel, list[str]]] = {}
    config = PanelConfig(va.DAY_NS)
    with InstanceLock(root / "run" / "research.lock"):
        catalog = Catalog(sqlite3.connect(f"file:{(root / 'meta' / 'catalog.db').as_posix()}?mode=ro", uri=True))
        try:
            pit = PointInTime(catalog)
            store = PanelStore(root / "cache" / "panels")
            for name in WINDOWS:
                out[name] = read_cached(pit, root, store, Window(*window_ns(name)), config, rule)
        finally:
            catalog.close()
    return out


def run(
    root: Path,
    keys: Sequence[Key],
    spans: Spans,
    gaps: Mapping[str, Sequence[tuple[int, int]]],
    limit: int | None,
    *,
    rule: str = RULE,
) -> int:
    """Audit every key not in the state file yet (at most `limit` of them); returns how many it wrote. `rule` is
    the rule `spans` were read under: it names the state folder and the shards the panels are read from."""
    out_dir = root / "run" / out_dir_of(rule)
    out_dir.mkdir(parents=True, exist_ok=True)
    state = out_dir / STATE
    rows = read_state(state)
    todo = [k for k in keys if key_text(k) not in rows]
    panels: dict[str, tuple[Panel, list[str]]] | None = None
    written = 0
    with state.open("a", encoding="utf-8") as handle:
        for key in todo if limit is None else todo[:limit]:
            kind, a, b = key
            if kind in ("bars", "funding"):
                try:
                    if kind == "bars":
                        row = audit_bars(root, a, b, spans[a])
                    else:
                        row = audit_funding(root, a, b, spans[a], gaps.get(a, ()))
                except pl.exceptions.PolarsError as e:  # a broken file, a missing column: name the key and stop
                    raise ValueError(f"{key_text(key)}: {type(e).__name__}: {e}") from e
            else:
                if any(key_text(k) not in rows for k in keys if k[0] == "bars" and k[2] in months_of(a)):
                    continue  # the panel is compared with the klines rows: they come first
                if panels is None:
                    # `LOAD_PANELS` is the v2 loader (and the tests' seam); another rule names itself
                    panels = LOAD_PANELS(root) if rule == RULE else load_panels(root, rule=rule)
                panel, missing = panels[a]
                row = audit_panel(panel, missing, days_of(rows, months_of(a)))
            row = {"key": key_text(key), **row}
            handle.write(json.dumps(row, sort_keys=True) + "\n")
            handle.flush()
            rows[key_text(key)] = row
            written += 1
    return written


LOAD_PANELS: Callable[[Path], dict[str, tuple[Panel, list[str]]]] = load_panels
COUNTS = ("rows", "duplicates", "reversed", "off_grid", "outside", "bad_price", "ohlc", "negative_volume", "jumps",
          "member_days", "low_coverage_days", "oi_null", "oi_negative")  # fmt: skip


def report(keys: Sequence[Key], rows: Mapping[str, Mapping[str, object]]) -> dict[str, object]:
    """The totals per window and dataset, and the keys behind every non-zero defect count."""
    problems = sorted(key_text(k) for k in keys if key_text(k) not in rows)
    if problems:
        return {"incomplete": len(problems), "first": problems[:5]}
    totals: dict[str, dict[str, dict[str, int]]] = {w: {} for w in WINDOWS}
    where: dict[str, list[str]] = {}
    missing: dict[str, list[str]] = {}
    funding: dict[str, dict[str, int]] = {w: {} for w in WINDOWS}
    panels: dict[str, object] = {}
    for key in keys:
        text = key_text(key)
        row = rows[text]
        kind, a, b = key
        if kind == "panel":
            panels[a] = {k: v for k, v in row.items() if k != "key"}
        elif kind == "funding":
            if row.get("missing"):
                missing.setdefault(FUNDING, []).append(text)
                continue
            months = row.get("missing_months")
            for month in cast("list[str]", months) if isinstance(months, list) else []:
                missing.setdefault(FUNDING, []).append(f"funding|{a}|{month}")
            tally = funding[b]
            for name in ("rows", "duplicates", "null_rates", "big_rates", "outside", "gaps_in_catalog", "exempt_steps"):
                tally[name] = tally.get(name, 0) + int(str(row[name]))
            fresh = row["gaps_not_in_catalog"]
            count = len(cast("list[object]", fresh)) if isinstance(fresh, list) else 0
            tally["gaps_not_in_catalog"] = tally.get("gaps_not_in_catalog", 0) + count
            for name in ("duplicates", "null_rates", "big_rates", "outside"):
                if int(str(row[name])):
                    where.setdefault(f"{FUNDING}:{name}", []).append(text)
            if count:
                where.setdefault(f"{FUNDING}:gaps_not_in_catalog", []).append(text)
        else:
            window = window_of(b)
            for dataset in (*BARS, "mark_vs_last", "index_vs_mark"):
                found = row.get(dataset)
                if not isinstance(found, dict):
                    continue
                part = cast("dict[str, object]", found)
                if part.get("missing"):
                    missing.setdefault(dataset, []).append(text)
                    continue
                tally = totals[window].setdefault(dataset, {})
                for name in (*COUNTS, "minutes", "over"):
                    if name in part:
                        tally[name] = tally.get(name, 0) + int(str(part[name]))
                        if name not in ("rows", "member_days", "minutes") and int(str(part[name])):
                            where.setdefault(f"{dataset}:{name}", []).append(text)
    return {
        "keys": len(keys),
        "totals": totals,
        "funding": funding,
        "panels": panels,
        "missing": {k: {"count": len(v), "keys": v} for k, v in sorted(missing.items())},
        "where": {k: {"count": len(v), "keys": v[:40]} for k, v in sorted(where.items())},
    }


def main(argv: Sequence[str] | None = None) -> int:
    from quant_research.capture.lock import AlreadyRunningError

    parser = argparse.ArgumentParser(description="the read-only value audit of the research-window data")
    parser.add_argument("--root", type=Path, required=True, help="the data root (qr-data)")
    parser.add_argument("--run", action="store_true", help="read the files and append the state rows")
    parser.add_argument("--report", action="store_true", help="print the totals (every key must be in the state)")
    parser.add_argument("--limit", type=int, default=None, help="with --run: at most this many keys in this call")
    parser.add_argument("--rule", choices=sorted(RULES), default="v2", help="the universe rule (default v2)")
    args = parser.parse_args(argv)
    rule = RULES[cast("str", args.rule)]
    research = [(w.from_ns, w.to_ns) for w in EPOCH2_WINDOWS if w.role == "research"]
    for window in WINDOWS:  # before anything is read
        for month in months_of(window):
            problem = month_problem(month, research)
            if problem is not None:
                print(json.dumps({"refused": problem}))
                return 3
    catalog_path = args.root / "meta" / "catalog.db"
    if not catalog_path.is_file():
        print(json.dumps({"refused": f"no catalog at {catalog_path}"}))
        return 3
    conn = sqlite3.connect(f"file:{catalog_path.as_posix()}?mode=ro", uri=True)
    try:
        spans = membership(conn, rule)
        gaps = known_gaps(conn)
    finally:
        conn.close()
    keys = plan(spans)
    if not keys or not spans:
        print(json.dumps({"refused": f"the catalog has no rows of {rule}"}))
        return 3
    state = args.root / "run" / out_dir_of(rule) / STATE
    if args.run:
        try:
            written = run(args.root, keys, spans, gaps, args.limit, rule=rule)
        except AlreadyRunningError as e:
            print(json.dumps({"refused": f"another research process holds run/research.lock: {e}"}))
            return 2
        except (ValueError, AppError, OSError) as e:
            print(json.dumps({"refused": f"{type(e).__name__}: {e}"}))
            return 3
        done = len(read_state(state))
        print(json.dumps({"written": written, "done": done, "keys": len(keys)}))
        return 0
    if args.report:
        result = report(keys, read_state(state))
        print(json.dumps(result, indent=1, sort_keys=True))
        return 3 if "incomplete" in result else 0
    kinds = {kind: sum(1 for k in keys if k[0] == kind) for kind in ("bars", "funding", "panel")}
    print(json.dumps({"keys": len(keys), "by_kind": kinds, "done": len(read_state(state))}))
    return 0


if __name__ == "__main__":
    limit_polars_threads(2, program=__file__)
    sys.exit(main())
