"""univ3: tools/universe_v3.py. No network: every request is answered by a `httpx.MockTransport`; the data root
and the repository the tool reads its exclusion lists from are temporary folders."""

from __future__ import annotations

import gzip
import io
import json
import runpy
import types
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from quant_research.catalog.store import Catalog, Instrument
from quant_research.catalog.universe_load import PIT_RULE_V1, PIT_RULE_V2, PIT_RULE_V3, month_start_ns, rule_spans
from quant_research.catalog.universe_v2 import EXCLUSIONS_FILE, EXCLUSIONS_SHA256, load_exclusions
from quant_research.catalog.universe_v3 import DAY_NS, EXCLUSIONS_FILE_V3, exclusions_json_v3

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "universe_v3.py"))
M = month_start_ns
DAY_MS = 86_400_000


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


def no_sleep(_seconds: float) -> None:
    """The tool paces its requests with sleeps: a test never waits."""


def day(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def ns(text: str) -> int:
    return int(day(text).timestamp()) * 10**9


def zip_of(text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("d.csv", text)
    return buffer.getvalue()


def bar(at: datetime, quote_volume: float) -> str:
    opened = int(at.timestamp() * 1000)
    return f"{opened},1,1,1,1,5,{opened + DAY_MS - 1},{quote_volume},3,1,1,0"


def quote_volume(symbol: str, at: datetime) -> float:
    """DEADUSDT stops trading on 2026-02-10; everything else trades every day."""
    return 0.0 if symbol == "DEADUSDT" and at >= day("2026-02-10") else 1000.0


def has_monthly(symbol: str, month: str) -> bool:
    """Monthly files up to 2026-11; BBBUSDT has none for 2026-02 (unknown days); NEWUSDT has none at all."""
    return month <= "2026-11" and symbol != "NEWUSDT" and (symbol, month) != ("BBBUSDT", "2026-02")


def days_in(month: str) -> list[datetime]:
    at = day(f"{month}-01")
    out: list[datetime] = []
    while at.strftime("%Y-%m") == month:
        out.append(at)
        at += timedelta(days=1)
    return out


def source(seen: list[str], *, last_daily: str = "2026-12-20", refuse: str | None = None) -> httpx.MockTransport:
    def listing(prefix: str) -> str:
        symbol = prefix.split("/")[5]
        keys: list[str] = []
        if "/monthly/" in prefix:
            months = sorted(
                {at.strftime("%Y-%m") for at in (day("2025-06-01") + timedelta(days=30 * i) for i in range(20))}
            )
            keys = [f"{prefix}{symbol}-1d-{m}.zip" for m in months if has_monthly(symbol, m)]
        else:
            at = day("2026-11-25")
            while at <= day(last_daily):
                keys.append(f"{prefix}{symbol}-1d-{at.strftime('%Y-%m-%d')}.zip")
                at += timedelta(days=1)
        body = "<ListBucketResult><IsTruncated>false</IsTruncated>"
        body += "".join(
            f"<Contents><Key>{k}</Key><Size>9</Size><LastModified>2027-01-01T00:00:00Z</LastModified></Contents>"
            for k in keys
        )
        return body + "</ListBucketResult>"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen.append(url)
        if refuse and refuse in url:
            return httpx.Response(429, text="slow down")
        if "amazonaws.com" in url:
            return httpx.Response(200, text=listing(request.url.params["prefix"]))
        name = url.rsplit("/", 1)[1].removesuffix(".zip")
        symbol, _, stamp = name.split("-", 2)
        days = days_in(stamp) if len(stamp) == 7 else [day(stamp)]
        return httpx.Response(200, content=zip_of("\n".join(bar(at, quote_volume(symbol, at)) for at in days) + "\n"))

    return httpx.MockTransport(handler)


def report(last_month: str, spans: dict[str, list[list[str | None]]]) -> str:
    return json.dumps({"months": ["2026-01", last_month], "spans": spans})


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data root with frozen v1 / v2 rows up to 2026-11 and the December report, and a repository folder holding
    the real v2 exclusion list and a v3 list equal to it."""
    root = tmp_path / "data"
    (root / "bulk").mkdir(parents=True)
    (root / "meta").mkdir()
    catalog = Catalog.open(root / "meta" / "catalog.db")
    with catalog.transaction():
        for symbol, end in (("AAAUSDT", None), ("DEADUSDT", None), ("BBBUSDT", M("2026-03"))):
            iid = catalog.add_instrument(
                Instrument("binance", symbol, symbol.removesuffix("USDT"), "USDT", "usdm_perp")
            )
            for rule in (PIT_RULE_V1, PIT_RULE_V2):
                catalog.add_membership(iid, rule, from_ns=M("2026-01"), to_ns=end)
    catalog.close()
    (root / "bulk" / "universe-20261231.json").write_text(
        report(
            "2026-12",
            {
                "AAAUSDT": [["2026-02", None]],  # another past than the frozen rows: never read
                "DEADUSDT": [["2026-01", None]],
                "NEWUSDT": [["2026-12", None]],
            },
        ),
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    (repo / "docs" / "universe").mkdir(parents=True)
    v2_raw = (REPO / EXCLUSIONS_FILE).read_bytes()
    (repo / EXCLUSIONS_FILE).write_bytes(v2_raw)
    v3_raw = exclusions_json_v3(load_exclusions(v2_raw, sha256=EXCLUSIONS_SHA256), snapshot="test")
    (repo / EXCLUSIONS_FILE_V3).write_bytes(v3_raw)
    monkeypatch.setitem(MAIN.__globals__, "REPO", repo)
    monkeypatch.setitem(MAIN.__globals__, "EXCLUSIONS_SHA256_V3", None)  # the temp list is not the pinned one
    return root


def run(
    root: Path, *args: str, capsys: pytest.CaptureFixture[str], transport: httpx.MockTransport | None = None
) -> tuple[int, list[dict[str, object]]]:
    client = httpx.Client(transport=transport) if transport is not None else None
    code = int(MAIN(["--root", str(root), *args], client=client, sleep=no_sleep))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    return code, lines


def pin(monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib

    repo = MAIN.__globals__["REPO"]
    assert isinstance(repo, Path)
    monkeypatch.setitem(
        MAIN.__globals__, "EXCLUSIONS_SHA256_V3", hashlib.sha256((repo / EXCLUSIONS_FILE_V3).read_bytes()).hexdigest()
    )


def others(root: Path) -> list[tuple[object, ...]]:
    catalog = Catalog.open(root / "meta" / "catalog.db")
    try:
        return catalog.conn.execute(
            "select * from universe_membership where rule_version != ? order by 1, 2, 3", (PIT_RULE_V3,)
        ).fetchall()
    finally:
        catalog.close()


def v3_rows(root: Path) -> dict[str, list[tuple[int, int | None]]]:
    catalog = Catalog.open(root / "meta" / "catalog.db")
    try:
        return rule_spans(catalog, PIT_RULE_V3)
    finally:
        catalog.close()


def test_daily_is_a_dry_run_without_its_flag_and_writes_dates_only_with_it(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []
    code, out = run(env, "daily", "--as-of", "2026-12-20", capsys=capsys, transport=source(seen))
    assert code == 0 and out[-1]["todo"] == 4 and out[-1]["write"] is False
    assert seen == [] and not list(env.rglob("universe-v3-days-*"))

    code, out = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source(seen))
    assert code == 0 and out[-1]["complete"] is True
    doc = json.loads((env / "run" / "universe-v3" / "universe-v3-days-20261220.json").read_text(encoding="utf-8"))
    assert (
        doc["complete"] is True
        and doc["as_of"] == "2026-12-20"
        and sorted(doc["symbols"])
        == [
            "AAAUSDT",
            "BBBUSDT",
            "DEADUSDT",
            "NEWUSDT",
        ]
    )
    dead = doc["symbols"]["DEADUSDT"]
    assert dead["zero"][0] == "2026-02-10" and dead["zero"][-1] == "2026-12-20" and dead["missing"] == []
    assert doc["symbols"]["AAAUSDT"] == {
        "until": "2026-12-20",
        "spans": [[M("2026-01"), None]],
        "zero": [],
        "missing": [],
    }
    assert doc["symbols"]["BBBUSDT"]["missing"] == [f"2026-02-{d:02d}" for d in range(1, 29)]  # unknown, not dead
    assert doc["symbols"]["NEWUSDT"]["zero"] == [] and doc["symbols"]["NEWUSDT"]["missing"] == []
    assert not any("2026-12-21" in url for url in seen)  # nothing after the as-of day

    before = len(seen)
    code, out = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source(seen))
    assert code == 0 and out[-1]["todo"] == 0 and len(seen) == before  # the finished file is not fetched again


def test_a_source_that_refuses_ends_the_run_and_leaves_the_file_incomplete(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []
    transport = source(seen, refuse="BBBUSDT-1d-2026-01.zip")
    code, out = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=transport)
    assert code == 4 and "refused_by_source" in out[-1]
    doc = json.loads((env / "run" / "universe-v3" / "universe-v3-days-20261220.json").read_text(encoding="utf-8"))
    assert doc["complete"] is False
    code, out = run(env, "spans", capsys=capsys)
    assert code == 3 and "not complete" in str(out[-1]["check_failed"])


def test_spans_counts_what_the_dead_cut_removes_and_loads_nothing(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source([]))
    code, out = run(env, "spans", "--write", capsys=capsys)
    assert code == 0
    summary = out[0]
    assert summary["base_symbols"] == 4 and summary["v3_symbols"] == 4 and summary["symbols_cut"] == 1
    removed = (day("2026-12-20") - day("2026-02-11")).days + 1
    assert summary["member_days_removed"] == removed
    assert summary["windows"] == {
        "w1": {"member_days_removed": 0, "symbols": 0},
        "w2": {"member_days_removed": (day("2026-06-30") - day("2026-02-11")).days + 1, "symbols": 1},
    }
    assert summary["member_days_without_a_bar"] == 28
    assert summary["tail_first_month_left"] == 0 and summary["tail_first_month_joined"] == 1
    assert summary["exclusions_pinned"] is False
    written = json.loads((env / "run" / "universe-v3" / "spans-20261220.json").read_text(encoding="utf-8"))
    assert [row["symbol"] for row in written["changed"]] == ["DEADUSDT"]
    assert written["changed"][0]["v3"] == [[M("2026-01"), ns("2026-02-11")]]
    assert v3_rows(env) == {}


def test_load_catalog_runs_on_a_copy_until_it_is_applied_and_needs_the_pinned_list(
    env: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source([]))
    before = others(env)
    code, out = run(env, "load-catalog", capsys=capsys)
    assert code == 0 and out[-1] == {"applied": False, "would_insert": 4, "would_delete": 0, "would_add_instruments": 1}
    assert v3_rows(env) == {} and not (env / "run" / "universe-v3-loaded.json").exists()

    code, out = run(env, "load-catalog", "--apply", capsys=capsys)
    assert code == 1 and "not pinned" in str(out[-1]["refused"])
    assert v3_rows(env) == {}

    pin(monkeypatch)
    backup = env / "backups" / "before.db"
    code, out = run(env, "load-catalog", "--apply", "--backup", str(backup), capsys=capsys)
    assert code == 0 and out[-1] == {"applied": True, "inserted": 4, "deleted": 0, "instruments": 1}
    assert backup.exists()
    assert v3_rows(env) == {
        "AAAUSDT": [(M("2026-01"), None)],  # the frozen start, not the report's
        "BBBUSDT": [(M("2026-01"), M("2026-03"))],
        "DEADUSDT": [(M("2026-01"), ns("2026-02-11"))],
        "NEWUSDT": [(M("2026-12"), None)],
    }
    assert others(env) == before
    record = json.loads((env / "run" / "universe-v3-loaded.json").read_text(encoding="utf-8"))
    assert record["as_of"] == "2026-12-20" and record["loaded_until_ns"] == ns("2026-12-21")
    assert record["last_month"] == "2026-12" and record["rows"] == 4

    code, out = run(env, "load-catalog", "--apply", "--backup", str(env / "backups" / "again.db"), capsys=capsys)
    assert code == 0 and out[-1] == {"applied": True, "inserted": 0, "deleted": 0, "instruments": 0}


def test_a_later_report_extends_the_tail_and_never_reads_the_loaded_months_again(
    env: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pin(monkeypatch)
    run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source([]))
    run(env, "load-catalog", "--apply", "--backup", str(env / "backups" / "a.db"), capsys=capsys)
    # January: AAA left, NEW "was never a member of December" (the source rewrote it): December stays as loaded
    (env / "bulk" / "universe-20270131.json").write_text(
        report("2027-01", {"DEADUSDT": [["2026-01", None]], "NEWUSDT": [["2027-01", None]]}), encoding="utf-8"
    )
    seen: list[str] = []
    transport = source(seen, last_daily="2027-01-20")
    code, out = run(env, "daily", "--as-of", "2027-01-20", "--write", capsys=capsys, transport=transport)
    assert code == 0 and out[-1]["previous"] == "universe-v3-days-20261220.json"
    fetched = [url for url in seen if url.endswith(".zip")]
    assert fetched and all("-2026-12-" in url or "-2027-01-" in url for url in fetched)  # only days after the last file
    assert not any(f"-2026-12-{d:02d}.zip" in url for url in fetched for d in range(1, 21))
    doc = json.loads((env / "run" / "universe-v3" / "universe-v3-days-20270120.json").read_text(encoding="utf-8"))
    assert doc["symbols"]["DEADUSDT"]["zero"][0] == "2026-02-10"  # kept from the earlier file
    assert doc["symbols"]["BBBUSDT"]["missing"][0] == "2026-02-01"

    before = others(env)
    code, out = run(env, "load-catalog", "--apply", "--backup", str(env / "backups" / "b.db"), capsys=capsys)
    assert code == 0 and out[-1] == {"applied": True, "inserted": 1, "deleted": 1, "instruments": 0}
    assert v3_rows(env) == {
        "AAAUSDT": [(M("2026-01"), M("2027-01"))],
        "BBBUSDT": [(M("2026-01"), M("2026-03"))],
        "DEADUSDT": [(M("2026-01"), ns("2026-02-11"))],
        "NEWUSDT": [(M("2026-12"), None)],
    }
    assert others(env) == before


def test_v3_rows_the_recorded_load_did_not_write_stop_the_next_load(
    env: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pin(monkeypatch)
    run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source([]))
    run(env, "load-catalog", "--apply", "--backup", str(env / "backups" / "a.db"), capsys=capsys)
    catalog = Catalog.open(env / "meta" / "catalog.db")
    with catalog.transaction():
        catalog.conn.execute(
            "update universe_membership set to_ns = ? where rule_version = ? and to_ns is null",
            (M("2026-12") + DAY_NS, PIT_RULE_V3),
        )
    catalog.close()
    code, out = run(env, "load-catalog", capsys=capsys)
    assert code == 3 and "not the rows" in str(out[-1]["check_failed"])


def test_exclusions_adds_only_later_listings_to_the_v2_list(
    env: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    repo = MAIN.__globals__["REPO"]
    assert isinstance(repo, Path)
    v2 = load_exclusions((repo / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256)
    (repo / EXCLUSIONS_FILE_V3).unlink()
    folder = env / "raw" / "binance.um.exchange_info" / "2026-12-31"
    folder.mkdir(parents=True)
    payload = {
        "symbols": [
            {"symbol": "BTCUSDT", "contractType": "PERPETUAL", "underlyingType": "COIN", "onboardDate": 1},
            {
                "symbol": "NEWCOUSDT",
                "contractType": "TRADIFI_PERPETUAL",
                "underlyingType": "EQUITY",
                "onboardDate": 1_798_000_000_000,
            },
            {"symbol": v2[0].symbol, "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY", "onboardDate": 5},
        ]
    }
    with gzip.open(folder / "info.jsonl.gz", "wt", encoding="utf-8") as f:
        f.write(json.dumps({"recv_ns": 1, "offset_ms": 0, "clock_suspect": False, "payload": payload}) + "\n")
    code, out = run(env, "exclusions", capsys=capsys)
    assert code == 0 and out[0]["added"] == "NEWCOUSDT" and out[-1]["added"] == 1
    assert out[-1]["exclusions"] == len(v2) + 1 and not (repo / EXCLUSIONS_FILE_V3).exists()
    code, out = run(env, "exclusions", "--write", capsys=capsys)
    assert code == 0
    written = json.loads((repo / EXCLUSIONS_FILE_V3).read_text(encoding="utf-8"))
    assert written["rule"] == PIT_RULE_V3 and len(written["exclusions"]) == len(v2) + 1
    kept = {row["symbol"]: row for row in written["exclusions"]}
    assert kept[v2[0].symbol]["from_ns"] == v2[0].from_ns  # the v2 entry, not the snapshot's new date
    (repo / EXCLUSIONS_FILE_V3).write_bytes(b"{}\n")
    code, out = run(env, "exclusions", "--write", capsys=capsys)
    assert code == 1 and "new rule version" in str(out[-1]["refused"])


# ----------------------------------------------------------------------------- the review's cases (2027-01-01)


def january(env: Path, spans: dict[str, list[list[str | None]]]) -> None:
    (env / "bulk" / "universe-20270131.json").write_text(report("2027-01", spans), encoding="utf-8")


def test_a_member_leaving_in_the_month_after_a_month_end_load_is_a_tail_change(
    env: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Loaded as of the month's last day, the horizon is the next month start: the very instant a member that
    leaves next month is closed at."""
    pin(monkeypatch)
    transport = source([], last_daily="2026-12-31")
    run(env, "daily", "--as-of", "2026-12-31", "--write", capsys=capsys, transport=transport)
    code, _ = run(env, "load-catalog", "--apply", "--backup", str(env / "backups" / "a.db"), capsys=capsys)
    assert code == 0 and v3_rows(env)["AAAUSDT"] == [(M("2026-01"), None)]
    january(env, {"DEADUSDT": [["2026-01", None]], "NEWUSDT": [["2026-12", None]]})
    transport = source([], last_daily="2027-01-20")
    run(env, "daily", "--as-of", "2027-01-20", "--write", capsys=capsys, transport=transport)
    code, out = run(env, "load-catalog", "--apply", "--backup", str(env / "backups" / "b.db"), capsys=capsys)
    assert code == 0 and out[-1] == {"applied": True, "inserted": 1, "deleted": 1, "instruments": 0}
    assert v3_rows(env)["AAAUSDT"] == [(M("2026-01"), M("2027-01"))]


def test_a_refresh_fetches_the_eve_of_a_span_the_new_report_adds(
    env: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """BBBUSDT left in March and stopped trading on 2026-12-25; the January report brings it back. Its eve
    (2026-12-31) lies before the earlier file's as-of day and was never needed then: it is fetched now, and the
    dead symbol does not start."""
    pin(monkeypatch)

    def volume(symbol: str, at: datetime) -> float:
        return 0.0 if symbol == "BBBUSDT" and at >= day("2026-12-25") else 1000.0

    monkeypatch.setitem(source.__globals__, "quote_volume", volume)
    run(env, "daily", "--as-of", "2026-12-31", "--write", capsys=capsys, transport=source([], last_daily="2026-12-31"))
    run(env, "load-catalog", "--apply", "--backup", str(env / "backups" / "a.db"), capsys=capsys)
    january(
        env,
        {
            "AAAUSDT": [["2026-01", None]],
            "DEADUSDT": [["2026-01", None]],
            "NEWUSDT": [["2026-12", None]],
            "BBBUSDT": [["2027-01", None]],
        },
    )
    code, out = run(env, "spans", capsys=capsys)  # the days file was made for the December base
    assert code == 3 and "made for other spans" in str(out[-1]["check_failed"])
    seen: list[str] = []
    transport = source(seen, last_daily="2027-01-20")
    code, _ = run(env, "daily", "--as-of", "2027-01-20", "--write", capsys=capsys, transport=transport)
    assert code == 0 and any("BBBUSDT-1d-2026-12-31.zip" in url for url in seen)
    assert not any("BBBUSDT-1d-2026-12-30.zip" in url for url in seen)  # only the day that is needed
    doc = json.loads((env / "run" / "universe-v3" / "universe-v3-days-20270120.json").read_text(encoding="utf-8"))
    assert doc["symbols"]["BBBUSDT"]["zero"][0] == "2026-12-31"
    code, out = run(env, "load-catalog", "--apply", "--backup", str(env / "backups" / "b.db"), capsys=capsys)
    assert code == 0 and out[-1] == {"applied": True, "inserted": 0, "deleted": 0, "instruments": 0}
    assert v3_rows(env)["BBBUSDT"] == [(M("2026-01"), M("2026-03"))]


def test_a_refused_daily_listing_is_exit_4_and_keeps_what_was_fetched(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []
    transport = source(seen, refuse="daily%2Fklines%2FNEWUSDT")
    code, out = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=transport)
    assert any("daily%2Fklines%2FNEWUSDT" in url for url in seen)
    assert code == 4 and "refused_by_source" in out[-1]
    doc = json.loads((env / "run" / "universe-v3" / "universe-v3-days-20261220.json").read_text(encoding="utf-8"))
    assert doc["complete"] is False and sorted(doc["symbols"]) == ["AAAUSDT", "BBBUSDT", "DEADUSDT"]
    before = len(seen)
    code, out = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source(seen))
    assert code == 0 and out[-1]["todo"] == 1 and out[-1]["complete"] is True
    assert all("NEWUSDT" in url for url in seen[before:])  # the finished symbols are not asked again


def test_an_as_of_day_the_source_has_not_published_yet_is_not_written_as_missing(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    transport = source([], last_daily="2026-12-19")
    code, out = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=transport)
    assert code == 3 and "not published" in str(out[-1]["check_failed"])
    doc = json.loads((env / "run" / "universe-v3" / "universe-v3-days-20261220.json").read_text(encoding="utf-8"))
    assert doc["complete"] is False and sorted(doc["symbols"]) == ["BBBUSDT"]  # the others wait for the day
    code, out = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source([]))
    assert code == 0 and out[-1]["todo"] == 3
    doc = json.loads((env / "run" / "universe-v3" / "universe-v3-days-20261220.json").read_text(encoding="utf-8"))
    assert doc["complete"] is True and doc["symbols"]["AAAUSDT"]["missing"] == []


def test_a_refresh_one_day_later_still_sees_that_the_day_is_not_published(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The day before the as-of day was decided by the earlier file: it is read again only to tell "not published
    yet" from "no bar"."""
    early = source([], last_daily="2026-12-19")
    code, _ = run(env, "daily", "--as-of", "2026-12-19", "--write", capsys=capsys, transport=early)
    assert code == 0
    code, out = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=early)
    assert code == 3 and "not published" in str(out[-1]["check_failed"])
    doc = json.loads((env / "run" / "universe-v3" / "universe-v3-days-20261220.json").read_text(encoding="utf-8"))
    assert doc["complete"] is False
    assert all("2026-12-20" not in entry["missing"] for entry in doc["symbols"].values())
    code, out = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source([]))
    assert code == 0 and out[-1]["complete"] is True
    doc = json.loads((env / "run" / "universe-v3" / "universe-v3-days-20261220.json").read_text(encoding="utf-8"))
    assert doc["symbols"]["DEADUSDT"]["zero"][-1] == "2026-12-20" and doc["symbols"]["AAAUSDT"]["missing"] == []


def test_the_days_file_never_looks_like_a_universe_report_to_the_bulk_tools(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """F-040: `qr-bulk-download` and `tools/run_data_queue.py` take the newest `bulk/universe-*.json` for the
    universe report. The days file sat there once, sorted last, and the download failed on it."""
    code, _ = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source([]))
    assert code == 0 and (env / "run" / "universe-v3" / "universe-v3-days-20261220.json").exists()
    newest = max((env / "bulk").glob("universe-*.json"))
    assert newest.name == "universe-20261231.json" and "months" in json.loads(newest.read_text(encoding="utf-8"))
    run(env, "spans", "--write", capsys=capsys)
    assert sorted(p.name for p in (env / "bulk").iterdir()) == ["universe-20261231.json"]


def test_an_as_of_day_after_the_report_s_last_month_is_refused(env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A load as of such a day would fix December's members for January days the next report decides, and every
    later refresh would be refused as a change of the past (review of the whole change, 2027-01-02)."""
    seen: list[str] = []
    code, _ = run(env, "daily", "--as-of", "2027-01-01", "--write", capsys=capsys, transport=source(seen))
    assert code == 3 and seen == [] and not list(env.rglob("universe-v3-days-*"))
    code, _ = run(env, "daily", "--as-of", "2026-12-31", capsys=capsys, transport=source(seen))
    assert code == 0  # the last day of the last month is still allowed

    # a days file that claims a later as-of day is not computed from either
    code, _ = run(env, "daily", "--as-of", "2026-12-20", "--write", capsys=capsys, transport=source([]))
    assert code == 0
    path = env / "run" / "universe-v3" / "universe-v3-days-20261220.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["as_of"] = "2027-01-05"
    path.write_text(json.dumps(doc), encoding="utf-8")
    for entry in doc["symbols"].values():
        entry["until"] = "2027-01-05"  # a file that agrees with itself: only the as-of check can refuse it
    path.write_text(json.dumps(doc), encoding="utf-8")
    code, out = run(env, "spans", capsys=capsys)
    assert code == 3 and "end of the report's last month" in json.dumps(out)
