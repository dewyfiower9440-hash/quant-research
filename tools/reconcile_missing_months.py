"""datafill (2026-12-27): the research-window member months without a lake file, checked against the source.

    uv run python tools/reconcile_missing_months.py --root /home/csh/dev/qr-data            # print
    uv run python tools/reconcile_missing_months.py --root /home/csh/dev/qr-data --write    # and save
    uv run python tools/reconcile_missing_months.py --root /home/csh/dev/qr-data --rule v3  # rule v3's members

For the universe v2 members and the months of w1 / w2 only, per dataset (futures, mark, index and premium 1m klines,
funding): the (symbol, month) pairs with no lake file (file NAMES only: nothing is opened), and for each symbol
with such a pair the source's own listing (data.binance.vision S3, monthly and daily prefixes; public, no retry).
Each pair is then `monthly_available` (a download that was missed), `daily_only` or `source_absent` (the source has
no archive of that month; its `absent` field says why: `after_last` = after everything the source lists for the
contract IN THAT DATASET, `before_first`, `gap_inside`, `no_listing`; `after_contract` says whether the month is also
after everything the source lists of the futures klines, the only reading that fits "the contract was gone"; it is
null when the source lists no futures klines of the contract. `contract_first` / `contract_last` give that
listing's span, and `contract_counts` splits the absent rows into `after_contract` / `contract_listed` (inside that
span) / `unknown`). `--pause` is the wait between listing requests (0.2 s). An empty listing for a contract the
lake holds files of is a `listing_contradiction`: the run finishes, prints, exits 3.

Read-only on the catalog; it downloads no archive. A listing that fails or is not a listing is refused (exit 3):
it is never counted as "the source has nothing". `--write` saves `run/missing-months/reconcile-<UTC>.json` and
never overwrites. `--rule v3` takes the members of universe v3 instead of v2 and saves under
`run/missing-months-v3/`. Exit 0 done, 3 refused.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
import time
from collections.abc import Callable, Generator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import httpx

from quant_research.bulk.s3 import listing
from quant_research.catalog.store import Catalog
from quant_research.catalog.universe_load import PIT_RULE_V2, PIT_RULE_V3
from quant_research.data.missing_months import (
    Span,
    absent_kind,
    classify,
    covered_span,
    member_months,
    source_periods,
    source_summary,
)
from quant_research.errors import AppError

OUT_DIR = "missing-months"
RULES = {"v2": PIT_RULE_V2, "v3": PIT_RULE_V3}  # `--rule`: the universe membership the tool reads
WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}  # as tools/run_campaign.py
# dataset -> (monthly prefix, daily prefix or None); `{s}` is the contract (tools/bulk_download.py, bulk_extras.py)
SOURCES: dict[str, tuple[str, str | None]] = {
    "binance.um.bulk.klines_1m": ("data/futures/um/monthly/klines/{s}/1m/", "data/futures/um/daily/klines/{s}/1m/"),
    "binance.um.bulk.mark_klines_1m": (
        "data/futures/um/monthly/markPriceKlines/{s}/1m/",
        "data/futures/um/daily/markPriceKlines/{s}/1m/",
    ),
    "binance.um.bulk.index_klines_1m": (
        "data/futures/um/monthly/indexPriceKlines/{s}/1m/",
        "data/futures/um/daily/indexPriceKlines/{s}/1m/",
    ),
    "binance.um.bulk.premium_klines_1m": (
        "data/futures/um/monthly/premiumIndexKlines/{s}/1m/",
        "data/futures/um/daily/premiumIndexKlines/{s}/1m/",
    ),
    "binance.um.bulk.funding": ("data/futures/um/monthly/fundingRate/{s}/", None),
}
CLASSES = ("monthly_available", "daily_only", "source_absent", "listing_contradiction")
ABSENT = ("after_last", "before_first", "gap_inside", "no_listing")
# of the source_absent rows: the month is after everything the source lists of the FUTURES klines (monthly and
# daily), i.e. after the contract; or it lies between the first and last month of that listing; or neither (no
# futures listing, or the month is before it starts)
CONTRACT = ("after_contract", "contract_listed", "unknown")
CONTRACT_DATASET = "binance.um.bulk.klines_1m"
Lister = Callable[[str], list[str]]  # an S3 prefix -> the keys under it


def _ns(year: int, month: int) -> int:
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9


def windows_ns() -> list[tuple[int, int]]:
    return [(_ns(*first), _ns(*end)) for first, end in WINDOWS.values()]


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


def lake_symbols(root: Path, dataset: str, month: str) -> set[str]:
    """The symbols with a file of that month, from the file names (`<symbol>-<YYYY-MM>-<version>.parquet`)."""
    folder = root / "lake" / dataset / month
    if not folder.is_dir():
        return set()
    marker = f"-{month}-"
    return {f.name.rsplit(marker, 1)[0] for f in folder.glob(f"*{marker}*.parquet")}


def window_problem(catalog: Catalog) -> str | None:
    """The tool's windows must lie inside research windows of every dataset it names."""
    for dataset in SOURCES:
        research = catalog.research_windows(dataset)
        for lo, hi in windows_ns():
            if not any(a <= lo and hi <= b for a, b in research):
                return f"window [{lo}, {hi}) is not inside a research window of {dataset}"
    return None


def run(root: Path, lister: Lister, *, pause: float = 0.2, rule: str = PIT_RULE_V2) -> dict[str, object]:
    catalog = Catalog(sqlite3.connect(f"file:{(root / 'meta' / 'catalog.db').as_posix()}?mode=ro", uri=True))
    try:
        problem = window_problem(catalog)
        if problem is not None:
            raise ValueError(problem)
        spans = membership(catalog.conn, rule)
    finally:
        catalog.close()
    if not spans:
        raise ValueError(f"the catalog has no rows of {rule}")
    months_of = {symbol: member_months(s, windows_ns()) for symbol, s in spans.items()}
    present: dict[tuple[str, str], set[str]] = {}
    rows: list[dict[str, object]] = []
    counts = {dataset: dict.fromkeys(CLASSES, 0) for dataset in SOURCES}
    absent = {dataset: dict.fromkeys(ABSENT, 0) for dataset in SOURCES}
    contract = {dataset: dict.fromkeys(CONTRACT, 0) for dataset in SOURCES}
    contradictions: list[str] = []

    def note(what: str) -> None:
        if what not in contradictions:
            contradictions.append(what)

    listed: dict[tuple[str, str], tuple[set[str], set[str]]] = {}

    def periods(dataset: str, symbol: str) -> tuple[set[str], set[str]]:
        """The source's months and days of one (dataset, symbol): each prefix is asked once."""
        if (dataset, symbol) not in listed:
            monthly, daily = SOURCES[dataset]
            keys = lister(monthly.format(s=symbol))
            time.sleep(pause)
            if daily is not None:
                keys += lister(daily.format(s=symbol))
                time.sleep(pause)
            listed[(dataset, symbol)] = source_periods(keys, symbol)
        return listed[(dataset, symbol)]

    for dataset in SOURCES:
        for symbol in sorted(months_of):
            missing: list[str] = []
            for month in months_of[symbol]:
                if (dataset, month) not in present:
                    present[(dataset, month)] = lake_symbols(root, dataset, month)
                if symbol not in present[(dataset, month)]:
                    missing.append(month)
            if not missing:
                continue
            months, days = periods(dataset, symbol)
            # the lake holds months of it, so the source had them: an empty listing is a wrong folder name or an
            # unreadable key, never "the source has nothing". Recorded apart, the run goes on and is refused at its end
            contradiction = not months and not days and len(missing) < len(months_of[symbol])
            if contradiction:
                note(f"{symbol} of {dataset}")
            contract_first, contract_last = covered_span(*periods(CONTRACT_DATASET, symbol))
            if contract_last is None and any(
                symbol in lake_symbols(root, CONTRACT_DATASET, m) for m in months_of[symbol]
            ):
                note(f"{symbol} of {CONTRACT_DATASET}")  # the same contradiction, met as the reference listing
            first, last = covered_span(months, days)
            last_month, last_day = source_summary(months, days)
            for month, found in classify(missing, months, days).items():
                kind = "listing_contradiction" if contradiction else found
                counts[dataset][kind] += 1
                why = absent_kind(month, months, days) if kind == "source_absent" else None
                after = None if contract_last is None else month > contract_last
                reached = (
                    contract_first is not None
                    and contract_last is not None
                    and contract_first <= month <= contract_last
                )
                if why is not None:
                    absent[dataset][why] += 1
                    contract[dataset][CONTRACT[0] if after else CONTRACT[1] if reached else CONTRACT[2]] += 1
                rows.append(
                    {
                        "dataset": dataset,
                        "symbol": symbol,
                        "month": month,
                        "class": kind,
                        "absent": why,
                        "source_first": first,
                        "source_last": last,
                        "source_last_month": last_month,
                        "source_last_day": last_day,
                        "contract_first": contract_first,
                        "contract_last": contract_last,
                        "after_contract": after,
                    }
                )
    refused: dict[str, object] = {}
    if contradictions:
        refused["refused"] = (
            f"the source lists nothing for {len(contradictions)} (symbol, dataset) the lake holds files of "
            f"(first: {contradictions[0]})"
        )
    return {
        **refused,
        "contract_counts": contract,
        "universe": rule,
        "windows": {name: list(map(list, span)) for name, span in WINDOWS.items()},
        "members": len(months_of),
        "member_months": sum(len(m) for m in months_of.values()),
        "counts": counts,
        "absent_counts": absent,
        "rows": rows,
    }


@contextlib.contextmanager
def source_lister() -> Generator[Lister]:
    """The real source: the public S3 listing, 30 s timeout, no retry."""
    with httpx.Client(timeout=30.0) as client:

        def keys(prefix: str) -> list[str]:
            return [key for key, _size, _modified in listing(client, prefix)]

        yield keys


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="member months without a lake file, against the source listing")
    parser.add_argument("--root", type=Path, required=True, help="the data root (qr-data)")
    parser.add_argument("--write", action="store_true", help="save the result under run/missing-months/")
    parser.add_argument("--pause", type=float, default=0.2, help="seconds between listing requests")
    parser.add_argument("--rule", choices=sorted(RULES), default="v2", help="the universe rule (default v2)")
    args = parser.parse_args(argv)
    root = cast("Path", args.root)
    rule = RULES[cast("str", args.rule)]
    if not (root / "meta" / "catalog.db").is_file():
        print(json.dumps({"refused": f"no catalog at {root / 'meta' / 'catalog.db'}"}))
        return 3
    try:
        with source_lister() as lister:
            result = run(root, lister, pause=float(args.pause), rule=rule)
    except (ValueError, AppError, OSError, sqlite3.Error, httpx.HTTPError) as e:
        print(json.dumps({"refused": f"{type(e).__name__}: {e}"}))
        return 3
    text = json.dumps(result, indent=1, sort_keys=True, ensure_ascii=False)
    if "refused" in result:  # a listing contradiction: printed whole, never saved as a result
        print(text)
        return 3
    if args.write:
        out_dir = root / "run" / out_dir_of(rule)
        path = out_dir / f"reconcile-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as handle:  # never overwrites
                handle.write(text + "\n")
        except OSError as e:  # the listings are not asked again for a save that failed: the result is printed
            result["refused"] = f"not saved to {path}: {type(e).__name__}: {e}"
            print(json.dumps(result, indent=1, sort_keys=True, ensure_ascii=False))
            return 3
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
