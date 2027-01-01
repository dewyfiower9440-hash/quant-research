"""Rule v3 (univ3, ADR-095): the frozen v2 rows, a tail taken from a newer universe report, and the dead cut."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from quant_research.catalog.universe_v2 import Exclusion
from quant_research.catalog.universe_v3 import (
    DAY_NS,
    Span,
    base_problem,
    day_of,
    dead_cut,
    dead_cut_all,
    exclusions_problem,
    extend_base,
    member_days,
    month_after,
)


def ns(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp()) * 10**9


def d(day: str) -> int:
    return day_of(ns(day))


def test_month_after_and_day_of_follow_the_utc_calendar() -> None:
    assert month_after(ns("2025-01-01")) == ns("2025-02-01")
    assert month_after(ns("2025-12-17")) == ns("2026-01-01")
    assert day_of(ns("1970-01-02")) == 1
    assert day_of(ns("2025-03-01") - 1) == d("2025-02-28")


def test_a_span_without_a_zero_volume_day_is_unchanged() -> None:
    spans: list[Span] = [(ns("2025-01-01"), ns("2025-04-01")), (ns("2025-06-01"), None)]
    assert dead_cut(spans, zero_days=frozenset(), as_of_day=d("2025-07-10")) == spans


def test_a_zero_volume_day_ends_the_membership_at_the_start_of_the_next_day() -> None:
    """Day D's volume is known only when D is over: a decision on D still sees a member (no look-ahead)."""
    spans: list[Span] = [(ns("2025-01-01"), ns("2025-04-01"))]
    zero = frozenset(range(d("2025-02-10"), d("2025-04-10")))  # dead from Feb 10 on
    cut = dead_cut(spans, zero_days=zero, as_of_day=d("2025-07-10"))
    assert cut == [(ns("2025-01-01"), ns("2025-02-11"))]
    assert cut[0][1] is not None and cut[0][1] - DAY_NS == ns("2025-02-10")


def test_a_span_that_starts_the_day_after_a_zero_volume_day_does_not_start() -> None:
    dead = frozenset(range(d("2024-10-01"), d("2025-06-01")))
    assert dead_cut([(ns("2025-03-01"), ns("2025-04-01"))], zero_days=dead, as_of_day=d("2025-07-10")) == []
    # ... but a zero day two days before the start says nothing about the day before it
    alive_again = frozenset({d("2025-02-27")})
    assert dead_cut([(ns("2025-03-01"), ns("2025-04-01"))], zero_days=alive_again, as_of_day=d("2025-07-10")) == [
        (ns("2025-03-01"), ns("2025-04-01"))
    ]


def test_a_cut_member_comes_back_only_at_a_month_start_after_a_day_with_volume() -> None:
    spans: list[Span] = [(ns("2025-01-01"), ns("2025-06-01"))]
    zero = frozenset({d("2025-01-20"), d("2025-01-21")})  # two dead days, then trading again
    assert dead_cut(spans, zero_days=zero, as_of_day=d("2025-07-10")) == [
        (ns("2025-01-01"), ns("2025-01-21")),
        (ns("2025-02-01"), ns("2025-06-01")),
    ]
    # dead on the last day of the month: the next month does not start, the one after does
    zero = frozenset({d("2025-01-20"), d("2025-01-31")})
    assert dead_cut(spans, zero_days=zero, as_of_day=d("2025-07-10")) == [
        (ns("2025-01-01"), ns("2025-01-21")),
        (ns("2025-03-01"), ns("2025-06-01")),
    ]
    # never alive again inside the span: nothing more
    zero = frozenset(range(d("2025-01-20"), d("2025-07-01")))
    assert dead_cut(spans, zero_days=zero, as_of_day=d("2025-07-10")) == [(ns("2025-01-01"), ns("2025-01-21"))]


def test_a_zero_day_on_the_last_day_of_a_span_changes_nothing() -> None:
    spans: list[Span] = [(ns("2025-01-01"), ns("2025-02-01"))]
    assert dead_cut(spans, zero_days=frozenset({d("2025-01-31")}), as_of_day=d("2025-07-10")) == spans


def test_an_open_span_is_cut_like_a_closed_one_and_days_after_the_as_of_day_are_not_read() -> None:
    spans: list[Span] = [(ns("2025-01-01"), None)]
    assert dead_cut(spans, zero_days=frozenset({d("2025-03-05")}), as_of_day=d("2025-03-20")) == [
        (ns("2025-01-01"), ns("2025-03-06"))
    ]
    # re-entry at a month start that lies after the as-of day is not decided yet
    assert dead_cut(spans, zero_days=frozenset({d("2025-03-05")}), as_of_day=d("2025-04-02")) == [
        (ns("2025-01-01"), ns("2025-03-06")),
        (ns("2025-04-01"), None),
    ]
    with pytest.raises(ValueError, match="after the as-of day"):
        dead_cut(spans, zero_days=frozenset({d("2025-03-25")}), as_of_day=d("2025-03-20"))


def test_dead_cut_never_adds_a_member_day() -> None:
    spans: list[Span] = [(ns("2025-01-01"), ns("2025-03-01")), (ns("2025-05-01"), None)]
    zero = frozenset({d("2025-01-10"), d("2025-02-15"), d("2025-05-03"), d("2025-06-30")})
    as_of = d("2025-08-15")
    before = member_days(spans, as_of_day=as_of)
    after = member_days(dead_cut(spans, zero_days=zero, as_of_day=as_of), as_of_day=as_of)
    assert after < before
    assert after == before - {*range(d("2025-01-11"), d("2025-02-01")), *range(d("2025-02-16"), d("2025-03-01"))} - {
        *range(d("2025-05-04"), d("2025-06-01")),
        *range(d("2025-07-01"), d("2025-08-01")),
    }


def test_dead_cut_all_drops_symbols_left_with_nothing_and_refuses_days_of_unknown_symbols() -> None:
    base: dict[str, list[Span]] = {
        "AAAUSDT": [(ns("2025-01-01"), None)],
        "DEADUSDT": [(ns("2025-03-01"), ns("2025-04-01"))],
    }
    zero = {"DEADUSDT": frozenset(range(d("2025-01-01"), d("2025-05-01")))}
    assert dead_cut_all(base, zero, as_of_day=d("2025-06-01")) == {"AAAUSDT": [(ns("2025-01-01"), None)]}
    with pytest.raises(ValueError, match="not in the base"):
        dead_cut_all(base, {"XXXUSDT": frozenset({1})}, as_of_day=d("2025-06-01"))


# ----------------------------------------------------------------------------- the base: frozen rows + a tail


def test_extend_base_keeps_the_frozen_rows_and_takes_only_later_months_from_the_report() -> None:
    """F-039: the report's history differs from the frozen rows (the source rewrote it). Nothing before the edge
    is taken from the report; an open frozen span closes at the first tail month the report leaves the symbol out."""
    frozen: dict[str, list[Span]] = {
        "STAYUSDT": [(ns("2024-01-01"), None)],
        "LEFTUSDT": [(ns("2025-01-01"), ns("2025-03-01")), (ns("2026-10-01"), None)],
        "GONEUSDT": [(ns("2022-02-01"), ns("2022-04-01"))],  # vanished from the report: kept
        "OLDUSDT": [(ns("2021-01-01"), ns("2021-09-01"))],
    }
    report: dict[str, list[Span]] = {
        "STAYUSDT": [(ns("2024-03-01"), None)],  # another history: ignored
        "LEFTUSDT": [(ns("2026-10-01"), ns("2026-12-01"))],  # not a member of 2026-12
        "OLDUSDT": [(ns("2021-01-01"), ns("2021-09-01")), (ns("2022-06-01"), ns("2022-07-01"))],  # rewritten past
        "NEWUSDT": [(ns("2026-12-01"), None)],
        "BACKUSDT": [(ns("2026-09-01"), ns("2026-10-01")), (ns("2027-01-01"), None)],
    }
    got = extend_base(frozen, report, edge_ns=ns("2026-11-01"), last_ns=ns("2027-01-01"))
    assert got == {
        "BACKUSDT": [(ns("2027-01-01"), None)],
        "GONEUSDT": [(ns("2022-02-01"), ns("2022-04-01"))],
        "LEFTUSDT": [(ns("2025-01-01"), ns("2025-03-01")), (ns("2026-10-01"), ns("2026-12-01"))],
        "NEWUSDT": [(ns("2026-12-01"), None)],
        "OLDUSDT": [(ns("2021-01-01"), ns("2021-09-01"))],
        "STAYUSDT": [(ns("2024-01-01"), None)],
    }
    assert base_problem(frozen, got, edge_ns=ns("2026-11-01")) is None


def test_extend_base_with_no_later_month_is_the_frozen_rows() -> None:
    frozen: dict[str, list[Span]] = {
        "AUSDT": [(ns("2024-01-01"), None)],
        "BUSDT": [(ns("2024-01-01"), ns("2024-02-01"))],
    }
    assert extend_base(frozen, {}, edge_ns=ns("2026-11-01"), last_ns=ns("2026-11-01")) == frozen
    with pytest.raises(ValueError, match="before the edge"):
        extend_base(frozen, {}, edge_ns=ns("2026-11-01"), last_ns=ns("2026-10-01"))
    with pytest.raises(ValueError, match="after the edge"):
        extend_base({"AUSDT": [(ns("2026-12-01"), None)]}, {}, edge_ns=ns("2026-11-01"), last_ns=ns("2027-01-01"))


def test_extend_base_twice_equals_extending_once_and_never_recomputes_a_loaded_month() -> None:
    frozen: dict[str, list[Span]] = {"AUSDT": [(ns("2024-01-01"), None)], "BUSDT": [(ns("2026-11-01"), None)]}
    december: dict[str, list[Span]] = {"AUSDT": [(ns("2024-01-01"), None)], "CUSDT": [(ns("2026-12-01"), None)]}
    first = extend_base(frozen, december, edge_ns=ns("2026-11-01"), last_ns=ns("2026-12-01"))
    assert first == {
        "AUSDT": [(ns("2024-01-01"), None)],
        "BUSDT": [(ns("2026-11-01"), ns("2026-12-01"))],
        "CUSDT": [(ns("2026-12-01"), None)],
    }
    # the January report rewrites December (C was never a member, B was): December stays as loaded
    january: dict[str, list[Span]] = {"AUSDT": [(ns("2024-01-01"), None)], "BUSDT": [(ns("2026-11-01"), None)]}
    second = extend_base(first, january, edge_ns=ns("2026-12-01"), last_ns=ns("2027-01-01"))
    assert second == {
        "AUSDT": [(ns("2024-01-01"), None)],
        "BUSDT": [(ns("2026-11-01"), ns("2026-12-01")), (ns("2027-01-01"), None)],
        "CUSDT": [(ns("2026-12-01"), ns("2027-01-01"))],
    }
    assert base_problem(first, second, edge_ns=ns("2026-12-01")) is None


def test_base_problem_names_a_changed_past() -> None:
    frozen: dict[str, list[Span]] = {
        "AUSDT": [(ns("2024-01-01"), ns("2024-05-01"))],
        "BUSDT": [(ns("2026-01-01"), None)],
    }
    moved = {"AUSDT": [(ns("2024-01-01"), ns("2024-06-01"))], "BUSDT": [(ns("2026-01-01"), None)]}
    problem = base_problem(frozen, moved, edge_ns=ns("2026-11-01"))
    assert problem is not None and "AUSDT" in problem
    closed_early = {"AUSDT": [(ns("2024-01-01"), ns("2024-05-01"))], "BUSDT": [(ns("2026-01-01"), ns("2026-06-01"))]}
    assert "BUSDT" in (base_problem(frozen, closed_early, edge_ns=ns("2026-11-01")) or "")
    missing = {"BUSDT": [(ns("2026-01-01"), None)]}
    assert "AUSDT" in (base_problem(frozen, missing, edge_ns=ns("2026-11-01")) or "")


# ----------------------------------------------------------------------------- the exclusion list


def _ex(symbol: str, from_ns: int = 5) -> Exclusion:
    return Exclusion(symbol, "tradfi", "EQUITY", from_ns, "snapshot", "exchange class")


def test_the_v3_list_must_hold_every_v2_entry_unchanged() -> None:
    v2 = [_ex("AAPLUSDT"), _ex("XAUUSDT")]
    assert exclusions_problem(v2, [*v2, _ex("NEWCOUSDT", 99)]) is None
    assert "XAUUSDT" in (exclusions_problem(v2, [_ex("AAPLUSDT")]) or "")
    assert "AAPLUSDT" in (exclusions_problem(v2, [_ex("AAPLUSDT", 6), _ex("XAUUSDT")]) or "")
    assert "twice" in (exclusions_problem(v2, [*v2, _ex("XAUUSDT")]) or "")


def test_a_cut_member_does_not_come_back_on_a_day_without_a_bar() -> None:
    """The delisted contract: zero bars, then the files end. A missing eve never cuts, and never brings back."""
    spans: list[Span] = [(ns("2025-01-01"), None)]
    zero = frozenset({d("2025-01-10"), d("2025-01-11")})
    gone = frozenset(range(d("2025-01-12"), d("2025-03-31") + 1))
    assert dead_cut(spans, zero_days=zero, missing_days=gone, as_of_day=d("2025-03-31")) == [
        (ns("2025-01-01"), ns("2025-01-11"))
    ]
    # bars again from February 20th: back at the March start, not in February
    back = frozenset(range(d("2025-01-12"), d("2025-02-20")))
    assert dead_cut(spans, zero_days=zero, missing_days=back, as_of_day=d("2025-03-31")) == [
        (ns("2025-01-01"), ns("2025-01-11")),
        (ns("2025-03-01"), None),
    ]
    # a missing eve does not stop a span's own start
    assert (
        dead_cut(spans, zero_days=frozenset(), missing_days=frozenset({d("2024-12-31")}), as_of_day=d("2025-03-31"))
        == spans
    )


def test_the_frozen_v3_list_is_the_pinned_file_and_the_v2_list_plus_later_listings() -> None:
    """The file in the repository is the one pinned in code; every v2 entry is in it unchanged, and what it adds
    are non-crypto products listed after the v2 list was frozen."""
    from pathlib import Path

    from quant_research.catalog.universe_v2 import EXCLUSIONS_FILE, EXCLUSIONS_SHA256, load_exclusions
    from quant_research.catalog.universe_v3 import EXCLUSIONS_FILE_V3, EXCLUSIONS_SHA256_V3

    repo = Path(__file__).resolve().parents[2]
    assert EXCLUSIONS_SHA256_V3 is not None
    v2 = load_exclusions((repo / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256)
    v3 = load_exclusions((repo / EXCLUSIONS_FILE_V3).read_bytes(), sha256=EXCLUSIONS_SHA256_V3)
    assert exclusions_problem(v2, v3) is None
    added = [e for e in v3 if e.symbol not in {x.symbol for x in v2}]
    assert len(v2) == 263 and len(added) == 18
    assert all(e.cls == "tradfi" and e.from_ns >= ns("2026-12-01") for e in added)
