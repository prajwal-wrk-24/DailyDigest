#!/usr/bin/env bash
# Read-only health check of the DailyDigest PostgreSQL runtime (docs/operations/vps_production.md,
# "Health checks"). It makes NO provider or model call, writes nothing to the database, and never
# prints a DSN or a password.
#
#   DAILYDIGEST_RUNTIME_DATABASE_URL   the runtime login's DSN, no password (PGPASSFILE). Required.
#   DAILYDIGEST_ARTIFACT_DIR           the artefact root. Required.
#   DAILYDIGEST_PYTHON                 the interpreter to run the project's own commands with
#                                      (default: python). Use the production virtualenv's.
#   DAILYDIGEST_APP_DIR                the checkout to run them from (default: this script's repo).
#   DAILYDIGEST_BACKUP_DIR             optional: its free space is checked too.
#   DAILYDIGEST_MIN_FREE_MB            free space required on each directory (default 2048).
#
#   health.sh [--require-idle]
#
# PASS/WARN/FAIL per check. Exit 0 when nothing FAILed (and, with --require-idle, the runtime is
# not locked); 1 otherwise; 2 if it cannot run at all.
set -uo pipefail

die() {
  printf 'health: %s\n' "$*" >&2
  exit 2
}

require_idle=no
for argument in "$@"; do
  case "$argument" in
    --require-idle) require_idle=yes ;;
    -h | --help)
      sed -n '2,/^set -uo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) die "unknown argument: $argument" ;;
  esac
done

for tool in psql pg_isready df mktemp; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
done
dsn="${DAILYDIGEST_RUNTIME_DATABASE_URL:-}"
artifact_dir="${DAILYDIGEST_ARTIFACT_DIR:-}"
[ -n "$dsn" ] || die "set DAILYDIGEST_RUNTIME_DATABASE_URL"
[ -n "$artifact_dir" ] || die "set DAILYDIGEST_ARTIFACT_DIR"
python="${DAILYDIGEST_PYTHON:-python}"
app_dir="${DAILYDIGEST_APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
min_free_mb="${DAILYDIGEST_MIN_FREE_MB:-2048}"

failures=0
passed() { printf 'PASS %s\n' "$1"; }
warned() { printf 'WARN %s\n' "$1"; }
failed() {
  printf 'FAIL %s\n' "$1"
  failures=$((failures + 1))
}

query() {
  psql --no-psqlrc --no-password --quiet --tuples-only --no-align \
    --set ON_ERROR_STOP=1 --dbname="$dsn" --command="$1" 2>/dev/null
}

# 1. PostgreSQL answers.
if pg_isready --quiet --dbname="$dsn"; then
  passed "PostgreSQL is accepting connections"
else
  failed "PostgreSQL is not accepting connections (pg_isready)"
fi

# 2. The runtime login connects, and is the least-privileged login it should be.
who="$(query 'SELECT current_user || chr(47) || current_database()')" || who=""
if [ -z "$who" ]; then
  failed "the runtime login cannot connect"
else
  passed "the runtime login connects (${who})"
  powers="$(query "SELECT (SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication FROM pg_roles WHERE rolname = current_user) OR has_schema_privilege('dailydigest', 'CREATE') OR has_table_privilege('dailydigest.runs', 'DELETE') OR has_table_privilege('dailydigest.runs', 'TRUNCATE')")"
  if [ "$powers" = f ]; then
    passed "the runtime login has no superuser, DDL, DELETE or TRUNCATE power"
  else
    failed "the runtime login has more power than the runtime needs (or dailydigest is missing)"
  fi

  # 3. Migrations: the database is at exactly this checkout's migrations.
  if (cd "$app_dir" && "$python" -m daily_digest.db status --dsn "$dsn" 2>/dev/null | grep -qx 'up to date'); then
    passed "migrations are up to date"
  else
    failed "migrations are not up to date (run the migration login's migrate)"
  fi

  # 4. The project's own status command works against PostgreSQL.
  if (cd "$app_dir" && "$python" -m daily_digest.shadow status --state-dir "$artifact_dir" --runtime postgres >/dev/null 2>&1); then
    passed "shadow status works (--runtime postgres)"
  else
    failed "shadow status failed (--runtime postgres)"
  fi

  # 5. Is a state-changing command running? (The advisory lock key 0x444452756E74696D, 'DDRuntim'.)
  holder="$(query "SELECT string_agg(pid::text, ',') FROM pg_locks WHERE locktype = 'advisory' AND granted AND classid = 1145328245 AND objid = 1853122925 AND objsubid = 1")"
  if [ -z "$holder" ]; then
    passed "the runtime is idle (no command holds the lock)"
  elif [ "$require_idle" = yes ]; then
    failed "the runtime is busy: backend ${holder} holds the lock"
  else
    warned "the runtime is busy: backend ${holder} holds the lock (a Daily, Weekly or import is running)"
  fi

  # 6. Nothing is stuck idle in a transaction (the runtime never holds one across provider work).
  stuck="$(query "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND state LIKE 'idle in transaction%'")"
  if [ "$stuck" = 0 ]; then
    passed "no session is idle in a transaction"
  else
    warned "${stuck} session(s) idle in a transaction"
  fi
fi

# 7. The artefact root is writable; 8. there is room.
if probe="$(mktemp --tmpdir="$artifact_dir" .health.XXXXXX 2>/dev/null)"; then
  rm -f -- "$probe"
  passed "the artefact directory is writable"
else
  failed "the artefact directory is missing or not writable"
fi
for directory in "$artifact_dir" ${DAILYDIGEST_BACKUP_DIR:+"$DAILYDIGEST_BACKUP_DIR"}; do
  free="$(df --output=avail -B1M -- "$directory" 2>/dev/null | tail -n 1 | tr -d ' ')"
  if [ -n "$free" ] && [ "$free" -ge "$min_free_mb" ]; then
    passed "${free} MB free for $(basename "$directory")"
  else
    failed "less than ${min_free_mb} MB free (or unreadable) for $(basename "$directory")"
  fi
done

if [ "$failures" -eq 0 ]; then
  printf 'health: OK\n'
  exit 0
fi
printf 'health: %s check(s) FAILED\n' "$failures"
exit 1
