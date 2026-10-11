#!/usr/bin/env bash
# Prepare the DISPOSABLE PostgreSQL service container of the CI job "PostgreSQL 16 tests"
# (.github/workflows/ci.yml) for the real PostgreSQL test suite.
#
# It creates what tests/postgres_support.py expects and nothing else:
#   * the migration login   dailydigest_migrate  (owns the schema; the tests' DSN user)
#   * the runtime login     dailydigest_app      (migration 0001 grants its privileges to it)
#   * the database          dailydigest_test     (owned by the migration login)
# The schema itself is NOT created here: the job runs `python -m daily_digest.db migrate`.
#
# Safety. This is for a throwaway server and nothing else:
#   * the superuser connection is the standard libpq environment (PGHOST, PGPORT, PGUSER,
#     PGPASSWORD); it is never given on the command line;
#   * the two passwords are generated here, written only to the passfile named by
#     DAILYDIGEST_CI_PGPASS_FILE (mode 0600) and to the server, and never printed or
#     exported; there is no password in the repository or the workflow;
#   * it refuses to overwrite an existing passfile and fails (ON_ERROR_STOP, no IF NOT EXISTS)
#     if any role or the database already exists, so running it by mistake against a real
#     cluster changes nothing there.
set -euo pipefail
umask 077

die() {
  printf 'setup_test_database: %s\n' "$*" >&2
  exit 2
}

for tool in psql openssl; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
done
[ -n "${PGHOST:-}" ] || die "set PGHOST (and PGPORT, PGUSER, PGPASSWORD) for the disposable server"
passfile="${DAILYDIGEST_CI_PGPASS_FILE:-}"
[ -n "$passfile" ] || die "set DAILYDIGEST_CI_PGPASS_FILE (the passfile to write, e.g. \$HOME/.pgpass)"
[ ! -e "$passfile" ] || die "$passfile already exists; refusing to overwrite it"

host="$PGHOST"
port="${PGPORT:-5432}"
migrate_password="$(openssl rand -hex 24)"
app_password="$(openssl rand -hex 24)"

# The passwords go to psql on stdin, so they never appear in an argument list.
{
  printf "\\\\set migrate_password '%s'\n" "$migrate_password"
  printf "\\\\set app_password '%s'\n" "$app_password"
  cat <<'SQL'
\set ON_ERROR_STOP on
CREATE ROLE dailydigest_migrate LOGIN PASSWORD :'migrate_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
CREATE ROLE dailydigest_app LOGIN PASSWORD :'app_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
CREATE DATABASE dailydigest_test OWNER dailydigest_migrate;
REVOKE ALL ON DATABASE dailydigest_test FROM PUBLIC;
GRANT CONNECT ON DATABASE dailydigest_test TO dailydigest_app;
SQL
} | psql --no-psqlrc --quiet --no-password --dbname=postgres >/dev/null

{
  printf '%s:%s:dailydigest_test:dailydigest_migrate:%s\n' "$host" "$port" "$migrate_password"
  printf '%s:%s:dailydigest_test:dailydigest_app:%s\n' "$host" "$port" "$app_password"
} >"$passfile"
chmod 600 "$passfile"

printf 'setup_test_database: created dailydigest_migrate, dailydigest_app and dailydigest_test\n'
