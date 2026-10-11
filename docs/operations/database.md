# PostgreSQL foundation (V2, ADR-0031)

**Status: the foundation, the runtime store and provider-call telemetry exist, and the shadow
command can run against PostgreSQL when asked (`--runtime postgres`).** The live, scheduled
runtime is still the JSONL Story Ledger and the Git `shadow-state` branch (M9B), which is the
default and never touches a database. A Git/file state can be **imported** into an empty
PostgreSQL runtime database and proved logically equivalent (`import-state`,
`verify-import`); that is not a cutover. There is no production or shadow database, no
scheduled PostgreSQL run and no cutover. This page describes only what is built:
connections, migrations, the initial schema and its privileges, the runtime store, running a
command against PostgreSQL, importing Git state, provider-call telemetry, and the tests.

Operations: [`vps_production.md`](vps_production.md) (layout, roles, units, health, CI),
[`backup_restore.md`](backup_restore.md) and [`cutover.md`](cutover.md), all prepared and none run.

Design: [`../DATABASE_RUNTIME_ARCHITECTURE_V2.md`](../DATABASE_RUNTIME_ARCHITECTURE_V2.md)
(section 11 is the schema), [ADR-0031](../decisions/0031-v2-postgresql-vps-runtime-persistence.md)
and, for telemetry, [ADR-0032](../decisions/0032-provider-call-telemetry-and-cost-accounting.md).

## What exists

```text
src/daily_digest/db/
  connection.py   connect(dsn): one autocommit connection, no pool
  runner.py       discover / check / status / migrate
  __main__.py     python -m daily_digest.db {status,migrate}
  migrations/
    0001_initial_schema.sql
    0002_provider_call_telemetry.sql
  stories.py      a Story as rows, and the net change between two ledgers (pure)
  telemetry.py    PostgresTelemetrySink: provider-call rows on their own connection (ADR-0032)

src/daily_digest/shadow/
  postgres.py     PostgresRuntimeStore: the lock, the snapshot, the one commit (SQL)
  rows.py         objects <-> table rows, and what a commit writes (pure)
  outcome.py      RunOutcome: what an attempt hands a database store (pure)
  importer.py     a Git/file state read, validated and turned into rows (pure)
  equivalence.py  logical equivalence of two states, and their Daily/Weekly inputs (pure)
  import_postgres.py   the import's SQL: one transaction, reconciled before commit

src/daily_digest/telemetry/        provider-call telemetry (ADR-0032), non-authoritative
  context.py      the command, domain and logical-call scopes (contextvars)
  client.py       TelemetryClient: an httpx.Client that records every actual request
  observe.py      one request/response read into an Observation, per provider
  pricing.py      the estimated cost, as a Decimal snapshot (pure)
  records.py      Observation and ProviderCallRecord (the provider_calls row)
  sink.py         the TelemetrySink protocol and the no-op sink

config/pricing.yaml                estimated list prices, versioned in Git
```

## The dependency

`psycopg[binary]>=3.2`: Psycopg 3, synchronous, no ORM, no pool.

- **Psycopg 3, not 2:** the maintained driver, with real server-side transactions and
  typed parameters; `conn.transaction()` is the transaction boundary the design needs.
- **`[binary]`:** the wheel bundles its own libpq, so `pip install -e ".[dev]"` works the
  same on a developer machine, on GitHub Actions and on the VPS, with no compiler and no
  `libpq-dev`. The pure-Python package would import-fail anywhere libpq is missing, which
  would break the whole default test suite (the package is imported by it).
- **Trade-off:** the bundled libpq is not patched by `apt`. If that matters on the VPS,
  switch to `psycopg[c]` (system libpq) in `pyproject.toml`: the code uses only the public
  API, so nothing else changes.
- **Floor `>=3.2`**, no upper bound, as for the other dependencies.

## Connecting

A caller supplies the DSN. The code holds no host, database name, role or password and
reads no credential file; libpq finds the password itself (`~/.pgpass`, `PGPASSWORD`).

```python
from daily_digest.db import connect, migrate, status

with connect("postgresql://dailydigest_migrate@127.0.0.1:5432/dailydigest_dev") as conn:
    migrate(conn)
```

Connections are **autocommit**: a transaction exists only inside `with conn.transaction():`,
so a held connection (the future lock session) is never `idle in transaction`.

## Migrations

One file per migration, `NNNN_short_name.sql`, in `src/daily_digest/db/migrations/`,
numbered `0001`, `0002`, ... without gaps. The number is the order and the identity.

- Each migration runs in **its own transaction** with the row that records it in
  `dailydigest.schema_migrations`: applied and recorded, or neither.
- The sha256 of each applied file is recorded. A file that is later **edited, renamed or
  removed** is refused (`MigrationError`); a change is a new migration.
- A migration numbered below one already applied is refused (out of order).
- Each migration takes an `EXCLUSIVE` lock on `schema_migrations`, so two runners cannot
  apply the same one twice.
- **One migrator at a time.** Migrating is a manual, deployment-time step. Two
  *first-ever* runs racing to create the schema can collide on `CREATE SCHEMA` (the loser
  gets an error and a rerun succeeds); no lock is added for a race the operating model
  does not have.
- **An autocommit connection with no transaction open** (`connect()` gives one). The
  runner owns its transactions, one per migration, so it refuses (`MigrationError`,
  before any work) a connection that is not autocommit or is already inside a
  transaction. It never joins or commits a transaction it did not start.
- **Line endings.** The checksum is over the file's raw bytes, so `.gitattributes`
  keeps `*.sql` on LF in every checkout, and a test refuses a CR in a shipped file.
- **The bootstrap is frozen.** `schema_migrations` is created by the runner
  (`CREATE ... IF NOT EXISTS`), not by a numbered migration. Editing that text would not
  change an existing database, so it is pinned by a test; changing the table needs a
  deliberate plan.
- Re-running an up-to-date database applies nothing.
- No down-migrations (no ADR asks for them): fix forward, or restore a backup.
- SQL must run in a transaction (no `CREATE INDEX CONCURRENTLY`) and name its schema
  (`dailydigest.stories`), so a wrong `search_path` cannot misplace an object.

Run them with the **migration role** (it owns the schema); `status` only reads, so the
runtime role can run it:

```bash
export DAILYDIGEST_DATABASE_URL=postgresql://dailydigest_migrate@127.0.0.1:5432/dailydigest_dev
python -m daily_digest.db status
python -m daily_digest.db migrate
```

`--dsn` overrides the variable. The DSN is never printed. The databases and roles
themselves are created by the operator, not by this code.

## The initial schema

All objects are in the `dailydigest` schema, owned by the migration role. Tables:
`runtime_state`, `runs`, `run_attempts`, `domain_runs`, `stories`, `story_milestones`,
`story_sources`, `verified_developments`, `collision_decisions`, `duplicate_adjudications`,
`digests`, `artifacts`, `imports`, `schema_migrations`.

- **No cycle in the foreign keys.** `digests.run_id` is `UNIQUE NOT NULL` and the only
  run/digest relationship; `runs` has no digest column. Every completed run has one
  digest (a quiet day's is the LOW_NEWS one); no other run has any.
- **Explicit provenance, with one authority.** `verified_developments.applied_event_id`
  and `applied_milestone_id` link a verdict to the story and milestone it created or
  updated, through one foreign key to `story_milestones (event_id, milestone_id)`: a
  verdict cannot name another story's milestone. A constraint ties each plan action to
  what it must have applied, and a verdict that changed nothing (NONE, whatever its
  decision) names neither. A milestone carries no pointer back to its verdict.
- **A verdict has no domain of its own.** The domain is `domain_runs.domain`.
- **Domain order is stored.** `domain_runs.position` is the domain's place in the order
  the attempt ran them, unique per attempt.
- **Windows are whole local calendar days in the run's timezone.** `runs_window_length`
  validates local calendar boundaries, as `daily_window` and `weekly_window` build them:
  - **Both ends are local day boundaries:** local 00:00, or, where a clock change skips
    local midnight (America/Santiago, Asia/Beirut), the instant that midnight resolves to.
    An ambiguous midnight (America/Havana) reads 00:00 either way.
  - **A Daily covers exactly 1 local calendar date and a Weekly exactly 7.**
  - **Elapsed time varies:** a Daily is legitimately 23, 24 or 25 elapsed hours around a
    clock change, and a Weekly 7 days less or plus an hour. So duration is not the rule.
  - **A noon-to-noon or otherwise shifted window is refused.** The date difference alone
    would accept it, which is why the boundary check is part of the rule.
  - **Legacy names are not supported configuration.** PostgreSQL reads `CET`, `EET`,
    `MET` and `WET` as fixed offsets, where Python applies daylight saving, so the two
    cannot always agree. Configure a region name such as `Europe/Paris`, never `CET`.
    (There is no application allowlist; the schema does not special-case them.)
- **Attempts.** `run_attempts.outcome` is exactly what the shadow runtime persists
  (`COMPLETED`, `BLOCKED_COLLISION`, `FAILED_PROVIDER`, `FAILED_VALIDATION`,
  `FAILED_PIPELINE`); a refusal, wait or no-op records none. Artefacts belong to an
  attempt (`artifacts_attempt_fk`).
- **The duplicate cache is insert-only**, keyed `(fingerprint, model, prompt_sha256)`: a
  decision is reused only for the same model and prompt, and asking under another adds a
  row. The runtime role cannot update it. (The Git/file cache is unchanged.)
- **`stories.current_status` is not the lifecycle** (ADR-0026): the lifecycle is the
  latest milestone's decision. It is shown as context, and `update_state(status=)`
  can technically change it, but no production code does. It is kept for fidelity.
- **An occurrence date may be NULL** (ADR-0012).
- **Failed and blocked attempts' verdict files stay files:** `verified_developments` holds
  only COMPLETED runs' verdicts. Their `domain_runs` rows (with the collision pairs a
  person decides on) are recorded.

## The runtime version

`runtime_state` is one row, the compare-and-swap target:

- `version` is the monotonically increasing version of committed runtime state. Every
  committed outcome (completed, blocked, failed, abandon, allow-distinct) moves it by one,
  with `UPDATE ... WHERE version = <base>`; zero rows updated means another commit won.
- `ledger_version` is the value of `version` at the most recent committed transaction
  that **changed Story state**. A commit that changes stories sets it to the version it
  writes; any other commit (a failed attempt, a weekly, a decision) leaves it. So
  `ledger_version <= version` always, and an unchanged ledger is an unchanged
  `ledger_version`: the weekly's "no ledger changed" check, and the value
  `runs.ledger_version_before/after` record.
- It is a counter, not a checksum. The `RuntimeStore.ledger_version()` token stays opaque
  (the file layouts keep returning a sha256); a PostgreSQL store will return this value
  as a string. A run imported from the Git shadow state has no counter before or after
  (NULL), and keeps its checksums in `imports.checksums`.

## Reading verdicts back

Weekly reads the verdicts of every completed daily in the order the file layout does:
the runs as the caller lists them, then each attempt's domains in the order they ran,
then verification order. The order is stored, never inferred from a domain name, a
timestamp or an enum:

```sql
SELECT v.candidate_id, v.payload
FROM unnest(%(run_ids)s::text[]) WITH ORDINALITY AS wanted(run_id, n)
JOIN dailydigest.verified_developments v ON v.run_id = wanted.run_id
JOIN dailydigest.domain_runs d
  ON d.research_run_id = v.research_run_id AND d.run_id = v.run_id
ORDER BY wanted.n, d.attempt_number, d.position, v.ordinal
```

A domain is `d.domain`. Verdict rows exist only for a completed attempt, so
`d.attempt_number` only keeps the order total. The tests write the rows in shuffled
physical order, with the clock running backwards, and read them back in this order.

## Privileges

| | migration role (`dailydigest_migrate`) | runtime role (`dailydigest_app`) |
|---|---|---|
| owns the schema and tables | yes | **no** |
| create, alter, drop, truncate | yes | **no** |
| `runs`, `stories` | all | `SELECT, INSERT, UPDATE` |
| `runtime_state` (the version row) | all | `SELECT, UPDATE` |
| history and records (milestones, sources, attempts, domain runs, verdicts, decisions, the duplicate cache, digests, artifacts, imports) | all | `SELECT, INSERT` (append-only) |
| `schema_migrations` | all | `SELECT` |
| `DELETE` on anything | yes | **never** |

Nothing needs a sequence: the two identity columns (`artifacts`, `imports`) draw from
their sequences with no grant on them, and a test asserts the runtime role holds none.
The `runtime_state` row is seeded by the migration, so the runtime role cannot insert it.
`imports` is runtime-writeable (insert only); which role writes imports is decided with the
import tool.

Grants are explicit in `0001_initial_schema.sql`: no `ALL PRIVILEGES`, no default
privileges, nothing for `PUBLIC`. A new table needs its own grant in its own migration;
`tests/test_postgres_schema.py` fails until it has an entry in the expected-grants table.

## Roles

`dailydigest_app` is the cluster-wide **privilege role**: the one that holds the runtime
grants. Migration 0001 names it literally because a migration is immutable text, and no
templating is used. It is created by the operator, like `dailydigest_migrate`.

Roles are cluster-wide, and a role that may connect to every database could reach a mode
it should not. So a deployment should not log in as `dailydigest_app` itself:

- give each environment its own **LOGIN role** (for example one for shadow and one for
  production) that is a **member** of `dailydigest_app`;
- grant `CONNECT` on a database only to the login role that belongs to it, and revoke
  `CONNECT` and `TEMP` from `PUBLIC` on each database;
- keep the databases separate (ADR-0031): a DSN then cannot reach another mode (subject to the
  caveat below, which `pg_hba.conf` closes).

**A caveat that `CONNECT` and `PUBLIC` cannot fix.** On a server where `dailydigest_app` is
itself a LOGIN role with `CONNECT` on other databases (this VPS: `dailydigest_dev` and
`dailydigest_test`), every member inherits that `CONNECT` and the runtime privileges there, and
revoking `PUBLIC` does not change it. The production logins are therefore confined with
`pg_hba.conf` `reject` rules, a required cutover step
([`vps_production.md`](vps_production.md), "Required `pg_hba.conf` isolation").

Nothing in the repository creates these roles or databases. The development and test
logins that exist today remain usable for development and for `dailydigest_test`.

## The PostgreSQL runtime store

`shadow.postgres.PostgresRuntimeStore(dsn, root)` satisfies the same `RuntimeStore` contract
as the Git and local stores, so the orchestrator cannot tell them apart. **It is not
selectable from the command line yet.** `root` is where the run's artefact files go;
PostgreSQL, not those files, is the authority for every later decision.

```python
with PostgresRuntimeStore(dsn, root) as store:  # closing releases the lock
    run_daily(context(store, ...), providers)
```

**One unit of work is one state-changing command:**

1. **`verify()` takes the global advisory lock**, then reads the committed version,
   stories, run records and reviewed decisions in one short `REPEATABLE READ` read-only
   transaction, and closes it. It returns the version as the base.
2. **The pipeline runs against memory.** The stories are a snapshot in a
   `MemoryLedgerBackend`; `stage_ledger` copies it, the run mutates the copy, and
   `promote_staged_ledger` only marks it as *the stories the commit will write*.
   `save_record` and `save_decision` hold what they are given. Nothing is written.
3. **`persist(..., outcome=)` opens one short transaction**, compares and advances the
   version, writes the whole outcome, and commits.

**The advisory lock.**

- One key for every state-changing command: `pg_try_advisory_lock(0x444452756E74696D)`
  (the bytes `DDRuntim`; pinned by a test). Advisory locks are per database, so the shadow
  and production databases each have their own.
- It is taken in `verify()`, before any refusal check and before any provider exists, and
  held for the command. It is a *session* lock: it is released by `close()` and
  automatically when the connection ends, however it ends.
- A busy lock raises `RuntimeBusyError`; the orchestrator reports `FAILED_STATE_PERSISTENCE`
  with that message, creates no provider and writes nothing. It never waits.
- **No transaction is ever open while it is held.** The connection is autocommit, so
  between statements it is idle - through every Brave, Luna and Sol call. A connection that
  held the lock and was lost is never reopened: the unit of work is void and cannot write.
- Read-only use (`records()`, `stories()`) does not need the lock.

**Compare-and-swap.** `persist` runs
`UPDATE runtime_state SET version = version + 1, ledger_version = CASE WHEN <stories changed>
THEN version + 1 ELSE ledger_version END WHERE id = 1 AND version = <base> RETURNING ...`.
No row means another commit moved the version: the transaction rolls back, nothing is
written, and `StateConflictError` is raised. `version` moves for every durable outcome;
`ledger_version` only when the committed stories changed. The `RuntimeStore` token is the
number as text; between `promote_staged_ledger` and `persist` it is the version the commit
will give (`base + 1`) if the stories differ, else the committed one.

**What the one transaction writes**, parents first so no foreign key is deferred: the
compare-and-swap; `runs` (a new window, or the retry of one, updated in place);
`run_attempts` (only attempts the database does not have); `domain_runs`; the stories
(`stories`, `story_milestones`, `story_sources`: only what is beyond what is stored); the
verdicts with their explicit applied story and milestone; the digest; the artefact index;
the reviewed collision decisions; `runtime_state.last_run_id`.

**`last_run_id`** is a pointer, not an authority: no decision reads it. It names the run of
the most recent commit that **added a run attempt**, whatever the attempt's outcome. So a
COMPLETED, FAILED or BLOCKED Daily or Weekly attempt sets it (an attempt occurred), and a
commit that adds none leaves it alone: `abandon` (including a day that never ran, which
stores a run with no attempt) and `allow-distinct` (a decision). `ALREADY_COMPLETED` makes
no commit at all. `stories.created_run_id` and `stories.last_run_id` are the COMPLETED Daily
that created, and that last changed, the story. Migration 0001 carries no SQL comment for
the column and, being applied, is not edited; this paragraph is the definition.

**Outcome construction.** A store with `wants_outcome` is handed a `RunOutcome` built
before anything is saved. If the facts cannot be assembled (the outcome model refuses an
inconsistent pipeline result) the command returns `FAILED_STATE_PERSISTENCE`: the record
is not saved, `persist` is not called, nothing is durable, and closing the store releases
the lock. Only a `ValueError` (which includes validation errors) is turned into that
result; a file store never builds an outcome, so it cannot be affected.

**A commit the client never heard about.** If COMMIT succeeds and the connection then
fails, that command reports `FAILED_STATE_PERSISTENCE` although everything is durable. The
database, not the command, is the authority: rerunning the same window finds the run
COMPLETED and returns `ALREADY_COMPLETED` with no provider built and no write. (Wording
for this case is deferred to the CLI; `status` is how to check.)

| Outcome | Run, attempt, domain runs | Stories | Verdicts | Digest | `version` | `ledger_version` |
|---|---|---|---|---|---|---|
| Daily COMPLETED | written | written | written | written | +1 | = new version, if stories changed |
| Weekly COMPLETED | run, attempt | never | none | written | +1 | unchanged |
| BLOCKED / FAILED | written (collision pairs included) | **never** | **never** | **never** | +1 | unchanged |
| ABANDONED, ALLOW_DISTINCT | run row / decision | never | none | none | +1 | unchanged |
| ALREADY_COMPLETED | nothing | nothing | nothing | nothing | unchanged | unchanged |

`ALREADY_COMPLETED` is decided before any provider is built, from the records read at
`verify()`, so it costs no call and writes nothing. A completed status cannot become visible
without its digest, verdicts and stories: they commit together or not at all, and
`plan_persist` refuses a COMPLETED attempt that lacks its digest, a non-COMPLETED one that
carries verdicts, a digest or story changes, or a verdict naming a milestone that is not
in the stories it claims.

**The cache is the one exception.** A duplicate-adjudication decision is kept the moment it
is made - one autocommit `INSERT ... ON CONFLICT DO NOTHING` on the store's connection - so
it survives a run that later fails. `get` needs the fingerprint, the model and the prompt;
nothing is ever updated; an errored decision is never cached. The file caches keep one
decision per fingerprint.

**No filesystem authority.** The store reads no `record.json`, `verification_results.jsonl`,
`mutation_preflight.json`, ledger file or digest file. Artefacts stay where the pipeline
writes them and are indexed (path, checksum, size, retention class) for humans and a later
sweep. The review packet is written by the store itself, to an attempt-scoped path
(`shadow_runs/<run_id>/attempt-NN/review.md`). It is written when the record is saved,
before the transaction. Once an attempt is committed its packet is never touched again, but
a persist that fails consumes no attempt number: the retry writes the same path afresh
(replacing the first packet, whose file may otherwise be left unindexed) and the index
records the packet that was committed.

**A release-identity collision is never waivable (both runtimes).** The database holds the
ADR-0024 backstop, one story per indicator release, and the orchestrator now agrees with it:
`allow-distinct` refuses a *hard* pair (two CREATEs for one indicator release, the only
collision that blocks a day after ADR-0030) before recording anything, and a retry ignores an
older decision on one. The day stays BLOCKED; resolve it by retrying once the collision is
gone (extraction variance) or by `resolve --abandon`. The unique index stays as the
backstop; it is no longer what stops this. A pair that is not a release collision can still
be allowed, exactly as before.

## Running a command against PostgreSQL

Select the runtime explicitly; nothing is detected:

```bash
export DAILYDIGEST_RUNTIME_DATABASE_URL=postgresql://dailydigest_app@127.0.0.1:5432/<database>
python -m daily_digest.shadow daily  --state-dir <artefacts-dir> --runtime postgres [--date D]
python -m daily_digest.shadow weekly --state-dir <artefacts-dir> --runtime postgres
python -m daily_digest.shadow status --state-dir <artefacts-dir> --runtime postgres
python -m daily_digest.shadow resolve|allow-distinct ... --runtime postgres
```

- **`--runtime git` is the default** (the scheduled M9B workflow passes nothing and so keeps
  it). `--runtime postgres` cannot be combined with `--local-only`, and `init` does not apply
  to it (the database is prepared with `python -m daily_digest.db migrate`).
- **The DSN** is `DAILYDIGEST_RUNTIME_DATABASE_URL`: the **runtime role** (`dailydigest_app`),
  no password in the string (libpq reads `~/.pgpass`), never printed. It is not
  `DAILYDIGEST_DATABASE_URL` (the migration role's, for `python -m daily_digest.db`) and not
  `DAILYDIGEST_TEST_DATABASE_URL` (tests only, and only ever `dailydigest_test`). Without
  it the command exits 2 and names the variable.
- **`--state-dir`** is only where run artefacts (`runs/`, `digests/`) and review packets are
  written; the database is the authority for every decision.
- **Migrate first.** A command never migrates. A database missing a migration is refused at
  the store's first connection with `N migration(s) behind this code; run python -m
  daily_digest.db migrate with the migration role` (exit 7), before any provider is built,
  any API is called or any telemetry connection is opened.
- **Telemetry is on for `daily` and `weekly`** (ADR-0032): a `PostgresTelemetrySink` on the
  same DSN, its own connection. `config/pricing.yaml` is loaded for these commands and
  validated strictly; a malformed file stops the command with exit 2 before any provider
  exists. `status`, `resolve` and `allow-distinct` never build a sink or providers.
- **Lifecycle.** One `ExitStack` owns, and closes in this order, the telemetry clients, the
  telemetry sink and the store (closing the store releases the advisory lock). Providers are
  built lazily by the orchestrator after the lock and the refusal checks, so:
  - `ALREADY_COMPLETED` builds no provider, makes no call, opens no telemetry session,
    writes no `provider_calls` row and does not move `runtime_state.version`;
  - a busy runtime builds none either.
- **Busy (exit 9, `RUNTIME_BUSY`).** If another state-changing command (`daily`, `weekly`,
  `resolve`, `allow-distinct`) holds the lock, this one stops at once, before any provider
  or telemetry, writes nothing, and prints `runtime busy: another DailyDigest command is
  running`. It is not a failure: run it again when the other has finished.
- **`status` is a read.** It takes no lock (one short read-only snapshot), so it works while
  a Daily is running, and shows the last committed state.
- **An uncertain commit.** If the connection is lost while the final transaction is being
  committed, the server may or may not have committed. The command says `Persistence outcome
  is UNCERTAIN` (exit 7), not that it failed, and does **not** retry. What to do depends on
  what was being committed, and the message says which:
  - a **completed** run: re-run the same command; if it committed, the rerun reports
    `ALREADY_COMPLETED` and spends nothing (if not, it runs the window afresh);
  - a **failed or blocked attempt**: inspect `status` first. A rerun is not free: it may
    legitimately do provider and model work again;
  - a **control change** (`allow-distinct`, `resolve --abandon`): inspect `status` before
    repeating the command.

  Never assume either outcome from the first message.
- **Exit codes** are the shadow command's, with one addition: `9 RUNTIME_BUSY`.
- **First live run.** Pricing only prices a response whose `service_tier` matches a
  configured entry (`default`). Before anyone decides whether the OpenAI request should name
  a tier, inspect the `service_tier` recorded on the first real rows and how many are
  unpriced (`WHERE estimated_cost_usd IS NULL`). The provider requests are not changed.
- **Not done.** No production or shadow database exists, nothing is scheduled against
  PostgreSQL, and nothing has been cut over. The importer, the production layout, the systemd
  units, the backup and restore scripts and the cutover runbook are prepared:
  [`vps_production.md`](vps_production.md), [`backup_restore.md`](backup_restore.md),
  [`cutover.md`](cutover.md). Retention of artefacts is not built.

## Importing Git state into PostgreSQL

`python -m daily_digest.shadow import-state --source-dir DIR` copies a Git/file shadow state
into an **empty** PostgreSQL runtime database, and `verify-import --source-dir DIR` proves a
database still holds exactly that state. **This is not a cutover:** nothing is scheduled
against PostgreSQL, the Git runtime stays the source of truth, and the import can be repeated
into a scratch database as often as needed.

```bash
git clone --branch shadow-state --single-branch <repository> shadow-state-snapshot
git -C shadow-state-snapshot checkout <commit>          # one commit, no local edits
export DAILYDIGEST_RUNTIME_DATABASE_URL=postgresql://dailydigest_app@127.0.0.1:5432/<database>
python -m daily_digest.db migrate                        # first, with the migration role
python -m daily_digest.shadow import-state  --source-dir shadow-state-snapshot --dry-run
python -m daily_digest.shadow import-state  --source-dir shadow-state-snapshot
python -m daily_digest.shadow verify-import --source-dir shadow-state-snapshot
```

Both commands print the mode, the source directory and the target as `user@host:port/database`
(never a password) before they act, and the commit, tree, fingerprint, counts and what the
Daily and Weekly comparison covered after.

- **The source** is a prepared directory: **a clean checkout of one Git commit, whose top
  level is the directory itself**. The importer fetches nothing and never uses the branch it
  happens to be on. It is never a live working tree, and is refused, never quietly read as
  something looser, when:
  - it has no `.git` (a plain directory needs the explicit `--allow-plain-directory`, and is
    then recorded as `directory:`, with no commit);
  - Git cannot inspect it (a `.git` that does not work, or no `git` executable), it is not the
    repository's top level, or it has no commit (this is not softened by
    `--allow-plain-directory`: if `.git` is there, the source is meant to be Git);
  - a tracked file is modified or deleted, anything is untracked, or any ignored file lies in
    a state area (`state/`, `shadow_runs/`, `collision_decisions/`, `duplicate_adjudications/`,
    `runs/`, `digests/`);
  - the state files on disk are not **exactly** the files `git ls-tree -r HEAD` lists for those
    areas. This does not depend on any Git status or ignore setting (`status.showUntrackedFiles`,
    `core.excludesFile`, `.git/info/exclude` cannot hide a file from it). Only `.staging/`
    directories and `*.tmp` files, which the shadow runtime treats as scratch, are allowed to
    differ.

  The check runs before the source is read and again after the rows are built, and must see the
  same commit and fingerprint both times. Git is run as `git --no-optional-locks -c
  core.fsmonitor=false ...`, so the validation does not rewrite the source's index or run a
  hook its configuration names. The commit and tree are recorded.
- **The target** is named by `DAILYDIGEST_RUNTIME_DATABASE_URL`, as for a Daily, and the
  importer runs as the **runtime role** (`dailydigest_app`): migration 0001 already grants it
  `INSERT` on every table and `UPDATE` on `runtime_state`, and the importer never deletes,
  truncates or clears anything, so it needs no owner privilege and no password on the command
  line. Exit codes: 0 done; 2 the source or target is not importable; 7 the database failed
  or does not hold the source; 9 runtime busy.
- **`--dry-run`** is the same import with a different last step. It reads and validates the
  source (including Git cleanliness), connects, checks the migrations, takes the **same
  advisory lock**, checks the target is empty, builds every row, **executes every insert and
  the full reconciliation inside one transaction, then rolls back instead of committing**. It
  prints that it WOULD import, with the counts, the fingerprint and what was compared. There
  is no separate "validate only" path that could be weaker: a dry run fails wherever an import
  fails (a bad source, a non-empty target, a busy runtime, a database error, a result that does
  not reconcile). It leaves every table and `runtime_state` as they were. The one thing a
  rollback does not undo is PostgreSQL's identity sequence for `imports.import_id`, which
  advances: after a dry run, the real import's `import_id` is not 1. That is intrinsic to
  sequences, and harmless.
- **Empty-target rule.** The database must be at the current migration and hold nothing: no
  runs, attempts, domain runs, stories, milestones, sources, verdicts, digests, artefacts,
  decisions, cached adjudications, earlier imports or provider calls, and an untouched
  version row (`0, 0`, no last run). It takes the runtime advisory lock for the duration, so
  no Daily can run beside it. Anything else is refused with the reason; there is no merge and
  no overwrite.
- **One transaction.** Every row, the version row and the `imports` row are written in one
  transaction, and **before it commits the result is read back** the way the runtime reads it
  and compared with the source (below). A mismatch, a database error or an interrupt rolls
  everything back.

### What is preserved

Logical semantics, not file layout. Story, milestone and candidate ids are never re-minted;
story, milestone and source order are the `seq` of their tuples; every timestamp is kept;
stories come back in canonical id order. Runs keep their kind, window, status, summary and
config fingerprint; attempts their numbers, outcomes, errors and waivers; domain runs their
order (`position`), preflight and collision pairs; completed runs their verdicts (in
verification order), digest and Markdown checksum; the reviewed decisions and the
duplicate-adjudication cache come across as they are; the artefacts of each attempt are
indexed (path, checksum, size) under their original paths.

**Provenance is proved, not inferred.** Each applied verdict is tied to the story and
milestone it produced with the mapping the reporting layer has always used (`story_for` and
`produced_milestone`: an exact match on `verified_at` and the decision). The import refuses
unless it is exact: every CREATE or UPDATE finds one milestone, no two verdicts share one, and
**every milestone of every story is produced by exactly one verdict**. A story's
`created_run_id` and `last_run_id` come from those verdicts. Domain-run counts are read from
each run directory and **cross-checked against the totals the run recorded** (searches, results,
unique pages, candidates, groups, created, updated, errors), and the ledger checksums chain from
one completed day to the next and end at the ledger file.

**Versions are a deterministic bootstrap, not history.** Git never numbered its commits, and
nothing reads these numbers as history; the version only has to be a stable base for the
compare-and-swap of the next command. `runtime_state.version` is the number of imported
outcomes (every attempt, every abandonment, every decision), ordered by their recorded times;
`ledger_version` is the ordinal of the last that applied verdicts; `last_run_id` is the run of
the last attempt (a decision or an abandonment leaves it, as the live runtime does). The same
source always gives the same numbers. Imported runs have no ledger counter
(`ledger_version_before/after` and `base_version` are NULL); the Git runtime's checksums and
base commits are kept per run in `imports.checksums.run_tokens`.

### What the Git runtime never stored (the gaps, listed in `imports.checksums.gaps`)

Left NULL, omitted or derived, never guessed:

- `runs.ledger_version_before/after` and `run_attempts.base_version`: NULL (Git tokens are in
  `run_tokens`); `host` and `pid`: NULL.
- `domain_runs.finished_at` is **derived**: the start plus the run summary's recorded seconds
  (0.1 s), and for an attempt that is no longer the latest, the earliest instant the files
  prove (the next domain's start, or the attempt's end), never before the start.
- `domain_runs.usage` has `search`, `extraction` and `verification`; the adjudication stage's
  usage is omitted (the files hold its totals, not a `ProviderUsage`).
- `domain_runs.collisions` are imported for each run's latest attempt only: the Git record keeps
  one summary, the latest attempt's. An earlier attempt's pairs survive, where its files do, in
  its `mutation_preflight.json`, which is indexed as an artefact. This changes no status,
  retry or decision: `allow-distinct` and a retry read the latest attempt's pairs only, and a
  recorded decision keeps its pair's headlines, sources and reasons.
- `verified_developments.event_date_filled` is NULL.
- `duplicate_adjudications.decided_at` is the import time and `first_run_id` NULL.
- Artefact `created_at` is the import time. Only files present are indexed (only the latest
  attempt's review packet exists). **The files themselves are not copied:** the artefact tree
  (`runs/`, `digests/`, `shadow_runs/`) is moved with the database at cutover, which is a later
  step.

### The fingerprint

`imports.checksums.fingerprint` is the SHA-256 of the lines `"<sha256 of file>  <path>\n"`,
sorted by path (relative to the source, `/`-separated), over every file under `state/`,
`shadow_runs/`, `collision_decisions/`, `duplicate_adjudications/`, `runs/` and `digests/`.
`.staging/` and `*.tmp` are scratch and the layout files (`README.md`, `.gitignore`, the
marker) are not state, so the same state fingerprints the same however it was checked out.
Together with `source_commit` and `source_tree` (for a Git checkout) it answers which exact
state was imported.

### Equivalence

`verify-import` (and the import itself, before it commits) compares the source with the
database in four independent layers and names every difference:

- **The logical state**, read the way the runtime reads it: stories (the same set, in the same
  order, field by field); run records, with their attempts, domain-run references, summaries,
  collision pairs and digest directory (the Git tokens aside); reviewed decisions; each
  completed daily's verdicts in the order the Weekly reads them; each completed run's digest
  and Markdown checksum; the adjudication cache.
- **Every row, column by column.** Each row built from the source is matched to the stored row
  by its key and compared on every column the import wrote, for all eleven tables: so wrong
  provenance (`verified_developments.applied_event_id` / `applied_milestone_id`, a story's
  `created_run_id` / `last_run_id`), a wrong plan column, a wrong domain-run count, usage or
  order, a wrong digest `writer_usage` / `story_ids` / `item_count`, or a wrong artefact
  checksum fails even when every row count matches. A row missing from the database, or extra
  in it, is named. Outside the comparison is only what PostgreSQL generates or the import time
  sets: identity ids, `created_at` / `updated_at`, the cache's `decided_at`.
- **The provenance row**: the `imports` row for this source has the same source kind (and, for
  Git, label), counts, fingerprint, file count, ledger checksum, commit, tree and per-run Git
  tokens. The path the source was read from is not compared (a source can be moved).
- **The version row** (exact at import; "not behind" when verifying later).
- **The Daily and Weekly inputs** the reporting layer would assemble from each side are equal:
  every completed day, and the Weekly input of **every week that holds at least one completed
  day**, settled or not (a Weekly input is a function of the verdicts and stories alone, so
  an open week has one to compare). The import prints how many of each it compared, and how
  many of those weeks had story bundles, because an input with no stories proves little.

What the input comparison is: the **current** input, assembled from the final state of each
side, with no provider and no clock. It is not a reconstruction of every historical packet. A
Daily or Weekly packet written during the shadow run saw the ledger as it was then, and the
source never stored the ledger at each point, so it cannot be reproduced from one final state.
Measured on the real M9B state: rebuilding the eleven stored `digest_input.json` packets gives
seven that differ in one field only, `entries[].story.event_date`, which ADR-0012 fills in later
and the assembler does not cut at the window's end. Nothing else differs.

`verify-import` takes no lock and changes nothing, so it can run beside a Daily; it is meant
to be run straight after an import, since later runs legitimately add rows. It validates the
source exactly as an import does, and requires an `imports` row whose fingerprint is the
source's.

On the imported database, a window the Git runtime had completed is `ALREADY_COMPLETED`
(no provider, no telemetry, no write, no version change), an abandoned day is still
abandoned, a BLOCKED run keeps its pairs, a hard release-identity pair is still not
allowable, and the next day runs as it would have on Git (tested on both backends).

**Verified on the real M9B state.** The `shadow-state` branch at `0886463` (11 completed
dailies, 29 September to 9 October 2026), as a clean clone, imported into `dailydigest_test` as
the runtime role in under 3 seconds, after a `--dry-run` that changed nothing: 11 runs, 11
attempts, 77 domain runs, 109 stories with 134 milestones and 178 sources, 733 verdicts (109
CREATE, 25 UPDATE, 599 NONE; every milestone accounted for by one verdict), 11 digests, 230
cached adjudications, 1,353 indexed artefacts; version 11, ledger version 11. Every row of every
table reconciled, `verify-import` passed, a second import was refused, the source clone's
commit, status and index were identical afterwards, and `ALREADY_COMPLETED` held for an imported
day with no provider built.

What the input comparison covered there, truthfully: the Daily input of all **11** completed
days, and the Weekly input of **2** weeks (the week ending 4 October, and the still-open week
ending 11 October), both with story bundles, equal on both sides. Neither Weekly is a Weekly the
shadow run produced: no week was settled, so M9B has written none, and these are the inputs
the code would assemble now. The historical Daily packets differ from a rebuild in one field,
as described above. That run is a manual check, not a test (the suite never reads a remote).

## Provider-call telemetry

**Status: used by `--runtime postgres` Daily and Weekly commands only.** The Git/JSONL
runtime (M9B) passes no sink, loads no pricing file and behaves exactly as before. Decisions: [ADR-0032](../decisions/0032-provider-call-telemetry-and-cost-accounting.md).

`dailydigest.provider_calls` (migration 0002) is **non-authoritative operational
telemetry**: one append-only row per **actual external request**. No run, Story, digest,
version check or `ledger_version` ever depends on it, and a failure to write it never fails
a run. It has **no foreign keys** to `runs`, `run_attempts` or `domain_runs`, on purpose: a
paid request happens before those rows exist, and the spend of a failed or never-persisted
attempt must stay visible. The runtime role holds `SELECT` and `INSERT` only.

**A row, a logical call, an invocation.**

| Column | Meaning |
|---|---|
| `(logical_call_id, retry_number)` | the key. One logical call is one `generate()` or `search()`; `retry_number` numbers its actual requests 0, 1, 2, ... A repair is a new prompt, so a new logical call. A cache hit makes no request and no row. |
| `invocation_id` | one command execution. Two executions can claim the same run and attempt number (a persistence failure leaves the attempt number unconsumed); this tells them apart. |
| `run_id`, `run_kind`, `attempt_number`, `domain`, `stage` | soft correlation. The attempt is the one being *attempted*. `domain` is NULL for the writers. |
| `provider`, `operation`, `model`, `served_model`, `service_tier`, `reasoning_effort` | what was asked and what answered. `model` and the effort are the request's; the served model and the tier are the response's. |
| `started_at`, `latency_ms`, `success`, `http_status`, `error_type`, `error_code`, `provider_request_id` | how it went (below). |
| `input_tokens`, `cached_input_tokens`, `cache_write_tokens`, `output_tokens`, `reasoning_tokens`, `request_units`, `raw_usage` | usage (below). |
| `estimated_cost_usd`, `pricing_version`, `pricing_basis` | the estimate and its snapshot (below). |

Stages are `collection`, `candidate_extraction`, `duplicate_adjudication`,
`verification_evidence`, `verification`, `daily_writer` and `weekly_writer`
(`telemetry.context.Stage`). The database accepts any identifier-shaped value, so a new stage
needs no migration. A request made inside a command but outside any logical call is kept as
stage `unscoped` rather than lost; a complete run produces none.

**Null means unknown; zero means the provider said zero.** A missing, partial, failed or
ambiguous response leaves its fields NULL. Cached and cache-write tokens are parts of
`input_tokens`; reasoning tokens are a part of `output_tokens` (CHECK-enforced when both
numbers are known). A breakdown that contradicts its total is dropped from the columns and
kept in `raw_usage`.

**`success`** means the provider *answered with a completed response*: an HTTP 2xx whose
body does not report the response as failed or incomplete. It is not a verdict on whether the
pipeline could use the content: a refusal or a schema mismatch is found later, costs the
same, and is `success = true` here, with its usage kept. A failure names its `error_type`
(`timeout`, `transport_error`, `http_error`, `response_failed`, `response_incomplete`,
`unreadable_response`); `error_code` is the provider's own code (or the exception class of a
transport failure). The schema does not force `success = (error_type IS NULL)`.

**Brave** is request-priced: token columns are NULL and `request_units` is `1` for an
answered request. Brave bills only successful requests, so a received error response is a
known `0`; a timeout or a transport failure is NULL (billing cannot be established).

**Where it is recorded.** `TelemetryClient` is an `httpx.Client` that overrides `send`, the
one method every request passes through, and is given to the providers through the
`client=` seam they already have. Each retry the provider's own loop makes is therefore one
request and one row, and neither provider's retry code is touched. **One row is one
`httpx.Client.send` invocation.** Neither configured provider follows redirects (an `httpx`
client does not unless told to), so one `send` is one actual external request. A future
provider that followed redirects *inside* a single `send` would make several external
requests that appear as one row; that case would need the instrumentation revisited
(for example a request event hook), and is deliberately not handled now. The body of a
non-streamed response has already been read when `send` returns, so reading it consumes
nothing; a streamed response is handed back unread. An injected client replaces the
provider's own, so `live_providers` gives it the same timeout the provider would have used
(Brave: `collection.request_timeout_seconds`; Luna stages 30 s; Sol stages 300 s).
`FailFast*Provider` opens one logical-call scope per call and labels its stage; the
orchestrator opens the command scope (`run_daily`, `run_weekly`) and the domain scope. The
evidence searches share the collection provider, so `run_domain(evidence_search=)` lets the
orchestrator give them their own `verification_evidence` label.

**The sink.** `PostgresTelemetrySink(dsn)` writes with one `INSERT` per request on **its own
connection, never the runtime store's advisory-lock session**: autocommit, opened lazily on
the first record (a command that makes no provider call, such as `ALREADY_COMPLETED`, opens
none), `application_name = daily-digest-telemetry`, a 3 s connect timeout, a 2 s
`statement_timeout`, closed at the end of the command, no pool. It is **fail-open**: the
first failure (cannot connect, `INSERT` refused or timed out, session killed) disables it for
the rest of the command with one warning (the exception class and SQLSTATE, never the DSN),
later records are counted as dropped without touching the database, and `close()` logs one
summary if anything was lost. A lost record is lost: this is an operational record, not an
audit ledger.

**Estimated cost.** `config/pricing.yaml` holds *estimated list prices*, validated by
`PricingConfig`. A call is priced when it is recorded, from the entry in force on its UTC
day, and the row keeps `pricing_version` and a `pricing_basis` snapshot of the rates,
quantities and assumptions used. The version reads
`provider/product/tier/band@effective_from#digest`, for example
`openai/gpt-6-sol/default/short@2026-10-06#3f2a91c0`: the digest is the first eight hex
characters of a SHA-256 over the entry's canonical content (provider, product, tier,
effective date, source, every band and rate, the request rate), so it names *which* price
entry was used even if rates were edited under an unchanged date. It is the same in every
process, ignores YAML formatting and key order and compares rates by value (`2.0` equals
`2.00`), and leaves out `note` and `retrieved_on` (re-checking an unchanged price is not a
price change). `pricing_basis` remains the audit source of truth. Nothing recalculates an old row, so editing the file never
changes history. To change a price, **add a new entry with a later `effective_from`**; do not
edit an entry that rows already use. Rates are quoted strings and all arithmetic is
`Decimal`:

```text
ordinary_input = input_tokens - cached_input_tokens - cache_write_tokens
cost = ordinary_input x input + cached_input x cached_input
     + cache_write x cache_write + output_tokens x output          (per million tokens)
```

Reasoning tokens are already in `output_tokens` and are not charged again. A request-priced
call is `request_units x per_thousand_requests / 1000`. A call is **unpriced (NULL, never 0)**
unless its usage is known, its tier is known and an entry matches; a quantity with no
configured rate (for example cached tokens where the entry has no cached rate) also leaves it
unpriced. A *known* zero (an unbilled Brave error) is priced as `0`. For OpenAI the cache
split matters: a response that reports `cached_tokens = 0` is priced normally, but one that
omits `cached_tokens` altogether is **unpriced** (its usage stays on the row), because cached
input costs a tenth of ordinary input and an absent count is unknown, not zero. An absent
`cache_write_tokens` is the one assumption made, priced as 0 and recorded in the row's
`pricing_basis.assumptions`.

**Rounding.** The total is computed in `Decimal` and quantised once, to eight decimal places
(the `numeric(14, 8)` column) with `ROUND_HALF_EVEN` (banker's rounding: an exact tie goes to
the even digit).

**Pricing is loaded only when telemetry is enabled.** `load_registries` does not read
`config/pricing.yaml`; a command with no telemetry sink needs neither the file nor a valid
one. Whatever enables telemetry calls `load_pricing_config(config_dir)` and passes the result
with the sink to `live_providers(settings, registries, telemetry, pricing)`, so a malformed
price file fails that command before any provider call (an operator error), and never stops
the M9B path. A sink without prices, or prices without a sink, raises.

The shipped entries (verified 2026-10-06, sources in the file) are the **Standard** tier of
`gpt-6-sol` and `gpt-6-luna`, and Brave Search at 5 USD per 1,000 requests. The response's
`service_tier` must be `default`, which OpenAI describes as standard pricing; a response that
reports `flex`, `priority` or `fast`, or no tier, is left unpriced. Context bands follow
OpenAI's published split (short: up to 272,000 input tokens, cached included; long: above),
at the threshold stated on its pricing page. `estimated_cost_usd` is an **estimate at list
price**, never an invoice amount: credits, discounts (Brave's monthly free credit is not
subtracted) and billing adjustments are not applied, and no reconciliation exists.

**It disagrees with `ProviderUsage` by design.** `ProviderUsage`, `domain_runs.usage`,
`digests.writer_usage` and the usage files are unchanged aggregate summaries of *successful
logical calls*. `provider_calls` also holds retries, failed and rejected responses,
evidence searches and the spend of a domain that aborted the run, so its totals are larger.
`provider_calls` is the authority for usage and cost.

**`config/pricing.yaml` is part of the recorded `config_fingerprint` by design.** The
fingerprint hashes the bytes of every `config/*.yaml` and parses none of them, so adding the
file changes the fingerprint of runs made after it, a later price edit changes it again, and
a missing or malformed price file cannot stop a run. Nothing compares fingerprints; it is a
record field only. The architecture of the fingerprint is unchanged.

What it answers (the table is raw; there are no views or aggregate tables):

```sql
-- the cost of one Daily or Weekly, and of an attempt that never became durable
SELECT run_id, attempt_number, invocation_id, sum(estimated_cost_usd)
FROM dailydigest.provider_calls GROUP BY 1, 2, 3;
-- by domain, stage, model; retry spend; trend by day
SELECT stage, sum(estimated_cost_usd) FROM dailydigest.provider_calls GROUP BY 1;
SELECT sum(estimated_cost_usd) FROM dailydigest.provider_calls WHERE retry_number > 0;
SELECT started_at::date, sum(estimated_cost_usd) FROM dailydigest.provider_calls GROUP BY 1;
```

`sum` ignores unpriced rows; count them (`WHERE estimated_cost_usd IS NULL`) before relying
on a total.

Not built: CLI wiring (the sink is not created by any command), billing reconciliation
against provider usage exports, usage limits, alerts, dashboards, retention, views, Exa
telemetry, and candidate- or Story-level attribution.

## Tests

The default `pytest` is unchanged: no database, no network, 100% coverage (`test_importer.py`
covers the pure importer and equivalence code on states built by the real orchestrator). The migration
logic is tested against a fake connection, and the PostgreSQL tests are deselected.

```bash
export DAILYDIGEST_TEST_DATABASE_URL=postgresql://dailydigest_migrate@127.0.0.1:5432/dailydigest_test
pytest -m postgres
```

What they cover:

- `test_postgres_migrations.py`: the runner against real PostgreSQL (rollback, order,
  tampering, the autocommit guard, the bootstrap table's shape).
- `test_postgres_schema.py`: the exact tables, foreign keys and indexes, the privilege
  matrix and every refusal, as the runtime role.
- `test_postgres_runtime_shapes.py`: the other half, that every valid state is accepted:
  DST-safe windows (including a whole year of the real shadow windows), every verdict and
  plan combination, a shadow-shaped dataset read back in the stored order, blocked, failed,
  retried, abandoned and weekly runs, and the runtime role's sequence and import rights.
- `test_postgres_import.py`: the import against a real server, as the runtime role: every
  table, the runtime store reading the same stories, records and verdicts, the provenance
  keys, the `imports` row, `ALREADY_COMPLETED` for every imported window, the next day on both
  backends, a weekly, a history with retried, failed, abandoned and decided days and a cache,
  the refusals (non-empty, touched version row, behind, busy) and rollbacks (a refused row, a
  result that does not reconcile), and `verify-import`.
- `test_postgres_telemetry.py`: `provider_calls` (columns, key, no foreign keys, every CHECK,
  append-only grants), the real sink (round trip, its own short session, a rejected insert,
  a dead database), and telemetry through the real orchestrator and runtime store: a second
  session while the advisory lock is held, the telemetry session killed mid-run, a rejected
  or stuck telemetry insert (the Daily still COMPLETES), spend surviving a failed persist
  and an aborted domain, `ALREADY_COMPLETED` opening no telemetry connection, and a price
  change not touching a stored estimate.

These are destructive: each module drops and recreates the `dailydigest` schema. So:

- the only database they will use is **`dailydigest_test`**, by exact name, checked on the
  DSN *and* on the live connection (so `PGDATABASE` cannot redirect them); any other name,
  including `dailydigest_dev`, is an error, not a skip;
- no `DAILYDIGEST_TEST_DATABASE_URL` means every test is skipped;
- they need no superuser and never create or drop a role or database;
- the runtime-role connection is derived from the same DSN (same server and database,
  role `dailydigest_app`, no password) and relies on libpq for its password.

`pytest -m postgres` runs in CI as the required check `PostgreSQL 16 tests` (a disposable
PostgreSQL 16 service container; `vps_production.md`, "CI"), and locally for a developer or the VPS.

The runtime store is exercised end to end: `test_postgres_runtime_store.py` runs the real
orchestrator over it (scripted search pages and model answers, no network) and then reads
the tables as the migration role. It covers atomic completion, BLOCKED and FAILED attempts
writing no canonical state, a decision then a retry, `ALREADY_COMPLETED` costing nothing,
the compare-and-swap race, rollback after the last insert, the lock (busy, released on
close and on a lost connection, held with no transaction through provider work), the cache
key, the runtime role's privileges, and that a local store and PostgreSQL agree on three
scripted days and a rerun. Failures are driven through the real orchestrator too: an outcome
that cannot be assembled, a lock lost while providers work (the run fails, nothing is
written, the dead store never reconnects and a fresh one completes the day), a commit the
client never heard about (the rerun is `ALREADY_COMPLETED` at zero cost), and one window
that fails twice and then completes. `test_shadow_runtime.py` runs the `RuntimeStore`
contract against the local, Git and PostgreSQL stores.

The default suite measures every module except `shadow/postgres.py` and
`shadow/import_postgres.py` (the SQL, which only a server can run); the logic it relies on is pure and fully covered. Measure the SQL, and
require 100%:

```bash
pytest -m postgres --cov-config=tests/postgres.coveragerc
```
