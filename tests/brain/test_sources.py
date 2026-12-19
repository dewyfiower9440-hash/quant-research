"""ADR-082 addenda 1 and 2: the information sources of the direction change (powerplan P4b-1, step 2)."""

from __future__ import annotations

import pytest

from quant_research.brain import sources
from quant_research.brain.sources import C3_SOURCES, SOURCES_BY_SPACE, InfoSourceSet
from quant_research.strategy.templates import ALL_FAMILIES


def test_the_c3_sources_are_the_four_groups_of_adr_082_addendum_1() -> None:
    assert dict(C3_SOURCES.groups) == {
        "price_volume": (
            "trend",
            "mean_reversion",
            "momentum",
            "volatility",
            "xs_reversal",
            "low_vol",
            "liquidity",
            "breakout",
        ),
        "perp_spot_gap": ("funding_basis", "funding_carry", "premium_basis", "spot_basis"),
        "positioning": ("oi_positioning",),
        "order_flow": ("taker_flow",),
    }


def test_the_c3_incomplete_and_partial_families_are_those_of_adr_082_addendum_2() -> None:
    assert set(C3_SOURCES.incomplete) == {"spot_basis", "taker_flow"}
    assert set(C3_SOURCES.partial) == {"oi_positioning"}
    assert C3_SOURCES.source_doc


def test_every_family_of_the_c3_space_belongs_to_exactly_one_source() -> None:
    assert C3_SOURCES.coverage_problems(ALL_FAMILIES) == []
    grouped = [f for families in C3_SOURCES.groups.values() for f in families]
    assert sorted(grouped) == sorted(ALL_FAMILIES)


def test_a_family_outside_every_source_is_a_coverage_problem() -> None:
    problems = C3_SOURCES.coverage_problems([*ALL_FAMILIES, "stablecoin_flow"])
    assert len(problems) == 1 and "stablecoin_flow" in problems[0]


def test_source_of_names_the_one_source_of_a_family_or_none() -> None:
    assert C3_SOURCES.source_of("momentum") == "price_volume"
    assert C3_SOURCES.source_of("spot_basis") == "perp_spot_gap"
    assert C3_SOURCES.source_of("ridge") is None


def test_a_family_in_two_sources_is_refused() -> None:
    with pytest.raises(ValueError, match="trend"):
        InfoSourceSet(groups={"a": ("trend",), "b": ("trend", "momentum")}, incomplete={}, partial={}, source_doc="x")


def test_an_incomplete_or_partial_family_outside_every_source_is_refused() -> None:
    with pytest.raises(ValueError, match="ghost"):
        InfoSourceSet(groups={"a": ("trend",)}, incomplete={"ghost": "why"}, partial={}, source_doc="x")
    with pytest.raises(ValueError, match="ghost"):
        InfoSourceSet(groups={"a": ("trend",)}, incomplete={}, partial={"ghost": "why"}, source_doc="x")


def test_the_digest_is_stable_and_follows_the_content_not_the_order() -> None:
    a = InfoSourceSet(groups={"a": ("x", "y"), "b": ("z",)}, incomplete={"z": "r"}, partial={}, source_doc="doc")
    b = InfoSourceSet(groups={"b": ("z",), "a": ("x", "y")}, incomplete={"z": "r"}, partial={}, source_doc="doc")
    assert a.digest() == b.digest()
    assert len(a.digest()) == 64
    moved = InfoSourceSet(groups={"a": ("x",), "b": ("y", "z")}, incomplete={"z": "r"}, partial={}, source_doc="doc")
    assert moved.digest() != a.digest()
    other = InfoSourceSet(groups={"a": ("x", "y"), "b": ("z",)}, incomplete={}, partial={}, source_doc="doc")
    assert other.digest() != a.digest()


def test_the_c3_digest_is_pinned() -> None:
    """A changed c3 source set would change what a registration check compares (ADR-084 decision 6, C4)."""
    assert C3_SOURCES.digest() == C3_DIGEST


C3_DIGEST = "7bdb52fba4cb9df10b7cd05695f263fed06dab62a54f2aa2ba495d409a492f68"


def test_the_v6_sources_are_not_set_until_the_registration() -> None:
    assert sources.V6_SOURCES is None
    assert SOURCES_BY_SPACE[5] is C3_SOURCES
    assert SOURCES_BY_SPACE[6] is None
