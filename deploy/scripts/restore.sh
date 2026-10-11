#!/usr/bin/env bash
# Restore a DailyDigest dump (deploy/scripts/backup.sh) into an EMPTY, DISPOSABLE database, to prove
# the backup restores and holds the state it should (docs/operations/backup_restore.md).
#
#   DAILYDIGEST_RESTORE_DATABASE_URL   DSN of a login that OWNS the empty target database
#                                      (no password: libpq reads PGPASSFILE). Required.
#
#   restore.sh --dump FILE.dump --target-database NAME
#
# Fails closed, and restores nothing, unless ALL of these hold:
#   * the dump's .sha256 matches;
#   * the database the DSN reaches is exactly NAME (typed here on purpose);
#   * NAME is not the database the dump was taken from (its .meta says which). Restoring over
#     the source's own name is how production gets overwritten. The one legitimate case, a real
#     disaster recovery on a rebuilt server, must say so: DAILYDIGEST_RESTORE_ALLOW_SAME_NAME=yes;
#   * the target has no `dailydigest` schema. There is no --clean: nothing is ever dropped or
#     overwritten, so a target that holds anything is refused.
# The restore is one transaction (--single-transaction --exit-on-error): all of it, or none.
# Owners become the restoring login (--no-owner); the privilege grants are restored, so the roles
# they name must exist (deploy/sql/create_production_database.sql makes them). Nothing is printed
# that contains a DSN or a password.
set -euo pipefail
umask 077

die() {
  printf 'restore: %s\n' "$*" >&2
  exit 2
}

dump=""
target=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dump)
      [ $# -ge 2 ] || die "--dump needs a file"
      dump="$2"
      shift 2
      ;;
    --target-database)
      [ $# -ge 2 ] || die "--target-database needs a name"
      target="$2"
      shift 2
      ;;
    -h | --help)
      sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) die "unknown argument: $1" ;;
  esac
done

for tool in psql pg_restore sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
done

dsn="${DAILYDIGEST_RESTORE_DATABASE_URL:-}"
[ -n "$dsn" ] || die "set DAILYDIGEST_RESTORE_DATABASE_URL (the target's owner login, no password)"
[ -n "$dump" ] || die "give --dump FILE"
[ -n "$target" ] || die "give --target-database NAME"
case "$dsn" in
  *://*:*@* | *password=*) die "the DSN holds a password; use a passfile (PGPASSFILE) instead" ;;
esac
[ -f "$dump" ] || die "$dump does not exist"
[ -f "$dump.sha256" ] || die "$dump.sha256 is missing; refusing to restore an unchecked dump"
[ -f "$dump.meta" ] || die "$dump.meta is missing; refusing to restore a dump of unknown origin"

(cd "$(dirname "$dump")" && sha256sum --check --status -- "$(basename "$dump").sha256") ||
  die "the dump does not match its checksum; refusing"

source_database="$(sed -n 's/^database=//p' "$dump.meta")"
[ -n "$source_database" ] || die "$dump.meta does not say which database the dump came from"

query() {
  psql --no-psqlrc --no-password --quiet --tuples-only --no-align \
    --set ON_ERROR_STOP=1 --dbname="$dsn" --command="$1"
}

actual="$(query 'SELECT current_database()')" || die "cannot connect with the restore DSN"
[ "$actual" = "$target" ] ||
  die "the DSN reaches database '$actual', not '$target'; refusing"
if [ "$actual" = "$source_database" ] && [ "${DAILYDIGEST_RESTORE_ALLOW_SAME_NAME:-}" != yes ]; then
  die "'$actual' is the database the dump was taken from; restore into a DIFFERENT disposable database (a disaster recovery on a rebuilt server sets DAILYDIGEST_RESTORE_ALLOW_SAME_NAME=yes)"
fi
[ "$(query "SELECT to_regnamespace('dailydigest') IS NULL")" = t ] ||
  die "database '$actual' already has a dailydigest schema; refusing (nothing is ever overwritten)"

pg_restore --dbname="$dsn" --no-password --no-owner --single-transaction --exit-on-error "$dump"

version_row="$(query 'SELECT version || chr(47) || ledger_version FROM dailydigest.runtime_state')"
migrations="$(query "SELECT string_agg(version, ',' ORDER BY version) FROM dailydigest.schema_migrations")"
printf 'restore: restored %s into database %s\n' "$(basename "$dump")" "$actual"
printf 'restore: runtime version/ledger version %s, migrations %s\n' "$version_row" "$migrations"
for table in $(query "SELECT tablename FROM pg_tables WHERE schemaname = 'dailydigest' ORDER BY 1"); do
  printf 'restore: %-24s %s rows\n' "$table" "$(query "SELECT count(*) FROM dailydigest.\"$table\"")"
done
printf 'restore: next, as the runtime login: python -m daily_digest.db status; shadow status --runtime postgres; verify-import if the source state is at hand\n'
