"""tradepath2a (2026-12-28): the current members of the universe (rule v3 since univ3b), as a file the collectors
read.

    uv run python tools/export_universe_symbols.py --root /home/csh/dev/qr-data            # dry run: prints only
    uv run python tools/export_universe_symbols.py --root /home/csh/dev/qr-data --write    # writes the file
    uv run python tools/export_universe_symbols.py --root /home/csh/dev/qr-data --rule v2  # rule v2 (dry run)

D0 never opens the catalog and T0 picks its symbols from a live ranking, so neither knows the universe the
validator judges on and the paper process decides on (rule v3 since univ3b, ADR-096). This tool reads the catalog's
`universe_membership` rows of one rule (read only, nothing else): `--rule v3` (the default) writes
`<root>/run/universe-symbols.json`, the file D0's kline / mark / funding jobs fetch exactly and T0 adds to its
quote list; `--rule v2` reads the rows of rule v2 and writes `<root>/run/universe-symbols-v2.json`, which no
collector reads, so the collectors' file is never replaced by another rule's members. The file names its rule:
the paper process decides nothing while the collectors' file is not rule v3's (`universe_symbols_mismatch`).

Members: the open spans (`to_ns` null) when the rule has any; otherwise the spans that end at the rule's last
boundary, i.e. the members of the last month the catalog covers. `as_of_month` names that month and `stale` says it
is more than 31 days behind now. A stale universe is exported all the same: refreshing it is the bulk universe
job's work (not ported to Linux), and hiding the symbols would leave the collectors with nothing.
Exit 0 done, 3 refused (no catalog, no member).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from quant_research.catalog.universe_load import PIT_RULE_V2, PIT_RULE_V3

OUT = Path("run") / "universe-symbols.json"
RULES = {"v2": PIT_RULE_V2, "v3": PIT_RULE_V3}  # `--rule`: the universe membership the tool reads
COLLECTOR_RULE = PIT_RULE_V3  # the rule whose members the collectors receive (the paper process's rule)
STALE_AFTER_NS = 31 * 86_400 * 10**9
Row = tuple[str, int, int | None]


def rows_of(conn: sqlite3.Connection, rule: str) -> list[Row]:
    got = conn.execute(
        "select i.venue_symbol, m.from_ns, m.to_ns from universe_membership m join instrument i using (instrument_id) "
        "where m.rule_version = ? order by 1, 2",
        (rule,),
    ).fetchall()
    return [(str(s), int(a), None if b is None else int(b)) for s, a, b in got]


def out_of(rule: str) -> Path:
    """The file a rule's members go to: v3 has the collectors' file (univ3b), another rule its own (`-v2`)."""
    return OUT if rule == COLLECTOR_RULE else OUT.with_name(f"{OUT.stem}-{rule.rsplit('.', 1)[-1]}{OUT.suffix}")


def current_members(rows: Sequence[Row]) -> tuple[list[str], int]:
    """(members, the instant they are members as of). Open spans when there are any (as of the newest span start);
    else the spans ending at the last boundary (as of the start of that boundary's previous month)."""
    if not rows:
        return [], 0
    open_spans = [(s, a) for s, a, b in rows if b is None]
    if open_spans:
        boundaries = [a for _, a, _ in rows] + [b for _, _, b in rows if b is not None]
        return sorted({s for s, _ in open_spans}), max(boundaries)
    last = max(b for _, _, b in rows if b is not None)
    return sorted({s for s, _, b in rows if b == last}), last - 1


def month_of(t_ns: int) -> str:
    return datetime.fromtimestamp(t_ns // 10**9, tz=UTC).strftime("%Y-%m")


def write_whole(path: Path, text: str) -> None:
    """Temp file in the same folder, fsync, replace: a reader sees the old file or the new one, never a part. The
    temp file gets a fresh random name opened exclusively (a link planted at a guessable name is not followed) and
    is removed when the write fails."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fchmod(fh.fileno(), 0o644)
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="export the current universe members for the collectors")
    parser.add_argument("--root", type=Path, required=True, help="the data root (qr-data)")
    parser.add_argument("--write", action="store_true", help="write run/universe-symbols.json (default: print only)")
    parser.add_argument("--rule", choices=sorted(RULES), default="v3", help="the universe rule (default v3)")
    parser.add_argument("--now", default=None, help="ISO time with an offset, for the `stale` flag (default: now)")
    args = parser.parse_args(argv)
    root = cast("Path", args.root)
    rule = RULES[cast("str", args.rule)]
    db = root / "meta" / "catalog.db"
    if not db.is_file():
        print(json.dumps({"refused": f"no catalog at {db}"}))
        return 3
    now = datetime.fromisoformat(cast("str", args.now)) if args.now else datetime.now(UTC)
    if now.tzinfo is None:
        print(json.dumps({"refused": "--now needs an offset"}))
        return 3
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)  # as_uri escapes `?` and `#` in the path
    try:
        rows = rows_of(conn, rule)
    finally:
        conn.close()
    symbols, as_of_ns = current_members(rows)
    if not symbols:
        print(json.dumps({"refused": f"the catalog has no member of {rule}"}))
        return 3
    now_ns = int(now.timestamp()) * 10**9
    result: dict[str, object] = {
        "rule": rule,
        "as_of_ns": as_of_ns,
        "as_of_month": month_of(as_of_ns),
        "stale": now_ns - as_of_ns > STALE_AFTER_NS,
        "exported_at": now.astimezone(UTC).isoformat(),
        "count": len(symbols),
        "symbols": symbols,
    }
    text = json.dumps(result, ensure_ascii=False)
    if args.write:
        write_whole(root / out_of(rule), text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
