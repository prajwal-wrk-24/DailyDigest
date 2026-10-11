# Backup and restore (V2, ADR-0031)

**Status: the scripts exist and are rehearsed on a throwaway cluster; nothing is scheduled and no
production database exists yet.** Layout, roles and units: [`vps_production.md`](vps_production.md).
The order of events at cutover: [`cutover.md`](cutover.md).

## What is backed up, and why both halves

| Half | Holds | Authority |
|---|---|---|
| the PostgreSQL dump | stories, milestones, sources, runs, attempts, domain runs, verdicts, decisions, digests, the duplicate cache, the artefact index, imports, telemetry | **the state**: every decision the runtime makes comes from here |
| the artefact archive | `runs/`, `digests/`, `shadow_runs/`, `reviews/`: search results, evidence, review packets, rendered Markdown | review detail only: losing it loses detail, never state |

A database dump alone is therefore enough to *run*, but not to *review* the past: the rendered
digests and diagnostic files exist only on disk. Config and code are in Git. Both halves are
taken in one command under one timestamp, so a pair is identifiable; the `artifacts` table's
checksums let a restored pair be checked against each other.

Recovery point: the last backup. There is no WAL archiving; the runtime commits once per run,
and a lost day can be rerun while no later day has completed.

## The scripts

All in `deploy/scripts/`, bash, `set -euo pipefail`, `umask 077`. They fail closed (a non-zero
exit and a message on stderr), never print a DSN or a password, never delete or overwrite, and
refuse a DSN that contains a password (use a passfile).

### `backup.sh`

```bash
set -a; . /home/pj/dailydigest/env/backup.env; set +a
/home/pj/dailydigest/app/deploy/scripts/backup.sh               # database + artefacts
/home/pj/dailydigest/app/deploy/scripts/backup.sh --database-only
```

| Variable | Required | Meaning |
|---|---|---|
| `DAILYDIGEST_BACKUP_DATABASE_URL` | yes | the **backup login**'s DSN, no password (`PGPASSFILE`) |
| `DAILYDIGEST_BACKUP_EXPECT_DATABASE` | yes | the database you believe you are backing up; it connects and **refuses any other** (nothing is hard-coded, and `PGDATABASE` cannot redirect it) |
| `DAILYDIGEST_BACKUP_DIR` | yes | an absolute path of an existing directory you own, mode `0700` or stricter |
| `DAILYDIGEST_ARTIFACT_DIR` | yes, unless `--database-only` | the artefact root |

It checks the target holds a `dailydigest` schema, then writes, all `0600`:

```text
<backup dir>/db/<database>-<UTC stamp>.dump          pg_dump --format=custom --schema=dailydigest
<backup dir>/db/<database>-<UTC stamp>.dump.sha256
<backup dir>/db/<database>-<UTC stamp>.dump.meta     database, time, runtime version, migrations
<backup dir>/artifacts/<database>-<UTC stamp>.tar.gz  the artefact root (.staging excluded)
<backup dir>/artifacts/<database>-<UTC stamp>.tar.gz.sha256
```

The dump is written under a `.partial` name, read back with `pg_restore --list`, and only then
moved into place, so a failed backup leaves nothing under a final name. A consistent snapshot
does not need the runtime stopped (`pg_dump` reads one snapshot), but a run that writes
artefacts while the archive is built can make `tar` report a changed file: the script then
fails, and you run it again. Run it outside run hours (the timer is 02:00 Asia/Dubai).

The dump contains data and the schema's grants, not the roles themselves: roles are cluster
objects, recreated by `deploy/sql/create_production_database.sql` on a rebuilt server.

### `restore.sh` (disposable targets only)

```bash
export DAILYDIGEST_RESTORE_DATABASE_URL='postgresql://<owner login>@127.0.0.1:5432/<target>'
deploy/scripts/restore.sh --dump <file>.dump --target-database <target>
```

It restores **only into an empty, different database**, as one transaction
(`--single-transaction --exit-on-error`, no `--clean`), and refuses unless all hold: the
`.sha256` matches; `--target-database` is exactly the database the DSN reaches; that name is not
the database the dump was taken from (its `.meta` says which); and the target has no
`dailydigest` schema. A real disaster recovery on a rebuilt server, where the name must repeat,
sets `DAILYDIGEST_RESTORE_ALLOW_SAME_NAME=yes` on purpose. Objects become owned by the
restoring login; the privilege grants are restored, so the roles they name must exist.

## Restore procedure (rehearse this before relying on a backup)

**Never restore over production, and never "test" a restore on it.** Restore into a new
disposable database, check it, then drop it.

1. **Pick a backup pair** and confirm its checksums:
   `cd <backup dir>/db && sha256sum --check <name>.dump.sha256` (the script checks again).
2. **Create the disposable database** (superuser, once; the migration login owns it, as in
   production; the runtime login may connect so you can check it). **Its name must match
   `dailydigest_restore_*`**: the required `pg_hba.conf` isolation (`vps_production.md`) lets the
   production logins reach only `dailydigest_prod` and databases with that prefix:
   ```bash
   sudo -u postgres psql -v ON_ERROR_STOP=1 <<'SQL'
   CREATE DATABASE dailydigest_restore_check OWNER dailydigest_prod_migrate TEMPLATE template0;
   REVOKE ALL ON DATABASE dailydigest_restore_check FROM PUBLIC;
   GRANT CONNECT ON DATABASE dailydigest_restore_check TO dailydigest_prod_app;
   SQL
   ```
   The passfiles match any database name only if their database field is `*`; otherwise add a
   line for the new name.
3. **Restore** with the migration login (it owns the new database):
   ```bash
   export DAILYDIGEST_RESTORE_DATABASE_URL=postgresql://dailydigest_prod_migrate@127.0.0.1:5432/dailydigest_restore_check
   deploy/scripts/restore.sh --dump <backup dir>/db/<name>.dump --target-database dailydigest_restore_check
   ```
   It prints the restored runtime version and migrations and every table's row count.
4. **Check the migration status and the version row** as the runtime login:
   ```bash
   export DAILYDIGEST_RUNTIME_DATABASE_URL=postgresql://dailydigest_prod_app@127.0.0.1:5432/dailydigest_restore_check
   python -m daily_digest.db status --dsn "$DAILYDIGEST_RUNTIME_DATABASE_URL"      # up to date
   psql "$DAILYDIGEST_RUNTIME_DATABASE_URL" -c "SELECT * FROM dailydigest.runtime_state"
   ```
5. **Read-only verification** (no provider is built):
   ```bash
   python -m daily_digest.shadow status --state-dir <a scratch dir> --runtime postgres
   ```
   and, if the Git source the database was imported from is still at hand and nothing has run
   since, `python -m daily_digest.shadow verify-import --source-dir <checkout>`: the restored
   database must hold exactly that state. After later runs `verify-import` is expected to
   report the extra rows; use the version, counts and `status` instead.
6. **Check the artefact archive** against the same timestamp: extract it into a scratch
   directory and compare, or verify the index against the files:
   ```bash
   mkdir /tmp/restore-artifacts && tar -xzf <backup dir>/artifacts/<name>.tar.gz -C /tmp/restore-artifacts
   psql "$DAILYDIGEST_RUNTIME_DATABASE_URL" -At -F ' ' -c \
     "SELECT sha256, relative_path FROM dailydigest.artifacts WHERE deleted_at IS NULL" |
     while read -r sum path; do echo "$sum  /tmp/restore-artifacts/$path"; done | sha256sum --check --quiet
   ```
7. **Drop the disposable database** when finished
   (`sudo -u postgres dropdb dailydigest_restore_check`), and delete the scratch extraction.

## A real recovery (after a loss or a bad run)

Stop the timers first (`sudo systemctl stop dailydigest-daily.timer dailydigest-weekly.timer`).
Decide the data authority explicitly (`cutover.md`, "Rollback"): restoring discards everything
written after the backup. Then create the database as at cutover
(`create_production_database.sql`, or only the database if the roles exist), restore with
`DAILYDIGEST_RESTORE_ALLOW_SAME_NAME=yes` into the empty database, run the checks above, restore
the artefact archive into the artefact root, run `health.sh`, and only then re-enable the timers.
On a rebuilt server, install the `pg_hba.conf` isolation again (`cutover.md`, step 4a) before any
production login is used. A day that ran after the backup and before the loss is rerun by hand with
`--date`, in chronological order, before any later day completes (the missed-day rule,
`vps_production.md`).

## Retention and off-host copies

The scripts delete nothing. Pruning is a manual, reviewed step (list first, delete second), for
example keeping 30 days of pairs:

```bash
find /home/pj/dailydigest/backups -type f -mtime +30 -print        # read this list
find /home/pj/dailydigest/backups -type f -mtime +30 -delete
```

(The architecture suggests 7 daily, 4 weekly and 12 monthly copies; the volume is megabytes.)
**Off-host copy is a REQUIRED gate before cutover, not an optional follow-up.** A backup on the
same disk protects against a bad run or a deleted file, not against losing the VPS, its disk or
the provider account, and the pre-run backup is the rollback point just before PostgreSQL
diverges from Git (`cutover.md`, step 11). So, before cutover:

1. an off-host destination is **selected** (the owner's choice, architecture section 21, item
   14; provider-neutral: another host over SSH, or object storage, **encrypted before it leaves
   the host** unless the destination is the owner's alone) and the owner holds its credentials;
2. a database + artefact pair (`backup.sh`) has been **copied** there;
3. the copy has been **verified**: the `.sha256` files check out at the destination, and the sizes
   match.

The design is `local staged backup → verified off-host copy`. **Nothing here implements the
copy or any cloud integration**: a copy is a plain `rsync -a --chmod=D700,F600 <backup dir>/
<destination>/` (or the destination's own tool), run after each backup. `dailydigest-backup.timer`
only stages locally; whatever repeats the off-host copy is chosen with the destination, and its
absence is a NO-GO at the cutover go/no-go gate (and a failure to repeat it afterwards is an open
risk to close, not a finished state).

## What was rehearsed

On a throwaway PostgreSQL 16 cluster (never the real server): the real `shadow-state` snapshot
at `0886463` was imported by the production runtime login; `backup.sh` produced a 743 KB dump
and a 5.0 MB archive; `restore.sh` restored the dump into a different empty database;
`verify-import` against the restored database passed; the runtime version (11/11), migrations
(0001, 0002) and every row count (11 runs, 109 stories, 733 verdicts, 1,353 artefacts, ...)
matched; the grants were intact (no `DELETE`, no `CREATE`); the extracted archive was
byte-identical to the original tree. The same is automated against a synthetic Git state in
`tests/test_deploy_postgres.py`, including every refusal (wrong database, a DSN with a password,
a directory others can reach, a damaged or unchecked dump, a non-empty target, the source's own
name) and that no output contains a password.
