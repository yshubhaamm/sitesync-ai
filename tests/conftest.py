"""
Test isolation for SiteSync.

Settings are read from SITESYNC_* environment variables and a local `.env`
file. Without isolation, a developer who has e.g. `$env:SITESYNC_STT_BACKEND =
"whisper"` in their shell (or a customised `.env`) would silently change what
the tests exercise - and could trigger a real model download. These autouse
fixtures give every test the library defaults, regardless of the machine.

Tests that need specific settings must pass them explicitly, e.g.
`Settings(stt_backend="whisper")` (constructor arguments always win), or use
the `use_settings` fixture below for code that calls `get_settings()`.
"""

import os

import pytest

from app import config
from app.config import Settings


@pytest.fixture(autouse=True)
def _hermetic_settings(monkeypatch):
    for key in list(os.environ):
        if key.upper().startswith("SITESYNC_"):
            monkeypatch.delenv(key, raising=False)
    # Ignore any local .env file, and drop the cached process-wide settings.
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setattr(config, "_settings_singleton", None)
    yield


@pytest.fixture
def use_settings(monkeypatch):
    """Install explicit Settings as the process-wide settings for one test."""
    def _apply(**overrides) -> Settings:
        settings = Settings(**overrides)
        monkeypatch.setattr(config, "_settings_singleton", settings)
        return settings
    return _apply


# --- shared helpers for the API / workflow tests ----------------------------------------------
from fastapi.testclient import TestClient          # noqa: E402

from app.main import create_app                    # noqa: E402


@pytest.fixture
def make_client(tmp_path):
    """Factory for a TestClient backed by a real SQLite file. Call it twice with the same
    `db_name` to simulate an application restart."""
    opened = []

    def _make(db_name: str = "sitesync-test.db", **settings) -> TestClient:
        app = create_app(Settings(db_path=str(tmp_path / db_name), _env_file=None, **settings))
        tc = TestClient(app)
        tc.__enter__()                              # runs the startup hook (database initialisation)
        opened.append(tc)
        return tc

    yield _make
    for tc in opened:
        tc.__exit__(None, None, None)


def chat(*lines: str) -> str:
    """Build a WhatsApp-export style chat from ('DD/MM/YY, H:MM am', 'Sender', 'text') tuples or raw lines."""
    out = []
    for line in lines:
        out.append(f"{line[0]} - {line[1]}: {line[2]}" if isinstance(line, tuple) else line)
    return "\n".join(out) + "\n"
