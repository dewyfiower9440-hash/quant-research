"""tools/fetch_external.py (task `vintage`): the tool's own behaviour, with every request answered by a fake
transport and the data root in a temporary folder. No test here reaches the network."""

from __future__ import annotations

import json
import runpy
import types
from pathlib import Path

import httpx
import pytest

from quant_research.bulk.external import ALL_KEY, FNG_DATASET, pin_eligible, read_fetch_log

REPO = Path(__file__).resolve().parents[2]
JAN1 = 1_735_689_600  # 2025-01-01T00:00Z
DAY_S = 86_400
REAL_CLIENT = httpx.Client  # taken once: a test that runs the tool twice patches the name twice


def _fng(days: int) -> dict[str, object]:
    data = [
        {"value": str(40 + d % 50), "value_classification": "Fear", "timestamp": str(JAN1 + d * DAY_S)}
        for d in reversed(range(days))
    ]
    return {"name": "Fear and Greed Index", "data": data}


def _main(monkeypatch: pytest.MonkeyPatch, root: Path, argv: list[str], body: object) -> int:
    """Run the tool's main on `root` with one canned answer for every request."""
    monkeypatch.setenv("DATA_ROOT", str(root))

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(body).encode())

    def client(**_kwargs: object) -> httpx.Client:
        return REAL_CLIENT(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(httpx, "Client", client)
    monkeypatch.setattr("sys.argv", ["fetch_external.py", *argv])
    main = runpy.run_path(str(REPO / "tools" / "fetch_external.py"), run_name="not_main")["main"]
    assert isinstance(main, types.FunctionType)
    code = main()
    assert isinstance(code, int)
    return code


def test_a_whole_history_fetch_is_noted_so_its_months_can_be_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR-097: `bulk.external.pin_eligible` pins a month of a whole-history source only on the word of a fetch
    that asked for the whole history. The tool notes each such fetch after its write."""
    assert _main(monkeypatch, tmp_path, ["--sources", "fng"], _fng(40)) == 0
    assert json.loads(capsys.readouterr().out)["fng"]["months_written"] == 2
    log = read_fetch_log(tmp_path / "run" / "external-fetched.json")
    # review: the answer ends on 2025-02-09, long before the fetch began. The fetch certifies only as far as its
    # rows reach: January (ended a week before the last row) may be pinned, the unfinished February may not.
    assert log == {f"{FNG_DATASET}|MARKET|{ALL_KEY}": (JAN1 + 39 * DAY_S) * 10**9}
    assert pin_eligible(log, FNG_DATASET, "MARKET", "2025-01")
    assert not pin_eligible(log, FNG_DATASET, "MARKET", "2025-02")
    assert len(list((tmp_path / "lake" / FNG_DATASET).glob("*/*.parquet"))) == 2


@pytest.mark.parametrize("cut", [["--start", "2025-01-15"], ["--end", "2025-02-01"]])
def test_a_cut_run_or_an_empty_answer_certifies_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: list[str]
) -> None:
    assert _main(monkeypatch, tmp_path / "cut", ["--sources", "fng", *cut], _fng(40)) == 0
    assert read_fetch_log(tmp_path / "cut" / "run" / "external-fetched.json") == {}
    assert _main(monkeypatch, tmp_path / "empty", ["--sources", "fng"], _fng(0)) == 0
    assert read_fetch_log(tmp_path / "empty" / "run" / "external-fetched.json") == {}
