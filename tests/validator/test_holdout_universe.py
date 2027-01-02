"""P14 = B (c3reg, 2026-12-12): the validator judges a top-30 cell's candidate on the top 30 of the holdout, chosen as
research chooses them (`top_m_by_month`: the previous month's quote volume among the v3 members); a top-100 cell and
a request that is not a cell run on all v3 members (v2 until univ3b, ADR-096). The kind of a request is stated at
submission (research migration 0005), never guessed from the fold; a cell request whose fold does not name a cell
stops the run."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from quant_research.backtest.panel_store import top_m_by_month
from quant_research.validator.process import Request, RequestKind, holdout_top_m
from quant_research.validator.store import ValidatorError, ValidatorStore

# validator.db as main's code creates it (2026-12-12, before P14 = B): the change adds no table, column or migration
VALIDATOR_SCHEMA_SHA256 = "9ea914ac3f9035f463fc513b0e277b185386fe2582a4431121c773e76f2075fd"


def _request(kind: RequestKind | None, fold: str | None) -> Request:
    return Request(1, 7, "h", "k", 0.5, "r", False, kind, fold)


@pytest.mark.parametrize(
    ("fold", "expected"),
    [
        ("c3:momentum@1h|top30|w2:4", 30),
        ("c3:momentum@1d|top100|w1:12", None),
        ("c3:carry~long@4h|top30|w1:0", 30),
    ],
)
def test_holdout_top_m_of_a_cell_request_comes_from_its_fold(fold: str, expected: int | None) -> None:
    assert holdout_top_m(_request("cell", fold)) == expected


@pytest.mark.parametrize("fold", [None, "c3:momentum@1h|top30|w2:4", "anything"])
def test_holdout_top_m_of_a_precheck_request_is_the_whole_universe(fold: str | None) -> None:
    assert holdout_top_m(_request("precheck", fold)) is None


@pytest.mark.parametrize(
    "fold",
    [
        None,  # no fold at all
        "",
        "c3:momentum@1h|top30|w2",  # no pull
        "momentum@1h|top30|w2:4",  # no run id
        "c3:momentum@1h|top30|w2:x",  # pull not an integer
        "c3:momentum@1h|top50|w2:4",  # a top value no cell has
        "c3:momentum@1h|topX|w2:4",
        "c3:momentum@1h|top30:4",  # not a cell key
        "c3:momentum@2h|top30|w2:4",  # not a cell timeframe
        "c3:momentum@1h|top30|w2:4:x",  # the cross fold of the S3, not the submitted own S3
    ],
)
def test_a_cell_request_whose_fold_names_no_cell_is_refused(fold: str | None) -> None:
    with pytest.raises(ValidatorError, match="fold"):
        holdout_top_m(_request("cell", fold))


def test_a_request_without_a_kind_is_refused() -> None:
    """A row written before migration 0005 (none in production) says nothing: no guess from its fold."""
    with pytest.raises(ValidatorError, match="kind"):
        holdout_top_m(_request(None, "c3:momentum@1h|top30|w2:4"))


def test_the_holdout_top_30_uses_no_later_quote_volume() -> None:
    """Month k's top 30 is ranked by month k-1 only: changing month k's and later volumes leaves it as it is."""
    months = ["2026-06", "2026-07", "2026-08"]
    members = {m: {f"S{i:02d}" for i in range(40)} for m in months}
    past = {f"S{i:02d}": {"2026-06": float(100 - i), "2026-07": float(i + 1), "2026-08": 1.0} for i in range(40)}
    future = {s: {"2026-06": v["2026-06"], "2026-07": 1000.0 - v["2026-07"], "2026-08": 5.0} for s, v in past.items()}
    a = top_m_by_month(past, members, months, m=30)
    b = top_m_by_month(future, members, months, m=30)
    assert a["2026-07"] == b["2026-07"] == {f"S{i:02d}" for i in range(30)}  # by June's volume
    assert len(a["2026-08"]) == 30 and a["2026-08"] != b["2026-08"]  # July's volume decides August


def test_validator_db_schema_unchanged(tmp_path: Path) -> None:
    store = ValidatorStore.open(tmp_path / "v.db")
    try:
        rows = sorted(
            (str(r[0]), str(r[1]), str(r[2]))
            for r in store.conn.execute("select type, name, coalesce(sql, '') from sqlite_master")
        )
        version = int(store.conn.execute("pragma user_version").fetchone()[0])
    finally:
        store.close()
    text = "\n".join("|".join(r) for r in rows) + f"\nuser_version={version}"
    assert hashlib.sha256(text.encode()).hexdigest() == VALIDATOR_SCHEMA_SHA256
