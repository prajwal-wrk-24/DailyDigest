"""Safety rails and builders for the tests that need real PostgreSQL.

Those tests are marked ``postgres``, are deselected by default, and need an explicit
``DAILYDIGEST_TEST_DATABASE_URL``. They are destructive: they drop and recreate the
``dailydigest`` schema. So the rules here are an allowlist, not a denylist:

* the only database they will touch is ``dailydigest_test``, by exact name;
* the name is checked on the DSN *and* on the live connection, so an environment
  variable (``PGDATABASE``) or a connection service cannot redirect them;
* nothing here creates or drops a database or a role, or needs a superuser.

Dropping the schema, or emptying its runtime tables, are the only resets, and both are
refused on any other database.
"""

from typing import Any

from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from daily_digest.db.connection import Connection
from daily_digest.db.runner import SCHEMA

TEST_DSN_ENV = "DAILYDIGEST_TEST_DATABASE_URL"
TEST_DATABASE = "dailydigest_test"
APP_ROLE = "dailydigest_app"


class UnsafeTestDatabase(Exception):  # noqa: N818 - a refusal, named for what it refuses
    """The PostgreSQL tests were pointed at a database they must not touch."""


def assert_test_dsn(dsn: str) -> dict[str, Any]:
    """The parsed DSN, or ``UnsafeTestDatabase`` unless it names ``dailydigest_test``.

    A DSN with no database name is refused too: libpq would then pick one from the
    environment, and the tests must not depend on that.
    """
    info = conninfo_to_dict(dsn)
    name = info.get("dbname")
    if name != TEST_DATABASE:
        raise UnsafeTestDatabase(
            f"refusing to run the PostgreSQL tests against database {name!r}: "
            f"they run only against {TEST_DATABASE!r}"
        )
    return info


def assert_connected_to_test_database(conn: Connection) -> None:
    """Re-check the name on the live connection, whatever the DSN said."""
    row = conn.execute("SELECT current_database()").fetchone()
    name = row[0] if row else None
    if name != TEST_DATABASE:
        raise UnsafeTestDatabase(
            f"connected to database {name!r}, not {TEST_DATABASE!r}: refusing to continue"
        )


def reset_schema(conn: Connection) -> None:
    """Drop the ``dailydigest`` schema, and only on the test database."""
    assert_connected_to_test_database(conn)
    conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(SCHEMA)))


RUNTIME_TABLES = (
    "runtime_state",
    "stories",
    "story_milestones",
    "story_sources",
    "runs",
    "run_attempts",
    "domain_runs",
    "verified_developments",
    "collision_decisions",
    "duplicate_adjudications",
    "digests",
    "artifacts",
    "imports",
    "provider_calls",
)
"""Every table that holds runtime data: all of the schema's except ``schema_migrations``."""


def clear_runtime_data(conn: Connection) -> None:
    """Empty the runtime tables and put the version row back to 0, only on the test database.

    The schema and its migrations stay; every test then starts from a database that has
    never run anything.
    """
    assert_connected_to_test_database(conn)
    tables = sql.SQL(", ").join(sql.Identifier(SCHEMA, name) for name in RUNTIME_TABLES)
    with conn.transaction():
        conn.execute(sql.SQL("TRUNCATE {} RESTART IDENTITY").format(tables))
        conn.execute(
            sql.SQL("INSERT INTO {} (id, version, ledger_version) VALUES (1, 0, 0)").format(
                sql.Identifier(SCHEMA, "runtime_state")
            )
        )


def app_dsn(dsn: str) -> str:
    """The same server and test database, as the runtime role (never its password)."""
    info = assert_test_dsn(dsn)
    info.pop("password", None)
    info["user"] = APP_ROLE
    return make_conninfo(**info)


def insert(conn: Connection, table: str, **values: Any) -> None:
    """INSERT one row into ``dailydigest.<table>``.

    A dict is sent as jsonb. A list is sent as an array, so a jsonb array must be
    wrapped by the caller with ``Jsonb([...])``.
    """
    columns = list(values)
    params = {k: Jsonb(v) if isinstance(v, dict) else v for k, v in values.items()}
    statement = sql.SQL("INSERT INTO {}.{} ({}) VALUES ({})").format(
        sql.Identifier(SCHEMA),
        sql.Identifier(table),
        sql.SQL(", ").join(sql.Identifier(c) for c in columns),
        sql.SQL(", ").join(sql.Placeholder(c) for c in columns),
    )
    conn.execute(statement, params)
