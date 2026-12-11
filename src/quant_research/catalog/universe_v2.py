"""Rule `binance.um.pit_top100.v2`: the v1 members without the non-crypto products (c3reg, user decision 2026-12-11).

Non-crypto = what the Binance UM exchangeInfo snapshot classifies as `TRADIFI_PERPETUAL` (equities, commodities,
FX, pre-IPO) or as an `INDEX` underlying, plus a reviewed list of gold tokens and the stablecoin that the exchange
lists as plain coins (`MANUAL_EXCLUSIONS`). Each product is cut from its own onboard date on: a ticker that was a
crypto token before it was reused for an equity (ANT, NU) keeps its earlier membership. Vacated slots are not
refilled (v2 never adds a member). The list is frozen in `EXCLUSIONS_FILE` and pinned by `EXCLUSIONS_SHA256`;
a later listing is a new rule version, never an edit of this one. Pure: no I/O.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Literal

ExclusionClass = Literal["tradfi", "index", "gold_token", "stablecoin"]
Source = Literal["snapshot", "manual"]
Span = tuple[int, int | None]

EXCLUSIONS_FILE = "docs/universe/pit_top100-v2-exclusions.json"
EXCLUSIONS_SHA256 = "404ddc63d8cf8d5f26eebd31b13a59af90bbe0c342acf8ebfa66ce40936cf178"  # snapshot 2026-12-10T23
EXCLUSION_CLASSES: tuple[ExclusionClass, ...] = ("tradfi", "index", "gold_token", "stablecoin")


@dataclass(frozen=True, slots=True)
class Exclusion:
    symbol: str
    cls: ExclusionClass
    detail: str  # the exchange's underlyingType, or the manual entry's label
    from_ns: int  # cut from here on (onboard date; 0 = its whole life)
    source: Source
    reason: str


@dataclass(frozen=True, slots=True)
class ManualExclusion:
    symbol: str
    cls: ExclusionClass
    detail: str
    reason: str


MANUAL_EXCLUSIONS: tuple[ManualExclusion, ...] = (
    ManualExclusion("PAXGUSDT", "gold_token", "RWA gold", "tokenised gold (exchange subtype RWA), not a crypto asset"),
    ManualExclusion("XAUTUSDT", "gold_token", "RWA gold", "tokenised gold (exchange subtype RWA), not a crypto asset"),
    ManualExclusion("USDCUSDT", "stablecoin", "USD stablecoin", "a USD stablecoin quoted in USDT: no crypto risk"),
    ManualExclusion(
        "FOOTBALLUSDT",
        "index",
        "delisted index",
        "Binance fan token index perpetual, settled before the 2026-12-10 snapshot (class not in the snapshot: "
        "unverified)",
    ),
)


def classify(symbols: Sequence[Mapping[str, object]]) -> list[Exclusion]:
    """The snapshot's own classes: every TradFi perpetual and every index underlying, from its onboard date."""
    out: list[Exclusion] = []
    for s in symbols:
        contract, underlying = str(s["contractType"]), str(s["underlyingType"])
        onboard_ns = int(str(s["onboardDate"])) * 10**6
        if contract == "TRADIFI_PERPETUAL":
            out.append(Exclusion(str(s["symbol"]), "tradfi", underlying, onboard_ns, "snapshot", "contractType"))
        elif underlying == "INDEX":
            out.append(Exclusion(str(s["symbol"]), "index", underlying, onboard_ns, "snapshot", "underlyingType"))
    return sorted(out, key=lambda e: e.symbol)


def build_exclusions(
    symbols: Sequence[Mapping[str, object]], manual: Sequence[ManualExclusion] = MANUAL_EXCLUSIONS
) -> list[Exclusion]:
    """`classify` plus the manual entries; a manual symbol in the snapshot takes its onboard date, one that is not
    there (settled) is cut over its whole life. The exchange's class wins over a manual entry for the same symbol."""
    out = {e.symbol: e for e in classify(symbols)}
    onboard = {str(s["symbol"]): int(str(s["onboardDate"])) * 10**6 for s in symbols}
    for m in manual:
        if m.symbol not in out:
            out[m.symbol] = Exclusion(m.symbol, m.cls, m.detail, onboard.get(m.symbol, 0), "manual", m.reason)
    return [out[k] for k in sorted(out)]


def excluded_spans(spans: Sequence[Span], from_ns: int) -> list[Span]:
    """The parts of `spans` before `from_ns` (end exclusive); never longer than the input."""
    out: list[Span] = []
    for start, end in spans:
        if start >= from_ns:
            continue
        out.append((start, from_ns if end is None or end > from_ns else end))
    return out


def v2_spans(v1: Mapping[str, Sequence[Span]], exclusions: Sequence[Exclusion]) -> dict[str, list[Span]]:
    """v1 membership spans with each excluded symbol cut from its `from_ns`; symbols left with nothing drop out."""
    cut = {e.symbol: e.from_ns for e in exclusions}
    out: dict[str, list[Span]] = {}
    for symbol, spans in sorted(v1.items()):
        kept = excluded_spans(spans, cut[symbol]) if symbol in cut else list(spans)
        if kept:
            out[symbol] = kept
    return out


def exclusions_json(exclusions: Sequence[Exclusion], *, snapshot: str) -> bytes:
    """Canonical bytes (sorted keys, LF, trailing newline) so the file's sha256 is stable."""
    doc = {"rule": "binance.um.pit_top100.v2", "snapshot": snapshot, "exclusions": [asdict(e) for e in exclusions]}
    return (json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8")


def load_exclusions(raw: bytes, *, sha256: str) -> list[Exclusion]:
    """Parse the frozen file; refuses bytes whose sha256 is not the pinned one."""
    got = hashlib.sha256(raw).hexdigest()
    if got != sha256:
        raise ValueError(f"exclusion file sha256 {got} is not the pinned {sha256}")
    doc = json.loads(raw)
    out: list[Exclusion] = []
    for row in doc["exclusions"]:
        cls: list[ExclusionClass] = [c for c in EXCLUSION_CLASSES if c == row["cls"]]
        source: list[Source] = [s for s in ("snapshot", "manual") if s == row["source"]]
        if not cls or not source:
            raise ValueError(f"exclusion row {row!r}: unknown class or source")
        symbol, detail, reason = str(row["symbol"]), str(row["detail"]), str(row["reason"])
        out.append(Exclusion(symbol, cls[0], detail, int(row["from_ns"]), source[0], reason))
    return out
