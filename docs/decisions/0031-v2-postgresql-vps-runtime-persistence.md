# ADR-0031: V2 runtime persistence moves to PostgreSQL on a VPS, behind two seams, without changing the intelligence pipeline

- **Status:** Accepted
- **Date:** 2026-10-01
- **Milestone:** V2 infrastructure (`infra/v2-postgres-runtime`), decided while M9B runs;
  implementation follows M9B

## Context

M9B runs the whole V1 system on GitHub Actions. Its durable state lives on the orphan
`shadow-state` branch (ADR-0029), stored with ADR-0005's JSONL Story Ledger format and
Git history:
- the shadow Story Ledger;
- run records, collision decisions and the duplicate-adjudication cache;
- every run's artefacts.

That design fits ephemeral runners. V2 moves runtime execution and durable state to a
persistent Hostinger VPS: Ubuntu 24.04, 2 vCPU, 8 GB RAM. The read-only analysis in
`docs/DATABASE_RUNTIME_ARCHITECTURE_V2.md` found these limits for that host:
- **Durability depends on Git.** A run's outcome becomes durable only when one commit
  is pushed to GitHub. A failed push discards an hour of provider spend. On a persistent
  checkout it also leaves a local commit ahead of the remote, or a dirty tree, and
  `verify()` then refuses every later run until a person repairs it.
- **Git state grows without limit.** It grows by about 2 MiB a day of committed run
  artefacts, and cannot be pruned without force-pushing, which is forbidden.
- **The lock is GitHub's.** Its concurrency group is the only runtime lock. Nothing
  serialises a VPS timer, a manual run and an operator command.
- **Weekly rereads every run.** It reads every completed daily's
  `verification_results.jsonl` from disk.
- **Some "artefacts" are state:**
  - verified developments are Weekly inputs, and the only record of report-eligible
    developments that were not tracked;
  - verdict→story provenance depends on them;
  - a blocked-batch check and the `allow-distinct` pair lookup read files and a free-form
    summary.
- **Git is overloaded.** It is both source control and runtime state storage.

A database is a V2 / Later Backlog item (`docs/BUILD_BRIEF.md` section 18: "if scale
requires it"). `CLAUDE.md` requires a new ADR before any backlog item starts. Data
volume is small: 36 stories and about 125 verdicts after two M9B days, megabytes a year.
**Scale is not the reason.**

## Decision

**Authorisation and rationale**

1. **PostgreSQL is approved as the durable structured runtime store for V2.**
2. **The reason is operational:**
   - reliability;
   - transactional state;
   - clean VPS-native execution;
   - maintainability.

   It is not a claim that data volume needs a large-scale database.

**What does not change**

3. **The proven intelligence architecture is unchanged:**
   - Python owns workflow, ids, deterministic matching, mutation planning and
     application, state transitions, validation, run completion and persistence;
   - models perform only bounded semantic judgements (extraction, duplicate
     adjudication, verification, report writing);
   - models never mutate canonical state, directly or otherwise (ADR-0013);
   - stories, not articles, remain the persistent intelligence unit.

**Run and transaction model**

4. **The V2 run model:**
   - **One in-memory working snapshot.** A daily holds one in-memory Story snapshot,
     loaded once at the start. The existing `StoryLedger` rules and `atomic()` batch
     semantics apply to it, exactly as they apply to today's staged ledger.
   - **One short completion transaction.** Canonical completion is one short final
     transaction: Story changes, verified developments, digest, run status and version
     commit together, or not at all.
   - **No canonical transaction across provider calls.** No durable Story/run
     transaction is held open across provider or model calls.
   - **What a run may still do in the database.** These are not canonical Story/run
     transactions:
     - hold a dedicated session for the advisory lock. That session is in autocommit and
       holds no transaction;
     - read and write the duplicate-adjudication cache in single autocommit statements;
     - make short read-only queries.
   - **One lock.** A single session-scoped PostgreSQL advisory lock covers every
     state-changing runtime command (`daily`, `weekly`, `abandon`, `allow-distinct`,
     import). It is released automatically if the process dies.
   - **A second safeguard.** An optimistic version check (compare-and-swap on a single
     state-version row) protects every commit, replacing the Git push compare-and-swap.

**Code structure**

5. **Two seams, and no more.**
   - Persistence is separated by:
     - a `StoryLedger`/backend boundary, where the ledger's file I/O moves behind a
       backend. JSONL stays for V1 behaviour. V2 uses an in-memory working copy loaded
       from the `RuntimeStore`'s PostgreSQL snapshot, and its net change is written only
       by the completion transaction;
     - one `RuntimeStore` unit-of-work boundary, which evolves today's `StateStore`,
       the run-record helpers and `read_verified`.
   - No repository class per entity (StoryStore, RunStore, DigestStore, EvidenceStore)
     is introduced.
   - Verification, deduplication and reporting code never learns SQL.

**State authority**

6. **PostgreSQL owns every persisted fact a future run needs.** That covers any decision
   about:
   - control, state and idempotency;
   - Stories and verification provenance;
   - Daily and Weekly reporting inputs.
7. **Filesystem artefacts are non-authoritative after V2 cutover.**
   - These may stay on disk, indexed by checksum in PostgreSQL:
     - evidence packets, search results and candidates;
     - diagnostics, coverage, and usage and error files;
     - rendered Markdown, input packets and review packets;
     - copies of PostgreSQL records.
   - Losing them must never corrupt canonical state, or change a future Daily or Weekly
     decision.
8. **Git keeps** source code, configuration, prompts, tests, documentation and CI. After
   cutover it holds no runtime state.

**Databases and tooling**

9. **Separate databases per operating mode,** initially:
   - `dailydigest_shadow`;
   - `dailydigest_production`.

   Development and scratch databases stay isolated from both. Shadow, production and
   development state can never share a database.
10. **PostgreSQL access uses psycopg 3.** ADR-0002 is amended accordingly (below). The
    dependency is added to `pyproject.toml` only when implementation begins.
11. **No ORM.** The backend maps rows to and from the existing Pydantic models.
12. **Migrations are ordered SQL files run by a small project-owned runner,** unless
    implementation evidence shows this is not enough.

**M9B protection and cutover**

13. **M9B is untouched.** `shadow-state` remains M9B's durable runtime, and nothing about
    it changes during the M9B evaluation.
14. **V2 work stays isolated** on `infra/v2-postgres-runtime`, and must not alter running
    M9B behaviour.
15. **No merge before M9B closes.** No V2 persistence or runtime refactor merges into
    `main` until M9B closes and logical equivalence has been demonstrated.
16. **Cutover gates.** The final Git/JSONL → PostgreSQL cutover requires:
    - an import with reconciliation: counts, a byte-exact JSONL re-export of the
      ledger, and packet re-assembly;
    - logical-equivalence testing against the M8 end-to-end gates and the M9A shadow
      behaviour.
17. **After cutover `shadow-state` is frozen** as historical evidence. It is never a
    second writable canonical store, and no run reads it.
18. **A JSONL export is never a source of truth.** A Story Ledger JSONL export may be
    kept later as a backup/audit artefact only. It is never read back, and never a
    second source of truth.

**Specific state placement**

19. **Verdicts of FAILED and BLOCKED attempts** stay diagnostic filesystem artefacts,
    unless evidence later justifies storing them relationally. Only COMPLETED runs'
    verified developments are relational state.
20. **Validated Daily and Weekly Digest JSON is durable PostgreSQL state,** because
    model-written report output cannot be reproduced. Rendered Markdown stays a
    filesystem artefact. A run has at most one digest, linked by `digests.run_id`.

**Target host**

21. **The VPS runtime should ultimately use:**
    - a dedicated Linux service account;
    - a stable runtime checkout, separate from development;
    - systemd services and timers;
    - journald;
    - PostgreSQL running locally;
    - `/var/lib/dailydigest`, or the final service-data equivalent, for artefacts;
    - off-host backups.

**Deferred**

22. **Deferred until M9B evidence is available:**
    - exact artefact retention;
    - timer catch-up and retry behaviour;
    - the final run timeout;
    - Story merge/close tooling.

**This decision does not authorise:**
- any change to intelligence logic: extraction, consolidation, adjudication,
  verification, mutation planning or reporting;
- new domains;
- prompt or materiality changes;
- embeddings or vector databases;
- Redis, Celery, Kafka, Airflow or Prefect;
- Kubernetes or microservices;
- an ORM;
- dashboards;
- production distribution (delivery and notifications stay M10);
- any change to M9B.

## Relationship to existing ADRs

- **ADR-0002 (tooling and dependencies)** is **amended**. Its "limited to three" sentence
  was already overtaken by ADR-0007 (`httpx`, the fourth). This ADR authorises psycopg 3
  as the fifth runtime dependency for V2. The amendment is recorded on ADR-0002.
- **ADR-0005 (canonical Story Ledger persistence)** stays **valid for V1**, the M9B
  shadow and the development, evaluation and M8 harness paths, and is not superseded.
  For the V2 runtime, the durable home of the Story Ledger becomes PostgreSQL. The JSONL
  format and its deterministic serialiser remain: they are the JSONL backend, the
  import source, and the byte-exact reconciliation and export format. A pointer is
  recorded on ADR-0005.
- **ADR-0029 (shadow state on a Git branch)** stays **valid for M9B** and is not
  superseded. For the V2 runtime:
  - the Git branch is replaced by PostgreSQL;
  - the workflow concurrency group is replaced by the advisory lock;
  - the push compare-and-swap is replaced by the version check.

  Its run identity, fixed windows, logical time, retry contract, staging-then-promotion
  semantics, fail-safe sequencing and ALLOW_DISTINCT rules are **kept unchanged**. ADR-0029
  rejected a STARTED claim because a crashed job would leave a stale claim. A
  session-scoped advisory lock has no such failure mode, and it is a lock, not a durable
  status. A pointer is recorded on ADR-0029.
- **ADR-0008 (collection output is transient)** is unchanged in spirit. Decision 6 makes
  explicit that verified developments of COMPLETED runs are state, not transient
  artefacts.

## Consequences

**What gets easier:**
- **Durability.** One local COMMIT, no network push. A crash before COMMIT leaves
  nothing to repair: no dirty checkout, and no unpushed commit.
- **Concurrency.** Real exclusion between timers, manual runs and operator commands,
  with no stale-lock clean-up.
- **Weekly input** is a query, not a scan of every past run directory.
- **Provenance** can be recorded explicitly: applied story and milestone per verdict,
  alongside the existing timestamp rule.
- **Retention.** Diagnostics can be expired by policy, without rewriting Git history.
- **Isolation** between shadow, production and development becomes a database boundary,
  instead of path checks and checksums.

**What gets harder, or costs:**
- **A database server to operate:** installation, roles, migrations, backups and
  restore drills.
- **A fifth runtime dependency** (psycopg 3).
- **Two persistence paths during the transition.** The Git/JSONL path stays live for
  M9B and development while the PostgreSQL path is built. The equivalence suite has to
  run against both.
- **The single Git commit is split.** Today it makes ledger, record, verdicts, digest and
  cache durable together; V2 divides that between PostgreSQL and files. The
  authority rule (decisions 6-7) is what keeps that split safe, and getting it wrong is
  the largest migration risk.
- **PostgreSQL tests need a live server.** The default test suite must stay network-free
  and database-free, so PostgreSQL-backed tests run under their own marker. How CI
  covers them is still to be decided.
- **`git log` is no longer the audit trail** for runtime state. A JSONL export can
  restore a human-readable history, but only as an artefact (decision 18).

## Alternatives considered

- **Keep the Git branch as the store, and run the same command on the VPS.**
  - Least code change.
  - Rejected: it carries every limitation listed in the Context onto a persistent host,
    where a failed push or a dirty tree blocks every later run until someone repairs it,
    and Git has no lock.
- **Keep running on GitHub Actions.**
  - It works for M9B.
  - Rejected for V2: the runtime stays dependent on GitHub for execution, state and
    locking, and the branch keeps growing.
- **SQLite.**
  - It would handle the volume, and needs no server.
  - Not chosen, because PostgreSQL gives:
    - session advisory locks that die with the process;
    - role privileges that can make history tables append-only for the application;
    - concurrent readers (status, backup) during a run;
    - `pg_dump` and restore tooling;
    - a clean path to separate production and shadow databases on one host.

    At this host size the operational cost difference is small.
- **An ORM (SQLAlchemy) with Alembic migrations.**
  - Rejected: the domain contracts are already Pydantic models. An ORM would add a
    second model layer and more dependencies, while the schema is small and changes
    rarely. Plain SQL with a small runner is enough until shown otherwise.
- **A repository class per entity.**
  - Rejected: the invariant that matters, that ledger, verdicts, digest and run status
    commit together, crosses entities. Separate stores would need a unit of work anyway.
- **Writing stories to PostgreSQL during the run** (per-domain transactions, or one long
  transaction).
  - Rejected. Per-domain commits would make a partial day durable, breaking the
    staging/promotion rule.
  - A long transaction would hold locks and a transaction snapshot across an hour of
    provider calls.
- **A durable RUNNING/STARTED row as the lock.**
  - Rejected for the reason ADR-0029 gave: a crash leaves a claim that someone must
    clear. The advisory lock gives the same exclusion without that.
- **One database with a `mode` column, or schemas per mode.**
  - Rejected: separate databases make cross-mode contamination impossible by DSN, which
    is the PostgreSQL equivalent of ADR-0029's isolation check.

## Amendment (ADR-0032): provider-call telemetry comes forward

The analysis document had deferred normalised provider usage and cost tables to M10.
ADR-0032 supersedes that: non-authoritative provider-call telemetry is built after the
`PostgresRuntimeStore` and before CLI and runtime wiring, on its own database connection,
never the advisory-lock session. Nothing else in this decision changes, and usage
*files* remain non-authoritative diagnostics (decision 7).

## Amendment (wiring): the runtime is selectable, explicitly

`python -m daily_digest.shadow ... --runtime postgres` runs a command against PostgreSQL;
`--runtime git` (the default, and what the scheduled M9B workflow uses) is today's Git/file
runtime and never touches a database. Nothing is detected automatically.

- **Configuration.** The database is named by `DAILYDIGEST_RUNTIME_DATABASE_URL`, a DSN for
  the runtime role with no password (libpq reads `~/.pgpass`). It is distinct from
  `DAILYDIGEST_DATABASE_URL` (the migration role's) and `DAILYDIGEST_TEST_DATABASE_URL`
  (tests only). `--state-dir` is where run artefacts and review packets are written.
- **Migrate first.** A command never migrates. The store refuses a database behind this
  code (`N migration(s) behind`, exit 7) at its first connection, before any provider is
  built or any telemetry connection opened. Migration remains an explicit operator action.
- **Lifecycle.** One `ExitStack` per command owns, in closing order, the telemetry clients,
  the telemetry sink and the store (whose close releases the lock). Providers are built
  lazily by the orchestrator after `verify`, so a completed window or a busy runtime builds
  none.
- **Busy.** When another state-changing command holds the lock, `verify` raises
  `RuntimeBusyError` and the command reports `RUNTIME_BUSY`, exit 9: nothing was run or
  written. It is not a provider or persistence failure. `status` is a read and never takes
  the lock.
- **Commit ambiguity.** A connection lost while the final commit was in flight is reported
  as an UNCERTAIN persistence outcome (still exit 7), never as a known failure: the commit
  may have succeeded. For a completed run, the same command run again finds out
  (`ALREADY_COMPLETED` if it did, with no provider called); for a failed or blocked attempt
  or a control change the operator inspects `status` first, because a rerun may do work again.
- **Not done.** No historical import, no production or shadow database, no cutover, no
  scheduled PostgreSQL run: the Git runtime remains the scheduled one.

## Amendment (importer): Git state can be imported, and proved equivalent, before any cutover

`python -m daily_digest.shadow import-state --source-dir DIR` fills an **empty** PostgreSQL
runtime database from a prepared, clean Git/file state in one transaction, as the runtime role,
and `verify-import` re-proves it later. The rules:

- **Explicit, never part of a run; no cutover.** Nothing is scheduled against PostgreSQL and the
  Git runtime stays authoritative until a later decision.
- **Empty target only**, at the current migration, with the runtime lock held; never merge,
  clear or overwrite.
- **Logical semantics, not layout.** Ids, order, timestamps, attempts, decisions, verdicts,
  digests and the cache are preserved. Provenance is proved with the reporting layer's exact
  mapping (every milestone produced by exactly one verdict) or the import refuses.
- **The source is a clean checkout of one Git commit** (its top level), validated before it is
  read and again after; a plain directory only with `--allow-plain-directory`; a `.git` Git
  cannot inspect is refused. The state files must equal `git ls-tree HEAD` for the state areas,
  independent of any Git ignore setting.
- **Reconciled before it commits**, and re-checkable with `verify-import`: the logical state, the
  Daily and Weekly inputs (of every week with a completed day), and **every built row against the
  stored row, column by column**, so wrong provenance fails even when the counts match.
- **`--dry-run` is the same transaction, rolled back**, not a separate validation path.
- **Versions are a deterministic bootstrap** (outcomes counted in time order), not history.
- **Gaps are explicit.** What the Git runtime never stored (ledger counters, base versions,
  `event_date_filled`, per-domain finish times beyond the summary) is NULL, derived and said so,
  or omitted, and listed in `imports.checksums.gaps`; the opaque Git tokens are kept per run.

## Amendment (production foundation): CI, layout, roles, units and the cutover runbook are prepared; nothing is run

Prepared in `deploy/` and `docs/operations/{vps_production,backup_restore,cutover}.md`. Nothing is
created or installed: no production database or login, no unit in `/etc/systemd/system`, no timer
enabled, no final import, no artefact copy. The decisions:

- **PostgreSQL tests are a required CI check** before V2 merges to `main`: job `PostgreSQL 16 tests`
  in `ci.yml` (PostgreSQL 16 service container, Python 3.12, roles and database from
  `deploy/ci/setup_test_database.sh`, schema from `db migrate`, then `pytest -m postgres
  --cov-config=tests/postgres.coveragerc` with the unchanged 100% threshold). It uses no secret and
  no provider key, and `permissions: contents: read`. Branch protection is configured in GitHub
  (the exact check names are documented). This resolves architecture section 21 item 16.
- **Runtime under the existing `pj` account** rather than the dedicated service user ADR-0031 first
  proposed: one account to secure and no ownership migration now. The isolation a service user
  would give is replaced by a separate production root `/home/pj/dailydigest/` (its own pinned
  checkout `app/`, `env/`, `artifacts/`, `backups/`, all `0700`), a runtime-only passfile, and
  systemd sandboxing. Moving to a service user later changes `User=` and ownership only. The
  production checkout is separate from the development checkouts under `/home/pj/projects/`.
  This resolves item 12 (`/home/pj/dailydigest/` for both code and data, not `/var/lib`).
- **Roles.** Production is `dailydigest_prod`, with a migration login that owns it
  (`dailydigest_prod_migrate`), a runtime login that is a member of the privilege role
  `dailydigest_app` (`dailydigest_prod_app`: the runtime grants, no `DELETE`, no DDL) and a
  read-only backup login (`dailydigest_prod_backup`, `pg_read_all_data`). `PUBLIC` has no access to
  the database. Services load the runtime DSN and a passfile holding only the runtime login's
  line; the migration password never reaches a service.
- **Units are oneshot batch jobs with no automatic retry** (`Restart=no`, no `OnFailure=`):
  a rerun can spend, exit 7 can be an UNCERTAIN commit, exit 9 is a clean busy stop. Timeout
  4 hours (the shadow workflow's ceiling). Timers mirror the M9B cron moments in `Asia/Dubai`
  (05:00 daily, Sunday 07:30) with the zone in `OnCalendar`, and `Persistent=true` (a catch-up can
  only run the current window; several missed days are run by hand). Logging is journald. This
  resolves item 13 for the timers' policy; automatic retry of a `WAITING_ON_DAILY` Weekly stays
  undecided and is not done.
- **Backups** are `pg_dump --format=custom --schema=dailydigest` plus a tar of the artefact root,
  one timestamped pair, by scripts that fail closed. Restores go only into an empty, different,
  disposable database. Off-host copies (item 14) remain the owner's decision; nothing is pruned
  automatically.
- **The production login must be confined by `pg_hba.conf`.** `dailydigest_prod_app` is a member
  of `dailydigest_app`, which on the VPS is also the development LOGIN role with `CONNECT` and
  runtime privileges on `dailydigest_dev` and `dailydigest_test`; the membership inherits them and
  revoking `PUBLIC` does not stop it. Required `reject` rules (production logins allowed only on
  `dailydigest_prod` and `dailydigest_restore_*`, nobody else on `dailydigest_prod` over TCP)
  are a cutover step, validated in both directions.
- **A dateless Daily runs today, and a missing earlier day does not block it**; once a later day
  completes, an earlier one can only be abandoned. Missing dates are run with `--date` in order
  first. `Persistent=true` does not backfill and does not make this worse.
- **Off-host backup is a go/no-go gate** for cutover (destination selected, a pair copied and
  verified there); the design stays local staging plus a verified off-host copy, with nothing
  implemented. After divergence the default is stop and diagnose; reverting authority to Git is an
  explicit, ordered, recorded decision, never a reverse import or a re-enabled schedule.
- **Cutover** is staged (prepare, freeze Git and import, one manual Daily, then timers) with
  **one authority at a time**: no dual-write and no synchronisation. A rollback after the first
  PostgreSQL Daily is an explicit data-authority decision, preferring to stop, preserve and
  diagnose.
