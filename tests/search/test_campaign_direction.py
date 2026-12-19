"""The campaign tick's direction change (ADR-072 decision 4, ADR-082 addendum 1; powerplan P4b-1, step 3)."""

from __future__ import annotations

import json
import runpy
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import cast

import pytest

from quant_research.search.campaign import CampaignState, Cell
from quant_research.search.campaign_runner import CampaignConfig, pooled_n
from quant_research.strategy.templates import ALL_FAMILIES

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "run_campaign.py"))
direction_tick = cast(Callable[..., dict[str, object]], TOOL["direction_tick"])
direction_lines = cast(Callable[[Mapping[str, object]], list[str]], TOOL["direction_lines"])

RUN = "t1"
# closing order of the three testable c3 sources: positioning, then perp_spot_gap, then price_volume
FINISHED = {"oi_positioning": 100, "funding_basis": 200, "funding_carry": 250, "premium_basis": 260}
_OPEN: list[sqlite3.Connection] = []


@pytest.fixture(autouse=True)
def _close_dbs() -> Iterator[None]:
    """Close every database a test opened through `_db` (no ResourceWarning in the gate's output)."""
    yield
    while _OPEN:
        _OPEN.pop().close()


def _cells() -> list[Cell]:
    return [Cell(f, "4h", 100, "w2") for f in ALL_FAMILIES]


def _state(*, candidate: str | None = None, retire_all: bool = True) -> CampaignState:
    state = CampaignState.new(RUN, _cells(), max_pulls=3)
    for i, cell in enumerate(_cells()):
        cause = "candidate" if cell.family == candidate else "no_signal"
        summary: dict[str, object] = {"s3_sr": None}
        if cause == "candidate":
            summary = {"s3_sr": 1.0, "s3_trial_id": 900 + i}
            state.candidates.append(cell.key)
        state.history.append({"cell": cell.key, "cause": cause, "reward": 0.0, "summary": summary})
        state.pulls[cell.key] = 1
        if retire_all:
            state.retired.append(cell.key)
    return state


def _db(tmp_path: Path, *, candidate_at: int | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "research.db")
    _OPEN.append(conn)
    conn.execute("create table trial (trial_id integer primary key, fold text, finished_ns integer)")
    for i, cell in enumerate(_cells()):
        at = FINISHED.get(cell.family, 300 + i)
        conn.execute(
            "insert into trial (trial_id, fold, finished_ns) values (?, ?, ?)", (i + 1, f"{RUN}:{cell.key}:1", at)
        )
        # a trial of another run with the same cell: never read
        conn.execute(
            "insert into trial (trial_id, fold, finished_ns) values (?, ?, ?)",
            (500 + i, f"x{RUN}:{cell.key}:1", 10**12),
        )
    if candidate_at is not None:
        for i in range(len(_cells())):
            conn.execute(
                "insert into trial (trial_id, fold, finished_ns) values (?, ?, ?)", (900 + i, "c", candidate_at)
            )
    conn.commit()
    return conn


def _tick(
    state: CampaignState,
    conn: sqlite3.Connection,
    *,
    config: CampaignConfig | None = None,
    prior: Mapping[str, int] | None = None,
    status: str = "exhausted",
    groups: Sequence[Sequence[Cell]] | None = None,
) -> dict[str, object]:
    return direction_tick(
        state,
        prior or {},
        config or CampaignConfig(space_version=5),
        groups=groups if groups is not None else [_cells()],
        recovery=None,
        conn=conn,
        n_cap_reached=status == "n_cap",
    )


def test_three_closed_sources_give_a_review_line_in_closing_order(tmp_path: Path) -> None:
    """Every family ended (all groups opened, every cell retired, budget left): sources 1-3 closed, order_flow
    (taker_flow only, incomplete) excluded -> review, never a stop."""
    out = _tick(_state(), _db(tmp_path))
    assert out["direction"] == "review"
    assert out["closed_sources"] == ["positioning", "perp_spot_gap", "price_volume"]
    assert out["run_of_closed"] == 3
    sources = cast(dict[str, str], out["sources"])
    assert sources == {
        "price_volume": "closed",
        "perp_spot_gap": "closed",
        "positioning": "closed",
        "order_flow": "excluded",
    }
    assert cast(dict[str, str], out["families"])["trend"] == "ended"
    json.dumps(out)  # one JSON line


def test_a_family_with_a_cell_still_running_keeps_its_source_open(tmp_path: Path) -> None:
    state = _state()
    state.retired.remove(Cell("momentum", "4h", 100, "w2").key)
    out = _tick(state, _db(tmp_path))
    assert out["direction"] == "continue"
    assert cast(dict[str, str], out["families"])["momentum"] == "open"
    assert out["closed_sources"] == ["positioning", "perp_spot_gap"]


def test_a_family_is_not_ended_until_every_preregistered_group_opened(tmp_path: Path) -> None:
    later = [Cell("trend", "1d", 30, "w1")]
    out = _tick(_state(), _db(tmp_path), groups=[_cells(), later])
    assert out["direction"] == "continue"
    assert out["closed_sources"] == []


def test_with_an_r0_candidate_no_family_or_source_table_is_given(tmp_path: Path) -> None:
    """ADR-082 information barrier: a candidate exists -> only counts; the run is counted after the candidate."""
    out = _tick(_state(candidate="momentum"), _db(tmp_path, candidate_at=1_000))
    assert out["direction"] == "continue"
    assert out["run_of_closed"] == 0
    assert out["candidates"] == 1
    assert not {"families", "sources", "closed_sources", "reason"} & set(out)
    text = json.dumps(out) + "\n".join(direction_lines(out))
    assert not [f for f in ALL_FAMILIES if f in text]
    assert not [s for s in ("price_volume", "perp_spot_gap", "positioning", "order_flow") if s in text]


def test_sources_closed_after_the_last_candidate_count_again(tmp_path: Path) -> None:
    out = _tick(_state(candidate="trend"), _db(tmp_path, candidate_at=150))
    # trend's candidate keeps price_volume open; perp_spot_gap closed at 260 after the candidate, positioning at 100
    assert out["run_of_closed"] == 1
    assert out["direction"] == "continue"


def test_a_candidate_without_readable_trial_times_resets_the_run_to_zero(tmp_path: Path) -> None:
    """Review fix 3: a candidate whose trials have no finish time (missing ids / rows) still resets the run."""
    out = _tick(_state(candidate="trend"), _db(tmp_path, candidate_at=None))
    assert out["run_of_closed"] == 0
    assert out["direction"] == "continue"


def test_closed_at_reads_only_this_run_s_folds(tmp_path: Path) -> None:
    """Review fix 5: one range query per run; folds of other runs sharing a prefix are never read."""
    closed_at_ns = cast(Callable[[sqlite3.Connection, str, Sequence[str]], int | None], TOOL["closed_at_ns"])
    conn = sqlite3.connect(tmp_path / "r.db")
    _OPEN.append(conn)
    conn.execute("create table trial (trial_id integer primary key, fold text, finished_ns integer)")
    key = "trend@4h|top100|w2"
    rows = [(f"{RUN}:{key}:1", 5), (f"{RUN}:{key}:2", 7), (f"{RUN}0:{key}:1", 99), (f"{RUN}a:{key}:1", 98)]
    rows += [(f"{RUN}:momentum@4h|top100|w2:1", 50), (None, 97)]
    rows += [(f"{RUN}:{key}:2:x", 8)]  # the cross S3 of the last batch finishes last (campaign_runner `fold_x`)
    conn.executemany("insert into trial (fold, finished_ns) values (?, ?)", rows)
    assert closed_at_ns(conn, RUN, [key]) == 8
    assert closed_at_ns(conn, RUN, [key, "momentum@4h|top100|w2"]) == 50
    assert closed_at_ns(conn, RUN, ["breakout@4h|top100|w2"]) is None


def test_without_a_source_set_for_the_space_the_direction_is_not_judged(tmp_path: Path) -> None:
    out = _tick(_state(), _db(tmp_path), config=CampaignConfig(space_version=3))
    assert out == {"direction": "no_source_set", "space_version": 3}


def test_the_n_cap_is_the_only_stop(tmp_path: Path) -> None:
    out = _tick(_state(), _db(tmp_path), status="n_cap")
    assert out["direction"] == "stop"


def test_the_usage_counts_from_the_campaign_s_start_n(tmp_path: Path) -> None:
    state = _state()
    state.retired.clear()  # nothing ended: only the usage decides
    for h in state.history:
        h["summary"] = {"s3_sr": 0.5}
    prior = {"w1": 100, "w2": 200}
    start = pooled_n([], prior)
    now = pooled_n(state.history, prior)
    cap = start + 2 * (now - start)  # exactly half used
    conn = _db(tmp_path)
    out = _tick(state, conn, config=CampaignConfig(space_version=5, n_cap=cap), prior=prior)
    assert out["start_n"] == start == 302
    assert out["usage"] == pytest.approx(0.5, rel=1e-12)
    assert out["direction"] == "interim_report"
    out = _tick(state, conn, config=CampaignConfig(space_version=5, n_cap=cap + 1), prior=prior)
    assert out["direction"] == "continue"


def test_a_database_error_never_kills_the_tick(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    conn.close()
    out = _tick(_state(), conn)
    assert out["direction"] == "error"
    assert "ProgrammingError" in str(out["direction_error"])


def test_the_direction_leaves_the_identity_the_state_and_n_as_they_were(tmp_path: Path) -> None:
    config = CampaignConfig(space_version=5, n_cap=957, family_budget=1.5, harness_recovery=(2, 60))
    state = _state()
    before = (json.dumps(config.identity(), sort_keys=True), json.dumps(state.to_json(), sort_keys=True))
    n_before = pooled_n(state.history, {"w1": 3})
    direction_tick(
        state, {"w1": 3}, config, groups=[_cells()], recovery=(2, 60), conn=_db(tmp_path), n_cap_reached=False
    )
    after = (json.dumps(config.identity(), sort_keys=True), json.dumps(state.to_json(), sort_keys=True))
    assert after == before
    assert pooled_n(state.history, {"w1": 3}) == n_before


def test_the_report_section_lists_the_sources_without_a_candidate() -> None:
    lines = direction_lines(
        {
            "direction": "review",
            "reason": "3 information sources closed in a row",
            "run_of_closed": 3,
            "closed_sources": ["positioning", "perp_spot_gap", "price_volume"],
            "sources": {"price_volume": "closed"},
            "families": {"trend": "ended"},
            "usage": None,
            "candidates": 0,
        }
    )
    text = "\n".join(lines)
    assert "review" in text and "price_volume" in text and "trend" in text


def test_the_tool_wires_the_direction_after_the_absence_ledger() -> None:
    source = (Path(__file__).resolve().parents[2] / "tools" / "run_campaign.py").read_text(encoding="utf-8")
    assert source.index('{"exhausted_error"') < source.index("direction = direction_tick(")
    assert "direction_lines(" in source
