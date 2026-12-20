"""API keys of the keyed D0 jobs (data expansion 2): env files, a wrapper that never shows its value, redaction
of error text, and the Upbit JWT. Standard library only (no JWT package: HS256 is hmac + sha256 + base64url).

Rules (user instruction of data expansion 2):
- key values are never printed, logged, reported, committed or put in fixtures; a check says no more than "file
  present / variable present / length" (`key_status`);
- every error text a keyed request can produce goes through `redact` (key values, `Bearer` tokens, JWT-shaped
  tokens, HS256 signatures, `Authorization` / `api_key` header values);
- a missing file or an empty variable is a `KeyMissingError`: the job that needs the key is skipped with one warn
  line, nothing else is affected.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import uuid
from collections.abc import Iterable, Sequence
from pathlib import Path

from quant_research.paths import default_secrets_dir

DEFAULT_UPBIT_ENV = default_secrets_dir() / "upbit.env"
DEFAULT_COINALYZE_ENV = default_secrets_dir() / "coinalyze.env"
UPBIT_KEY_NAMES = ("UPBIT_ACCESS_KEY", "UPBIT_SECRET_KEY")
COINALYZE_KEY_NAMES = ("COINALYZE_API_KEY",)
MASK = "***"
MIN_REDACT_LEN = 6  # shorter values would blank ordinary words

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")
_BEARER = re.compile(r"(?i)\bbearer\s+[^\s'\",}]+")
# any scheme (Bearer, Basic, Token ...): the whole value up to a quote, comma, brace or line end
_AUTHORIZATION = re.compile(r"(?i)(?<![A-Za-z0-9])(authorization)(['\"]?\s*[:=]\s*['\"]?)([^'\"\r\n,}]+)")
# key names, also with a prefix after `_` (UPBIT_SECRET_KEY, COINALYZE_API_KEY, x_api_key)
_HEADER = re.compile(
    r"(?i)(?<![A-Za-z0-9])([A-Za-z0-9_]*?(?:api[_-]?key|access[_-]?key|secret[_-]?key))"
    r"(['\"]?\s*[:=]\s*['\"]?)([^'\"&,\s}]+)"
)
_HS256_SIGNATURE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])")


class KeyMissingError(RuntimeError):
    """The key file is missing or unreadable, or a variable is absent or empty. The message names the file and the
    variables, never a value."""


class Secret:
    """A key value that shows `***` wherever it is printed, formatted or put in a container's repr."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """The value itself: only for building the request that needs it."""
        return self._value

    def __repr__(self) -> str:
        return f"Secret('{MASK}')"

    def __str__(self) -> str:
        return MASK

    def __format__(self, spec: str) -> str:
        return MASK

    def __len__(self) -> int:
        return len(self._value)


def parse_env(text: str) -> dict[str, Secret]:
    """`NAME=value` lines (optional `export `, optional quotes, `#` comments, CRLF and a BOM allowed). Lines that
    are not of that form are ignored; the values are wrapped at once."""
    out: dict[str, Secret] = {}
    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        name, _, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if not _NAME.fullmatch(name):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[name] = Secret(value)
    return out


def _read(path: Path) -> dict[str, Secret]:
    """The parsed file. The error is raised outside the `except` block: a chained UnicodeDecodeError would carry
    the file's bytes (its `.object`), keys included."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        reason = None
    except (OSError, UnicodeDecodeError) as e:
        reason = type(e).__name__
    else:
        return parse_env(text)
    if reason is None:
        raise KeyMissingError(f"no key file at {path}")
    raise KeyMissingError(f"key file {path} is unreadable ({reason})")


def load_keys(path: Path, names: Sequence[str]) -> dict[str, Secret]:
    """The named variables of an env file, each non-empty, or `KeyMissingError`."""
    found = _read(path)
    missing = [n for n in names if n not in found or not found[n]]
    if missing:
        raise KeyMissingError(f"{path}: empty or missing variable(s): {', '.join(missing)}")
    return {n: found[n] for n in names}


def key_status(path: Path, names: Sequence[str]) -> str:
    """What may be said about a key file: whether it exists, and each variable's presence and length."""
    try:
        found = _read(path)
    except KeyMissingError:
        return "file missing" if not path.exists() else "file unreadable"
    parts = ["file present"]
    for n in names:
        secret = found.get(n)
        parts.append(f"{n} missing" if secret is None else f"{n} empty" if not secret else f"{n} length {len(secret)}")
    return "; ".join(parts)


def redact(text: str, secrets: Iterable[Secret] = ()) -> str:
    """`text` without key values, bearer tokens, JWT-shaped tokens, HS256 signatures and auth header values."""
    for secret in secrets:
        value = secret.reveal()
        if len(value) >= MIN_REDACT_LEN:  # in any case: a server may echo the key upper- or lower-cased
            text = re.sub(re.escape(value), MASK, text, flags=re.IGNORECASE)
    text = _JWT.sub(MASK, text)
    text = _BEARER.sub(f"Bearer {MASK}", text)
    text = _AUTHORIZATION.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
    text = _HEADER.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
    return _HS256_SIGNATURE.sub(MASK, text)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _compact(obj: dict[str, str]) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


def upbit_jwt(access_key: Secret, secret_key: Secret, query: str | None = None, *, nonce: str | None = None) -> Secret:
    """The Upbit API token (HS256), laid out as the Upbit docs' PyJWT example makes it: payload `access_key`,
    `nonce` (a new uuid4 per request) and, when the request has a query, `query_hash` (SHA512 hex of the query
    string before percent-encoding, e.g. `states[]=wait`, as the docs' `unquote(urlencode(params))`; 미확인 until a
    keyed call with a query is made: `upbit-wallet` sends none) with `query_hash_alg` `SHA512`."""
    payload = {"access_key": access_key.reveal(), "nonce": nonce or str(uuid.uuid4())}
    if query:
        payload["query_hash"] = hashlib.sha512(query.encode("utf-8")).hexdigest()
        payload["query_hash_alg"] = "SHA512"
    signing_input = f"{_b64url(_compact({'alg': 'HS256', 'typ': 'JWT'}))}.{_b64url(_compact(payload))}"
    signature = hmac.new(secret_key.reveal().encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return Secret(f"{signing_input}.{_b64url(signature)}")


def upbit_auth_header(access_key: Secret, secret_key: Secret, query: str | None = None) -> dict[str, str]:
    """The `Authorization: Bearer <JWT>` header of one Upbit request (a new nonce each call)."""
    return {"Authorization": f"Bearer {upbit_jwt(access_key, secret_key, query).reveal()}"}
