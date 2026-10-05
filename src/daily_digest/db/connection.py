"""Connecting to PostgreSQL (ADR-0031).

A caller supplies the connection: a DSN, or any libpq connection string. This
module holds no host, database name, role or password, reads no file, and reads
no environment variable. libpq itself may find a password (``~/.pgpass``,
``PGPASSWORD``), which is how credentials stay out of the repository and out of
this code.

One synchronous connection per caller, no pool: a run is one process doing one
unit of work (ADR-0029), and a pool would be machinery nothing needs yet.
"""

from typing import Any

import psycopg

APPLICATION_NAME = "daily-digest"
"""Shown in ``pg_stat_activity``, so an operator can tell this process's sessions apart."""

CONNECT_TIMEOUT_SECONDS = 10

Connection = psycopg.Connection[Any]


def connect(dsn: str, *, application_name: str = APPLICATION_NAME) -> Connection:
    """Open an **autocommit** connection to ``dsn``.

    Autocommit is deliberate. With it, psycopg starts a transaction only where
    the code says so - ``with conn.transaction():`` is a real ``BEGIN`` ...
    ``COMMIT`` - and a connection that is merely held (the runtime lock session
    ADR-0031 describes) never sits ``idle in transaction``. A statement outside
    a ``transaction()`` block is its own transaction.

    Raises:
        psycopg.Error: the server cannot be reached or refuses the connection.
    """
    return psycopg.connect(
        dsn,
        autocommit=True,
        application_name=application_name,
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
    )
