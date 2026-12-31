"""bulkport (2026-12-31): tools/bulk_universe.py writes under the data root it is given (it wrote to a repo-relative
`C:/dev/qr-data/bulk` on Linux), and its own S3 listing ends on a page it cannot continue from. No network: every
request is answered by a `httpx.MockTransport`."""

from __future__ import annotations

import io
import json
import runpy
import types
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "bulk_universe.py"))
KLINES = "data/futures/um/monthly/klines/"


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")
LIST_S3 = _fn("list_s3")


def no_sleep(_seconds: float) -> None:
    """The tool paces its requests with sleeps: a test never waits."""


def ms(year: int, month: int, day: int = 1) -> int:
    return int(datetime(year, month, day, tzinfo=UTC).timestamp() * 1000)


def monthly_row(open_ms: int, quote_volume: float) -> list[object]:
    return [open_ms, "1", "1", "1", "1", "1", open_ms + 1, str(quote_volume), 1, "1", "1", "0"]


def zip_of(text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("d.csv", text)
    return buffer.getvalue()


def bucket(prefixes: list[str], keys: list[tuple[str, int]], *, echo: str) -> str:
    body = f"<ListBucketResult><Prefix>{echo}</Prefix><IsTruncated>false</IsTruncated>"
    body += "".join(f"<Contents><Key>{k}</Key><Size>{s}</Size></Contents>" for k, s in keys)
    body += "".join(f"<CommonPrefixes><Prefix>{p}</Prefix></CommonPrefixes>" for p in prefixes)
    return body + "</ListBucketResult>"


def source(seen: list[str]) -> httpx.MockTransport:
    """Three folders: two perpetuals REST knows and one it has forgotten (its volume comes from the bulk 1d files);
    a dated delivery contract that is not a perpetual."""
    volumes = {
        "AAAUSDT": [monthly_row(ms(2024, m), 300.0) for m in (1, 2, 3)],
        "BBBUSDT": [monthly_row(ms(2024, 1), 200.0), monthly_row(ms(2024, 2), 50.0), monthly_row(ms(2024, 3), 50.0)],
    }
    day_file = f"{KLINES}OLDUSDT/1d/OLDUSDT-1d-2024-02.zip"
    day_rows = "open_time,open,high,low,close,volume,close_time,quote_volume\n" + "".join(
        f"{ms(2024, 2, d)},1,1,1,1,1,{ms(2024, 2, d) + 1},50.0\n" for d in (1, 2)
    )

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(str(r.url))
        if r.url.host == "fapi.binance.com":
            symbol = r.url.params["symbol"]
            if symbol in volumes:
                return httpx.Response(200, json=volumes[symbol], headers={"x-mbx-used-weight-1m": "2"})
            return httpx.Response(400, text='{"code":-1121,"msg":"Invalid symbol."}')
        if r.url.host == "data.binance.vision":
            assert r.url.path == "/" + day_file
            return httpx.Response(200, content=zip_of(day_rows))
        prefix = r.url.params["prefix"]
        if prefix == KLINES:
            folders = [f"{KLINES}{s}/" for s in ("AAAUSDT", "BBBUSDT", "OLDUSDT", "BTCUSDT_240329")]
            return httpx.Response(200, text=bucket(folders, [], echo=prefix))
        if prefix == f"{KLINES}OLDUSDT/1d/":
            return httpx.Response(200, text=bucket([], [(day_file, 10), (day_file + ".CHECKSUM", 1)], echo=prefix))
        symbol = prefix.removeprefix(KLINES).split("/")[0]
        assert prefix == f"{KLINES}{symbol}/1m/"
        files = [(f"{prefix}{symbol}-1m-2024-{m:02d}.zip", 1000 * m) for m in (1, 2, 3)]
        return httpx.Response(200, text=bucket([], files, echo=prefix))

    return httpx.MockTransport(handler)


def run(root: Path, *extra: str) -> tuple[int, list[str]]:
    seen: list[str] = []
    with httpx.Client(transport=source(seen)) as client:
        code = MAIN(["--root", str(root), "--k", "2", "--warmup-months", "0", *extra], client=client, sleep=no_sleep)
    return code, seen


def test_the_universe_file_is_written_under_the_given_root_and_nowhere_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, cwd = tmp_path / "data", tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    code, _seen = run(root)
    assert code == 0
    written = sorted((root / "bulk").glob("universe-*.json"))
    assert len(written) == 1
    assert sorted(p.name for p in (root / "bulk").iterdir()) == [written[0].name]
    assert list(cwd.iterdir()) == []  # the old default was a repo-relative "C:/dev/qr-data/bulk" on Linux


def test_the_file_holds_the_point_in_time_union_and_the_member_month_sizes(tmp_path: Path) -> None:
    code, seen = run(tmp_path)
    assert code == 0
    report = json.loads(next((tmp_path / "bulk").glob("universe-*.json")).read_text(encoding="utf-8"))
    assert report["k"] == 2 and report["usdt_perpetuals"] == 3 and report["symbols_listed"] == 4
    assert report["months"] == ["2024-01", "2024-02", "2024-03"]
    # A month's members are the top 2 of the month BEFORE it (point in time; the first month has none).
    # January volume: AAA 300, BBB 200 -> February's members. February volume: AAA 300, OLD 100 (its two daily
    # rows of the bulk 1d file), BBB 50 -> March's members.
    assert report["spans"] == {
        "AAAUSDT": [["2024-02", None]],
        "BBBUSDT": [["2024-02", "2024-03"]],
        "OLDUSDT": [["2024-03", None]],
    }
    assert report["volume_recovered_from_bulk_1d"] == {"OLDUSDT": 1}
    assert list(report["volume_failures"]) == ["OLDUSDT"]
    assert report["kline_1m_zip_bytes_full_history"] == 3 * 6000
    assert report["kline_1m_zip_bytes_member_months"] == (2000 + 3000) + 2000 + 3000
    assert not any("BTCUSDT_240329" in url and "fapi" in url for url in seen)  # a dated contract is never asked


def test_the_root_defaults_to_the_data_root_of_the_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "from-env"))
    with httpx.Client(transport=source([])) as client:
        assert MAIN(["--k", "2", "--warmup-months", "0"], client=client, sleep=no_sleep) == 0
    assert len(list((tmp_path / "from-env" / "bulk").glob("universe-*.json"))) == 1


def test_the_tools_own_listing_refuses_a_truncated_page_it_cannot_continue_from() -> None:
    """`keys[-1][0] if keys else prefixes[-1]` raised IndexError on a truncated page without a key or a folder."""

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<ListBucketResult><IsTruncated>true</IsTruncated></ListBucketResult>")

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(httpx.HTTPError, match="truncated"),
    ):
        LIST_S3(client, "p/", delimiter=False, sleep=no_sleep)


@pytest.mark.parametrize("named", [True, False])
def test_the_tools_own_listing_joins_the_folders_of_two_pages(named: bool) -> None:
    """Review: the continuation line never ran in a test. With a NextMarker the next page starts after it; without
    one, after the greatest key or folder of the page."""
    first = (
        "<ListBucketResult><Prefix>p/</Prefix><IsTruncated>true</IsTruncated>"
        + ("<NextMarker>p/B/</NextMarker>" if named else "")
        + "<Contents><Key>p/0.txt</Key><Size>5</Size></Contents>"
        "<CommonPrefixes><Prefix>p/A/</Prefix></CommonPrefixes><CommonPrefixes><Prefix>p/B/</Prefix></CommonPrefixes>"
        "</ListBucketResult>"
    )
    second = (
        "<ListBucketResult><Prefix>p/</Prefix><IsTruncated>false</IsTruncated>"
        "<CommonPrefixes><Prefix>p/C/</Prefix></CommonPrefixes></ListBucketResult>"
    )
    markers: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        assert r.url.params["delimiter"] == "/"
        markers.append(r.url.params["marker"])
        return httpx.Response(200, text={"": first, "p/B/": second}[r.url.params["marker"]])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        prefixes, keys = LIST_S3(client, "p/", delimiter=True, sleep=no_sleep)
    assert prefixes == ["p/A/", "p/B/", "p/C/"]
    assert keys == [("p/0.txt", 5)]
    assert markers == ["", "p/B/"]


def test_the_tools_own_listing_refuses_a_marker_that_does_not_advance() -> None:
    calls: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(r.url.params["marker"])
        assert len(calls) <= 5, "the listing keeps asking"
        return httpx.Response(
            200,
            text="<ListBucketResult><IsTruncated>true</IsTruncated>"
            "<Contents><Key>p/a.zip</Key><Size>1</Size></Contents></ListBucketResult>",
        )

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(httpx.HTTPError, match="does not advance"),
    ):
        LIST_S3(client, "p/", delimiter=False, sleep=no_sleep)
    assert calls == ["", "p/a.zip"]
