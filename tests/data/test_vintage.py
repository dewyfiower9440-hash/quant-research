"""The record that pins the file versions research reads (task `vintage`, ADR-097): it only grows, a pin never
moves, and a month is pinned only when the caller says it is whole and settled."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from quant_research.data.lake import VINTAGE_RECORD, VintageError, bulk_files
from quant_research.data.vintage import (
    Entry,
    add_pins,
    campaign_problem,
    entry_of,
    file_sha256,
    newest_stamped,
    parse_record,
    plan_pins,
    read_record,
    recorded_problems,
    render_record,
)

DS = "defillama.stablecoins_1d"
V1 = "20261204T101501652831800"
V2 = "20261231T091503391423251"
V3 = "20270105T062001000000000"
UPSTREAM = "20210614T061238000Z"


def _file(root: Path, dataset: str, symbol: str, month: str, version: str, content: bytes = b"x") -> Path:
    path = root / "lake" / dataset / month / f"{symbol}-{month}-{version}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _save(root: Path, entries: list[Entry]) -> None:
    (root / "run").mkdir(exist_ok=True)
    (root / "run" / VINTAGE_RECORD).write_text(render_record(entries), encoding="utf-8")


def _always(_dataset: str, _symbol: str, _month: str) -> bool:
    return True


def _never(_dataset: str, _symbol: str, _month: str) -> bool:
    return False


def test_an_entry_is_read_from_the_file_name() -> None:
    e = entry_of(DS, f"chain-Ethereum-2025-03-{V1}.parquet", 10, "ab")
    assert (e.symbol, e.month, e.version, e.key) == ("chain-Ethereum", "2025-03", V1, (DS, "chain-Ethereum", "2025-03"))
    assert e.path(Path("/r")) == Path(f"/r/lake/{DS}/2025-03/chain-Ethereum-2025-03-{V1}.parquet")
    with pytest.raises(VintageError, match="not a versioned month file"):
        entry_of(DS, "notes.txt", 1, "")


def test_the_record_round_trips_sorted_and_refuses_a_key_twice() -> None:
    a, b = Entry(DS, "ALL", "2025-04", V1, 2, "bb"), Entry(DS, "ALL", "2025-03", V2, 1, "aa")
    text = render_record([a, b])
    assert parse_record(text) == [b, a]
    assert json.loads(text)["format"] == 2 and text.count("\n") == 4  # one entry per line
    assert parse_record(render_record([])) == []
    with pytest.raises(VintageError, match="twice"):
        render_record([a, Entry(DS, "ALL", "2025-04", V2, 2, "cc")])


def test_a_pin_is_added_once_and_never_moved() -> None:
    old = Entry(DS, "ALL", "2025-03", V1, 1, "aa")
    moved = Entry(DS, "ALL", "2025-03", V2, 9, "zz")
    new = Entry(DS, "ALL", "2025-04", V2, 2, "bb")
    record, added = add_pins([old], [moved, new])
    assert record == [old, new] and added == [new]
    assert add_pins(record, [moved, new]) == (record, [])


def test_only_fetch_stamped_months_are_listed_at_their_newest_version(tmp_path: Path) -> None:
    _file(tmp_path, DS, "ALL", "2025-03", V1)
    _file(tmp_path, DS, "ALL", "2025-03", V2, b"xy")
    _file(tmp_path, DS, "coin-USDT", "2025-03", V1)
    _file(tmp_path, DS, "ALL", "2025-04", V1)
    _file(tmp_path, "binance.um.bulk.klines_1m", "BTCUSDT", "2025-03", UPSTREAM)
    _file(tmp_path, "coinbase.candles_1m", "BTC-USD", "2025-03", V1)
    (tmp_path / "lake" / DS / "notes").mkdir()
    found = newest_stamped(tmp_path)
    assert [(e.dataset, e.symbol, e.month, e.version, e.size) for e in found] == [
        ("coinbase.candles_1m", "BTC-USD", "2025-03", V1, 1),
        (DS, "ALL", "2025-03", V2, 2),
        (DS, "coin-USDT", "2025-03", V1, 1),
        (DS, "ALL", "2025-04", V1, 1),
    ]
    assert [e.key for e in newest_stamped(tmp_path, [DS, "no.such"], ["2025-04"])] == [(DS, "ALL", "2025-04")]
    assert newest_stamped(tmp_path / "nowhere") == []


def test_a_month_that_is_not_whole_yet_is_not_pinned_and_the_completed_one_is(tmp_path: Path) -> None:
    """The review's second and third case: a month first written with days missing (a fetch the day before it ended,
    a Bybit month merged day by day) must not be pinned as it is; the version that completes it is the one pinned."""
    _file(tmp_path, DS, "ALL", "2026-12", V2, b"partial")
    plan = plan_pins(tmp_path, [], _never)
    assert plan.added == [] and plan.record == [] and [e.key for e in plan.waiting] == [(DS, "ALL", "2026-12")]
    whole = _file(tmp_path, DS, "ALL", "2026-12", V3, b"whole month")
    plan = plan_pins(tmp_path, [], _always)
    assert plan.added == [Entry(DS, "ALL", "2026-12", V3, 11, file_sha256(whole))] and plan.waiting == []
    _save(tmp_path, plan.record)
    assert bulk_files(tmp_path, DS, ["ALL"], ["2026-12"]) == [whole]


def test_a_revision_after_the_pin_is_not_read_and_not_pinned(tmp_path: Path) -> None:
    pinned = _file(tmp_path, DS, "ALL", "2025-03", V1)
    plan = plan_pins(tmp_path, [], _always)
    _save(tmp_path, plan.record)
    _file(tmp_path, DS, "ALL", "2025-03", V3, b"revised")
    again = plan_pins(tmp_path, read_record(tmp_path), _always)
    assert again.added == [] and again.problems == [] and again.record == plan.record
    assert bulk_files(tmp_path, DS, ["ALL"], ["2025-03"]) == [pinned]


def test_a_pinned_file_that_changed_stops_every_addition(tmp_path: Path) -> None:
    path = _file(tmp_path, DS, "ALL", "2025-03", V1, b"abc")
    record = plan_pins(tmp_path, [], _always).record
    _file(tmp_path, DS, "ALL", "2025-04", V1)
    path.write_bytes(b"abd")  # same size, other bytes
    plan = plan_pins(tmp_path, record, _always)
    assert plan.added == [] and plan.record == record
    assert plan.problems == [f"{DS} ALL 2025-03: version {V1} has another sha256 than the recorded one"]
    assert recorded_problems(tmp_path, record, hashed=False) == []  # the quick check reads sizes only
    path.write_bytes(b"abcd")
    assert "had size 3, now 4" in recorded_problems(tmp_path, record, hashed=False)[0]
    path.unlink()
    assert "is no longer there" in plan_pins(tmp_path, record, _always).problems[0]


def test_a_campaign_waits_for_the_months_it_reads_and_not_for_the_growing_one(tmp_path: Path) -> None:
    """The review's first case: the joint calendar's research windows hold the running month, which every daily
    fetch rewrites. That must not stop a campaign, which reads w1 / w2 only; an unpinned month it does read must."""
    months = ["2025-03", "2025-04"]
    assert campaign_problem(tmp_path, {DS: ["ALL"]}, months) is None  # nothing fetch-stamped to read
    _file(tmp_path, DS, "ALL", "2025-03", V1)
    _file(tmp_path, "other.source_1d", "X", "2025-03", V1)  # a dataset the campaign does not read
    # review: a series of the same dataset no panel reads (a coin that fell out of the fetched top) can never be
    # pinned once it is no longer fetched; it must not stop the campaign. Asked for every symbol, it does.
    _file(tmp_path, DS, "coin-FDUSD", "2025-03", V1)
    assert "2 file(s)" in str(campaign_problem(tmp_path, {DS: None}, months))
    assert campaign_problem(tmp_path, {DS: ["ALL"]}, months) == (
        f"1 file(s) the campaign reads are not pinned yet, first: {DS} ALL 2025-03"
    )
    _save(tmp_path, plan_pins(tmp_path, [], lambda d, _s, _m: d == DS).record)
    assert campaign_problem(tmp_path, {DS: ["ALL"]}, months) is None
    _file(tmp_path, DS, "ALL", "2027-01", V3)
    _file(tmp_path, DS, "ALL", "2027-01", "20270106T062001000000000")  # the next day's fetch of the running month
    assert campaign_problem(tmp_path, {DS: ["ALL"]}, months) is None
    _file(tmp_path, DS, "ALL", "2025-03", V3, b"revised")  # a revision of the pinned month: still fine
    assert campaign_problem(tmp_path, {DS: ["ALL"]}, months) is None
    (tmp_path / "lake" / DS / "2025-03" / f"ALL-2025-03-{V1}.parquet").write_bytes(b"xx")
    assert "1 pinned file(s) changed" in str(campaign_problem(tmp_path, {DS: ["ALL"]}, months))
    (tmp_path / "run" / VINTAGE_RECORD).write_text("{", encoding="utf-8")
    assert "no readable vintage record" in str(campaign_problem(tmp_path, {DS: ["ALL"]}, months))
