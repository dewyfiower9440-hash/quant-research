"""btfix (2026-12-27, ADR-087 decision 6): how much target weight the reference points put on dead bars, on names
without volatility and on stale bars. Read-only and no performance: it calls `prepare` (signals and sizing), never
`simulate`, so there is no pnl, no SR, no trial and nothing counted in N.

    uv run python tools/measure_dead_exposure.py --root /home/csh/dev/qr-data            # print the rows
    uv run python tools/measure_dead_exposure.py --root /home/csh/dev/qr-data --write    # and save them
    uv run python tools/measure_dead_exposure.py --root /home/csh/dev/qr-data --rule v3  # universe v3's panels

The sample is fixed by ADR-087: every family of `ALL_FAMILIES` with a 1d space in `SPACES_V5`, at
`reference_struct(space, sizing=s)` for each sizing `s` the space registers, the first point of `signal_grid`;
windows w1 / w2, universe v2, the 1d shards ALREADY in the panel cache (`tools/audit_values.py` `load_panels`:
nothing is built, no lake file is opened; it takes `run/research.lock`, so that lock file is written even without
`--write`). The cached default shards carry klines, mark, premium and funding only: a point that reads another
input (`oi_positioning`, `taker_flow`, `spot_basis`) is recorded as skipped, never dropped silently; any other
error stops the run. Exit 0 done, 2 the research lock is held, 3 refused.

`--build` (datafix): the panels come from `load_universe_panel` instead, which builds the shards the cache lacks
(writes under `cache/panels`, opens the lake files of the research-window months) and refuses a panel whose files
name a month outside the research windows (value audit F2). Since `STORE_VERSION` 3 the shards built before btfix
match no key, so without `--build` the tool refuses until they exist.

`--rule v3` measures on the panels of universe v3 (its own shards: the rule is in the shard key) and saves under
`run/dead-exposure-v3/`; the default is v2 and `run/dead-exposure/`.
"""

from __future__ import annotations

import argparse
import functools
import json
import runpy
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import numpy as np
import numpy.typing as npt
import polars as pl

from quant_research.adapters.jobhost import limit_polars_threads
from quant_research.backtest.market import prepare
from quant_research.backtest.panel import DAY_NS, Panel, PanelConfig, select_top_liquidity
from quant_research.backtest.run import real_panel
from quant_research.catalog.universe_load import PIT_RULE_V2, PIT_RULE_V3
from quant_research.data.access import months_in_windows
from quant_research.errors import AppError
from quant_research.strategy.compile import compile_spec
from quant_research.strategy.ops import KLINES
from quant_research.strategy.space import SPACES_V5, build_point, signal_grid
from quant_research.strategy.spec import StrategySpec
from quant_research.strategy.templates import ALL_FAMILIES

OUT_DIR = "dead-exposure"
RULES = {"v2": PIT_RULE_V2, "v3": PIT_RULE_V3}  # `--rule`: the universe membership the tool reads
Bools = npt.NDArray[np.bool_]
Loader = Callable[[Path], dict[str, tuple[Panel, list[str]]]]
Measure = Callable[[Panel, StrategySpec], dict[str, float | int]]


class MissingInput(AppError):
    """A point reads a column the cached panel does not carry (metrics / spot inputs live in other shards)."""


def out_dir_of(rule: str) -> str:
    """The folder under `run/` a rule's rows go to: v2 keeps the old one, another rule gets its own (`-v3`)."""
    return OUT_DIR if rule == PIT_RULE_V2 else f"{OUT_DIR}-{rule.rsplit('.', 1)[-1]}"


def sample() -> list[tuple[str, str, StrategySpec]]:
    """(family, sizing, spec) of ADR-087 decision 6, in a fixed order. Mechanical: nothing here looks at data."""
    out: list[tuple[str, str, StrategySpec]] = []
    for family in ALL_FAMILIES:
        space = SPACES_V5.get(f"{family}@1d/v5")
        if space is None:
            continue
        for axis in space.struct:
            if axis.name != "sizing":
                continue
            for sizing in axis.choices:
                point = signal_grid(space, sizing=str(sizing))[0]
                out.append((family, str(sizing), build_point(space, point)))
    return out


def flags(
    frame: pl.DataFrame, decisions: Sequence[int], symbols: Sequence[str], config: PanelConfig
) -> tuple[Bools, Bools, Bools]:
    """(dead, stale, no_bar) as (T, N) matrices over the given grid; a cell is in at most one of them (ADR-087
    addendum 1). Dead: the row carries the bar its decision reads and that bar's quote volume is 0. Stale: the row
    carries a bar, but not the one its decision reads (never dead, whatever volume it carries). No bar: no row (the
    cached shards are cut per symbol, so a name has no row before its first bar), a row without a bar, or the read
    bar without a volume. A row outside the grid or a repeated (decision, symbol) is refused: the weights would not
    line up."""
    keys = ["decision_ns", "symbol"]
    if frame.select(pl.struct(keys).is_duplicated().any()).item():
        raise ValueError("the frame holds a repeated (decision, symbol) row")
    grid = pl.DataFrame({"decision_ns": list(decisions)}).join(pl.DataFrame({"symbol": list(symbols)}), how="cross")
    if frame.join(grid, on=keys, how="anti").height:
        raise ValueError("the frame holds rows outside the grid of the market's decisions and symbols")
    shape = (len(decisions), len(symbols))
    expected = pl.col("decision_ns") - config.decision_delay_ns - config.timeframe_ns
    read = pl.col("bar_start_ns").is_not_null() & (pl.col("bar_start_ns") == expected)
    volume = pl.col("quote_volume")
    marked = (
        grid.join(frame.select([*keys, "bar_start_ns", "quote_volume"]), on=keys, how="left")
        .sort(keys)
        .select(
            (read & volume.is_not_null() & (volume <= 0)).alias("dead"),
            (pl.col("bar_start_ns").is_not_null() & (pl.col("bar_start_ns") != expected)).alias("stale"),
            (pl.col("bar_start_ns").is_null() | (read & volume.is_null())).alias("no_bar"),
        )
    )
    dead: Bools = marked["dead"].to_numpy().astype(np.bool_).reshape(shape)
    stale: Bools = marked["stale"].to_numpy().astype(np.bool_).reshape(shape)
    no_bar: Bools = marked["no_bar"].to_numpy().astype(np.bool_).reshape(shape)
    return dead, stale, no_bar


def shares(
    weight: npt.NDArray[np.float64], dead: Bools, stale: Bools, zero_vol: Bools, no_bar: Bools
) -> dict[str, float | int]:
    """The gross target weight and the part of it on dead bars, on stale bars, on cells without a bar and on names
    whose volatility estimate is exactly 0 (shares of the gross; 0 for a book without weight), with the number of
    weighted rows of each."""
    a: npt.NDArray[np.float64] = np.abs(weight)
    gross = float(a.sum())
    held: Bools = a > 0

    def part(mask: Bools) -> float:
        return float(a[mask].sum()) / gross if gross > 0 else 0.0

    return {
        "gross": gross,
        "dead_share": part(dead),
        "stale_share": part(stale),
        "zero_vol_share": part(zero_vol),
        "no_bar_share": part(no_bar),
        "no_bar_rows": int(np.count_nonzero(held & no_bar)),
        "weighted_rows": int(np.count_nonzero(held)),
        "dead_rows": int(np.count_nonzero(held & dead)),
        "stale_rows": int(np.count_nonzero(held & stale)),
        "zero_vol_rows": int(np.count_nonzero(held & zero_vol)),
    }


def measure(panel: Panel, spec: StrategySpec) -> dict[str, float | int]:
    """One point on one panel: `prepare` only (signals and sizing under the rule in force)."""
    frame = panel.frame
    if spec.universe.selector == "pit_top_liquidity":
        frame = select_top_liquidity(frame, spec.universe.n)
    try:
        compiled = compile_spec(spec, frame)
    except pl.exceptions.ColumnNotFoundError as e:  # the cached default panel lacks this family's input
        raise MissingInput(f"the panel has no column for this point: {e}") from e
    market, targets = prepare(  # as `backtest.run.simulate` calls it: the real-panel rule follows the panel's mark
        spec,
        compiled,
        frame,
        panel.funding,
        fidelity="L1",
        config_latency_ns=panel.config.latency_ns,
        dead_bars=real_panel(panel),
    )
    dead, stale, no_bar = flags(frame, [int(d) for d in market.decisions], market.symbols, panel.config)
    zero_vol: Bools = market.sigma_daily == 0.0
    out = shares(targets.weight, dead, stale, zero_vol, no_bar)
    out["tradable_dead_rows"] = int(np.count_nonzero(market.tradable & dead))
    return out


def run(root: Path, loader: Loader, *, rule: str = PIT_RULE_V2, measure: Measure = measure) -> list[dict[str, object]]:
    """Every sample point on every loaded panel. The loader's panels carry no universe (`audit_values.read_cached`):
    they are marked with `rule`, the rule they were loaded under, so that the real-panel rules of ADR-087 apply to
    them (`measure` passes `dead_bars=real_panel(panel)`, as `simulate` does; addendum 1: a real panel is one whose
    `universe` is a registered rule)."""
    rows: list[dict[str, object]] = []
    panels = loader(root)
    for window, (loaded, missing) in panels.items():
        panel = replace(loaded, universe=rule)
        for family, sizing, spec in sample():
            row: dict[str, object] = {"window": window, "family": family, "sizing": sizing}
            try:
                row.update(measure(panel, spec))
            except MissingInput as e:  # recorded, never dropped; anything else stops the run
                row["skipped"] = str(e)[:200]
            rows.append(row)
        rows.append({"window": window, "members_without_klines": len(missing), "universe": rule})
    return rows


WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}  # as tools/run_campaign.py


def outside_months(files: Sequence[tuple[str, int]], windows: Sequence[tuple[int, int]]) -> list[str]:
    """The months of the lake files a panel read (`lake/<dataset>/<YYYY-MM>/<file>`) that overlap none of the
    research windows (value audit F2: there must be none)."""
    months = sorted({path.split("/")[2] for path, _size in files})
    inside = set(months_in_windows(months, windows))
    return [m for m in months if m not in inside]


def build_panels(root: Path, *, rule: str = PIT_RULE_V2) -> dict[str, tuple[Panel, list[str]]]:
    """The two 1d research panels through `load_universe_panel`, which BUILDS the shards the cache lacks (the keys
    and datasets a campaign uses, so those runs reuse them). Read-only catalog, under the research lock. A panel
    whose files name a month outside the research windows is refused before anything is measured."""
    import sqlite3

    from quant_research.backtest.panel_store import PanelStore, Window, load_universe_panel
    from quant_research.capture.lock import InstanceLock
    from quant_research.catalog.store import Catalog
    from quant_research.data.access import PointInTime

    def ns(year: int, month: int) -> int:
        return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9

    out: dict[str, tuple[Panel, list[str]]] = {}
    with InstanceLock(root / "run" / "research.lock"):
        catalog = Catalog(sqlite3.connect(f"file:{(root / 'meta' / 'catalog.db').as_posix()}?mode=ro", uri=True))
        try:
            pit = PointInTime(catalog)
            store = PanelStore(root / "cache" / "panels")
            for name, (first, end) in WINDOWS.items():
                loaded = load_universe_panel(
                    pit, root, store, Window(ns(*first), ns(*end)), PanelConfig(DAY_NS), top_m=None, rule=rule
                )
                print(json.dumps({"panel": name, "built": loaded.built, "reused": loaded.reused}), flush=True)
                # twice: against the catalog's windows (what the loader filtered by) and against this tool's own
                # window, so a catalog wider than the plan's reading scope does not pass unseen
                outside = sorted(
                    {
                        *outside_months(loaded.panel.files, catalog.research_windows(KLINES)),
                        *outside_months(loaded.panel.files, [(ns(*first), ns(*end))]),
                    }
                )
                if outside:
                    raise ValueError(f"panel {name} read lake months outside the research windows: {outside}")
                out[name] = (loaded.panel, list(loaded.missing))
        finally:
            catalog.close()
    return out


def main(argv: Sequence[str] | None = None) -> int:
    from quant_research.capture.lock import AlreadyRunningError

    parser = argparse.ArgumentParser(description="target weight on dead / stale bars (ADR-087 decision 6)")
    parser.add_argument("--root", type=Path, required=True, help="the data root (qr-data)")
    parser.add_argument("--write", action="store_true", help="save the rows under run/dead-exposure/")
    parser.add_argument("--build", action="store_true", help="build the shards the cache lacks (default: cache only)")
    parser.add_argument("--rule", choices=sorted(RULES), default="v2", help="the universe rule (default v2)")
    args = parser.parse_args(argv)
    root = cast("Path", args.root)
    rule = RULES[cast("str", args.rule)]
    if not (root / "meta" / "catalog.db").is_file():
        print(json.dumps({"refused": f"no catalog at {root / 'meta' / 'catalog.db'}"}))
        return 3
    audit = runpy.run_path(str(Path(__file__).with_name("audit_values.py")))
    try:
        loader: Loader = build_panels if args.build else cast("Loader", audit["load_panels"])
        if rule != PIT_RULE_V2:  # both loaders take the rule by keyword; the default call stays as it was
            loader = functools.partial(loader, rule=rule)
        rows = run(root, loader, rule=rule)
    except AlreadyRunningError as e:
        print(json.dumps({"refused": f"another research process holds run/research.lock: {e}"}))
        return 2
    except (ValueError, AppError, OSError, pl.exceptions.PolarsError) as e:
        print(json.dumps({"refused": f"{type(e).__name__}: {e}"}))
        return 3
    text = json.dumps({"rows": rows}, indent=1, sort_keys=True)
    if args.write:
        out_dir = root / "run" / out_dir_of(rule)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        (out_dir / f"exposure-{stamp}.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    limit_polars_threads(2, program=__file__)
    sys.exit(main())
