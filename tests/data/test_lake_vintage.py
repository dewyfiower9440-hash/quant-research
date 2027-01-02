"""Which version of a bulk lake file a reader gets (task `vintage`, ADR-097, the root fix of F-036): a month the
vintage record pins is read at that version for good, whatever is fetched later; everything else reads newest."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from quant_research.data.lake import (
    VINTAGE_RECORD,
    VintageError,
    bulk_files,
    is_fetch_stamp,
    load_dataset,
    parse_pins,
    pinned_versions,
)

EARLY = "20261204T101501652831800"
REVISED = "20261231T091503391423251"
LATER = "20270105T062001000000000"
UPSTREAM_OLD = "20210614T061238000Z"
UPSTREAM_NEW = "20280101T000000000Z"
DATASET = "defillama.stablecoins_1d"
MONTH = "2025-03"


def _touch(root: Path, dataset: str, symbol: str, month: str, version: str) -> Path:
    path = root / "lake" / dataset / month / f"{symbol}-{month}-{version}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def _pin(root: Path, rows: list[list[object]], *, form: int = 2) -> Path:
    path = root / "run" / VINTAGE_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"format": form, "entries": rows}), encoding="utf-8")
    return path


def test_a_fetch_stamp_is_told_from_the_source_s_own_version() -> None:
    assert is_fetch_stamp(EARLY) and is_fetch_stamp(LATER)
    assert not is_fetch_stamp(UPSTREAM_OLD) and not is_fetch_stamp("20261204X101501652831800")
    assert not is_fetch_stamp(EARLY[:-1]) and not is_fetch_stamp("")


def test_a_pinned_month_keeps_its_version_whatever_is_fetched_later(tmp_path: Path) -> None:
    early = _touch(tmp_path, DATASET, "ALL", MONTH, EARLY)
    revised = _touch(tmp_path, DATASET, "ALL", MONTH, REVISED)
    assert bulk_files(tmp_path, DATASET, ["ALL"], [MONTH]) == [revised]  # no record: the newest, as before
    _pin(tmp_path, [[DATASET, "ALL", MONTH, REVISED, 1, "0" * 64]])
    later = _touch(tmp_path, DATASET, "ALL", MONTH, LATER)
    assert bulk_files(tmp_path, DATASET, ["ALL"], [MONTH]) == [revised]
    assert bulk_files(tmp_path, DATASET, ["ALL"], [MONTH], newest=True) == [later]  # the writer's view
    assert early.exists()  # the history stays on disk


def test_a_pin_may_name_an_older_version_than_the_newest_of_its_day(tmp_path: Path) -> None:
    early = _touch(tmp_path, DATASET, "ALL", MONTH, EARLY)
    _touch(tmp_path, DATASET, "ALL", MONTH, REVISED)
    _pin(tmp_path, [[DATASET, "ALL", MONTH, EARLY, 1, "0" * 64]])
    assert bulk_files(tmp_path, DATASET, ["ALL"], [MONTH]) == [early]


def test_months_symbols_and_datasets_without_a_pin_read_the_newest(tmp_path: Path) -> None:
    _touch(tmp_path, DATASET, "ALL", MONTH, EARLY)
    _pin(tmp_path, [[DATASET, "ALL", MONTH, EARLY, 1, "0" * 64]])
    for symbol, month, dataset in (("ALL", "2025-04", DATASET), ("chain-x", MONTH, DATASET), ("ALL", MONTH, "a.b")):
        _touch(tmp_path, dataset, symbol, month, EARLY)
        newest = _touch(tmp_path, dataset, symbol, month, LATER)
        assert bulk_files(tmp_path, dataset, [symbol], [month]) == [newest]
    # the month still growing (a research window of the joint calendar may hold it): every fetch is read
    growing = _touch(tmp_path, DATASET, "ALL", "2027-01", LATER)
    assert bulk_files(tmp_path, DATASET, ["ALL"], ["2027-01"]) == [growing]


def test_versions_stamped_by_the_source_read_the_newest(tmp_path: Path) -> None:
    dataset = "binance.um.bulk.klines_1m"
    _touch(tmp_path, dataset, "BTCUSDT", MONTH, UPSTREAM_OLD)
    new = _touch(tmp_path, dataset, "BTCUSDT", MONTH, UPSTREAM_NEW)
    _pin(tmp_path, [[DATASET, "ALL", MONTH, EARLY, 1, "0" * 64]])
    assert bulk_files(tmp_path, dataset, ["BTCUSDT"], [MONTH]) == [new]


def test_a_pinned_file_that_is_gone_is_an_error_not_another_version(tmp_path: Path) -> None:
    _touch(tmp_path, DATASET, "ALL", MONTH, LATER)
    _pin(tmp_path, [[DATASET, "ALL", MONTH, REVISED, 1, "0" * 64]])
    with pytest.raises(VintageError, match="pinned version 20261231T091503391423251 is not in the lake"):
        bulk_files(tmp_path, DATASET, ["ALL"], [MONTH])
    (tmp_path / "lake" / DATASET / MONTH / f"ALL-{MONTH}-{LATER}.parquet").unlink()
    with pytest.raises(VintageError, match="the pinned file is not in the lake"):  # never "no data"
        bulk_files(tmp_path, DATASET, ["ALL"], [MONTH])
    assert bulk_files(tmp_path, DATASET, ["ALL"], [MONTH], newest=True) == []


def test_an_unreadable_record_is_an_error_never_no_pin(tmp_path: Path) -> None:
    _touch(tmp_path, DATASET, "ALL", MONTH, EARLY)
    path = _pin(tmp_path, [[DATASET, "ALL", MONTH, EARLY, 1, "0" * 64]], form=1)
    with pytest.raises(VintageError, match="no format 2"):
        bulk_files(tmp_path, DATASET, ["ALL"], [MONTH])
    path.write_text("{", encoding="utf-8")
    with pytest.raises(VintageError, match="not JSON"):
        bulk_files(tmp_path, DATASET, ["ALL"], [MONTH])
    row: list[object] = [DATASET, "ALL", MONTH, EARLY, 1, "0" * 64]
    for bad in ([row, row], [row[:5]], [[*row[:4], True, "0" * 64]], [[*row[:3], 7, 1, ""]], ["x"]):
        with pytest.raises(VintageError):
            parse_pins(json.dumps({"format": 2, "entries": bad}))
    with pytest.raises(VintageError):
        parse_pins("[]")


def test_the_record_is_read_again_when_it_changed(tmp_path: Path) -> None:
    assert pinned_versions(tmp_path) == {}
    path = _pin(tmp_path, [[DATASET, "ALL", MONTH, EARLY, 1, "0" * 64]])
    assert pinned_versions(tmp_path) == {(DATASET, "ALL", MONTH): EARLY}
    assert pinned_versions(tmp_path) is pinned_versions(tmp_path)  # unchanged file: the cached mapping
    _pin(tmp_path, [[DATASET, "ALL", MONTH, EARLY, 1, "0" * 64], [DATASET, "ALL", "2025-04", LATER, 1, "0" * 64]])
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert len(pinned_versions(tmp_path)) == 2


def test_the_whole_dataset_loader_follows_the_pin_too(tmp_path: Path) -> None:
    import polars as pl

    dataset = "alternative.fng_1d"
    folder = tmp_path / "lake" / dataset / MONTH
    folder.mkdir(parents=True)
    for version, value in ((EARLY, 1.0), (LATER, 2.0)):
        pl.DataFrame({"event_ns": [1], "value": [value]}).write_parquet(folder / f"MARKET-{MONTH}-{version}.parquet")
    assert load_dataset(tmp_path, dataset)["value"].to_list() == [2.0]
    _pin(tmp_path, [[dataset, "MARKET", MONTH, EARLY, 1, "0" * 64]])
    assert load_dataset(tmp_path, dataset)["value"].to_list() == [1.0]
