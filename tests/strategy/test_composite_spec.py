"""ADR-073 (t5impl): a combination of ingredient specs as ONE StrategySpec (family t5): schema, hash and S0."""

from __future__ import annotations

from typing import cast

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


# powerplan P4a (2026-12-18), ADR-085 A2: the combiner kind "fixed". Hashes computed on main 0c2966e, before
# `Combiner.weights` existed (tests/validator/test_composite_process.py's momentum ingredients, lookbacks 24 / 48).
HASHES_BEFORE_FIXED = {
    "plain": "6c5d292dc336fcb1c6a6fef282e118c7b95011007fe91411e16e29771bfe8672",
    "template": "33c24f0dc67f230191f712b56907fbf312b606d3e9d8191f3b3d3a8518be465c",
    "equal": "b3198718be2f20e5829a74d6dd57e83e7d8f31d6909d6edd46a49b35b5f107d2",
    "inv_vol": "aa8a9ce6a7a0ae32cb78bd3a4af0bec2469b41263059ffba5de3f37181b85719",
    "ridge": "b4cc8376e72a2c9c503589a9edb6db770b03544861b433560a10b7775d6fc1d7",
    "f1b": "55861660128a12688d06fee8136bda4e103e4545ebcdadb92d4cc6201e41058d",
    "v5_point": "6eaa2b17891fea92cbdab499f365e2c69446919fdeef21a731a2cc62edac11b1",
}


def _momentum(lookback: int) -> StrategySpec:
    from quant_research.strategy.templates import build

    body = build("momentum", {"lookback": lookback, "quantile": 0.6}, n=2).model_dump(mode="json")
    body["sizing"] = {**body["sizing"], "method": "equal"}
    return StrategySpec.model_validate(body)


def test_existing_spec_hashes_are_unchanged() -> None:
    """A plain spec, the three earlier combiners, an F1b combination (the cell's family) and a v5 grid point hash
    to what they did before the combiner could carry weights."""
    from quant_research.strategy.space import build_point, signal_grid, space_of
    from quant_research.strategy.templates import build

    a, b = _momentum(24), _momentum(48)
    space = space_of("low_vol@1d/v5")
    now = {
        "plain": spec_hash(a),
        "template": spec_hash(build("momentum", {"lookback": 24, "quantile": 0.6}, n=2)),
        "equal": spec_hash(combination((a, b), EQUAL)),
        "inv_vol": spec_hash(combination((a, b), Combiner(kind="inv_vol", lookback_days=3))),
        "ridge": spec_hash(combination((a, b), Combiner(kind="ridge", lookback_days=20, alpha=1.0))),
        "f1b": spec_hash(combination((a, b), EQUAL, family="momentum")),
        "v5_point": spec_hash(build_point(space, signal_grid(space)[0])),
    }
    assert now == HASHES_BEFORE_FIXED
    assert spec_hash(templates()["trend"]) == TREND_HASH
    for combiner in (EQUAL, Combiner(kind="inv_vol", lookback_days=3)):
        assert "weights" not in cast(dict[str, object], canonical_spec(combination((a, b), combiner))["combiner"])


def test_a_fixed_weight_combination_hashes_its_weights_with_their_ingredients() -> None:
    """The listing order is not logic, the pairing of weight and ingredient is: the same pairs in another order are
    the same spec, the same weights on the other ingredients are another spec, and so is any other weight."""
    a, b, c = _ingredients()
    base = combination((a, b), Combiner(kind="fixed", weights=(0.7, 0.3)))
    assert check(base) == []
    assert parse_spec(base.model_dump_json()) == base
    assert spec_hash(combination((b, a), Combiner(kind="fixed", weights=(0.3, 0.7)))) == spec_hash(base)
    assert spec_hash(combination((a, b), Combiner(kind="fixed", weights=(0.3, 0.7)))) != spec_hash(base)
    assert spec_hash(combination((a, b), Combiner(kind="fixed", weights=(0.6, 0.4)))) != spec_hash(base)
    assert spec_hash(combination((a, c), Combiner(kind="fixed", weights=(0.7, 0.3)))) != spec_hash(base)
    assert spec_hash(combination((a, b), Combiner(kind="fixed", weights=(0.5, 0.5)))) != spec_hash(
        combination((a, b), EQUAL)
    )  # a fixed half / half is registered as fixed: another spec than the equal rule
    canon = canonical_spec(combination((b, a), Combiner(kind="fixed", weights=(0.3, 0.7))))
    assert canon == canonical_spec(base)
    assert cast(dict[str, object], canon["combiner"])["kind"] == "fixed"


def test_s0_refuses_fixed_weights_that_do_not_fit_the_ingredients() -> None:
    a, b, c = _ingredients()
    assert any("one weight per" in v for v in check(combination((a, b, c), Combiner(kind="fixed", weights=(0.7, 0.3)))))
    assert any("sum to 1" in v for v in check(combination((a, b), Combiner(kind="fixed", weights=(0.7, 0.2)))))
    assert any("> 0" in v for v in check(combination((a, b), Combiner(kind="fixed", weights=(1.0, 0.0)))))
    assert any("weights" in v for v in check(combination((a, b), Combiner(kind="fixed"))))
    for kind in ("equal", "inv_vol", "ridge"):  # a rule combiner with weights is no spec at all
        with pytest.raises(ValueError, match="takes no weights"):
            Combiner.model_validate({"kind": kind, "weights": [0.5, 0.5]})


def test_the_placeholder_signal_reads_no_dataset_of_its_own() -> None:
    a, b, _ = _ingredients()
    combo = combination((a, b), EQUAL)
    assert combo.signal == Node(op="close")
    assert combo.features == {}
    assert combo.entry.long is None and combo.entry.short is None
