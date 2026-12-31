"""`bulk.s3.listing` on truncated pages (plan bulkport, step 2): a page without a .zip, a NextMarker, a marker that
does not advance, a truncated page without any key. The plain pagination is held by `tests/bulk/test_extras.py`."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from quant_research.bulk.s3 import listing

HEAD = "<ListBucketResult>"
TAIL = "</ListBucketResult>"


def entry(key: str, size: int = 1, modified: str = "L") -> str:
    return f"<Contents><Key>{key}</Key><Size>{size}</Size><LastModified>{modified}</LastModified></Contents>"


def page(*entries: str, truncated: bool, next_marker: str | None = None) -> str:
    marker = f"<NextMarker>{next_marker}</NextMarker>" if next_marker is not None else ""
    return f"{HEAD}<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>{marker}{''.join(entries)}{TAIL}"


def serve(pages: dict[str, str], seen: list[str]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(r: httpx.Request) -> httpx.Response:
        marker = r.url.params["marker"]
        seen.append(marker)
        assert len(seen) <= 10, "the listing keeps asking: it does not end"
        return httpx.Response(200, text=pages[marker])

    return handler


def test_listing_goes_past_a_truncated_first_page_without_a_zip() -> None:
    """The marker was the last ZIP key: with none on the first page `out[-1]` raised IndexError."""
    pages = {
        "": page(entry("p/a.txt"), entry("p/b.txt"), truncated=True),
        "p/b.txt": page(entry("p/c.zip", 7, "L3"), truncated=False),
    }
    seen: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(serve(pages, seen))) as client:
        assert listing(client, "p/") == [("p/c.zip", 7, "L3")]
    assert seen == ["", "p/b.txt"]


def test_listing_goes_past_a_later_truncated_page_without_a_zip() -> None:
    """With a zip already listed the marker stayed on it: the same page was asked for again, without end."""
    pages = {
        "": page(entry("p/a.zip", 3, "L1"), truncated=True),
        "p/a.zip": page(entry("p/a.zip.CHECKSUM"), entry("p/b.txt"), truncated=True),
        "p/b.txt": page(entry("p/c.zip", 4, "L2"), truncated=False),
    }
    seen: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(serve(pages, seen))) as client:
        assert listing(client, "p/") == [("p/a.zip", 3, "L1"), ("p/c.zip", 4, "L2")]
    assert seen == ["", "p/a.zip", "p/b.txt"]


def test_listing_follows_the_next_marker_the_answer_names() -> None:
    pages = {
        "": page(entry("p/a.zip", 3, "L1"), truncated=True, next_marker="p/m"),
        "p/m": page(entry("p/z.zip", 4, "L2"), truncated=False),
    }
    seen: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(serve(pages, seen))) as client:
        assert listing(client, "p/") == [("p/a.zip", 3, "L1"), ("p/z.zip", 4, "L2")]
    assert seen == ["", "p/m"]


def test_listing_refuses_a_truncated_page_without_any_key() -> None:
    """Truncated and empty: there is nothing to continue from, and it is not 'the source has no files'."""
    seen: list[str] = []
    with (
        httpx.Client(transport=httpx.MockTransport(serve({"": page(truncated=True)}, seen))) as client,
        pytest.raises(httpx.HTTPError, match="truncated"),
    ):
        listing(client, "p/")
    assert seen == [""]


def test_listing_refuses_a_marker_that_does_not_advance() -> None:
    """A source that answers the same truncated page for its own marker would be asked forever."""
    same = page(entry("p/a.zip", 3, "L1"), truncated=True)
    seen: list[str] = []
    with (
        httpx.Client(transport=httpx.MockTransport(serve({"": same, "p/a.zip": same}, seen))) as client,
        pytest.raises(httpx.HTTPError, match="does not advance"),
    ):
        listing(client, "p/")
    assert seen == ["", "p/a.zip"]
