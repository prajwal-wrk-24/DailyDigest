"""Shared fixtures."""

import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from daily_digest.db import connect, migrate
from daily_digest.db.connection import Connection
from daily_digest.ledger import STORY_LEDGER_FILENAME, StoryLedger
from tests.postgres_support import (
    APP_ROLE,
    TEST_DSN_ENV,
    app_dsn,
    assert_connected_to_test_database,
    assert_test_dsn,
    clear_runtime_data,
    reset_schema,
)

# Environment variables that would otherwise leak a developer's machine state
# into Settings assertions.
_SETTINGS_ENV_VARS = (
    "APP_ENV",
    "CONFIG_DIR",
    "BRAVE_SEARCH_API_KEY",
    "OPENAI_API_KEY",
    "EXA_API_KEY",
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


@pytest.fixture(autouse=True, scope="session")
def _runtime_artefacts_stay_out_of_the_repo(repo_root: Path) -> Iterator[None]:
    """Fail the session if any test wrote run or digest artefacts into the
    repository's own ``runs/`` or ``digests/`` (Milestone 8). Tests write to
    ``tmp_path``; those directories belong to deliberate manual runs."""

    def entries() -> set[Path]:
        return {
            path
            for name in ("runs", "digests")
            if (repo_root / name).exists()
            for path in (repo_root / name).rglob("*")
        }

    before = entries()
    yield
    added = sorted(str(p) for p in entries() - before)
    assert not added, f"tests wrote runtime artefacts into the repository: {added[:5]}"


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Remove settings-related variables from the environment for one test."""
    for name in _SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield


@pytest.fixture(autouse=True)
def _no_real_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a live HTTP call impossible in the normal test suite.

    Provider tests drive ``httpx.MockTransport``, which never reaches this
    code path. Anything that does reach it is a test accidentally calling a
    real API - which would be slow, flaky, and would spend real quota. Failing
    loudly here is how "CI makes no external API calls" stays true as the
    suite grows, rather than being a promise nobody checks.

    Tests marked ``integration`` opt out; they are deselected by default and
    never run in CI.
    """
    if request.node.get_closest_marker("integration"):
        return

    def _blocked(*args: object, **kwargs: object) -> None:
        raise RuntimeError(
            "a test attempted a real network request; use httpx.MockTransport instead"
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _blocked)


# ---------------------------------------------------------------------------
# PostgreSQL (tests marked ``postgres``; see tests/postgres_support.py for the rails)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def test_dsn() -> str:
    """The test database's DSN: absent means skip, anything unsafe is an error."""
    dsn = os.environ.get(TEST_DSN_ENV)
    if not dsn:
        pytest.skip(f"set {TEST_DSN_ENV} (to dailydigest_test) to run the PostgreSQL tests")
    assert_test_dsn(dsn)  # an unsafe database is an error, never a skip
    return dsn


@pytest.fixture(scope="module")
def owner(test_dsn: str) -> Iterator[Connection]:
    """The migration role, on a freshly migrated test schema (once per module)."""
    conn = connect(test_dsn, application_name="daily-digest-test")
    try:
        assert_connected_to_test_database(conn)
        reset_schema(conn)
        migrate(conn)
        yield conn
    finally:
        conn.close()


@pytest.fixture(scope="module")
def app(test_dsn: str, owner: Connection) -> Iterator[Connection]:
    """The runtime role, on the schema ``owner`` migrated."""
    conn = connect(app_dsn(test_dsn), application_name="daily-digest-test-app")
    try:
        assert_connected_to_test_database(conn)
        assert conn.execute("SELECT current_user").fetchone() == (APP_ROLE,)
        yield conn
    finally:
        conn.close()


@pytest.fixture
def clean_database(owner: Connection) -> Connection:
    """The migrated test database with no runtime data, for each test that writes some.

    Returns the migration-role connection, to inspect what a test left in the tables.
    """
    clear_runtime_data(owner)
    return owner
