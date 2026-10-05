"""Apply and inspect database migrations.

    python -m daily_digest.db status  [--dsn DSN]
    python -m daily_digest.db migrate [--dsn DSN]

``migrate`` needs the migration role (it owns the schema); ``status`` only reads, so
the runtime role can run it. The connection comes from ``--dsn`` or, failing that,
the ``DAILYDIGEST_DATABASE_URL`` environment variable. Neither is stored anywhere,
and the DSN is never printed. libpq finds the password (``~/.pgpass``) itself.

Exit codes: 0 done, 1 a migration or connection failed, 2 no DSN was given.
"""

import argparse
import os
import sys

import psycopg

from daily_digest.db.connection import connect
from daily_digest.db.runner import MigrationError, migrate, status

DSN_ENV = "DAILYDIGEST_DATABASE_URL"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.db", description="Database migrations."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("status", "show applied and pending"), ("migrate", "apply pending")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--dsn", default=None, help=f"connection string (default: ${DSN_ENV})")
    args = parser.parse_args(argv)

    dsn = args.dsn or os.environ.get(DSN_ENV)
    if not dsn:
        print(f"error: no database given: pass --dsn or set {DSN_ENV}", file=sys.stderr)
        return 2
    try:
        with connect(dsn) as conn:
            if args.command == "migrate":
                for migration in migrate(conn):
                    print(f"applied {migration.identifier}")
            state = status(conn)
    except (psycopg.Error, MigrationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    for record in state.applied:
        print(f"{record.version}_{record.name}  applied {record.applied_at:%Y-%m-%d %H:%M:%S%z}")
    for migration in state.pending:
        print(f"{migration.identifier}  PENDING")
    print("up to date" if state.up_to_date else f"{len(state.pending)} pending")
    return 0


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
