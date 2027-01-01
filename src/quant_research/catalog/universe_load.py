"""Instrument rows and point-in-time universe membership (design v2.1 §5.3, §5.4; phase-1 completion 4b).

Sources, all already captured:
- Binance UM exchangeInfo snapshot -> instrument rows (contract-size prefix such as 1000SHIB becomes
  base SHIB with multiplier 1000; settled contracts get delist_ns). Universe symbols that are no longer
  listed get a row whose base comes from the symbol (onboard unknown).
- bulk universe report spans -> rule `binance.um.pit_top100.v1` (month starts, end exclusive).
- collector.universe records (one per collector start and per daily refresh that changed a list)
  -> rules `binance.um.collector_top.v1` and
  `upbit.collector_krw.v1`: what the live collectors actually covered, as of each start.
Lineage links (MATIC -> POL) need a curated source and are not created here.
Idempotent: instruments are found by (venue, symbol, market type); memberships by their primary key.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from quant_research.catalog.store import Catalog, CatalogError, Instrument, MarketType
from quant_research.catalog.universe_v2 import Exclusion, v2_spans
from quant_research.catalog.universe_v3 import PIT_RULE_V3

PERPETUAL_DELIVERY_MS = 4_000_000_000_000  # perpetuals carry a far-future deliveryDate (year 2100)
_PREFIX = re.compile(r"^(1000000|100000|10000|1000|1M)([A-Z].*)$")
_MULTIPLIER = {"1000000": 1e6, "100000": 1e5, "10000": 1e4, "1000": 1e3, "1M": 1e6}
PIT_RULE_V1 = "binance.um.pit_top100.v1"
PIT_RULE_V2 = "binance.um.pit_top100.v2"  # v1 without the non-crypto products (`catalog.universe_v2`, c3reg)
PIT_RULE = PIT_RULE_V1  # c1 / c2 and every tool that does not choose a rule stay on v1
# `CampaignConfig.universe` -> rule version; v3 = v2 without the contracts that stopped trading (univ3, ADR-095)
UNIVERSE_RULES = {"v1": PIT_RULE_V1, "v2": PIT_RULE_V2, "v3": PIT_RULE_V3}
COLLECTOR_BINANCE_RULE = "binance.um.collector_top.v1"
COLLECTOR_UPBIT_RULE = "upbit.collector_krw.v1"

Span = tuple[int, int | None]


def split_multiplier(asset: str) -> tuple[str, float]:
    m = _PREFIX.match(asset)
    return (m.group(2), _MULTIPLIER[m.group(1)]) if m else (asset, 1.0)


def month_start_ns(month: str) -> int:
    y, mo = (int(x) for x in month.split("-"))
    return int(datetime(y, mo, 1, tzinfo=UTC).timestamp()) * 10**9


def binance_um_instrument(s: Mapping[str, object]) -> Instrument:
    base, mult = split_multiplier(str(s["baseAsset"]))
    contract = str(s["contractType"])
    market: MarketType = "usdm_perp" if contract.endswith("PERPETUAL") else "usdm_future"
    delivery = int(str(s["deliveryDate"]))
    delisted = s.get("status") != "TRADING" and delivery < PERPETUAL_DELIVERY_MS
    return Instrument(
        "binance",
        str(s["symbol"]),
        base,
        str(s["quoteAsset"]),
        market,
        onboard_ns=int(str(s["onboardDate"])) * 10**6,
        delist_ns=delivery * 10**6 if delisted else None,
        contract_multiplier=mult,
    )


def collector_spans(records: Sequence[tuple[int, Sequence[str]]]) -> dict[str, list[Span]]:
    """Membership spans from successive universe snapshots (each valid until the next one)."""
    spans: dict[str, list[Span]] = {}
    open_from: dict[str, int] = {}
    for at, members in sorted(records, key=lambda r: r[0]):
        now = set(members)
        for sym in [s for s in open_from if s not in now]:
            spans.setdefault(sym, []).append((open_from.pop(sym), at))
        for sym in sorted(now - set(open_from)):
            open_from[sym] = at
    for sym, start in open_from.items():
        spans.setdefault(sym, []).append((start, None))
    return {k: sorted(v) for k, v in sorted(spans.items())}


@dataclass(frozen=True, slots=True)
class LoadResult:
    instruments: int
    memberships: int


def load_universe(
    catalog: Catalog,
    exchange_symbols: Sequence[Mapping[str, object]],
    pit_spans: Mapping[str, Sequence[Sequence[str | None]]],  # universe report "spans": [start, end|null] months
    upbit_markets: Sequence[Mapping[str, object]],
    collector_universes: Sequence[tuple[int, Mapping[str, Sequence[str]]]],
) -> LoadResult:
    added = members = 0
    ids: dict[tuple[str, str], int] = {
        (str(r[0]), str(r[1])): int(r[2])
        for r in catalog.conn.execute("select venue, venue_symbol, instrument_id from instrument")
    }

    def ensure(i: Instrument) -> int:
        nonlocal added
        key = (i.venue, i.venue_symbol)
        if key not in ids:
            ids[key] = catalog.add_instrument(i)
            added += 1
        return ids[key]

    def member(instrument_id: int, rule: str, span: Span) -> None:
        nonlocal members
        try:
            catalog.add_membership(instrument_id, rule, from_ns=span[0], to_ns=span[1])
            members += 1
        except sqlite3.IntegrityError:
            pass  # already loaded (primary key instrument, rule, from)

    with catalog.transaction():
        for s in exchange_symbols:
            ensure(binance_um_instrument(s))
        for symbol, sym_spans in sorted(pit_spans.items()):
            iid = ensure(Instrument("binance", symbol, symbol.removesuffix("USDT"), "USDT", "usdm_perp"))
            for start, end in sym_spans:
                member(iid, PIT_RULE, (month_start_ns(str(start)), None if end is None else month_start_ns(str(end))))
        for m in upbit_markets:
            quote, _, base = str(m["market"]).partition("-")
            if quote == "KRW":
                ensure(Instrument("upbit", str(m["market"]), base, "KRW", "spot"))
        for rule, venue, field in (
            (COLLECTOR_BINANCE_RULE, "binance", "binance_um"),
            (COLLECTOR_UPBIT_RULE, "upbit", "upbit_krw"),
        ):
            for symbol, sym_spans in collector_spans([(at, u.get(field, [])) for at, u in collector_universes]).items():
                if (venue, symbol) not in ids:
                    continue  # not in the reference snapshots (should not happen; counted by the caller)
                for span in sym_spans:
                    member(ids[(venue, symbol)], rule, span)
    return LoadResult(added, members)


def rule_rows(catalog: Catalog, rule: str) -> list[tuple[int, str, int, int | None]]:
    rows = catalog.conn.execute(
        "select m.instrument_id, i.venue_symbol, m.from_ns, m.to_ns from universe_membership m join instrument i "
        "using (instrument_id) where m.rule_version = ? order by m.instrument_id, m.from_ns",
        (rule,),
    ).fetchall()
    return [(int(r[0]), str(r[1]), int(r[2]), None if r[3] is None else int(r[3])) for r in rows]


def v2_membership(catalog: Catalog, exclusions: Sequence[Exclusion]) -> list[tuple[int, int, int | None]]:
    """The rows (instrument, from, to) rule v2 would hold: v1's rows with each excluded symbol cut (no I/O beyond
    reading v1). Never adds a member."""
    by_symbol: dict[str, list[Span]] = {}
    ids: dict[str, int] = {}
    for iid, symbol, start, end in rule_rows(catalog, PIT_RULE_V1):
        if ids.setdefault(symbol, iid) != iid:  # a relisted symbol as a second instrument: spans would merge
            raise CatalogError(f"{PIT_RULE_V1} holds {symbol} under two instruments ({ids[symbol]}, {iid})")
        by_symbol.setdefault(symbol, []).append((start, end))
    kept = v2_spans(by_symbol, exclusions)
    return sorted((ids[s], a, b) for s, spans in kept.items() for a, b in spans)


def load_universe_v2(catalog: Catalog, exclusions: Sequence[Exclusion]) -> int:
    """Insert rule v2's rows (only INSERT; v1 is never touched). Idempotent: when v2 rows exist they must equal
    what v2 would hold, else `CatalogError` (a changed list is a new rule version). Returns rows inserted."""
    want = v2_membership(catalog, exclusions)
    if not want:
        raise CatalogError(f"{PIT_RULE_V1} has no rows to derive {PIT_RULE_V2} from: load the v1 universe first")
    have = sorted((iid, a, b) for iid, _, a, b in rule_rows(catalog, PIT_RULE_V2))
    if have:
        if have != want:
            raise CatalogError(
                f"{PIT_RULE_V2} holds {len(have)} rows but v1 and the frozen list now give {len(want)} other rows: "
                "v1 or the exclusion list changed since v2 was loaded (either is a new rule version)"
            )
        return 0
    with catalog.transaction():
        for iid, a, b in want:
            catalog.add_membership(iid, PIT_RULE_V2, from_ns=a, to_ns=b)
    return len(want)


# ----------------------------------------------------------------------------- rule v3 (univ3, ADR-095)


@dataclass(frozen=True, slots=True)
class V3Load:
    inserted: int
    deleted: int
    instruments: int


def rule_spans(catalog: Catalog, rule: str) -> dict[str, list[tuple[int, int | None]]]:
    """A rule's rows as {symbol: spans}; a symbol held under two instruments is refused (its spans would merge)."""
    ids: dict[str, int] = {}
    out: dict[str, list[tuple[int, int | None]]] = {}
    for iid, symbol, start, end in rule_rows(catalog, rule):
        if ids.setdefault(symbol, iid) != iid:
            raise CatalogError(f"{rule} holds {symbol} under two instruments ({ids[symbol]}, {iid})")
        out.setdefault(symbol, []).append((start, end))
    return out


def load_universe_v3(
    catalog: Catalog, spans: Mapping[str, Sequence[tuple[int, int | None]]], *, loaded_until_ns: int | None
) -> V3Load:
    """Bring the catalog's v3 rows to `spans` (v1, v2 and every other rule are never touched). The past cannot
    change: with rows already loaded up to `loaded_until_ns` (the time the last load knew everything before), a
    span that ended by then must be there unchanged, no span may appear or disappear before it, and a span still
    running then may only get another end after it. Otherwise `CatalogError`, and nothing is written. Only the tail
    is replaced, in one transaction; a symbol without an instrument row gets one (onboard unknown)."""
    want = {(symbol, start, end) for symbol, rows in spans.items() for start, end in rows}
    if not want:
        raise CatalogError(f"nothing to load for {PIT_RULE_V3}")
    have = {(symbol, start, end) for _, symbol, start, end in rule_rows(catalog, PIT_RULE_V3)}
    if have and loaded_until_ns is None:
        raise CatalogError(f"{PIT_RULE_V3} holds {len(have)} rows but there is no record of the load that wrote them")
    if not have and loaded_until_ns is not None:
        raise CatalogError(f"a load up to {loaded_until_ns} is recorded but the catalog has no v3 rows")
    if loaded_until_ns is not None:
        until = loaded_until_ns

        def before(rows: set[tuple[str, int, int | None]]) -> set[tuple[str, int, int]]:
            """Who was a member when, up to `until`: a row that ends exactly there and one still open are the same."""
            return {(s, a, until if b is None or b > until else b) for s, a, b in rows if a < until}

        changed = sorted(before(have) ^ before(want))
        if changed:
            symbol, start, end = changed[0]
            raise CatalogError(
                f"{PIT_RULE_V3}: the membership of {symbol} before the last load ({until}) differs now, at the span "
                f"({start}, {end}) ({len(changed)} such rows): the past of a rule cannot change"
            )
    ids: dict[str, int] = {}
    for iid, symbol in catalog.conn.execute(
        "select instrument_id, venue_symbol from instrument where venue = 'binance' and market_type = 'usdm_perp'"
    ):
        if ids.setdefault(str(symbol), int(iid)) != int(iid):
            raise CatalogError(f"the catalog holds {symbol} under two instruments ({ids[str(symbol)]}, {iid})")
    added = 0
    with catalog.transaction():
        for symbol, start, _ in sorted(have - want, key=lambda row: (row[0], row[1])):
            catalog.conn.execute(
                "delete from universe_membership where instrument_id = ? and rule_version = ? and from_ns = ?",
                (ids[symbol], PIT_RULE_V3, start),
            )
        for symbol, start, end in sorted(want - have, key=lambda row: (row[0], row[1])):
            if symbol not in ids:
                ids[symbol] = catalog.add_instrument(
                    Instrument("binance", symbol, symbol.removesuffix("USDT"), "USDT", "usdm_perp")
                )
                added += 1
            catalog.add_membership(ids[symbol], PIT_RULE_V3, from_ns=start, to_ns=end)
    return V3Load(len(want - have), len(have - want), added)
