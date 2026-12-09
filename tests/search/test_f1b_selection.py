"""ADR-079 decisions 1-2 (F1b): which grid points are combined, and the dilution limit."""

from __future__ import annotations

import math

import numpy as np
import pytest

from quant_research.search.f1b import (
    F1B_DILUTION_LIMIT,
    F1B_TIMEFRAMES,
    F1B_TOP,
    applies,
    diluted,
    member_order,
    off_day_share,
)


def test_registered_constants() -> None:
    assert (F1B_TOP, F1B_DILUTION_LIMIT, F1B_TIMEFRAMES) == (5, 0.5, ("1d",))


def test_top_five_by_sr_among_exposed_points() -> None:
    # (grid index, S2 SR, gross exposure)
    rows = [(0, 0.9, 0.01), (1, 0.5, 0.2), (2, 0.4, 0.2), (3, 0.3, 0.2), (4, 0.2, 0.2), (5, 0.1, 0.2), (6, 0.6, 0.2)]
    assert member_order(rows, min_exposure=0.05) == [6, 1, 2, 3, 4]  # 0 is too flat, 5 is sixth


def test_exposure_floor_is_inclusive_and_ties_go_to_the_earlier_grid_point() -> None:
    rows = [(3, 0.2, 0.05), (1, 0.2, 0.05), (2, 0.2, 0.049)]
    assert member_order(rows, min_exposure=0.05) == [1, 3]


def test_non_finite_srs_are_not_members() -> None:
    rows = [(0, math.nan, 0.5), (1, -math.inf, 0.5), (2, -0.1, 0.5)]
    assert member_order(rows, min_exposure=0.05) == [2]  # a negative SR still ranks: the confirmation judges it


def test_fewer_points_than_five_and_none() -> None:
    assert member_order([(4, 0.1, 0.3)], min_exposure=0.05) == [4]
    assert member_order([(4, 0.1, 0.01)], min_exposure=0.05) == []
    assert member_order([], min_exposure=0.05) == []


def test_off_day_share_counts_exact_zero_days() -> None:
    assert off_day_share(np.array([0.0, 0.1, 0.0, -0.2])) == 0.5
    assert off_day_share(np.zeros(0)) is None


def test_dilution_limit_boundary() -> None:
    assert not diluted(0.5)  # at the limit: still a candidate
    assert diluted(0.5000001)
    assert not diluted(None)  # no confirmation pnl: nothing to judge here (no S3 -> no candidate anyway)


@pytest.mark.parametrize(
    ("timeframe", "model", "want"),
    [("1d", False, True), ("4h", False, False), ("1h", False, False), ("1d", True, False)],
)
def test_f1b_applies_to_1d_rule_cells_only(timeframe: str, model: bool, want: bool) -> None:
    assert applies(timeframe, model=model) is want
