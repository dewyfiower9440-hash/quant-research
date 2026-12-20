from pathlib import Path

import pytest

from quant_research.config import Settings
from quant_research.paths import default_data_root, default_secrets_dir

HOME = Path("/home/someone")


def test_default_data_root_prefers_the_data_root_variable() -> None:
    assert default_data_root({"DATA_ROOT": "/srv/qr"}, "linux", HOME) == Path("/srv/qr")
    assert default_data_root({"DATA_ROOT": "D:/qr"}, "win32", HOME) == Path("D:/qr")


def test_default_data_root_without_the_variable_follows_the_platform() -> None:
    assert default_data_root({}, "win32", HOME) == Path("C:/dev/qr-data")
    assert default_data_root({}, "linux", HOME) == HOME / "dev" / "qr-data"


def test_default_data_root_ignores_an_empty_variable() -> None:
    assert default_data_root({"DATA_ROOT": ""}, "linux", HOME) == HOME / "dev" / "qr-data"


def test_default_secrets_dir_sits_beside_the_data_root() -> None:
    assert default_secrets_dir({}, "win32", HOME) == Path("C:/dev/secrets")
    assert default_secrets_dir({}, "linux", HOME) == HOME / "dev" / "secrets"
    assert default_secrets_dir({"DATA_ROOT": "/srv/qr"}, "linux", HOME) == Path("/srv/secrets")


def test_default_secrets_dir_prefers_its_own_variable() -> None:
    env = {"DATA_ROOT": "/srv/qr", "QR_SECRETS_DIR": "/etc/qr-secrets"}
    assert default_secrets_dir(env, "linux", HOME) == Path("/etc/qr-secrets")


def test_settings_data_root_follows_the_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "qr"))
    assert Settings().data_root == tmp_path / "qr"
    monkeypatch.delenv("DATA_ROOT")
    assert Settings().data_root == default_data_root()
    assert Settings().backup_root == default_data_root().parent / "qr-backup"


def test_settings_backup_root_follows_a_data_root_from_the_env_file(tmp_path: Path) -> None:
    """A DATA_ROOT in .env moves the data root (pydantic-settings) and the backup root with it."""
    Path(".env").write_bytes(f"DATA_ROOT={(tmp_path / 'qr').as_posix()}\n".encode())
    settings = Settings()
    assert (settings.data_root, settings.backup_root) == (tmp_path / "qr", tmp_path / "qr-backup")


def test_settings_keeps_a_backup_root_that_is_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "qr"))
    monkeypatch.setenv("BACKUP_ROOT", str(tmp_path / "elsewhere"))
    assert Settings().backup_root == tmp_path / "elsewhere"
