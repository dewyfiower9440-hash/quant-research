"""The pre-registration check of a campaign registration (ADR-084 decision 6 and addendum 1; powerplan P4b-1).

    uv run python tools/preregistration_check.py --registration <registration.json>

Example registration: docs/examples/preregistration.example.json. Items C1..C7, A2, A3 (`search/preregistration.py`).
READ ONLY: zero writes (data; SQLite's -wal/-shm side files of a mode=ro open excepted: opening a WAL database no
writer holds open makes sqlite create them, empty of data), run/research.lock is not taken, no panel is built.
catalog.db is opened with sqlite `mode=ro`; research.db is not opened. C1 reads the panel cache shards a
campaign tick built (the same shard keys, `PanelStore.key`); a panel with a shard missing holds its rows (a
missing member without kline files is left out as the campaign leaves it out). C2 reads
`run/campaign-<previous>.json`. One JSON object on stdout: only whitelisted keys, no SR, no candidate cell of the
previous campaign (C7).
Exit codes: 0 every item passes, 3 any item holds or fails (also an unreadable registration).
Memory: C1 loads one window panel at a time, as a campaign tick does (the 1h panels are the largest)."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from quant_research.backtest.panel import PanelConfig
from quant_research.backtest.panel_store import DEFAULT_DATASETS, PanelStore, ShardMeta, Window, load_universe_panel
from quant_research.brain.sources import SOURCES_BY_SPACE, InfoSourceSet
from quant_research.catalog.store import Catalog
from quant_research.catalog.universe_load import UNIVERSE_RULES
from quant_research.config import load_settings
from quant_research.data.access import PointInTime
from quant_research.search import preregistration as pr
from quant_research.search.campaign import CampaignState
from quant_research.search.campaign_runner import (
    CampaignConfig,
    SplitRule,
    evaluation_span,
    requires_funding,
    split_window,
)
from quant_research.search.pipeline import panel_datasets
from quant_research.search.prefixed import PrefixedBundle
from quant_research.strategy.ops import KLINES
from quant_research.strategy.templates import base_family

# the research windows and timeframes of tools/run_campaign.py (a test holds them equal)
WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}
TIMEFRAME_S = {"1h": 3_600, "4h": 14_400, "1d": 86_400}


def month_ns(y: int, m: int) -> int:
    return int(datetime(y, m, 1, tzinfo=UTC).timestamp()) * 10**9


def research_windows() -> dict[str, Window]:
    return {w: Window(month_ns(*lo), month_ns(*hi)) for w, (lo, hi) in WINDOWS.items()}


class ShardNotCachedError(Exception):
    """A shard the panel needs is not in the cache (the check never builds one)."""


class CacheOnlyStore(PanelStore):
    """The panel store with the same keys that only reads: a shard missing from the cache raises instead of being
    built. A symbol without kline files raises FileNotFoundError as the building store does, so the universe
    panel leaves it out the same way."""

    __slots__ = ()

    def shard(
        self,
        pit: PointInTime,
        data_root: Path,
        symbol: str,
        window: Window,
        config: PanelConfig,
        *,
        rule: str | None,
        datasets: Sequence[str] = DEFAULT_DATASETS,
    ) -> tuple[ShardMeta, bool]:
        key, files = self.key(pit, data_root, symbol, window, config, rule=rule, datasets=datasets)
        if not any(path.split("/")[1:2] == [KLINES] for path, _size in files):
            raise FileNotFoundError(f"no {KLINES} lake files for {symbol}")
        parts = (f"{key}.json", f"{key}.parquet", f"{key}.funding.parquet")
        if not all((self.root / p).exists() for p in parts):
            raise ShardNotCachedError(symbol)
        return PanelStore.shard(self, pit, data_root, symbol, window, config, rule=rule, datasets=datasets)


def coverage_rows(
    pit: PointInTime | None,
    data_root: Path,
    reg: pr.Registration,
    config: CampaignConfig | None,
    *,
    windows: Mapping[str, Window],
    split_rule: SplitRule | None,
) -> list[pr.CoverageRow]:
    """C1: every family x window x split x top-M x timeframe of the registration, both research windows (a cell's
    cross S3 reads the other window's confirmation split), from cached shards only. Under `cross_span`
    "evaluation" (ADR-085 C1) also the window's whole evaluation span (`campaign_runner.evaluation_span`, cut
    from the same cached window panel), the span that cross S3 reads instead."""
    families = sorted({base_family(f) for f in reg.families})
    rows: list[pr.CoverageRow] = []
    evaluation = config is not None and config.cross_span == "evaluation"
    splits = (*pr.SPLITS, pr.EVALUATION) if evaluation else pr.SPLITS

    def hold(window: str, tf: str, top: int, fams: Sequence[str], note: str) -> None:
        rows.extend(pr.CoverageRow(f, window, s, top, tf, None, note) for f in fams for s in splits)

    store = CacheOnlyStore(data_root / "cache" / "panels")
    for window_name, window in sorted(windows.items()):
        for tf in reg.timeframes:
            by_datasets: dict[tuple[str, ...], list[str]] = {}
            for family in families:
                by_datasets.setdefault(panel_datasets(family), []).append(family)
            for top in reg.top_ms:
                for datasets, fams in sorted(by_datasets.items()):
                    if pit is None or config is None:
                        hold(window_name, tf, top, fams, "no catalog or no campaign config")
                        continue
                    try:
                        panel = load_universe_panel(
                            pit,
                            data_root,
                            store,
                            window,
                            PanelConfig(TIMEFRAME_S[tf] * 10**9),
                            top_m=top,
                            rule=UNIVERSE_RULES[config.universe],
                            datasets=datasets,
                        ).panel
                        selection, confirmation = split_window(panel, window, rule=split_rule)
                        parts = [("selection", selection), ("confirmation", confirmation)]
                        if evaluation:
                            parts.append((pr.EVALUATION, evaluation_span(panel, window, rule=split_rule)))
                    except ShardNotCachedError:
                        hold(window_name, tf, top, fams, "a shard is not cached")
                        continue
                    except (FileNotFoundError, ValueError, sqlite3.Error) as e:
                        hold(window_name, tf, top, fams, f"{type(e).__name__}")
                        continue
                    funded = requires_funding(config)
                    for family in fams:
                        for split, part in parts:
                            cov = pr.input_coverage(family, part, require_funding=funded)
                            rows.append(pr.CoverageRow(family, window_name, split, top, tf, cov, ""))
    return rows


def previous_campaign(data_root: Path, run: str) -> tuple[list[dict[str, object]], list[str]] | None:
    """(history, candidate cells) of the previous campaign's state file; None when it cannot be read."""
    path = data_root / "run" / f"campaign-{run}.json"
    try:
        state = CampaignState.from_json(json.loads(path.read_text(encoding="utf-8"))["state"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return state.history, list(state.candidates)


def run_checks(
    reg: pr.Registration,
    data_root: Path,
    *,
    windows: Mapping[str, Window] | None = None,
    split_rule: SplitRule | None = None,
    sources_by_space: Mapping[int, InfoSourceSet | None] = SOURCES_BY_SPACE,
    registry: Sequence[PrefixedBundle] | None = None,
) -> list[pr.CheckResult]:
    """Every item but C7 (that one reads the output). `windows` / `split_rule`: the research windows and the
    space version's split rule unless given (tests)."""
    try:
        config: CampaignConfig | None = pr.campaign_config(reg.campaign)
    except ValueError:
        config = None
    rule = split_rule if split_rule is not None else None if config is None else SplitRule.of(config.space_version)
    catalog_path = data_root / "meta" / "catalog.db"
    conn = None
    if catalog_path.exists():
        conn = sqlite3.connect(f"file:{catalog_path.as_posix()}?mode=ro", uri=True)
    try:
        pit = None if conn is None else PointInTime(Catalog(conn))
        rows = coverage_rows(pit, data_root, reg, config, windows=windows or research_windows(), split_rule=rule)
    finally:
        if conn is not None:
            conn.close()
    previous = previous_campaign(data_root, reg.previous_campaign)
    c2 = (
        pr.CheckResult("C2", "fail", (f"previous campaign {reg.previous_campaign}: no readable state file",), {})
        if previous is None
        else pr.check_previous(previous[0], previous[1], reg, rows)
    )
    return [
        pr.check_coverage(rows),
        c2,
        pr.check_exclusions(reg, rows),
        pr.check_sources(reg, sources_by_space),
        pr.check_power(reg),
        pr.check_identity(reg),
        pr.check_prefixed(reg, registry=registry),
        pr.check_ridge(reg),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only pre-registration check (ADR-084 decision 6)")
    ap.add_argument("--registration", type=Path, required=True, help="the registration JSON")
    a = ap.parse_args(argv)
    try:
        reg = pr.parse_registration(cast(Path, a.registration).read_bytes())
    except (OSError, ValueError) as e:
        print(json.dumps({"result": "hold", "problems": [f"{type(e).__name__}: {e}"]}))
        return 3
    root = load_settings().data_root
    results = run_checks(reg, root)
    previous = previous_campaign(root, reg.previous_campaign)
    forbidden = [] if previous is None else previous[1]
    out = pr.output(reg, results)
    c7 = pr.check_output(out, forbidden=forbidden)
    if c7.status != "pass":  # never print what C7 refused: the items' statuses and C7's problems only
        out = pr.output(reg, [*(pr.CheckResult(r.check, r.status, (), {}) for r in results), c7])
    else:
        out = pr.output(reg, [*results, c7])
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return pr.exit_code([*results, c7])


if __name__ == "__main__":
    raise SystemExit(main())
