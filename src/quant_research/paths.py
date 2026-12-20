"""Default locations of the data root and the secrets folder (outside every repository).

`DATA_ROOT` names the data root on any platform. Without it the default follows the platform: `C:/dev/qr-data`
on Windows (the layout before 2026-12-20), `~/dev/qr-data` elsewhere. The secrets folder is `QR_SECRETS_DIR`, or
`secrets` beside the data root (`C:/dev/secrets`, `~/dev/secrets`).

Only the process environment counts here: a DATA_ROOT in a `.env` file moves `Settings.data_root` (and its
`backup_root`), not the D0 root or the key files, which are fixed at import. Set DATA_ROOT in the environment."""

import os
import sys
from collections.abc import Mapping
from pathlib import Path


def default_data_root(
    env: Mapping[str, str] | None = None, platform: str | None = None, home: Path | None = None
) -> Path:
    env = os.environ if env is None else env
    named = env.get("DATA_ROOT", "")
    if named:
        return Path(named)
    if (sys.platform if platform is None else platform) == "win32":
        return Path("C:/dev/qr-data")
    return (Path.home() if home is None else home) / "dev" / "qr-data"


def default_secrets_dir(
    env: Mapping[str, str] | None = None, platform: str | None = None, home: Path | None = None
) -> Path:
    env = os.environ if env is None else env
    named = env.get("QR_SECRETS_DIR", "")
    if named:
        return Path(named)
    return default_data_root(env, platform, home).parent / "secrets"
