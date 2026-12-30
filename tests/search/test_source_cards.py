"""srcloop2 step 2 (ADR-094 addendum 1): a source card fixes a source's hypothesis, sign, columns, frame, family and
seeds before any of its data meets a return; `problems` holds a list to the code."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from quant_research.search.source_cards import CARD_SEEDS, CardList, SourceCardError, load, parse, problems
from quant_research.strategy.ops import DERIBIT_FUNDING, DVOL, FNG, STABLECOINS

HYPOTHESIS = "a rising index marks a risk-on market: the highest betas outperform"


def _card(**changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "dfund",
        "status": "open",
        "family": "dfund_beta",
        "frame": "market_beta",
        "dataset": DERIBIT_FUNDING,
        "columns": ["deribit_funding_btc"],
        "transform": "level",
        "direction": -1,
        "hypothesis": HYPOTHESIS,
        "references": ["a paper"],
        "seeds": [103, 104],
    }
    return {**base, **changes}


def _list(*cards: dict[str, object]) -> CardList:
    return parse(json.dumps({"id": "cards-r1", "fixed": "2026-12-30", "cards": list(cards)}))


FNG_CARD = _card(
    id="fng", family="fng_beta", dataset=FNG, columns=["fng"], transform="delta", direction=None, seeds=[101, 102]
)
BLOCKED = _card(
    id="dvol",
    status="blocked",
    blocked_reason="w1 holds 22 of 36 months: under the 0.8 input rule",
    family=None,
    dataset=DVOL,
    columns=["dvol_btc"],
    transform="delta",
    seeds=[107, 108],
)


def test_a_list_that_matches_the_code_has_no_problem_and_keeps_its_order() -> None:
    cards = _list(FNG_CARD, _card(), BLOCKED)
    assert problems(cards) == []
    assert [c.id for c in cards.cards] == ["fng", "dfund", "dvol"]
    assert frozenset(range(101, 113)) == CARD_SEEDS


def test_a_file_is_read_as_a_list(tmp_path: Path) -> None:
    path = tmp_path / "cards.json"
    path.write_text(json.dumps({"id": "cards-r1", "fixed": "2026-12-30", "cards": [_card()]}), encoding="utf-8")
    assert load(path).cards[0].family == "dfund_beta"


@pytest.mark.parametrize(
    "text",
    [
        "{",
        json.dumps({"id": "cards-r1", "fixed": "2026-12-30", "cards": []}),
        json.dumps({"id": "cards-r1", "fixed": "2026-12-30", "cards": [_card(extra=1)]}),
        json.dumps({"id": "cards-r1", "fixed": "2026-12-30", "cards": [_card(direction=0)]}),
        json.dumps({"id": "cards-r1", "fixed": "2026-12-30", "cards": [_card(hypothesis="short")]}),
        json.dumps({"id": "list", "fixed": "2026-12-30", "cards": [_card()]}),
    ],
)
def test_what_is_no_card_list_is_refused(text: str) -> None:
    with pytest.raises(SourceCardError, match="not a card list"):
        parse(text)


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"columns": ["no_such_column"]}, "is no data operator of"),
        ({"dataset": FNG}, "is no data operator of"),
        ({"family": "momentum"}, "does not require"),
        ({"family": "no_such_family"}, "has no v5 1d space"),
        ({"family": None}, "an open card names its family"),
        ({"direction": 1}, "the card says"),
        ({"transform": "delta"}, "the card says"),
        ({"references": []}, "a fixed direction names its references"),
        ({"blocked_reason": "x"}, "an open card has no blocked_reason"),
        ({"symbols": ["BTCUSDT"]}, "symbols are listed for a symbol_tilt card and only there"),
        ({"seeds": [9, 104]}, "outside the reserved 101..112"),
        ({"seeds": [103, 103]}, "seed 103 is used twice"),
    ],
)
def test_a_card_that_disagrees_with_the_code_is_named(changes: dict[str, object], why: str) -> None:
    found = problems(_list(_card(**changes)))
    assert any(why in line and line.startswith(("dfund:", "seed")) for line in found), found


def test_a_blocked_card_states_its_reason_and_names_no_family() -> None:
    assert any("states its reason" in p for p in problems(_list({**BLOCKED, "blocked_reason": ""})))
    assert any("has no family" in p for p in problems(_list({**BLOCKED, "family": "dfund_beta"})))


def test_two_cards_cannot_share_an_id_a_family_or_a_seed() -> None:
    found = problems(_list(_card(), _card()))
    assert "card id 'dfund' appears twice" in found
    assert "family 'dfund_beta' carries two cards" in found
    assert "seed 103 is used twice" in found and "seed 104 is used twice" in found


def test_a_card_of_source_five_matches_although_its_need_is_named_differently_from_its_column() -> None:
    """Review: `stable_beta` requires the need `stablecoin_supply`, whose panel column is `stable_usd`."""
    stable = _card(
        id="stable",
        family="stable_beta",
        dataset=STABLECOINS,
        columns=["stable_usd"],
        transform="delta",
        direction=1,
        seeds=[111, 112],
    )
    assert problems(_list(stable)) == []


def test_an_open_symbol_tilt_card_is_refused_until_its_families_exist() -> None:
    """Review: nothing held such a card's frame, transform or direction to the code."""
    wrong = _card(frame="symbol_tilt", transform="rank", direction=1, symbols=["BTCUSDT"])
    found = problems(_list(wrong))
    assert any("is a market_beta family" in line for line in found), found
    unknown = _card(family="momentum", frame="symbol_tilt", transform="rank", symbols=["BTCUSDT"], columns=["cm_close"])
    assert any("no symbol_tilt family is registered" in line for line in problems(_list(unknown)))


REPO = Path(__file__).resolve().parents[2]
CARDS_R1 = REPO / "docs" / "source-cards" / "2026-12-30-cards-r1.json"


def test_the_committed_list_matches_the_code_and_opens_in_its_written_order() -> None:
    cards = load(CARDS_R1)
    assert problems(cards) == []
    assert [(c.id, c.status, c.family, c.direction) for c in cards.cards] == [
        ("fng", "open", "fng_beta", None),
        ("dfund", "open", "dfund_beta", -1),
        ("onchain", "open", "onchain_beta", None),
        ("dvol", "blocked", None, None),
        ("cm_basis", "blocked", None, None),
        ("um_flow", "blocked", None, None),
    ]
    # the per-symbol cards name the contracts their lake files cover, and every reserved seed has its card
    assert [len(c.symbols) for c in cards.cards] == [0, 0, 0, 0, 50, 5]
    assert {s for c in cards.cards for s in c.seeds} == CARD_SEEDS
    assert all(c.references for c in cards.cards)
