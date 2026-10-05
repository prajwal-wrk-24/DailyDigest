# PostgreSQL foundation (V2, ADR-0031)

**Status: the foundation layer exists; nothing uses it yet.** The runtime is still the
JSONL Story Ledger and the Git `shadow-state` branch. There is no `PostgresRuntimeStore`,
no advisory lock, no import, and no Daily or Weekly run touches a database. This page
describes only what is built: connections, migrations, the initial schema and its
privileges, and the tests.

Design: [`../DATABASE_RUNTIME_ARCHITECTURE_V2.md`](../DATABASE_RUNTIME_ARCHITECTURE_V2.md)
(section 11 is the schema) and [ADR-0031](../decisions/0031-v2-postgresql-vps-runtime-persistence.md).

## What exists

```text
src/daily_digest/db/
  connection.py   connect(dsn): one autocommit connection, no pool
  runner.py       discover / check / status / migrate
  __main__.py     python -m daily_digest.db {status,migrate}
  migrations/
    0001_initial_schema.sql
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
SELECT v.candidate_id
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
- keep the databases separate (ADR-0031): a DSN then cannot reach another mode.

Nothing in the repository creates these roles or databases. The development and test
logins that exist today remain usable for development and for `dailydigest_test`.

## Tests

The default `pytest` is unchanged: no database, no network, 100% coverage. The migration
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

These are destructive: each module drops and recreates the `dailydigest` schema. So:

- the only database they will use is **`dailydigest_test`**, by exact name, checked on the
  DSN *and* on the live connection (so `PGDATABASE` cannot redirect them); any other name,
  including `dailydigest_dev`, is an error, not a skip;
- no `DAILYDIGEST_TEST_DATABASE_URL` means every test is skipped;
- they need no superuser and never create or drop a role or database;
- the runtime-role connection is derived from the same DSN (same server and database,
  role `dailydigest_app`, no password) and relies on libpq for its password.

`pytest -m postgres` does not run in CI; it is for a developer or the VPS.
