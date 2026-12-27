"""fcal (ADR-084 addendum, 2026-12-27): the real-data ground of the funding coupling size `c`.

    uv run python tools/measure_funding_coupling.py --root /home/csh/dev/qr-data            # dry run: numbers only
    uv run python tools/measure_funding_coupling.py --root /home/csh/dev/qr-data --write    # + one result file

Reads the 1d panels of the two research windows (w1, w2; universe `binance.um.pit_top100.v2`, no top-M cut, the
panel store's default datasets) and nothing else: fill prices, membership and the settlements' rates. Per window and
return-reading tilt shape it reports the monthly-block mean of the daily cross-sectional slope of the settled funding
on twice the tilt (`validator/funding_coupling.py`), and the rule's `c` per shape with evidence in both windows.

Read-only for research: the catalog is opened read-only, `run/research.lock` is held, no trial is recorded, every
read goes through `PointInTime` (a span outside one research window is refused, never trimmed). Writes only, with
`--write`, `<root>/run/funding-coupling/funding-coupling-<UTC time>.json` (never over an existing file) and the panel
shards a load builds in `cache/panels`. Exit 0 done, 2 another research process holds the lock, 3 refused.

The numbers describe w1 / w2: anything read off them is post-hoc knowledge of those windows."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.backtest.panel import Panel
from quant_research.errors import AppError
from quant_research.validator import funding_coupling as fc
from quant_research.validator.null_pipeline import PlantShape

WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}  # as tools/run_campaign.py
DAY_NS = 86_400 * 10**9
OUT_DIR = "funding-coupling"


def window_ns(name: str) -> tuple[int, int]:
    (y0, m0), (y1, m1) = WINDOWS[name]
    return (
        int(datetime(y0, m0, 1, tzinfo=UTC).timestamp()) * 10**9,
        int(datetime(y1, m1, 1, tzinfo=UTC).timestamp()) * 10**9,
    )


def window_problem(first_ns: int, end_ns: int, research: Sequence[tuple[int, int]]) -> str | None:
    """Why [first, end) may not be read: it must lie inside one research period."""
    if any(lo <= first_ns and end_ns <= hi for lo, hi in research):
        return None
    first, end = (datetime.fromtimestamp(ns / 1e9, tz=UTC).strftime("%Y-%m-%d") for ns in (first_ns, end_ns))
    return f"window [{first}, {end}) reaches outside the research periods"


def months_of(starts: Sequence[int]) -> list[str]:
    return [datetime.fromtimestamp(ns / 1e9, tz=UTC).strftime("%Y-%m") for ns in starts]


def files_digest(panel: Panel) -> str:
    """The data version of a panel: sha256 over its lake files (path, size)."""
    return hashlib.sha256(json.dumps(sorted(panel.files)).encode()).hexdigest()


def measure(panels: Mapping[str, Panel], missing: Mapping[str, Sequence[str]] | None = None) -> dict[str, object]:
    """The estimates of every window and shape, and the rule's `c`. Pure: panels in, a JSON-ready record out."""
    estimates: dict[PlantShape, dict[str, fc.Estimate]] = {s: {} for s in fc.SHAPES}
    windows: dict[str, object] = {}
    for name, panel in panels.items():
        m = fc.matrices(panel)
        months = months_of(m.starts.tolist())
        shapes: dict[str, object] = {}
        for shape in fc.SHAPES:
            slopes = fc.daily_slopes(m, shape)
            estimate = fc.window_estimate(slopes, months)
            estimates[shape][name] = estimate
            valid = np.isfinite(fc.daily_tilts(m, shape)).sum(axis=1)
            used = valid[np.isfinite(slopes)]
            shapes[shape] = {**asdict(estimate), "mean_names_a_day": float(used.mean()) if used.size else 0.0}
        windows[name] = {
            "intervals": int(m.rets.shape[0]),
            "symbols": len(m.symbols),
            "first_decision_ns": int(m.starts[0]),
            "last_decision_ns": int(m.starts[-1]),
            "files": len(panel.files),
            "files_sha256": files_digest(panel),
            "missing": sorted((missing or {}).get(name, ())),  # members without kline files in the window
            "shapes": shapes,
        }
    c = fc.fixed_c(estimates)
    return {
        "rule": {"min_names": fc.MIN_NAMES, "min_t": fc.MIN_T, "significant": fc.SIGNIFICANT, "shapes": fc.SHAPES},
        "windows": windows,
        "grounded": {s: fc.grounded(estimates[s]) for s in fc.SHAPES},
        "c": dict(c),
    }


def write_result(out_dir: Path, result: Mapping[str, object], now: datetime) -> Path:
    """One new file; an existing one is never replaced."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"funding-coupling-{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(result, indent=1, sort_keys=True) + "\n")
    return path


def load_panels(root: Path) -> tuple[dict[str, Panel], dict[str, list[str]]]:
    """The two research-window panels and, per window, the members without kline files; read under the research
    lock from a read-only catalog."""
    from quant_research.backtest.panel import PanelConfig
    from quant_research.backtest.panel_store import PanelStore, Window, load_universe_panel
    from quant_research.capture.lock import InstanceLock
    from quant_research.catalog.epochs import EPOCH2_WINDOWS
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import PIT_RULE_V2, rule_rows
    from quant_research.data.access import PointInTime

    research = [(w.from_ns, w.to_ns) for w in EPOCH2_WINDOWS if w.role == "research"]
    spans = {name: window_ns(name) for name in WINDOWS}
    for first, end in spans.values():  # before anything is read
        problem = window_problem(first, end, research)
        if problem is not None:
            raise ValueError(problem)
    catalog_path = root / "meta" / "catalog.db"
    if not catalog_path.is_file():
        raise ValueError(f"no catalog at {catalog_path}")
    panels: dict[str, Panel] = {}
    missing: dict[str, list[str]] = {}
    with InstanceLock(root / "run" / "research.lock"):
        catalog = Catalog(sqlite3.connect(f"file:{catalog_path.as_posix()}?mode=ro", uri=True))
        try:
            if not rule_rows(catalog, PIT_RULE_V2):
                raise ValueError(f"the catalog has no rows of {PIT_RULE_V2}")
            pit = PointInTime(catalog)
            store = PanelStore(root / "cache" / "panels")
            for name, (first, end) in spans.items():
                loaded = load_universe_panel(
                    pit, root, store, Window(first, end), PanelConfig(DAY_NS), top_m=None, rule=PIT_RULE_V2
                )
                print(json.dumps({"panel": name, "built": loaded.built, "reused": loaded.reused}), flush=True)
                panels[name] = loaded.panel
                missing[name] = list(loaded.missing)
        finally:
            catalog.close()
    return panels, missing


def main(argv: Sequence[str] | None = None) -> int:
    from quant_research.capture.lock import AlreadyRunningError

    parser = argparse.ArgumentParser(description="the real-data ground of the funding coupling size c")
    parser.add_argument("--root", type=Path, required=True, help="the data root (qr-data)")
    parser.add_argument("--write", action="store_true", help="write the result file (default: dry run)")
    args = parser.parse_args(argv)
    try:
        panels, missing = load_panels(args.root)
    except AlreadyRunningError as e:
        print(json.dumps({"refused": f"another research process holds run/research.lock: {e}"}))
        return 2
    except (ValueError, AppError, OSError) as e:  # a refused span, a broken shard, a missing file: nothing written
        print(json.dumps({"refused": f"{type(e).__name__}: {e}"}))
        return 3
    result = measure(panels, missing)
    if args.write:
        result = {**result, "written": str(write_result(args.root / "run" / OUT_DIR, result, datetime.now(UTC)))}
    print(json.dumps(result, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    limit_polars_threads(2, program=__file__)
    sys.exit(main())
