"""The prepared production files (``deploy/``), pinned without a server or systemd running.

Nothing here installs, enables or starts anything and nothing calls a provider. The unit files are
parsed and checked directive by directive; their commands are parsed by the real shadow CLI parser
(so a renamed flag fails here, not at 05:00); the timers are compared with the M9B workflow's cron
moments; ``systemd-analyze verify`` is run on temporary copies when it is available; the
environment templates are checked to hold names only; and the scripts are checked for the safety
properties the runbook relies on.
"""

import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from daily_digest.config import Settings
from daily_digest.shadow.__main__ import _build_parser
from daily_digest.shadow.postgres import ADVISORY_LOCK_KEY

REPO = Path(__file__).resolve().parent.parent
DEPLOY = REPO / "deploy"
UNITS = DEPLOY / "systemd"
SCRIPTS = DEPLOY / "scripts"
ROOT = "/home/pj/dailydigest"
SERVICES = ["daily", "weekly", "backup"]


def parse_unit(name: str) -> dict[str, dict[str, list[str]]]:
    """A unit file as ``{section: {key: [values]}}`` (a key may repeat)."""
    sections: dict[str, dict[str, list[str]]] = {}
    current = ""
    for raw in (UNITS / name).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            sections.setdefault(current, {})
            continue
        key, _, value = line.partition("=")
        sections[current].setdefault(key, []).append(value)
    return sections


def one(unit: dict[str, dict[str, list[str]]], section: str, key: str) -> str:
    values = unit[section][key]
    assert len(values) == 1, f"{key} is set {len(values)} times"
    return values[0]


def seconds(value: str) -> int:
    total = 0
    for amount, unit in re.findall(r"(\d+)\s*(h|min|s)", value):
        total += int(amount) * {"h": 3600, "min": 60, "s": 1}[unit]
    return total


# ---------------------------------------------------------------------------
# The services
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", SERVICES)
def test_a_service_is_a_batch_job_that_is_never_restarted_or_retried(kind: str) -> None:
    unit = parse_unit(f"dailydigest-{kind}.service")
    service = unit["Service"]

    assert one(unit, "Service", "Type") == "oneshot"
    assert one(unit, "Service", "Restart") == "no"
    forbidden = {"RestartSec", "RestartSteps", "StartLimitBurst", "StartLimitIntervalSec"}
    assert not forbidden & set(service) and not forbidden & set(unit.get("Unit", {}))
    assert "OnFailure" not in unit.get("Unit", {}) and "OnSuccess" not in unit.get("Unit", {})
    assert "Install" not in unit  # a service is started by its timer or by hand, never enabled


@pytest.mark.parametrize("kind", SERVICES)
def test_a_service_runs_as_pj_from_the_production_checkout_without_a_shell(kind: str) -> None:
    unit = parse_unit(f"dailydigest-{kind}.service")

    assert one(unit, "Service", "User") == "pj" and one(unit, "Service", "Group") == "pj"
    assert one(unit, "Service", "WorkingDirectory") == f"{ROOT}/app"
    command = shlex.split(one(unit, "Service", "ExecStart"))
    assert command[0].startswith(f"{ROOT}/app/")  # an absolute path into the production checkout
    assert "bash" not in command[0] and "source" not in command and "-c" not in command[1:2]
    if kind != "backup":
        assert command[0] == f"{ROOT}/app/.venv/bin/python"  # not `python`, not an activate step


@pytest.mark.parametrize("kind", SERVICES)
def test_secrets_come_only_from_an_environment_file_never_the_unit(kind: str) -> None:
    unit = parse_unit(f"dailydigest-{kind}.service")
    env_file = one(unit, "Service", "EnvironmentFile")

    assert env_file.startswith(f"{ROOT}/env/") and not env_file.startswith("-")  # missing = error
    assert [e for e in unit["Service"].get("Environment", []) if not e.startswith("PYTHON")] == []
    text = (UNITS / f"dailydigest-{kind}.service").read_text(encoding="utf-8")
    assert not re.search(r"(sk-|postgres(ql)?://[^\s]*:[^\s@]*@|api[_-]?key\s*=\s*\S)", text, re.I)


@pytest.mark.parametrize("kind", ["daily", "weekly"])
def test_the_command_is_valid_for_the_real_cli_and_selects_postgres(kind: str) -> None:
    unit = parse_unit(f"dailydigest-{kind}.service")
    command = shlex.split(one(unit, "Service", "ExecStart"))
    assert command[1:3] == ["-m", "daily_digest.shadow"]

    args = _build_parser().parse_args(command[3:])

    assert args.command == kind and args.runtime == "postgres"
    assert str(args.state_dir) == f"{ROOT}/artifacts"
    assert not args.local_only and getattr(args, "date", None) is None
    assert getattr(args, "week_ending", None) is None  # the defaults: today, the last closed week
    assert str(args.state_dir) in one(unit, "Service", "ReadWritePaths")


def test_a_full_daily_is_never_killed_by_its_timeout() -> None:
    for kind in ("daily", "weekly"):
        unit = parse_unit(f"dailydigest-{kind}.service")
        # the previous all-domain Daily took about an hour; the shadow workflow allows 240 minutes
        assert seconds(one(unit, "Service", "TimeoutStartSec")) >= 4 * 3600
    backup = parse_unit("dailydigest-backup.service")
    assert seconds(one(backup, "Service", "TimeoutStartSec")) >= 3600


@pytest.mark.parametrize("kind", SERVICES)
def test_output_goes_to_journald_and_the_unit_is_sandboxed(kind: str) -> None:
    service = parse_unit(f"dailydigest-{kind}.service")["Service"]

    assert service["StandardOutput"] == ["journal"] and service["StandardError"] == ["journal"]
    assert service["SyslogIdentifier"] == [f"dailydigest-{kind}"]
    assert service["NoNewPrivileges"] == ["true"] and service["PrivateTmp"] == ["true"]
    assert service["ProtectSystem"] == ["strict"] and service["ProtectHome"] == ["read-only"]
    assert service["UMask"] == ["0077"]
    writable = service["ReadWritePaths"]
    assert len(writable) == 1 and writable[0].startswith(f"{ROOT}/")


# ---------------------------------------------------------------------------
# The timers
# ---------------------------------------------------------------------------


def workflow_crons() -> dict[str, tuple[int, int, str]]:
    loaded = yaml.safe_load((REPO / ".github/workflows/shadow.yml").read_text(encoding="utf-8"))
    crons = [item["cron"] for item in loaded[True]["schedule"]]
    result = {}
    for cron in crons:
        minute, hour, _, _, weekday = cron.split()
        result["weekly" if weekday != "*" else "daily"] = (int(hour), int(minute), weekday)
    return result


def test_the_timers_fire_when_the_m9b_workflow_does_in_asia_dubai() -> None:
    crons = workflow_crons()
    dubai = timedelta(hours=4)  # Asia/Dubai is UTC+4 all year, no DST

    for kind, (hour, minute, weekday) in crons.items():
        local = timedelta(hours=hour, minutes=minute) + dubai
        total_minutes = int(local.total_seconds() // 60)
        expected = f"{total_minutes // 60:02d}:{total_minutes % 60:02d}:00"
        calendar = one(parse_unit(f"dailydigest-{kind}.timer"), "Timer", "OnCalendar")
        # the zone is written into the calendar: the host's UTC timezone does not matter
        assert calendar.endswith(f"{expected} Asia/Dubai"), (kind, calendar)
        assert calendar.startswith("Sun ") == (weekday == "0")


@pytest.mark.parametrize("kind", SERVICES)
def test_a_timer_starts_its_service_catches_up_once_and_adds_no_random_delay(kind: str) -> None:
    unit = parse_unit(f"dailydigest-{kind}.timer")
    timer = unit["Timer"]

    assert one(unit, "Timer", "Unit") == f"dailydigest-{kind}.service"
    assert timer["Persistent"] == ["true"]
    assert timer["RandomizedDelaySec"] == ["0"]
    assert unit["Install"]["WantedBy"] == ["timers.target"]
    assert "OnBootSec" not in timer and "OnStartupSec" not in timer  # no run just for rebooting


def test_the_backup_runs_before_the_daily_and_outside_its_hours() -> None:
    backup = one(parse_unit("dailydigest-backup.timer"), "Timer", "OnCalendar")
    daily = one(parse_unit("dailydigest-daily.timer"), "Timer", "OnCalendar")

    assert backup == "*-*-* 02:00:00 Asia/Dubai" and daily == "*-*-* 05:00:00 Asia/Dubai"


def test_nothing_in_the_repository_installs_or_enables_a_unit() -> None:
    offenders = []
    for path in [*DEPLOY.rglob("*"), *(REPO / "tests").glob("*.py")]:
        if not path.is_file() or path.name == "test_deploy_files.py":
            continue
        code = [
            line
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()
            if not line.lstrip().startswith("#")
        ]
        if any(
            re.search(r"systemctl\s+(enable|start|daemon-reload)|/etc/systemd/system", c)
            for c in code
        ):
            offenders.append(path.name)
    assert offenders == []


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd-analyze not available")
def test_systemd_accepts_the_units(tmp_path: Path) -> None:
    """``systemd-analyze verify`` on COPIES whose production paths point at a temporary tree.
    Nothing is installed, enabled or started, and no unit manager is contacted."""
    tree = tmp_path / "dailydigest"
    for directory in ("app/.venv/bin", "app/deploy/scripts", "env", "artifacts", "backups"):
        (tree / directory).mkdir(parents=True, exist_ok=True)
    (tree / "app/.venv/bin/python").symlink_to(sys.executable)
    shutil.copy(SCRIPTS / "backup.sh", tree / "app/deploy/scripts/backup.sh")
    for name in ("dailydigest.env", "backup.env"):
        (tree / "env" / name).touch()
    copies = tmp_path / "units"
    copies.mkdir()
    for unit in UNITS.iterdir():
        text = unit.read_text(encoding="utf-8").replace(ROOT, str(tree))
        (copies / unit.name).write_text(text, encoding="utf-8")

    result = subprocess.run(
        ["systemd-analyze", "verify", *sorted(str(p) for p in copies.iterdir())],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr.strip() == ""


# ---------------------------------------------------------------------------
# The environment templates
# ---------------------------------------------------------------------------

SECRET_NAMES = {"BRAVE_SEARCH_API_KEY", "OPENAI_API_KEY", "EXA_API_KEY", "ANTHROPIC_API_KEY"}


def parse_env(name: str) -> dict[str, str]:
    values = {}
    for line in (DEPLOY / "env" / name).read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            key, _, value = line.partition("=")
            values[key] = value
    return values


@pytest.mark.parametrize("name", ["dailydigest.env.example", "backup.env.example"])
def test_an_environment_template_holds_names_only_and_no_password(name: str) -> None:
    values = parse_env(name)

    assert {key: value for key, value in values.items() if key in SECRET_NAMES} == {
        key: "" for key in values.keys() & SECRET_NAMES
    }
    for key, value in values.items():
        assert not re.search(r"://[^/@]*:[^/@]*@", value), key  # no password inside a DSN
        assert "password=" not in value.lower()
        assert not value.startswith(("export ", '"', "'")) and "$" not in value  # systemd syntax


def test_the_runtime_template_names_exactly_what_the_services_need() -> None:
    values = parse_env("dailydigest.env.example")
    settings_fields = {name.upper() for name in Settings.model_fields}

    assert set(values) == {
        "APP_ENV",
        "BRAVE_SEARCH_API_KEY",
        "OPENAI_API_KEY",
        "DAILYDIGEST_RUNTIME_DATABASE_URL",
        "PGPASSFILE",
    }
    assert {"APP_ENV", "BRAVE_SEARCH_API_KEY", "OPENAI_API_KEY"} <= settings_fields
    assert values["APP_ENV"] == "production"
    dsn = values["DAILYDIGEST_RUNTIME_DATABASE_URL"]
    assert "dailydigest_prod_app@127.0.0.1" in dsn and "/dailydigest_prod" in dsn
    assert values["PGPASSFILE"] == f"{ROOT}/env/runtime.pgpass"
    # the migration role's DSN and the tests' DSN never reach a service
    assert "DAILYDIGEST_DATABASE_URL" not in values
    assert "DAILYDIGEST_TEST_DATABASE_URL" not in values


def test_the_backup_template_uses_the_read_only_login_and_its_own_passfile() -> None:
    values = parse_env("backup.env.example")

    assert "dailydigest_prod_backup@127.0.0.1" in values["DAILYDIGEST_BACKUP_DATABASE_URL"]
    assert values["DAILYDIGEST_BACKUP_EXPECT_DATABASE"] == "dailydigest_prod"
    assert values["PGPASSFILE"] == f"{ROOT}/env/backup.pgpass"
    assert values["DAILYDIGEST_BACKUP_DIR"] == f"{ROOT}/backups"
    assert values["DAILYDIGEST_ARTIFACT_DIR"] == f"{ROOT}/artifacts"


def test_no_credential_is_committed_under_deploy() -> None:
    pattern = re.compile(
        r"(sk-[A-Za-z0-9]{16,}|BSA[A-Za-z0-9_-]{20,}|postgres(ql)?://[^/\s]*:[^@\s]+@)"
    )
    for path in DEPLOY.rglob("*"):
        if path.is_file():
            assert not pattern.search(path.read_text(encoding="utf-8")), path


# ---------------------------------------------------------------------------
# The scripts and the SQL
# ---------------------------------------------------------------------------

ALL_SCRIPTS = [*sorted(SCRIPTS.glob("*.sh")), DEPLOY / "ci/setup_test_database.sh"]


@pytest.mark.parametrize("script", ALL_SCRIPTS, ids=lambda p: p.name)
def test_a_script_is_executable_strict_and_syntactically_valid(script: Path) -> None:
    text = script.read_text(encoding="utf-8")

    assert os.access(script, os.X_OK) and text.startswith("#!/usr/bin/env bash\n")
    assert (
        re.search(r"^set -(e)?u(o pipefail|eo pipefail)", text, re.M) or "set -euo pipefail" in text
    )
    assert "\r" not in text
    assert subprocess.run(["bash", "-n", str(script)], check=False).returncode == 0


@pytest.mark.parametrize("script", sorted(SCRIPTS.glob("*.sh")), ids=lambda p: p.name)
def test_the_operational_scripts_never_destroy_and_never_name_production(script: Path) -> None:
    code = "\n".join(
        line
        for line in script.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )

    destructive = (
        r"(\bDROP\s|\bTRUNCATE\s+(TABLE|\w+\.)|\bDELETE\s+FROM|--clean|\bdropdb\b|\bcreatedb\b)"
    )
    assert not re.search(destructive, code) and "rm -rf" not in code
    assert "dailydigest_prod" not in code  # the database is always an explicit input
    assert 'echo "$dsn"' not in code and "printf '%s' \"$dsn\"" not in code
    assert not re.search(r"(echo|printf)[^\n]*\$\{?(dsn|DAILYDIGEST_[A-Z_]*URL|PGPASSWORD)\b", code)


def test_the_backup_and_restore_scripts_refuse_a_password_in_the_dsn() -> None:
    for name in ("backup.sh", "restore.sh"):
        text = (SCRIPTS / name).read_text(encoding="utf-8")
        assert "*://*:*@* | *password=*" in text and "use a passfile" in text


def test_the_health_check_uses_the_runtime_advisory_lock_key() -> None:
    text = (SCRIPTS / "health.sh").read_text(encoding="utf-8")
    docs = (REPO / "docs/operations/vps_production.md").read_text(encoding="utf-8")
    classid, objid = ADVISORY_LOCK_KEY >> 32, ADVISORY_LOCK_KEY & 0xFFFFFFFF

    assert f"classid = {classid} AND objid = {objid}" in text
    assert f"l.classid = {classid} AND l.objid = {objid}" in docs
    assert f"classid = {classid} AND objid = {objid}" in (
        REPO / "docs/operations/cutover.md"
    ).read_text(encoding="utf-8")


def test_the_production_sql_grants_no_power_and_sets_no_password() -> None:
    text = (DEPLOY / "sql/create_production_database.sql").read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))

    assert re.search(r"(?<!NO)(SUPERUSER|CREATEDB|CREATEROLE|REPLICATION|BYPASSRLS)", code) is None
    assert code.count("NOSUPERUSER") == 4 and code.count("NOREPLICATION") == 4
    assert "PASSWORD" not in code and "DROP " not in code and "ALTER " not in code
    assert 'REVOKE ALL ON DATABASE :"database" FROM PUBLIC' in code
    assert "IN ROLE pg_read_all_data" in code and 'IN ROLE :"privilege_role"' in code
    assert 'OWNER :"migrate_role"' in code
    assert "dailydigest_prod" in code  # the defaults are the plan, and overridable
