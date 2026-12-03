"""Which Upbit markets the seconds candles follow (user decision 7, 2026-12-03): the fixed majors plus appended
markets that stay once they are in, ten at most, and a state file the collector outside the repository still reads."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import structlog

from quant_research.d0 import store
from quant_research.d0.jobs import UPBIT_FIXED, UPBIT_SEEN_WINDOW, UPBIT_TOP_N, Run, job_upbit_sec, rank_upbit_top
from quant_research.d0.jobs import select_upbit_targets as select
from quant_research.d0.net import Fetcher, Guard

FIXED = list(UPBIT_FIXED)
ALTS = [f"KRW-A{i:02d}" for i in range(20)]  # twenty other markets
LISTED = {*FIXED, *ALTS}


def as_state(raw: dict[str, object]) -> dict[str, store.Json]:
    """A state as it comes back from its file (whatever a hand or an older program wrote into it)."""
    loaded: dict[str, store.Json] = json.loads(json.dumps(raw))
    return loaded


def names(state: dict[str, store.Json], key: str) -> list[str]:
    value = state[key]
    assert isinstance(value, list)
    return [str(m) for m in value]


def test_the_registered_numbers() -> None:
    assert UPBIT_FIXED == ("KRW-BTC", "KRW-ETH", "KRW-XRP", "KRW-SOL", "KRW-USDT", "KRW-DOGE")
    assert (UPBIT_TOP_N, UPBIT_SEEN_WINDOW) == (10, 7)


def test_fixed_markets_are_followed_even_when_they_rank_last() -> None:
    ranked = [*ALTS, *FIXED]  # every fixed market below twenty others
    state = select(None, ranked, LISTED)
    assert set(FIXED) <= set(names(state, "markets"))
    assert names(state, "fixed") == FIXED
    assert names(state, "sticky") == ALTS[:4]
    assert len(names(state, "markets")) == 10


def test_markets_are_listed_in_the_order_of_today_s_traded_value() -> None:
    ranked = ["KRW-A00", "KRW-XRP", "KRW-BTC", "KRW-A01", *FIXED[1:2], *FIXED[3:], *ALTS[2:]]
    state = select(None, ranked, LISTED)
    assert names(state, "markets")[:4] == ["KRW-A00", "KRW-XRP", "KRW-BTC", "KRW-A01"]
    assert names(state, "markets") == sorted(names(state, "markets"), key=ranked.index)


def test_an_appended_market_stays_when_it_falls_out_of_the_ranking() -> None:
    first = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED)
    assert names(first, "sticky") == ALTS[:4]
    later = first
    for _ in range(30):  # a month in which four other markets lead every day
        later = select(later, [*ALTS[10:14], *FIXED, *ALTS[14:], *ALTS[:10]], LISTED)
    assert names(later, "sticky") == ALTS[:4]
    assert set(names(later, "markets")) == {*FIXED, *ALTS[:4]}


def test_never_more_than_the_budget(tmp_path: Path) -> None:
    state: dict[str, store.Json] | None = None
    for day in range(40):
        ranked = [*ALTS[day % 20 :], *ALTS[: day % 20], *FIXED]
        state = select(state, ranked, LISTED)
        assert len(names(state, "markets")) <= UPBIT_TOP_N
        assert len(names(state, "sticky")) <= UPBIT_TOP_N - len(FIXED)
        assert len(set(names(state, "markets"))) == len(names(state, "markets"))


def test_a_free_slot_goes_to_the_market_seen_most_often_not_to_today_s_leader() -> None:
    # three slots are taken; over six earlier days A05 was in the top ten every day, A06 never
    quiet = [*FIXED, *ALTS[:3], "KRW-A05", *ALTS[10:]]
    prev: dict[str, store.Json] = {
        "markets": [*FIXED, *ALTS[:3]],
        "sticky": [*ALTS[:3]],
        "seen": [[*quiet[:10]] for _ in range(6)],
    }
    today = ["KRW-A06", *FIXED, *ALTS[:3], *ALTS[10:], "KRW-A05"]  # A06 leads today, A05 is far down
    state = select(prev, today, LISTED)
    assert names(state, "sticky") == [*ALTS[:3], "KRW-A05"]


def test_ties_go_to_today_s_better_rank_then_to_the_name() -> None:
    prev: dict[str, store.Json] = {"markets": [*FIXED, *ALTS[:3]], "sticky": [*ALTS[:3]], "seen": []}
    state = select(prev, ["KRW-A09", "KRW-A08", *FIXED, *ALTS[:3]], LISTED)  # both seen once, A09 ranks first
    assert names(state, "sticky")[-1] == "KRW-A09"
    unranked: dict[str, store.Json] = {
        "markets": [*FIXED, *ALTS[:3]],
        "sticky": [*ALTS[:3]],
        "seen": [["KRW-A09", "KRW-A08"]],
    }
    state = select(unranked, [*FIXED, *ALTS[:3]], LISTED, window=2)  # neither ranks today: the name decides
    assert names(state, "sticky")[-1] == "KRW-A08"


def test_history_keeps_only_the_last_window() -> None:
    state: dict[str, store.Json] | None = None
    for day in range(12):
        state = select(state, [f"KRW-A{day:02d}", *FIXED, *ALTS], LISTED)
    assert state is not None
    seen = state["seen"]
    assert isinstance(seen, list)
    assert len(seen) == UPBIT_SEEN_WINDOW
    assert [day[0] for day in seen if isinstance(day, list)] == [f"KRW-A{d:02d}" for d in range(5, 12)]


def test_a_state_of_the_old_collector_seeds_the_appended_slots() -> None:
    old: dict[str, store.Json] = {
        "markets": ["KRW-A07", "KRW-BTC", "KRW-A03", "KRW-ETH", "KRW-A11", "KRW-A02", "KRW-A15", "KRW-XRP"],
        "at_ns": 1,
    }
    state = select(old, [*ALTS, *FIXED], LISTED)  # today's ranking would pick A00..A03
    assert names(state, "sticky") == ["KRW-A07", "KRW-A03", "KRW-A11", "KRW-A02"]  # its first four non-fixed
    assert "KRW-A15" not in names(state, "markets")  # what does not fit the budget is no longer followed
    assert set(FIXED) <= set(names(state, "markets"))


def test_one_ranking_without_an_appended_market_keeps_its_slot() -> None:
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED)
    listed = LISTED - {"KRW-A01"}
    state = select(prev, [*ALTS[4:], *FIXED, "KRW-A00", "KRW-A02", "KRW-A03"], listed)
    assert names(state, "sticky") == ALTS[:4]  # the slot is kept, nobody takes it
    assert state["absent"] == {"KRW-A01": 1}
    assert names(state, "delisted") == []
    assert "KRW-A01" not in names(state, "markets")  # a market that is away now is not asked for
    assert len(names(state, "markets")) == 9


def test_two_rankings_in_a_row_without_an_appended_market_give_its_slot_back() -> None:
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED)
    listed = LISTED - {"KRW-A01"}
    ranked = [*ALTS[4:], *FIXED, "KRW-A00", "KRW-A02", "KRW-A03"]
    state = select(select(prev, ranked, listed), ranked, listed)
    assert "KRW-A01" not in names(state, "sticky")
    assert names(state, "delisted") == ["KRW-A01"]
    assert state["absent"] == {}
    assert names(state, "sticky")[:3] == ["KRW-A00", "KRW-A02", "KRW-A03"]
    assert len(names(state, "sticky")) == 4  # the freed slot was appended again
    again = select(state, ranked, listed)
    assert names(again, "delisted") == ["KRW-A01"]  # recorded once


def test_a_market_that_comes_back_starts_counting_from_zero() -> None:
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED)
    ranked = [*ALTS[:4], *FIXED, *ALTS[4:]]
    away = LISTED - {"KRW-A01"}
    state = select(prev, ranked, away)  # away once
    state = select(state, ranked, LISTED)  # back
    assert state["absent"] == {}
    assert "KRW-A01" in names(state, "markets")
    state = select(state, ranked, away)  # away once more: one again, not two
    assert state["absent"] == {"KRW-A01": 1}
    assert names(state, "sticky") == ALTS[:4]
    assert names(state, "delisted") == []


def test_a_partial_market_list_does_not_reshuffle_the_appended_slots() -> None:
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED)
    partial = {"KRW-BTC", "KRW-A10", "KRW-A11"}  # one broken answer
    state = select(prev, ["KRW-A10", "KRW-A11", "KRW-BTC"], partial)
    assert names(state, "sticky") == ALTS[:4]
    assert names(state, "markets") == ["KRW-BTC"]  # only what is listed is asked for in this run
    back = select(state, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED)
    assert names(back, "sticky") == ALTS[:4]
    assert back["absent"] == {}
    assert set(names(back, "markets")) == {*FIXED, *ALTS[:4]}


def test_two_rankings_on_the_same_day_count_as_one_absence() -> None:
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED, day="2026-12-03")
    away = LISTED - {"KRW-A01"}
    ranked = [*ALTS[4:], *FIXED, "KRW-A00", "KRW-A02", "KRW-A03"]
    first = select(prev, ranked, away, day="2026-12-04")
    assert (first["absent"], first["absent_day"]) == ({"KRW-A01": 1}, "2026-12-04")
    again = select(first, ranked, away, day="2026-12-04")  # a manual run, or a delayed task before the timed one
    assert (again["absent"], again["absent_day"]) == ({"KRW-A01": 1}, "2026-12-04")
    assert names(again, "sticky") == ALTS[:4]
    assert names(again, "delisted") == []
    third = select(again, ranked, away, day="2026-12-04")
    assert names(third, "sticky") == ALTS[:4]  # however often the day is ranked
    next_day = select(third, ranked, away, day="2026-12-05")
    assert names(next_day, "delisted") == ["KRW-A01"]  # the second day without it frees the slot
    assert next_day["absent_day"] == "2026-12-05"


def test_a_market_first_missing_in_a_repeated_ranking_is_counted_from_the_next_day() -> None:
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED, day="2026-12-04")
    away = LISTED - {"KRW-A02"}
    ranked = [*ALTS[:4], *FIXED, *ALTS[4:]]
    same_day = select(prev, ranked, away, day="2026-12-04")
    assert same_day["absent"] == {}  # the day was counted already: nothing is added
    assert "KRW-A02" not in names(same_day, "markets")  # but it is not asked for while it is away
    assert names(same_day, "sticky") == ALTS[:4]
    assert select(same_day, ranked, away, day="2026-12-05")["absent"] == {"KRW-A02": 1}


def test_a_return_on_a_counted_day_still_resets_the_count() -> None:
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED, day="2026-12-03")
    ranked = [*ALTS[:4], *FIXED, *ALTS[4:]]
    away = select(prev, ranked, LISTED - {"KRW-A01"}, day="2026-12-04")
    back = select(away, ranked, LISTED, day="2026-12-04")
    assert back["absent"] == {}
    assert "KRW-A01" in names(back, "markets")


HOUR_NS = 3_600 * 10**9
DEC4_2350_NS = (1_796_428_800 - 600) * 10**9  # 2026-12-03T23:50Z
DEC4_0017_NS = (1_796_428_800 + 17 * 60) * 10**9  # 2026-12-04T00:17Z, 27 minutes later


def test_a_late_daily_run_and_the_timed_run_after_it_count_one_absence() -> None:
    """docs/d0.md open item (integration 1): the PC was off at 00:17 UTC, the missed 1d ran late at 23:50 and the
    timed one at 00:17 the next day. Two UTC days, 27 minutes apart: one short outage of the market list must not
    free a slot. An absence counts only when 12 hours have passed since the last counted ranking."""
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED, day="2026-12-02", now_ns=DEC4_2350_NS - 24 * HOUR_NS)
    away = LISTED - {"KRW-A01"}
    ranked = [*ALTS[4:], *FIXED, "KRW-A00", "KRW-A02", "KRW-A03"]
    late = select(prev, ranked, away, day="2026-12-03", now_ns=DEC4_2350_NS)
    assert late["absent"] == {"KRW-A01": 1}
    timed = select(late, ranked, away, day="2026-12-04", now_ns=DEC4_0017_NS)
    assert timed["absent"] == {"KRW-A01": 1}  # 27 minutes: not counted again
    assert names(timed, "sticky") == ALTS[:4] and names(timed, "delisted") == []
    assert timed["absent_at_ns"] == DEC4_2350_NS  # the last counted ranking is still the late one
    half_day = select(timed, ranked, away, day="2026-12-04", now_ns=DEC4_2350_NS + 12 * HOUR_NS)
    assert names(half_day, "delisted") == ["KRW-A01"]  # 12 hours after the counted one: the second absence


def test_a_state_without_the_counted_time_falls_back_to_the_day_rule() -> None:
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED, day="2026-12-03")
    away = LISTED - {"KRW-A01"}
    ranked = [*ALTS[4:], *FIXED]
    old = {k: v for k, v in select(prev, ranked, away, day="2026-12-04").items() if k != "absent_at_ns"}
    assert old["absent"] == {"KRW-A01": 1}
    same_day = select(old, ranked, away, day="2026-12-04", now_ns=DEC4_0017_NS)
    assert same_day["absent"] == {"KRW-A01": 1}  # the day was counted already
    assert same_day["absent_at_ns"] is None  # nothing counted: no time to record
    next_day = select(old, ranked, away, day="2026-12-05", now_ns=DEC4_0017_NS + 24 * HOUR_NS)
    assert names(next_day, "delisted") == ["KRW-A01"]


def test_without_a_day_every_ranking_counts() -> None:
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED)
    away = LISTED - {"KRW-A01"}
    state = select(select(prev, [*ALTS[4:], *FIXED], away), [*ALTS[4:], *FIXED], away)
    assert names(state, "delisted") == ["KRW-A01"]
    assert state["absent_day"] is None


def test_a_malformed_absence_count_is_read_as_zero() -> None:
    prev = select(None, [*ALTS[:4], *FIXED, *ALTS[4:]], LISTED)
    counts: list[object] = ["x", ["KRW-A01"], {"KRW-A01": "many"}, {"KRW-A01": None}]
    for bad in counts:
        state = select(as_state({**prev, "absent": bad}), [*ALTS[4:], *FIXED], LISTED - {"KRW-A01"})
        assert state["absent"] == {"KRW-A01": 1}, bad


def test_market_names_that_are_not_krw_upper_case_alphanumerics_are_ignored() -> None:
    bad = ["KRW-/../../x", "KRW-a00", "KRW-", "krw-BTC", "BTC-ETH", "KRW-A B", "KRW-A.B", "KRW-A00\n", ""]
    old = as_state({"markets": [*bad, "KRW-A07", "KRW-BTC"], "at_ns": 1})
    state = select(old, [*ALTS, *FIXED], LISTED)
    assert names(state, "sticky")[0] == "KRW-A07"  # the only valid non-fixed name of the old state
    assert not set(bad) & {*names(state, "markets"), *names(state, "sticky")}
    hand_edited = as_state({"sticky": [*bad, "KRW-A07", "KRW-A07"], "seen": [bad], "delisted": bad})
    state = select(hand_edited, [*ALTS, *FIXED], LISTED)
    assert names(state, "sticky")[0] == "KRW-A07"
    assert names(state, "sticky").count("KRW-A07") == 1  # and a repeated name takes one slot
    assert names(state, "delisted") == []
    assert state["seen"] == [[], [*ALTS[:10]]]


def test_a_fixed_market_that_is_not_listed_is_skipped_but_stays_fixed() -> None:
    listed = LISTED - {"KRW-DOGE"}
    state = select(None, [*ALTS, *FIXED[:5]], listed)
    assert "KRW-DOGE" not in names(state, "markets")
    assert names(state, "fixed") == FIXED
    assert len(names(state, "sticky")) == 4  # its slot is not handed to an appended market
    back = select(state, [*ALTS, *FIXED], LISTED)
    assert "KRW-DOGE" in names(back, "markets")


def test_a_malformed_state_is_read_as_no_state() -> None:
    bad: dict[str, store.Json] = {"markets": "KRW-BTC", "sticky": 3, "seen": {"a": 1}, "delisted": None}
    state = select(bad, [*ALTS, *FIXED], LISTED)
    assert names(state, "sticky") == ALTS[:4]
    assert names(state, "delisted") == []


def test_the_state_survives_a_round_trip_and_old_readers_find_their_keys(tmp_path: Path) -> None:
    state = select(None, [*ALTS, *FIXED], LISTED)
    store.save_state(tmp_path, "upbit-top", {**state, "at_ns": 5})
    raw = json.loads((tmp_path / "_state" / "upbit-top.json").read_text(encoding="utf-8"))
    assert isinstance(raw["markets"], list)  # what the collector outside the repository reads
    assert all(isinstance(m, str) for m in raw["markets"])
    assert raw["at_ns"] == 5
    loaded = store.load_state(tmp_path, "upbit-top")
    assert loaded is not None
    assert select(loaded, [*ALTS, *FIXED], LISTED)["sticky"] == state["sticky"]


class Clock:
    def __init__(self) -> None:
        self.t = 1_764_547_200 * 10**9

    def now_ns(self) -> int:
        self.t += 1_000_000
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += int(seconds * 1e9)


def fetcher(root: Path, listed: list[str], value: dict[str, float]) -> tuple[Fetcher, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path == "/v1/market/all":
            return httpx.Response(200, json=[{"market": m} for m in listed])
        if req.url.path == "/v1/ticker":
            asked = req.url.params["markets"].split(",")
            return httpx.Response(200, json=[{"market": m, "acc_trade_price_24h": value[m]} for m in asked])
        if req.url.path == "/fapi/v1/time":
            return httpx.Response(200, json={"serverTime": clock.t // 1_000_000})
        return httpx.Response(200, json=[])

    clock = Clock()
    client = httpx.Client(transport=httpx.MockTransport(handle))
    return Fetcher(client=client, guard=Guard(root, clock), clock=clock, jitter=lambda: 0.0), seen


def test_ranking_saves_the_new_state_and_returns_the_markets(tmp_path: Path) -> None:
    listed = [*FIXED, *ALTS, "BTC-ETH"]
    value = {m: float(100 - i) for i, m in enumerate([*ALTS, *FIXED])}
    f, _ = fetcher(tmp_path, listed, value)
    got = rank_upbit_top(Run(root=tmp_path, fetcher=f, job="1d"))
    state = store.load_state(tmp_path, "upbit-top")
    assert state is not None
    assert got == names(state, "markets")
    assert set(got) == {*FIXED, *ALTS[:4]}
    assert isinstance(state["at_ns"], int)


def test_a_market_name_from_the_exchange_that_could_leave_the_state_folder_is_never_used(tmp_path: Path) -> None:
    evil = ["KRW-/../../../x", "KRW-..", "KRW-a", "KRW-A:B"]
    value = {m: float(100 - i) for i, m in enumerate([*ALTS, *FIXED])}
    f, seen = fetcher(tmp_path / "root", [*evil, *FIXED, *ALTS], {**value, **dict.fromkeys(evil, 1e12)})
    run = Run(root=tmp_path / "root", fetcher=f, job="1d")
    got = rank_upbit_top(run)
    assert not set(evil) & set(got)
    asked = ",".join(r.url.params["markets"] for r in seen if r.url.path == "/v1/ticker")
    assert not [m for m in evil if m in asked.split(",")]
    job_upbit_sec(run, max_requests=50, max_empty=1)
    files = sorted(p.name for p in (tmp_path / "root" / "_state").glob("upbit-sec-*.json"))
    assert files == sorted(f"upbit-sec-{m}.json" for m in got)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["root"]  # nothing was written outside the root


def test_the_ranking_records_its_utc_day_so_a_second_run_that_day_adds_no_absence(tmp_path: Path) -> None:
    value = {m: float(100 - i) for i, m in enumerate([*ALTS, *FIXED])}
    f, _ = fetcher(tmp_path, [*FIXED, *ALTS], value)
    rank_upbit_top(Run(root=tmp_path, fetcher=f, job="1d"))
    f, _ = fetcher(tmp_path, [m for m in [*FIXED, *ALTS] if m != "KRW-A01"], value)  # A01 is away, same clock day
    for _run in range(3):
        rank_upbit_top(Run(root=tmp_path, fetcher=f, job="1d"))
    state = store.load_state(tmp_path, "upbit-top")
    assert state is not None
    assert state["absent_day"] == "2025-12-01"  # the mock clock's day
    assert state["absent"] == {}  # the first ranking of the day had counted it present
    assert "KRW-A01" in names(state, "sticky")
    assert names(state, "delisted") == []


def test_market_names_dropped_by_the_filter_are_counted_in_a_warning(tmp_path: Path) -> None:
    value = {m: float(100 - i) for i, m in enumerate([*ALTS, *FIXED])}
    odd = ["KRW-a", "KRW-A.B", "KRW-/../x", "KRW-a", "BTC-ETH"]  # three distinct KRW names D0 will not follow
    f, _ = fetcher(tmp_path, [*odd, *FIXED, *ALTS], value)
    with structlog.testing.capture_logs() as logs:
        rank_upbit_top(Run(root=tmp_path, fetcher=f, job="1d"))
    dropped = [e for e in logs if e["event"] == "d0.upbit_names_dropped"]
    assert dropped == [{"event": "d0.upbit_names_dropped", "log_level": "warning", "n": 3, "kept": 26}]
    assert not [e for e in logs if any(name in str(e) for name in odd[:3])]  # the count only, never the text


def test_a_clean_market_list_logs_no_dropped_names(tmp_path: Path) -> None:
    value = {m: float(100 - i) for i, m in enumerate([*ALTS, *FIXED])}
    f, _ = fetcher(tmp_path, [*FIXED, *ALTS, "BTC-ETH"], value)  # a non-KRW market is not a dropped KRW name
    with structlog.testing.capture_logs() as logs:
        rank_upbit_top(Run(root=tmp_path, fetcher=f, job="1d"))
    assert not [e for e in logs if e["event"] == "d0.upbit_names_dropped"]


def test_a_hand_edited_state_cannot_name_a_file_outside_the_state_folder(tmp_path: Path) -> None:
    root = tmp_path / "root"
    store.save_state(root, "upbit-top", {"markets": ["KRW-/../../../x", "KRW-BTC"], "at_ns": 5})
    f, seen = fetcher(root, [*LISTED], {})
    job_upbit_sec(Run(root=root, fetcher=f, job="upbit-sec"), max_requests=10, max_empty=1)
    assert {r.url.params["market"] for r in seen if r.url.path == "/v1/candles/seconds"} == {"KRW-BTC"}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["root"]


def test_an_exchange_answer_without_markets_keeps_the_state(tmp_path: Path) -> None:
    before = select(None, [*ALTS, *FIXED], LISTED)
    store.save_state(tmp_path, "upbit-top", {**before, "at_ns": 5})
    f, seen = fetcher(tmp_path, [], {})
    got = rank_upbit_top(Run(root=tmp_path, fetcher=f, job="1d"))
    assert got == names(before, "markets")
    assert store.load_state(tmp_path, "upbit-top") == {**before, "at_ns": 5}
    assert [r.url.path for r in seen] == ["/v1/market/all"]  # no ticker call for an empty list


def test_the_seconds_job_follows_the_saved_markets(tmp_path: Path) -> None:
    state = select(None, [*ALTS, *FIXED], LISTED)
    store.save_state(tmp_path, "upbit-top", {**state, "at_ns": 5})
    f, seen = fetcher(tmp_path, [*LISTED], {})
    # new cursors have nothing to increment; one empty backfill page per market ends its backfill (max_empty=1)
    job_upbit_sec(Run(root=tmp_path, fetcher=f, job="upbit-sec"), max_requests=50, max_empty=1)
    asked = {r.url.params["market"] for r in seen if r.url.path == "/v1/candles/seconds"}
    assert asked == set(names(state, "markets"))
    assert not [r for r in seen if r.url.path in ("/v1/market/all", "/v1/ticker")]  # the state was enough
