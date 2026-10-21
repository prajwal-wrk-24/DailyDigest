# CLAUDE.md

Guidance for Claude Code working in this repository.

## What this is

Strategic intelligence monitoring for DP World GCC, producing Daily and Weekly digests.
The authoritative specification is **`docs/BUILD_BRIEF.md`** - read it before any
substantial change. Architecture and the phased plan: `docs/architecture.md`.
Decision history: `docs/decisions/`.

## Current state

**V1 domain scope is frozen (ADR-0023). Milestone 5.7, the Macroeconomic & Trade Release
Tracker, was the last domain milestone. Milestone 6, the Daily Executive Digest, added the
reporting layer (ADR-0025). Milestone 7, the Weekly Executive Digest, added the second
report (ADR-0027). Milestone 8 is Objective End-to-End System Validation (ADR-0028).
Milestone 9A is Shadow Operation Readiness (ADR-0029, ADR-0030). The next milestone is M9B, 7-14
Day Scheduled Shadow Operation + Human Product Review**, then M10 V1 Production.
- **M8 validates machine and system correctness only. Subjective editorial and
  executive-usefulness review is deferred to M9B, on real shadow output.** Never add a
  MUST_INCLUDE, length, tone or preference gate to the M8 matrix, and never change a
  writer prompt for a subjective reason. M6/M7 editorial baselines stay historical.
- Do not enable the shadow schedule before M9B starts, and do not add delivery or
  notifications to anyone before M10.
- Do not start another domain.
- Do not start structured market data (time series, economic-data APIs, freight indices).
- Do not start any other V2 / Later Backlog item (`docs/BUILD_BRIEF.md` section 18)
  without a new ADR.
- Earlier documents use the brief's original milestone numbers; ADR-0023 maps them.
- Trade Corridors' deferred closure does not block V1 development.

**Milestone 4 (Verification, Deduplication and Tracking Decisions) is complete, including
the 4.1 closeout. Milestone 5 (Add Remaining Domains) has two domains closed: Government &
Regulation (including the 5.1 retrieval correction) and, in Milestone 5.3, Competitors &
Infrastructure scoped to ports and terminals. Milestone 5.4 adds Trade Corridors. It is
implemented and evaluated but not yet closed:** after its one calibration round,
verification report eligibility is 89%, one case under the 90% gate. Every other
extraction and verification gate passed. See
`docs/evaluations/milestone_5_4_trade_corridors_verification.md`. An independent
adjudication found both residual misses (tcv-12, tcv-18) to be genuinely ambiguous
boundaries rather than fixture defects, so no fixture was changed and the milestone
remains open. All four domains run through the same pipeline and differ only in
configuration, prompts and fixtures (ADR-0014, ADR-0015, ADR-0017, ADR-0018). Add one
domain at a time. Accepted
baselines: `docs/evaluations/milestone_4_baseline.md` (Shipping verification),
`docs/evaluations/milestone_5_government_regulation_extraction.md` and `..._verification.md`,
`docs/evaluations/milestone_5_1_freshness_fix_regression.md` (the Brave freshness
correction and its two-domain live regression), and
`docs/evaluations/milestone_5_3_competitors_infrastructure_extraction.md` and
`..._verification.md`. The Trade Corridors baselines are
`docs/evaluations/milestone_5_4_trade_corridors_extraction.md`, `..._verification.md` and
`..._retrieval.md`. The verifier prompt is shared, so compare
any verifier, prompt or materiality change against every domain's baseline, not just the
domain you changed.

**Milestone 5.5 adds Economic Zones & Industrial Cities** (ADR-0020). Every gate passed
on the first run with no calibration:
- extraction 24/24 with 100% recall, precision and type accuracy;
- cross-domain routing 7/7;
- verification 18/18 on every gate, with 0 false-positive matches.

The live smoke run was clean and left the canonical ledger unchanged. Its closeout proved tenant
lifecycle continuity (one CREATE, then UPDATEs, through construction, completion,
production and expansion; 7/7 live) and added exact, evidenced company aliases. It can
close; Trade Corridors' status is unchanged. Baselines:
`docs/evaluations/milestone_5_5_economic_zones_extraction.md`, `..._verification.md` and
`..._retrieval.md`.

**Milestone 5.6 adds Logistics** (ADR-0021). Marine Services is explicitly out of scope:
it has no domain, types or queries, and the Logistics extractor must reject it.
- Extraction passed every gate on the first run: 25 cases, 100% recall, precision and
  type accuracy.
- Routing passed 10/10, including an unowned towage/bunkering case.
- Verification first ran at 16/20 (v1). A calibration round (v2) strengthened four
  cases' evidence after the run. The closeout adjudication rejected v2: all four misses
  were fixture-label defects under the pre-existing policy (lone secondary reports are
  MONITOR; an opening contradicted by the company's own announcement is REJECT).
- `logistics_verification_v3.jsonl` keeps every v1 input and corrects only those four
  labels. It was run once and passes every gate: decision 20/20, tracking 19/20, 0
  false-positive matches, 0 invented dates.
- The smoke run added GWC's evidenced group names as aliases, and left the canonical
  ledger unchanged.

It can close. Baselines: `docs/evaluations/milestone_5_6_logistics_extraction.md`,
`..._verification.md` and `..._retrieval.md`.

**Milestone 5.6.1 (Known Name (Alias) Normalization) is complete.** It is a cross-domain
identity fix, not a domain (ADR-0022, `docs/evaluations/milestone_5_6_1_name_alias_normalization.md`).
One resolver in `config/schema.py` backs every registry's `find()`. "A (B)" resolves only
when A and B each match exactly and match the same entry. It replaced the corridor-only
split, which had matched on one part. A before/after snapshot of every fixture's keys,
shortlists and queries (543 items) was identical.

**Milestone 5.4.1 (Within-Run Duplicate Protection) is complete. It is a cross-domain
correctness milestone, not a domain, and leaves M5.4's deferred status unchanged** (ADR-0019,
`docs/evaluations/milestone_5_4_1_within_run_dedup.md`).
- One canonical URL is extracted once, and the repeats' queries are kept as
  `duplicate_origins`.
- Then `verification/consolidation.py` groups one run's candidates that describe the
  same development, before shortlisting.
- One group gets one shortlist, one evidence packet, one Sol call and at most one plan.
- The frozen fixture `evals/cases/within_run_consolidation_v1.jsonl` gates it at 100%
  grouping and zero false merges.
- Before any write, `apply_plans` runs a CREATE-collision preflight
  (`verification/preflight.py`). If two CREATE plans may be one development, the whole
  batch is refused and nothing is written.

**Brave freshness values must be one of `FRESHNESS_CODES` in `providers/brave.py`**
(`1→pd`, `7→pw`, `31→pm`, `365→py`) - never a hand-built string. An unsupported
`freshness_days` raises `ValueError` before any request is sent, rather than silently
constructing an undocumented value (Milestone 5.1 corrected a `pd7`-shaped bug in this).
Freshness is a retrieval filter on Brave's own page-age metadata, never evidence of
underlying event recency - it does not change what extraction or verification decide
(`docs/architecture.md` §7.1a).

**Milestone 5.2 added Exa as a second, shadow-only `SearchProvider`** (ADR-0016) and a
manual Brave vs Exa comparison (`verification/shadow.py`). **Brave remains the production
default** (`collection.search_provider: brave`). Exa is never blended, routed to or used
as a fallback. `EXA_API_KEY` comes from the environment only. The baseline,
`docs/evaluations/milestone_5_2_brave_vs_exa_shadow.md`, found the providers
complementary on one run (outcome B, low confidence). Exa reaches current news-agency
pages that Brave's `site:` sweeps miss, while general discovery was level. The
recommendation is more shadow data before any provider decision.

**Milestone 5.7 adds the Macroeconomic & Trade Release Tracker** (ADR-0024).
- **Scope.** It tracks releases of a curated registry, `config/economic_indicators.yaml`:
  18 issuers and 20 indicator families across the GCC, six countries, Dubai and Abu
  Dhabi. The release announcement is the event; no structured data is ingested.
- **Extraction** passed every gate after its one calibration round: 30 cases, schema
  30/30, recall and precision 22/22, stage, indicator, period and issuer 22/22, and 0
  invented dates or previous values. The first run failed 9/30 on schema: the prompt did
  not ask for `reason_for_candidate`.
- **Routing** passed 18/18.
- **Verification** v1 scored 20/20 on decisions and every accuracy gate, but had one
  invented-date failure. It was a label defect: the evidence stated the date.
  `macro_trade_verification_v2.jsonl` keeps every v1 input, corrects that label, and
  passes every gate at 20/20.
- **Lifecycle:** `macro_trade_release_lifecycle_v1` passed 7/7 live.
- **Smoke:** the live smoke run was clean and left the canonical ledger unchanged.
- **Status:** it can close.
- **Baselines:** `docs/evaluations/milestone_5_7_macro_trade_extraction.md`,
  `..._verification.md` and `..._retrieval.md`.

**Milestone 9A adds Shadow Operation Readiness** (ADR-0029,
`docs/evaluations/milestone_9a_shadow_readiness.md`, `docs/operations/shadow_runbook.md`).
- **One command**, `python -m daily_digest.shadow {init,daily,weekly,status,resolve}`,
  composes the existing stages: all seven domains into a staged copy of an isolated
  shadow Story Ledger, the Daily Digest, then promotion and a durable record; the Weekly
  Digest from the retained completed daily runs. Never rebuild a stage inside it.
- **Shadow state lives on the orphan `shadow-state` branch**, never on `main` and never
  in `state/`. One commit per run outcome, pushed without force; refused if the branch
  moved. A run refuses any directory touching the canonical state directory.
- **Identity and windows:** `shadow-daily-<D>-asia-dubai` reports the completed day
  `[D-1 00:00, D 00:00)` Asia/Dubai; `shadow-weekly-<start>-<end>-asia-dubai` is exactly
  its seven daily windows. Windows follow from the run id alone, never from runtime;
  verdicts carry the run's logical time (last hour of the window), real times are in the
  record. A completed window is never processed again (`ALREADY_COMPLETED`). While a
  daily is BLOCKED, later runs return `WAITING_ON_BLOCKED`; only a person retries
  (`--retry-blocked`) or abandons it. A weekly waits (`WAITING_ON_DAILY`) until its seven
  days are settled.
- **Collision decisions:** a person may record `ALLOW_DISTINCT` for one exact pair a
  BLOCKED run reported (`allow-distinct`, fingerprint of both sides' source URLs), **except a
  hard release-identity collision, which is refused: one release identity is one story**
  (ADR-0029 amendment; a retry also ignores an older decision on one). Never
  waive by entity, domain or wildcard, never decide automatically, and never weaken the
  preflight itself (ADR-0019 amendment).
- **Fail fast:** `insufficient_quota` is a non-retryable `ProviderQuotaExhaustedError`;
  the orchestrator's wrappers abort a run on any non-item provider failure.
- **Early signals:** extraction admits credible developing signals
  (`early_signal_extraction_v1.jsonl`); it still never decides MONITOR.
- **Workflow:** `.github/workflows/shadow.yml`, concurrency group `shadow-state`.
  Scheduled since M9B (daily `0 1 * * *` = 05:00, weekly `30 3 * * 0` = Sunday 07:30
  Asia/Dubai; the job derives `KIND` from the cron) and still runnable by hand.
- **Duplicates (closeout, ADR-0030):** a cheap model (Luna) adjudicates the ambiguous
  group pairs consolidation leaves; SAME merges before Sol. The preflight is a backstop
  that flags, and only a release-identity collision still blocks a day.
- **Status: can close.** Every readiness gate holds. The live all-seven-domain daily on
  the fixed window completed: 27 stories, digest published, and the L'IMAD and Dunkirk
  duplicates merged automatically (26 adjudicator calls, 0 false merges found). The
  same-window rerun was ALREADY_COMPLETED with zero calls, and the canonical ledger was
  unchanged. The early-signal invented date is an approved stochastic-variance exception,
  not a passed gate. The evaluation's section 16 lists the M9B observations.

What exists: packaging, configuration, logging, the `daily_digest.models` data
contracts, the JSONL Story Ledger, collection (Brave), candidate extraction
(`gpt-6-luna`) and verification (`gpt-6-sol`), for the seven V1 monitoring domains:
- Shipping & Maritime;
- Government & Regulation;
- Competitors & Infrastructure (ports and terminals);
- Trade Corridors;
- Economic Zones & Industrial Cities;
- Logistics;
- Macroeconomic & Trade Releases.

**Milestone 6 adds the Daily Executive Digest** (ADR-0025,
`docs/evaluations/milestone_6_daily_digest.md`), and corrects the shared MONITOR
semantics before closing (ADR-0026, `docs/evaluations/milestone_6_monitor_semantics.md`).
M6 can close: the final frozen MONITOR correction (commit `72d6155`) passed every verification gate in one complete rerun, and every Daily Digest gate passes. It is the reporting pipeline, downstream of
the intelligence pipeline: verified developments and bounded ledger context in, a
validated report out. It never searches, verifies or writes the ledger.

**Milestone 7 adds the Weekly Executive Digest** (ADR-0027,
`docs/evaluations/milestone_7_weekly_digest.md`). It says how the most important stories
evolved across the week, where the Daily Digest says what changed today.
- **Sources.** It is built from verified developments and Story Ledger history, **never
  from Daily Digest prose or selection**.
- **Unit.** One bundle per story, one body item at most.
- **Evaluation.** Every gate passed on the frozen fixture (`weekly_digest_v1.jsonl`)
  after its one calibration round, a single prompt rule against unsupplied comparatives.
- **Status:** it can close.

What does not exist, by design:
- yet: delivery (M10);
- not in V1: structured market data, Geopolitics & Security, Marine Services and further
  domains;
- an Anthropic provider - V1 serves both model stages from OpenAI (ADR-0013).

**Milestone 8 validates the whole system objectively** (ADR-0028,
`docs/evaluations/milestone_8_end_to_end_validation.md`).
- **Harness.** `daily_digest.e2e` runs the frozen scenario `evals/cases/e2e_week_v1.json`
  across a simulated week on one scratch Story Ledger, through the real extraction,
  consolidation, shortlist, evidence, verification, mutation, preflight, ledger and
  reporting code. Only search results, evidence and model answers are frozen. A
  replayed verdict names its story by key; the harness resolves it to the id minted
  earlier in the run.
- **Boundaries.** Nothing in the product imports `daily_digest.e2e`; the harness writes
  the ledger only through `apply_plans`, and refuses the canonical state directory.
- **Gates** (`e2e/gates.py`) are objective only and grouped A-E. A gate with nothing to
  measure fails. Every gate has a negative control (`tests/test_e2e_gates.py`).
- **`apply_plans` is all-or-nothing** through `StoryLedger.atomic()`: one write per batch,
  memory and file restored on any failure, no write when nothing changed.
- **A run the preflight refused is not reportable.** `read_verified` raises
  `BlockedRunError`; leave the run out until it is reviewed.
- **M8's M9 prerequisites are resolved in M9A:** `insufficient_quota` is non-retryable,
  and the shadow run record makes a retried window a no-op.

**The test suite makes no external API calls** and must stay that way.

**The PostgreSQL runtime store is selectable, never the default** (ADR-0031,
`docs/operations/database.md`). `daily_digest.db` has connections, ordered SQL migrations
(`src/daily_digest/db/migrations/`, applied migrations are immutable) and the schema with
least-privilege grants; `shadow.postgres.PostgresRuntimeStore` is the `RuntimeStore` over it.
`python -m daily_digest.shadow ... --runtime postgres` selects it (explicitly: the default is
`git`, nothing is detected), from `DAILYDIGEST_RUNTIME_DATABASE_URL` (the runtime role, no
password; never `DAILYDIGEST_DATABASE_URL` or `DAILYDIGEST_TEST_DATABASE_URL`). A command never
migrates: a database behind the code is refused before any provider is built. The JSONL/Git
runtime is unchanged and is what M9B runs, so M9B is untouched. No production or shadow
database exists and no cutover has happened (the importer and the production foundation below
are prepared, not run).
- **The store's rules.** One global advisory lock per command, taken in `verify()`. No SQL
  transaction is ever open across provider work. Stories are an in-memory snapshot; nothing
  is written until the one completion transaction, which compare-and-swaps
  `runtime_state.version`. FAILED and BLOCKED attempts persist control state only: never
  stories, canonical verdicts or a digest. Never read a run's files to decide anything.
- **A file store ignores `RunOutcome`.** The orchestrator builds one only when the store has
  `wants_outcome`. Never make a file store depend on it.
- **Tests that need a server** are marked `postgres`, deselected by default, need an
  explicit `DAILYDIGEST_TEST_DATABASE_URL`, and **may only ever run against
  `dailydigest_test`** (never `dailydigest_dev`, shadow or production). Never weaken that
  guard in `tests/postgres_support.py`. The default suite omits `shadow/postgres.py` from
  coverage; `pytest -m postgres --cov-config=tests/postgres.coveragerc` requires it at 100%.
- **The shadow package never calls a method named like a ledger write** (`_write`,
  `create_story`, ...): a test enforces it, so the store's SQL step is `_apply`.
- **The importer is explicit and not a cutover** (`import-state`, `verify-import`;
  `shadow/importer.py`, `shadow/import_postgres.py`, `docs/operations/database.md`). It reads a
  prepared **clean Git checkout of one commit** (its top level; a plain directory only with the
  explicit `--allow-plain-directory`, and a `.git` Git cannot inspect is refused, never read as
  plain), fetches nothing, and fills an **empty** PostgreSQL runtime database in one transaction
  as the runtime role, reconciling every built row with the stored row before it commits
  (`--dry-run` is the same code path, rolled back). Ids and order are preserved; provenance is
  proved by the reporting layer's exact mapping or the import refuses; what Git never stored
  stays NULL or is listed in `GAPS`. Never merge into a non-empty database, never clear one,
  never infer provenance from anything looser, never weaken the source check (the state files
  must equal `git ls-tree HEAD`, whatever Git's ignore settings say), and never run it from a
  Daily or Weekly.
- **The production foundation is prepared, never run by code** (`deploy/`,
  `docs/operations/vps_production.md`, `cutover.md`, `backup_restore.md`). Production lives under
  `/home/pj/dailydigest/` (a separate pinned checkout `app/`, `env/`, `artifacts/`, `backups/`),
  runs as `pj`, and loads secrets only through `EnvironmentFile=`; the runtime login
  (`dailydigest_prod_app`, a member of `dailydigest_app`) is never the migration login
  (`dailydigest_prod_migrate`), and the services see only a runtime-only passfile. The systemd
  units are oneshot batch jobs with **no automatic retry** (exit 7 may be UNCERTAIN, exit 9 is a
  clean busy stop, a rerun can spend) and the timers are disabled until the cutover runbook enables
  them in stages. There is **one authority at a time: no dual-write, no Git↔PostgreSQL sync**, and a
  rollback after the first PostgreSQL Daily is an explicit data-authority decision (default: stop
  and diagnose, never "switch Git back on"). **Required before cutover:** `pg_hba.conf` `reject`
  rules confining the production logins to `dailydigest_prod` (a production login inherits
  `CONNECT` to dev and test through `dailydigest_app`, and revoking `PUBLIC` does not stop it), a
  verified **off-host** backup, and the freeze order (disable the Git schedule first, prove it idle,
  then record `FINAL_SHA` and re-check it before the import and the first live Daily). **The
  missed-day rule:** a dateless Daily runs today and a missing earlier day does not block it, so
  missing dates must be run with `--date`, in order, before a later day completes, or they can only
  be abandoned. Never create
  the production database, install or enable a unit, or run the final import outside that
  runbook. Backup scripts take an explicit database, refuse a password in a DSN, and restore only
  into an empty, different, disposable database.
- **CI runs the PostgreSQL suite and it is a required check** (`PostgreSQL 16 tests` in
  `.github/workflows/ci.yml`; pinned by `tests/test_ci_workflow.py`): PostgreSQL 16, Python 3.12,
  roles and database from `deploy/ci/setup_test_database.sh`, the schema from the project's own
  `db migrate`, then `pytest -m postgres --cov-config=tests/postgres.coveragerc` with the 100%
  threshold unchanged. It uses no secret and no provider key.
- **Commands under `--runtime postgres`.** One `ExitStack` closes the telemetry clients, then
  the sink, then the store (the lock). Providers are built lazily after `verify`, so
  `ALREADY_COMPLETED` and a busy runtime (`RUNTIME_BUSY`, exit 9, nothing ran) build none and
  open no telemetry connection. `status` takes no lock. A connection lost during the final
  commit is an UNCERTAIN outcome (exit 7), never "failed": for a completed run rerun the
  same command (`ALREADY_COMPLETED`); for a failed/blocked attempt or a control change inspect
  `status` first.
- **Provider-call telemetry is wired only into `--runtime postgres`** (ADR-0032, migration 0002,
  `daily_digest.telemetry`, `db/telemetry.py`, `config/pricing.yaml`). One append-only
  `provider_calls` row per *actual* request, recorded at the injected `httpx` client
  (`TelemetryClient.send`), never in the providers' retry loops. It is non-authoritative: it
  must never decide a run's status, Story state, a digest, the version check or
  `ledger_version`, and a failure to record it must never fail a run (the sink is
  fail-open). It must never use the advisory-lock connection, and `ALREADY_COMPLETED` opens
  none. Only `--runtime postgres` Daily and Weekly create a sink
  (`live_providers(..., telemetry=, pricing=, stack=)`), and `config/pricing.yaml` is loaded
  only then (`load_pricing_config`), never by `load_registries`, so the Git runtime has no
  dependency on it. The first real run must inspect the recorded `service_tier` before any
  request tier is considered; provider requests are unchanged.
  The verification stage may run on OpenAI Flex (`stages.verification.service_tier`, ADR-0033,
`docs/operations/flex.md`; enabled `flex` on 2026-10-20). Only a confirmed 429 "Resource Unavailable" on a Flex request
falls back, once, to Standard; a timeout, 5xx or ambiguous 429 never changes tier. The tier a response
reports, not the one requested, prices the call. Unknown usage is NULL, never 0; an unpriced call is NULL, never 0; `estimated_cost_usd` is
  an estimate at list price (never "billed"), with its `pricing_basis` snapshot, and prices
  are changed by adding an entry with a later `effective_from`. `ProviderUsage` and
  `domain_runs.usage` stay as the aggregate summaries and disagree with `provider_calls` by
  design.

## Working rules

Work **one milestone at a time**. Do not silently proceed into the next milestone.

For substantial tasks:

1. Read this file and the relevant sections of `docs/BUILD_BRIEF.md`.
2. Inspect existing code.
3. Enter plan mode and state which files will change.
4. Implement only the requested milestone.
5. Add or update tests.
6. Run all checks (below).
7. Inspect the diff.
8. Update documentation and add an ADR for any architectural decision.
9. Summarise completed work, unresolved issues and the next milestone.

Commit before starting the next milestone.

## Checks

All four must pass before any commit. CI runs exactly these.

```bash
ruff check .            # lint
ruff format --check .   # formatting
mypy                    # static types (strict mode)
pytest                  # tests + coverage
```

## Conventions

**Add structure at first real use.** Do not create empty packages or placeholder config
files for future milestones. `docs/architecture.md` records the intended end state; the
milestone that first implements a capability creates its package and config file.

**Configuration has two disjoint layers.** No key appears in both, so there is no
precedence chain:

- `config/*.yaml` - application behaviour. Version-controlled, non-secret. Typed by
  `daily_digest.config.schema`, loaded by `daily_digest.config.loader`.
- Environment / `.env` - credentials and deployment context, via
  `daily_digest.config.Settings`.

Config models are `extra="forbid"` and frozen: a typo fails loudly instead of silently
falling back to a default.

**Never store secrets in the repository.** `.env` is gitignored; `.env.example` carries
variable names only. In automation, credentials come from GitHub Secrets.

**Keep deterministic work in Python.** Models are for language interpretation,
classification, verification, reasoning and synthesis - not for anything ordinary code
handles (brief section 3).

**Do not build abstractions for hypothetical future requirements** (brief section 13).

**Structured handoffs between stages.** Pass validated Pydantic objects, not narrative
text. Validate model output before persisting it or passing it on (brief section 4.3).

**Provider neutrality.** Do not hard-code providers in application logic. Stage-to-model
assignment lives in `config/models.yaml` (brief section 4.1).

**Two state vocabularies, never interchangeable.** `VerificationDecision`
(NEW/UPDATE/DUPLICATE/STALE/MONITOR/REJECT) describes incoming evidence. `StoryStatus`
(ACTIVE/MONITORING/CLOSED) describes a persisted development. Story status is set
explicitly; never infer it from a candidate decision. See `docs/architecture.md` section
6.2.

**Canonical ids are minted by application code**, never supplied by a model. Use the
`new_*_id()` helpers in `daily_digest.models.identifiers`.

**Monitoring domains share one pipeline.** A monitoring domain (`MonitoringDomain`) is the
unit a run is scoped to. It is not an `IntelligenceDomain`, which classifies events.
Everything about a domain is configuration: its profile in `config/monitoring_domains.yaml`,
its sources via `monitored_by` in `config/sources.yaml`, its materiality section, its event
types, its extraction prompt and its fixtures. Never add a domain-specific collector,
extractor, verifier or pipeline. `tests/golden/` pins Shipping & Maritime's model inputs.
If adding a domain moves them, that is a Shipping behaviour change needing its own
justification and re-evaluation (ADR-0014).

**Competitor identity is deterministic** (ADR-0017). `config/competitors.yaml` is the
competitor analogue of `carriers.yaml`: name-and-alias queries, verified official domains
(never added from memory), and `CompetitorsConfig.canonical_key`. The shortlist compares
entities through that key, so a configured competitor's aliases are one entity. Never ask
a model for a canonical identity, and never rewrite the model's entity strings. A shared
operator or port is a reason to compare, never a match.

**Logistics providers are competitors, scoped by domain** (ADR-0021). `competitors.yaml`
is the one company registry for every domain that searches by competitor:
- `monitored_by` (required) decides who searches for a company. Pass
  `competitors.for_domain(domain)` only to query construction; identity always uses the
  whole registry.
- Never add a fourth company registry.
- A division trading under the group's brand is the group ("DHL Supply Chain" = DHL
  Group). A separately branded subsidiary (CEVA, Noatum, Schenker) is never an alias, and
  "CEVA" alone never is.
- New aliases cite first-party `alias_evidence`. Matching stays exact: never parse
  "Name (Alias)" strings.

Ownership follows the event, not the company:
- Maersk's ocean service is Shipping's, while its warehouse or a forwarder it buys is
  Logistics';
- a logistics provider's facility in a zone is Logistics', while the zone's own
  warehousing is Economic Zones'.

Marine services (towage, pilotage, ship agency, bunkering, vessel repair, offshore
vessels, dredging, harbour craft) belong to no domain. The routing fixture marks such a
case `owner: null`.

**Corridors are one registry, scoped by domain** (ADR-0018). `config/corridors.yaml`
serves Shipping's lane queries and Trade Corridors' corridor identities. Each corridor's
`monitored_by` decides which domains see it. Pass `corridors.for_domain(domain)` to the
extractor, never the whole registry, because another domain's extraction context would
move. The Shipping golden input pins that line. Corridor identity is
`CorridorsConfig.canonical_key`, applied through the shortlist's `corridor_key`. The model
names corridors as the source does, and is never asked for a canonical corridor. A shared
corridor, country or operator is a reason to compare, never a match. **Ownership follows
the central development, not the companies involved:**
- a carrier's service or routing is Shipping's;
- a terminal's capacity or concession is Competitors & Infrastructure's;
- a national customs rule is Government & Regulation's;
- corridor-level connectivity is Trade Corridors'.

**Zone identity is deterministic** (ADR-0020). `config/economic_zones.yaml` is the zone
analogue of `competitors.yaml`. It holds name-and-alias queries, verified official
domains, and `EconomicZonesConfig.canonical_key`, folded into the entity keys after
competitors: `competitor_entity_key(competitors, zones)` and
`consolidation_entity_key(..., zones=)`. Pass `zones` wherever `competitors` is passed.
Never make a bare place name that a port or town shares ("Jebel Ali", "Sohar", "Duqm") an
alias; `reserved_names` rejects it. Never make a sub-zone an alias of its parent. A shared
zone is a reason to compare, never a match. Ownership:
- a zone law, SEZ regulation or tax rule is Government & Regulation's;
- a berth beside a zone is Competitors & Infrastructure's;
- a rail link from a zone is Trade Corridors'.

`python -m daily_digest.extraction.routing` checks this. The config holds no tenants,
parcels, boundaries or capacities.

**Known company aliases are explicit and exact** (ADR-0020 amendment).
`config/entity_aliases.yaml` lists companies in no other registry that a cited source
establishes under several names ("SABIC AN" = "SABIC Agri-Nutrients"). They fold into the
same two key builders (`aliases=`). Every group needs `https://` evidence. Never list an
`ambiguous_names` entry ("SABIC") as an alias. Never infer aliases from text or take them
from a model. Matching is exact casefold, never by prefix or initials. A tenant project is
one story: later stages are UPDATE milestones on it, with no per-stage event types.

**"Name (Alias)" is normalization, never discovery** (ADR-0022). Every registry's `find()`
goes through `_resolve` in `config/schema.py`. The whole text is matched exactly first.
Only for exactly one terminal parenthetical are both parts matched, and both must name
the same entry. Never resolve on one part. Never infer an acronym or parse descriptive
text ("formerly", "subsidiary of", a country). Never add a second, registry-specific
parenthesis rule.

**A release story is one indicator for one reference period** (ADR-0024).
- **Identity.** `ReleaseIdentity` (indicator + period, e.g. `uae-gdp|2026`,
  `saudi-cpi|2026-08`) identifies the story. The indicator fixes the geography.
- **Stages are milestones.** Forecast, estimate, official figure and revision each
  attach to the story with their own `IndicatorRelease` facts. A revised forecast is a
  FORECAST. The next period is a new story.
- **Periods keep their granularity.** Never link an annual forecast to a quarterly figure.
- **Release identity is a match, not a hint.** The shortlist never offers another
  period's release story. Validation refuses a second story beside a same-identity one.
  Consolidation groups coverage by identity, stage and issuer; the preflight collides on
  identity.
- **Comparability.** Figures use configured measure ids, which fix basis and unit.
  Compare only equal ids (`ledger/releases.py`), with exact relations only: no tolerance
  band, averaging, score or judgement of the economy.
- **Previous values.** Keep one only where the source states it. Never reconstruct a
  series, and never open a story for a period quoted for comparison.
- **Registry.** Issuers are curated: official offices, IMF, World Bank, UNCTAD, GCC-Stat,
  and a PMI's compiler. Never add a commercial forecaster. Verify every domain before
  adding it.
- **Isolation.** Only a profile with `tracks_indicator_releases` receives the registry
  (`MonitoringDomainConfig.indicators_for`), so no other domain's inputs move. Issuers are
  never mandatory sources.
- **Materiality.** A genuine new release of a configured indicator is reportable and
  trackable however small the move. Never calibrate towards rejecting small moves.
- **No structured data.** Never add time series, economic-data APIs or a separate macro
  ledger in V1.

**Within-run duplicates are collapsed deterministically and conservatively** (ADR-0019).
URL dedup uses `canonical_url`, a comparison key only; never rewrite the original URL.
Event consolidation is pure Python over extracted fields and configured aliases. Never
add a model call, embeddings or fuzzy clustering to it. When uncertain, keep candidates
apart: a false merge is a hard failure on the fixture, a missed merge is an accepted
conservative miss. Do not add an event-type compatibility matrix. A group of one must
stay the candidate exactly as extracted. Consolidation never reads the ledger and never
decides NEW/UPDATE/DUPLICATE; the historical shortlist still does that job.
The CREATE-collision preflight is the second, deliberately broader layer. It may
refuse a batch; it never merges, picks, downgrades or drops a plan. It never examines
UPDATEs, and it never limits a run to one CREATE. Keep `apply_plans` all-or-nothing.

**The ambiguous duplicate tail is adjudicated by a cheap model** (ADR-0030, shadow
operation). `verification/adjudication.py` runs after consolidation and before Sol.
- Only pairs of groups the preflight's rule (`possible_duplicate_reasons`) calls possible
  duplicates are asked, never release pairs; everything code settles costs zero calls.
- The model (`duplicate_adjudication`, Luna) answers SAME_DEVELOPMENT,
  DIFFERENT_DEVELOPMENT or UNCERTAIN with a reason, and nothing else.
- Only SAME merges, by complete linkage, through `_build_group`. UNCERTAIN, DIFFERENT and
  any failure keep groups apart; never merge on UNCERTAIN.
- Decisions are cached by `dfp_` fingerprint (both sides' canonical URLs), per model and
  prompt; errors are never cached.
- Never move this into `consolidation.py`, never widen what the model decides, and never
  add embeddings or a second adjudicator.
- `apply_plans(collision_policy=)`: `REFUSE_ALL` (default, every non-shadow caller) or
  `REFUSE_HARD_ONLY` (shadow). Under the latter a possible duplicate is applied as
  separate stories and flagged; only a hard collision (two stories for one release
  identity, `is_hard_collision`) refuses the batch. Do not add another hard condition
  without an ADR.

**Event types are configuration, not an enum.** Models validate the shape; membership is
checked against `config/event_types.yaml` at the boundary holding the registry. Each
type's `description` (semantics distinguishing it from adjacent types) lives there too,
and only there - `extraction/context.py` reads it at call time rather than duplicating
taxonomy-specific text in the prompt.

**Collection and extraction output is transient, and never reaches the ledger.** Search
results and extraction decisions are not stored; the ledger holds only developments
verification judged worth tracking. Neither `daily_digest.collection` nor
`daily_digest.extraction` may import `daily_digest.ledger` - a test enforces this against
each package's import graph. "Reportable" and "worth tracking" are separate questions,
both for verification to answer. See `docs/architecture.md` section 6.1a and ADR-0008.

**Extraction decides relevance and content only.** Never NEW/UPDATE, duplicate status,
materiality or Story Ledger fit - those are verification's questions (ADR-0011). The
model is asked for `ExtractionOutcome`, a narrower schema than `CandidateEvent`; never
widen what the model is asked for to include application-owned fields (`candidate_id`,
`intelligence_domain`, `sources`, `collection_method`).

**Never call a live API from a test.** Provider tests use `httpx.MockTransport`; an
autouse fixture blocks real transports, and live tests are marked `integration` and
deselected by default. Credentials are read from the environment at the point of use,
never from YAML.

**The Story Ledger.** `state/story_ledger.jsonl` is canonical version-controlled state
(ADR-0005). Never hand-edit it, and never add a public API that writes the file
directly - all mutation goes through `StoryLedger` operations, which preserve history
and write atomically. **Tests must use `tmp_path`**; a session fixture fails the run if
the canonical ledger is modified. Nothing secret may ever be written into a story.

**For provider API behaviour, consult current documentation** rather than remembered
syntax - verified against primary source (SDK type definitions), not summarised docs,
for anything load-bearing (see ADR-0010). `candidate_extraction` (`gpt-6-luna`) and
`verification` (`gpt-6-sol`, high reasoning effort) are pinned to real models, and so is
`daily_writer` (`gpt-6-sol`, ADR-0025) and `weekly_writer` (`gpt-6-sol`, ADR-0027). One
`OpenAIProvider` serves both stages - do not add a second provider implementation, model
router or escalation path without evaluation evidence asking for it.

**A model never writes the Story Ledger.** Verification produces a judgement; a
`LedgerMutationPlan` is derived from it deterministically in Python, and only
`verification/mutations.py` may apply one. An import-graph test confines ledger access to
that module and the smoke entry point. `should_track`, not the decision alone, gates
creation - the ledger holds developments worth following over time, not every candidate.

**Contradictory model output fails; it is never coerced.** Structured Outputs settles
shape, `verification/validation.py` settles coherence. A contradiction gets one bounded
repair attempt and is then recorded as a failure with the rules it broke. Silently fixing
it would make a confused verifier score as accurate (ADR-0013).

**An occurrence date may be unknown** (ADR-0012). `StoryEvent.event_date` and
`StoryMilestone.occurred_on` mean only when the real-world event happened, and are never
defaulted from a publication date, a retrieval date, `first_seen` or today. A known date
is never overwritten - `StoryLedger.update_state` fills an unknown one and ignores the
rest.

**The reporting layer cannot bypass verification** (ADR-0025). `daily_digest.reporting`
imports no collection, extraction, search provider, evidence, shortlist, verifier or
mutation module, and never calls a ledger write. A test enforces this against the import
graph. Rules:
- **Eligibility is Python's.** A development reaches the writer only if it was verified
  inside the explicit `ReportingWindow`, is not REJECT, STALE or DUPLICATE, and is
  `report_eligible`. `should_track` alone never qualifies. `DigestDevelopment` cannot be
  constructed otherwise. Never let the writer see an excluded development, a search
  result or a URL.
- **One story is one entry**, linked to the ledger only by the mutation layer's exact
  provenance (`canonical_event_id`; a created story's `first_seen == verified_at`).
- **Section routing is Python's** (`route_section`). Never add a section field to the
  writer's schema.
- **Release context comes from `ledger.releases`.** Never ask the writer to reconstruct
  expectations, outturns or comparisons from prose.
- **The writer only selects and words.** Every reference is bound to the packet. Every
  entry is either in the body or omitted with a reason. The writer never re-verifies.
- **Fail, never coerce.** `reporting/validation.py` refuses a draft, with one repair,
  for:
  - a bad reference;
  - a duplicate or orphaned item;
  - a broken cap;
  - a URL;
  - **any number or date absent from the entry's supplied facts**
    (`reporting/grounding.py`).

  Never trim or patch a draft into compliance, and never publish a partially validated
  digest.
- **Python owns layout, links and release figure lines.** The writer never emits
  Markdown.
- **A quiet day needs no model:** it is the fixed low-news text.
- **Digests are run artefacts** (`digests/`, gitignored). M6 does not record
  `DigestAppearance` on stories.
- **Watchlist.** Report-eligible MONITOR developments go here (at most 3), written as
  developing intelligence. Validation refuses a Watchlist item whose headline or
  development reads as established.

**MONITOR is an evidentiary state, not a reporting verdict** (ADR-0026). Never revert to
"MONITOR = never report", and never to "a future implementation date = MONITOR".
- **Two orthogonal questions.** The decision says how established a development is;
  `report_eligible` says whether executives should know now.
- **What MONITOR is.** A credible developing signal: proposed, in talks, tendered,
  reported but awaiting confirmation, or unfolding.
- **Established is not the same as happened.** A development formally decided, signed,
  awarded, adopted or officially announced is established even if it takes effect later.
  It is NEW or UPDATE under the normal rules and the domain's event-stage taxonomy. A
  formal step towards a decision (draft, tender, shortlist, filing, preferred bidder,
  confirmed talks) is MONITOR. The rule is shared; never add a domain exception.
- **What stays REJECT.** Weak rumour, uncorroborated speculation, commentary and scheduled
  future events. Never promote them to MONITOR to fill the Watchlist.
- **Invariants** (`verification/validation.py`).
  - **Every MONITOR is tracked**, report-eligible (Watchlist) or not (kept internally). A
    signal not worth following is REJECT.
  - A MONITOR matched to a story carries `material_change` and extends that story
    (`plan_for` → UPDATE plan). It never opens a second one.
  - DUPLICATE, STALE and REJECT are never report-eligible.
- **Limitation.** Verification does not move story status: a confirmed or collapsed
  developing story stays MONITORING. Never read `MONITORING` as "unresolved". Take
  lifecycle context from the latest verified milestone and the story's history, as the
  Weekly Digest's `StoryLifecycle` does, and never infer status from prose.
- **Baselines.** `docs/evaluations/milestone_6_monitor_semantics.md` (the current domain
  verification fixtures are shipping v3, government v2, competitors v2, logistics v5, and
  the cross-domain `monitor_semantics_v2`, which includes established-future-action
  cases gated at zero MONITOR). The final frozen rerun passed every gate: Shipping 28/28
  with 0 invented dates, focused tracking 24/25, weak rumour and future action → MONITOR 0.

**The Weekly Digest aggregates by story, from verified developments and the ledger,
never from Daily Digests** (ADR-0027).
- **Independence.** The weekly package imports no Daily Digest packet, draft, digest,
  renderer or artefact, and `assemble_weekly_input` takes no digest. A development the
  Daily Digest omitted for space must stay a weekly candidate (a regression test pins
  this). Never add a weekly search.
- **Window.** An explicit `ReportingWindow` (`Asia/Dubai`). A development belongs to the
  week when it was *verified* inside it, and ledger history after the end never leaks in.
  Core logic never reads the clock.
- **One story, one bundle.** A story is a writer candidate only when at least one of its
  developments this week is report-eligible and not REJECT, STALE or DUPLICATE. Its other
  verified milestones are **context only** and can never become items of their own.
  `should_track` alone never qualifies.
- **End state.** `StoryLifecycle` comes from the latest verified milestone:
  - MONITOR is DEVELOPING; NEW or UPDATE is ESTABLISHED;
  - never read `StoryStatus`, and never show it to the writer;
  - an UPDATE is not good news by default: it may confirm, delay, cancel or end a story.
- **Routing is Python's** (`route_weekly_section`):
  - an open report-eligible signal, or a carry-forward, goes to Watch Ahead;
  - a macro release goes to Macro & Trade Weekly Pulse;
  - a story first seen this week goes to New Developments;
  - otherwise, Story Progression.

  Watch Ahead can never hold an established story.
- **Carry-forward is by eligibility, never Daily appearance.** A report-eligible MONITOR
  from a supplied earlier run, still the story's open state at the week's end, with
  nothing reportable this week. It is marked and dated. Do not add an age threshold
  without evaluation evidence.
- **Bounded history.**
  - Before the week: the origin and the start-of-week state (`max_prior_milestones`).
  - Inside it: `max_week_milestones`, keeping first, last and every transition.
  - Never send the whole history.
- **Macro.** Release context comes from `release_history`, with expectations paired **by
  issuer**. Python renders the figure lines. Another reference period is another story.
- **The writer only selects and words.**
  - Grounding covers each story's block plus the reporting period; a bullet is grounded
    in the stories it cites.
  - It never introduces a premise about DP World, and never implies a comparison with an
    earlier state the bundle does not supply.
  - Fail, never coerce, with one repair.
- **Source conflicts** are passed as the verifier recorded them, never parsed.

**Shadow operation is isolated, recorded and never delivered** (ADR-0029).
- Never point a shadow run at `state/`; the shadow ledger is `state/story_ledger.jsonl`
  on the `shadow-state` branch. Never merge that branch into `main`.
- Never hand-edit a shadow ledger or `shadow_runs/*/record.json`; act only through
  `python -m daily_digest.shadow`. Never force-push the shadow branch.
- Only a COMPLETED run promotes its staged ledger, and only after its digest validates.
  A BLOCKED or FAILED run writes its record and diagnostics, never a digest.
- Never weaken the CREATE-collision preflight to unblock a day; follow the runbook. A day
  blocks only on a hard (release-identity) collision; possible duplicates are flagged in
  `review.md`, and adjudication decisions live in `duplicate_adjudications/` on the
  shadow branch (never hand-edited).
- Keep stage per-item failure contracts; run-level fail-fast lives in
  `shadow/providers.py`.
- Record operational metrics in the run summary; never add subjective scoring fields to
  the pipeline. M9B feedback categories are for people, in `review.md`.

## Logging

Use `daily_digest.logging_setup.get_logger(__name__)`. Call `configure_logging()` once at
an application entry point, never at import time. `text` format for local work, `json`
for automated runs.
