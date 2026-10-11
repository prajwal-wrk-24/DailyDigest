"""The production recipe, rehearsed on a throwaway cluster (docs/operations/vps_production.md).

``deploy/sql/create_production_database.sql`` makes the production roles and database, the
migration runner builds the schema, the importer fills it as the **dedicated runtime login**, and
the backup, restore and health scripts are run against it: successful runs, every refusal, no
secret in any output, and a restore into a different disposable database that is proved to hold
exactly the state it was taken from (``verify-import``, and the artefact tree byte for byte).

Everything happens on a cluster of its own (``tests/scratch_cluster.py``): a UNIX socket in a
private temporary directory, no TCP port, scram passwords in passfiles, deleted at the end. It never
touches the machine's PostgreSQL server, ``dailydigest_test`` or any real credential, makes no
network call and calls no provider.
"""

import secrets
import shutil
import subprocess
import sys
import tarfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
import pytest

from daily_digest.shadow.import_postgres import import_state, verify_import
from daily_digest.shadow.pipeline import load_registries
from daily_digest.shadow.postgres import PostgresRuntimeStore
from tests.factories_import import Source, commit_state, days_with_updates
from tests.scratch_cluster import Cluster, running_cluster, write_passfile

pytestmark = pytest.mark.postgres

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "deploy" / "scripts"
CREATE_SQL = REPO / "deploy" / "sql" / "create_production_database.sql"
PROD = "dailydigest_prod"
MIGRATE, APP, BACKUP = "dailydigest_prod_migrate", "dailydigest_prod_app", "dailydigest_prod_backup"


@dataclass
class Production:
    """The rehearsal's production-like database, with everything the scripts need."""

    cluster: Cluster
    work: Path
    passwords: dict[str, str]
    passfiles: dict[str, Path]
    source: Source
    artifacts: Path
    restored: int = 0
    _counter: list[int] = field(default_factory=lambda: [0])

    def dsn(self, role: str, database: str = PROD) -> str:
        return self.cluster.dsn(role, database)

    def environment(self, role: str, **extra: str) -> dict[str, str]:
        env = self.cluster.environment(self.passfiles[role])
        env.update(extra)
        return env

    def new_restore_target(self) -> str:
        """An empty, disposable database owned by the migration login, connectable by the runtime
        login: what the restore procedure asks the operator to create."""
        self._counter[0] += 1
        name = f"restore_check_{self._counter[0]}"
        self.cluster.psql("postgres", f"CREATE DATABASE {name} OWNER {MIGRATE} TEMPLATE template0")
        self.cluster.psql("postgres", f"REVOKE ALL ON DATABASE {name} FROM PUBLIC")
        self.cluster.psql("postgres", f"GRANT CONNECT ON DATABASE {name} TO {APP}")
        return name


def run(program: Path | str, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(program), *args], capture_output=True, text=True, check=False, env=env, cwd=REPO
    )


@pytest.fixture(scope="module")
def cluster(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Cluster]:
    with running_cluster(tmp_path_factory.mktemp("scratch-cluster")) as running:
        yield running


@pytest.fixture(scope="module")
def production(cluster: Cluster, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Production]:
    """The production recipe, run in order: roles and database, passwords and passfiles, the
    migration login migrates, the runtime login imports a Git checkout, the artefacts are copied."""
    work = tmp_path_factory.mktemp("production")
    created = cluster.run_sql_file(CREATE_SQL)
    assert created.returncode == 0, created.stderr
    passwords = {role: secrets.token_hex(16) for role in (MIGRATE, APP, BACKUP)}
    for role, password in passwords.items():
        cluster.set_password(role, password)
    passfiles = {
        role: write_passfile(work / f"{role}.pgpass", {role: password})
        for role, password in passwords.items()
    }
    migrated = run(
        sys.executable,
        "-m",
        "daily_digest.db",
        "migrate",
        "--dsn",
        cluster.dsn(MIGRATE, PROD),
        env=cluster.environment(passfiles[MIGRATE]),
    )
    assert migrated.returncode == 0, migrated.stderr

    with pytest.MonkeyPatch.context() as patch:
        registries = load_registries(REPO / "config")
        source = days_with_updates(work / "state", registries, patch)
        commit_state(source.root)
        patch.setenv("PGPASSFILE", str(passfiles[APP]))
        import_state(cluster.dsn(APP, PROD), source.root)
        artifacts = work / "artifacts"
        artifacts.mkdir()
        for tree in ("runs", "digests", "shadow_runs"):
            shutil.copytree(source.root / tree, artifacts / tree)
        yield Production(cluster, work, passwords, passfiles, source, artifacts)


def assert_no_secret(production: Production, *outputs: str) -> None:
    for password in production.passwords.values():
        for text in outputs:
            assert password not in text


def backup_environment(production: Production, backup_dir: Path, **extra: str) -> dict[str, str]:
    env = production.environment(
        BACKUP,
        DAILYDIGEST_BACKUP_DATABASE_URL=production.dsn(BACKUP),
        DAILYDIGEST_BACKUP_EXPECT_DATABASE=PROD,
        DAILYDIGEST_BACKUP_DIR=str(backup_dir),
        DAILYDIGEST_ARTIFACT_DIR=str(production.artifacts),
    )
    env.update(extra)
    return env


@pytest.fixture
def backup_dir(tmp_path: Path) -> Path:
    path = tmp_path / "backups"
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


# ---------------------------------------------------------------------------
# The production roles and database
# ---------------------------------------------------------------------------


class TestCreatingTheProductionDatabase:
    def test_the_roles_have_exactly_the_planned_attributes(self, production: Production) -> None:
        rows = production.cluster.psql(
            "postgres",
            "SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, "
            "rolbypassrls, rolconnlimit FROM pg_roles WHERE rolname LIKE 'dailydigest%' "
            "ORDER BY rolname",
        ).splitlines()

        assert rows == [
            "dailydigest_app|f|f|f|f|f|f|-1",  # the NOLOGIN privilege role
            "dailydigest_prod_app|t|f|f|f|f|f|10",
            "dailydigest_prod_backup|t|f|f|f|f|f|2",
            "dailydigest_prod_migrate|t|f|f|f|f|f|2",
        ]

    def test_the_memberships_give_the_runtime_login_the_runtime_grants_and_the_backup_login_reads(
        self, production: Production
    ) -> None:
        members = production.cluster.psql(
            "postgres",
            "SELECT r.rolname || '>' || g.rolname FROM pg_auth_members m "
            "JOIN pg_roles r ON r.oid = m.member JOIN pg_roles g ON g.oid = m.roleid "
            "WHERE r.rolname LIKE 'dailydigest%' ORDER BY 1",
        ).splitlines()

        assert members == [
            "dailydigest_prod_app>dailydigest_app",
            "dailydigest_prod_backup>pg_read_all_data",
        ]

    def test_the_database_is_owned_by_the_migration_login_and_closed_to_everyone_else(
        self, production: Production
    ) -> None:
        cluster = production.cluster
        owner = cluster.psql(
            "postgres", f"SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '{PROD}'"
        )
        assert owner == MIGRATE
        cluster.psql("postgres", "CREATE ROLE outsider LOGIN PASSWORD 'outsider-pw'")
        outsider = write_passfile(production.work / "outsider.pgpass", {"outsider": "outsider-pw"})

        for role, passfile in (("outsider", outsider),):
            with pytest.raises(AssertionError, match="permission denied for database"):
                cluster.psql(PROD, "SELECT 1", role=role, passfile=passfile)
        for role in (APP, BACKUP, MIGRATE):
            assert (
                cluster.psql(PROD, "SELECT 1", role=role, passfile=production.passfiles[role])
                == "1"
            )

    def test_the_runtime_login_has_the_runtime_privileges_and_no_more(
        self, production: Production
    ) -> None:
        cluster, passfile = production.cluster, production.passfiles[APP]

        def can(privilege: str, table: str = "runs") -> str:
            return cluster.psql(
                PROD,
                f"SELECT has_table_privilege('dailydigest.{table}', '{privilege}')",
                role=APP,
                passfile=passfile,
            )

        assert [can("SELECT"), can("INSERT"), can("UPDATE")] == ["t", "t", "t"]
        assert [can("DELETE"), can("TRUNCATE")] == ["f", "f"]
        assert can("UPDATE", "story_milestones") == "f"  # history is append-only
        assert (
            cluster.psql(
                PROD,
                "SELECT has_schema_privilege('dailydigest', 'CREATE')",
                role=APP,
                passfile=passfile,
            )
            == "f"
        )
        with pytest.raises(AssertionError, match="permission denied"):
            cluster.psql(PROD, "DELETE FROM dailydigest.runs", role=APP, passfile=passfile)

    def test_the_backup_login_reads_everything_and_writes_nothing(
        self, production: Production
    ) -> None:
        cluster, passfile = production.cluster, production.passfiles[BACKUP]

        assert (
            int(
                cluster.psql(
                    PROD, "SELECT count(*) FROM dailydigest.runs", role=BACKUP, passfile=passfile
                )
            )
            == 3
        )
        with pytest.raises(AssertionError, match="permission denied"):
            cluster.psql(
                PROD,
                "UPDATE dailydigest.runtime_state SET version = version",
                role=BACKUP,
                passfile=passfile,
            )

    def test_the_runtime_login_imported_the_state_and_it_verifies(
        self, production: Production, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PGPASSFILE", str(production.passfiles[APP]))

        problems = verify_import(production.dsn(APP), production.source.root)

        assert problems == []

    def test_a_second_run_of_the_script_fails_and_changes_nothing(
        self, production: Production
    ) -> None:
        before = production.cluster.psql("postgres", "SELECT count(*) FROM pg_roles")

        again = production.cluster.run_sql_file(CREATE_SQL)

        assert again.returncode != 0 and "already exists" in again.stderr
        assert production.cluster.psql("postgres", "SELECT count(*) FROM pg_roles") == before

    def test_the_names_can_be_overridden_and_an_existing_privilege_role_is_left_alone(
        self, production: Production
    ) -> None:
        cluster = production.cluster
        cluster.psql("postgres", "CREATE ROLE dev_privilege LOGIN PASSWORD 'unchanged'")

        done = cluster.run_sql_file(
            CREATE_SQL,
            "database=alt_prod",
            "migrate_role=alt_migrate",
            "runtime_role=alt_app",
            "backup_role=alt_backup",
            "privilege_role=dev_privilege",
        )

        assert done.returncode == 0 and done.stderr == "", done.stderr
        assert "next: set a password for each login with \\password" in done.stdout
        assert "created database alt_prod" in done.stdout
        assert "alt_app (DML only)" in done.stdout
        assert (
            cluster.psql(
                "postgres", "SELECT rolcanlogin FROM pg_roles WHERE rolname = 'dev_privilege'"
            )
            == "t"
        )
        assert (
            cluster.psql(
                "postgres",
                "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member "
                "JOIN pg_roles g ON g.oid = m.roleid WHERE r.rolname = 'alt_app' "
                "AND g.rolname = 'dev_privilege'",
            )
            == "1"
        )


# ---------------------------------------------------------------------------
# Backing up
# ---------------------------------------------------------------------------


class TestBackingUp:
    def test_it_writes_a_checked_pair_with_restrictive_permissions_and_prints_no_secret(
        self, production: Production, backup_dir: Path
    ) -> None:
        done = run(SCRIPTS / "backup.sh", env=backup_environment(production, backup_dir))

        assert done.returncode == 0, done.stderr
        assert_no_secret(production, done.stdout, done.stderr)
        (dump,) = (backup_dir / "db").glob("*.dump")
        (archive,) = (backup_dir / "artifacts").glob("*.tar.gz")
        stamp = dump.name.removeprefix(f"{PROD}-").removesuffix(".dump")
        assert archive.name == f"{PROD}-{stamp}.tar.gz"  # one timestamp pairs the two
        for path in (*backup_dir.rglob("*"),):
            mode = path.stat().st_mode & 0o777
            assert mode == (0o700 if path.is_dir() else 0o600), path
        for artefact in (dump, archive):
            assert (
                subprocess.run(
                    ["sha256sum", "--check", "--status", f"{artefact.name}.sha256"],
                    cwd=artefact.parent,
                    check=False,
                ).returncode
                == 0
            )
        meta = dict(
            line.split("=", 1)
            for line in (dump.parent / f"{dump.name}.meta").read_text().splitlines()
        )
        assert meta["database"] == PROD
        assert meta["runtime_state_version_ledger_version"] == "3/2"
        assert meta["migrations"] == "0001,0002"
        assert_no_secret(production, (dump.parent / f"{dump.name}.meta").read_text())
        with tarfile.open(archive) as bundle:
            names = bundle.getnames()
        assert any(name.endswith("record.json") for name in names)
        assert not any(".staging" in name for name in names)

    def test_a_database_only_backup_has_no_archive_and_says_so(
        self, production: Production, backup_dir: Path
    ) -> None:
        env = backup_environment(production, backup_dir)
        del env["DAILYDIGEST_ARTIFACT_DIR"]

        refused = run(SCRIPTS / "backup.sh", env=env)
        done = run(SCRIPTS / "backup.sh", "--database-only", env=env)

        assert refused.returncode == 2 and "DAILYDIGEST_ARTIFACT_DIR" in refused.stderr
        assert done.returncode == 0, done.stderr
        assert "no artefact archive" in done.stdout
        assert list((backup_dir / "artifacts").iterdir()) == []

    @pytest.mark.parametrize(
        "missing",
        [
            "DAILYDIGEST_BACKUP_DATABASE_URL",
            "DAILYDIGEST_BACKUP_EXPECT_DATABASE",
            "DAILYDIGEST_BACKUP_DIR",
        ],
    )
    def test_missing_configuration_is_refused_and_writes_nothing(
        self, production: Production, backup_dir: Path, missing: str
    ) -> None:
        env = backup_environment(production, backup_dir)
        del env[missing]

        done = run(SCRIPTS / "backup.sh", env=env)

        assert done.returncode == 2 and missing in done.stderr
        assert list(backup_dir.iterdir()) == []

    def test_a_password_in_the_dsn_is_refused_without_echoing_it(
        self, production: Production, backup_dir: Path
    ) -> None:
        secret = "do-not-print-me"
        for dsn in (
            f"postgresql://{BACKUP}:{secret}@127.0.0.1:5432/{PROD}",
            f"host=127.0.0.1 dbname={PROD} user={BACKUP} password={secret}",
        ):
            env = backup_environment(production, backup_dir, DAILYDIGEST_BACKUP_DATABASE_URL=dsn)
            done = run(SCRIPTS / "backup.sh", env=env)
            assert done.returncode == 2 and "passfile" in done.stderr
            assert secret not in done.stdout + done.stderr

    def test_the_wrong_database_is_refused(self, production: Production, backup_dir: Path) -> None:
        env = backup_environment(production, backup_dir, DAILYDIGEST_BACKUP_EXPECT_DATABASE="other")

        done = run(SCRIPTS / "backup.sh", env=env)

        assert done.returncode == 2 and f"connected to database '{PROD}'" in done.stderr
        assert list(backup_dir.iterdir()) == []

    def test_a_database_that_is_not_a_dailydigest_runtime_database_is_refused(
        self, production: Production, backup_dir: Path
    ) -> None:
        production.cluster.psql("postgres", "GRANT CONNECT ON DATABASE postgres TO " + BACKUP)
        env = backup_environment(
            production,
            backup_dir,
            DAILYDIGEST_BACKUP_DATABASE_URL=production.dsn(BACKUP, "postgres"),
            DAILYDIGEST_BACKUP_EXPECT_DATABASE="postgres",
        )

        done = run(SCRIPTS / "backup.sh", env=env)

        assert done.returncode == 2 and "has no dailydigest schema" in done.stderr

    @pytest.mark.parametrize("mode", [0o750, 0o755, 0o770])
    def test_a_backup_directory_others_can_reach_is_refused(
        self, production: Production, backup_dir: Path, mode: int
    ) -> None:
        backup_dir.chmod(mode)

        done = run(SCRIPTS / "backup.sh", env=backup_environment(production, backup_dir))

        assert done.returncode == 2 and "accessible to others" in done.stderr

    def test_a_relative_or_missing_backup_directory_is_refused(
        self, production: Production, tmp_path: Path
    ) -> None:
        relative = run(
            SCRIPTS / "backup.sh",
            env=backup_environment(production, tmp_path, DAILYDIGEST_BACKUP_DIR="backups"),
        )
        missing = run(
            SCRIPTS / "backup.sh",
            env=backup_environment(
                production, tmp_path, DAILYDIGEST_BACKUP_DIR=str(tmp_path / "no")
            ),
        )

        assert relative.returncode == 2 and "absolute" in relative.stderr
        assert missing.returncode == 2 and "does not exist" in missing.stderr

    def test_a_login_that_cannot_connect_fails_and_leaves_nothing_under_a_final_name(
        self, production: Production, backup_dir: Path
    ) -> None:
        env = backup_environment(production, backup_dir)
        env["PGPASSFILE"] = str(production.passfiles[MIGRATE])  # the wrong login's password

        done = run(SCRIPTS / "backup.sh", env=env)

        assert done.returncode != 0
        assert list(backup_dir.rglob("*.dump*")) == [] and list(backup_dir.rglob("*.tar.gz*")) == []

    def test_a_second_backup_is_a_new_pair_and_never_touches_the_first(
        self, production: Production, backup_dir: Path
    ) -> None:
        env = backup_environment(production, backup_dir)
        first = run(SCRIPTS / "backup.sh", env=env)
        earlier = {p: p.read_bytes() for p in backup_dir.rglob("*") if p.is_file()}
        time.sleep(1.1)  # the names carry the second

        second = run(SCRIPTS / "backup.sh", env=env)

        assert first.returncode == 0 and second.returncode == 0
        files = [p for p in backup_dir.rglob("*") if p.is_file()]
        assert len(files) == 2 * len(earlier)
        assert all(p.read_bytes() == data for p, data in earlier.items())
        assert not [p for p in files if p.name.endswith(".partial")]


# ---------------------------------------------------------------------------
# Restoring, only into a different, disposable database
# ---------------------------------------------------------------------------


@pytest.fixture
def backed_up(production: Production, backup_dir: Path) -> tuple[Path, Path]:
    done = run(SCRIPTS / "backup.sh", env=backup_environment(production, backup_dir))
    assert done.returncode == 0, done.stderr
    (dump,) = (backup_dir / "db").glob("*.dump")
    (archive,) = (backup_dir / "artifacts").glob("*.tar.gz")
    return dump, archive


def restore_environment(production: Production, target: str, **extra: str) -> dict[str, str]:
    env = production.environment(
        MIGRATE, DAILYDIGEST_RESTORE_DATABASE_URL=production.dsn(MIGRATE, target)
    )
    env.update(extra)
    return env


class TestRestoring:
    def test_a_restore_into_a_different_database_holds_exactly_the_backed_up_state(
        self,
        production: Production,
        backed_up: tuple[Path, Path],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        dump, archive = backed_up
        target = production.new_restore_target()

        done = run(
            SCRIPTS / "restore.sh",
            "--dump",
            str(dump),
            "--target-database",
            target,
            env=restore_environment(production, target),
        )

        assert done.returncode == 0, done.stderr
        assert_no_secret(production, done.stdout, done.stderr)
        assert "runtime version/ledger version 3/2, migrations 0001,0002" in done.stdout
        assert "runs                     3 rows" in done.stdout
        # the logical state: the database holds exactly what the Git checkout it came from held
        monkeypatch.setenv("PGPASSFILE", str(production.passfiles[APP]))
        assert verify_import(production.dsn(APP, target), production.source.root) == []
        status = run(
            sys.executable,
            "-m",
            "daily_digest.db",
            "status",
            "--dsn",
            production.dsn(APP, target),
            env=production.environment(APP),
        )
        assert status.stdout.strip().endswith("up to date")
        # the privileges came back with it
        assert (
            production.cluster.psql(
                target,
                "SELECT has_table_privilege('dailydigest.runs', 'DELETE')",
                role=APP,
                passfile=production.passfiles[APP],
            )
            == "f"
        )
        # and the artefact archive is the tree it was taken from
        extracted = tmp_path / "extracted"
        extracted.mkdir()
        with tarfile.open(archive) as bundle:
            bundle.extractall(extracted, filter="data")
        assert (
            subprocess.run(
                ["diff", "-r", str(production.artifacts), str(extracted)], check=False
            ).returncode
            == 0
        )

    def test_a_dump_cannot_be_restored_over_the_database_it_came_from(
        self, production: Production, backed_up: tuple[Path, Path]
    ) -> None:
        dump, _ = backed_up

        done = run(
            SCRIPTS / "restore.sh",
            "--dump",
            str(dump),
            "--target-database",
            PROD,
            env=restore_environment(production, PROD),
        )

        assert done.returncode == 2 and "the database the dump was taken from" in done.stderr

    def test_the_target_must_be_the_database_the_operator_named(
        self, production: Production, backed_up: tuple[Path, Path]
    ) -> None:
        dump, _ = backed_up
        target = production.new_restore_target()

        done = run(
            SCRIPTS / "restore.sh",
            "--dump",
            str(dump),
            "--target-database",
            "something_else",
            env=restore_environment(production, target),
        )

        assert done.returncode == 2 and f"reaches database '{target}'" in done.stderr

    def test_a_target_that_holds_anything_is_refused_and_nothing_is_overwritten(
        self, production: Production, backed_up: tuple[Path, Path]
    ) -> None:
        dump, _ = backed_up
        target = production.new_restore_target()
        arguments = ("--dump", str(dump), "--target-database", target)
        env = restore_environment(production, target)
        first = run(SCRIPTS / "restore.sh", *arguments, env=env)
        marker = production.cluster.psql(
            target,
            "SELECT count(*) FROM dailydigest.runs",
            role=MIGRATE,
            passfile=production.passfiles[MIGRATE],
        )

        second = run(SCRIPTS / "restore.sh", *arguments, env=env)

        assert first.returncode == 0 and second.returncode == 2
        assert "already has a dailydigest schema" in second.stderr
        assert (
            production.cluster.psql(
                target,
                "SELECT count(*) FROM dailydigest.runs",
                role=MIGRATE,
                passfile=production.passfiles[MIGRATE],
            )
            == marker
        )

    def test_a_damaged_or_unchecked_dump_is_refused(
        self, production: Production, backed_up: tuple[Path, Path]
    ) -> None:
        dump, _ = backed_up
        target = production.new_restore_target()
        arguments = ("--dump", str(dump), "--target-database", target)
        env = restore_environment(production, target)

        meta = dump.parent / f"{dump.name}.meta"
        meta_text = meta.read_text()
        meta.unlink()
        no_meta = run(SCRIPTS / "restore.sh", *arguments, env=env)
        meta.write_text(meta_text)

        checksum = dump.parent / f"{dump.name}.sha256"
        checksum_text = checksum.read_text()
        checksum.unlink()
        no_checksum = run(SCRIPTS / "restore.sh", *arguments, env=env)
        checksum.write_text(checksum_text)

        with dump.open("ab") as handle:
            handle.write(b"damage")
        damaged = run(SCRIPTS / "restore.sh", *arguments, env=env)

        assert no_meta.returncode == 2 and ".meta is missing" in no_meta.stderr
        assert no_checksum.returncode == 2 and ".sha256 is missing" in no_checksum.stderr
        assert damaged.returncode == 2 and "does not match its checksum" in damaged.stderr
        assert (
            production.cluster.psql(
                target,
                "SELECT to_regnamespace('dailydigest') IS NULL",
                role=MIGRATE,
                passfile=production.passfiles[MIGRATE],
            )
            == "t"
        )

    def test_missing_arguments_and_a_dsn_with_a_password_are_refused(
        self, production: Production, backed_up: tuple[Path, Path]
    ) -> None:
        dump, _ = backed_up
        target = production.new_restore_target()
        env = restore_environment(production, target)

        no_dump = run(SCRIPTS / "restore.sh", "--target-database", target, env=env)
        no_target = run(SCRIPTS / "restore.sh", "--dump", str(dump), env=env)
        no_dsn_env = {k: v for k, v in env.items() if k != "DAILYDIGEST_RESTORE_DATABASE_URL"}
        no_dsn = run(
            SCRIPTS / "restore.sh", "--dump", str(dump), "--target-database", target, env=no_dsn_env
        )
        with_password = run(
            SCRIPTS / "restore.sh",
            "--dump",
            str(dump),
            "--target-database",
            target,
            env=restore_environment(
                production,
                target,
                DAILYDIGEST_RESTORE_DATABASE_URL=f"postgresql://{MIGRATE}:hunter2-secret@127.0.0.1/{target}",
            ),
        )

        assert no_dump.returncode == 2 and "--dump" in no_dump.stderr
        assert no_target.returncode == 2 and "--target-database" in no_target.stderr
        assert no_dsn.returncode == 2 and "DAILYDIGEST_RESTORE_DATABASE_URL" in no_dsn.stderr
        assert with_password.returncode == 2 and "passfile" in with_password.stderr
        assert "hunter2-secret" not in with_password.stdout + with_password.stderr


# ---------------------------------------------------------------------------
# Health checks
# ---------------------------------------------------------------------------


def health_environment(production: Production, **extra: str) -> dict[str, str]:
    env = production.environment(
        APP,
        DAILYDIGEST_RUNTIME_DATABASE_URL=production.dsn(APP),
        DAILYDIGEST_ARTIFACT_DIR=str(production.artifacts),
        DAILYDIGEST_PYTHON=sys.executable,
        DAILYDIGEST_APP_DIR=str(REPO),
    )
    env.update(extra)
    return env


class TestHealthChecks:
    def test_a_healthy_idle_runtime_passes_every_check(self, production: Production) -> None:
        done = run(SCRIPTS / "health.sh", "--require-idle", env=health_environment(production))

        assert done.returncode == 0, done.stdout
        assert (
            done.stdout.count("PASS ") == 9
            and "FAIL" not in done.stdout
            and "WARN" not in done.stdout
        )
        assert done.stdout.rstrip().endswith("health: OK")
        assert_no_secret(production, done.stdout, done.stderr)

    def test_a_running_command_is_reported_as_busy_and_only_fails_when_idle_is_required(
        self, production: Production, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PGPASSFILE", str(production.passfiles[APP]))
        with PostgresRuntimeStore(production.dsn(APP), tmp_path / "artifacts") as holder:
            holder.verify()  # a Daily holds the runtime lock

            informational = run(SCRIPTS / "health.sh", env=health_environment(production))
            strict = run(
                SCRIPTS / "health.sh", "--require-idle", env=health_environment(production)
            )

        assert informational.returncode == 0
        assert "WARN the runtime is busy: backend" in informational.stdout
        assert strict.returncode == 1 and "FAIL the runtime is busy" in strict.stdout

    def test_a_session_stuck_idle_in_a_transaction_is_reported(
        self, production: Production, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PGPASSFILE", str(production.passfiles[APP]))
        with psycopg.connect(production.dsn(APP)) as stuck:
            stuck.execute("SELECT 1")  # opens a transaction and leaves it open

            done = run(SCRIPTS / "health.sh", env=health_environment(production))

        assert done.returncode == 0 and "WARN 1 session(s) idle in a transaction" in done.stdout

    def test_a_login_with_too_much_power_fails(self, production: Production) -> None:
        env = health_environment(
            production,
            DAILYDIGEST_RUNTIME_DATABASE_URL=production.dsn(MIGRATE),
            PGPASSFILE=str(production.passfiles[MIGRATE]),
        )

        done = run(SCRIPTS / "health.sh", env=env)

        assert done.returncode == 1
        assert "FAIL the runtime login has more power than the runtime needs" in done.stdout

    def test_an_unreachable_database_and_a_bad_artefact_directory_fail(
        self, production: Production, tmp_path: Path
    ) -> None:
        env = health_environment(
            production,
            DAILYDIGEST_RUNTIME_DATABASE_URL=production.dsn(APP, "no_such_database"),
            DAILYDIGEST_ARTIFACT_DIR=str(tmp_path / "missing"),
        )

        done = run(SCRIPTS / "health.sh", env=env)

        assert done.returncode == 1
        assert "FAIL the runtime login cannot connect" in done.stdout
        assert "FAIL the artefact directory is missing or not writable" in done.stdout

    def test_too_little_free_space_fails(self, production: Production) -> None:
        done = run(
            SCRIPTS / "health.sh",
            env=health_environment(production, DAILYDIGEST_MIN_FREE_MB="999999999"),
        )

        assert done.returncode == 1 and "FAIL less than 999999999 MB free" in done.stdout

    def test_missing_configuration_cannot_run_at_all(self, production: Production) -> None:
        for missing in ("DAILYDIGEST_RUNTIME_DATABASE_URL", "DAILYDIGEST_ARTIFACT_DIR"):
            env = health_environment(production)
            del env[missing]
            done = run(SCRIPTS / "health.sh", env=env)
            assert done.returncode == 2 and missing in done.stderr

    def test_it_makes_no_change_to_the_database(self, production: Production) -> None:
        def snapshot() -> str:
            return production.cluster.psql(
                PROD,
                "SELECT (SELECT count(*) FROM dailydigest.runs) || ',' || "
                "(SELECT version FROM dailydigest.runtime_state) || ',' || "
                "(SELECT count(*) FROM dailydigest.provider_calls)",
                role=MIGRATE,
                passfile=production.passfiles[MIGRATE],
            )

        before = snapshot()
        run(SCRIPTS / "health.sh", env=health_environment(production))
        assert snapshot() == before


def test_the_scratch_cluster_has_no_tcp_listener_and_never_sees_the_shared_test_database(
    production: Production, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DAILYDIGEST_TEST_DATABASE_URL", "postgresql://u@127.0.0.1/dailydigest_test")

    assert production.cluster.psql("postgres", "SHOW listen_addresses") == ""
    assert (production.cluster.socket_dir.stat().st_mode & 0o077) == 0
    environment = production.cluster.environment()
    assert not [key for key in environment if key.startswith(("DAILYDIGEST_", "PG"))]
    assert "dailydigest_test" not in production.dsn(APP)
