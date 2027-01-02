"""v2.2 B4 tier T7: key-less external sources (Fear & Greed, Coin Metrics Community, Deribit DVOL), no network."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

import httpx
import polars as pl
import pytest

from quant_research.bulk.external import (
    ANNOUNCEMENT_KEYS,
    ANNOUNCEMENTS_DATASET,
    BYBIT_FLOW_DATASET,
    COINALYZE_PACE_S,
    COINALYZE_REDACT_CHARS,
    COINMETRICS_DATASET,
    COINMETRICS_METRICS,
    DVOL_DATASET,
    FNG_DATASET,
    DeribitKind,
    ExternalSourceError,
    RateLimitedError,
    aggregate_deribit_hours,
    bybit_day_url,
    bybit_listed_days,
    bybit_month_key,
    bybit_month_plan,
    classify_title,
    coinalyze_symbol,
    covers_month,
    fetch_bybit_day,
    fetch_bybit_listing,
    fetch_coinalyze_daily,
    fetch_coinbase,
    fetch_coinmetrics,
    fetch_deribit_funding,
    fetch_deribit_hours,
    fetch_deribit_trades,
    fetch_dvol,
    fetch_fng,
    fetch_upbit_notices,
    fetched_at,
    lake_symbol,
    month_done,
    month_is_complete,
    month_windows,
    note_fetched,
    parse_binance_cms,
    parse_bitget_announcements,
    parse_coinalyze_liquidations,
    parse_coinmetrics,
    parse_deribit_funding,
    parse_deribit_realized_vol,
    parse_deribit_trades,
    parse_dvol,
    parse_fng,
    parse_stablecoin_chart,
    parse_stablecoin_list,
    parse_upbit_notices,
    write_monthly,
)
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog
from quant_research.d0.keys import Secret
from quant_research.data.lake import bulk_files, load_dataset, read_lake_file

DAY_S = 86_400
JAN1 = 1_735_689_600  # 2025-01-01T00:00Z
HOUR_MS = 3_600_000


def _fng_body(days: int, start: int = JAN1) -> dict[str, object]:
    data = [
        {"value": str(40 + d), "value_classification": "Fear", "timestamp": str(start + d * DAY_S)}
        for d in reversed(range(days))  # the API lists the newest first
    ]
    return {"name": "Fear and Greed Index", "data": data}


def _json(body: object) -> httpx.Response:
    return httpx.Response(200, content=json.dumps(body).encode())


def test_fear_and_greed_parses_newest_first_into_sorted_days() -> None:
    frame = parse_fng(_fng_body(3))
    assert frame["event_ns"].to_list() == [(JAN1 + d * DAY_S) * 10**9 for d in range(3)]
    assert frame["value"].to_list() == [40.0, 41.0, 42.0]
    with pytest.raises(ExternalSourceError, match="list"):
        parse_fng({"data": "oops"})


def test_coinmetrics_follows_the_page_token_and_keeps_missing_metrics_null() -> None:
    pages = [
        {
            "data": [{"asset": "btc", "time": "2025-01-01T00:00:00.000000000Z", "PriceUSD": "94000.5", "TxCnt": "1"}],
            "next_page_token": "p2",
        },
        {"data": [{"asset": "eth", "time": "2025-01-01T00:00:00.000000000Z", "PriceUSD": "3300.1"}]},
    ]
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.url.params.get("next_page_token")
        seen.append(token)
        return _json(pages[0 if token is None else 1])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        frame = fetch_coinmetrics(client, ["BTC", "ETH"], start="2025-01-01")
    assert seen == [None, "p2"]
    assert frame["symbol"].to_list() == ["BTC", "ETH"]
    assert frame["PriceUSD"].to_list() == [94000.5, 3300.1]
    assert frame["CapMVRVCur"].to_list() == [None, None] and frame["TxCnt"].to_list() == [1.0, None]


def test_dvol_pages_backwards_until_the_start_and_drops_duplicates() -> None:
    start_ms, end_ms = JAN1 * 1000, JAN1 * 1000 + 5 * HOUR_MS

    def candles(lo: int, hi: int) -> list[list[float]]:
        return [[float(t), 50.0, 51.0, 49.0, 50.5] for t in range(hi, lo - 1, -HOUR_MS)]  # newest first

    def handler(request: httpx.Request) -> httpx.Response:
        end = int(request.url.params["end_timestamp"])
        if end == end_ms:
            return _json(
                {"result": {"data": candles(end_ms - 2 * HOUR_MS, end_ms), "continuation": end_ms - 2 * HOUR_MS}}
            )
        return _json({"result": {"data": candles(start_ms, end), "continuation": None}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        frame = fetch_dvol(client, "btc", start_ms=start_ms, end_ms=end_ms)
    # 6 candles once each; the one starting at end_ms has not closed yet and is dropped
    assert frame["event_ns"].to_list() == [(start_ms + k * HOUR_MS) * 10**6 for k in range(5)]
    with pytest.raises(ExternalSourceError, match="5"):
        parse_dvol({"result": {"data": [[1, 2, 3]], "continuation": None}})


def test_monthly_files_are_written_once_and_again_only_when_a_month_changes(tmp_path: Path) -> None:
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    data = tmp_path / "data"
    try:
        for ds in (FNG_DATASET, COINMETRICS_DATASET, DVOL_DATASET):
            assert catalog.seal(ds).epoch == 2  # sealed with the bulk windows (ADR-040)
        assert catalog.lag_ns(FNG_DATASET) >= DAY_S * 10**9  # undocumented publication: a conservative lag

        def handler(request: httpx.Request) -> httpx.Response:
            return _json(_fng_body(40))  # 31 January days + 9 February days

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            frame = fetch_fng(client)

        def write(rows: pl.DataFrame, fetched_ns: int) -> int:
            return write_monthly(
                rows,
                data_root=data,
                catalog=catalog,
                dataset_id=FNG_DATASET,
                symbol="MARKET",
                source_url="u",
                fetched_ns=fetched_ns,
            )

        assert write(frame, 1) == 2
        assert write(frame, 2 * 10**9) == 0  # unchanged
        assert write(parse_fng(_fng_body(41)), 3 * 10**9) == 1  # one more February day: only February again
        newest = bulk_files(data, FNG_DATASET, ["MARKET"], ["2025-01", "2025-02"])  # newest version per month
        assert sum(read_lake_file(f).height for f in newest) == 41
        assert load_dataset(data, FNG_DATASET).height == 41  # B4 review 8: the newest version per month only
        rows = catalog.conn.execute(
            "select month from bulk_file where dataset_id = ? order by fetched_ns", (FNG_DATASET,)
        )
        assert [r[0] for r in rows] == ["2025-01", "2025-02", "2025-02"]
    finally:
        catalog.close()


def _fng_rows(days: range, value: float = 50.0) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "event_ns": [(JAN1 + d * DAY_S) * 10**9 for d in days],
            "value": [value] * len(days),
            "label": ["Neutral"] * len(days),
        }
    )


def test_a_partial_refetch_merges_into_the_month_instead_of_replacing_it(tmp_path: Path) -> None:
    """B4 review 2: a refetch that starts mid-month (or a source that drops a row) wrote a shorter month whose
    newest version hid the earlier days. The new rows are merged over the previous version (new values win)."""
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    data = tmp_path / "data"
    try:

        def write(rows: pl.DataFrame, fetched_ns: int) -> int:
            return write_monthly(
                rows,
                data_root=data,
                catalog=catalog,
                dataset_id=FNG_DATASET,
                symbol="MARKET",
                source_url="u",
                fetched_ns=fetched_ns,
            )

        assert write(_fng_rows(range(31)), 1) == 1
        assert write(_fng_rows(range(14, 31)), 2) == 0  # the same values: nothing new
        assert write(_fng_rows(range(14, 31), value=60.0), 3) == 1
        (newest,) = bulk_files(data, FNG_DATASET, ["MARKET"], ["2025-01"])
        month = read_lake_file(newest).sort("event_ns")
        assert month.height == 31  # the first 14 days are kept
        assert month["value"].to_list() == [50.0] * 14 + [60.0] * 17
    finally:
        catalog.close()


def test_a_version_name_is_never_reused(tmp_path: Path) -> None:
    """B4 review 3: second-resolution version names let a second write in the same second overwrite an
    'immutable' file before its catalog insert failed. Names carry nanoseconds and an existing name is refused."""
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    data = tmp_path / "data"
    try:
        kwargs_ns = 1_700_000_000_123_456_789
        write_monthly(
            _fng_rows(range(31)),
            data_root=data,
            catalog=catalog,
            dataset_id=FNG_DATASET,
            symbol="MARKET",
            source_url="u",
            fetched_ns=kwargs_ns,
        )
        (first,) = bulk_files(data, FNG_DATASET, ["MARKET"], ["2025-01"])
        assert "123456789" in first.name
        with pytest.raises(ExternalSourceError, match="exists"):
            write_monthly(
                _fng_rows(range(31), value=70.0),
                data_root=data,
                catalog=catalog,
                dataset_id=FNG_DATASET,
                symbol="MARKET",
                source_url="u",
                fetched_ns=kwargs_ns,
            )
        assert read_lake_file(first)["value"].to_list() == [50.0] * 31  # untouched
    finally:
        catalog.close()


def test_the_dvol_candle_still_open_at_the_fetch_is_dropped() -> None:
    """B4 review 4: with end = now the API returns the current hour's candle with a partial close."""
    start_ms = JAN1 * 1000
    end_ms = start_ms + 2 * HOUR_MS + 39 * 60_000  # 02:39: the 02:00 candle is still open

    def handler(request: httpx.Request) -> httpx.Response:
        data = [[float(start_ms + k * HOUR_MS), 50.0, 51.0, 49.0, 50.5] for k in (2, 1, 0)]
        return _json({"result": {"data": data, "continuation": None}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        frame = fetch_dvol(client, "btc", start_ms=start_ms, end_ms=end_ms)
    assert frame["event_ns"].to_list() == [start_ms * 10**6, (start_ms + HOUR_MS) * 10**6]


def test_malformed_source_rows_raise_the_source_error() -> None:
    """B4 review 7: a missing field or bad number raised KeyError / ValueError, which the tool did not catch."""
    with pytest.raises(ExternalSourceError):
        parse_fng({"data": [{"value": "x", "value_classification": "Fear", "timestamp": "1"}]})
    with pytest.raises(ExternalSourceError):
        parse_fng({"data": [{"value": "40"}]})
    with pytest.raises(ExternalSourceError):
        parse_coinmetrics({"data": [{"asset": "btc", "time": "yesterday"}]})


def test_provisional_coin_metrics_flow_metrics_are_not_fetched() -> None:
    """B4 review 1: exchange flows arrive as 'flash' values and are revised later; a backfill fetched today
    would hold the revised vintage as if known at D+2. Only metrics without that flag are fetched."""
    assert not any(m.startswith("Flow") for m in COINMETRICS_METRICS)


# --- data expansion 1: shapes as read on 2026-12-03 (docs/measurements/2026-12-03-data-x1-endpoints.md) -------


def _no_sleep(_s: float) -> None:
    return None


def test_month_windows_clip_the_range_and_cross_the_year() -> None:
    start = (JAN1 - 10 * DAY_S) * 1000  # 2024-12-22
    end = (JAN1 + 40 * DAY_S) * 1000  # 2025-02-10
    windows = month_windows(start, end)
    assert [m for m, _, _ in windows] == ["2024-12", "2025-01", "2025-02"]
    assert windows[0][1] == start and windows[0][2] == JAN1 * 1000
    assert windows[-1][2] == end
    assert month_windows(start, start) == []


def test_a_month_is_complete_only_when_fetched_a_day_after_it_ended() -> None:
    end_ms = JAN1 * 1000
    assert not month_is_complete(None, end_ms)
    assert not month_is_complete(end_ms * 10**6, end_ms)  # fetched while it was ending
    assert month_is_complete(end_ms * 10**6 + DAY_S * 10**9, end_ms)


def test_a_month_refetched_with_the_same_content_becomes_complete(tmp_path: Path) -> None:
    """Review 1 (data expansion 1): `write_monthly` records nothing when a refetch brings the same rows, so the
    newest `bulk_file` row of a month fetched within a day of its end never moved past the completeness line and
    the month was fetched again on every run. The fetch log records every fetch, an empty one included."""
    month_end_ms = (JAN1 + 31 * DAY_S) * 1000
    rows = _fng_rows(range(31))
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    log_path = tmp_path / "run" / "external-fetched.json"
    try:
        early = month_end_ms * 10**6 + 3_600 * 10**9  # an hour after the month ended
        write_monthly(rows, data_root=tmp_path, catalog=catalog, dataset_id=FNG_DATASET, symbol="M", source_url="u",
                      fetched_ns=early)  # fmt: skip
        later = early + 3 * DAY_S * 10**9
        written = write_monthly(rows, data_root=tmp_path, catalog=catalog, dataset_id=FNG_DATASET, symbol="M",
                                source_url="u", fetched_ns=later)  # fmt: skip
        assert written == 0  # same content: no new bulk_file row ...
        newest = catalog.conn.execute("select max(fetched_ns) from bulk_file").fetchone()[0]
        assert not month_is_complete(newest, month_end_ms)  # ... so the catalog alone never says complete
        note_fetched(log_path, FNG_DATASET, "M", "2025-01", later)
        assert month_is_complete(fetched_at(log_path, FNG_DATASET, "M", "2025-01"), month_end_ms)
    finally:
        catalog.close()


def test_only_a_whole_month_window_may_be_logged_as_fetched() -> None:
    """Re-review 1: a run with `--end 2025-01-15` fetched half of January; logging it would mark January complete
    and January 15-31 would never be fetched. Only a window that covers its whole month is logged."""
    windows = month_windows(JAN1 * 1000, (JAN1 + 14 * DAY_S) * 1000)
    assert [covers_month(m, lo, hi) for m, lo, hi in windows] == [False]
    whole = month_windows((JAN1 - 31 * DAY_S) * 1000, (JAN1 + 45 * DAY_S) * 1000)  # Dec 1 .. Feb 15
    assert [(m, covers_month(m, lo, hi)) for m, lo, hi in whole] == [
        ("2024-12", True),
        ("2025-01", True),
        ("2025-02", False),
    ]


def test_a_month_cut_by_the_end_argument_is_fetched_again_by_the_next_run(tmp_path: Path) -> None:
    """Re-review 2: the catalog row that `write_monthly` writes for a cut window carries the fetch time, so judging
    completeness by the catalog too marked half of January complete. Completeness is the fetch log's alone."""
    log_path = tmp_path / "run" / "external-fetched.json"
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    now_ns = (JAN1 + 400 * DAY_S) * 10**9  # long after January ended
    try:
        [(month, lo, hi)] = month_windows(JAN1 * 1000, (JAN1 + 15 * DAY_S) * 1000)  # run 1: --end 2025-01-16
        write_monthly(_fng_rows(range(15)), data_root=tmp_path, catalog=catalog, dataset_id=FNG_DATASET, symbol="M",
                      source_url="u", fetched_ns=now_ns)  # fmt: skip
        if covers_month(month, lo, hi):
            note_fetched(log_path, FNG_DATASET, "M", month, now_ns)
        [(month, lo, hi)] = month_windows(JAN1 * 1000, (JAN1 + 60 * DAY_S) * 1000)[:1]  # run 2: January whole
        assert covers_month(month, lo, hi)
        assert not month_done(log_path, FNG_DATASET, "M", month, hi)  # fetched again: January 16-31 are missing
        note_fetched(log_path, FNG_DATASET, "M", month, now_ns)
        assert month_done(log_path, FNG_DATASET, "M", month, hi)
    finally:
        catalog.close()


def _days(month: str, n: int) -> list[str]:
    return [f"{month}-{d:02d}" for d in range(1, n + 1)]


JAN_LO, FEB_LO = JAN1 * 1000, (JAN1 + 31 * DAY_S) * 1000


def test_a_bybit_month_with_a_missing_day_is_not_complete_and_only_that_day_is_asked_again() -> None:
    """data-x1 review (medium): a day whose file was late or answered 404 for a moment was skipped and the month was
    still logged complete, so that day was never fetched. Days inside the published range must all be fetched."""
    listed = [d for d in [*_days("2024-12", 31), *_days("2025-01", 31), "2025-02-01"] if d != "2025-01-17"]
    todo, complete = bybit_month_plan("2025-01", JAN_LO, FEB_LO, listed, fetched=set())
    assert "2025-01-17" in todo and len(todo) == 31  # the gap is tried too: it may be published by now
    fetched = set(_days("2025-01", 31)) - {"2025-01-17"}  # the gap answered 404 this run
    todo, complete = bybit_month_plan("2025-01", JAN_LO, FEB_LO, listed, fetched=fetched)
    assert (todo, complete) == (["2025-01-17"], False)  # the next run asks for that day only
    todo, complete = bybit_month_plan("2025-01", JAN_LO, FEB_LO, listed, fetched=set(_days("2025-01", 31)))
    assert (todo, complete) == ([], True)


def test_days_before_the_listing_are_permanently_absent_and_days_after_the_last_file_are_not_yet() -> None:
    listed = [*_days("2025-01", 31)[19:], "2025-02-01"]  # listed on 2025-01-20
    todo, complete = bybit_month_plan("2025-01", JAN_LO, FEB_LO, listed, fetched=set(listed[:12]))
    assert (todo, complete) == ([], True)  # 01-01 .. 01-19 never existed: the month is whole
    late = _days("2025-01", 30)  # the file of 01-31 is not published yet
    todo, complete = bybit_month_plan("2025-01", JAN_LO, FEB_LO, late, fetched=set(late))
    assert (todo, complete) == ([], False)  # not complete: 01-31 may still come
    # no listed day: nothing to fetch, and never whole (review of data expansion 2, medium: an empty listing
    # marked every month complete without a single request)
    assert bybit_month_plan("2025-01", JAN_LO, FEB_LO, [], fetched=set()) == ([], False)
    cut = bybit_month_plan("2025-01", JAN_LO, JAN_LO + 10 * DAY_S * 1000, _days("2025-01", 31), fetched=set())
    assert cut == (_days("2025-01", 10), False)  # a window cut by --end is never complete


def test_the_bybit_folder_listing_gives_the_published_days() -> None:
    page = (
        '<a href="BTCUSDT2025-01-02.csv.gz">BTCUSDT2025-01-02.csv.gz</a>\n'
        '<a href="BTCUSDT2025-01-01.csv.gz">BTCUSDT2025-01-01.csv.gz</a>\n'
        '<a href="BTCUSDTX2025-01-03.csv.gz">other symbol</a>\n'
    )
    assert bybit_listed_days(page, "BTCUSDT") == ["2025-01-01", "2025-01-02"]
    other = '<a href="1INCHUSDT2025-01-01.csv.gz">x</a><a href="INCHUSDT2025-01-02.csv.gz">y</a>'
    assert bybit_listed_days(other, "INCHUSDT") == ["2025-01-02"]  # 1INCHUSDT is another symbol


def test_a_bybit_listing_without_days_is_an_error_and_only_a_missing_folder_has_none() -> None:
    """A page that answers 200 but lists no file (a changed layout, an error page) must not read as "no days"."""
    pages = {
        "BTCUSDT": httpx.Response(200, text='<a href="BTCUSDT2025-01-01.csv.gz">f</a>'),
        "EMPTYUSDT": httpx.Response(200, text="<html>maintenance</html>"),
        "NOPEUSDT": httpx.Response(404),
        "BUSYUSDT": httpx.Response(429),
    }

    def handler(r: httpx.Request) -> httpx.Response:
        return pages[r.url.path.strip("/").split("/")[-1]]

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert fetch_bybit_listing(client, "BTCUSDT") == ["2025-01-01"]
        assert fetch_bybit_listing(client, "NOPEUSDT") == []
        with pytest.raises(ExternalSourceError, match="no trade file"):
            fetch_bybit_listing(client, "EMPTYUSDT")
        with pytest.raises(RateLimitedError):
            fetch_bybit_listing(client, "BUSYUSDT")


def test_a_bybit_month_logged_by_the_old_whole_month_rule_does_not_count(tmp_path: Path) -> None:
    """data-x1 logged Bybit months under the plain month key even with a day missing; the day-based rule keeps
    its own key, so those months are planned again (their fetched days are not in the log, so all are asked)."""
    log_path = tmp_path / "external-fetched.json"
    late = (FEB_LO + 2 * DAY_S * 1000) * 10**6
    note_fetched(log_path, BYBIT_FLOW_DATASET, "BTCUSDT", "2025-01", late)  # old rule
    assert not month_done(log_path, BYBIT_FLOW_DATASET, "BTCUSDT", bybit_month_key("2025-01"), FEB_LO)
    note_fetched(log_path, BYBIT_FLOW_DATASET, "BTCUSDT", bybit_month_key("2025-01"), late)
    assert month_done(log_path, BYBIT_FLOW_DATASET, "BTCUSDT", bybit_month_key("2025-01"), FEB_LO)
    assert bybit_month_key("2025-01") not in _days("2025-01", 31)  # never a day key either


def test_the_fetch_log_records_empty_months_and_keeps_the_latest_time(tmp_path: Path) -> None:
    log_path = tmp_path / "run" / "external-fetched.json"
    assert fetched_at(log_path, "coinbase.candles_1m", "SOL-USD", "2020-01") is None  # no log yet
    note_fetched(log_path, "coinbase.candles_1m", "SOL-USD", "2020-01", 5)  # a month before the listing: no rows
    note_fetched(log_path, "coinbase.candles_1m", "SOL-USD", "2020-01", 3)  # an older time never moves it back
    note_fetched(log_path, "coinbase.candles_1m", "BTC-USD", "2020-01", 7)
    assert fetched_at(log_path, "coinbase.candles_1m", "SOL-USD", "2020-01") == 5
    assert fetched_at(log_path, "coinbase.candles_1m", "BTC-USD", "2020-01") == 7
    assert fetched_at(log_path, "coinbase.candles_1m", "BTC-USD", "2020-02") is None
    log_path.write_text("[1]", encoding="utf-8")  # a broken log is read as no record, never as complete
    assert fetched_at(log_path, "coinbase.candles_1m", "BTC-USD", "2020-01") is None


def test_coinbase_pages_300_minutes_with_an_inclusive_end_and_keeps_the_range() -> None:
    asked: list[tuple[str, str]] = []

    def handler(r: httpx.Request) -> httpx.Response:
        lo = int(datetime.fromisoformat(r.url.params["start"].replace("Z", "+00:00")).timestamp())
        hi = int(datetime.fromisoformat(r.url.params["end"].replace("Z", "+00:00")).timestamp())
        asked.append((r.url.params["start"], r.url.params["end"]))
        rows = [[t, 1.0, 3.0, 2.0, 2.5, 0.1] for t in range(hi, lo - 1, -60)]  # newest first, end inclusive
        return _json(rows)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        frame = fetch_coinbase(client, "BTC-USD", start_s=JAN1, end_s=JAN1 + 600 * 60, sleep=_no_sleep)
    assert len(asked) == 2 and asked[0] == ("2025-01-01T00:00:00Z", "2025-01-01T04:59:00Z")
    assert frame.height == 600
    assert frame["event_ns"].to_list() == [(JAN1 + 60 * i) * 10**9 for i in range(600)]
    assert frame.row(0, named=True) == {
        "event_ns": JAN1 * 10**9, "open": 2.0, "high": 3.0, "low": 1.0, "close": 2.5, "volume": 0.1,
    }  # fmt: skip


@pytest.mark.parametrize("status", [418, 429])
def test_a_418_or_429_stops_with_the_rate_limit_error(status: int) -> None:
    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"Retry-After": "120"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RateLimitedError, match=str(status)):
            fetch_coinbase(client, "BTC-USD", start_s=JAN1, end_s=JAN1 + 60, sleep=_no_sleep)
        with pytest.raises(RateLimitedError):
            fetch_bybit_day(client, "BTCUSDT", "2025-01-01")


def _trade(
    ts: int, tid: int, name: str, direction: str, amount: float, price: float, *, block: bool = False
) -> dict[str, object]:
    t: dict[str, object] = {
        "timestamp": ts, "trade_id": str(tid), "instrument_name": name, "direction": direction, "amount": amount,
        "price": price, "index_price": 50_000.0,
    }  # fmt: skip
    if block:
        t["block_trade_id"] = "B1"
    return t


def test_deribit_trades_page_from_the_last_millisecond_and_drop_repeats() -> None:
    base = JAN1 * 1000
    pages = [
        [_trade(base + i, i, "BTC-3JAN25-90000-C", "buy", 1.0, 0.01) for i in range(3)],
        [
            _trade(base + 2, 2, "BTC-3JAN25-90000-C", "buy", 1.0, 0.01),
            _trade(base + 5, 5, "BTC-3JAN25-80000-P", "sell", 2.0, 0.02),
        ],
    ]
    starts: list[int] = []

    def handler(r: httpx.Request) -> httpx.Response:
        starts.append(int(r.url.params["start_timestamp"]))
        n = len(starts) - 1
        return _json({"result": {"trades": pages[n], "has_more": n == 0}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        trades = fetch_deribit_trades(client, "btc", "option", start_ms=base, end_ms=base + HOUR_MS, sleep=_no_sleep)
    assert starts == [base, base + 2]
    assert trades["trade_id"].to_list() == ["0", "1", "2", "5"]


def test_deribit_refuses_a_full_page_it_cannot_page_past() -> None:
    base = JAN1 * 1000
    full = [_trade(base, i, "BTC-PERPETUAL", "buy", 10.0, 1.0) for i in range(1000)]

    def handler(_r: httpx.Request) -> httpx.Response:
        return _json({"result": {"trades": full, "has_more": True}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client, pytest.raises(ExternalSourceError):
        fetch_deribit_trades(client, "BTC", "future", start_ms=base, end_ms=base + HOUR_MS, sleep=_no_sleep)


def _deribit_server(trades: list[dict[str, object]], *, page: int, asked: list[int]) -> httpx.MockTransport:
    """Answers like the history server: the first `page` trades at or after start_timestamp, oldest first."""

    def handler(r: httpx.Request) -> httpx.Response:
        start, end = int(r.url.params["start_timestamp"]), int(r.url.params["end_timestamp"])
        asked.append(start)
        left = [t for t in trades if start <= int(str(t["timestamp"])) <= end]
        return _json({"result": {"trades": left[:page], "has_more": len(left) > page}})

    return httpx.MockTransport(handler)


@pytest.mark.parametrize("flush_pages", [1, 2, 7, 200])
@pytest.mark.parametrize("kind", ["option", "future"])
def test_deribit_hours_fetched_in_batches_equal_the_hours_of_all_trades(flush_pages: int, kind: DeribitKind) -> None:
    base = JAN1 * 1000
    names = ["BTC-3JAN25-90000-C", "BTC-3JAN25-80000-P", "BTC_USDC-3JAN25-90000-C", "BTC-PERPETUAL"]
    trades = [  # three trades per millisecond, so pages and batches end inside a millisecond
        _trade(
            base + (i // 3) * 20_000, i, names[i % 4], "buy" if i % 5 else "sell", 1.0 + i % 7, 0.01, block=i % 11 == 0
        )
        for i in range(2000)
    ]
    window = {"start_ms": base, "end_ms": base + 5 * HOUR_MS}
    asked: list[int] = []
    with httpx.Client(transport=_deribit_server(trades, page=50, asked=asked)) as client:
        whole = fetch_deribit_trades(client, "btc", kind, sleep=_no_sleep, **window)
        reference = aggregate_deribit_hours(whole, currency="btc", kind=kind)
        pages = len(asked)
        hours = fetch_deribit_hours(client, "btc", kind, sleep=_no_sleep, flush_pages=flush_pages, **window)
    assert len(asked) == 2 * pages  # the same requests as the whole-window fetch
    assert whole.height == 2000 and reference.height == 4
    assert hours.columns == reference.columns and hours.dtypes == reference.dtypes
    for column in ("event_ns", "trades", "block_trades"):
        assert hours[column].to_list() == reference[column].to_list()
    for column in set(reference.columns) - {"event_ns", "trades", "block_trades"}:  # sums in another order
        assert hours[column].to_list() == pytest.approx(reference[column].to_list(), rel=1e-12)


def test_deribit_hours_of_an_empty_window_and_of_an_unpageable_page() -> None:
    base = JAN1 * 1000
    with httpx.Client(transport=_deribit_server([], page=50, asked=[])) as client:
        empty = fetch_deribit_hours(client, "btc", "option", start_ms=base, end_ms=base + HOUR_MS, sleep=_no_sleep)
        nothing = aggregate_deribit_hours(
            parse_deribit_trades({"result": {"trades": []}})[0], currency="btc", kind="option"
        )
    assert empty.is_empty() and empty.schema == nothing.schema
    full = [_trade(base, i, "BTC-PERPETUAL", "buy", 10.0, 1.0) for i in range(1000)]
    with (
        httpx.Client(transport=_deribit_server(full + full, page=1000, asked=[])) as client,
        pytest.raises(ExternalSourceError, match="cannot be paged past"),
    ):
        fetch_deribit_hours(client, "BTC", "future", start_ms=base, end_ms=base + HOUR_MS, sleep=_no_sleep)


def test_deribit_hours_split_calls_puts_sides_and_blocks_and_keep_the_totals() -> None:
    base = JAN1 * 1000
    body = {
        "result": {
            "trades": [
                _trade(base + 1, 1, "BTC-3JAN25-90000-C", "buy", 1.0, 0.01),
                _trade(base + 2, 2, "BTC-3JAN25-80000-P", "sell", 2.0, 0.02, block=True),
                _trade(base + HOUR_MS, 3, "BTC-3JAN25-90000-C", "sell", 0.5, 0.01),
                _trade(base + 3, 4, "BTC_USDC-3JAN25-90000-C", "buy", 9.0, 9.0),  # linear: another unit, left out
            ],
            "has_more": False,
        }
    }
    trades, has_more = parse_deribit_trades(body)
    assert not has_more and trades["block"].to_list() == [False, True, False, False]
    hours = aggregate_deribit_hours(trades, currency="btc", kind="option")
    assert hours["event_ns"].to_list() == [base * 10**6, (base + HOUR_MS) * 10**6]
    first = hours.row(0, named=True)
    assert first["trades"] == 2
    assert first["call_notional_usd"] == 50_000.0 and first["put_notional_usd"] == 100_000.0
    assert first["buy_notional_usd"] == 50_000.0 and first["sell_notional_usd"] == 100_000.0
    assert first["block_notional_usd"] == 100_000.0 and first["block_trades"] == 1
    assert first["premium_usd"] == pytest.approx(0.01 * 50_000 + 0.04 * 50_000)
    inverse = [(1.0, 0.01), (2.0, 0.02), (0.5, 0.01)]
    assert sum(hours["buy_notional_usd"].to_list()) + sum(hours["sell_notional_usd"].to_list()) == pytest.approx(
        sum(a * 50_000.0 for a, _ in inverse)
    )
    futures = aggregate_deribit_hours(
        parse_deribit_trades({"result": {"trades": [_trade(base, 9, "BTC-PERPETUAL", "buy", 1_000.0, 1.0)]}})[0],
        currency="BTC",
        kind="future",
    )
    assert futures.row(0, named=True)["buy_notional_usd"] == 1_000.0  # inverse futures: amount is USD
    assert futures.row(0, named=True)["premium_usd"] == 0.0


def test_deribit_funding_rows_give_the_funding_and_the_index_series() -> None:
    body = {
        "result": [
            {"timestamp": JAN1 * 1000 + HOUR_MS, "index_price": 7154.62, "prev_index_price": 7168.29,
             "interest_1h": 8.6e-7, "interest_8h": 1.4e-4},
        ]
    }  # fmt: skip

    def handler(_r: httpx.Request) -> httpx.Response:
        return _json(body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        funding, index = fetch_deribit_funding(
            client, "BTC-PERPETUAL", start_ms=JAN1 * 1000, end_ms=JAN1 * 1000 + 2 * HOUR_MS, sleep=_no_sleep
        )
    assert funding.columns == ["event_ns", "interest_1h", "interest_8h"]
    assert index.rows() == [((JAN1 * 1000 + HOUR_MS) * 10**6, 7154.62, 7168.29)]
    assert parse_deribit_funding({"result": []}).is_empty()


def test_deribit_realized_vol_points_become_hourly_rows() -> None:
    frame = parse_deribit_realized_vol(
        {"result": [[JAN1 * 1000, 50.08], [JAN1 * 1000, 50.1], [JAN1 * 1000 + HOUR_MS, 49.0]]}
    )
    assert frame.rows() == [(JAN1 * 10**9, 50.1), ((JAN1 * 1000 + HOUR_MS) * 10**6, 49.0)]
    with pytest.raises(ExternalSourceError):
        parse_deribit_realized_vol({"result": [[1, 2, 3]]})


def test_a_bybit_day_is_read_as_it_arrives_and_gives_the_frame_and_sha256_of_the_file() -> None:
    import gzip
    import hashlib

    from quant_research.bulk.flow import bybit_flow_from_gzip

    header = "timestamp,symbol,side,size,price,tickDirection,trdMatchID,grossValue,homeNotional,foreignNotional\n"
    rows = "".join(
        f"{JAN1 + i * 7.3},BTCUSDT,{'Buy' if i % 3 else 'Sell'},{0.01 * (i + 1)},{30_000.0 + i},PlusTick,id-{i},1,1,1\n"
        for i in range(300)
    )
    blob = gzip.compress((header + rows).encode())

    def handler(r: httpx.Request) -> httpx.Response:
        if "2025-01-03" in r.url.path:
            return httpx.Response(503)
        if "2025-01-02" in r.url.path:  # the connection gives only half of the file
            return httpx.Response(200, content=iter([blob[: len(blob) // 2]]))
        return httpx.Response(200, content=(blob[i : i + 11] for i in range(0, len(blob), 11)))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        got = fetch_bybit_day(client, "BTCUSDT", "2025-01-01")
        assert got is not None
        minutes, sha = got
        assert minutes.equals(bybit_flow_from_gzip(blob, chunk_bytes=8 * 1024 * 1024))
        assert int(minutes["trades"].sum()) == 300 and sha == hashlib.sha256(blob).hexdigest()
        with pytest.raises(ExternalSourceError, match="unreadable"):
            fetch_bybit_day(client, "BTCUSDT", "2025-01-02")
        with pytest.raises(httpx.HTTPStatusError):  # the tool keeps the day wanted
            fetch_bybit_day(client, "BTCUSDT", "2025-01-03")


def test_a_bybit_day_without_a_file_is_none_and_a_bad_file_is_a_source_error() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if "2025-01-01" in r.url.path:
            return httpx.Response(404)
        return httpx.Response(200, content=b"not gzip")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert fetch_bybit_day(client, "BTCUSDT", "2025-01-01") is None
        with pytest.raises(ExternalSourceError, match="unreadable"):
            fetch_bybit_day(client, "BTCUSDT", "2025-01-02")
    assert bybit_day_url("BTCUSDT", "2025-01-02").endswith("/trading/BTCUSDT/BTCUSDT2025-01-02.csv.gz")


def test_stablecoin_charts_sum_every_peg_and_the_list_ranks_by_supply() -> None:
    chart: list[dict[str, object]] = [
        {"date": "1511913600", "totalCirculating": {"peggedUSD": 1}, "totalCirculatingUSD": {"peggedUSD": 110105}},
        {"date": "1512000000", "totalCirculatingUSD": {"peggedUSD": 100.0, "peggedEUR": 20.0}},
    ]
    frame = parse_stablecoin_chart(chart)
    assert frame.rows() == [(1_511_913_600 * 10**9, 110105.0, 110105.0), (1_512_000_000 * 10**9, 100.0, 120.0)]
    listing = {
        "peggedAssets": [
            {"id": "2", "symbol": "USDC", "circulating": {"peggedUSD": 70.0}},
            {"id": "1", "symbol": "USDT", "circulating": {"peggedUSD": 180.0}},
            {"id": "3", "symbol": "EURC", "circulating": {"peggedEUR": 5.0}},
        ]
    }
    assert parse_stablecoin_list(listing, top=2) == [("1", "USDT"), ("2", "USDC")]
    with pytest.raises(ExternalSourceError):
        parse_stablecoin_chart([{"date": "x", "totalCirculatingUSD": dict[str, object]()}])


@pytest.mark.parametrize(
    ("title", "kind"),
    [
        ("[거래] 디지털 자산 추가 (ABC)", "listing"),
        ("Binance Will List Foo (FOO)", "listing"),
        ("[거래] 유의 종목 지정 안내 (XYZ)", "warning"),
        ("[거래] 거래지원 종료 안내 (XYZ)", "delisting"),
        ("Binance Will Delist BAR on 2025-01-10", "delisting"),
        ("실물 주민등록증 진위 여부 확인 일시 중단 안내", "other"),
    ],
)
def test_announcement_titles_are_classified_by_their_words(title: str, kind: str) -> None:
    assert classify_title(title) == kind


def test_announcement_lists_parse_and_two_notices_of_one_second_are_both_kept(tmp_path: Path) -> None:
    upbit = {
        "success": True,
        "data": {
            "total_pages": 1,
            "notices": [
                {"listed_at": "2025-01-02T09:00:00+09:00", "first_listed_at": "2025-01-01T09:00:00+09:00", "id": 7,
                 "title": "[거래] 디지털 자산 추가 (ABC)", "category": "거래"},
                {"listed_at": "2025-01-01T09:00:00+09:00", "first_listed_at": "2025-01-01T09:00:00+09:00", "id": 8,
                 "title": "[거래] 거래지원 종료 안내 (XYZ)", "category": "거래"},
            ],
        },
    }  # fmt: skip
    rows, pages = parse_upbit_notices(upbit)
    assert pages == 1 and rows.height == 2
    assert set(rows["event_ns"].to_list()) == {JAN1 * 10**9}  # first publication time, 00:00 UTC
    ann: dict[str, object] = {
        "annId": "9",
        "annType": "coin_listings",
        "annSubType": "spot",
        "annTitle": "Bitget Will List Foo",
        "cTime": "1735689600000",
    }
    assert parse_bitget_announcements({"data": [ann]}).row(0, named=True)["category"] == "coin_listings/spot"
    article: dict[str, object] = {"id": 1, "title": "Binance Will List Foo", "releaseDate": 1735689600000}
    cms = {"data": {"catalogs": [{"catalogName": "New Cryptocurrency Listing", "articles": [article]}]}}
    assert parse_binance_cms(cms).row(0, named=True)["kind"] == "listing"
    with pytest.raises(ExternalSourceError, match="releaseDate"):
        parse_binance_cms({"data": {"catalogs": [{"articles": [{"id": 1, "title": "x"}]}]}})
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    try:
        written = write_monthly(
            rows, data_root=tmp_path, catalog=catalog, dataset_id=ANNOUNCEMENTS_DATASET, symbol="UPBIT",
            source_url="u", keys=ANNOUNCEMENT_KEYS,
        )  # fmt: skip
        assert written == 1
        assert load_dataset(tmp_path, ANNOUNCEMENTS_DATASET).height == 2
    finally:
        catalog.close()


def test_upbit_paging_stops_at_the_last_page() -> None:
    asked: list[int] = []

    def handler(r: httpx.Request) -> httpx.Response:
        page = int(r.url.params["page"])
        asked.append(page)
        notice = {"first_listed_at": "2025-01-01T09:00:00+09:00", "id": page, "title": "t", "category": "c"}
        return _json({"data": {"total_pages": 2, "notices": [notice]}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        frame = fetch_upbit_notices(client, max_pages=10, sleep=_no_sleep)
    assert asked == [1, 2] and frame.height == 2


def test_lake_symbols_are_safe_file_prefixes() -> None:
    assert lake_symbol("BTC-USD") == "BTC-USD"
    assert lake_symbol("chain-Ethereum") == "CHAIN-ETHEREUM"
    assert lake_symbol("coin-USD₮0 / x") == "COIN-USD-0-X"


# Coinalyze daily liquidations (data expansion 2 step 4): fake key, MockTransport only

FAKE_CA_KEY = "fake-coinalyze-key-0000-1111-2222-3333"


def _liq(symbol: str, *points: tuple[int, float, float]) -> dict[str, object]:
    return {"symbol": symbol, "history": [{"t": t, "l": lo, "s": sh} for t, lo, sh in points]}


def test_coinalyze_rows_are_per_exchange_and_summed() -> None:
    raw = [
        _liq("BTCUSDT_PERP.A", (JAN1, 10.0, 1.0), (JAN1 + DAY_S, 20.0, 2.0)),
        _liq("BTCUSDT.6", (JAN1, 5.0, 0.5)),
        _liq("BTCUSDT.6", (JAN1, 5.0, 0.5)),  # the same day again (overlapping pages): counted once
    ]
    frame = parse_coinalyze_liquidations(raw, base="BTC")
    assert frame.columns == ["event_ns", "exchange", "long_usd", "short_usd", "n_exchanges"]
    day0, day1 = JAN1 * 10**9, (JAN1 + DAY_S) * 10**9
    assert frame.rows() == [
        (day0, "all", 15.0, 1.5, 2),
        (day0, "binance", 10.0, 1.0, 1),
        (day0, "bybit", 5.0, 0.5, 1),
        (day1, "all", 20.0, 2.0, 1),
        (day1, "binance", 20.0, 2.0, 1),
    ]
    assert parse_coinalyze_liquidations([], base="BTC").is_empty()
    assert coinalyze_symbol("ETH", "A") == "ETHUSDT_PERP.A"
    assert coinalyze_symbol("ETH", "6") == "ETHUSDT.6"
    assert coinalyze_symbol("ETH", "3") == "ETHUSDT_PERP.3"


@pytest.mark.parametrize(
    "raw",
    [
        {"symbol": "BTCUSDT.6"},
        [{"symbol": "BTCUSDT.9", "history": []}],  # an exchange that is not asked for
        [{"symbol": "ETHUSDT.6", "history": []}],  # another base
        [{"symbol": "BTCUSDT.6", "history": [{"t": "x", "l": 1, "s": 1}]}],
        [{"symbol": "BTCUSDT.6", "history": "no"}],
    ],
)
def test_coinalyze_answers_of_another_shape_are_source_errors(raw: object) -> None:
    with pytest.raises(ExternalSourceError):
        parse_coinalyze_liquidations(raw, base="BTC")


def test_coinalyze_daily_fetch_sends_the_key_as_a_header_pages_without_overlap_and_paces() -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        symbol = r.url.params["symbols"]
        return _json([_liq(symbol, (int(r.url.params["from"]), 1.0, 2.0))])

    pauses: list[float] = []
    start, end = JAN1, JAN1 + 600 * DAY_S
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        frame = fetch_coinalyze_daily(client, Secret(FAKE_CA_KEY), "BTC", start_s=start, end_s=end, sleep=pauses.append)
    assert len(seen) == 3 * 2  # three exchanges, a 500-day page and a 100-day page each
    for r in seen:
        assert r.headers["api_key"] == FAKE_CA_KEY
        assert FAKE_CA_KEY not in str(r.url)
        assert r.url.params["interval"] == "daily" and r.url.params["convert_to_usd"] == "true"
    windows = sorted({(int(r.url.params["from"]), int(r.url.params["to"])) for r in seen})
    assert windows == [(start, start + 500 * DAY_S - 1), (start + 500 * DAY_S, end - 1)]  # `to` is inclusive
    assert pauses == [COINALYZE_PACE_S] * 6 and COINALYZE_PACE_S >= 60 / 20  # half of 40 calls / minute
    assert set(frame["exchange"]) == {"all", "binance", "bybit", "okx"}


def test_coinalyze_errors_stop_or_fail_without_showing_the_key() -> None:
    answers = {
        "429": httpx.Response(429, headers={"Retry-After": "7"}),
        "401": httpx.Response(401, json={"message": "Invalid/Missing API key"}),
        "500": httpx.Response(500, text=f"echo api_key={FAKE_CA_KEY}"),
    }
    mode = {"now": "429"}

    def handler(r: httpx.Request) -> httpx.Response:
        if mode["now"] == "down":
            raise httpx.ConnectError(f"connect failed with header {FAKE_CA_KEY}", request=r)
        return answers[mode["now"]]

    key = Secret(FAKE_CA_KEY)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RateLimitedError, match="Retry-After=7"):
            fetch_coinalyze_daily(client, key, "BTC", start_s=JAN1, end_s=JAN1 + DAY_S, sleep=_no_sleep)
        for now, pattern in (("401", "rejected the API key"), ("500", "HTTP 500"), ("down", "ConnectError")):
            mode["now"] = now
            with pytest.raises(ExternalSourceError, match=pattern) as caught:
                fetch_coinalyze_daily(client, key, "BTC", start_s=JAN1, end_s=JAN1 + DAY_S, sleep=_no_sleep)
            assert FAKE_CA_KEY not in str(caught.value)
            # no httpx error (its request object carries the header) is chained, not even as a hidden __context__
            # (security audit of data expansion 2: `from None` inside the except block kept it reachable)
            err = caught.value
            assert err.__cause__ is None and err.__context__ is None


@pytest.mark.parametrize("offset", [150, 180, 195, 199])
def test_a_coinalyze_error_body_is_redacted_before_it_is_cut(offset: int) -> None:
    """Review of data expansion 2 (medium): cutting the body at 200 characters first left the key's head where the
    cut fell inside it, and the whole-value replacement no longer matched."""
    body = "x" * offset + f" token {FAKE_CA_KEY} tail"

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=body)

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(ExternalSourceError, match="HTTP 500") as caught,
    ):
        fetch_coinalyze_daily(client, Secret(FAKE_CA_KEY), "BTC", start_s=JAN1, end_s=JAN1 + DAY_S, sleep=_no_sleep)
    message = str(caught.value)
    assert not any(FAKE_CA_KEY[:n] in message for n in range(4, len(FAKE_CA_KEY) + 1))


def test_a_huge_coinalyze_error_body_is_redacted_in_bounded_time() -> None:
    """Re-review of data expansion 2 (low): the key-name pattern is quadratic on long runs of word characters and
    `_`, so only the head of an error body (far longer than any key) is redacted before the cut."""
    body = "a_" * 100_000  # 200 000 characters: about 3 minutes through the whole-body redaction

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=body)

    started = time.perf_counter()
    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(ExternalSourceError, match="HTTP 500"),
    ):
        fetch_coinalyze_daily(client, Secret(FAKE_CA_KEY), "BTC", start_s=JAN1, end_s=JAN1 + DAY_S, sleep=_no_sleep)
    assert time.perf_counter() - started < 5.0
    assert 20 * len(FAKE_CA_KEY) <= COINALYZE_REDACT_CHARS  # the cut at 200 stays far inside the redacted head


def test_a_fetch_after_a_pin_leaves_what_readers_get_and_still_merges_over_the_newest(tmp_path: Path) -> None:
    """Task `vintage` (F-036's root fix): the source revised a month after it was pinned. The new version is
    written (the history stays whole, each merge goes over the NEWEST version), but a reader keeps the pinned
    version: the values research reads do not move."""
    from quant_research.data.lake import VINTAGE_RECORD

    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    data = tmp_path / "data"
    day_ns = DAY_S * 10**9
    before = (JAN1 + 400 * DAY_S) * 10**9
    after, later = before + 2 * day_ns, before + 3 * day_ns
    try:

        def write(frame: pl.DataFrame, fetched_ns: int) -> int:
            return write_monthly(
                frame, data_root=data, catalog=catalog, dataset_id=FNG_DATASET, symbol="MARKET", source_url="u",
                fetched_ns=fetched_ns,
            )  # fmt: skip

        assert write(_fng_rows(range(31)), before) == 1
        (pinned,) = bulk_files(data, FNG_DATASET, ["MARKET"], ["2025-01"])
        version = pinned.stem.rpartition("-")[2]
        (data / "run").mkdir()
        row = [FNG_DATASET, "MARKET", "2025-01", version, pinned.stat().st_size, "0" * 64]
        (data / "run" / VINTAGE_RECORD).write_text(json.dumps({"format": 2, "entries": [row]}), encoding="utf-8")
        assert write(_fng_rows(range(0, 10), value=60.0), after) == 1  # a revision of the first ten days
        assert write(_fng_rows(range(20, 31), value=70.0), later) == 1  # and one of the last eleven
        assert bulk_files(data, FNG_DATASET, ["MARKET"], ["2025-01"]) == [pinned]
        assert read_lake_file(pinned)["value"].to_list() == [50.0] * 31
        (newest,) = bulk_files(data, FNG_DATASET, ["MARKET"], ["2025-01"], newest=True)
        assert newest != pinned
        merged = read_lake_file(newest).sort("event_ns")["value"].to_list()
        assert merged == [60.0] * 10 + [50.0] * 10 + [70.0] * 11  # the second revision was merged over the first
        assert write(_fng_rows(range(20, 31), value=70.0), later + 1) == 0  # the same content: nothing written
    finally:
        catalog.close()


def test_a_month_may_be_pinned_only_on_the_fetch_log_s_word() -> None:
    """Task `vintage` (ADR-097): no record = not eligible. A month-by-month source needs its own whole-month
    record (Bybit the day-based one), any other source a whole-history fetch a week after the month ended."""
    from quant_research.bulk.external import (
        ALL_KEY,
        BYBIT_FLOW_DATASET,
        COINBASE_DATASET,
        DERIBIT_TRADES_DATASET,
        SETTLED_AFTER_NS,
        bybit_month_key,
        month_end_ms,
        pin_eligible,
    )

    end_ns = month_end_ms("2026-12") * 10**6
    assert end_ns == (JAN1 + 2 * 365 * DAY_S) * 10**9  # 2027-01-01
    assert month_end_ms("2026-11") == month_end_ms("2026-12") - 31 * DAY_S * 1000
    day = DAY_S * 10**9
    assert not pin_eligible({}, FNG_DATASET, "MARKET", "2026-12")
    for began, ok in ((end_ns + SETTLED_AFTER_NS - 1, False), (end_ns + SETTLED_AFTER_NS, True)):
        assert pin_eligible({f"{FNG_DATASET}|MARKET|{ALL_KEY}": began}, FNG_DATASET, "MARKET", "2026-12") is ok
    late = {f"{FNG_DATASET}|MARKET|{ALL_KEY}": end_ns + SETTLED_AFTER_NS}
    assert pin_eligible(late, FNG_DATASET, "MARKET", "2021-03")  # every older month of the same fetch
    assert not pin_eligible(late, FNG_DATASET, "OTHER", "2021-03") and not pin_eligible(
        late, "a.b", "MARKET", "2021-03"
    )
    for dataset in (COINBASE_DATASET, DERIBIT_TRADES_DATASET):
        whole = {f"{dataset}|S|2026-12": end_ns + day}
        assert pin_eligible(whole, dataset, "S", "2026-12") and not pin_eligible(whole, dataset, "S", "2026-11")
        assert not pin_eligible({f"{dataset}|S|2026-12": end_ns + day - 1}, dataset, "S", "2026-12")
        assert not pin_eligible({f"{dataset}|S|{ALL_KEY}": end_ns + 100 * day}, dataset, "S", "2026-12")
    days_key = f"{BYBIT_FLOW_DATASET}|S|{bybit_month_key('2026-12')}"
    assert pin_eligible({days_key: end_ns + day}, BYBIT_FLOW_DATASET, "S", "2026-12")
    assert not pin_eligible({f"{BYBIT_FLOW_DATASET}|S|2026-12": end_ns + day}, BYBIT_FLOW_DATASET, "S", "2026-12")
