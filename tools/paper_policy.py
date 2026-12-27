"""The paper process's risk policy files (tradepath1): `<data root>/paper/policy.key`, `policy.json`, `policy.sig`.

Without a key nothing verifies and the paper process refuses every order (`paper.run.paper_verifier`, fail closed).
This tool makes what it reads; the USER runs it (the key is a secret, and the limits are the user's decision):

  init-key   writes a new random 32-byte key, readable by its owner only. Never replaces an existing key and never
             prints the key.
  sign       --limits <json> --version N --days D [--replace]: checks the limits, signs the policy (HMAC-SHA256 with
             the key, the form `risk.policy.FakeVerifier` verifies) and writes policy.json + policy.sig. An existing
             policy is replaced only with --replace and a HIGHER version (the paper process refuses a rollback).
  show       prints the policy's limits, version and expiry and whether the signature verifies. Exit 3 when it does
             not verify or has expired.

The limits file holds exactly the eight fields of `risk.limits.Limits`, all > 0. This HMAC is the paper stand-in,
not a funds control: the live host verifies ed25519 with a public key only (`live/signing.py`).
Exit 0 done, 3 refused (the reason goes to stderr)."""

from __future__ import annotations

import argparse
import json
import math
import os
import secrets
import sys
import time
from dataclasses import asdict, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from quant_research.paths import default_data_root
from quant_research.risk.limits import Limits
from quant_research.risk.policy import FakeVerifier, Policy, PolicyError, parse_policy, policy_bytes

DAY_NS = 86_400 * 10**9
KEY_BYTES = 32


class Refused(Exception):
    """The call is refused; the message says why."""


def _folder(root: Path) -> Path:
    return root / "paper"


def _write_private(path: Path, data: bytes, *, replace: bool) -> None:
    """Owner-only file in an owner-only folder. Without `replace` an existing file is an error (O_EXCL); with it the
    new content is written beside the target and moved over it, so a crash leaves the old file whole. The temporary
    name is created exclusively and never through a link: a leftover or planted `<name>.new` is refused, not
    followed (remove it by hand after looking at it)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    target = path.with_name(path.name + ".new") if replace else path
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    os.chmod(target, 0o600)
    if replace:
        os.replace(target, path)


def _key(root: Path) -> bytes:
    path = _folder(root) / "policy.key"
    try:
        mode = path.stat().st_mode
        secret = path.read_bytes()
    except OSError as e:
        raise Refused(f"no policy key at {path}: run init-key first") from e
    if len(secret) < KEY_BYTES:
        raise Refused(f"the policy key at {path} is shorter than {KEY_BYTES} bytes")
    if mode & 0o077:  # the paper process refuses such a key (paper.run.paper_verifier): say so here, not there
        raise Refused(f"the policy key at {path} is open to group or others (mode {mode & 0o777:o}): chmod 600")
    return secret


def _limits(path: Path) -> Limits:
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"the limits file {path} cannot be read as JSON: {e}") from e
    names = [f.name for f in fields(Limits)]
    raw = cast(dict[str, object], loaded) if isinstance(loaded, dict) else {}
    if sorted(raw) != sorted(names):
        raise Refused(f"the limits file must hold exactly these fields: {', '.join(names)}")
    numbers: dict[str, float] = {}
    for name in names:
        value = raw[name]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise Refused(f"limit {name} is not a number")
        try:
            numbers[name] = float(value)
        except OverflowError as e:
            raise Refused(f"limit {name} is too large to be a number") from e
        if not math.isfinite(numbers[name]):  # json reads NaN / Infinity; NaN would pass every `> 0` check
            raise Refused(f"limit {name} is not a finite number")
    whole = numbers["max_orders_per_minute"]
    if whole != int(whole):
        raise Refused("limit max_orders_per_minute must be a whole number")
    try:
        return Limits(
            numbers["max_gross_notional"],
            numbers["max_symbol_notional"],
            numbers["max_leverage"],
            numbers["max_daily_loss"],
            numbers["max_weekly_loss"],
            numbers["max_total_loss"],
            int(whole),
            numbers["max_order_notional"],
        )
    except ValueError as e:
        raise Refused(str(e)) from e


def init_key(root: Path) -> dict[str, object]:
    path = _folder(root) / "policy.key"
    try:
        _write_private(path, secrets.token_bytes(KEY_BYTES), replace=False)
    except FileExistsError as e:
        raise Refused(f"{path} exists: a policy key is never replaced by this tool") from e
    return {"key": str(path), "bytes": KEY_BYTES, "mode": "0600"}


def sign(root: Path, limits_file: Path, *, version: int, days: int, replace: bool, now_ns: int) -> dict[str, object]:
    secret = _key(root)
    limits = _limits(limits_file)
    if version < 1 or days < 1:
        raise Refused("--version and --days must be >= 1")
    body, sig = _folder(root) / "policy.json", _folder(root) / "policy.sig"
    if body.exists() or sig.exists():
        if not replace:
            raise Refused(f"{body} exists: pass --replace and a higher --version to replace it")
        try:
            current = parse_policy(body.read_bytes()).version
        except (OSError, PolicyError) as e:
            raise Refused(f"the policy in place cannot be read ({e}): move it away by hand first") from e
        if version <= current:
            raise Refused(f"--version {version} is not above the policy in place ({current}): a rollback is refused")
    temporary = (sig.with_name(sig.name + ".new"), body.with_name(body.name + ".new"))
    leftovers = [str(f) for f in temporary if os.path.lexists(f)]
    if leftovers:  # checked before either file is written, so the pair in place stays the one that verifies
        raise Refused(f"a leftover temporary file is in the way ({', '.join(leftovers)}): look at it, then remove it")
    policy = Policy(version, limits, now_ns, now_ns + days * DAY_NS)
    message = policy_bytes(policy)
    signature = FakeVerifier(secret).sign(message).hex()
    # the signature first: a crash between the two leaves a pair that does not verify (refused), never a new
    # body under an old signature that could
    _write_private(sig, (signature + "\n").encode("ascii"), replace=replace)
    _write_private(body, message, replace=replace)
    return {"policy": str(body), "version": version, "expires": _utc(policy.expires_ns)}


def show(root: Path, *, now_ns: int) -> tuple[dict[str, object], bool]:
    secret = _key(root)
    body, sig = _folder(root) / "policy.json", _folder(root) / "policy.sig"
    try:
        message = body.read_bytes()
        signature = bytes.fromhex(sig.read_text(encoding="utf-8").strip())
        policy = parse_policy(message)
    except (OSError, ValueError, PolicyError) as e:
        raise Refused(f"the policy files under {body.parent} cannot be read: {e}") from e
    verified = FakeVerifier(secret).verify(message, signature)
    expired = policy.expires_ns <= now_ns
    out: dict[str, object] = {
        "version": policy.version,
        "limits": asdict(policy.limits),
        "issued": _utc(policy.issued_ns),
        "expires": _utc(policy.expires_ns),
        "verified": verified,
        "expired": expired,
    }
    return out, verified and not expired


def _utc(ns: int) -> str:
    return datetime.fromtimestamp(ns / 1e9, UTC).isoformat()


def main(argv: list[str] | None = None, *, now_ns: int | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("init-key", "sign", "show"):
        p = sub.add_parser(name)
        p.add_argument("--root", type=Path, default=None, help="data root (default: the platform's qr-data)")
        if name == "sign":
            p.add_argument("--limits", type=Path, required=True)
            p.add_argument("--version", type=int, required=True)
            p.add_argument("--days", type=int, required=True, help="days until the policy expires")
            p.add_argument("--replace", action="store_true")
    a = parser.parse_args(argv)
    root = cast(Path, a.root) if a.root is not None else default_data_root()
    now = time.time_ns() if now_ns is None else now_ns
    try:
        if a.command == "init-key":
            out, ok = init_key(root), True
        elif a.command == "sign":
            out = sign(
                root,
                cast(Path, a.limits),
                version=cast(int, a.version),
                days=cast(int, a.days),
                replace=cast(bool, a.replace),
                now_ns=now,
            )
            ok = True
        else:
            out, ok = show(root, now_ns=now)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 3
    print(json.dumps(out, sort_keys=True))
    return 0 if ok else 3


if __name__ == "__main__":
    raise SystemExit(main())
