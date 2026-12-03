import json
from importlib import resources
from pathlib import Path

import pytest

from quant_research.brain.hit_ledger import Attempt, binom_sf, falsified, hit_rates
from quant_research.brain.hypotheses import HypothesisError, load_library, parse, searchable, to_json, validate


def seed_path() -> Path:
    return Path(str(resources.files("quant_research.brain").joinpath("hypotheses_seed.json")))


def test_seed_library_is_valid_and_mostly_waiting_for_data() -> None:
    lib = load_library(seed_path())
    assert [h.id for h in lib] == [f"H-00{i}" for i in range(1, 8)]
    assert all(h.origin == "human" for h in lib)
    assert {h.id for h in lib if h.status == "ready"} == {"H-001"}
    ready = searchable(lib, {"binance.um.bulk.funding", "binance.um.bulk.klines_1m"})
    assert [h.id for h in ready] == ["H-001"]
    assert searchable(lib, set()) == []
    planned = [n for h in lib for n in h.data_needs if n.startswith("planned:")]
    assert len(planned) == 5  # datasets not in the catalog yet can never match an available id
    assert json.loads(to_json(lib))[0]["id"] == "H-001"


def test_validation_requires_mechanism_falsifier_and_hfwd_note_for_llm(tmp_path: Path) -> None:
    raw: dict[str, object] = {
        "id": "H-100",
        "title": "x",
        "mechanism": "short",
        "actors": [],
        "data_needs": [],
        "expression": "",
        "falsifiers": [],
        "horizon": "1h",
        "origin": "llm",
        "status": "ready",
    }
    problems = validate(parse(raw))
    assert any("mechanism" in p for p in problems)
    assert any("falsifier" in p for p in problems)
    assert any("data_needs" in p for p in problems)
    assert any("H_fwd" in p for p in problems)
    p = tmp_path / "lib.json"
    p.write_text(json.dumps([raw, raw]), encoding="utf-8")
    with pytest.raises(HypothesisError, match="duplicate id H-100"):
        load_library(p)
    with pytest.raises(HypothesisError, match="bad origin"):
        parse({**raw, "origin": "oracle"})


def test_binomial_tail() -> None:
    assert binom_sf(0, 10, 0.1) == 1.0
    assert binom_sf(11, 10, 0.1) == 0.0
    assert binom_sf(10, 10, 0.5) == pytest.approx(0.5**10)
    assert binom_sf(1, 3, 0.5) == pytest.approx(1 - 0.125)


def test_hit_rates_by_origin_and_minimum_attempts() -> None:
    att = [Attempt(f"H-{i:03d}", "human", reached_hit_stage=i < 6, falsifier_seen=False, trials=3) for i in range(30)]
    att += [Attempt("H-900", "llm", reached_hit_stage=True, falsifier_seen=True, trials=5)]
    rates = {r.origin: r for r in hit_rates(att, base_rate=0.05, min_attempts=30)}
    assert rates["human"].hits == 6
    assert rates["human"].rate == pytest.approx(0.2)
    assert rates["human"].p_value is not None
    assert rates["human"].p_value < 0.01
    assert rates["llm"].rate is None  # one attempt: not enough to judge
    assert rates["llm"].hits == 0  # a falsifier was seen: not a hit
    with pytest.raises(ValueError):
        hit_rates(att, base_rate=1.5, min_attempts=1)


def test_falsified_needs_attempts_few_hits_and_a_falsifier() -> None:
    a = [Attempt("H-001", "human", False, True, 1) for _ in range(3)]
    b = [Attempt("H-002", "human", False, False, 1) for _ in range(3)]
    assert falsified([*a, *b], min_attempts=3, max_hits=0) == ["H-001"]
    assert falsified(a[:2], min_attempts=3, max_hits=0) == []
