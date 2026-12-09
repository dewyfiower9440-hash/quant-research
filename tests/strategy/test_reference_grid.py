"""ADR-079 (F1b): the reference structure and the signal grid of a rule space."""

from __future__ import annotations

import itertools

import pytest

from quant_research.strategy.space import Point, build_point, reference_struct, signal_grid, space_of

MR = "mean_reversion@1d/v5"
LV = "low_vol@1d/v5"


def test_reference_struct_mean_reversion_is_the_registered_reference() -> None:
    space = space_of(MR)
    ref = reference_struct(space)
    choices = {a.name: a.choices for a in space.struct}
    assert ref["sizing"] == "portfolio_vol_target:40"
    assert ref["side"] == "long_short"
    assert ref["universe_n"] == max(choices["universe_n"])
    for name in ("smooth", "time_stop", "band", "rebalance"):
        assert ref[name] == min(int(c) for c in choices[name])
    assert set(ref) == set(choices)


def test_reference_struct_unknown_sizing_is_refused() -> None:
    with pytest.raises(ValueError, match="sizing"):
        reference_struct(space_of(MR), sizing="vol_target:999")


def test_signal_grid_sizes_match_the_pre_registration_test() -> None:
    # f1bdesign 2-1: 63 points (mean_reversion) and 24 points (low_vol) at the reference structure
    assert len(signal_grid(space_of(MR))) == 63
    assert len(signal_grid(space_of(LV))) == 24


def test_signal_grid_order_is_the_product_of_sorted_numeric_axes() -> None:
    space = space_of(MR)
    names = sorted(a.name for a in space.params)
    axes = {a.name: a.values() for a in space.params}
    want = [
        Point.of(space.family, dict(zip(names, combo, strict=True)), reference_struct(space))
        for combo in itertools.product(*(axes[n] for n in names))
    ]
    assert signal_grid(space) == want
    assert signal_grid(space) == signal_grid(space)  # deterministic


def test_signal_grid_points_all_build() -> None:
    for name in (MR, LV):
        space = space_of(name)
        for p in signal_grid(space):
            assert dict(p.struct) == reference_struct(space)
            build_point(space, p)


def test_signal_grid_skips_constraint_violations() -> None:
    space = space_of("trend")  # v1 space, constraint fast < slow, no portfolio sizing
    sizing = str(next(a for a in space.struct if a.name == "sizing").choices[0])
    grid = signal_grid(space, sizing=sizing)
    full = list(itertools.product(*(a.values() for a in space.params)))
    assert all(space.violation(p.params_dict()) is None for p in grid)
    assert 0 < len(grid) < len(full)
