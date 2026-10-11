# VPS production foundation (V2, ADR-0031)

**Status: prepared, not installed.** Everything here is files and procedure. No production
database exists, no systemd unit is installed or enabled, no artefact has been copied, and the
scheduled runtime is still the Git `shadow-state` workflow (M9B). Part of this page was
rehearsed on a throwaway PostgreSQL cluster (see "What was rehearsed"); nothing touched the
real server. The step-by-step procedure is [`cutover.md`](cutover.md); backups and restores are
[`backup_restore.md`](backup_restore.md); the database itself is [`database.md`](database.md).

Everything prepared lives under `deploy/` in the repository:

```text
deploy/
  ci/setup_test_database.sh          the CI job's roles and database (disposable server only)
  sql/create_production_database.sql roles + database for production (a future operator runs it)
  scripts/backup.sh                  database dump + artefact archive, one timestamped pair
  scripts/restore.sh                 restore into an EMPTY, DISPOSABLE database, with guards
  scripts/health.sh                  read-only health check, no provider call
  systemd/dailydigest-{daily,weekly,backup}.{service,timer}   prepared, not installed
  env/dailydigest.env.example        names only
  env/backup.env.example             names only
```

## CI: PostgreSQL tests are required before V2 merges

`.github/workflows/ci.yml` has two jobs with separate jobs to do:

| Job (check name) | Does | Needs |
|---|---|---|
| `Lint, types and tests` | `ruff check`, `ruff format --check`, `mypy`, the default `pytest` | nothing: no database, no network |
| **`PostgreSQL 16 tests`** | the real PostgreSQL suite, `pytest -m postgres --cov-config=tests/postgres.coveragerc` | a disposable PostgreSQL 16 service container |

**The `PostgreSQL 16 tests` check is REQUIRED before the V2 PostgreSQL runtime merges to
`main`.** A repository file cannot configure branch protection, so an operator does it once in
GitHub: *Settings → Branches → Branch protection rule for `main` → Require status checks to
pass before merging*, and add both **`Lint, types and tests`** and **`PostgreSQL 16 tests`**
(exactly these names; a check appears in the picker only after it has run once, so open the PR
first). Until it is required, `shadow/postgres.py` and `shadow/import_postgres.py`, whose 100%
coverage the default run cannot measure, are unprotected.

How the PostgreSQL job works:

- **PostgreSQL 16** (`postgres:16`, pinned to the major version the VPS runs) as a service
  container bound to `127.0.0.1:5432` of the runner, alive only for the job. **Python 3.12**,
  the only supported version; no matrix.
- **Roles and database** come from `deploy/ci/setup_test_database.sh`, the equivalent of what
  `tests/postgres_support.py` expects: `dailydigest_migrate` (owns the schema, the tests' DSN
  user), `dailydigest_app` (the runtime role migration 0001 grants to) and `dailydigest_test`.
  The script generates both passwords itself and writes them only to a 0600 passfile
  (`PGPASSFILE`) and the server; the repository, the workflow and the logs hold no password.
  The superuser password is unique to the run and exists only for the service container.
  The script refuses to overwrite a passfile and fails if a role or the database already
  exists, so it cannot change a real server.
- **The schema** is built by the project's own runner, `python -m daily_digest.db migrate`,
  then `status` must print `up to date`; either failing fails the job before any test.
  (The test modules then reset and re-migrate the schema themselves, as locally.)
- **The tests** run unchanged against the real server. `DAILYDIGEST_TEST_DATABASE_URL` is the
  only database variable, and only `dailydigest_test` (the guard in `tests/postgres_support.py`
  is untouched). The same run also exercises the deployment scripts and SQL on a scratch
  cluster (`tests/scratch_cluster.py`), for which the job installs PostgreSQL 16's tools
  without creating a cluster, and sets `DAILYDIGEST_REQUIRE_PG_TOOLS=1` so a missing tool is a
  failure, never a silent skip.
- **Coverage** is the existing `tests/postgres.coveragerc`, unchanged: `fail_under = 100` for
  `shadow/postgres.py` and `shadow/import_postgres.py`.
- **Permissions and secrets.** Workflow permissions are `contents: read`. The job references
  no repository secret, no Brave, OpenAI or other provider key, makes no provider call, and
  reaches no VPS or remote state.
- **Pinned by tests.** `tests/test_ci_workflow.py` pins the major version, the command, the
  test-DSN-only environment, the absence of secrets, the order (database, migrate, tests) and
  the coverage threshold.

The workflow could not be run in this environment (it needs GitHub's service containers). The
same recipe was run end to end against a fresh PostgreSQL 16 with password authentication on
a throwaway cluster: setup script, migrate, `status`, and the full `pytest -m postgres`
(424 tests, 100% of both SQL modules).

## The runtime layout

The VPS today (Hostinger, Ubuntu 24.04, PostgreSQL 16, host timezone UTC) has two development
checkouts under `/home/pj/projects/`: `DailyDigest` (the M9B branch) and `DailyDigest-db` (this
V2 work). **Neither is the production checkout.** A development checkout changes branch,
carries local edits and runs tests; production must only ever move by an explicit, recorded
checkout. So production gets one root of its own, with code, configuration, generated data,
backups and logs apart:

```text
/home/pj/dailydigest/                       0750  pj
  app/                                      the PRODUCTION checkout (a separate clone, pinned to a
                                            commit or tag) with its own .venv/
  env/                                      0700  configuration and credentials, never in Git
    dailydigest.env                         0600  what the Daily and Weekly services load
    runtime.pgpass                          0600  ONLY the runtime login's passfile line
    backup.env                              0600  what the backup service loads
    backup.pgpass                           0600  ONLY the backup login's passfile line
  artifacts/                                0700  the artefact root (the runtime's --state-dir)
  backups/                                  0700  database dumps and artefact archives
    db/  artifacts/
  logs/                                     0700  operator transcripts (cutover); the services use journald
  import/                                   0700  prepared source checkouts for import-state
```

Decisions:

- **Under `pj`, no dedicated service user yet.** ADR-0031 proposed a `dailydigest` system user.
  The initial deployment keeps the existing `pj` account: one account to secure, no ownership
  migration, and the same `~/.pgpass`-style credentials already in use. What replaces the
  isolation a service user would give is the layout above (separate checkout, `0700`
  directories, a runtime-only passfile) and the systemd sandboxing in the units
  (`ProtectSystem=strict`, `ProtectHome=read-only`, write access to the artefact root only).
  Moving to a service user later changes `User=`/`Group=` and the ownership of this tree, and
  nothing else.
- **Why not run from `/home/pj/projects/DailyDigest`.** It is a development checkout on a
  feature branch. A production run must not depend on what branch a developer left it on.
- **Editable install.** `pip install -e .` inside `app/`, so the code, `config/` and
  `prompts/` always come from the one pinned checkout (the config fingerprint and
  `code_version()` read that checkout). A non-editable install could leave old code beside new
  configuration after a `git checkout`.
- **Mutable state is never in Git.** Neither the artefact root nor the backups live in a
  repository. The database is the authority for state; the artefact root is review detail.

### The artefact root

`/home/pj/dailydigest/artifacts` is passed as `--state-dir` by every service, so it is stable
across deploys (an upgrade only touches `app/`). It holds, under fixed relative paths:

```text
runs/<research_run_id>/...                  each domain run's files
digests/daily/<date>/<digest_id>/...        digest_input.json, daily_digest.json, daily_digest.md
digests/weekly/<date>/<digest_id>/...
shadow_runs/<run_id>/review.md              IMPORTED history's review packets (read-only)
reviews/<run_id>/attempt-NN/review.md       review packets of runs made by the PostgreSQL runtime
```

The importer indexed the historical artefacts under their original relative paths
(`runs/...`, `digests/...`, `shadow_runs/...`), so copying those three trees into this root
unchanged makes the index true; cutover does that copy (`cutover.md`), and this milestone
copied nothing. No runtime decision reads these files: moving or losing them loses review
detail only.

## Environment files

systemd loads `dailydigest.env` with `EnvironmentFile=`; no secret is in a unit file, a
document or the repository. `deploy/env/dailydigest.env.example` lists the names:

| Name | Meaning |
|---|---|
| `APP_ENV` | `production` |
| `BRAVE_SEARCH_API_KEY`, `OPENAI_API_KEY` | provider credentials, read at the point of use |
| `DAILYDIGEST_RUNTIME_DATABASE_URL` | the **runtime** login's DSN, no password (not `DAILYDIGEST_DATABASE_URL`, the migration login's, and never `DAILYDIGEST_TEST_DATABASE_URL`) |
| `PGPASSFILE` | a passfile with **only** the runtime login's line |

The migration login's password is therefore never reachable from a service process: it lives
in the operator's own `~/.pgpass`, and only an operator running `python -m daily_digest.db
migrate` uses it. Normal Daily, Weekly and import execution uses the runtime role; migrations
use the migration role.

| Path | Mode |
|---|---|
| `env/`, `artifacts/`, `backups/`, `logs/`, `import/` | `0700`, owner `pj` |
| `env/*.env`, `env/*.pgpass` | `0600`, owner `pj` (libpq ignores a passfile with group or world access) |
| backup dumps and archives | `0600` (the scripts run with `umask 077` and refuse a backup directory others can reach) |
| `app/` | owner `pj`, no write for others |

## The production database (design only; nothing is created)

| Resource | Name | Notes |
|---|---|---|
| database | `dailydigest_prod` | not `dailydigest_dev`, not `dailydigest_test`; separate from any shadow database |
| privilege role | `dailydigest_app` | `NOLOGIN` group role migration 0001 grants to; created only if missing (on this server the development login of that name exists and is left alone) |
| migration login | `dailydigest_prod_migrate` | owns the database, hence the schema; the only login that runs DDL |
| runtime login | `dailydigest_prod_app` | a member of `dailydigest_app`; used by the services, the importer and `status`; connection limit 10 |
| backup login | `dailydigest_prod_backup` | a member of `pg_read_all_data`; reads, writes nothing; connection limit 2 |

`deploy/sql/create_production_database.sql` creates exactly this (run once by a superuser at
cutover; it sets no password: use `\password <role>` afterwards, then write the passfiles). It
grants no superuser, `CREATEDB`, `CREATEROLE`, replication or `BYPASSRLS`, drops and alters
nothing, and fails if anything already exists. A dedicated login per role, rather than reusing
`dailydigest_dev`/`dailydigest_test` logins, keeps production credentials out of development
and keeps `CONNECT` meaningful.

### The runtime login's exact privileges

The runtime login holds nothing of its own: it inherits `dailydigest_app`, whose grants are
written explicitly in migration 0001/0002 (no `ALL PRIVILEGES`, no default privileges, nothing for
`PUBLIC`), plus `CONNECT` on `dailydigest_prod`:

| Object | Privileges | Needed by |
|---|---|---|
| database `dailydigest_prod` | `CONNECT` | every command |
| schema `dailydigest` | `USAGE` | every command |
| `runtime_state` | `SELECT, UPDATE` | `PostgresRuntimeStore` (the compare-and-swap version row) |
| `runs`, `stories` | `SELECT, INSERT, UPDATE` | the store (a retry updates a run; an UPDATE plan updates a story) |
| `run_attempts`, `domain_runs`, `story_milestones`, `story_sources`, `verified_developments`, `collision_decisions`, `duplicate_adjudications`, `digests`, `artifacts`, `imports` | `SELECT, INSERT` | the store, the cache, `import-state`, `verify-import` |
| `provider_calls` | `SELECT, INSERT` | `PostgresTelemetrySink` |
| `schema_migrations` | `SELECT` | the "behind the code" refusal, `db status` |
| sequences | none | the identity columns need no grant |

Never granted: `DELETE`, `TRUNCATE`, `CREATE` on the schema or database, ownership,
`CREATEDB`, `CREATEROLE`, superuser. `health.sh` checks that the runtime login has none of
them.

### Network and security assumptions

- **PostgreSQL stays local-only.** On this server it listens on `localhost` only
  (`listen_addresses = localhost`; `ss -ltn` shows `127.0.0.1:5432` and `[::1]:5432` and nothing
  on a public address). No firewall rule is added or changed, and port 5432 is never exposed.
- **Roles are cluster-wide, and the production runtime login inherits access it must not
  use.** `dailydigest_prod_app` is a member of `dailydigest_app`. On this server
  `dailydigest_app` is itself a LOGIN role (the development login) with explicit `CONNECT` and
  runtime privileges on **`dailydigest_dev` and `dailydigest_test`** (measured: `CONNECT` is
  `true` for both), and a member inherits what its group holds. **Revoking `PUBLIC`'s access does
  not prevent this**: `REVOKE ALL ON DATABASE ... FROM PUBLIC` removes only what `PUBLIC`
  holds, and these grants are not `PUBLIC`'s. What it does do is keep the development and test
  logins out of `dailydigest_prod`, where they hold no `CONNECT`. So, without more, a mistyped
  production DSN (`.../dailydigest_dev`) would connect and could write there, and nothing in the
  application checks the database name against the mode. `CONNECT` privileges cannot separate
  the two, because the development login and the privilege role are the same role.
- **Required `pg_hba.conf` isolation (a REQUIRED cutover step, not optional hardening;
  `cutover.md` step 4a installs and validates it).** `pg_hba.conf` is first-match, and has no
  negation, so the production logins are **allowed on `dailydigest_prod` first and rejected on
  everything else after**, and nobody else may reach `dailydigest_prod` over TCP. Insert these
  lines **before** Ubuntu's general loopback catch-alls (`host all all 127.0.0.1/32
  scram-sha-256` and `host all all ::1/128 scram-sha-256`) and before `local all all peer`, in
  this order (the file is `/etc/postgresql/16/main/pg_hba.conf`):

  ```text
  # --- DailyDigest production isolation (docs/operations/vps_production.md) ---
  # 1. the production logins may reach the production database (and disposable restore-check
  #    databases named dailydigest_restore_*, backup_restore.md), with a password
  host    dailydigest_prod,/^dailydigest_restore_.*$  dailydigest_prod_migrate,dailydigest_prod_app,dailydigest_prod_backup  127.0.0.1/32  scram-sha-256
  host    dailydigest_prod,/^dailydigest_restore_.*$  dailydigest_prod_migrate,dailydigest_prod_app,dailydigest_prod_backup  ::1/128       scram-sha-256
  # 2. ...and nothing else: dev, test, postgres, any future database, TCP or socket
  host    all                                         dailydigest_prod_migrate,dailydigest_prod_app,dailydigest_prod_backup  127.0.0.1/32  reject
  host    all                                         dailydigest_prod_migrate,dailydigest_prod_app,dailydigest_prod_backup  ::1/128       reject
  local   all                                         dailydigest_prod_migrate,dailydigest_prod_app,dailydigest_prod_backup                reject
  # 3. no other login (the development logins included) reaches the production database over TCP
  host    dailydigest_prod                            all                                                                    127.0.0.1/32  reject
  host    dailydigest_prod                            all                                                                    ::1/128       reject
  # --- end DailyDigest production isolation ---
  ```

  The superuser's `local all postgres peer` line stays first, so operator access through `sudo -u
  postgres` is unaffected. Apply with a backup and a syntax check first, then reload (not a
  restart), then validate in both directions:

  ```bash
  sudo cp -p /etc/postgresql/16/main/pg_hba.conf /etc/postgresql/16/main/pg_hba.conf.pre-dailydigest
  sudo -e /etc/postgresql/16/main/pg_hba.conf        # insert the block above; save
  # syntax: the file as it is on disk must parse (the error column must be empty on every line)
  sudo -u postgres psql -At -c "SELECT line_number, error FROM pg_hba_file_rules WHERE error IS NOT NULL"   # expect: no rows
  sudo -u postgres psql -At -c "SELECT line_number, type, database, user_name, address, auth_method FROM pg_hba_file_rules ORDER BY line_number"   # read the order
  sudo systemctl reload postgresql                    # or: sudo -u postgres psql -c 'SELECT pg_reload_conf()'

  # (a) production credentials CANNOT reach dev, test or postgres: every line must say
  #     "pg_hba.conf rejects connection". Any other message ("no password supplied",
  #     "password authentication failed", or a successful connection) means the rule is missing
  #     or out of order: STOP and fix it before going on.
  for db in dailydigest_dev dailydigest_test postgres; do
    for login in dailydigest_prod_app dailydigest_prod_migrate dailydigest_prod_backup; do
      printf '%-28s %-18s ' "$login" "$db"
      psql -w "postgresql://$login@127.0.0.1:5432/$db" -c 'select 1' 2>&1 | head -1
    done
  done
  psql -w -h /var/run/postgresql -U dailydigest_prod_app dailydigest_dev -c 'select 1' 2>&1 | head -1   # the socket too

  # (b) they CAN still reach dailydigest_prod (each with its own passfile): expect the login name
  PGPASSFILE=$ROOT/env/runtime.pgpass psql -w "postgresql://dailydigest_prod_app@127.0.0.1:5432/dailydigest_prod" -Atc 'select current_user'
  PGPASSFILE=$ROOT/env/backup.pgpass  psql -w "postgresql://dailydigest_prod_backup@127.0.0.1:5432/dailydigest_prod" -Atc 'select current_user'
  psql -w "postgresql://dailydigest_prod_migrate@127.0.0.1:5432/dailydigest_prod" -Atc 'select current_user'   # your ~/.pgpass

  # (c) the development logins cannot reach production (reject by rule 3, not only by CONNECT)
  psql -w "postgresql://dailydigest_app@127.0.0.1:5432/dailydigest_prod" -c 'select 1' 2>&1 | head -1
  psql -w "postgresql://dailydigest_migrate@127.0.0.1:5432/dailydigest_prod" -c 'select 1' 2>&1 | head -1
  ```

  If anything goes wrong, restore the saved file and reload. The development and test workflows
  keep working: they use `dailydigest_app` and `dailydigest_migrate`, which no rule above names.
  (Rule 3 means those two cannot reach production either, which is intended.)
- **Expected `pg_hba.conf` otherwise:** password authentication (`scram-sha-256`) for the three
  production logins, no `trust` line and no non-loopback `host` line for them. This milestone
  changed nothing in `pg_hba.conf`; the block is installed only at cutover.
- **No secret in the repository, a unit, a document or a test output.** The scripts refuse a
  DSN that contains a password and never print one.

## PostgreSQL server settings (reviewed, not changed)

Read from the server on this VPS (PostgreSQL 16.15), as the migration login:

| Setting | Value | Assessment |
|---|---|---|
| `idle_session_timeout` | 0 (off) | **Keep off.** The runtime holds one connection open for the whole command (the advisory-lock session sits idle through provider work for up to an hour or more); a non-zero value would kill it mid-run. |
| `idle_in_transaction_session_timeout` | 0 (off) | Safe to set (for example `15min`) as a guard: the runtime never holds a transaction open across provider work, and the lock session is autocommit and idle, not idle *in* a transaction. Optional; a later operator step, per role (`ALTER ROLE dailydigest_prod_app SET ...`), never server-wide. |
| `statement_timeout` | 0 | Keep. The telemetry sink sets its own 2 s, and the commit is one short transaction. |
| `lock_timeout` | 0 | Keep. The runtime lock is a non-blocking `pg_try_advisory_lock`. |
| `tcp_keepalives_idle` / `_interval` / `_count` | 7200 s / 75 s / 9 | Irrelevant on loopback. Do not tune; the lock lives as long as the connection. |
| `listen_addresses` | `localhost` | Keep (local-only). |
| `max_connections` | 30 | Enough: one command uses 3 sessions (lock, work, telemetry), the importer 1, the health check and `status` 1 each. |
| `shared_buffers` | 128 MB | Fine for this data volume (the real shadow database dumps to under 1 MB). |
| `password_encryption` | `scram-sha-256` | Keep. |
| `ssl` | on | Irrelevant on loopback; leave. |
| `archive_mode`, `wal_level` | off, `replica` | No WAL archiving: one commit a day, the dump is the recovery point. |
| database/role overrides | none (`pg_db_role_setting` is empty) | Nothing to unset. |

**No server-setting change is required before cutover.** The one thing to avoid is a
non-zero `idle_session_timeout` (cluster-wide, per role, or per database) for the runtime
login. `pg_hba.conf` could not be read without superuser rights here; check it at cutover.

## Health checks

`deploy/scripts/health.sh` runs read-only, with no provider call and no write to the database:

```bash
set -a; . /home/pj/dailydigest/env/dailydigest.env; set +a
DAILYDIGEST_ARTIFACT_DIR=/home/pj/dailydigest/artifacts \
DAILYDIGEST_BACKUP_DIR=/home/pj/dailydigest/backups \
DAILYDIGEST_PYTHON=/home/pj/dailydigest/app/.venv/bin/python \
DAILYDIGEST_APP_DIR=/home/pj/dailydigest/app \
  /home/pj/dailydigest/app/deploy/scripts/health.sh [--require-idle]
```

It prints PASS/WARN/FAIL for: PostgreSQL reachable (`pg_isready`); the runtime login connects
and has no superuser, DDL, `DELETE` or `TRUNCATE` power; migrations up to date
(`python -m daily_digest.db status`); `shadow status --runtime postgres` works; the runtime is
idle or busy (WARN, or FAIL with `--require-idle`); no session idle in a transaction; the
artefact directory is writable; free disk space (default 2048 MB per directory,
`DAILYDIGEST_MIN_FREE_MB`). Exit 0 unless something FAILed.

Useful SQL, as the runtime login (read-only):

```sql
-- DailyDigest sessions (application_name: daily-digest-*)
SELECT pid, application_name, state, xact_start, state_change, left(query, 60)
FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()
ORDER BY backend_start;

-- who holds the runtime advisory lock (key 0x444452756E74696D, 'DDRuntim')
SELECT l.pid, a.application_name, a.state, a.backend_start
FROM pg_locks l LEFT JOIN pg_stat_activity a USING (pid)
WHERE l.locktype = 'advisory' AND l.granted
  AND l.classid = 1145328245 AND l.objid = 1853122925 AND l.objsubid = 1;

-- sessions stuck idle in a transaction (there should be none)
SELECT pid, application_name, now() - state_change AS stuck_for
FROM pg_stat_activity WHERE datname = current_database() AND state LIKE 'idle in transaction%';
```

The sessions carry `application_name` values: `daily-digest-runtime` (the store and its advisory
lock), `daily-digest-import` (the importer) and `daily-digest-telemetry` (the sink). A lock with no holder row means no
command is running; a lock held by a backend that is not a running command is released by
`SELECT pg_terminate_backend(pid)` (as the owner of that session or a superuser).

## systemd units (prepared, not installed)

`deploy/systemd/` holds three oneshot services and their timers. **None is copied to
`/etc/systemd/system`, none is enabled or started**, and `systemd-analyze verify` has been run
on temporary copies only.

| Unit | Runs | Schedule (timer) |
|---|---|---|
| `dailydigest-daily` | `python -m daily_digest.shadow daily --runtime postgres --state-dir /home/pj/dailydigest/artifacts` | `OnCalendar=*-*-* 05:00:00 Asia/Dubai` |
| `dailydigest-weekly` | `python -m daily_digest.shadow weekly --runtime postgres --state-dir ...` | `OnCalendar=Sun *-*-* 07:30:00 Asia/Dubai` |
| `dailydigest-backup` | `deploy/scripts/backup.sh` (as the read-only backup login) | `OnCalendar=*-*-* 02:00:00 Asia/Dubai` |

- **Schedule basis.** The Daily and Weekly timers mirror the M9B workflow
  (`.github/workflows/shadow.yml`): cron `0 1 * * *` and `30 3 * * 0` are UTC, i.e. 05:00 and
  Sunday 07:30 in Asia/Dubai (UTC+4, no DST). The zone is written into `OnCalendar`
  (systemd 255 supports it), so the host's own timezone (UTC) does not matter and the moments
  are identical to the Actions schedule. `systemd-analyze calendar` confirms 01:00 and 03:30
  UTC. The backup runs at 02:00 Asia/Dubai, three hours before the Daily.
- **Explicit interpreter and working directory.** `ExecStart` uses the virtualenv's python by
  absolute path and `WorkingDirectory=/home/pj/dailydigest/app` (the application reads
  `config/` and `prompts/` relative to it); nothing relies on a shell profile or
  `source .venv/bin/activate`.
- **Secrets** come only from `EnvironmentFile=/home/pj/dailydigest/env/dailydigest.env`.
  `Environment=` lines carry only `PYTHONUNBUFFERED` and `PYTHONDONTWRITEBYTECODE`.
- **No automatic retry, anywhere.** `Type=oneshot`, `Restart=no`, no `OnFailure=`, no
  `StartLimit` games. Why:
  - a rerun of a failed run can spend provider money again, so a person reruns after reading
    the journal;
  - **exit 7** means a database or persistence failure and may be an **UNCERTAIN** commit: the
    run may or may not have landed, and what to do depends on what was being committed
    (`database.md`, "An uncertain commit"). Re-running blindly could repeat work; `status`
    comes first;
  - **exit 9** (`RUNTIME_BUSY`) is a clean stop before any provider call: it writes nothing and
    spends nothing, and the advisory lock is the overlap protection. systemd does not retry it
    either, so a busy runtime cannot become a retry storm;
  - exits 3, 4, 8 (blocked, waiting) are states for a person.

  A failed unit shows in `systemctl --failed`; failure alerts are M10 scope.
- **Timeout.** `TimeoutStartSec=4h`, the same ceiling as the shadow workflow's 240 minutes. A
  full all-domain Daily took about an hour, so a legitimate run is never killed; a run that does
  hit the limit leaves nothing half-written (one commit at the end) and its lock dies with its
  connection.
- **`Persistent=true`.** If the VPS is down at the scheduled moment, systemd runs the job once
  when it is back. For a Daily that is wanted and safe in the common case: the run date is
  *today* (Asia/Dubai), so a catch-up the same Dubai day is exactly the intended run, and a
  completed window is `ALREADY_COMPLETED` at zero cost. It is **not a backfill** (next bullet).
  No `RandomizedDelaySec`: the moment is fixed on purpose.
- **The missed-day rule (Daily).** A dateless Daily runs *today* and reports yesterday. A missing
  earlier run date does **not** block it: only a `BLOCKED` day blocks later work. So the run
  completes, and from that moment every earlier run date that never completed is **out of
  order** (`FAILED_CONFIG`) and can no longer be run: it can only be abandoned
  (`resolve --abandon`; the Weekly treats an abandoned day as settled, but that day's news is
  then absent from the digests). **If one or more Daily windows are missing, run them by hand
  with `--date YYYY-MM-DD`, in chronological order, BEFORE any later day is allowed to
  complete** (that includes the timer's next 05:00 run and a `Persistent=true` catch-up), or
  deliberately abandon them. After an unplanned outage that spans a whole Dubai day, the catch-up
  fires as soon as the timer is back, so those days become abandon-only unless the timers were
  stopped first: for planned maintenance, `systemctl stop dailydigest-daily.timer` beforehand.
  `Persistent=` does not cause this (the next 05:00 run would do the same); it just does not
  fix it. (A Weekly has no such ordering rule: a catch-up targets the last closed week, exits 8
  `WAITING_ON_DAILY` if its days are unsettled, and a missed one is run later with
  `--week-ending`.)
- **Overlap.** One oneshot unit cannot start twice. Daily and Weekly are separate units, 2.5
  hours apart on Sundays; if they ever overlapped, the second stops at once with exit 9.
- **Logging.** stdout and stderr go to journald (`StandardOutput=journal`), tagged with
  `SyslogIdentifier`. The application's log format is `config/app.yaml` (`text`); switching it
  to `json` is a config change in a deployment decision, not made here.
  ```bash
  systemctl status dailydigest-daily.service
  journalctl -u dailydigest-daily.service --since today
  journalctl -u dailydigest-daily.service -p warning
  journalctl -u dailydigest-daily.service | grep -E "telemetry (disabled|lost)"
  systemctl list-timers 'dailydigest-*'
  ```
- **Sandboxing.** `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict` with the artefact
  root (or, for the backup, the backup directory) as the only writable path, `ProtectHome=read-only`,
  `UMask=0077`.

## What was rehearsed

On a throwaway PostgreSQL 16 cluster started for the purpose (a UNIX socket, no TCP port,
password authentication, deleted afterwards), and never on the real server:

- `create_production_database.sql` created the roles and database; the attributes, memberships,
  ownership and the closed-to-`PUBLIC` database were checked;
- the migration login migrated; the **dedicated runtime login** imported the real
  `shadow-state` snapshot at `0886463` (11 runs, 109 stories, 733 verdicts) and `verify-import`
  passed;
- `health.sh` passed; `backup.sh` produced a checked pair; `restore.sh` restored the dump into
  a different empty database, where `verify-import` passed again, the privileges were intact,
  and the extracted artefact archive was byte-identical to the tree it came from;
- these steps are also automated (`tests/test_deploy_postgres.py`, in the PostgreSQL CI job).

Not validated here: the GitHub Actions job itself; real `pg_hba.conf`; the real server's
superuser-only steps; installing or starting any unit.
