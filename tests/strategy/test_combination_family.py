"""ADR-079 decision 3: an F1b combination carries its cell's family (its ingredients' common family), not t5."""

from __future__ import annotations

import pytest

from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.s0 import check
from quant_research.strategy.space import build_point, signal_grid, space_of
from quant_research.strategy.spec import Combiner, Family, StrategySpec, combination
from quant_research.strategy.templates import templates

EQUAL = Combiner(kind="equal")


def _grid(name: str, k: int) -> tuple[StrategySpec, ...]:
    space = space_of(name)
    return tuple(build_point(space, p) for p in signal_grid(space)[:k])


def test_combination_without_family_is_t5_and_keeps_its_hash() -> None:
    parts = _grid("mean_reversion@1d/v5", 3)
    assert combination(parts, EQUAL).family == "t5"
    assert spec_hash(combination(parts, EQUAL)) == spec_hash(combination(parts, EQUAL, family="t5"))


def test_combination_of_one_family_under_that_family_passes_s0() -> None:
    pairs: tuple[tuple[str, Family], ...] = (("mean_reversion@1d/v5", "mean_reversion"), ("low_vol@1d/v5", "low_vol"))
    for name, fam in pairs:
        parts = _grid(name, 5)
        combo = combination(parts, EQUAL, family=fam)
        assert combo.family == fam
        assert check(combo) == []
        assert spec_hash(combo) != spec_hash(combination(parts, EQUAL))  # the family is part of the identity


def test_combination_under_a_family_its_ingredients_do_not_share_is_refused() -> None:
    t = templates()
    mixed = combination((t["trend"], t["mean_reversion"]), EQUAL, family="trend")
    assert any("t5" in v for v in check(mixed))
    other = combination(_grid("mean_reversion@1d/v5", 2), EQUAL, family="low_vol")
    assert any("t5" in v for v in check(other))


def test_cell_family_combination_still_refuses_nesting_and_duplicates() -> None:
    parts = _grid("mean_reversion@1d/v5", 3)
    inner = combination(parts[:2], EQUAL, family="mean_reversion")
    nested = combination((inner, parts[2]), EQUAL, family="mean_reversion")
    assert any("combination of combinations" in v for v in check(nested))
    twice = combination((parts[0], parts[0]), EQUAL, family="mean_reversion")
    assert any("listed twice" in v for v in check(twice))


COMBINING: tuple[Family, ...] = ("combo", "ridge")


@pytest.mark.parametrize("fam", COMBINING)
def test_combination_under_a_model_family_is_refused(fam: Family) -> None:
    parts = _grid("mean_reversion@1d/v5", 2)
    assert check(combination(parts, EQUAL, family="t5")) == []
    assert any("t5" in v for v in check(combination(parts, EQUAL, family=fam)))
