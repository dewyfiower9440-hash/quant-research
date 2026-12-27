"""datafill (2026-12-27): member months without a lake file, classified against the source's own listing.

Pure: the caller supplies the membership spans, the research windows and the keys of an S3 listing. A member month
without a file is one of three things, and only the first is a download that was missed:

- `monthly_available`: the source has a monthly archive for that month;
- `daily_only`: it has no monthly archive but daily archives of that month;
- `source_absent`: it has neither, e.g. the contract was delisted before the month began while its universe
  membership still runs.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from datetime import UTC, datetime
from typing import Literal

Span = tuple[int, int | None]  # [from_ns, to_ns), an open end is None
MonthClass = Literal["monthly_available", "daily_only", "source_absent"]
AbsentKind = Literal["after_last", "before_first", "gap_inside", "no_listing"]

_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
_NS = 10**9


def _month_start(month: str) -> int:
    return int(datetime(int(month[:4]), int(month[5:7]), 1, tzinfo=UTC).timestamp()) * _NS


def _next_month(month: str) -> str:
    year, number = int(month[:4]), int(month[5:7])
    return f"{year + (number == 12):04d}-{number % 12 + 1:02d}"


def member_months(spans: Sequence[Span], windows: Sequence[tuple[int, int]]) -> list[str]:
    """The "YYYY-MM" months that lie inside one of the [lo, hi) windows and overlap a membership span. The windows
    are whole months (the research windows are); no month outside them is ever named."""
    out: list[str] = []
    for lo, hi in sorted(windows):
        month = datetime.fromtimestamp(lo // _NS, tz=UTC).strftime("%Y-%m")
        while _month_start(month) < hi:
            first, end = _month_start(month), _month_start(_next_month(month))
            if first >= lo and end <= hi and any(a < end and (b is None or b > first) for a, b in spans):
                out.append(month)
            month = _next_month(month)
    return out


def source_periods(keys: Iterable[str], symbol: str) -> tuple[set[str], set[str]]:
    """(months with a monthly archive, days with a daily archive) among listing keys whose file name starts with
    `<symbol>-` and ends with `-YYYY-MM.zip` or `-YYYY-MM-DD.zip`; anything else is ignored."""
    months: set[str] = set()
    days: set[str] = set()
    pattern = re.compile(re.escape(symbol) + r"-(?:.+-)?(\d{4}-\d{2})(-\d{2})?\.zip")
    for key in keys:
        found = pattern.fullmatch(key.rsplit("/", 1)[-1])
        if found is None:
            continue
        if found.group(2) is None:
            months.add(found.group(1))
        else:
            days.add(found.group(1) + found.group(2))
    return months, days


def classify(missing: Iterable[str], months: Collection[str], days: Collection[str]) -> dict[str, MonthClass]:
    """Each missing month against what the source lists."""
    out: dict[str, MonthClass] = {}
    for month in missing:
        if _MONTH.fullmatch(month) is None:
            raise ValueError(f"not a YYYY-MM month: {month!r}")
        if month in months:
            out[month] = "monthly_available"
        elif any(day.startswith(month + "-") for day in days):
            out[month] = "daily_only"
        else:
            out[month] = "source_absent"
    return out


def source_summary(months: Collection[str], days: Collection[str]) -> tuple[str | None, str | None]:
    """(last month with a monthly archive, last day with a daily archive)."""
    return (max(months) if months else None, max(days) if days else None)


def absent_kind(month: str, months: Collection[str], days: Collection[str]) -> AbsentKind:
    """Why the source has no archive of `month`, from everything it does list for the symbol (monthly archives and
    the months of its daily ones): only `after_last` fits "the contract stopped before that month"."""
    covered = set(months) | {day[:7] for day in days}
    if not covered:
        return "no_listing"
    if month > max(covered):
        return "after_last"
    if month < min(covered):
        return "before_first"
    return "gap_inside"


def covered_span(months: Collection[str], days: Collection[str]) -> tuple[str | None, str | None]:
    """(first, last) month the source lists anything of: monthly archives and the months of daily ones. The span
    `absent_kind` decides on."""
    covered = set(months) | {day[:7] for day in days}
    return (min(covered), max(covered)) if covered else (None, None)
