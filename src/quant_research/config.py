"""Configuration: parsed and validated once at startup (boundary validation)."""

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from quant_research.paths import default_data_root


def _default_backup_root(validated: dict[str, object]) -> Path:
    """`qr-backup` beside the data root actually chosen (env, .env file or default), so the two never part."""
    data_root = validated["data_root"]
    assert isinstance(data_root, Path)  # noqa: S101 - declared above backup_root, validated as a Path
    return data_root.parent / "qr-backup"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", frozen=True)

    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    greeting_name: str = Field(default="world", min_length=1)
    # Data lives outside the repository (design v2.1 §3.1); env DATA_ROOT, else the platform default (paths.py).
    data_root: Path = Field(default_factory=default_data_root)
    # ADR-008: temporary same-SSD backup until an external target is chosen (does not survive SSD failure).
    backup_root: Path = Field(default_factory=_default_backup_root)
    binance_top_n: int = Field(default=50, ge=1, le=300)
    # tradepath2a: the 5m metrics keep their own, smaller top. Their daily and hourly passes overlap, and at 100
    # symbols the overlap would run at about 1,700 calls / 5 min against the documented ~1,000 (the quote call
    # costs the same for any number of symbols). docs/measurements/2026-12-28-tradepath2a-endpoints.md
    binance_metrics_top_n: int = Field(default=50, ge=1, le=300)
    upbit_top_n: int = Field(default=20, ge=1, le=100)


def load_settings() -> Settings:
    return Settings()
