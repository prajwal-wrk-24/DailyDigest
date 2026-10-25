"""The CI workflow's PostgreSQL job, pinned (docs/operations/vps_production.md, "CI").

Static checks of ``.github/workflows/ci.yml``: the job that runs the real PostgreSQL suite must
stay on PostgreSQL 16 and Python 3.12, build its database with the project's own migration runner
before any test, use the test DSN only, need no secret and no provider key, and keep the 100%
coverage threshold. GitHub itself cannot be run here, so these are the guard against the job
drifting; the recipe was run against a throwaway PostgreSQL 16 by hand and in
``tests/test_deploy_postgres.py``.
"""

import configparser
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    loaded["on"] = loaded.pop(True)  # YAML reads the key `on` as the boolean True
    return dict(loaded)


@pytest.fixture(scope="module")
def postgres(workflow: dict[str, Any]) -> dict[str, Any]:
    return dict(workflow["jobs"]["postgres"])


def step_index(job: dict[str, Any], needle: str) -> int:
    for index, step in enumerate(job["steps"]):
        if needle in step.get("run", "") or needle in step.get("name", ""):
            return index
    raise AssertionError(f"no step mentions {needle!r}")


def test_there_are_two_jobs_with_separate_responsibilities(workflow: dict[str, Any]) -> None:
    jobs = workflow["jobs"]

    assert set(jobs) == {"checks", "postgres"}
    commands = "\n".join(step.get("run", "") for step in jobs["checks"]["steps"])
    for command in ("ruff check", "ruff format --check", "mypy", "pytest"):
        assert command in commands
    assert "postgres" not in commands and "DAILYDIGEST_TEST_DATABASE_URL" not in str(jobs["checks"])


def test_the_required_check_name_is_stable(
    postgres: dict[str, Any], workflow: dict[str, Any]
) -> None:
    # Branch protection names this check; renaming it silently un-requires it.
    assert postgres["name"] == "PostgreSQL 16 tests"
    assert workflow["jobs"]["checks"]["name"] == "Lint, types and tests"
    docs = (REPO / "docs/operations/vps_production.md").read_text(encoding="utf-8")
    assert "`PostgreSQL 16 tests`" in docs and "`Lint, types and tests`" in docs


def test_it_runs_on_pull_requests_and_main_only_with_no_schedule(workflow: dict[str, Any]) -> None:
    triggers = workflow["on"]

    assert set(triggers) == {"pull_request", "push"}
    assert triggers["push"] == {"branches": ["main"]}


def test_both_jobs_run_on_the_production_ubuntu_release(workflow: dict[str, Any]) -> None:
    # The VPS is Ubuntu 24.04; ubuntu-latest moved to a release with no postgresql-16 package.
    assert {job["runs-on"] for job in workflow["jobs"].values()} == {"ubuntu-24.04"}


def test_the_database_is_a_disposable_postgresql_16_service_on_loopback(
    postgres: dict[str, Any],
) -> None:
    service = postgres["services"]["postgres"]

    assert service["image"] == "postgres:16"
    assert all(str(port).startswith("127.0.0.1:") for port in service["ports"])
    password = str(service["env"]["POSTGRES_PASSWORD"])
    assert "${{ github.run_id }}" in password and "secrets." not in password


def test_it_uses_the_projects_python_and_postgres_16_tools(postgres: dict[str, Any]) -> None:
    setups = [
        s for s in postgres["steps"] if str(s.get("uses", "")).startswith("actions/setup-python")
    ]
    assert [s["with"]["python-version"] for s in setups] == ["3.12"]
    assert "postgresql-client-16" in str(postgres["steps"])
    assert "postgresql-16" in str(postgres["steps"])
    assert "create_main_cluster = false" in str(postgres["steps"])  # the service owns port 5432
    assert postgres["env"]["DAILYDIGEST_REQUIRE_PG_TOOLS"] == "1"  # a missing tool never skips


def test_the_order_is_database_then_migrations_then_tests(postgres: dict[str, Any]) -> None:
    setup = step_index(postgres, "setup_test_database.sh")
    migrate = step_index(postgres, "python -m daily_digest.db migrate")
    tests = step_index(postgres, "pytest -m postgres")

    assert setup < migrate < tests
    migration = postgres["steps"][migrate]["run"]
    assert 'python -m daily_digest.db status --dsn "$DAILYDIGEST_TEST_DATABASE_URL"' in migration
    assert 'grep -qx "up to date"' in migration  # a failed migration or status fails the job


def test_it_runs_the_real_suite_with_the_postgres_coverage_configuration(
    postgres: dict[str, Any],
) -> None:
    command = postgres["steps"][step_index(postgres, "pytest -m postgres")]["run"]

    assert "pytest -m postgres --cov-config=tests/postgres.coveragerc" in command
    assert (
        "--cov-fail-under" not in command and "-k " not in command and "--deselect" not in command
    )
    assert "unittest.mock" not in WORKFLOW.read_text(encoding="utf-8")


def test_the_coverage_thresholds_are_still_100_percent_for_the_sql_modules() -> None:
    config = configparser.ConfigParser()
    config.read(REPO / "tests/postgres.coveragerc")

    assert config["report"]["fail_under"] == "100"
    included = config["report"]["include"]
    assert "shadow/postgres.py" in included and "shadow/import_postgres.py" in included


def test_only_the_test_database_is_named_and_no_password_is_in_the_string(
    postgres: dict[str, Any],
) -> None:
    dsn = urlparse(postgres["env"]["DAILYDIGEST_TEST_DATABASE_URL"])

    assert dsn.path == "/dailydigest_test"
    assert dsn.username == "dailydigest_migrate" and dsn.password is None
    assert dsn.hostname == "127.0.0.1"
    names = [name for name in postgres["env"] if name.startswith("DAILYDIGEST_")]
    assert sorted(names) == ["DAILYDIGEST_REQUIRE_PG_TOOLS", "DAILYDIGEST_TEST_DATABASE_URL"]


def test_it_needs_no_secret_no_provider_key_and_only_read_permission(
    workflow: dict[str, Any],
) -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "secrets." not in text
    for name in ("BRAVE", "OPENAI", "ANTHROPIC", "EXA_", "GITHUB_TOKEN"):
        assert name not in text
    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in workflow["jobs"]["postgres"]
    assert "contents: write" not in text and "id-token" not in text


def test_the_setup_script_is_the_one_the_job_runs_and_refuses_unsafe_use() -> None:
    script = REPO / "deploy/ci/setup_test_database.sh"
    text = script.read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))

    assert os.access(script, os.X_OK)
    assert "DAILYDIGEST_CI_PGPASS_FILE" in text and "refusing to overwrite" in text
    assert "IF NOT EXISTS" not in code and "DROP " not in code and "ALTER ROLE" not in code
    assert "dailydigest_test" in text
    # no password literal: both are generated at run time
    assert re.search(r"PASSWORD\s+'", code) is None
