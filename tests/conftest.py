from collections.abc import Iterator
from pathlib import Path

import pytest
import structlog

from quant_research.log import configure_logging

# DATA_ROOT / QR_SECRETS_DIR: a session that sets them (the root Claude session, the collector units) must not
# point a test at the real data or keys
_CONFIG_ENV_VARS = ("APP_ENV", "LOG_LEVEL", "GREETING_NAME", "DATA_ROOT", "QR_SECRETS_DIR")


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run every test in an empty cwd (no local .env) with config env vars cleared and logs on stderr. A tool's
    `main` run in-process must not lower the priority of the test worker (POSIX nice cannot be raised back)."""
    monkeypatch.chdir(tmp_path)
    for var in _CONFIG_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("quant_research.adapters.jobhost.lower_priority", lambda: False)
    configure_logging("DEBUG", json=True, cache=False)
    yield
    structlog.reset_defaults()


# shared panels / temporary databases of the search tests, also used by tests/validator (v2.2 B8)
pytest_plugins = ["search_fixtures"]
