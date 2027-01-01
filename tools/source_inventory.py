"""srcloop1 (2026-12-29): the source inventory — what the lake holds of every dataset, from file names alone.

    uv run python tools/source_inventory.py --root /home/csh/dev/qr-data            # print
    uv run python tools/source_inventory.py --root /home/csh/dev/qr-data --write    # and save
    uv run python tools/source_inventory.py --root /home/csh/dev/qr-data --rule v3  # coverage of rule v3's members

For every dataset the catalog names or the lake has a folder of: the months with files, the symbols they are stored
under, the count inside the research windows w1 / w2 (months with files, symbols, and how many of the universe v2
member months have a file under the contract's own name), the months outside the windows (`between` = the
historical holdout), the months a research panel would open (`readable_months`, from the dataset's own research
windows in the catalog; null = no seal policy, research cannot read it), the registered lag, and the capture days of
a dataset stored by day.

It lists folders and file NAMES and reads the catalog read-only. It opens no lake file and reads no value, so it
shows nothing about how a dataset relates to returns. A name it cannot place is counted (`unplaced`), never dropped.
`--write` saves `run/source-inventory/rows-<UTC>.jsonl` (one row per dataset; a new file per run, so the inventory
can be taken again after a fetch) and never overwrites. The first run (2026-12-29) is `rows.jsonl`.
`--rule v3` counts the coverage against the member months of universe v3 instead of v2 and saves under
`run/source-inventory-v3/` (a row does not name its rule: the folder does).
Exit 0 done, 3 refused.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from quant_research.catalog.store import Catalog, CatalogError
from quant_research.catalog.universe_load import PIT_RULE_V2, PIT_RULE_V3
from quant_research.data.missing_months import Span
from quant_research.data.source_inventory import bulk_symbol, folder_kind, summary
from quant_research.errors import AppError

OUT_DIR = "source-inventory"
OUT_NAME = "rows-{stamp}.jsonl"
RULES = {"v2": PIT_RULE_V2, "v3": PIT_RULE_V3}  # `--rule`: the universe membership the tool reads
WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}  # as tools/run_campaign.py


def _ns(year: int, month: int) -> int:
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9


def stamp() -> str:
    """The UTC second a run saves under."""
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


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


def scan(folder: Path) -> tuple[dict[str, set[str]], list[str], int]:
    """One dataset's lake folder -> (month -> symbols with a file, the capture days with a file, the entries that
    are neither: a folder of another shape, or a file whose name is not a bulk file of its month). A capture day
    counts its month as held, with no symbol."""
    files: dict[str, set[str]] = {}
    days: list[str] = []
    unplaced = 0
    for entry in sorted(folder.iterdir()):
        kind = folder_kind(entry.name) if entry.is_dir() else "other"
        if kind == "other":
            unplaced += 1
            continue
        names = sorted(f.name for f in entry.iterdir())
        if kind == "day":
            if any(n.endswith(".parquet") for n in names):
                days.append(entry.name)
                files.setdefault(entry.name[:7], set()).add("")
            unplaced += sum(1 for n in names if not n.endswith(".parquet"))
            continue
        for name in names:
            symbol = bulk_symbol(name, entry.name)
            if symbol is None:
                unplaced += 1
            else:
                files.setdefault(entry.name, set()).add(symbol)
    return files, days, unplaced


def run(root: Path, *, rule: str = PIT_RULE_V2) -> list[dict[str, object]]:
    lake = root / "lake"
    if not lake.is_dir():
        raise ValueError(f"no lake folder at {lake}")
    catalog = Catalog(sqlite3.connect(f"file:{(root / 'meta' / 'catalog.db').as_posix()}?mode=ro", uri=True))
    try:
        registered = [str(r[0]) for r in catalog.conn.execute("select dataset_id from dataset order by 1")]
        members = membership(catalog.conn, rule)
        policies: dict[str, tuple[list[tuple[int, int]] | None, int | None]] = {}
        folders = sorted(f.name for f in lake.iterdir() if f.is_dir())
        for dataset in sorted({*registered, *folders}):
            research: list[tuple[int, int]] | None
            lag: int | None
            try:
                research = catalog.research_windows(dataset)
            except CatalogError:  # no seal policy: research cannot read the dataset at all
                research = None
            try:
                lag = catalog.lag_ns(dataset)
            except CatalogError:
                lag = None
            policies[dataset] = (research, lag)
    finally:
        catalog.close()
    rows: list[dict[str, object]] = []
    for dataset, (research, lag) in policies.items():
        folder = lake / dataset
        files, days, unplaced = scan(folder) if folder.is_dir() else ({}, [], 0)
        row = summary(dataset, files, windows_ns(), members, research=research)
        row["symbols"] = len({s for held in files.values() for s in held if s})
        row["symbol_sample"] = [s for s in cast("list[str]", row["symbol_sample"]) if s]
        row |= {
            "registered": dataset in registered,
            "lake_folder": folder.is_dir(),
            "lag_ns": lag,
            "days": len(days),
            "first_day": days[0] if days else None,
            "last_day": days[-1] if days else None,
            "unplaced": unplaced,
        }
        rows.append(row)
    return rows


def table(rows: Sequence[dict[str, object]]) -> str:
    """The printed table. `folder` / `days` / `unplaced` are in it so that a dataset the inventory could not place
    (a folder of another shape) never reads like one without a folder."""
    lines = [
        "dataset | months first..last | symbols | w1 months/cover | w2 months/cover | between | after | readable | "
        "folder | days | unplaced"
    ]
    for row in rows:
        w = cast("dict[str, dict[str, object]]", row["windows"])
        outside = cast("dict[str, int]", row["outside"])

        def cell(name: str, w: dict[str, dict[str, object]] = w) -> str:
            cover = w[name]["coverage"]
            return f"{w[name]['with_files']}/{'-' if cover is None else format(cast('float', cover), '.3f')}"

        lines.append(
            f"{row['dataset']} | {row['months']} {row['first']}..{row['last']} | {row['symbols']} | {cell('w1')} | "
            f"{cell('w2')} | {outside['between']} | {outside['after']} | {row['readable_months']} | "
            f"{'yes' if row['lake_folder'] else 'no'} | {row['days']} | {row['unplaced']}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="what the lake holds of every dataset, from file names alone")
    parser.add_argument("--root", type=Path, required=True, help="the data root (qr-data)")
    parser.add_argument("--write", action="store_true", help="save the rows under run/source-inventory/")
    parser.add_argument("--rule", choices=sorted(RULES), default="v2", help="the universe rule (default v2)")
    args = parser.parse_args(argv)
    root = cast("Path", args.root)
    rule = RULES[cast("str", args.rule)]
    if not (root / "meta" / "catalog.db").is_file():
        print(json.dumps({"refused": f"no catalog at {root / 'meta' / 'catalog.db'}"}))
        return 3
    path = root / "run" / out_dir_of(rule) / OUT_NAME.format(stamp=stamp())
    if args.write and path.exists():
        print(json.dumps({"refused": f"{path} exists: the inventory never overwrites"}))
        return 3
    try:
        rows = run(root, rule=rule)
    except (ValueError, AppError, OSError, sqlite3.Error) as e:
        print(json.dumps({"refused": f"{type(e).__name__}: {e}"}))
        return 3
    if args.write:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as handle:
                for row in rows:
                    handle.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
        except OSError as e:
            print(json.dumps({"refused": f"not saved to {path}: {type(e).__name__}: {e}"}))
            return 3
    print(table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
