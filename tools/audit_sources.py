"""srcaudit (2027-01-02): the read-only value audit of the source columns the panels attach.

    uv run python tools/audit_sources.py --root /home/csh/dev/qr-data            # dry run: the keys it would read
    uv run python tools/audit_sources.py --root /home/csh/dev/qr-data --run      # read, one state row per key
    uv run python tools/audit_sources.py --root /home/csh/dev/qr-data --report   # the totals (all keys needed)

Reads, for the campaign windows (w1 2020-01..2022-12, w2 2024-12..2026-06) only, the lake files of the datasets
`backtest/panel.py` attaches as source columns (`data.source_audit.MARKET_COLUMNS` / `SYMBOL_COLUMNS`), at the
version a research reader gets (`data.lake.bulk_files`: a pinned month at its pin), and counts what
`data/source_audit.py` defines. Three kinds of key:
- `series|<dataset>|<lake symbol>|<month>`: the per-month counts of every audited column; for a close gathered from
  another venue also the stale closes and the minutes further than 5 % from the USDT contract's close;
- `revision|<dataset>|<lake symbol>|<month>`: for a month with more than one fetch-stamped version, what each
  version changed against the one before it (this alone reads versions a research reader does not get);
- `rpi|<symbol>`: the Bybit flow 30 days before and after 2025-04-16, beside the same days of Binance's flow.
Counts and ratios only: no value, no series, nothing about returns, no trial. Every month is checked against the
dataset's own research windows in the catalog before a file is opened (a month outside is refused, never trimmed);
the catalog is opened read-only and nothing in the lake is changed. Writes only
`<root>/run/source-audit/rows.jsonl` (appended). Every row names the files it read: a key is read again, and
the report is incomplete, when the lake now gives that key other files (a fetch wrote a version beside the
audit). A failure prints the key and the error's type, never its message (a message can quote a value).
Exit 0 done, 3 refused / incomplete."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import polars as pl

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.backtest.panel import bulk_source
from quant_research.catalog.store import Catalog
from quant_research.data import source_audit as sa
from quant_research.data import value_audit as va
from quant_research.data.lake import bulk_files, is_fetch_stamp
from quant_research.errors import AppError

KLINES = "binance.um.bulk.klines_1m"
FLOW = "binance.um.bulk.agg_flow_1m"
BYBIT = "bybit.trading_flow_1m"
WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}  # as tools/run_campaign.py
# the sources that ask for their whole history on every fetch: the settle rule reads their revisions
WHOLE_HISTORY = ("alternative.fng_1d", "coinmetrics.asset_1d", "deribit.dvol_1h", "deribit.funding_1h",
                 "defillama.stablecoins_1d")  # fmt: skip
OPEN_COLUMNS = (  # what the open source cards and source 5 read: (dataset, lake symbol, column)
    ("alternative.fng_1d", "MARKET", "value"),
    ("deribit.funding_1h", "BTC", "interest_8h"),
    ("coinmetrics.asset_1d", "BTC", "AdrActCnt"),
    ("defillama.stablecoins_1d", "ALL", "pegged_usd"),
)
UNUSABLE_SHARE = 0.10
RPI_DAY = (2025, 4, 16)
RPI_SPAN_NS = 30 * sa.DAY_NS
RPI_FACTOR = 2.0
PREFIXES = ("", "1000", "10000", "100000", "1000000", "1M")  # the contract prefixes `split_multiplier` knows
OUT_DIR = "source-audit"
STATE = "rows.jsonl"
_FILE = re.compile(r"^(?P<symbol>.+)-(?P<month>\d{4}-\d{2})-(?P<version>[^-]+)\.parquet$")

Key = tuple[str, ...]


class KeyFailure(Exception):
    """One key could not be audited: the key and the error's type, never its message."""

    def __init__(self, key: str, kind: str) -> None:
        super().__init__(f"{key}: {kind}")
        self.key, self.kind = key, kind


def _ns(year: int, month: int, day: int = 1) -> int:
    return int(datetime(year, month, day, tzinfo=UTC).timestamp()) * 10**9


def month_ns(month: str) -> tuple[int, int]:
    year, mon = int(month[:4]), int(month[5:7])
    return _ns(year, mon), _ns(year + (mon == 12), mon % 12 + 1)


def months_of(name: str) -> list[str]:
    (y0, m0), (y1, m1) = WINDOWS[name]
    out: list[str] = []
    year, mon = y0, m0
    while (year, mon) < (y1, m1):
        out.append(f"{year:04d}-{mon:02d}")
        year, mon = year + (mon == 12), mon % 12 + 1
    return out


def window_of(month: str) -> str:
    for name in WINDOWS:
        if month in months_of(name):
            return name
    raise ValueError(f"month {month} is in no campaign window")


ALL_MONTHS = [m for name in WINDOWS for m in months_of(name)]


def month_problem(dataset: str, month: str, research: Sequence[tuple[int, int]]) -> str | None:
    """Why a month's files may not be opened: the whole month must lie inside one research period of the dataset."""
    first, end = month_ns(month)
    if any(lo <= first and end <= hi for lo, hi in research):
        return None
    return f"{dataset}: month {month} reaches outside the dataset's research periods"


def stamp_ns(version: str) -> int:
    """The fetch time a `write_monthly` version names (YYYYMMDDTHHMMSS + nine nanosecond digits)."""
    moment = datetime.strptime(version[:15], "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
    return int(moment.timestamp()) * 10**9 + int(version[15:])


def versions_of(root: Path, dataset: str, symbol: str, month: str) -> list[tuple[str, Path]]:
    """Every (version, file) of one (symbol, month), oldest first."""
    found: list[tuple[str, Path]] = []
    for path in (root / "lake" / dataset / month).glob(f"{symbol}-{month}-*.parquet"):
        match = _FILE.match(path.name)
        if match is not None and match["symbol"] == symbol:
            found.append((match["version"], path))
    return sorted(found)


def lake_symbols_of(root: Path, dataset: str) -> list[str]:
    """The lake symbols of a per-symbol dataset with a file in a campaign-window month (names only)."""
    symbols: set[str] = set()
    for month in ALL_MONTHS:
        folder = root / "lake" / dataset / month
        if folder.is_dir():
            for path in folder.iterdir():
                match = _FILE.match(path.name)
                if match is not None and match["month"] == month:
                    symbols.add(match["symbol"])
    return sorted(symbols)


def series_of(root: Path) -> dict[tuple[str, str], list[sa.Column]]:
    """(dataset, lake symbol) -> its audited columns: the market series as listed, a per-symbol dataset for every
    lake symbol it holds in the windows."""
    out: dict[tuple[str, str], list[sa.Column]] = {}
    for column in sa.MARKET_COLUMNS:
        out.setdefault((column.dataset, column.symbol), []).append(column)
    for dataset in dict.fromkeys(c.dataset for c in sa.SYMBOL_COLUMNS):
        columns = [c for c in sa.SYMBOL_COLUMNS if c.dataset == dataset]
        for symbol in lake_symbols_of(root, dataset):
            out[(dataset, symbol)] = columns
    return out


def plan(root: Path) -> list[Key]:
    """Every key the audit names, from file names alone: each series in every window month (with a file or not),
    each of those months with more than one fetch-stamped version, and the RPI comparison per Bybit symbol."""
    series = series_of(root)
    keys: list[Key] = [("series", dataset, symbol, month) for dataset, symbol in sorted(series) for month in ALL_MONTHS]
    for dataset, symbol in sorted(series):
        for month in ALL_MONTHS:
            stamped = [v for v, _ in versions_of(root, dataset, symbol, month) if is_fetch_stamp(v)]
            if len(stamped) > 1:
                keys.append(("revision", dataset, symbol, month))
    keys += [("rpi", symbol) for (dataset, symbol) in sorted(series) if dataset == BYBIT]
    return keys


def rpi_months() -> list[str]:
    day = _ns(*RPI_DAY)
    edges = (day - RPI_SPAN_NS, day - 1, day, day + RPI_SPAN_NS - 1)
    return sorted({datetime.fromtimestamp(t // 10**9, tz=UTC).strftime("%Y-%m") for t in edges})


def files_of(root: Path, key: Key) -> list[str]:
    """The names of the source files a key reads now (nothing is opened): a row made from other files is stale."""
    if key[0] == "rpi":
        return [f.name for dataset in (BYBIT, FLOW) for f in bulk_files(root, dataset, [key[1]], rpi_months())]
    _, dataset, symbol, month = key
    if key[0] == "revision":
        return [p.name for v, p in versions_of(root, dataset, symbol, month) if is_fetch_stamp(v)]
    names = [f.name for f in bulk_files(root, dataset, [symbol], [month])]
    found = contract_of(root, dataset, symbol, month) if names and dataset in sa.CLOSE_DATASETS else None
    if found is not None:  # the close comparison reads the contract's klines too
        names += [f.name for f in bulk_files(root, KLINES, [found[0]], [month])]
    return names


def stale_keys(root: Path, keys: Sequence[Key], rows: Mapping[str, Mapping[str, object]]) -> list[str]:
    """The keys without a row, or whose row read other files than the lake gives now."""
    return [key_text(k) for k in keys if rows.get(key_text(k), {}).get("read") != files_of(root, k)]


def datasets_read(keys: Sequence[Key]) -> list[str]:
    named = {key[1] for key in keys if key[0] != "rpi"}
    return sorted(named | {KLINES, FLOW, BYBIT})


def read_pinned(root: Path, dataset: str, symbol: str, months: Sequence[str]) -> pl.DataFrame | None:
    """The version a research reader gets of each month, or None without a file."""
    files = bulk_files(root, dataset, [symbol], months)
    if not files:
        return None
    return pl.concat([pl.read_parquet(f) for f in files], how="diagonal_relaxed")


def contract_of(root: Path, dataset: str, symbol: str, month: str) -> tuple[str, float] | None:
    """(USDT contract, price multiplier) whose panel reads this lake symbol of `dataset` and that has klines in the
    month; None when no such contract has a file."""
    base = symbol.removesuffix("USD_PERP").removesuffix("-USD")
    for prefix in PREFIXES:
        contract = f"{prefix}{base}USDT"
        source, multiplier = bulk_source(contract, dataset)
        if source == symbol and bulk_files(root, KLINES, [contract], [month]):
            return contract, multiplier
    return None


def audit_series(root: Path, dataset: str, symbol: str, month: str, columns: Sequence[sa.Column]) -> dict[str, object]:
    frame = read_pinned(root, dataset, symbol, [month])
    if frame is None:
        return {"file": False}
    lo, hi = month_ns(month)
    row: dict[str, object] = {"file": True}
    for column in columns:
        if column.column not in frame.columns:
            row[column.column] = {"absent": True}
        elif not frame.schema[column.column].is_numeric():  # never cast: a failed cast quotes the value
            row[column.column] = {"not_numeric": True}
        else:
            row[column.column] = asdict(sa.series_counts(frame, column, lo, hi))
    if dataset in sa.CLOSE_DATASETS and "close" in frame.columns and frame.schema["close"].is_numeric():
        days, stale = sa.stale_close_days(frame.filter((pl.col("event_ns") >= lo) & (pl.col("event_ns") < hi)))
        row["close_days"], row["stale_close_days"] = days, stale
        found = contract_of(root, dataset, symbol, month)
        row["no_contract"] = found is None
        if found is not None:
            contract, multiplier = found
            perp = read_pinned(root, KLINES, contract, [month])
            if perp is not None:
                scaled = frame.with_columns(pl.col("close") * multiplier)
                row["both_minutes"], row["diverging_minutes"] = va.divergence(scaled, perp)
    return row


def _merge(total: dict[str, int], part: Mapping[str, int]) -> None:
    for label, n in part.items():
        total[label] = total.get(label, 0) + n


def audit_revision(
    root: Path, dataset: str, symbol: str, month: str, columns: Sequence[sa.Column]
) -> dict[str, object]:
    """Each fetch-stamped version against the one before it, summed over the pairs, per audited column."""
    stamped = [(v, p) for v, p in versions_of(root, dataset, symbol, month) if is_fetch_stamp(v)]
    row: dict[str, object] = {"versions": len(stamped)}
    frames = [pl.read_parquet(path) for _, path in stamped]
    for column in columns:
        total = {"compared": 0, "changed": 0, "added": 0, "removed": 0}
        skipped = 0  # pairs that cannot be compared: not the same as pairs without a change
        ages: dict[str, int] = {}
        sizes: dict[str, int] = {}
        for (version, _), old, new in zip(stamped[1:], frames, frames[1:], strict=False):
            if any(column.column not in f.columns or not f.schema[column.column].is_numeric() for f in (old, new)):
                skipped += 1
                continue
            counts = sa.revision_counts(old, new, column.column, stamp_ns(version))
            for name in total:
                total[name] += cast("int", getattr(counts, name))
            _merge(ages, counts.ages)
            _merge(sizes, counts.sizes)
        row[column.column] = {**total, "skipped_pairs": skipped, "ages": ages, "sizes": sizes}
    return row


def audit_rpi(root: Path, symbol: str) -> dict[str, object]:
    """The Bybit flow's level before and after the day its files gained the RPI column, beside Binance's."""
    day = _ns(*RPI_DAY)
    months = rpi_months()
    row: dict[str, object] = {}
    for name, dataset in (("bybit", BYBIT), ("binance", FLOW)):
        frame = read_pinned(root, dataset, symbol, months)
        if frame is None:
            row[name] = None
            continue
        columns = ("buy_quote", "sell_quote")
        before = sa.daily_activity(frame, columns, day - RPI_SPAN_NS, day)
        after = sa.daily_activity(frame, columns, day, day + RPI_SPAN_NS)
        row[name] = {
            "days_before": len(before[0]),
            "days_after": len(after[0]),
            "minutes_ratio": sa.level_shift(before[0], after[0]),
            "total_ratio": sa.level_shift(before[1], after[1]),
        }
    return row


def key_text(key: Key) -> str:
    return "|".join(key)


def state_lines(path: Path) -> list[str]:
    """The whole lines of the state file. A last line without its newline is a write the process died in: it is
    left out (the key is read again)."""
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    lines = text.split("\n")
    return [line for line in lines[:-1] if line.strip()]


def read_state(path: Path) -> dict[str, dict[str, object]]:
    """key -> its newest row. A whole line that is not a row is an error: nothing is guessed."""
    rows: dict[str, dict[str, object]] = {}
    for number, line in enumerate(state_lines(path), start=1):
        try:
            row = json.loads(line)
            rows[str(row["key"])] = row
        except (ValueError, KeyError, TypeError) as e:
            raise ValueError(f"state line {number} of {path.name} cannot be read") from e
    return rows


def run(root: Path, keys: Sequence[Key], limit: int | None) -> int:
    state = root / "run" / OUT_DIR / STATE
    state.parent.mkdir(parents=True, exist_ok=True)
    done = read_state(state)
    if state.is_file():  # drop a cut last line before appending after it
        whole = "".join(line + "\n" for line in state_lines(state))
        if whole != state.read_text(encoding="utf-8"):
            fresh = state.with_suffix(".tmp")
            fresh.write_text(whole, encoding="utf-8")
            os.replace(fresh, state)  # a crash here leaves the old file, never an empty one
    todo = set(stale_keys(root, keys, done))
    series = series_of(root)
    written = 0
    with state.open("a", encoding="utf-8") as handle:
        for key in keys:
            if key_text(key) not in todo:
                continue
            if limit is not None and written >= limit:
                break
            read = files_of(root, key)
            try:
                if key[0] == "series":
                    row = audit_series(root, key[1], key[2], key[3], series[(key[1], key[2])])
                elif key[0] == "revision":
                    row = audit_revision(root, key[1], key[2], key[3], series[(key[1], key[2])])
                else:
                    row = audit_rpi(root, key[1])
            except (ValueError, AppError, OSError, pl.exceptions.PolarsError) as e:
                raise KeyFailure(key_text(key), type(e).__name__) from None
            handle.write(json.dumps({"key": key_text(key), "read": read, **row}, sort_keys=True) + "\n")
            handle.flush()
            written += 1
    return written


def _counts(row: Mapping[str, object], column: str) -> dict[str, int] | None:
    value = row.get(column)
    if not isinstance(value, dict) or "rows" not in value:
        return None
    return {str(k): int(v) for k, v in cast("dict[str, int]", value).items()}


def _grid_points(window: str, step_ns: int) -> int:
    return sum((hi - lo) // step_ns for lo, hi in (month_ns(m) for m in months_of(window)))


def _ratio(a: object, b: object) -> float | None:
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or a <= 0 or b <= 0:
        return None
    return max(a, b) / min(a, b)


def report(root: Path, keys: Sequence[Key], rows: Mapping[str, Mapping[str, object]]) -> dict[str, object]:
    missing = stale_keys(root, keys, rows)
    if missing:
        return {"incomplete": len(missing), "first_missing": missing[:5]}
    series = series_of(root)
    totals: dict[str, dict[str, int]] = {}
    files: dict[str, int] = {}
    no_column: dict[str, int] = {}
    close: dict[str, dict[str, int]] = {}
    revisions: dict[str, dict[str, object]] = {}
    source_ages: dict[str, dict[str, int]] = {dataset: {} for dataset in WHOLE_HISTORY}
    rpi: dict[str, object] = {}
    for key in keys:
        row = rows[key_text(key)]
        if key[0] == "rpi":
            shift = _ratio(
                cast("dict[str, object]", row.get("bybit") or {}).get("total_ratio"),
                cast("dict[str, object]", row.get("binance") or {}).get("total_ratio"),
            )
            shown = {k: v for k, v in row.items() if k not in ("key", "read")}
            changed = None if shift is None else shift > RPI_FACTOR  # None: the two cannot be compared
            rpi[key[1]] = {**shown, "between_sources": shift, "changed": changed}
            continue
        _, dataset, symbol, month = key
        if key[0] == "series":
            group = f"{dataset}|{symbol}|{window_of(month)}"
            files[group] = files.get(group, 0) + bool(row.get("file"))
            for column in series[(dataset, symbol)]:
                counts = _counts(row, column.column)
                if counts is not None:
                    total_counts = totals.setdefault(f"{group}|{column.column}", {})
                    longest = max(total_counts.get("longest_run", 0), counts["longest_run"])
                    _merge(total_counts, counts)
                    total_counts["longest_run"] = longest  # a length, not a count: the longest month's
                elif row.get("file"):  # a file without the column, or with a column that is not a number
                    name = f"{group}|{column.column}"
                    no_column[name] = no_column.get(name, 0) + 1
            if "close_days" in row:
                names = ("close_days", "stale_close_days", "both_minutes", "diverging_minutes")
                part = {n: cast("int", row[n]) for n in names if n in row}
                part["months_without_contract"] = int(bool(row.get("no_contract")))
                _merge(close.setdefault(group, {}), part)
            continue
        for column in series[(dataset, symbol)]:
            part = cast("dict[str, object]", row.get(column.column) or {})
            total = revisions.setdefault(f"{dataset}|{column.column}", {"months": 0})
            total["months"] = cast("int", total["months"]) + 1
            for name in ("compared", "changed", "added", "removed", "skipped_pairs"):
                total[name] = cast("int", total.get(name, 0)) + cast("int", part.get(name, 0))
            for name in ("ages", "sizes"):
                _merge(cast("dict[str, int]", total.setdefault(name, {})), cast("dict[str, int]", part.get(name, {})))
            if dataset in source_ages:
                _merge(source_ages[dataset], cast("dict[str, int]", part.get("ages", {})))
    unusable: dict[str, object] = {}
    for dataset, symbol, name in OPEN_COLUMNS:
        column = next(c for c in series[(dataset, symbol)] if c.column == name)
        for window in WINDOWS:
            counts = totals.get(f"{dataset}|{symbol}|{window}|{name}", {})
            points = _grid_points(window, column.step_ns)
            files_missing = len(months_of(window)) - files.get(f"{dataset}|{symbol}|{window}", 0)
            column_missing = no_column.get(f"{dataset}|{symbol}|{window}|{name}", 0)
            absent = counts.get("missing_points", 0) + counts.get("nulls", 0) + counts.get("non_finite", 0)
            whole = files_missing == 0 and column_missing == 0  # else the months without rows are all missing
            shares = {
                "missing_share": absent / points if whole else None,
                "run_share": counts.get("run_points", 0) / points,
                "months_without_file": files_missing,
                "months_without_column": column_missing,
            }
            flagged = not whole or any(
                isinstance(v, float) and v > UNUSABLE_SHARE for v in (shares["missing_share"], shares["run_share"])
            )
            unusable[f"{dataset}|{symbol}|{name}|{window}"] = {**shares, "flag": flagged}
    return {
        "keys": len(keys),
        "months_with_file": files,
        "months_without_column": no_column,
        "series": {k: {n: v for n, v in sorted(c.items()) if v} for k, c in sorted(totals.items())},
        "close": close,
        "revisions": revisions,
        "settled_within": {d: sa.settled_within(a) for d, a in source_ages.items()},
        "settle_days": sa.settle_days(source_ages),
        "rpi": rpi,
        "open_columns": unusable,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="the read-only value audit of the panels' source columns")
    parser.add_argument("--root", type=Path, required=True, help="the data root (qr-data)")
    parser.add_argument("--run", action="store_true", help="read the files and append the state rows")
    parser.add_argument("--report", action="store_true", help="print the totals (every key must be in the state)")
    parser.add_argument("--limit", type=int, default=None, help="with --run: at most this many keys in this call")
    args = parser.parse_args(argv)
    root = cast("Path", args.root)
    catalog_path = root / "meta" / "catalog.db"
    if not catalog_path.is_file():
        print(json.dumps({"refused": f"no catalog at {catalog_path}"}))
        return 3
    keys = plan(root)
    state = root / "run" / OUT_DIR / STATE
    conn = sqlite3.connect(f"file:{catalog_path.as_posix()}?mode=ro", uri=True)
    try:
        catalog = Catalog(conn)
        for dataset in datasets_read(keys):  # before anything is read
            research = catalog.research_windows(dataset)
            for month in ALL_MONTHS:
                problem = month_problem(dataset, month, research)
                if problem is not None:
                    print(json.dumps({"refused": problem}))
                    return 3
    except (AppError, sqlite3.Error) as e:  # names of datasets and tables only
        print(json.dumps({"refused": f"{type(e).__name__}: {e}"}))
        return 3
    finally:
        conn.close()
    try:
        if args.run:
            written = run(root, keys, cast("int | None", args.limit))
            print(json.dumps({"written": written, "done": len(read_state(state)), "keys": len(keys)}))
            return 0
        if args.report:
            result = report(root, keys, read_state(state))
            print(json.dumps(result, indent=1, sort_keys=True))
            return 3 if "incomplete" in result else 0
        kinds = {kind: sum(1 for k in keys if k[0] == kind) for kind in ("series", "revision", "rpi")}
        print(json.dumps({"keys": len(keys), "by_kind": kinds, "done": len(read_state(state))}))
        return 0
    except KeyFailure as e:
        print(json.dumps({"refused": e.kind, "key": e.key, "written": len(read_state(state))}))
        return 3
    except ValueError as e:  # the state file: `read_state` names the line, never its content
        print(json.dumps({"refused": f"state: {e}"}))
        return 3
    except (AppError, OSError) as e:  # a vintage record or a folder: names only
        print(json.dumps({"refused": type(e).__name__}))
        return 3


if __name__ == "__main__":
    limit_polars_threads(2, program=__file__)
    sys.exit(main())
