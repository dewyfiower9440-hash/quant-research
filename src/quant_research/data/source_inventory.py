"""srcloop1 (2026-12-29): what the lake holds of each dataset, counted from file NAMES alone.

The first step of the source loop: before a dataset becomes a panel column, how many months of it lie inside the
research windows, under how many symbols, and how many of the universe's member months it covers. Nothing here opens
a file or reads a value, so nothing here can show how a dataset relates to returns. Pure; `tools/source_inventory.py`
does the listing and the catalog reads.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from quant_research.data.access import months_in_windows
from quant_research.data.missing_months import Span, member_months

FolderKind = Literal["month", "day", "other"]
Files = Mapping[str, Collection[str]]  # "YYYY-MM" -> the lake symbols with a file of that month
SYMBOL_SAMPLE = 12

_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
_DAY = re.compile(r"\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])")
_NS = 10**9


def folder_kind(name: str) -> FolderKind:
    """A lake dataset's sub-folder: a bulk month, a capture day, or something this inventory does not know."""
    if _MONTH.fullmatch(name):
        return "month"
    if _DAY.fullmatch(name):
        return "day"
    return "other"


def bulk_symbol(name: str, month: str) -> str | None:
    """`<symbol>-<YYYY-MM>-<version>.parquet` in that month's folder -> the symbol (it may hold dashes itself);
    any other name -> None."""
    marker = f"-{month}-"
    if not name.endswith(".parquet") or marker not in name:
        return None
    return name.rsplit(marker, 1)[0] or None


def _start(month: str) -> int:
    return int(datetime(int(month[:4]), int(month[5:7]), 1, tzinfo=UTC).timestamp()) * _NS


def _next(month: str) -> str:
    year, number = int(month[:4]), int(month[5:7])
    return f"{year + (number == 12):04d}-{number % 12 + 1:02d}"


def _inside(month: str, window: tuple[int, int]) -> bool:
    """The whole month lies in [lo, hi): the research windows are whole months."""
    return window[0] <= _start(month) and _start(_next(month)) <= window[1]


def _months_of(window: tuple[int, int]) -> list[str]:
    out: list[str] = []
    month = datetime.fromtimestamp(window[0] // _NS, tz=UTC).strftime("%Y-%m")
    while _start(month) < window[1]:
        if _inside(month, window):
            out.append(month)
        month = _next(month)
    return out


@dataclass(frozen=True, slots=True)
class WindowCount:
    months: int  # the window's own months
    with_files: int  # of them, months with at least one file
    first: str | None
    last: str | None
    symbols: int  # distinct lake symbols with a file inside the window
    member_months: int  # (member, month) pairs of the universe inside the window
    covered: int  # of them, pairs with a file under the member's own name

    @property
    def coverage(self) -> float | None:
        return self.covered / self.member_months if self.member_months else None


def window_count(files: Files, window: tuple[int, int], members: Mapping[str, Sequence[Span]]) -> WindowCount:
    """One window's count. A dataset stored under other names than the contracts' (a spot pair, a currency, one
    market-wide series) covers no member month: that says how it is keyed, not that it is useless."""
    months = _months_of(window)
    held = [m for m in months if files.get(m)]
    symbols: set[str] = set()
    for month in held:
        symbols |= {s for s in files[month] if s}  # a capture day holds its month under no symbol ("")
    pairs = covered = 0
    for symbol, spans in members.items():
        for month in member_months(spans, [window]):
            pairs += 1
            covered += symbol in files.get(month, ())
    return WindowCount(
        len(months), len(held), held[0] if held else None, held[-1] if held else None, len(symbols), pairs, covered
    )


def outside_months(files: Files, windows: Sequence[tuple[int, int]]) -> dict[str, list[str]]:
    """The months with files that lie in no window: before the first, between two (the historical holdout for the
    research windows), after the last."""
    ordered = sorted(windows)
    out: dict[str, list[str]] = {"before": [], "between": [], "after": []}
    for month in sorted(m for m in files if files[m]):
        if any(_inside(month, w) for w in ordered):
            continue
        if not ordered or _start(month) < ordered[0][0]:
            out["before"].append(month)
        elif _start(month) >= ordered[-1][1]:
            out["after"].append(month)
        else:
            out["between"].append(month)
    return out


def summary(
    dataset: str,
    files: Files,
    windows: Mapping[str, tuple[int, int]],
    members: Mapping[str, Sequence[Span]],
    *,
    research: Sequence[tuple[int, int]] | None,
) -> dict[str, object]:
    """One JSON row per dataset. `research` = the dataset's own research windows in the catalog (None: it has no
    seal policy, so research cannot read it at all); `readable_months` counts the months with files that overlap
    them, the months a research panel would open (`PointInTime.readable_months`)."""
    held = sorted(m for m in files if files[m])
    symbols: set[str] = set()
    for month in held:
        symbols |= {s for s in files[month] if s}
    counts: dict[str, object] = {}
    for name, window in windows.items():
        c = window_count(files, window, members)
        counts[name] = {
            "months": c.months,
            "with_files": c.with_files,
            "first": c.first,
            "last": c.last,
            "symbols": c.symbols,
            "member_months": c.member_months,
            "covered": c.covered,
            "coverage": c.coverage,
        }
    outside = outside_months(files, list(windows.values()))
    return {
        "dataset": dataset,
        "months": len(held),
        "first": held[0] if held else None,
        "last": held[-1] if held else None,
        "symbols": len(symbols),
        "symbol_sample": sorted(symbols)[:SYMBOL_SAMPLE],
        "windows": counts,
        "outside": {k: len(v) for k, v in outside.items()},
        "readable_months": None if research is None else len(months_in_windows(held, research)),
    }
