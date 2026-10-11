"""A throwaway PostgreSQL cluster for the deployment tests (docs/operations/vps_production.md).

The production recipe (``deploy/sql/create_production_database.sql``, the backup, restore and health
scripts) has to be exercised against a server where creating roles and databases is allowed, which
the shared ``dailydigest_test`` server never is. So these tests start their own cluster:

* ``initdb`` into a temporary directory, as the current OS user (no root, no superuser of the
  machine's real server);
* it listens on a UNIX socket in its own temporary directory and on **no TCP port at all**
  (``listen_addresses = ''``), so nothing can reach it from outside;
* password authentication (scram) for every login, as on the VPS; a login's password lives only in
  a passfile in the temporary directory;
* it is stopped and deleted when the test module ends.

It never touches the machine's PostgreSQL server, ``dailydigest_test`` or any real credential.
The tools are looked for in ``$DAILYDIGEST_PG_BIN``, ``/usr/lib/postgresql/16/bin`` and ``PATH``;
if they are missing the tests are skipped, unless ``DAILYDIGEST_REQUIRE_PG_TOOLS`` is set (CI sets
it), when that is a failure instead of a silent skip.
"""

import os
import random
import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

REQUIRE_TOOLS_ENV = "DAILYDIGEST_REQUIRE_PG_TOOLS"
SUPERUSER = "postgres"
SUPERUSER_PASSWORD = "scratch-superuser-password"
"""Disposable: the cluster exists for the length of a test module, on a private socket."""


def find_tool_dir() -> Path | None:
    """The directory holding PostgreSQL 16's ``initdb``, ``pg_ctl``, ``psql``, ``pg_dump``..."""
    candidates = [os.environ.get("DAILYDIGEST_PG_BIN", ""), "/usr/lib/postgresql/16/bin"]
    found = shutil.which("initdb")
    if found:
        candidates.append(str(Path(found).parent))
    for candidate in candidates:
        if candidate and (Path(candidate) / "initdb").is_file():
            version = subprocess.run(
                [str(Path(candidate) / "initdb"), "--version"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout
            if " 16." in version or version.strip().endswith(" 16"):
                return Path(candidate)
    return None


def require_tool_dir() -> Path:
    tools = find_tool_dir()
    if tools is None:
        message = "PostgreSQL 16 server and client tools (initdb, pg_ctl, psql, pg_dump) not found"
        if os.environ.get(REQUIRE_TOOLS_ENV):
            pytest.fail(message)
        pytest.skip(message)
    return tools


@dataclass
class Cluster:
    """A running scratch cluster."""

    tools: Path
    socket_dir: Path
    port: int
    directory: Path

    def dsn(self, role: str, database: str) -> str:
        """A DSN for ``role``: no password (libpq finds it in the passfile)."""
        return f"postgresql://{role}@/{database}?host={self.socket_dir}&port={self.port}"

    def environment(self, passfile: Path | None = None) -> dict[str, str]:
        """The environment a child process needs: the tools first on PATH, the passfile named."""
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("PG", "DAILYDIGEST_"))
        }
        env["PATH"] = f"{self.tools}{os.pathsep}{env.get('PATH', '')}"
        if passfile is not None:
            env["PGPASSFILE"] = str(passfile)
        return env

    def superuser_environment(self) -> dict[str, str]:
        env = self.environment()
        env.update(
            PGHOST=str(self.socket_dir),
            PGPORT=str(self.port),
            PGUSER=SUPERUSER,
            PGPASSWORD=SUPERUSER_PASSWORD,
        )
        return env

    def psql(
        self, database: str, sql: str, *, role: str | None = None, passfile: Path | None = None
    ) -> str:
        """Run SQL and return its tuples-only output (as the superuser unless ``role`` is given)."""
        if role is None:
            env, target = self.superuser_environment(), database
        else:
            env, target = self.environment(passfile), self.dsn(role, database)
        result = subprocess.run(
            [
                str(self.tools / "psql"),
                *("--no-psqlrc", "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1"),
                *("--dbname", target, "--command", sql),
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        if result.returncode != 0:
            raise AssertionError(f"psql failed: {result.stderr.strip()}")
        return result.stdout.strip()

    def run_sql_file(self, path: Path, *variables: str) -> subprocess.CompletedProcess[str]:
        """Run a psql script as the superuser, with ``name=value`` variables."""
        command = [str(self.tools / "psql"), "--no-psqlrc", "-X", "-v", "ON_ERROR_STOP=1"]
        for variable in variables:
            command += ["-v", variable]
        return subprocess.run(
            [*command, "--dbname", "postgres", "--file", str(path)],
            capture_output=True,
            text=True,
            check=False,
            env=self.superuser_environment(),
        )

    def set_password(self, role: str, password: str) -> None:
        self.psql("postgres", f"ALTER ROLE {role} PASSWORD '{password}'")


@contextmanager
def running_cluster(work: Path) -> Iterator[Cluster]:
    """Start a scratch cluster under ``work`` and stop it afterwards."""
    tools = require_tool_dir()
    data = work / "data"
    password_file = work / "superuser.pw"
    password_file.write_text(SUPERUSER_PASSWORD + "\n", encoding="utf-8")
    password_file.chmod(0o600)
    subprocess.run(
        [
            str(tools / "initdb"),
            *("-D", str(data), "-U", SUPERUSER, "-A", "scram-sha-256"),
            *("--pwfile", str(password_file), "--encoding=UTF8", "--locale=C.UTF-8"),
        ],
        capture_output=True,
        check=True,
    )
    # A UNIX socket path is limited to about 100 bytes, so it cannot live under a deep test path.
    socket_dir = Path(tempfile.mkdtemp(prefix="ddpg"))
    socket_dir.chmod(0o700)
    port = random.randint(40000, 59000)
    options = f"-c listen_addresses='' -c unix_socket_directories={socket_dir} -p {port}"
    subprocess.run(
        [
            str(tools / "pg_ctl"),
            *("-D", str(data), "-o", options),
            *("-l", str(work / "server.log"), "-w", "start"),
        ],
        capture_output=True,
        check=True,
    )
    try:
        yield Cluster(tools=tools, socket_dir=socket_dir, port=port, directory=work)
    finally:
        subprocess.run(
            [str(tools / "pg_ctl"), "-D", str(data), "-m", "immediate", "-w", "stop"],
            capture_output=True,
            check=False,
        )
        shutil.rmtree(socket_dir, ignore_errors=True)


def write_passfile(path: Path, entries: Mapping[str, str]) -> Path:
    """A libpq passfile (mode 0600) with a ``role -> password`` line for every login.

    The host, port and database fields are ``*``: libpq matches a custom UNIX-socket directory by
    its path, which the test cluster picks at random.
    """
    lines = [f"*:*:*:{role}:{password}\n" for role, password in entries.items()]
    path.write_text("".join(lines), encoding="utf-8")
    path.chmod(0o600)
    return path
