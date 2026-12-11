"""H4 (ADR-059 open item 3, c3reg step g): does the portfolio-level volatility target have its correlation estimate
before every evaluation starts, on every panel c3 reads?

    uv run python tools/check_portfolio_warmup.py            # w1 / w2 x 1h / 4h / 1d x top 30 / 100, universe v2

For each panel (research windows only, rule pit_top100.v2) and each split (selection, confirmation) and each
`portfolio_vol_target` window of the v5 spaces: the first bar with two members, the first bar with a finite
correlation (`market.mean_pairwise_correlation`), the evaluation start, and the evaluated bars that have two or more
members but no correlation (on those `portfolio_weights` gives every name weight 0, whatever the signal). Also the
members per month of the top-30 and top-100 panels as the volume ranking picks them (user decision 2026-12-11).
Read-only for research: it holds run/research.lock, records no trial, writes only run/adr059-warmup-check.json / .md
(and the panel shards the loads build in cache/panels). Refuses a window that reaches outside the research periods.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import numpy.typing as npt
import polars as pl

REPO = Path(__file__).resolve().parents[1]
WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}  # as tools/run_campaign.py
TIMEFRAME_S = {"1h": 3_600, "4h": 14_400, "1d": 86_400}
TOP_MS = (30, 100)


@dataclass(frozen=True, slots=True)
class SplitCheck:
    window: str
    timeframe: str
    top_m: int
    split: str
    vol_window: int
    evaluate_from: str
    first_two_members: str | None
    first_correlation: str | None
    evaluated_bars: int
    no_correlation_bars: int  # evaluated bars with >= 2 members and no correlation estimate: weight 0 there


def _day(ns: int | None) -> str | None:
    return None if ns is None else datetime.fromtimestamp(ns // 10**9, UTC).strftime("%Y-%m-%d %H:%M")


def research_window(first_ns: int, end_ns: int, research: Sequence[tuple[int, int]]) -> None:
    """The panel [first, end) must lie inside one research period (the seal refuses holdout reads too)."""
    if not any(lo <= first_ns and end_ns <= hi for lo, hi in research):
        raise ValueError(f"window [{_day(first_ns)}, {_day(end_ns)}) reaches outside the research periods")


def standardised(
    frame: pl.DataFrame, vol_window: int
) -> tuple[list[int], npt.NDArray[np.float64], npt.NDArray[np.bool_]]:
    """(decisions, x, member) as `market.prepare` builds them for `portfolio_vol_target`: x = log return over its
    trailing `vol_window` standard deviation, member = the panel's universe flag."""
    f = frame.sort(["symbol", "decision_ns"]).with_columns(
        (pl.col("close") / pl.col("close").shift(1).over("symbol")).log().alias("_lr")
    )
    f = f.with_columns(pl.col("_lr").rolling_std(vol_window, min_samples=vol_window).over("symbol").alias("_sd"))
    f = f.with_columns((pl.col("_lr") / pl.col("_sd")).alias("_x"))
    decisions = sorted({int(v) for v in f["decision_ns"].to_list()})
    symbols = sorted({str(v) for v in f["symbol"].to_list()})
    row = {d: i for i, d in enumerate(decisions)}
    col = {s: j for j, s in enumerate(symbols)}
    x = np.full((len(decisions), len(symbols)), np.nan)
    member = np.zeros((len(decisions), len(symbols)), dtype=np.bool_)
    has_member = "member" in f.columns
    for d, s, v, m in zip(
        f["decision_ns"].to_list(),
        f["symbol"].to_list(),
        f["_x"].to_list(),
        f["member"].to_list() if has_member else [True] * f.height,
        strict=True,
    ):
        i, j = row[int(d)], col[str(s)]
        if v is not None:
            x[i, j] = float(v)
        member[i, j] = bool(m)
    return decisions, x, member


def check_split(
    frame: pl.DataFrame, evaluate_from_ns: int, vol_window: int, *, label: Mapping[str, object]
) -> SplitCheck:
    from quant_research.backtest.market import mean_pairwise_correlation

    decisions, x, member = standardised(frame, vol_window)
    rho = mean_pairwise_correlation(x, member, vol_window)
    two = np.count_nonzero(member & np.isfinite(x), axis=1) >= 2
    finite = np.isfinite(rho)
    evaluated = np.asarray([d >= evaluate_from_ns for d in decisions], dtype=np.bool_)
    first_two = next((decisions[i] for i in range(len(decisions)) if two[i]), None)
    first_rho = next((decisions[i] for i in range(len(decisions)) if finite[i]), None)
    return SplitCheck(
        window=str(label["window"]),
        timeframe=str(label["timeframe"]),
        top_m=int(str(label["top_m"])),
        split=str(label["split"]),
        vol_window=vol_window,
        evaluate_from=_day(evaluate_from_ns) or "",
        first_two_members=_day(first_two),
        first_correlation=_day(first_rho),
        evaluated_bars=int(np.count_nonzero(evaluated)),
        no_correlation_bars=int(np.count_nonzero(evaluated & two & ~finite)),
    )


def monthly_members(frame: pl.DataFrame) -> dict[str, int]:
    """Members at each month's first decision (the top-M ranking is monthly)."""
    f = frame.with_columns(pl.from_epoch(pl.col("decision_ns"), time_unit="ns").dt.strftime("%Y-%m").alias("_m"))
    firsts = f.group_by("_m").agg(pl.col("decision_ns").min().alias("_first"))
    at = f.join(firsts, on="_m").filter(pl.col("decision_ns") == pl.col("_first"))
    counts = at.group_by("_m").agg(pl.col("member").cast(pl.Int64).sum().alias("n")).sort("_m")
    return {str(m): int(n) for m, n in zip(counts["_m"].to_list(), counts["n"].to_list(), strict=True)}


def problems(checks: Sequence[SplitCheck], months: Mapping[str, Mapping[str, int]]) -> list[str]:
    """The stop conditions of c3reg step g: an evaluated bar without a correlation, or a top-30 month below 30 (the
    first month of a window is warm-up with an empty universe by design and is not judged)."""
    out = [
        f"{c.window} {c.timeframe} top{c.top_m} {c.split} vol {c.vol_window}: {c.no_correlation_bars} bars"
        for c in checks
        if c.no_correlation_bars
    ]
    for key, counts in months.items():
        if not key.endswith("top30"):
            continue
        for month in list(counts)[1:]:
            if counts[month] < 30:
                out.append(f"{key} {month}: {counts[month]} members < 30")
    return out


def render(checks: Sequence[SplitCheck], months: Mapping[str, Mapping[str, int]], found: Sequence[str]) -> str:
    lines = ["# ADR-059 portfolio warm-up check (c3reg step g, universe v2)", ""]
    lines.append(f"- problems: {len(found)}" + ("" if not found else ": " + "; ".join(found)))
    lines += ["", "| window | tf | top | split | vol | eval from | 2 members | first rho | eval bars | no rho |",
              "|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for c in checks:
        lines.append(
            f"| {c.window} | {c.timeframe} | {c.top_m} | {c.split} | {c.vol_window} | {c.evaluate_from} | "
            f"{c.first_two_members} | {c.first_correlation} | {c.evaluated_bars} | {c.no_correlation_bars} |"
        )
    lines += ["", "| panel | " + " | ".join(["month", "members"]) + " |", "|---|---|---|"]
    for key, counts in months.items():
        for month, n in counts.items():
            lines.append(f"| {key} | {month} | {n} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    from quant_research.backtest.panel import PanelConfig
    from quant_research.backtest.panel_store import PanelStore, Window, load_universe_panel
    from quant_research.capture.lock import AlreadyRunningError, InstanceLock
    from quant_research.catalog import calendar as cal
    from quant_research.catalog.epochs import EPOCH2_WINDOWS
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import PIT_RULE_V2, load_universe_v2, rule_rows
    from quant_research.catalog.universe_v2 import EXCLUSIONS_FILE, EXCLUSIONS_SHA256, load_exclusions
    from quant_research.config import load_settings
    from quant_research.data.access import PointInTime
    from quant_research.search.campaign_runner import SplitRule, split_window
    from quant_research.strategy.ops import KLINES
    from quant_research.strategy.space import SPACES_V5

    root = load_settings().data_root
    research = [(w.from_ns, w.to_ns) for w in EPOCH2_WINDOWS if w.role == "research"]
    vol: dict[str, set[int]] = {}
    for space in SPACES_V5.values():
        for axis in space.struct:
            if axis.name == "sizing":
                for choice in axis.choices:
                    if str(choice).startswith("portfolio_vol_target:"):
                        vol.setdefault(space.timeframe, set()).add(int(str(choice).split(":")[1]))
    try:
        lock = InstanceLock(root / "run" / "research.lock").__enter__()
    except AlreadyRunningError as e:
        print(json.dumps({"refused": f"another research process holds run/research.lock: {e}"}))
        return 2
    stack = contextlib.ExitStack()
    checks: list[SplitCheck] = []
    months: dict[str, dict[str, int]] = {}
    try:  # from here on every exit closes the catalogs, removes the temporary copy and releases the lock
        source = Catalog(sqlite3.connect(f"file:{(root / 'meta' / 'catalog.db').as_posix()}?mode=ro", uri=True))
        stack.callback(source.close)
        catalog = source
        if not rule_rows(source, PIT_RULE_V2):
            # before step k1 writes v2 into production: a temporary copy takes the frozen list's rows (the rows
            # `tools/universe_v2.py load-catalog --write` inserts); production is only read
            tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="qr-h4-")))
            cal.backup_catalog(source, tmp / "catalog.db")
            catalog = Catalog(sqlite3.connect(tmp / "catalog.db"))
            stack.callback(catalog.close)  # closed before the folder is removed (callbacks run last-in first-out)
            frozen = load_exclusions((REPO / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256)
            rows = load_universe_v2(catalog, frozen)
            print(json.dumps({"catalog": "temporary copy", "v2_rows": rows}), flush=True)
        pit = PointInTime(catalog)
        store = PanelStore(root / "cache" / "panels")
        for wname, ((y0, m0), (y1, m1)) in WINDOWS.items():
            window = Window(
                int(datetime(y0, m0, 1, tzinfo=UTC).timestamp()) * 10**9,
                int(datetime(y1, m1, 1, tzinfo=UTC).timestamp()) * 10**9,
            )
            research_window(window.first_ns, window.end_ns, research)
            for tf in ("1d", "4h", "1h"):
                for top_m in TOP_MS:
                    loaded = load_universe_panel(
                        pit, root, store, window, PanelConfig(TIMEFRAME_S[tf] * 10**9),
                        top_m=top_m, rule=PIT_RULE_V2, datasets=(KLINES,),
                    )  # fmt: skip
                    if tf == "1d":
                        months[f"{wname} top{top_m}"] = monthly_members(loaded.panel.frame)
                    selection, confirmation = split_window(loaded.panel, window, rule=SplitRule.of(5))
                    for split, part in (("selection", selection), ("confirmation", confirmation)):
                        start = part.evaluate_from_ns
                        if start is None:
                            raise ValueError(f"{wname} {tf} top{top_m} {split}: the split has no evaluation start")
                        for vw in sorted(vol.get(tf, set())):
                            label = {"window": wname, "timeframe": tf, "top_m": top_m, "split": split}
                            checks.append(check_split(part.frame, start, vw, label=label))
                    print(json.dumps({"panel": f"{wname} {tf} top{top_m}", "built": loaded.built}), flush=True)
                    del loaded, selection, confirmation
    finally:
        stack.close()
        lock.__exit__(None, None, None)
    found = problems(checks, months)
    out = root / "run" / "adr059-warmup-check"
    out.with_suffix(".json").write_bytes(
        json.dumps({"checks": [asdict(c) for c in checks], "months": months, "problems": found}, indent=1).encode()
    )
    out.with_suffix(".md").write_bytes(render(checks, months, found).encode("utf-8"))
    print(json.dumps({"checks": len(checks), "problems": len(found), "report": str(out.with_suffix(".md"))}))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
