"""What the port into the repository changed in the store: the root guard, the commit in the header, the version.
The record format itself must stay what the files already under qr-data/d0 are (fixed expectations below)."""

from __future__ import annotations

import gzip
import json
import os
import sys
from pathlib import Path

import pytest

from quant_research.capture import run as t0_run
from quant_research.d0 import store

T0_NS = 1_764_547_200 * 10**9  # 2025-12-01T00:00:00Z


def test_root_inside_this_repository_is_refused() -> None:
    repo = store.repo_root()
    assert (repo / ".git").exists()  # the test runs from a checkout
    for root in (repo, repo / "data", repo / "src" / "quant_research" / "d0" / "out"):
        with pytest.raises(store.StoreError, match="git work tree"):
            store.check_root(root)


def test_root_inside_any_git_work_tree_is_refused(tmp_path: Path) -> None:
    (tmp_path / "other" / ".git").mkdir(parents=True)
    with pytest.raises(store.StoreError, match="git work tree"):
        store.check_root(tmp_path / "other")
    with pytest.raises(store.StoreError, match="git work tree"):
        store.check_root(tmp_path / "other" / "deep" / "d0")
    (tmp_path / "worktree").mkdir()
    (tmp_path / "worktree" / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")  # a linked work tree
    with pytest.raises(store.StoreError, match="git work tree"):
        store.check_root(tmp_path / "worktree" / "d0")


def test_root_outside_a_work_tree_is_accepted_and_resolved(tmp_path: Path) -> None:
    (tmp_path / "other" / ".git").mkdir(parents=True)  # a sibling repository does not matter
    assert store.check_root(tmp_path / "qr-data" / "d0") == (tmp_path / "qr-data" / "d0").resolve()


def test_raw_refusal_is_reported_before_the_work_tree(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    with pytest.raises(store.StoreError, match="'raw' directory"):
        store.check_root(tmp_path / "raw" / "d0")


def test_git_sha_reads_what_the_t0_collector_reads() -> None:
    repo = store.repo_root()
    assert repo == t0_run.repo_root()
    sha = store.git_sha(repo)
    assert sha == t0_run.git_sha(repo)
    assert sha is not None
    assert len(sha) == 40


def test_git_sha_follows_a_ref_a_detached_head_and_packed_refs(tmp_path: Path) -> None:
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git / "refs" / "heads" / "main").write_text("a" * 40 + "\n", encoding="utf-8")
    assert store.git_sha(tmp_path) == "a" * 40
    (git / "refs" / "heads" / "main").unlink()
    (git / "packed-refs").write_text(f"# pack-refs\n{'b' * 40} refs/heads/main\n", encoding="utf-8")
    assert store.git_sha(tmp_path) == "b" * 40
    (git / "HEAD").write_text("c" * 40 + "\n", encoding="utf-8")
    assert store.git_sha(tmp_path) == "c" * 40


def test_git_sha_reads_a_linked_work_tree_like_the_t0_collector(tmp_path: Path) -> None:
    common = tmp_path / "main" / ".git"
    own = common / "worktrees" / "wt"
    (own / "refs").mkdir(parents=True)
    (common / "refs" / "heads").mkdir(parents=True)
    (own / "commondir").write_text("../..\n", encoding="utf-8")
    (own / "HEAD").write_text("ref: refs/heads/side\n", encoding="utf-8")
    tree = tmp_path / "wt"
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {own.as_posix()}\n", encoding="utf-8")
    assert store.git_sha(tree) is None  # the ref is nowhere yet: None, never an exception
    (common / "packed-refs").write_text(f"# pack-refs\n{'b' * 40} refs/heads/side\n", encoding="utf-8")
    assert store.git_sha(tree) == "b" * 40 == t0_run.git_sha(tree)
    (common / "refs" / "heads" / "side").write_text("c" * 40 + "\n", encoding="utf-8")
    assert store.git_sha(tree) == "c" * 40 == t0_run.git_sha(tree)
    (own / "HEAD").write_text("d" * 40 + "\n", encoding="utf-8")
    assert store.git_sha(tree) == "d" * 40 == t0_run.git_sha(tree)
    (tree / ".git").write_text("not a pointer\n", encoding="utf-8")
    assert store.git_sha(tree) is None
    (tree / ".git").write_bytes(b"gitdir: a\x00b\n")  # a path no file system takes: None, not an exception
    assert store.git_sha(tree) is None


def test_git_sha_is_none_when_the_checkout_cannot_be_read(tmp_path: Path) -> None:
    assert store.git_sha(tmp_path) is None  # no .git at all
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    assert store.git_sha(tmp_path) is None  # the ref is nowhere
    (git / "refs" / "heads" / "main").write_bytes(b"")  # a ref emptied by a crash
    assert store.git_sha(tmp_path) is None
    (git / "refs" / "heads" / "main").write_bytes(b"\xff\xfe\xff")  # not text
    assert store.git_sha(tmp_path) is None


def test_part_keeps_the_record_format_of_the_files_already_collected(tmp_path: Path) -> None:
    rec = store.Record(recv_ns=7, offset_ms=1.5, clock_suspect=False, exchange_ts_ms=6, payload={"k": "v"})
    path = store.write_part(tmp_path, "binance.premium_index", "1m", [rec], now_ns=T0_NS)
    assert path == tmp_path / "binance.premium_index" / "_parts" / "2025-12-01" / f"{T0_NS}-{os.getpid()}.jsonl.gz"
    assert path is not None
    lines = [json.loads(x) for x in gzip.decompress(path.read_bytes()).decode("utf-8").splitlines()]
    assert list(lines[0]) == ["header"]
    assert list(lines[0]["header"]) == [
        "format", "source", "collector_version", "git_sha", "created_ns", "pid", "part_id", "job",
    ]  # fmt: skip
    assert lines[0]["header"] == {
        "format": 2,
        "source": "binance.premium_index",
        "collector_version": "d0-0.2.0",
        "git_sha": store.checkout_sha(),
        "created_ns": T0_NS,
        "pid": os.getpid(),
        "part_id": f"{T0_NS}-{os.getpid()}",
        "job": "1m",
    }
    assert lines[1] == {
        "recv_ns": 7,
        "exchange_ts_ms": 6,
        "offset_ms": 1.5,
        "clock_suspect": False,
        "collector_version": "d0-0.2.0",
        "payload": {"k": "v"},
    }
    assert list(lines[1]) == ["recv_ns", "exchange_ts_ms", "offset_ms", "clock_suspect", "collector_version", "payload"]


def test_the_header_carries_the_commit_of_this_checkout() -> None:
    assert store.checkout_sha() == store.git_sha(store.repo_root())


# --- the commit of a copied install: <sys.prefix>/_build_sha.txt first, then .git ----------------------------

FILE_SHA, GIT_SHA = "1" * 40, "2" * 40


def an_env(tmp_path: Path, content: str | bytes | None) -> Path:
    env = tmp_path / "env"
    env.mkdir()
    if isinstance(content, bytes):
        (env / store.BUILD_SHA_FILE).write_bytes(content)
    elif content is not None:
        (env / store.BUILD_SHA_FILE).write_text(content, encoding="utf-8")
    return env


def a_checkout(tmp_path: Path, sha: str | None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    if sha is not None:
        (repo / ".git").mkdir()
        (repo / ".git" / "HEAD").write_text(sha + "\n", encoding="utf-8")
    return repo


def test_only_the_build_file_names_the_commit(tmp_path: Path) -> None:
    assert store.resolve_sha(an_env(tmp_path, FILE_SHA + "\n"), a_checkout(tmp_path, None)) == FILE_SHA


def test_only_the_checkout_names_the_commit(tmp_path: Path) -> None:
    assert store.resolve_sha(an_env(tmp_path, None), a_checkout(tmp_path, GIT_SHA)) == GIT_SHA


def test_the_build_file_wins_over_the_checkout(tmp_path: Path) -> None:
    assert store.resolve_sha(an_env(tmp_path, FILE_SHA), a_checkout(tmp_path, GIT_SHA)) == FILE_SHA


@pytest.mark.parametrize(
    "content",
    [
        "",
        "\n",
        "main\n",
        "1" * 39,
        "1" * 41,
        "g" * 40,
        FILE_SHA + " extra",
        b"\x00" * 41,  # a file zeroed by a crash
        b"\xff\xfe\xff",  # not text
        (FILE_SHA + "\n").encode("utf-16"),  # what `git rev-parse HEAD > file` writes in Windows PowerShell 5.1
        FILE_SHA + "\n" + GIT_SHA + "\n",  # two lines: the whole file must be the commit id
    ],
)
def test_a_malformed_build_file_falls_through_to_the_checkout(content: str | bytes, tmp_path: Path) -> None:
    env = an_env(tmp_path, content)
    assert store.build_sha(env) is None
    assert store.resolve_sha(env, a_checkout(tmp_path, GIT_SHA)) == GIT_SHA


@pytest.mark.parametrize(
    "content",
    [
        b"\xef\xbb\xbf" + FILE_SHA.encode("ascii"),  # a UTF-8 byte order mark (Set-Content -Encoding utf8 in 5.1)
        b"\xef\xbb\xbf" + FILE_SHA.encode("ascii") + b"\r\n",
        b"  " + FILE_SHA.upper().encode("ascii") + b" \r\n\r\n",
    ],
)
def test_a_byte_order_mark_and_white_space_around_the_commit_id_are_dropped(content: bytes, tmp_path: Path) -> None:
    env = an_env(tmp_path, content)
    assert store.build_sha(env) == FILE_SHA
    assert store.resolve_sha(env, a_checkout(tmp_path, GIT_SHA)) == FILE_SHA


def test_neither_names_a_commit(tmp_path: Path) -> None:
    assert store.resolve_sha(an_env(tmp_path, None), a_checkout(tmp_path, None)) is None
    assert store.resolve_sha(tmp_path / "no-env", tmp_path / "no-repo") is None


def test_a_commit_id_is_normalised_to_lower_case() -> None:
    assert store.as_sha("  " + "ABCDEF0123" * 4 + "\r\n") == "abcdef0123" * 4
    assert store.as_sha("abcdef0123" * 4) == "abcdef0123" * 4
    assert store.as_sha("") is None


def test_a_checkout_whose_ref_is_not_a_commit_id_names_none(tmp_path: Path) -> None:
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git / "refs" / "heads" / "main").write_bytes(b"\x00" * 41)  # what 2026-12-02's crash left behind
    assert store.git_sha(tmp_path) is None
    (git / "refs" / "heads" / "main").write_text("A" * 40 + "\n", encoding="utf-8")
    assert store.git_sha(tmp_path) == "a" * 40


def test_the_running_process_reads_the_build_file_of_its_own_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "prefix", str(an_env(tmp_path, FILE_SHA + "\n")))
    store.checkout_sha.cache_clear()
    try:
        assert store.checkout_sha() == FILE_SHA
        rec = store.Record(recv_ns=1, offset_ms=None, clock_suspect=True, exchange_ts_ms=None, payload={})
        path = store.write_part(tmp_path / "root", "src", "1m", [rec], now_ns=T0_NS)
        assert path is not None
        header = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8").splitlines()[0])["header"]
        assert header["git_sha"] == FILE_SHA
    finally:
        store.checkout_sha.cache_clear()  # the next reader gets this checkout's commit again
