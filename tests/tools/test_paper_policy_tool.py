"""tradepath1: `tools/paper_policy.py` makes the paper policy key and signs a policy the paper process accepts
(`paper.run.paper_verifier` / `load_policy`). Temporary folders only; the key is never printed."""

from __future__ import annotations

import json
import runpy
import stat
import types
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from quant_research.paper.run import load_policy, paper_verifier
from quant_research.risk.policy import PolicyError, PolicyStore, RefuseAllVerifier

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "paper_policy.py"))
assert isinstance(TOOL["main"], types.FunctionType)
main = cast(Callable[..., int], TOOL["main"])
NOW = 1_800_000_000 * 10**9
DAY = 86_400 * 10**9
LIMITS = {
    "max_gross_notional": 50_000.0,
    "max_symbol_notional": 20_000.0,
    "max_leverage": 3.0,
    "max_daily_loss": 500.0,
    "max_weekly_loss": 1_000.0,
    "max_total_loss": 2_000.0,
    "max_orders_per_minute": 100,
    "max_order_notional": 5_000.0,
}


def _limits(tmp_path: Path, body: dict[str, object] | None = None) -> Path:
    path = tmp_path / "limits.json"
    path.write_text(json.dumps(LIMITS if body is None else body), encoding="utf-8")
    return path


def _signed(tmp_path: Path, *extra: str) -> int:
    args = ["sign", "--root", str(tmp_path), "--limits", str(_limits(tmp_path)), "--version", "1", "--days", "30"]
    return main([*args, *extra], now_ns=NOW)


def test_init_key_writes_a_private_key_file_and_never_prints_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 0
    key = tmp_path / "paper" / "policy.key"
    secret = key.read_bytes()
    assert len(secret) == 32 and stat.S_IMODE(key.stat().st_mode) == 0o600
    out = capsys.readouterr()
    shown = out.out + out.err
    assert secret.hex() not in shown and str(key) in shown


def test_init_key_never_replaces_an_existing_key(tmp_path: Path) -> None:
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 0
    before = (tmp_path / "paper" / "policy.key").read_bytes()
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 3
    assert (tmp_path / "paper" / "policy.key").read_bytes() == before


def test_a_signed_policy_is_what_the_paper_process_accepts(tmp_path: Path) -> None:
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 0
    assert _signed(tmp_path) == 0
    store = PolicyStore(paper_verifier(tmp_path))
    load_policy(tmp_path, store, now_ns=NOW + DAY)
    active = store.active(now_ns=NOW + DAY)
    assert active.version == 1 and active.limits.max_daily_loss == 500.0
    assert active.issued_ns == NOW and active.expires_ns == NOW + 30 * DAY
    for name in ("policy.json", "policy.sig"):
        assert stat.S_IMODE((tmp_path / "paper" / name).stat().st_mode) == 0o600


def test_a_policy_changed_after_signing_is_refused_by_the_paper_process_and_by_show(tmp_path: Path) -> None:
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 0
    assert _signed(tmp_path) == 0
    assert main(["show", "--root", str(tmp_path)], now_ns=NOW) == 0
    body = tmp_path / "paper" / "policy.json"
    body.write_text(body.read_text(encoding="utf-8").replace("500.0", "5000000.0"), encoding="utf-8")
    with pytest.raises(PolicyError):
        load_policy(tmp_path, PolicyStore(paper_verifier(tmp_path)), now_ns=NOW + DAY)
    assert main(["show", "--root", str(tmp_path)], now_ns=NOW) == 3


def test_sign_without_a_key_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    assert _signed(tmp_path) == 3
    assert not (tmp_path / "paper" / "policy.json").exists()


def test_sign_does_not_overwrite_a_policy_without_replace_and_replace_needs_a_higher_version(tmp_path: Path) -> None:
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 0
    assert _signed(tmp_path) == 0
    first = (tmp_path / "paper" / "policy.json").read_bytes()
    assert _signed(tmp_path) == 3  # no --replace
    assert _signed(tmp_path, "--replace") == 3  # the same version: the paper process would refuse it as a rollback
    assert (tmp_path / "paper" / "policy.json").read_bytes() == first
    args = ["sign", "--root", str(tmp_path), "--limits", str(_limits(tmp_path)), "--version", "2", "--days", "7"]
    assert main([*args, "--replace"], now_ns=NOW + DAY) == 0
    store = PolicyStore(paper_verifier(tmp_path))
    load_policy(tmp_path, store, now_ns=NOW + DAY)
    assert store.active(now_ns=NOW + DAY).version == 2


@pytest.mark.parametrize(
    "body",
    [
        {**LIMITS, "max_leverage": 0.0},  # every limit must be > 0
        {k: v for k, v in LIMITS.items() if k != "max_total_loss"},  # a limit left out
        {**LIMITS, "max_position": 1.0},  # a name the policy does not have
    ],
)
def test_bad_limits_are_refused_before_anything_is_written(tmp_path: Path, body: dict[str, object]) -> None:
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 0
    args = ["sign", "--root", str(tmp_path), "--limits", str(_limits(tmp_path, body)), "--version", "1", "--days", "30"]
    assert main(args, now_ns=NOW) == 3
    assert not (tmp_path / "paper" / "policy.json").exists()


def test_show_prints_the_limits_and_the_expiry_but_not_the_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 0
    assert _signed(tmp_path) == 0
    capsys.readouterr()
    assert main(["show", "--root", str(tmp_path)], now_ns=NOW + 31 * DAY) == 3  # verified but expired
    out = json.loads(capsys.readouterr().out)
    assert out["verified"] is True and out["expired"] is True and out["version"] == 1
    assert out["limits"]["max_daily_loss"] == 500.0
    assert (tmp_path / "paper" / "policy.key").read_bytes().hex() not in json.dumps(out)


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_a_limit_that_is_not_a_finite_number_is_refused(tmp_path: Path, bad: str) -> None:
    """Security review: `json` reads NaN / Infinity, NaN passes `> 0`, and every later comparison with it is False:
    a validly signed policy without a limit."""
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 0
    path = tmp_path / "limits.json"
    path.write_text(json.dumps(LIMITS).replace("50000.0", bad), encoding="utf-8")
    assert bad in path.read_text(encoding="utf-8")
    args = ["sign", "--root", str(tmp_path), "--limits", str(path), "--version", "1", "--days", "30"]
    assert main(args, now_ns=NOW) == 3
    assert not (tmp_path / "paper" / "policy.json").exists()


def test_the_policy_folder_is_private_and_a_planted_link_is_not_followed_on_replace(tmp_path: Path) -> None:
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 0
    assert stat.S_IMODE((tmp_path / "paper").stat().st_mode) == 0o700
    assert _signed(tmp_path) == 0
    victim = tmp_path / "victim.txt"
    victim.write_text("untouched", encoding="utf-8")
    (tmp_path / "paper" / "policy.sig.new").symlink_to(victim)  # a leftover or planted temporary name
    args = ["sign", "--root", str(tmp_path), "--limits", str(_limits(tmp_path)), "--version", "2", "--days", "7"]
    assert main([*args, "--replace"], now_ns=NOW + DAY) == 3
    assert victim.read_text(encoding="utf-8") == "untouched"
    store = PolicyStore(paper_verifier(tmp_path))
    load_policy(tmp_path, store, now_ns=NOW + DAY)
    assert store.active(now_ns=NOW + DAY).version == 1  # the policy in place is still the one that verifies


def test_a_key_others_can_read_is_refused_by_sign_and_show_as_the_paper_process_refuses_it(tmp_path: Path) -> None:
    """Docs review: the tool signed with a hand-made 0644 key and `show` said verified, while the process refuses
    such a key and with it every order."""
    assert main(["init-key", "--root", str(tmp_path)], now_ns=NOW) == 0
    assert _signed(tmp_path) == 0
    (tmp_path / "paper" / "policy.key").chmod(0o644)
    assert main(["show", "--root", str(tmp_path)], now_ns=NOW) == 3
    args = ["sign", "--root", str(tmp_path), "--limits", str(_limits(tmp_path)), "--version", "2", "--days", "7"]
    assert main([*args, "--replace"], now_ns=NOW) == 3
    assert isinstance(paper_verifier(tmp_path), RefuseAllVerifier)  # the same answer on the process side
