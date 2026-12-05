"""D4-1 cost calibration (ADR-077): per-symbol half spreads from the T0 one-second quotes, pure functions.

The table (`CostCalibration`) holds, from the J research blocks:
- `symbol_level`: a symbol's median hourly half spread (hours with >= `MIN_SAMPLES` valid samples only);
- `cells`: the median over hours of (symbol, UTC hour, volatility bucket) and of (symbol, UTC hour), kept only
  with >= `MIN_HOURS` hours (ADR-077 decision 1);
- `vol_edges`: a symbol's tercile edges of its hourly volatility (daily units), so a decision's `sigma_daily`
  picks the bucket;
- `adv_edges` / `adv_levels`: ADV decile edges and the median level per decile, for symbols without quotes;
- `month_level`: optional per-symbol, per-month levels for the older research windows (bar estimators times
  the J-block ratio, decision 2); a month level keeps the J-block hour / volatility shape (cell / level);
- `impact_k`: per-symbol impact k (decision 3; empty = the prior).
`lookup` walks cell -> hour -> symbol -> ADV decile and returns NaN when nothing applies, which
`CostModel.rate` reads as "use the prior". The id is the sha256 of the content (`cost-cal-v1:<12 hex>`)."""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import numpy as np
from numpy.typing import NDArray

F64 = NDArray[np.float64]
I64 = NDArray[np.int64]

HOUR_NS = 3_600 * 10**9
MIN_SAMPLES = 3_240  # one-second samples per hour: 90 % of the hour (ADR-077 decision 1)
MIN_HOURS = 10  # valid hours a cell needs
VERSION = "cost-cal-v1"
MIN_ESTIMATOR_RHO = 0.5  # decision 2: a bar estimator is used only with Spearman >= 0.5 against the quotes


def sample_half_spreads(bid: F64, ask: F64) -> F64:
    """(ask - bid) / (2 * mid) per sample; NaN for a non-positive bid or a crossed book."""
    bid = np.asarray(bid, dtype=np.float64)
    ask = np.asarray(ask, dtype=np.float64)
    out = np.full(bid.shape, np.nan)
    ok = (bid > 0) & (ask >= bid)
    out[ok] = (ask[ok] - bid[ok]) / (ask[ok] + bid[ok])
    return out


@dataclass(frozen=True, slots=True)
class HourStat:
    symbol: str
    hour_start_ns: int
    median: float
    samples: int


def hourly_half_spreads(symbols: Sequence[str], event_ns: I64, bid: F64, ask: F64) -> list[HourStat]:
    """Median half spread per (symbol, UTC hour) over the valid samples; hours with fewer than `MIN_SAMPLES`
    valid samples are left out (collector gaps, ADR-077 decision 1)."""
    if len(symbols) == 0:
        raise ValueError("no quote samples")
    hs = sample_half_spreads(bid, ask)
    hours = np.asarray(event_ns, dtype=np.int64) // HOUR_NS * HOUR_NS
    groups: dict[tuple[str, int], list[float]] = defaultdict(list)
    for s, h, v in zip(symbols, hours.tolist(), hs.tolist(), strict=True):
        if math.isfinite(v):
            groups[(s, int(h))].append(v)
    out = [
        HourStat(s, h, float(np.median(vals)), len(vals))
        for (s, h), vals in sorted(groups.items())
        if len(vals) >= MIN_SAMPLES
    ]
    return out


def _hour_of_day(ts_ns: int) -> int:
    return int(ts_ns // HOUR_NS) % 24


def _month(ts_ns: int) -> str:
    return datetime.fromtimestamp(ts_ns // 10**9, tz=UTC).strftime("%Y-%m")


def _shaped(base: float, cell: float, level: float) -> float:
    """`base` times the J-block shape cell / level (shape 1 when the level is 0)."""
    return base * cell / level if level > 0 else base


def bucket_of(value: float, edges: tuple[float, float]) -> int:
    """0 (calm), 1, 2 (volatile) by the two tercile edges."""
    return 0 if value <= edges[0] else 1 if value <= edges[1] else 2


@dataclass(frozen=True, slots=True)
class CostCalibration:
    symbol_level: Mapping[str, float]
    cells: Mapping[str, float]  # "SYM|h|b" and "SYM|h"
    vol_edges: Mapping[str, tuple[float, float]]
    adv_edges: tuple[float, ...]
    adv_levels: tuple[float, ...]
    month_level: Mapping[str, Mapping[str, float]] = field(default_factory=dict[str, Mapping[str, float]])
    impact_k: Mapping[str, float] = field(default_factory=dict[str, float])

    def __post_init__(self) -> None:
        """Every stored number is finite: a NaN would make `lookup` and `calibration_arrays` disagree (NaN is the
        "no estimate" marker only as an output) and JSON lets it through."""
        values: list[float] = [
            *self.symbol_level.values(),
            *self.cells.values(),
            *(x for e in self.vol_edges.values() for x in e),
            *self.adv_edges,
            *self.adv_levels,
            *(x for m in self.month_level.values() for x in m.values()),
            *self.impact_k.values(),
        ]
        if not all(math.isfinite(v) for v in values):
            raise ValueError("a calibration table holds only finite numbers (NaN / inf found)")

    def content(self) -> dict[str, object]:
        return {
            "version": VERSION,
            "symbol_level": dict(sorted(self.symbol_level.items())),
            "cells": dict(sorted(self.cells.items())),
            "vol_edges": {k: list(v) for k, v in sorted(self.vol_edges.items())},
            "adv_edges": list(self.adv_edges),
            "adv_levels": list(self.adv_levels),
            "month_level": {k: dict(sorted(v.items())) for k, v in sorted(self.month_level.items())},
            "impact_k": dict(sorted(self.impact_k.items())),
        }

    @property
    def sha256(self) -> str:
        body = json.dumps(self.content(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    @property
    def version_id(self) -> str:
        return f"{VERSION}:{self.sha256[:12]}"

    def _resolve(self, symbol: str, ts_ns: int, sigma_daily: float | None, adv: float | None) -> tuple[float, str]:
        hour = _hour_of_day(ts_ns)
        level = self.symbol_level.get(symbol)
        month = self.month_level.get(symbol, {}).get(_month(ts_ns))
        if level is not None:
            prefix = "month_" if month is not None else ""
            base = month if month is not None else level
            edges = self.vol_edges.get(symbol)
            if edges is not None and sigma_daily is not None and math.isfinite(sigma_daily):
                cell = self.cells.get(f"{symbol}|{hour}|{bucket_of(sigma_daily, edges)}")
                if cell is not None:
                    return _shaped(base, cell, level), prefix + "symbol_hour_vol"
            cell = self.cells.get(f"{symbol}|{hour}")
            if cell is not None:
                return _shaped(base, cell, level), prefix + "symbol_hour"
            return base, prefix + "symbol"
        if month is not None:  # no J-block quotes: the bar-estimator month level (ADR-077 decisions 1-2)
            return month, "month_symbol"
        if adv is not None and math.isfinite(adv) and adv > 0 and self.adv_levels:
            decile = int(np.searchsorted(np.asarray(self.adv_edges), adv, side="right"))
            return self.adv_levels[min(decile, len(self.adv_levels) - 1)], "adv_decile"
        return math.nan, "prior"

    def lookup(self, symbol: str, ts_ns: int, *, sigma_daily: float | None, adv: float | None) -> float:
        """The half spread of a trade of `symbol` decided at `ts_ns`; NaN = no estimate (the cost prior)."""
        return self._resolve(symbol, ts_ns, sigma_daily, adv)[0]

    def steps(self, symbol: str, ts_ns: int, *, sigma_daily: float | None, adv: float | None) -> str:
        """Which fallback level `lookup` used (for the report)."""
        return self._resolve(symbol, ts_ns, sigma_daily, adv)[1]


def build_calibration(
    stats: Sequence[HourStat],
    hourly_vol: Mapping[tuple[str, int], float],
    *,
    adv: Mapping[str, float],
    impact_k: Mapping[str, float],
    month_level: Mapping[str, Mapping[str, float]] | None = None,
) -> CostCalibration:
    """The table from the valid hours (`hourly_half_spreads`), each hour's volatility (daily units) and every
    symbol's ADV. A level or cell needs `MIN_HOURS` hours; the ADV deciles come from the symbols with a level."""
    by_symbol: dict[str, list[HourStat]] = defaultdict(list)
    for s in stats:
        by_symbol[s.symbol].append(s)
    levels: dict[str, float] = {}
    cells: dict[str, float] = {}
    edges: dict[str, tuple[float, float]] = {}
    for symbol, hours in sorted(by_symbol.items()):
        if len(hours) < MIN_HOURS:
            continue
        levels[symbol] = float(np.median([h.median for h in hours]))
        vols = [hourly_vol.get((symbol, h.hour_start_ns), math.nan) for h in hours]
        finite = [v for v in vols if math.isfinite(v)]
        cuts = (float(np.quantile(finite, 1 / 3)), float(np.quantile(finite, 2 / 3))) if finite else None
        if cuts is not None:
            edges[symbol] = cuts
        per_hour: dict[int, list[float]] = defaultdict(list)
        per_cell: dict[tuple[int, int], list[float]] = defaultdict(list)
        for h, v in zip(hours, vols, strict=True):
            hod = _hour_of_day(h.hour_start_ns)
            per_hour[hod].append(h.median)
            if cuts is not None and math.isfinite(v):
                per_cell[(hod, bucket_of(v, cuts))].append(h.median)
        for hod, vals in per_hour.items():
            if len(vals) >= MIN_HOURS:
                cells[f"{symbol}|{hod}"] = float(np.median(vals))
        for (hod, b), vals in per_cell.items():
            if len(vals) >= MIN_HOURS:
                cells[f"{symbol}|{hod}|{b}"] = float(np.median(vals))
    measured = sorted((adv[s], lv) for s, lv in levels.items() if s in adv and adv[s] > 0)
    adv_edges: tuple[float, ...] = ()
    adv_levels: tuple[float, ...] = ()
    if measured:
        advs = np.asarray([a for a, _ in measured])
        adv_edges = tuple(float(q) for q in np.quantile(advs, np.arange(1, 10) / 10))
        overall = float(np.median([lv for _, lv in measured]))
        groups: list[list[float]] = [[] for _ in range(10)]
        for a, lv in measured:
            groups[int(np.searchsorted(np.asarray(adv_edges), a, side="right"))].append(lv)
        adv_levels = tuple(float(np.median(g)) if g else overall for g in groups)
    return CostCalibration(
        symbol_level=levels,
        cells=cells,
        vol_edges=edges,
        adv_edges=adv_edges,
        adv_levels=adv_levels,
        month_level={k: dict(v) for k, v in (month_level or {}).items()},
        impact_k=dict(impact_k),
    )


def calibration_arrays(
    table: CostCalibration, symbols: Sequence[str], decisions: I64, sigma_daily: F64, adv: F64
) -> tuple[F64, F64]:
    """The market's (T, N) half spreads and (N,) impact k from the table (NaN = the prior), looked up with each
    decision's UTC time, the symbol's point-in-time daily volatility and ADV. Vectorised per symbol; equals
    `CostCalibration.lookup` cell by cell (pinned by a test)."""
    dec = np.asarray(decisions, dtype=np.int64)
    sig = np.asarray(sigma_daily, dtype=np.float64)
    adv_ = np.asarray(adv, dtype=np.float64)
    hours = (dec // HOUR_NS) % 24
    month_of = np.asarray(dec.astype("datetime64[ns]").astype("datetime64[M]").astype(str))
    half = np.full((len(dec), len(symbols)), np.nan)
    adv_edges = np.asarray(table.adv_edges, dtype=np.float64)
    adv_levels = np.asarray(table.adv_levels, dtype=np.float64)
    for i, s in enumerate(symbols):
        months = table.month_level.get(s, {})
        month = np.asarray([months.get(str(m), math.nan) for m in month_of], dtype=np.float64) if months else None
        level = table.symbol_level.get(s)
        if level is None:
            col = np.full(len(dec), np.nan)
            a = adv_[:, i]
            if len(adv_levels):
                ok = np.isfinite(a) & (a > 0)
                idx = np.minimum(np.searchsorted(adv_edges, np.where(ok, a, 0.0), side="right"), len(adv_levels) - 1)
                col = np.where(ok, adv_levels[idx], np.nan)
            if month is not None:
                col = np.where(np.isfinite(month), month, col)
            half[:, i] = col
            continue
        base = np.full(len(dec), level) if month is None else np.where(np.isfinite(month), month, level)
        by_hour = np.asarray([table.cells.get(f"{s}|{h}", math.nan) for h in range(24)], dtype=np.float64)
        cell = by_hour[hours]
        edges = table.vol_edges.get(s)
        if edges is not None:
            by_cell = np.asarray(
                [[table.cells.get(f"{s}|{h}|{b}", math.nan) for b in range(3)] for h in range(24)], dtype=np.float64
            )
            x = sig[:, i]
            finite = np.isfinite(x)
            bucket = np.where(x <= edges[0], 0, np.where(x <= edges[1], 1, 2))
            vol_cell = np.where(finite, by_cell[hours, bucket], np.nan)
            cell = np.where(np.isfinite(vol_cell), vol_cell, cell)
        shaped = base * cell / level if level > 0 else base
        half[:, i] = np.where(np.isfinite(cell), shaped, base)
    k = np.asarray([table.impact_k.get(s, math.nan) for s in symbols], dtype=np.float64)
    return half, k


def to_json(table: CostCalibration) -> str:
    return json.dumps(
        {"version_id": table.version_id, "sha256": table.sha256, "content": table.content()}, indent=1, sort_keys=True
    )


def from_json(text: str) -> CostCalibration:
    """Parse a table file; its sha256 must match its content (a hand-edited or damaged table is refused)."""
    raw = json.loads(text)
    c = raw["content"]
    if c.get("version") != VERSION:
        raise ValueError(f"unknown calibration version {c.get('version')!r}")
    table = CostCalibration(
        symbol_level={str(k): float(v) for k, v in c["symbol_level"].items()},
        cells={str(k): float(v) for k, v in c["cells"].items()},
        vol_edges={str(k): (float(v[0]), float(v[1])) for k, v in c["vol_edges"].items()},
        adv_edges=tuple(float(x) for x in c["adv_edges"]),
        adv_levels=tuple(float(x) for x in c["adv_levels"]),
        month_level={str(k): {str(m): float(x) for m, x in v.items()} for k, v in c["month_level"].items()},
        impact_k={str(k): float(v) for k, v in c["impact_k"].items()},
    )
    if table.sha256 != raw.get("sha256") or table.version_id != raw.get("version_id"):
        raise ValueError(f"calibration table sha256 mismatch: file says {raw.get('sha256')}, content is {table.sha256}")
    return table


def _ranks(x: F64) -> F64:
    order = np.argsort(x, kind="mergesort")
    ranks = np.empty(len(x), dtype=np.float64)
    ranks[order] = np.arange(1, len(x) + 1, dtype=np.float64)
    for v in np.unique(x):  # ties get their average rank
        tie = x == v
        if np.count_nonzero(tie) > 1:
            ranks[tie] = float(np.mean(ranks[tie]))
    return ranks


def spearman(a: Sequence[float], b: Sequence[float]) -> float:
    ra, rb = _ranks(np.asarray(a, dtype=np.float64)), _ranks(np.asarray(b, dtype=np.float64))
    if np.std(ra) == 0 or np.std(rb) == 0:
        return math.nan
    return float(np.corrcoef(ra, rb)[0, 1])


@dataclass(frozen=True, slots=True)
class EstimatorCheck:
    rho: float
    ci_low: float
    ci_high: float
    n: int
    accepted: bool


def estimator_check(
    measured: Mapping[str, float], estimated: Mapping[str, float], *, seed: int, draws: int = 1_000
) -> EstimatorCheck:
    """Spearman rank correlation of a bar estimator with the measured half spreads over the common symbols, with
    a 90 % pairs-bootstrap interval; accepted when rho >= `MIN_ESTIMATOR_RHO` (ADR-077 decision 2)."""
    keys = sorted(set(measured) & set(estimated))
    if len(keys) < 3:
        raise ValueError(f"the estimator check needs at least 3 common symbols, got {len(keys)}")
    m = np.asarray([measured[k] for k in keys], dtype=np.float64)
    e = np.asarray([estimated[k] for k in keys], dtype=np.float64)
    rho = spearman(m.tolist(), e.tolist())
    rng = np.random.default_rng(seed)
    boot: list[float] = []
    for _ in range(draws):
        idx = rng.integers(0, len(keys), len(keys))
        r = spearman(m[idx].tolist(), e[idx].tolist())
        if math.isfinite(r):
            boot.append(r)
    lo, hi = (float(np.quantile(boot, 0.05)), float(np.quantile(boot, 0.95))) if boot else (math.nan, math.nan)
    return EstimatorCheck(rho, lo, hi, len(keys), math.isfinite(rho) and rho >= MIN_ESTIMATOR_RHO)
