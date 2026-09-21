"""Shared fixtures."""

from collections.abc import Iterator
from pathlib import Path

import pytest

# Environment variables that would otherwise leak a developer's machine state
# into Settings assertions.
_SETTINGS_ENV_VARS = (
    "APP_ENV",
    "CONFIG_DIR",
    "BRAVE_SEARCH_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
)


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Absolute path to the repository root."""
    return Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def config_dir(repo_root: Path) -> Path:
    """The real, version-controlled configuration directory."""
    return repo_root / "config"


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Remove settings-related variables from the environment for one test."""
    for name in _SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield
