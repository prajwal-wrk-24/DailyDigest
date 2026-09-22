"""Shared fixtures."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from daily_digest.ledger import STORY_LEDGER_FILENAME, StoryLedger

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


@pytest.fixture(scope="session")
def canonical_ledger_path(repo_root: Path) -> Path:
    """The repository's canonical Story Ledger. Read-only in tests."""
    return repo_root / "state" / STORY_LEDGER_FILENAME


@pytest.fixture
def tmp_ledger(tmp_path: Path) -> StoryLedger:
    """An empty ledger in a temporary directory.

    Every ledger test writes here. The canonical ledger is version-controlled
    state and must never be written by a test.
    """
    return StoryLedger(tmp_path / STORY_LEDGER_FILENAME)


@pytest.fixture(autouse=True, scope="session")
def _canonical_ledger_untouched(repo_root: Path) -> Iterator[None]:
    """Fail the session if any test wrote to the canonical ledger."""
    path = repo_root / "state" / STORY_LEDGER_FILENAME
    before = path.read_bytes() if path.exists() else None
    yield
    after = path.read_bytes() if path.exists() else None
    assert after == before, f"a test modified the canonical ledger at {path}"


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Remove settings-related variables from the environment for one test."""
    for name in _SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield
