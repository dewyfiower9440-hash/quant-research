"""c3reg step g (H4, ADR-059 open item 3): the portfolio warm-up check's pure parts on synthetic panels."""

import math
import runpy
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "check_portfolio_warmup.py"))
DAY = 86_400 * 10**9
LABEL = {"window": "w", "timeframe": "1d", "top_m": 30, "split": "s"}


def _fn(name: str) -> Callable[..., Any]:
    f = TOOL[name]
    assert isinstance(f, types.FunctionType)
    return cast(Callable[..., Any], f)


def _panel(days: int, symbols: int, member_from: int = 0, gap: tuple[int, int] | None = None) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    for t in range(days):
        for s in range(symbols):
            price = 100.0 * math.exp(0.01 * math.sin(t * (s + 1) * 0.7) + 0.001 * t * (s + 1))
            member = t >= member_from and not (gap is not None and gap[0] <= t < gap[1])
            rows.append({"decision_ns": t * DAY, "symbol": f"S{s}", "close": price, "member": member})
    return pl.DataFrame(rows)


def test_a_split_whose_warm_up_covers_the_correlation_has_no_weightless_bar() -> None:
    check = _fn("check_split")(_panel(200, 4), 100 * DAY, 20, label=LABEL)
    assert check.no_correlation_bars == 0 and check.evaluated_bars == 100
    assert check.first_correlation is not None and check.first_correlation < check.evaluate_from


def test_evaluated_bars_without_a_correlation_are_counted() -> None:
    """Members leave for 40 days inside the evaluation: after they return the correlation window has too few bars
    with a cross-section for a while, and those member bars get no weight."""
    frame = _panel(200, 4, gap=(120, 160))
    check = _fn("check_split")(frame, 100 * DAY, 20, label=LABEL)
    assert check.no_correlation_bars > 0


def test_monthly_members_and_the_top30_stop_condition() -> None:
    jan, feb = 1_767_225_600 * 10**9, 1_769_904_000 * 10**9  # 2026-01-01, 2026-02-01
    frame = pl.DataFrame(
        {
            "decision_ns": [jan, jan, feb, feb, feb + DAY],
            "symbol": ["A", "B", "A", "B", "A"],
            "member": [False, False, True, True, True],
        }
    )
    months = _fn("monthly_members")(frame)
    assert months == {"2026-01": 0, "2026-02": 2}
    found = _fn("problems")([], {"w2 top30": months, "w2 top100": months})
    assert found == ["w2 top30 2026-02: 2 members < 30"]  # January: warm-up month, not judged; top 100 not judged


def test_warmup_check_refuses_a_window_reaching_into_holdout() -> None:
    research = [(0, 100), (200, 300)]
    _fn("research_window")(0, 100, research)
    _fn("research_window")(210, 300, research)
    with pytest.raises(ValueError, match="outside the research periods"):
        _fn("research_window")(50, 210, research)
    with pytest.raises(ValueError, match="outside the research periods"):
        _fn("research_window")(250, 310, research)
