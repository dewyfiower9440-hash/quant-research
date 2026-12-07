"""ADR-073 (t5impl): a combination of ingredient specs as ONE StrategySpec (family t5): schema, hash and S0."""

from __future__ import annotations

import pytest

from quant_research.strategy.canonical import canonical_spec, spec_hash
from quant_research.strategy.s0 import check, warmup_bars
from quant_research.strategy.spec import (
    MAX_COMPONENTS,
    Combiner,
    Node,
    StrategySpec,
    combination,
    parse_spec,
)
from quant_research.strategy.templates import templates

EQUAL = Combiner(kind="equal")


def _ingredients() -> tuple[StrategySpec, StrategySpec, StrategySpec]:
    t = templates()
    return t["trend"], t["mean_reversion"], t["funding_basis"]


def _with(spec: StrategySpec, **changes: object) -> StrategySpec:
    return StrategySpec.model_validate(spec.model_dump(mode="json") | changes)


def test_plain_specs_keep_their_canonical_form_and_hash() -> None:
    """The two new fields at their defaults stay out of the canonical form: every earlier hash is unchanged."""
    for name, spec in templates().items():
        body = canonical_spec(spec)
        assert "components" not in body, name
        assert "combiner" not in body, name
    assert spec_hash(templates()["trend"]) == TREND_HASH


# spec_hash(templates()["trend"]) on main 679d322, before the composite fields existed
TREND_HASH = "4b183a3a15971b5ccaf73d7756c082e6b484ad8c628c6a2e23eefc0deb3c6259"


def test_a_combination_passes_s0_and_survives_a_json_round_trip() -> None:
    a, b, c = _ingredients()
    combo = combination((a, b, c), Combiner(kind="inv_vol", lookback_days=60))
    assert combo.family == "t5"
    assert check(combo) == []
    again = parse_spec(combo.model_dump_json())
    assert again == combo
    assert spec_hash(again) == spec_hash(combo)
    assert combo.timeframe == a.timeframe
    assert combo.universe.n == max(a.universe.n, b.universe.n, c.universe.n)


def test_the_hash_ignores_ingredient_order_and_changes_with_an_ingredient_or_the_combiner() -> None:
    a, b, c = _ingredients()
    base = combination((a, b), EQUAL)
    assert spec_hash(combination((b, a), EQUAL)) == spec_hash(base)
    assert spec_hash(combination((a, c), EQUAL)) != spec_hash(base)
    assert spec_hash(combination((a, b, c), EQUAL)) != spec_hash(base)
    assert spec_hash(combination((a, b), Combiner(kind="inv_vol", lookback_days=60))) != spec_hash(base)
    inv30 = combination((a, b), Combiner(kind="inv_vol", lookback_days=30))
    assert spec_hash(inv30) != spec_hash(combination((a, b), Combiner(kind="inv_vol", lookback_days=60)))
    r1 = combination((a, b), Combiner(kind="ridge", lookback_days=60, alpha=1.0))
    r2 = combination((a, b), Combiner(kind="ridge", lookback_days=60, alpha=2.0))
    assert spec_hash(r1) != spec_hash(r2)
    slower = _with(a, execution={"style": "taker", "max_participation": 0.01, "rebalance_bars": 24})
    assert spec_hash(combination((slower, b), EQUAL)) != spec_hash(base)  # a changed ingredient is a new trial
    assert spec_hash(base) not in {spec_hash(a), spec_hash(b)}


def test_a_combination_needs_the_warm_up_of_its_longest_ingredient() -> None:
    a, b, _ = _ingredients()
    assert warmup_bars(combination((a, b), EQUAL)) == max(warmup_bars(a), warmup_bars(b))


def test_s0_refuses_too_few_too_many_repeated_and_nested_ingredients() -> None:
    a, b, c = _ingredients()
    one = _with(combination((a, b), EQUAL), components=[a.model_dump(mode="json")])
    assert any("2.." in v for v in check(one))
    many = [
        _with(a, execution={"style": "taker", "max_participation": 0.01, "rebalance_bars": k})
        for k in range(2, MAX_COMPONENTS + 3)
    ]
    assert len(many) == MAX_COMPONENTS + 1
    assert check(combination(tuple(many[:MAX_COMPONENTS]), EQUAL)) == []  # eight is the most
    with pytest.raises(ValueError, match="at most 8"):  # the schema refuses a ninth before S0 sees it
        combination(tuple(many), EQUAL)
    assert any("twice" in v for v in check(combination((a, a), EQUAL)))
    nested = combination((combination((a, b), EQUAL), c), EQUAL)
    assert any("combination of combinations" in v for v in check(nested))


def test_s0_refuses_ingredients_of_another_timeframe_or_market_and_reports_an_ingredients_own_violation() -> None:
    a, b, _ = _ingredients()
    other_tf = _with(b, timeframe="4h" if b.timeframe != "4h" else "1h")
    assert any("timeframe" in v for v in check(combination((a, other_tf), EQUAL)))
    greedy = _with(b, execution={"style": "taker", "max_participation": 0.02})
    assert any(v.startswith("component 1: execution") for v in check(combination((a, greedy), EQUAL)))


def test_s0_refuses_a_combination_that_carries_logic_of_its_own_or_wrong_combiner_numbers() -> None:
    a, b, _ = _ingredients()
    combo = combination((a, b), EQUAL)
    own_signal = _with(combo, signal={"op": "funding_rate"})
    assert any("placeholder" in v for v in check(own_signal))
    own_entry = _with(combo, entry={"long": {"op": "gt", "args": [{"op": "close"}, 0.0]}})
    assert any("placeholder" in v for v in check(own_entry))
    no_numbers = _with(combo, combiner={"kind": "ridge", "lookback_days": 60})
    assert any("alpha" in v for v in check(no_numbers))
    no_combiner = _with(combo, combiner=None)
    assert any("combiner" in v for v in check(no_combiner))


def test_s0_refuses_the_t5_family_without_ingredients_and_ingredients_under_another_family() -> None:
    a, b, _ = _ingredients()
    assert any("t5" in v for v in check(_with(a, family="t5")))
    assert any("t5" in v for v in check(_with(combination((a, b), EQUAL), family="trend")))
    assert any("combiner" in v for v in check(_with(a, combiner={"kind": "equal"})))


def test_combination_refuses_an_empty_list() -> None:
    with pytest.raises(ValueError, match="ingredient"):
        combination((), EQUAL)


def test_the_placeholder_signal_reads_no_dataset_of_its_own() -> None:
    a, b, _ = _ingredients()
    combo = combination((a, b), EQUAL)
    assert combo.signal == Node(op="close")
    assert combo.features == {}
    assert combo.entry.long is None and combo.entry.short is None
