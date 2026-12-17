"""ADR-084 code bundle A (P1a, item A): `approval_problem`, the pure rule of the validator's query gate, and the
approval file reader. An approval is bound to the pending requests ((request id, spec hash) pairs in submission
order), to the current rule hash and to the requests an earlier run left registered."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from quant_research.validator.process import (
    APPROVAL_KEYS,
    APPROVAL_MAX_BYTES,
    PendingRequest,
    approval_problem,
    approval_template,
    approved_pairs,
    pairs_problem,
    read_approval,
)
from quant_research.validator.store import ValidatorError

RULE = "a" * 64
SUBMITTED = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)  # the newest pending request
NOW = datetime(2026, 12, 17, 9, 0, 0, tzinfo=UTC)
NS = int(SUBMITTED.timestamp()) * 10**9
PENDING = [PendingRequest(3, "spec-3", NS - 10**9, False), PendingRequest(4, "spec-4", NS, False)]


def _requests(*ids: int) -> list[dict[str, object]]:
    return [{"request_id": i, "spec_hash": f"spec-{i}"} for i in ids]


def _approval(**changes: object) -> dict[str, object]:
    body: dict[str, object] = {
        "rule_hash": RULE,
        "requests": _requests(3, 4),
        "decision": "ADR-082 decision 2",
        "approved_by": "user",
        "approved_at": "2026-12-12T09:00:00+09:00",
    }
    return body | changes


def _why(approval: dict[str, object] | None, pending: list[PendingRequest] | None = None) -> str | None:
    return approval_problem(approval, PENDING if pending is None else pending, RULE, now=NOW)


def test_the_test_approval_is_valid() -> None:
    """Every case below changes one thing of this approval, so it fails for that thing only."""
    assert _why(_approval()) is None
    assert _why(_approval(retry_registered=[])) is None  # the key may be there when nothing needs it


def test_no_pending_request_needs_no_approval() -> None:
    assert _why(None, []) is None
    assert _why({}, []) is None  # whatever the file holds: nothing is queried
    assert _why(_approval(rule_hash="b" * 64), []) is None


def test_pending_requests_without_an_approval_are_a_problem() -> None:
    why = _why(None)
    assert why is not None and "2 pending request(s) and no approval" in why


def test_another_rule_hash_is_a_problem() -> None:
    why = _why(_approval(rule_hash="b" * 64))
    assert why is not None and f"approves rule {'b' * 64}, not the current rule {RULE}" in why


@pytest.mark.parametrize(
    ("requests", "fragment"),
    [
        (_requests(3), "names 1 request(s), 2 are pending; pending request 4 is not named"),
        (_requests(3, 4, 5), "names 3 request(s), 2 are pending; request 5 is not pending"),
        (_requests(4, 3), "position 1 names request 4, the pending one there is 3"),
        (_requests(3, 5), "request 5 is not pending"),
        ([], "names 0 request(s), 2 are pending; pending request 3 is not named"),
        (_requests(3, 4, 4), "request 4 is named more than once"),
        (
            [{"request_id": 3, "spec_hash": "spec-3"}, {"request_id": 4, "spec_hash": "spec-x"}],
            "request 4 is approved with spec spec-x, its submitted spec is spec-4",
        ),
    ],
    ids=["one fewer", "one more", "another order", "another id", "none", "twice", "another spec"],
)
def test_requests_must_be_exactly_the_pending_requests_in_order(
    requests: list[dict[str, object]], fragment: str
) -> None:
    why = _why(_approval(requests=requests))
    assert why is not None and fragment in why


def test_naming_a_request_that_is_no_longer_pending_says_what_to_do() -> None:
    """After a run judged request 3, the approval of 3 and 4 does not cover the remaining request 4."""
    why = _why(_approval(), PENDING[1:])
    assert why is not None
    assert "request 3 is not pending" in why
    assert "the approval names requests that are no longer pending; write a new approval for the remaining ones" in why


@pytest.mark.parametrize("key", APPROVAL_KEYS)
def test_a_missing_key_is_a_problem(key: str) -> None:
    body = _approval()
    del body[key]
    why = _why(body)
    assert why is not None and f"has no {key}" in why


REQUESTS_SHAPE = "requests must be a list of"
HASH_SHAPE = "rule_hash must be 64 lower-case hex digits"


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"requests": "3,4"}, REQUESTS_SHAPE),
        ({"requests": [3, 4]}, REQUESTS_SHAPE),  # the ids alone: the spec binding is missing
        ({"requests": [{"request_id": "3", "spec_hash": "spec-3"}, *_requests(4)]}, REQUESTS_SHAPE),
        ({"requests": [{"request_id": 3.0, "spec_hash": "spec-3"}, *_requests(4)]}, REQUESTS_SHAPE),
        ({"requests": [{"request_id": 3, "spec_hash": 3}, *_requests(4)]}, REQUESTS_SHAPE),
        ({"requests": [{"request_id": 3}, *_requests(4)]}, REQUESTS_SHAPE),
        ({"requests": [{"request_id": 3, "spec_hash": "spec-3", "note": "x"}, *_requests(4)]}, REQUESTS_SHAPE),
        ({"rule_hash": 7}, HASH_SHAPE),
        ({"rule_hash": None}, HASH_SHAPE),
        ({"rule_hash": "A" * 64}, HASH_SHAPE),
        ({"rule_hash": "a" * 63}, HASH_SHAPE),
        ({"rule_hash": "a" * 64 + " "}, HASH_SHAPE),
        ({"decision": ""}, "decision must be a non-empty string"),
        ({"decision": "   "}, "decision must be a non-empty string"),
        ({"decision": 82}, "decision must be a non-empty string"),
        ({"approved_by": ""}, "approved_by must be a non-empty string"),
        ({"approved_by": ["user"]}, "approved_by must be a non-empty string"),
        ({"approved_at": ""}, "approved_at must be a non-empty string"),
        ({"approved_at": 20261217}, "approved_at must be a non-empty string"),
        ({"retry_registered": "none"}, "retry_registered must be a list of request ids"),
        ({"retry_registered": ["3"]}, "retry_registered must be a list of request ids"),
        ({"retry_registered": [3]}, "but no pending request is left registered"),
    ],
)
def test_malformed_content_is_a_problem(changes: dict[str, object], fragment: str) -> None:
    why = _why(_approval(**changes))
    assert why is not None and fragment in why


def test_a_bool_is_no_request_id() -> None:
    """True == 1 in Python: against the pending request 1 only the bool guard can refuse this approval."""
    pending = [PendingRequest(1, "spec-1", NS, False)]
    good = _approval(requests=_requests(1))
    assert _why(good, pending) is None
    why = _why(_approval(requests=[{"request_id": True, "spec_hash": "spec-1"}]), pending)
    assert why is not None and REQUESTS_SHAPE in why
    registered = [PendingRequest(1, "spec-1", NS, True)]
    assert _why(good | {"retry_registered": [1]}, registered) is None
    why = _why(good | {"retry_registered": [True]}, registered)
    assert why is not None and "retry_registered must be a list of request ids" in why


def test_requests_left_registered_must_be_named_exactly() -> None:
    """M-3: judging a request an earlier run registered reads the holdout again; the approval has to say so."""
    pending = [PendingRequest(3, "spec-3", NS, True), PendingRequest(4, "spec-4", NS, False)]
    for body in (_approval(), _approval(retry_registered=[]), _approval(retry_registered=[3, 4])):
        why = _why(body, pending)
        assert why is not None and 'the approval must carry "retry_registered": [3]' in why
        assert "request(s) [3] were registered by an earlier run" in why
    assert _why(_approval(retry_registered=[3]), pending) is None


@pytest.mark.parametrize(
    ("approved_at", "fragment"),
    [
        ("yesterday", "approved_at is no ISO 8601 time: yesterday"),
        ("2026-12-12T09:00:00", "approved_at needs its offset"),  # a naive time is refused, not guessed
        ("2026-12-17T09:00:01+00:00", "is in the future"),
        ("2026-12-17T18:00:01+09:00", "is in the future"),
        ("2026-12-10T11:59:59+00:00", "is earlier than the newest request it names was submitted"),
    ],
)
def test_approved_at_must_be_a_time_between_the_submission_and_now(approved_at: str, fragment: str) -> None:
    why = _why(_approval(approved_at=approved_at))
    assert why is not None and fragment in why


@pytest.mark.parametrize(
    "approved_at", ["2026-12-10T12:00:00+00:00", "2026-12-17T09:00:00+00:00", "2026-12-12T00:00:00Z"]
)
def test_approved_at_boundaries_are_accepted(approved_at: str) -> None:
    assert _why(_approval(approved_at=approved_at)) is None


def test_a_refusal_echoes_at_most_64_characters_of_the_file() -> None:
    """L-4: what the file holds is repeated only in part."""
    long = "x" * 500
    for body in (
        _approval(rule_hash=long),
        _approval(approved_at=long),
        _approval(requests=[{"request_id": 3, "spec_hash": long}, *_requests(4)]),
        _approval(retry_registered=list(range(1000, 1200))),
    ):
        why = _why(body)
        assert why is not None and "x" * 65 not in why and len(why) < 400
    many = [(i, f"spec-{i}") for i in range(500)]
    why = pairs_problem(many, [*many[:300], many[301], many[300], *many[302:]])
    assert why is not None and len(why) < 200 and "position 301" in why  # counts and the first difference only


def test_the_template_names_the_pending_requests_and_the_registered_ones() -> None:
    pending = [PendingRequest(3, "spec-3", NS, True), PendingRequest(4, "spec-4", NS, False)]
    frame = approval_template(pending, RULE)
    assert frame == {
        "rule_hash": RULE,
        "requests": _requests(3, 4),
        "retry_registered": [3],
        "decision": "",
        "approved_by": "",
        "approved_at": "",
    }
    assert approved_pairs(pending) == [(3, "spec-3"), (4, "spec-4")]
    why = _why(frame, pending)  # the unfilled frame is not an approval
    assert why is not None and "decision must be a non-empty string" in why
    filled = frame | {"decision": "ADR", "approved_by": "user", "approved_at": (NOW - timedelta(hours=1)).isoformat()}
    assert _why(filled, pending) is None


def test_read_approval_reads_a_small_utf8_json_object(tmp_path: Path) -> None:
    import hashlib

    path = tmp_path / "validator-approval.json"
    assert read_approval(path) is None
    data = json.dumps(_approval()).encode("utf-8-sig")  # with a byte order mark
    path.write_bytes(data)
    loaded = read_approval(path)
    assert loaded is not None and loaded.body == _approval() and loaded.sha256 == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize(
    ("data", "fragment"),
    [
        (json.dumps({"a": 1}).encode("utf-16"), "is not UTF-8 text: save the file as UTF-8"),
        (json.dumps({"a": 1}).encode("utf-16-le"), "save the file as UTF-8"),  # no mark: NUL bytes inside
        (b"{", "is not JSON"),
        (b"[" * 100_000, "is larger than"),
        (b"[" * 50_000 + b"]" * 50_000, "is larger than"),
        (b"[" * 30_000 + b"]" * 30_000, "is not JSON"),  # nested too deep for the parser: no traceback
        (b"[]", "is not a JSON object"),
        (b"{" + b" " * APPROVAL_MAX_BYTES + b"}", "is larger than 65536 bytes"),
    ],
)
def test_read_approval_refuses_what_is_no_approval_file(tmp_path: Path, data: bytes, fragment: str) -> None:
    path = tmp_path / "validator-approval.json"
    path.write_bytes(data)
    with pytest.raises(ValidatorError) as refused:
        read_approval(path)
    assert fragment in str(refused.value) and len(str(refused.value)) < 300


def test_read_approval_refuses_a_folder(tmp_path: Path) -> None:
    path = tmp_path / "validator-approval.json"
    path.mkdir()
    with pytest.raises(ValidatorError, match="cannot be read"):
        read_approval(path)
