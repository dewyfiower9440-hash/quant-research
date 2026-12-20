"""D0 key handling (data expansion 2 step 5): env files, the Secret wrapper, redaction and the Upbit JWT.
Fake keys only; the JWT vectors were computed independently with Node's crypto module (HS256, the PyJWT layout
the Upbit docs use: header {"alg":"HS256","typ":"JWT"}, compact JSON, base64url without padding)."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest

from quant_research.d0.keys import (
    DEFAULT_COINALYZE_ENV,
    DEFAULT_UPBIT_ENV,
    KeyMissingError,
    Secret,
    key_status,
    load_keys,
    parse_env,
    redact,
    upbit_auth_header,
    upbit_jwt,
)

ACCESS = "fake-access-key-for-tests-0000000000000"
FAKE_SK = "fake-secret-key-for-tests-1111111111111"
NONCE = "00000000-0000-4000-8000-000000000000"
QUERY = "currency=BTC&states[]=wait&states[]=watch"
JWT_NO_QUERY = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJhY2Nlc3Nfa2V5IjoiZmFrZS1hY2Nlc3Mta2V5LWZvci10ZXN0cy0wMDAwMDAwMDAwMDAwIiwibm9uY2UiOiIwMDAwMDAwMC0wMDAwLTQwMDAt"
    "ODAwMC0wMDAwMDAwMDAwMDAifQ."
    "vGI2glf2AqP57IfrclWuyLm_3ROxpXCEWd9Lvmd4Yz8"
)
JWT_QUERY = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJhY2Nlc3Nfa2V5IjoiZmFrZS1hY2Nlc3Mta2V5LWZvci10ZXN0cy0wMDAwMDAwMDAwMDAwIiwibm9uY2UiOiIwMDAwMDAwMC0wMDAwLTQwMDAt"
    "ODAwMC0wMDAwMDAwMDAwMDAiLCJxdWVyeV9oYXNoIjoiODZiYzZlYTg5ZWEyNjhmODVkYzA5NTUzNjdkNTEzNjhiMmIwNmFjOGNmNjk3YTM5YjJi"
    "OWM5ZmRhNDQyMjAyYzQxMjM5M2ExNjg5NDY3MzFmMDBiOWY0ZGM1ZmU1MmRiNmEyOTRhNGM3OWMwNTBjYzY4MmQxNWI5Nzg0NTU1ZGMiLCJxdWVy"
    "eV9oYXNoX2FsZyI6IlNIQTUxMiJ9."
    "INUSkfdCbj02skyHLAfhWAeL-CWTNRPOIHC2aucaZzI"
)


def _payload(token: str) -> dict[str, object]:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def test_the_upbit_jwt_matches_the_independent_vectors() -> None:
    access, secret = Secret(ACCESS), Secret(FAKE_SK)
    assert upbit_jwt(access, secret, nonce=NONCE).reveal() == JWT_NO_QUERY
    with_query = upbit_jwt(access, secret, QUERY, nonce=NONCE).reveal()
    assert with_query == JWT_QUERY
    payload = _payload(with_query)
    assert payload["query_hash"] == hashlib.sha512(QUERY.encode()).hexdigest()
    assert payload["query_hash_alg"] == "SHA512"
    assert "query_hash" not in _payload(JWT_NO_QUERY)


def test_every_upbit_jwt_has_a_new_nonce_and_the_header_hides_the_token() -> None:
    access, secret = Secret(ACCESS), Secret(FAKE_SK)
    first, second = (_payload(upbit_jwt(access, secret).reveal())["nonce"] for _ in range(2))
    assert first != second and len(str(first)) == 36
    header = upbit_auth_header(access, secret)
    assert header["Authorization"].startswith("Bearer ey")
    assert FAKE_SK not in header["Authorization"]


def test_a_secret_never_shows_its_value() -> None:
    s = Secret(FAKE_SK)
    assert repr(s) == "Secret('***')" and str(s) == "***" and f"{s}" == "***"
    assert FAKE_SK not in repr({"k": s}) and FAKE_SK not in str([s])
    assert len(s) == len(FAKE_SK) and s.reveal() == FAKE_SK
    assert not Secret("")


def test_the_env_parser_reads_plain_export_and_quoted_lines() -> None:
    text = (
        "# comment\n\nUPBIT_ACCESS_KEY=abc\nexport UPBIT_SECRET_KEY = 'def'\n"
        'COINALYZE_API_KEY="ghi"\r\nBROKEN LINE\nEMPTY=\n'
    )
    parsed = parse_env(text)
    assert {k: v.reveal() for k, v in parsed.items()} == {
        "UPBIT_ACCESS_KEY": "abc",
        "UPBIT_SECRET_KEY": "def",
        "COINALYZE_API_KEY": "ghi",
        "EMPTY": "",
    }


def test_a_missing_file_or_an_empty_variable_is_a_key_missing_error_without_values(tmp_path: Path) -> None:
    path = tmp_path / "upbit.env"
    with pytest.raises(KeyMissingError, match="no key file"):
        load_keys(path, ("UPBIT_ACCESS_KEY", "UPBIT_SECRET_KEY"))
    path.write_bytes(f"UPBIT_ACCESS_KEY={ACCESS}\nUPBIT_SECRET_KEY=\n".encode())
    with pytest.raises(KeyMissingError, match="UPBIT_SECRET_KEY") as caught:
        load_keys(path, ("UPBIT_ACCESS_KEY", "UPBIT_SECRET_KEY"))
    assert ACCESS not in str(caught.value)
    path.write_bytes(f"UPBIT_ACCESS_KEY={ACCESS}\nUPBIT_SECRET_KEY={FAKE_SK}\n".encode())
    keys = load_keys(path, ("UPBIT_ACCESS_KEY", "UPBIT_SECRET_KEY"))
    assert keys["UPBIT_SECRET_KEY"].reveal() == FAKE_SK
    # the secrets folder as paths.default_secrets_dir at import (its rule: tests/test_paths.py)
    assert (DEFAULT_UPBIT_ENV.name, DEFAULT_COINALYZE_ENV.name) == ("upbit.env", "coinalyze.env")
    assert DEFAULT_UPBIT_ENV.parent == DEFAULT_COINALYZE_ENV.parent


def test_the_key_status_says_presence_and_length_only(tmp_path: Path) -> None:
    path = tmp_path / "coinalyze.env"
    assert key_status(path, ("COINALYZE_API_KEY",)) == "file missing"
    path.write_bytes(f"COINALYZE_API_KEY={FAKE_SK}\n".encode())
    status = key_status(path, ("COINALYZE_API_KEY", "OTHER"))
    assert status == f"file present; COINALYZE_API_KEY length {len(FAKE_SK)}; OTHER missing"
    assert FAKE_SK not in status


@pytest.mark.parametrize(
    "text",
    [
        f"401 for headers {{'Authorization': 'Bearer {JWT_NO_QUERY}'}}",
        f"Authorization: Bearer {JWT_NO_QUERY}",
        f"request failed: api_key={FAKE_SK}&symbols=BTCUSDT.6",
        f"headers={{'api_key': '{FAKE_SK}', 'accept': 'json'}}",
        f"token {JWT_QUERY} rejected",
        f"signature {JWT_NO_QUERY.split('.')[2]} with key {FAKE_SK}",
    ],
)
def test_redaction_removes_keys_tokens_signatures_and_auth_headers(text: str) -> None:
    out = redact(text, (Secret(FAKE_SK), Secret(ACCESS)))
    for leaked in (FAKE_SK, ACCESS, JWT_NO_QUERY, JWT_QUERY, JWT_NO_QUERY.split(".")[2]):
        assert leaked not in out
    assert "***" in out


def test_redaction_keeps_ordinary_text() -> None:
    text = "GET https://api.upbit.com/v1/status/wallet -> 401 no_authorization_ip"
    assert redact(text, (Secret(FAKE_SK),)) == text
    assert redact("short key", (Secret("ab"),)) == "short key"  # a value too short to replace safely is left


# obviously fake (security audit of data expansion 2: a random-looking 40-character value reads like a real key to
# people and to secret scanners), the length of an Upbit key
LEAK = "FAKE-leak-value-for-redaction-tests-0000"


def test_redaction_ignores_the_case_of_a_secret_value() -> None:
    """Security audit (low): a server echoing the key in another case passed through."""
    out = redact(f"echo {FAKE_SK.upper()} and {FAKE_SK.lower()}", (Secret(FAKE_SK),))
    assert FAKE_SK.upper() not in out and FAKE_SK.lower() not in out
    assert out == "echo *** and ***"


@pytest.mark.parametrize(
    "text",
    [
        f"UPBIT_SECRET_KEY={LEAK}",
        f"UPBIT_ACCESS_KEY: {LEAK}",
        f"COINALYZE_API_KEY={LEAK}",
        f"headers x_api_key={LEAK}",
        f"Authorization: Basic {LEAK}",
        f"{{'authorization': 'Token {LEAK}', 'accept': 'json'}}",
    ],
)
def test_redaction_without_the_secret_values_still_masks_named_keys_and_any_auth_scheme(text: str) -> None:
    """Review of data expansion 2 (medium): names after `_` and non-Bearer schemes passed through."""
    out = redact(text)
    assert LEAK not in out
    assert "***" in out


def test_an_unreadable_key_file_leaves_no_file_bytes_on_the_error(tmp_path: Path) -> None:
    """Review of data expansion 2 (low): the UnicodeDecodeError chained as context held the whole file."""
    path = tmp_path / "upbit.env"
    path.write_bytes(b"UPBIT_SECRET_KEY=" + FAKE_SK.encode() + bytes([0xFF, 0xFE, 0x0A]))
    with pytest.raises(KeyMissingError, match="unreadable") as caught:
        load_keys(path, ("UPBIT_SECRET_KEY",))
    err: BaseException | None = caught.value
    while err is not None:
        held = getattr(err, "object", b"")
        assert not (isinstance(held, bytes) and FAKE_SK.encode() in held)
        assert FAKE_SK not in str(err)
        err = err.__cause__ or err.__context__
