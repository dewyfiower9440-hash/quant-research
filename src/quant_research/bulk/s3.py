"""data.binance.vision S3 listing and universe month selection, shared by the bulk runners."""

from __future__ import annotations

import re
from collections.abc import Sequence

import httpx

S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"


def listing(client: httpx.Client, prefix: str) -> list[tuple[str, int, str]]:
    """(key, size, LastModified) of every .zip under `prefix`, following S3 pagination.

    The next page starts after the answer's NextMarker when it names one, else after the page's last .zip key, else
    (a truncated page without a .zip) after its last key of any kind. A truncated page without any key, or a marker
    that does not move, is an error: it is neither "no files at the source" nor something to ask for again."""
    out: list[tuple[str, int, str]] = []
    marker = ""
    while True:
        zips_before = len(out)
        last_key = ""
        r = client.get(S3, params={"prefix": prefix, "marker": marker})
        r.raise_for_status()
        if "<ListBucketResult" not in r.text:
            # a 200 that is not a listing (proxy or portal page, empty body) is not "no files at the source"
            raise httpx.HTTPError(f"S3 listing of {prefix!r} is not a ListBucketResult: {r.text[:80]!r}")
        for block in re.findall(r"<Contents>(.*?)</Contents>", r.text, flags=re.S):
            key = re.search(r"<Key>([^<]+)</Key>", block)
            size = re.search(r"<Size>(\d+)</Size>", block)
            mod = re.search(r"<LastModified>([^<]+)</LastModified>", block)
            if key:
                last_key = key.group(1)
            if key and size and mod and key.group(1).endswith(".zip"):
                out.append((key.group(1), int(size.group(1)), mod.group(1)))
        if "<IsTruncated>true</IsTruncated>" not in r.text:
            return out
        named = re.search(r"<NextMarker>([^<]+)</NextMarker>", r.text)
        following = named.group(1) if named else (out[-1][0] if len(out) > zips_before else last_key)
        if not following:
            raise httpx.HTTPError(f"S3 listing of {prefix!r} is truncated but names no key after {marker!r}")
        if following == marker:
            raise httpx.HTTPError(f"S3 listing of {prefix!r} does not advance past the marker {marker!r}")
        marker = following


def wanted_months(spans: Sequence[Sequence[str | None]], months: Sequence[str], warmup: int) -> set[str]:
    """Months of the membership spans (end exclusive), each extended `warmup` months back."""
    wanted: set[str] = set()
    for start, end in spans:
        lo = list(months).index(str(start)) - warmup
        hi = list(months).index(end) if end is not None else len(months)
        wanted |= set(months[max(0, lo) : hi])
    return wanted
