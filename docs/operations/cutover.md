# Production cutover and rollback runbook (V2, ADR-0031)

**Status: a plan. Nothing in this document has been executed.** No production database or login
exists, no unit is installed, the final import has not been done, and the scheduler is still the
GitHub `Shadow run` workflow writing the `shadow-state` branch (M9B). This runbook moves the
schedule from that Git runtime to the PostgreSQL runtime, once, under these rules:

- **One authority at a time.** Until step 11 the Git runtime is the authority; after the first
  PostgreSQL-backed Daily, PostgreSQL is. **There is no dual-write and no Git↔PostgreSQL
  synchronisation, ever.** Do not run both backends against the same schedule, even "just to
  compare".
- **Prepare first, switch last.** Phase 1 changes nothing the Git runtime depends on and can be
  done days ahead; the Git schedule is stopped only in phase 2, right before the final import.
- **The first PostgreSQL Daily is manual, with the timers disabled.** Timers come last.
- **Stop and read at every `CHECK`.** A failed check is a reason to stop, not to improvise.
  If in doubt, see "Rollback".

The pieces: [`vps_production.md`](vps_production.md) (layout, roles, units, health),
[`backup_restore.md`](backup_restore.md) (backups, restore), [`database.md`](database.md) (the
store, the importer, telemetry), [`shadow_runbook.md`](shadow_runbook.md) (outcomes and the
Git-runtime procedures).

Conventions below: `APP=/home/pj/dailydigest/app`, `ROOT=/home/pj/dailydigest`. Commands run as
`pj` unless they start with `sudo`. Never put a password or API key on a command line or in a
file that is not mode `0600`.

## Phase 1 — Prepare (no authority changes)

### 1. Pre-cutover checks

- [ ] **The commit to deploy** is decided and recorded: a merged commit on `main` or a tag (this
  branch, `infra/v2-postgres-runtime`, does not merge until M9B has closed and the checks pass).
  Write it down: `DEPLOY_REF=<tag or sha>`.
- [ ] **The working tree is clean** (`git status --short` prints nothing) in the checkout you
  clone from, and `git rev-parse <DEPLOY_REF>` resolves.
- [ ] **CI is green** for that commit: both `Lint, types and tests` **and `PostgreSQL 16 tests`**
  (the latter is a required check, `vps_production.md`, "CI").
- [ ] **M9B / shadow state:** the last shadow commit is known (`git ls-remote origin
  shadow-state`); M9B has closed or the owner has decided to cut over.
- [ ] **PostgreSQL is healthy:** `pg_isready -h 127.0.0.1`, `sudo systemctl status postgresql`;
  `ss -ltn | grep 5432` shows loopback only. `pg_hba.conf` has no `trust` line and no public
  address (`sudo -u postgres psql -c "SELECT * FROM pg_hba_file_rules"`); the production
  isolation rules are installed in **step 4a, which is required** (a production login otherwise
  inherits access to `dailydigest_dev` and `dailydigest_test`).
- [ ] **Disk space:** `df -h /home` has room for the artefact tree (about 3 MB per shadow day
  today), the backups and the import checkout (tens of MB).
- [ ] **Git-state backup:** a bare mirror of the shadow branch exists off the working
  checkout: `git clone --mirror <repository url> $ROOT/backups/shadow-state-mirror.git`
  (`chmod -R go-rwx`). It is the evidence that survives if anything below goes wrong.
- [ ] **An off-host backup destination has been selected** (see "Go / no-go gate" below: this is
  mandatory before cutover, not a follow-up).
- [ ] **Provider keys** (`BRAVE_SEARCH_API_KEY`, `OPENAI_API_KEY`) are at hand, with quota. They
  go into the env file by editor only, outside any transcript.
- [ ] **The transcript policy is understood: secrets never enter a transcript.** `script` records
  everything that appears on the terminal, including an editor's screen and anything printed or
  `cat`-ed, and `logs/` must never become a credential archive. So:
  start a transcript at the beginning of step 2
  (`script -q $ROOT/logs/cutover-A-$(date -u +%Y%m%dT%H%M%SZ).log`); **type `exit` to end it before
  step 3 begins**; do **steps 3 and 4 with no transcript running** (they are marked **SECRET
  STEP**); start a new one (`cutover-B-...`) only after step 4's checks. Never `cat`, `less`,
  `echo`, `env`, `printenv` or `set -x` an env file, a passfile or a key while a transcript runs.

### 2. The production checkout and environment

```bash
install -d -m 750 /home/pj/dailydigest
install -d -m 700 $ROOT/env $ROOT/artifacts $ROOT/backups $ROOT/backups/db $ROOT/backups/artifacts $ROOT/logs $ROOT/import
git clone <repository url> $APP
git -C $APP checkout --detach $DEPLOY_REF
git -C $APP status --short                         # CHECK: prints nothing
python3.12 -m venv $APP/.venv
$APP/.venv/bin/pip install -e $APP
$APP/.venv/bin/python -m daily_digest.db --help >/dev/null && echo installed
```

The production checkout is only ever moved by an explicit `git checkout --detach <ref>` followed
by `pip install -e` (and a `health.sh` run). It is never edited.

### 3. Create the production database (superuser, once) — SECRET STEP

> **SECRET STEP — NO TRANSCRIPT.** If `script` is running, type `exit` now, and confirm
> `pgrep -x script` prints nothing. Steps 3 and 4 handle passwords and provider keys; neither may
> appear on a screen that is being recorded. This ends after step 4's checks.

**Not yet executed anywhere.** Run it only now, after the checks above.

```bash
sudo -u postgres psql -X -v ON_ERROR_STOP=1 -f $APP/deploy/sql/create_production_database.sql
```

It creates `dailydigest_prod` and the logins `dailydigest_prod_migrate`, `dailydigest_prod_app`
and `dailydigest_prod_backup` (and the `dailydigest_app` privilege role if it is missing),
without passwords. Then, for each login, **generate the password in your password manager (not
in this terminal: never print one with `openssl rand` or similar, the output would stay on
screen and in scrollback)**, keep it there, and set it with psql's client-side encryption. The
prompt is hidden; paste the password into it:

```bash
sudo -u postgres psql -c '\password dailydigest_prod_migrate'
sudo -u postgres psql -c '\password dailydigest_prod_app'
sudo -u postgres psql -c '\password dailydigest_prod_backup'
```

Write the passfiles **with an editor** (never `echo ... >> file`, which puts the password in
shell history), each `0600` (`install -m 600 /dev/null <file>` first), pasting from the password
manager:

```text
$ROOT/env/runtime.pgpass    127.0.0.1:5432:dailydigest_prod:dailydigest_prod_app:<password>
$ROOT/env/backup.pgpass     127.0.0.1:5432:dailydigest_prod:dailydigest_prod_backup:<password>
~/.pgpass (append)          127.0.0.1:5432:dailydigest_prod:dailydigest_prod_migrate:<password>
```

The migration login's line goes in your own `~/.pgpass` only, so no service can read it. Add it
with the editor too.

**CHECK — the logins and the closed database:**

```bash
PGPASSFILE=$ROOT/env/runtime.pgpass psql "postgresql://dailydigest_prod_app@127.0.0.1/dailydigest_prod" \
  -c 'select current_user'                              # expect: dailydigest_prod_app
sudo -u postgres psql -At -c "select rolname, rolsuper, rolcreatedb, rolcreaterole from pg_roles where rolname like 'dailydigest_prod%'"   # all f
sudo -u postgres psql -At -c "select datacl from pg_database where datname = 'dailydigest_prod'"   # no PUBLIC entry
```

### 4. Environment files — SECRET STEP (still no transcript)

```bash
install -m 600 $APP/deploy/env/dailydigest.env.example $ROOT/env/dailydigest.env
install -m 600 $APP/deploy/env/backup.env.example       $ROOT/env/backup.env
${EDITOR:-nano} $ROOT/env/dailydigest.env      # fill BRAVE_SEARCH_API_KEY and OPENAI_API_KEY; check the DSN
ls -l $ROOT/env                                # CHECK: every file -rw-------
grep -c '=$' $ROOT/env/dailydigest.env         # CHECK: a count only; no empty value remains that should be set
```

> **END OF THE SECRET STEPS.** Clear the terminal (`clear`), and only now start transcript B:
> `script -q $ROOT/logs/cutover-B-$(date -u +%Y%m%dT%H%M%SZ).log`. Prove nothing secret reached
> the logs (this prints nothing when clean; on any output, delete that log, and rotate the
> credential it names):
> `grep -rIlE 'sk-[A-Za-z0-9_-]{16,}|:dailydigest_prod_(app|migrate|backup):' $ROOT/logs`

### 4a. Isolate the production logins in `pg_hba.conf` (REQUIRED)

**This is a required step, not optional hardening.** `dailydigest_prod_app` is a member of
`dailydigest_app`, which on this server is a LOGIN role with `CONNECT` and runtime privileges on
`dailydigest_dev` and `dailydigest_test`; the membership inherits them, and revoking `PUBLIC`'s
access (which the SQL did) does **not** remove that. Without these rules, a production DSN that
names the wrong database connects and writes there.

Do exactly the procedure in [`vps_production.md`](vps_production.md), "Required `pg_hba.conf`
isolation": save a copy of the file, insert the block **before** Ubuntu's loopback catch-alls (and
before `local all all peer`), check the syntax with `pg_hba_file_rules`, **reload** (not
restart), and run the validations.

**CHECK — do not go on until all of these hold:**

- (a) every production login on every non-production database (`dailydigest_dev`,
  `dailydigest_test`, `postgres`, and the socket) answers `pg_hba.conf rejects connection`.
  Any other answer (`no password supplied`, `password authentication failed`, a successful
  connection) means the rules are missing or out of order;
- (b) each production login still connects to `dailydigest_prod` with its own passfile;
- (c) the development logins (`dailydigest_app`, `dailydigest_migrate`) are rejected for
  `dailydigest_prod`;
- the development and test workflows still connect (nothing above names their logins).

### 5. Migrate (the migration login) and check

```bash
export DAILYDIGEST_DATABASE_URL=postgresql://dailydigest_prod_migrate@127.0.0.1:5432/dailydigest_prod
$APP/.venv/bin/python -m daily_digest.db migrate
$APP/.venv/bin/python -m daily_digest.db status          # CHECK: 0001, 0002 applied; "up to date"
unset DAILYDIGEST_DATABASE_URL
```

### 6. Health check, and install the units (timers stay disabled)

```bash
set -a; . $ROOT/env/dailydigest.env; set +a
DAILYDIGEST_ARTIFACT_DIR=$ROOT/artifacts DAILYDIGEST_BACKUP_DIR=$ROOT/backups \
DAILYDIGEST_PYTHON=$APP/.venv/bin/python DAILYDIGEST_APP_DIR=$APP \
  $APP/deploy/scripts/health.sh                             # CHECK: health: OK

systemd-analyze verify $APP/deploy/systemd/*.service $APP/deploy/systemd/*.timer   # CHECK: silent
sudo install -m 0644 $APP/deploy/systemd/*.service $APP/deploy/systemd/*.timer /etc/systemd/system/
sudo systemctl daemon-reload
systemctl list-unit-files 'dailydigest-*'                   # CHECK: timers are "disabled"
```

Installing is not enabling: do **not** `enable` or `start` a timer in this phase.

### 7. Rehearse the import against the production database (changes nothing)

Prepare a snapshot of the *current* shadow-state head and dry-run it. The dry run executes
every insert and the full reconciliation, then rolls back, so the database stays empty.

```bash
SNAP=$ROOT/import/shadow-state-rehearsal
git clone --branch shadow-state --single-branch <repository url> $SNAP
git -C $SNAP status --short                                  # CHECK: prints nothing
set -a; . $ROOT/env/dailydigest.env; set +a
$APP/.venv/bin/python -m daily_digest.shadow import-state --source-dir $SNAP --dry-run
```

**CHECK:** "WOULD import", the commit is the head you expect, the counts are plausible, and it
compared the Daily input of every completed day. Nothing else is needed from phase 1; do the
backup timer now if you like (`sudo systemctl enable --now dailydigest-backup.timer`, after a
manual `backup.sh --database-only` run succeeds), since an empty database is already worth a
dump.

### Go / no-go gate (before Phase 2)

**Any unticked box is NO-GO. Do not freeze Git until every one is ticked.**

- [ ] CI is green for the deploy commit: `Lint, types and tests` and `PostgreSQL 16 tests`, both
  configured as required checks on `main` (done by the owner in GitHub).
- [ ] **Off-host backup is in place** (mandatory: a backup on this VPS does not survive losing
  the VPS, its disk or the provider account):
  - [ ] an off-host destination has been **selected**, its credentials are held by the owner,
    and it is not on this host or this account;
  - [ ] a database + artefact pair has been taken (`backup.sh`; the database is still empty, so
    this proves the pipeline) and **copied there**;
  - [ ] the copy is **verified** (its checksums match the `.sha256` files, step 11);
  - [ ] the same copy will be repeated after every backup from now on (the backup timer only
    stages locally).
  The destination is a choice for the owner and nothing here implements it; but it must exist
  and have been exercised **before** cutover. Local backups alone are NO-GO.
- [ ] The `pg_hba.conf` isolation of step 4a is installed and its validations (a)-(c) passed.
- [ ] `health.sh --require-idle` prints `health: OK`; the units are installed and their timers
  are `disabled`; the production database is migrated and empty; the dry run of step 7 was
  clean.
- [ ] You can disable the GitHub workflow (`gh auth status` is logged in with rights on the
  repository) and you know which Daily dates must run by hand first (the missed-day rule,
  Phase 3).

## Phase 2 — Freeze Git, import, verify

### 8. Stop the Git schedule and freeze the final state

The order matters, and its purpose is explicit: **to make a last Git-backed mutation of
`shadow-state` impossible between the freeze and the PostgreSQL import.** Waiting for a run
and *then* disabling the schedule leaves a gap in which a new scheduled run can start. So the
schedule is disabled **first**, then proven idle, and only then is the final SHA read.

1. **Disable the schedule first:** GitHub → Actions → `Shadow run` → `⋯` → *Disable workflow*
   (or `gh workflow disable shadow.yml`). This is reversible, edits no file and does not touch
   `main`. It stops new scheduled starts; it does **not** stop a run already in progress.
2. **Confirm no Git-backed run is running or queued** (every count must be 0):
   ```bash
   for state in in_progress queued waiting requested pending; do
     printf '%-12s %s\n' "$state" "$(gh run list --workflow shadow.yml --status "$state" --json databaseId --jq length)"
   done
   ```
   A run that was already in progress finishes and pushes its commit: **wait for it** (do not
   cancel it), then repeat until every count is 0. Also confirm nobody is running a Git-backed
   command by hand (`ps aux | grep '[d]aily_digest.shadow'` shows nothing with `--runtime git`
   or a push remote, and no manual `workflow_dispatch` is pending).
3. **Record `FINAL_SHA`** from the authoritative branch, now that nothing can move it, and define
   the re-check you will use again below (define it again in any new shell):
   ```bash
   FINAL_SHA=$(git -C $APP ls-remote origin refs/heads/shadow-state | cut -f1)
   echo "FINAL_SHA=$FINAL_SHA"            # write this SHA down
   frozen() {  # succeeds only while shadow-state is still FINAL_SHA
     now=$(git -C $APP ls-remote origin refs/heads/shadow-state | cut -f1)
     if [ "$now" = "$FINAL_SHA" ]; then echo "frozen: shadow-state is still $FINAL_SHA"
     else echo "STOP: shadow-state is $now, not $FINAL_SHA"; return 1; fi
   }
   ```
4. **Prepare the source checkout from that exact SHA:**
   ```bash
   FINAL=$ROOT/import/shadow-state-final
   git clone --branch shadow-state --single-branch <repository url> $FINAL
   git -C $FINAL checkout --detach "$FINAL_SHA"
   test "$(git -C $FINAL rev-parse HEAD)" = "$FINAL_SHA" && echo "the checkout is FINAL_SHA"
   git -C $FINAL status --short            # CHECK: prints nothing
   git -C $FINAL log -1 --format=%s        # the last run outcome
   frozen                                  # re-check a minute later
   ```
   `shadow-state` is from now on historical evidence: never written again, never deleted.
5. **Re-check the freeze at the two moments that matter**, by running `frozen`: **immediately
   before the production import (step 9)** and **immediately before the first PostgreSQL-backed
   live Daily (step 12)**. If it ever prints `STOP`, a Git-backed state change happened after the
   freeze: do not import, or do not run, and go to "Rollback, before any PostgreSQL-backed live
   run".
6. Independent counts from the source, to compare with the import:
   ```bash
   wc -l < $FINAL/state/story_ledger.jsonl      # stories
   ls $FINAL/shadow_runs | wc -l                # runs
   ls $FINAL/runs | wc -l                       # domain runs
   find $FINAL/digests -name '*_digest.json' | wc -l   # digests
   ```

### 9. The final import

```bash
frozen                                                  # CHECK: "frozen: ..." (step 8, item 5); on STOP, do not import
set -a; . $ROOT/env/dailydigest.env; set +a
SHADOW="$APP/.venv/bin/python -m daily_digest.shadow"
$SHADOW import-state --source-dir $FINAL --dry-run      # CHECK: WOULD import; commit == FINAL_SHA
$SHADOW import-state --source-dir $FINAL                # executes, in one transaction
$SHADOW verify-import --source-dir $FINAL               # CHECK: holds exactly the source's logical state
```

**CHECKS:**

- The source line names `FINAL_SHA` and a tree; the fingerprint is the same in the dry run and
  the import (it is also in `dailydigest.imports.checksums`).
- The printed counts equal the independent counts from step 8, item 6 (`stories`, `runs`, `domain_runs`,
  `digests`), and the printed version equals the number of imported outcomes.
- It says it compared the Daily input of every completed day and the Weekly input of every week
  with a completed day, equal on both sides. (It is the *current* input, not a replay of every
  historical packet; `database.md` says exactly what that means.)
- `psql` as the runtime login: `SELECT * FROM dailydigest.runtime_state;` shows the version,
  `ledger_version` and `last_run_id` (the last imported run); `SELECT count(*) FROM
  dailydigest.provider_calls;` is `0` (no historical telemetry is fabricated).
- **Every imported window is settled, with no provider built:** for the last imported run date
  `D_LAST` and one or two earlier ones, run
  ```bash
  $SHADOW daily --runtime postgres --state-dir $ROOT/artifacts --date <D>
  ```
  and expect `ALREADY_COMPLETED` (exit 0), the version unchanged, `provider_calls` still `0`.

If any check fails: **stop**. The import is all-or-nothing, so a failed import left the database
empty; see "Rollback, before any PostgreSQL run".

### 10. Transfer the artefacts

The importer indexed the files under their original relative paths; copy the three trees into the
stable root unchanged. Dry run first:

```bash
rsync -a --dry-run --itemize-changes $FINAL/runs $FINAL/digests $FINAL/shadow_runs $ROOT/artifacts/ | tail -5
rsync -a $FINAL/runs $FINAL/digests $FINAL/shadow_runs $ROOT/artifacts/
```

**CHECK — the index matches the files** (read-only; any line that is not `OK` is a problem):

```bash
psql "$DAILYDIGEST_RUNTIME_DATABASE_URL" -At -F ' ' -c \
  "SELECT sha256, relative_path FROM dailydigest.artifacts WHERE deleted_at IS NULL" |
  while read -r sum path; do echo "$sum  $ROOT/artifacts/$path"; done | sha256sum --check --quiet \
  && echo "artefacts match the index"
```

### 11. The pre-run backup — the last point where "rollback" is a restore

```bash
set -a; . $ROOT/env/backup.env; set +a
$APP/deploy/scripts/backup.sh                            # CHECK: a .dump and a .tar.gz are printed
```

**Copy this pair off the VPS and verify the copy. This is a gate: do not start step 12 without
it.** This pair is the rollback point immediately before PostgreSQL diverges from Git, and a copy
that exists only on this disk is not a rollback point if the disk is the problem. The destination
is the one selected at the go/no-go gate (nothing here implements it; the design stays
provider-neutral: local staged backup, then a verified off-host copy, encrypted before it leaves
if the destination is not yours alone):

```bash
rsync -a --chmod=D700,F600 $ROOT/backups/ <off-host destination>/      # or the destination's own tool
# verify AT the destination (over ssh, or with its own tooling): both checksums must pass
( cd <destination dir>/db        && sha256sum --check <name>.dump.sha256 )
( cd <destination dir>/artifacts && sha256sum --check <name>.tar.gz.sha256 )
```

**CHECK:** both report `OK`, and the sizes there equal the sizes here (`ls -l`). Record the pair's
name and where the verified copy lives.

Do the restore rehearsal from `backup_restore.md` against this pair now, once, before the first
live run. Re-run `health.sh --require-idle` (CHECK: `health: OK`).

## Phase 3 — The first controlled live Daily (manual; timers still disabled)

**Authority changes here.** Until the first PostgreSQL-backed Daily *commits* (step 12), the
Git runtime is the authority and PostgreSQL holds only a copy of frozen state. From that commit,
PostgreSQL is the authority and Git is history.

**The missed-day rule.** A dateless Daily runs *today* (Asia/Dubai) and reports yesterday. A
missing earlier day does **not** block it (only a `BLOCKED` day blocks later work), and once a
later day has completed, every earlier run date that never completed is **out of order**
(`FAILED_CONFIG`): it can no longer be run, only abandoned (`resolve --abandon`,
`shadow_runbook.md`). Therefore:

> If one or more Daily windows are missing, run them by hand with
> `--date YYYY-MM-DD`, **in chronological order, BEFORE allowing any later day to complete**
> (each is a real, paid run), or deliberately abandon them.

The next Daily due is the run date after the last imported completed day. If the schedule has
been off for longer than that (the freeze lasted past 05:00 of a later day), work out the missing
run dates now: compare the last imported run date (`status`) with `TZ=Asia/Dubai date +%F`.

### 12. Run it

First: `frozen` (step 8, item 5; **CHECK:** still `FINAL_SHA`), and `health.sh --require-idle`.
Then:

- **If today's run date (Asia/Dubai) is exactly the next Daily due**, run it through the unit,
  so the production invocation path (environment file, sandbox, journald) is the one tested.
  The unit is dateless: it runs *today*, and nothing else.
- **Otherwise do not start the unit.** Run each missing date by hand, in order, first (command
  below), and use the unit only once today is the next date due. A dateless unit started while
  earlier dates are missing completes today and turns those dates into abandon-only.

```bash
sudo systemctl start dailydigest-daily.service           # blocks until the run ends
systemctl status dailydigest-daily.service --no-pager
journalctl -u dailydigest-daily.service --since "-3h" --no-pager | tail -60
```

(`--date YYYY-MM-DD` is not available through the unit; for a specific date run the same
command by hand: `set -a; . $ROOT/env/dailydigest.env; set +a; $SHADOW daily --runtime postgres
--state-dir $ROOT/artifacts --date <D>`.)

Read the outcome: exit 0 `COMPLETED` is the goal. Anything else: **do not rerun reflexively**;
read the journal and `shadow_runbook.md`, section 4. Exit 7 may be an UNCERTAIN commit: run
`status` before anything else (`database.md`, "An uncertain commit").

### 13. Inspect it (everything below is read-only, as the runtime login)

```bash
set -a; . $ROOT/env/dailydigest.env; set +a
psql "$DAILYDIGEST_RUNTIME_DATABASE_URL"
```

```sql
-- the newest run (created last), kept as :run for the queries below
SELECT run_id AS run FROM dailydigest.runs ORDER BY created_at DESC LIMIT 1 \gset

-- the outcome and the version row (the version moved by exactly 1; last_run_id is the new run)
SELECT * FROM dailydigest.runtime_state;
SELECT run_id, status, resolution FROM dailydigest.runs WHERE run_id = :'run';
SELECT run_id, number, outcome, error, started_at, finished_at
FROM dailydigest.run_attempts WHERE run_id = :'run' ORDER BY number;

-- the seven domain runs of the attempt, in order, with their counts
SELECT attempt_number, position, domain, preflight, queries, search_results, candidates, groups,
       created, updated
FROM dailydigest.domain_runs WHERE run_id = :'run' ORDER BY attempt_number DESC, position;

-- Story mutations: verdicts by plan, and the stories and milestones this run produced
SELECT plan_action, count(*) FROM dailydigest.verified_developments WHERE run_id = :'run' GROUP BY 1;
SELECT count(*) AS stories_created FROM dailydigest.stories WHERE created_run_id = :'run';
SELECT count(*) AS milestones_added FROM dailydigest.verified_developments
WHERE run_id = :'run' AND applied_milestone_id IS NOT NULL;
-- these must equal the run's own summary:
SELECT summary->>'ledger_created' AS created, summary->>'ledger_updated' AS updated
FROM dailydigest.runs WHERE run_id = :'run';

-- the digest
SELECT digest_id, status, item_count, writer_model, generated_at FROM dailydigest.digests WHERE run_id = :'run';

-- telemetry: rows, success, retries, priced and unpriced, estimated cost (list price, an estimate)
SELECT count(*) AS calls, count(*) FILTER (WHERE success) AS ok,
       count(*) FILTER (WHERE retry_number > 0) AS retries,
       count(*) FILTER (WHERE estimated_cost_usd IS NULL) AS unpriced,
       sum(estimated_cost_usd) AS estimated_usd
FROM dailydigest.provider_calls WHERE run_id = :'run';
SELECT provider, stage, count(*), sum(estimated_cost_usd) FROM dailydigest.provider_calls
WHERE run_id = :'run' GROUP BY 1, 2 ORDER BY 1, 2;

-- the OpenAI service tier actually served (next section)
SELECT provider, model, service_tier, count(*) AS calls,
       count(*) FILTER (WHERE estimated_cost_usd IS NULL) AS unpriced
FROM dailydigest.provider_calls GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;

-- sessions and the lock: after the run, none of its sessions remain and nothing holds the lock
SELECT pid, application_name, state FROM pg_stat_activity
WHERE datname = current_database() AND application_name LIKE 'daily-digest-%';
SELECT count(*) AS lock_holders FROM pg_locks
WHERE locktype = 'advisory' AND granted AND classid = 1145328245 AND objid = 1853122925;
```

And from the journal, the **telemetry failure count** (it must be zero; a "disabled" line means
some calls went unrecorded, which never affects the run but breaks the cost picture):

```bash
journalctl -u dailydigest-daily.service --since "-3h" | grep -cE "telemetry (disabled|lost)"
```

**CHECKS:** exactly one new run, attempt and seven domain runs; the version rose by one and
`ledger_version` with it only if the run changed stories; the created and updated counts equal the
summary's; one digest row for the run (and the Markdown under `$ROOT/artifacts/digests/daily/`);
`provider_calls` has rows with `success` mostly true; the telemetry failure count is 0; no
`daily-digest-*` session remains and the lock has no holder; `health.sh --require-idle` passes;
`$SHADOW status --state-dir $ROOT/artifacts --runtime postgres` lists the new run `COMPLETED`.
Read the new `review.md` (under `reviews/`) as in M9B.

### 14. The service-tier check

Pricing prices a response only when its `service_tier` matches a configured entry (`default`,
`config/pricing.yaml`). The provider requests are **deliberately unchanged**: no tier is forced.
After the first real run, read the service-tier query above:

- **`service_tier = default` and `unpriced = 0`** (Brave rows are priced per request): the
  configuration matches what OpenAI served. Cost estimates are populated. Continue.
- **Any other tier** (`flex`, `priority`, `auto`, empty) **or unexpectedly unpriced rows**: do
  **not** change provider behaviour and do not edit an existing price entry. The estimates are
  NULL, not wrong, and the run is unaffected. Stop before automation and review (ADR-0032): is
  the served tier acceptable, does a new price entry (a later `effective_from`) cover it, or
  should a request tier be set in a separate, reviewed change? Timers wait for that decision.

## Phase 4 — Timers (staged)

Enable only after step 13 is clean and the service-tier decision (step 14) is made. **There must
be exactly one scheduler**: confirm the GitHub `Shadow run` workflow is still disabled.

### 15. Enable, in this order

```bash
sudo systemctl enable --now dailydigest-backup.timer     # first, if not already
sudo systemctl enable --now dailydigest-daily.timer
systemctl list-timers 'dailydigest-*' --no-pager
```

**CHECK:** the Daily timer's `NEXT` is the coming 05:00 Asia/Dubai (01:00 UTC on a UTC host);
`systemctl is-enabled dailydigest-weekly.timer` is `disabled`.

### 16. Watch the first week; the Weekly last

- Each morning: `systemctl status dailydigest-daily.service`, the journal's last lines, and
  `health.sh`. A failed unit is not retried by systemd: read it, then decide.
- Keep the **Weekly timer disabled** until the Daily timer has produced a clean run on several
  consecutive days. Before the first Sunday, run the Weekly once by hand
  (`$SHADOW weekly --runtime postgres --state-dir $ROOT/artifacts`, or `--week-ending`), inspect
  it as in step 13 (a `WAITING_ON_DAILY`, exit 8, is a clean no-op if the week is not settled),
  and only then `sudo systemctl enable --now dailydigest-weekly.timer`.
- Prune nothing and delete nothing in the first weeks. After the first month, do the quarterly
  restore drill (`backup_restore.md`).

## Rollback

### Triggers

Stop and consider rollback on: the importer or its equivalence check failing; `verify-import`
disagreeing; the artefact index not matching the files; the first live Daily failing to persist
or leaving unexpected Story mutations (counts that do not match the summary, a story changed
that should not have been); telemetry or database instability (repeated disconnects, a
telemetry "disabled" line, sessions left behind); an unresolved commit ambiguity (an UNCERTAIN
exit 7 that `status` cannot settle); an artefact path problem.

### Before any PostgreSQL-backed live run (phases 1–2, steps 1–11)

Nothing authoritative has been consumed. Rollback is:

1. **Do not enable any timer.** Leave the units installed but disabled (or remove them:
   `sudo rm /etc/systemd/system/dailydigest-*` and `sudo systemctl daemon-reload`).
2. If the Git schedule was disabled in step 8, **re-enable it** (GitHub → Actions → `Shadow
   run` → *Enable workflow*). The Git runtime resumes from `shadow-state` exactly where it was;
   it was never written to. **Mind the missed-day rule on the Git runtime too:** its scheduled
   Daily is dateless as well, and while the schedule was off, run dates may have been missed. Run
   each missing date by hand (`Shadow run` → `kind: daily`, `date: YYYY-MM-DD`) in chronological
   order *before* the next scheduled run, or the first scheduled run completes today and those
   dates become abandon-only.
3. The production database may be left as it is, or emptied for a clean retry. Because it holds
   no live state yet, the only supported way to empty it is to drop and recreate it **before
   the first live PostgreSQL run and not after**: `sudo -u postgres dropdb dailydigest_prod`,
   then repeat step 3 (the SQL creates the database; the roles already exist, so run only its
   `CREATE DATABASE`/`REVOKE`/`GRANT` part, or drop the roles as well). The importer itself
   never clears a database.
4. A later retry starts from step 7 with the then-current `shadow-state`: the Git runtime will
   have moved on, so the final snapshot must be taken again.

### After the first PostgreSQL live run: Git and PostgreSQL have diverged

The first PostgreSQL Daily created canonical state (a run, stories, a digest) that Git does not
have. From that commit PostgreSQL is the only authority and `shadow-state` is frozen history.

> **The default stance after divergence is STOP AND DIAGNOSE, not "switch Git back on".**
> Do **not** re-enable the GitHub schedule, do not "carry on" on Git, and do not run both. There
> is **no reverse importer, no dual-write and no automatic PostgreSQL → Git synchronisation**,
> and none will be improvised. Going back to Git is a data-authority decision for the owner,
> never a reflex.

1. **Stop and disable PostgreSQL automation:**
   `sudo systemctl stop dailydigest-daily.timer dailydigest-weekly.timer` and `sudo systemctl
   disable dailydigest-daily.timer dailydigest-weekly.timer` (and stop a running service only if
   it is clearly stuck: a killed run leaves no partial state).
2. **Preserve everything:** the database, the artefact root, the journal
   (`journalctl -u 'dailydigest-*' > $ROOT/logs/journal-<date>.txt`) and a **fresh backup**
   (`backup.sh`, even of a bad state, copied off-host and verified like step 11). Preserve
   `shadow-state` and its mirror untouched.
3. **Diagnose** with `status`, the queries in step 13 and the journal. Many failures (a failed
   attempt, a blocked day, a provider error) need no rollback at all: a failed or blocked attempt
   persists control state only, never stories, and the day is rerun after the cause is fixed
   (`shadow_runbook.md`).
4. **If, and only if, the run must be undone and PostgreSQL stays the authority:** restore the
   pre-run backup (step 11) as a disaster-recovery restore (`backup_restore.md`, "A real
   recovery"), which discards everything written after it, then re-run the lost days by hand
   (`--date`, in chronological order), and re-enable the timers once `health.sh` and a clean
   manual run agree.
5. **Only if the owner explicitly decides to revert the authority to Git** (a deliberate,
   one-way decision, not a recovery step), all of the following, in this order, and the GitHub
   schedule stays disabled until the last:
   1. **Determine which PostgreSQL-only Daily windows exist** (they exist nowhere in Git):
      ```sql
      SELECT run_id, status FROM dailydigest.runs
      WHERE created_at > (SELECT max(finished_at) FROM dailydigest.imports) ORDER BY run_id;
      ```
   2. **Decide, window by window, whether each is deliberately discarded or reconstructed.**
   3. **If reconstructing on Git**, execute each required Daily window **manually and in
      chronological order** (`Shadow run` → `kind: daily`, `date: YYYY-MM-DD`; real, paid runs
      whose results will differ from PostgreSQL's) **before** the Git schedule is enabled. A
      window to be discarded is closed with `resolve --abandon`.
   4. **Verify the resulting Story and runtime state** on the Git runtime (`status`, the ledger,
      the digests) and confirm the PostgreSQL timers are still disabled.
   5. **Record the authority-transition decision** in an ADR amendment: when, why, which
      windows were discarded or rebuilt, and where the PostgreSQL database and artefacts are
      preserved as evidence.
   6. **Only then re-enable the Git schedule.**
6. **Never** copy PostgreSQL state back into `shadow-state`, run the importer against a
   non-empty database, or let two schedulers write at once.
