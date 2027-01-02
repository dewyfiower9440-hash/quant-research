"""Rule `binance.um.pit_top100.v3` (univ3, ADR-095): v2 without the contracts that stopped trading.

Under v2 a delisted contract stayed a member after its last trade (value audit F1 / F4). v3 is v2 cut further,
never wider:

* **The base** is the catalog's v2 rows as they are frozen (`extend_base`): a universe report built again gives
  another past, because the source rewrites history (F-039), so nothing before the frozen edge is computed again.
  Months after the edge come from the report of that time, and a month once loaded is never recomputed either.
* **The dead cut** (`dead_cut`): a UTC day D whose 1d bar has quote volume 0 ends the membership at the start of
  D + 1 (D's volume is known only when D is over, so a decision on D still sees a member: no look-ahead). A span
  whose first day follows such a day does not start. A cut symbol comes back only at a later month start inside
  the same span, and only after a day with volume.
* A day without a 1d bar is unknown, not dead (ADR-087 addendum 1): it cuts nothing.

Pure: no I/O. Times are UTC nanoseconds, days are whole UTC days since the epoch.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence, Set
from dataclasses import asdict
from datetime import UTC, datetime

from quant_research.catalog.universe_v2 import Exclusion

Span = tuple[int, int | None]

PIT_RULE_V3 = "binance.um.pit_top100.v3"
DAY_NS = 86_400 * 10**9
EXCLUSIONS_FILE_V3 = "docs/universe/pit_top100-v3-exclusions.json"
# frozen 2027-01-01 from the exchangeInfo snapshot of 2026-12-31: the v2 list (263) plus 18 later listings
EXCLUSIONS_SHA256_V3: str | None = "9adea4c27f739a4fc5bde3b6b1f9439cf5ac271aaf852840ff077b2acac81b27"
V2_FROZEN_EDGE = "2026-11"  # the last month the catalog's v2 rows know (loaded from the report of 2026-11-09)


def day_of(ns: int) -> int:
    return ns // DAY_NS


def month_after(ns: int) -> int:
    """The first month start strictly after `ns`."""
    at = datetime.fromtimestamp(ns // 10**9, UTC)
    year, month = (at.year + 1, 1) if at.month == 12 else (at.year, at.month + 1)
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9


def _month_at_or_after(ns: int) -> int:
    return month_after(ns - 1)


# ----------------------------------------------------------------------------- the dead cut


def dead_cut(
    spans: Sequence[Span], *, zero_days: Set[int], as_of_day: int, missing_days: Set[int] = frozenset()
) -> list[Span]:
    """`spans` (one symbol's, month-bounded) without the time after a zero-volume day. `as_of_day` is the last day
    whose 1d bar is known: a return at a month start whose eve lies after it is not decided yet. A return needs a
    bar WITH volume on its eve: a day in `missing_days` (no bar) does not bring a cut symbol back, although it
    never cuts one (a delisted contract whose files end after its zero bars stays out)."""
    late = sorted(day for day in zero_days if day > as_of_day)
    if late:
        raise ValueError(f"zero-volume day {late[0]} lies after the as-of day {as_of_day}")
    ordered = sorted(zero_days)
    out: list[Span] = []
    for start, end in spans:
        cur, returning = start, False
        while end is None or cur < end:
            eve = day_of(cur) - 1
            if returning and eve > as_of_day:
                break
            if eve in zero_days or (returning and eve in missing_days):  # no volume the day before: no start
                cur, returning = month_after(cur), True
                continue
            first = day_of(cur)
            dead = next((day for day in ordered if day >= first), None)
            cut = None if dead is None else (dead + 1) * DAY_NS
            if cut is None or (end is not None and cut >= end):
                out.append((cur, end))
                break
            out.append((cur, cut))
            cur, returning = _month_at_or_after(cut), True
    return out


def dead_cut_all(
    base: Mapping[str, Sequence[Span]],
    zero_days: Mapping[str, Set[int]],
    *,
    as_of_day: int,
    missing_days: Mapping[str, Set[int]] | None = None,
) -> dict[str, list[Span]]:
    """Every symbol's spans cut; a symbol left with nothing drops out. Zero days of a symbol the base does not hold
    are a mistake of the caller, never ignored."""
    unknown = sorted(set(zero_days) - set(base))
    if unknown:
        raise ValueError(f"zero-volume days for symbols not in the base: {unknown[:5]}")
    out: dict[str, list[Span]] = {}
    for symbol in sorted(base):
        kept = dead_cut(
            base[symbol],
            zero_days=zero_days.get(symbol, frozenset()),
            as_of_day=as_of_day,
            missing_days=(missing_days or {}).get(symbol, frozenset()),
        )
        if kept:
            out[symbol] = kept
    return out


def member_days(spans: Sequence[Span], *, as_of_day: int) -> set[int]:
    """The whole UTC days (up to `as_of_day`) on which the spans hold a member at the day's start."""
    days: set[int] = set()
    for start, end in spans:
        last = as_of_day if end is None else min(as_of_day, day_of(end - 1))
        days.update(range(day_of(start + DAY_NS - 1), last + 1))
    return days


# ----------------------------------------------------------------------------- the base


def _members_at(report: Mapping[str, Sequence[Span]], month_ns: int) -> set[str]:
    return {
        symbol
        for symbol, spans in report.items()
        if any(start <= month_ns and (end is None or month_ns < end) for start, end in spans)
    }


def extend_base(
    frozen: Mapping[str, Sequence[Span]], report: Mapping[str, Sequence[Span]], *, edge_ns: int, last_ns: int
) -> dict[str, list[Span]]:
    """`frozen` (spans known up to the month starting at `edge_ns`) plus the months after it, up to the one starting
    at `last_ns`, as `report` gives them. Nothing at or before the edge is read from the report; an open frozen span
    closes at the first later month the report leaves its symbol out."""
    if last_ns < edge_ns:
        raise ValueError(f"the last month {last_ns} lies before the edge {edge_ns}")
    for symbol, spans in frozen.items():
        if any(start > edge_ns for start, _ in spans):
            raise ValueError(f"{symbol} has a frozen span that starts after the edge {edge_ns}")
    out = {symbol: list(spans) for symbol, spans in frozen.items()}
    current = {symbol for symbol, spans in out.items() if spans and spans[-1][1] is None}
    month = month_after(edge_ns)
    while month <= last_ns:
        members = _members_at(report, month)
        for symbol in sorted(current - members):
            start, _ = out[symbol][-1]
            out[symbol][-1] = (start, month)
        for symbol in sorted(members - current):
            out.setdefault(symbol, []).append((month, None))
        current = members
        month = month_after(month)
    return dict(sorted(out.items()))


def base_problem(
    frozen: Mapping[str, Sequence[Span]], extended: Mapping[str, Sequence[Span]], *, edge_ns: int
) -> str | None:
    """None when `extended` holds `frozen` unchanged up to the edge: every closed frozen span as it is, every open
    one open or closed after the edge, and nothing else starting at or before the edge."""
    for symbol in sorted(set(frozen) | set(extended)):
        old = list(frozen.get(symbol, []))
        new = [(start, end) for start, end in extended.get(symbol, []) if start <= edge_ns]
        if len(old) != len(new):
            return f"{symbol}: {len(old)} frozen spans, {len(new)} spans up to the edge"
        for (a, b), (c, e) in zip(old, new, strict=True):
            same = a == c and (b == e if b is not None else (e is None or e > edge_ns))
            if not same:
                return f"{symbol}: frozen span ({a}, {b}) became ({c}, {e})"
    return None


# ----------------------------------------------------------------------------- the exclusion list


def exclusions_problem(v2: Sequence[Exclusion], v3: Sequence[Exclusion]) -> str | None:
    """None when the v3 list is the v2 list plus other symbols: v3 may add a later listing, never change an entry."""
    by_symbol: dict[str, Exclusion] = {}
    for entry in v3:
        if entry.symbol in by_symbol:
            return f"{entry.symbol} is listed twice"
        by_symbol[entry.symbol] = entry
    for entry in v2:
        if by_symbol.get(entry.symbol) != entry:
            return f"{entry.symbol}: the v2 entry is missing or changed in the v3 list"
    return None


def exclusions_json_v3(exclusions: Sequence[Exclusion], *, snapshot: str) -> bytes:
    """Canonical bytes of the frozen v3 list (the v2 file's form under the v3 rule name)."""
    doc = {"rule": PIT_RULE_V3, "snapshot": snapshot, "exclusions": [asdict(e) for e in exclusions]}
    return (json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8")


# ----------------------------------------------------------------------------- the 1d bars


def month_key(ns: int) -> str:
    return datetime.fromtimestamp(ns // 10**9, UTC).strftime("%Y-%m")


def day_key(day: int) -> str:
    return datetime.fromtimestamp(day * 86_400, UTC).strftime("%Y-%m-%d")


def day_from_key(key: str) -> int:
    return int(datetime.fromisoformat(key).replace(tzinfo=UTC).timestamp()) // 86_400


def days_of_klines(text: str) -> tuple[set[int], set[int]]:
    """(days with a 1d bar, days whose bar has quote volume 0) of a Binance klines CSV (open time first, quote volume
    eighth; a header row in newer files; open times in milliseconds, or microseconds when longer than 13 digits).
    A row that cannot be read is an error, never a day without trading."""
    known: set[int] = set()
    zero: set[int] = set()
    for line in text.splitlines():
        cells = line.strip().split(",")
        if not line.strip() or not cells[0].isdigit():
            continue  # the header row
        if len(cells) < 8:
            raise ValueError(f"klines row with {len(cells)} fields: {line[:80]!r}")
        opened = int(cells[0]) // (1000 if len(cells[0]) > 13 else 1)
        volume = float(cells[7])
        if not volume >= 0:  # negative or NaN
            raise ValueError(f"klines row with quote volume {cells[7]!r}")
        day = opened // 86_400_000
        known.add(day)
        if volume == 0:
            zero.add(day)
    return known, zero


def needed_months(spans: Sequence[Span], *, as_of_day: int) -> list[str]:
    """The months whose 1d bars the dead cut of `spans` reads: each span from the eve of its first day to its last
    day, or to the as-of day."""
    months: set[str] = set()
    limit = as_of_day * DAY_NS
    for start, end in spans:
        first = (day_of(start) - 1) * DAY_NS
        last = limit if end is None else min(limit, end - 1)
        at = first
        while at <= last:
            months.add(month_key(at))
            at = month_after(at)
    return sorted(months)


# ----------------------------------------------------------------------------- the record of a load

LOADED_FILE = "run/universe-v3-loaded.json"  # under the data root: what the last `load-catalog --apply` wrote


def rows_sha256(spans: Mapping[str, Sequence[Span]]) -> str:
    """The digest of a rule's rows that the load record keeps: the catalog's v3 rows must give it back."""
    doc = {symbol: [[start, end] for start, end in rows] for symbol, rows in sorted(spans.items())}
    return hashlib.sha256((json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()).hexdigest()


# univ3b: the rows before the first load's horizon (as of 2026-12-31). A refresh can only change what comes after
# it (`load_universe_v3` refuses the rest), so this digest of the catalog's v3 rows never moves: the validator, the
# paper process and a v3 campaign check it instead of trusting a record file. Every holdout day lies before it.
V3_PAST_UNTIL_NS = int(datetime(2027, 1, 1, tzinfo=UTC).timestamp()) * 1_000_000_000
V3_PAST_SHA256: str | None = "7e7a4190476340e5f61785abc7cf39b593875815421d96827c918f71377106e9"


def past_rows_sha256(spans: Mapping[str, Sequence[Span]], until_ns: int) -> str:
    """The digest of who was a member before `until_ns`: spans that start before it, each cut at it (an open span
    and one that ends later read the same). The same clipping the loader compares two loads by."""
    past: dict[str, list[Span]] = {}
    for symbol, rows in spans.items():
        cut: list[Span] = [
            (start, until_ns if end is None or end > until_ns else end) for start, end in rows if start < until_ns
        ]
        if cut:
            past[symbol] = sorted(cut, key=lambda row: row[0])
    return rows_sha256(past)
