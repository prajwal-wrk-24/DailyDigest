#!/usr/bin/env bash
# Back up a DailyDigest PostgreSQL runtime database and its artefact tree, as one timestamped pair
# (docs/operations/backup_restore.md).
#
#   DAILYDIGEST_BACKUP_DATABASE_URL    DSN of the BACKUP login, no password (libpq reads the
#                                      passfile named by PGPASSFILE). Required.
#   DAILYDIGEST_BACKUP_EXPECT_DATABASE The database name you believe you are backing up. The
#                                      script connects and refuses if it is another one. Required.
#   DAILYDIGEST_BACKUP_DIR             Absolute path of an EXISTING directory you own, mode 0700
#                                      (or stricter). Required.
#   DAILYDIGEST_ARTIFACT_DIR           The artefact root (the runtime's --state-dir). Required,
#                                      unless --database-only is given.
#
#   backup.sh [--database-only]
#
# It writes <dir>/db/<database>-<UTC timestamp>.dump (pg_dump custom format, schema
# `dailydigest` only), a .sha256 and a .meta beside it, and <dir>/artifacts/<database>-<same
# timestamp>.tar.gz with its .sha256. Everything is 0600. It never deletes or overwrites anything,
# never prints a DSN or a password, and every failure is a non-zero exit with nothing half-written
# left under a final name.
set -euo pipefail
umask 077

die() {
  printf 'backup: %s\n' "$*" >&2
  exit 2
}

database_only=no
for argument in "$@"; do
  case "$argument" in
    --database-only) database_only=yes ;;
    -h | --help)
      sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) die "unknown argument: $argument" ;;
  esac
done

for tool in psql pg_dump pg_restore sha256sum tar date stat; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
done

dsn="${DAILYDIGEST_BACKUP_DATABASE_URL:-}"
expected="${DAILYDIGEST_BACKUP_EXPECT_DATABASE:-}"
backup_dir="${DAILYDIGEST_BACKUP_DIR:-}"
artifact_dir="${DAILYDIGEST_ARTIFACT_DIR:-}"

[ -n "$dsn" ] || die "set DAILYDIGEST_BACKUP_DATABASE_URL (the backup login's DSN, no password)"
[ -n "$expected" ] || die "set DAILYDIGEST_BACKUP_EXPECT_DATABASE (the database you mean to back up)"
[ -n "$backup_dir" ] || die "set DAILYDIGEST_BACKUP_DIR"
case "$dsn" in
  *://*:*@* | *password=*) die "the DSN holds a password; use a passfile (PGPASSFILE) instead" ;;
esac
case "$backup_dir" in /*) ;; *) die "DAILYDIGEST_BACKUP_DIR must be an absolute path" ;; esac
[ -d "$backup_dir" ] || die "$backup_dir does not exist (create it first: mkdir -m 700)"
[ -O "$backup_dir" ] || die "$backup_dir is not owned by you"
mode="$(stat -c '%a' "$backup_dir")"
[ $((8#$mode & 8#077)) -eq 0 ] || die "$backup_dir is accessible to others (mode $mode); chmod 700 it"
if [ "$database_only" = no ]; then
  [ -n "$artifact_dir" ] || die "set DAILYDIGEST_ARTIFACT_DIR, or pass --database-only deliberately"
  [ -d "$artifact_dir" ] || die "$artifact_dir does not exist"
  [ -r "$artifact_dir" ] || die "$artifact_dir is not readable"
fi

query() {
  psql --no-psqlrc --no-password --quiet --tuples-only --no-align \
    --set ON_ERROR_STOP=1 --dbname="$dsn" --command="$1"
}

actual="$(query 'SELECT current_database()')" || die "cannot connect with the backup DSN"
[ "$actual" = "$expected" ] ||
  die "connected to database '$actual', but DAILYDIGEST_BACKUP_EXPECT_DATABASE is '$expected'; refusing"
[ "$(query "SELECT to_regclass('dailydigest.schema_migrations') IS NOT NULL")" = t ] ||
  die "database '$actual' has no dailydigest schema; this is not a DailyDigest runtime database"
version_row="$(query 'SELECT version || chr(47) || ledger_version FROM dailydigest.runtime_state')"
migrations="$(query "SELECT string_agg(version, ',' ORDER BY version) FROM dailydigest.schema_migrations")"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
base="${actual}-${stamp}"
mkdir -p -m 700 "$backup_dir/db" "$backup_dir/artifacts"
dump="$backup_dir/db/$base.dump"
archive="$backup_dir/artifacts/$base.tar.gz"
for final in "$dump" "$dump.sha256" "$dump.meta" "$archive" "$archive.sha256"; do
  [ ! -e "$final" ] || die "$final already exists; wait a second and run again (nothing is overwritten)"
done

partials=()
cleanup() {
  for partial in "${partials[@]}"; do rm -f -- "$partial"; done
}
trap cleanup EXIT

partial_dump="$dump.partial"
partials+=("$partial_dump")
pg_dump --dbname="$dsn" --no-password --format=custom --schema=dailydigest --file="$partial_dump"
pg_restore --list "$partial_dump" >/dev/null || die "the dump was written but cannot be read back"
mv -- "$partial_dump" "$dump"
(cd "$backup_dir/db" && sha256sum -- "$base.dump" >"$base.dump.sha256")

{
  printf 'database=%s\n' "$actual"
  printf 'created_utc=%s\n' "$stamp"
  printf 'runtime_state_version_ledger_version=%s\n' "$version_row"
  printf 'migrations=%s\n' "$migrations"
  printf 'pg_dump=%s\n' "$(pg_dump --version)"
  if [ "$database_only" = yes ]; then
    printf 'artifact_archive=none\n'
  else
    printf 'artifact_archive=%s.tar.gz\n' "$base"
  fi
} >"$dump.meta"

if [ "$database_only" = no ]; then
  partial_archive="$archive.partial"
  partials+=("$partial_archive")
  tar --create --gzip --file="$partial_archive" --directory="$artifact_dir" \
    --exclude='./.staging' .
  mv -- "$partial_archive" "$archive"
  (cd "$backup_dir/artifacts" && sha256sum -- "$base.tar.gz" >"$base.tar.gz.sha256")
fi

printf 'backup: database %s (runtime version/ledger version %s, migrations %s)\n' \
  "$actual" "$version_row" "$migrations"
printf 'backup: %s (%s bytes)\n' "$dump" "$(stat -c '%s' "$dump")"
if [ "$database_only" = no ]; then
  printf 'backup: %s (%s bytes)\n' "$archive" "$(stat -c '%s' "$archive")"
else
  printf 'backup: no artefact archive (--database-only)\n'
fi
