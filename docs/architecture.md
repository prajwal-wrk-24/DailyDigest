# Architecture

Companion to the specification in [`BUILD_BRIEF.md`](BUILD_BRIEF.md). This document
records what exists today, what the end state looks like, and the conventions that get
us from one to the other.

**Current state: Milestone 9A (Shadow Operation Readiness, section 14, ADR-0029)**
prepares the whole system for a scheduled 7-14 day shadow period: one orchestration runs
all seven domains into an isolated, persistent shadow Story Ledger on the `shadow-state`
branch, writes the Daily Digest and a durable run record, and builds the Weekly Digest from
the retained runs. It sits on M8's objective end-to-end validation (section 13,
ADR-0028), the Weekly (section 12, ADR-0027) and Daily (section 11, ADR-0025) Executive
Digests and the MONITOR semantics (section 9.5a, ADR-0026). V1 domain scope is frozen
(ADR-0023): V1 monitors seven domains through one shared pipeline (section 10). **Nothing
runs on a schedule yet; M9B enables it and adds human product review**, then M10 V1
Production (section 16). Structured market data and further domains are in the V2 / Later
Backlog (`BUILD_BRIEF.md` section 18). Baselines are listed in the README.
---

## 1. System overview

A controlled pipeline, not autonomous agents browsing the internet. Python owns
execution and state; models are used only where language interpretation,
classification, verification, reasoning or synthesis is genuinely required.

```text
DIRECT SOURCE MONITORING
          +
      WEB SEARCH
          |
          v
CANDIDATE EVENT EXTRACTION
          |
          v
DOMAIN CLASSIFICATION
          |
          v
VERIFICATION + DEDUPLICATION
          |
          v
STORY / EVENT LEDGER
          |
          v
INTELLIGENCE COLLATION
          |
     +----+----+
     |         |
     v         v
   DAILY     WEEKLY
   DIGEST    DIGEST
```

The Story/Event Ledger - not the Markdown digests - is the system's memory. Digests are
outputs. Every published story stays traceable:

```text
Source/Search -> Candidate Event -> Verification -> Story Ledger -> Digest
```

From Milestone 6 the system is two pipelines with one trust boundary between them
(ADR-0025):

```text
Intelligence pipeline = discovery -> verification -> state
Reporting pipeline    = verified state/change -> editorial synthesis -> report
```

The reporting pipeline reads verified developments and the ledger and cannot bypass
verification. It never searches, never re-verifies and never writes the ledger (section 11).

---

## 2. What exists today

```text
config/
├── app.yaml                    Application behaviour, incl. collection caps and Daily and Weekly Digest limits
├── carriers.yaml               Ocean carriers monitored for GCC relevance
├── competitors.yaml            Competitors (port operators, logistics providers): aliases, cited evidence, verified domains, reasons, scoped by monitored_by
├── corridors.yaml              Corridor registry: Shipping lanes + Trade Corridors identities, scoped by monitored_by
├── economic_indicators.yaml    Macro & trade release registry: issuers (verified domains), indicators, measures, periods, stages
├── economic_zones.yaml         Zones, industrial cities, zone authorities: aliases, reserved names, verified domains
├── entity_aliases.yaml         Companies known under several names: exact aliases, cited evidence, ambiguous names
├── event_types.yaml            Business event taxonomy (Shipping, Government & Regulation, Ports & Terminals, Trade Corridors, Economic Zones, Logistics, Macro & Trade release stages)
├── materiality.yaml            Qualitative reportable/trackable guidance, per monitoring domain
├── models.yaml                 Per-stage provider/model assignment (every stage pinned, weekly writer since M7)
├── monitoring_domains.yaml     Per-domain profile: prompt, geographies, configured queries
├── pricing.yaml                Estimated list prices for provider-call telemetry (ADR-0032): quoted Decimal rates, tiers, context bands, cited sources
└── sources.yaml                Mandatory sources, tagged with the domains that check them

state/
└── story_ledger.jsonl          Canonical, version-controlled memory (ADR-0005)

prompts/
├── daily_executive_digest.md             Daily Digest writer prompt (M6)
├── weekly_executive_digest.md            Weekly Digest writer prompt (M7)
├── shipping_extraction.md                Shipping & Maritime extraction prompt
├── government_regulation_extraction.md   Government & Regulation extraction prompt
├── competitors_infrastructure_extraction.md  Competitors & Infrastructure extraction prompt
├── trade_corridors_extraction.md             Trade Corridors extraction prompt
├── economic_zones_industrial_cities_extraction.md  Economic Zones & Industrial Cities extraction prompt
├── logistics_extraction.md                   Logistics extraction prompt
├── macroeconomics_trade_extraction.md        Macroeconomic & Trade Releases extraction prompt
└── verification.md                       Verification prompt, shared by every domain

evals/
├── cases/                      Labelled evaluation fixtures (version-controlled)
└── results/                    Evaluation run output (gitignored)

src/daily_digest/
├── __init__.py                 Package version
├── py.typed                    Ships type information to consumers
├── logging_setup.py            Logging foundation (text + JSON formatters)
├── config/
│   ├── errors.py               ConfigError
│   ├── loader.py               YAML reading + validation
│   ├── schema.py               Typed schemas for config/*.yaml
│   └── settings.py             Environment/.env settings (credentials)
├── models/
│   ├── enums.py                Closed vocabularies code branches on
│   ├── identifiers.py          UUIDv7 generation, typed prefixed ids
│   ├── common.py               Base model, UtcDatetime, DPWorldRelevance
│   ├── events.py               Source, CandidateEvent, VerifiedEvent
│   ├── story.py                StoryEvent, StoryMilestone, DigestAppearance
│   ├── release.py              IndicatorRelease, ReleaseIdentity, reference periods (M5.7)
│   ├── operations.py           ResearchRun, SourceCoverage, MarketObservation,
│   │                           DigestRecord, ProviderUsage
│   ├── search.py                SearchQuery, SearchResult, CollectionResult
│   ├── extraction.py           ExtractionDecision, ExtractionError, ExtractionRunResult
│   ├── verification.py         EvidencePacket, HistoricalMatch, LedgerMutationPlan, …
│   ├── digest.py               DailyDigestInput, ReportingWindow, DigestEntry, DailyDigest (M6)
│   └── weekly.py               WeeklyDigestInput, WeeklyStoryBundle, StoryLifecycle, WeeklyDigest (M7)
├── ledger/
│   ├── errors.py                LedgerError and subclasses
│   ├── store.py                 StoryLedger - JSONL persistence and queries
│   └── releases.py              Release story history: expectations, outturns, comparisons (M5.7)
├── providers/
│   ├── base.py                  SearchProvider interface, request/response
│   ├── brave.py                  Brave Search adapter (production default)
│   ├── exa.py                    Exa Search adapter (shadow evaluation only, M5.2)
│   ├── factory.py                build_search_provider("brave" | "exa")
│   ├── model.py                  ModelProvider interface, request/response
│   ├── openai.py                 OpenAI Responses API adapter
│   └── errors.py                 Provider errors; the hierarchy is the retry policy
├── collection/
│   ├── queries.py                Deterministic query construction
│   ├── runner.py                 Collector - execute, normalise, record
│   ├── dedup.py                  One extraction per canonical URL, repeats kept as provenance
│   ├── artifacts.py               Transient run output under runs/
│   └── poc.py                    Manual proof-of-concept command
├── extraction/
│   ├── schema.py                  ExtractionOutcome - what the model may decide
│   ├── context.py                 What is sent to the model, and nothing more
│   ├── cost.py                    Isolated, configuration-driven cost estimate
│   ├── extractor.py               CandidateExtractor - decide, assemble, validate
│   ├── artifacts.py                Transient run output, extends collection's
│   ├── evaluation.py               Fixture loading and gate scoring (unit-tested)
│   ├── evaluate.py                 Manual evaluation harness command
│   └── smoke.py                    Manual collection-then-extraction smoke test
├── verification/
│   ├── schema.py                  VerificationOutcome + per-call id constraint
│   ├── consolidation.py           Within-run grouping of one development's candidates (M5.4.1)
│   ├── shortlist.py               Deterministic ≤5 prior-story selection
│   ├── evidence.py                Targeted Brave evidence + EvidencePacket
│   ├── context.py                 What the verifier sees, and nothing more
│   ├── validation.py              Semantic coherence rules (fail, never coerce)
│   ├── verifier.py                CandidateVerifier - judge, validate, repair once
│   ├── mutations.py               LedgerMutationPlan: derive, preflight, then apply
│   ├── preflight.py               Refuse a batch whose CREATEs may be one development (M5.4.1)
│   ├── adjudication.py            Cheap-model SAME/DIFFERENT/UNCERTAIN for ambiguous groups (M9A)
│   ├── adjudication_eval.py       Frozen live duplicate cases and traps, run live (M9A)
│   ├── artifacts.py                Transient run output, completes the trail
│   ├── evaluation.py               Frozen-fixture loading and gate scoring
│   ├── evaluate.py                 Manual evaluation harness command
│   ├── smoke.py                    Manual end-to-end pipeline smoke test
│   └── shadow.py                   Manual Brave vs Exa shadow comparison (M5.2)
└── reporting/                    Daily (M6, ADR-0025) and Weekly (M7, ADR-0027) Executive Digests
    ├── assembler.py               The deterministic input packet: eligibility, routing, context
    ├── context.py                 What the writer sees; each entry's grounding support
    ├── grounding.py               Numbers and dates must appear in the supplied facts
    ├── schema.py                  DailyDigestDraft - what the writer may decide
    ├── validation.py              Publication rules (fail, never coerce)
    ├── writer.py                  DailyDigestWriter - one call, one bounded repair
    ├── compose.py                 Validated DailyDigest, provenance, release figure lines
    ├── render.py                  Deterministic Markdown
    ├── artifacts.py               Transient output under digests/daily/
    ├── evaluation.py              Frozen-fixture scoring and gates (unit-tested)
    ├── evaluate.py                Manual evaluation harness command
    ├── daily.py                   Developer command: verified runs -> digest
    ├── weekly_assembler.py        Story bundles: window, aggregation, end state, bounds, routing, carry-forward
    ├── weekly_context.py          What the weekly writer sees; each story's grounding support
    ├── weekly_schema.py           WeeklyDigestDraft - what the weekly writer may decide
    ├── weekly_validation.py       Weekly packet and draft rules (fail, never coerce)
    ├── weekly_writer.py           WeeklyDigestWriter - one call, one bounded repair
    ├── weekly_compose.py          Validated WeeklyDigest, provenance, weekly release figure lines
    ├── weekly_render.py           Deterministic weekly Markdown
    ├── weekly_evaluation.py       Weekly frozen-fixture scoring and gates (unit-tested)
    ├── weekly_evaluate.py         Manual weekly evaluation harness command
    └── weekly.py                  Developer command: verified runs + ledger -> weekly digest
├── e2e/                          M8 objective end-to-end validation (ADR-0028); nothing imports it
└── shadow/                       M9A shadow operation (ADR-0029); nothing in the product imports it
    ├── pipeline.py                One domain's live run: the existing stages, full queries; Registries
    ├── providers.py               Fail-fast wrappers: abort the run on a non-item provider failure
    ├── records.py                 Run identity, windows, durable run records, sequencing
    ├── gitstate.py                The shadow-state branch: verify, commit, push without force
    ├── orchestrator.py            Daily and Weekly runs: stage, promote, record; abandon
    ├── review.py                  Run summary and the human review packet
    └── __main__.py                Command: init, daily, weekly, status, resolve
    ├── scenario.py                The frozen scenario schema and loader (referential checks)
    ├── replay.py                  Replayed model and search providers; deterministic writer drafts
    ├── harness.py                 Runs the scenario through the real pipeline on one scratch ledger
    ├── gates.py                   The objective acceptance matrix, groups A-E
    └── evaluate.py                Command: replay (CI-safe) or live models, frozen search

runs/                           Transient run artefacts (gitignored)
digests/                        Generated digests (gitignored)
tests/                          Test suite for the above
.github/workflows/ci.yml        Lint, format, types, tests
.github/workflows/shadow.yml    Shadow run: manual only in M9A, serialised on shadow-state
```

The Daily Digest (Milestone 6) and the Weekly Digest (Milestone 7) exist, and so does the
shadow orchestration M9B will schedule (Milestone 9A, section 14). Nothing is scheduled and
nothing is delivered yet, and there is no Anthropic provider: V1 serves every model
stage from OpenAI (ADR-0013). There is no market-data
code, and there will be none in V1 (ADR-0023). Collection, extraction and
verification reach the network only when run deliberately; the test suite never does.

---

## 3. Structural convention: add at first use

**Packages and configuration files are created by the milestone that first gives them a
real responsibility.** Empty placeholder packages are not created in advance.

The rationale: an empty package invites premature imports and speculative abstraction,
reports as dead coverage, and encodes a guess about a future milestone's needs. The
intended end state is recorded here instead, which satisfies the same need - visibility
of the target architecture - without the cost.

### 3.1 End-state package structure

From brief section 10. Each package arrives with its first real implementation.

| Package | Responsibility | Introduced by |
|---|---|---|
| `models/` | Pydantic domain contracts (`CandidateEvent`, `VerifiedEvent`, `StoryEvent`, …) | **Milestone 1 - exists** |
| `ledger/` | Story/Event Ledger persistence and queries (JSONL) | **Milestone 1 - exists** |
| `collection/` | Direct source monitoring, search adapters, coverage logging | **Milestone 2 - exists** |
| `providers/` | Search and model provider interfaces and adapters | **Milestone 2 - search; Milestone 3 - models (OpenAI)** |
| `extraction/` | Candidate event extraction from retrieved sources | **Milestone 3 - exists** |
| `verification/` | Verification, deduplication, lifecycle decisions | **Milestone 4 - exists** |
| `reporting/` | Daily and weekly digest generation | **Milestones 6-7 - both exist** |
| `market_data/` | Structured numeric indicator observations | V2 / Later Backlog (ADR-0023); V1 tracks releases in the ledger (ADR-0024) |
| `orchestration/` | Run sequencing, budgets, failure handling | Milestone 9A as `shadow/` (shadow runs); production scheduling and delivery M10 |

Top-level directories `prompts/`, `evals/`, `state/`, `runs/` and `digests/` follow the
same rule. The last three are runtime artefacts and are gitignored.

### 3.2 End-state configuration files

From brief section 9. `app.yaml` and `models.yaml` exist today.

| File | Purpose | Introduced by |
|---|---|---|
| `app.yaml` | Environment, logging, core paths | **Milestone 0** |
| `models.yaml` | Per-stage provider and model assignment | **Milestone 0** |
| `event_types.yaml` | Business event taxonomy | **Milestone 1** |
| `sources.yaml` | Mandatory sources checked every run | **Milestone 2** |
| `carriers.yaml` | Ocean carriers relevant to GCC trade | **Milestone 2** |
| `corridors.yaml` | Corridor registry (Shipping lanes; Trade Corridors identities from Milestone 5.4) | **Milestone 2** |
| `geographies.yaml` | Countries, markets, priority weighting | Not needed so far: each domain profile carries its own geography list |
| `materiality.yaml` | Qualitative reportable/trackable guidance (no scores) | **Milestone 4 - exists** |
| `competitors.yaml` | Port and terminal competitors (ADR-0017); logistics providers, scoped by `monitored_by` (ADR-0021) | **Milestone 5.3**, extended in **5.6** |
| `economic_zones.yaml` | Zones, industrial cities and zone authorities (ADR-0020) | **Milestone 5.5** |
| `economic_indicators.yaml` | Macro & trade release registry: issuers, indicators, measures (ADR-0024) - metadata, never values | **Milestone 5.7** |
| `freight_indices.yaml` | Freight-rate index definitions | V2 / Later Backlog (ADR-0023) |

Initial content stays small and deliberate; configuration expands after testing.

---

## 4. Configuration and secrets

Two layers with **no overlapping keys**, so there is no precedence chain to reason about.

| | `config/*.yaml` | Environment / `.env` |
|---|---|---|
| **Owns** | Application behaviour | Credentials, deployment context |
| **Typed by** | `daily_digest.config.schema` | `daily_digest.config.Settings` |
| **Version-controlled** | Yes | No (`.env` is gitignored) |
| **Today** | environment, logging, paths; stage model assignment | `APP_ENV`, `CONFIG_DIR`, three API keys |

Config models are `extra="forbid"` and frozen. A misspelled key raises rather than
silently falling back to a default - silent misconfiguration would undermine the audit
guarantees the brief requires.

The loader collapses missing files, malformed YAML, non-mapping roots and schema
violations into a single `ConfigError` carrying the offending field path.

Credentials are `SecretStr | None`, all optional. Nothing calls an external API at this
milestone; the milestone that introduces a provider requires its key at the point of
use, so a missing key fails there rather than blocking unrelated commands.

---

## 5. Logging

Standard library only - no third-party logging dependency.

- `configure_logging(level, fmt)` installs exactly one stderr handler on the root
  logger and is idempotent; it replaces its own handler and leaves others alone.
- `text` format for local development, `json` for automated runs where log lines are
  parsed. `extra={...}` fields are carried into the JSON payload.
- Modules call `get_logger(__name__)`. `configure_logging()` is called once at an
  application entry point, never at import time.

Logs go to stderr, leaving stdout free for program output.

---

## 6. Data lifecycle

The contracts in `daily_digest.models` and the ledger are the interface every later
milestone builds against. This section is the handoff: enough detail to consume them
without redesigning them.

### 6.1 The path a fact takes

```text
   retrieval            extraction           verification          persistence      output
       │                     │                     │                    │             │
   Source ──────────► CandidateEvent ────► VerifiedEvent ──────► StoryEvent ────► DigestRecord
   (M2)                   (M3)                  (M4)               (M1/M4)        (M6/M7)
```

| Model | Produced by | Holds |
|---|---|---|
| `Source` | Collection (M2) | One retrieved document. `publication_date` (may be absent) and `retrieved_at` are separate. |
| `CandidateEvent` | Extraction (**M3 - exists**) | A proposed development. Unverified: `possible_event_date` is a guess, never invented when the evidence doesn't establish one. `publication_date` is also optional, inherited from `Source`'s own optionality (ADR-0011). `event_type` is guaranteed to be in the configured taxonomy - the extractor substitutes the registry's fallback otherwise. Requires at least one `Source`. |
| `VerifiedEvent` | Verification (**M4 - exists**) | A decision about one candidate. **Composes** the candidate verbatim rather than subclassing it, so what was proposed stays distinguishable from what was concluded. Carries `report_eligible` and `should_track` as separate judgements - see section 9.4. Implies no ledger write by itself. |
| `LedgerMutationPlan` | Verification (**M4 - exists**) | What the application decided to *do* about a verdict: `NONE`, `CREATE` or `UPDATE`. Derived deterministically in Python, never produced by a model (ADR-0013). |
| `StoryEvent` | Ledger (M1) | The canonical tracked development, with its milestone, source and digest history embedded. `event_date` may be unknown (ADR-0012); `first_seen` never is. |
| `DigestRecord` | Reporting (**M6 - exists**) | A generated digest and the stories it carried, written in the digest artefact. `DigestAppearance` is the back-reference a story can carry; M6 does not write it, because the reporting layer never writes the ledger. |

Each stage preserves the one before it, so brief section 4.5's audit trail
(`Source → Candidate → Verification → Ledger → Digest`) is reconstructible from stored
data alone.

### 6.1a What the Story Ledger is not

**The ledger is not a store of everything retrieved, or even of everything relevant.**
It holds only developments explicitly determined to be worth tracking over time. That
restraint is what keeps it useful: a ledger that absorbed every search result would stop
being memory and become a scrape, and "what are we currently tracking?" would no longer
have an answer.

Consequences that hold from Milestone 2 onward, extraction included:

- **Search results are transient collection data, and so are extraction's decisions.**
  Neither is ever written to the ledger, and neither package creates or mutates a
  `StoryEvent`.
- Neither `daily_digest.collection` nor `daily_digest.extraction` imports
  `daily_digest.ledger`. A test walks each package's import graph and fails if that
  changes, so the boundary is enforced rather than remembered.
- **Extraction answers only "is this a candidate, and what is it"** - never NEW/UPDATE,
  never duplicate status, never materiality. Whether a candidate is persisted is
  verification's decision, made later with the ledger in view (ADR-0011).
- **"Reportable" and "worth tracking" are different questions.** A development can
  merit a line in today's digest without deserving a tracked story, and a slow-moving
  development can be worth tracking for months while rarely being reportable.
  Verification will need to answer both, separately.
- No tracking score or persistence framework exists yet, deliberately. That machinery
  should be designed against real verification requirements rather than guessed at.

See ADR-0008 and ADR-0011.

### 6.2 Two state vocabularies, deliberately separate

**`VerificationDecision`** describes the disposition of *incoming evidence*: `NEW`,
`UPDATE`, `DUPLICATE`, `STALE`, `MONITOR`, `REJECT`.

**`StoryStatus`** describes the lifecycle of a *persisted development*: `ACTIVE`,
`MONITORING`, `CLOSED`.

They are not interchangeable. A story is never "rejected" or "duplicate" - those
describe a candidate's fate. Keeping the vocabularies apart makes the nonsensical states
unrepresentable rather than merely discouraged.

Story status is set **explicitly by application logic** and is never inferred from a
candidate decision:

| Decision | Expected effect on a story |
|---|---|
| `NEW` | Normally creates a story with status `ACTIVE`. |
| `MONITOR` | May create a `MONITORING` story, or, when matched to a tracked story, extend it with a milestone (ADR-0026). |
| `UPDATE` | Revises the story's current state. **Does not change status by itself.** |
| `DUPLICATE`, `STALE`, `REJECT` | Change no story status. |

Milestone 4 owns the mapping from a decision to a ledger operation. Nothing in Milestone
1 assumes a `VerifiedEvent` writes to the ledger at all.

Permitted status transitions (`ledger.ALLOWED_STATUS_TRANSITIONS`):

```text
ACTIVE     ⇄  MONITORING
   ↓            ↓
 CLOSED  ──────┘        (CLOSED may revive to ACTIVE or MONITORING)
```

Self-transitions are rejected: re-asserting the current status is a no-op that usually
means the caller is confused.

### 6.3 Dates

Publication date and underlying event date are **always separate fields** (brief section
6). That separation is the whole mechanism for rejecting recycled coverage: an article
published today about an event from last August has a recent `publication_date` and an
old `possible_event_date`.

| Kind | Type | Fields |
|---|---|---|
| When something happened | `date` | `publication_date`, `possible_event_date`, `confirmed_event_date`, `event_date`, `occurred_on` |
| When the system acted | UTC-aware `datetime` | `retrieved_at`, `verified_at`, `first_seen`, `last_material_update`, `recorded_at` |

Naive datetimes are rejected at construction and everything is normalised to UTC, so a
date-range query cannot fail on a naive/aware comparison. Future event dates are
allowed - announcements of future milestones are legitimate intelligence.

### 6.4 Identifiers

Minted by application code, never by a model. Format `<prefix>_<uuid7>` with prefixes
`cnd`, `evt`, `mst`, `run`, `dig`; each model validates its own. Sortable by creation
time, which is what gives the ledger a deterministic file order. See ADR-0006.

### 6.5 Event types

`event_type` is a **configured** value, not a Python enum: the taxonomy is expected to
change, and adding a type must not require a code change. Models validate only its
*shape* (`^[A-Z][A-Z0-9_]*$`); membership is checked against `EventTypesConfig` at the
boundary that has the registry - `StoryLedger` does so when constructed with one.

`config/event_types.yaml` covers Shipping & Maritime and, from Milestone 5, Government &
Regulation (ADR-0015). Other domains add theirs as they enter Milestone 5. Each monitoring
domain is offered only its own intelligence domains' types, and has exactly one fallback
among them. Types
describe the underlying business event - not the article format, not its materiality,
and not its lifecycle.

Macroeconomic & Trade Releases (Milestone 5.7) is the exception to "exactly one fallback".
Its four types are the four release stages. Each names a `ReleaseKind` through
`EventTypeDefinition.release_kind`, allowed only on that domain's types, and there is no
fallback because the stages are a closed set (ADR-0024).

### 6.6 Ledger operations

Mutation happens only through explicit operations; there is no public way to write the
file. Every write returns the resulting `StoryEvent`, and **no operation truncates
history**.

| Operation | Behaviour |
|---|---|
| `create_story` | Rejects a duplicate canonical id, and an unconfigured event type when a taxonomy was supplied. |
| `append_milestone` | Appends; advances `last_material_update` but never rewinds it. |
| `update_state` | Revises summary, status and relevance only. Status changes are validated against the transition table. Accepts `recorded_at` for historical replay. |
| `add_sources` | Appends sources not already present, deduplicated on normalised URL, keeping the **earliest** copy so original `retrieved_at` survives. |
| `record_digest_appearance` | Idempotent per `digest_id`. |
| `search` | All filters AND together. Exact, case-insensitive membership. No semantic matching. |

Domain models are frozen and their history collections are tuples, so history cannot be
mutated in memory without going through an operation that also persists it.

Every write re-validates the resulting story before persisting it. Operations build
their result with `model_copy`, which skips validators, so without that check a write
could produce a record violating a model invariant - and the ledger would write a file
it then refuses to load. An invalid write raises `InvalidStoryError` and leaves the
stored story untouched.

Persistence, determinism and atomic writes: see ADR-0005.

The file I/O sits behind a small `LedgerBackend` (`ledger/backend.py`: `load` and `save` of
the whole ledger), so these rules are the same over the JSONL file and an in-memory
ledger. No rule lives in a backend.

### 6.7 Release stories (Milestone 5.7)

A Macroeconomic & Trade Releases story is **one indicator for one reference period**. The
indicator is a `config/economic_indicators.yaml` entry and fixes the geography. Examples:
"UAE GDP | 2026", "Saudi CPI | 2026-08" (ADR-0024).

| Contract | Field | Holds |
|---|---|---|
| `CandidateEvent` | `release: IndicatorRelease \| None` | The release the candidate reports: indicator, reference period, stage (`ReleaseKind`), issuer and figures, assembled by the extractor from configured ids |
| `StoryMilestone` | `release: IndicatorRelease \| None` | That stage's own facts, so a forecast, the official figure and its revision all stay on record |
| `StoryEvent` | `release_identity: ReleaseIdentity \| None` | Indicator + reference period, set at creation and never changed |

- **Absent fields are omitted.** All three are omitted from serialised records when
  absent, so no other domain's ledger lines or artefacts changed.
- **A story refuses another period's milestone.** `StoryEvent` validates that every
  milestone's release has the story's identity, and the ledger re-validates every write.
- **Figures are typed.** An `IndicatorFigure` is a configured measure (the id fixes basis
  and unit), a value, and a previous comparable value and period only where the source
  stated them.
- **Periods keep their granularity.** A reference period is `2026`, `2025/26`,
  `2026-H1`, `2026-9M`, `2026-Q2` or `2026-08`, and two periods are one only when equal.
- **Comparisons are derived, never stored.** `daily_digest.ledger.releases.release_history`
  reads a story back as expectations, outturns and exact per-measure comparisons (section
  10).

---

## 7. Collection

Retrieval, with no model involved. Proving this works on its own is what Milestone 2 is
for: when a development is missed later, the first question is whether it was ever
retrieved, and that has to be answerable without reasoning about an LLM.

### 7.1 Provider abstraction

`SearchProvider` (`providers/base.py`) is an ABC with one method, `search()`, taking a
`SearchRequest` (query text, result count, freshness) and returning a `SearchResponse`
of normalised `SearchResult` records. Credentials, timeout and retry budget are
constructor arguments, because they do not vary per query.

Provider-specific failures are translated into one hierarchy, and **the hierarchy is the
retry policy**: `ProviderRateLimitError` and `ProviderTransientError` are retryable,
`ProviderAuthError`, `ProviderResponseError` and `ProviderNotConfiguredError` are not.
Callers never branch on an HTTP status. Retries are bounded by
`collection.max_retry_attempts`, use exponential backoff with jitter, and honour
`Retry-After`. See ADR-0007.

`BraveSearchProvider` is the production implementation. Its key comes from
`BRAVE_SEARCH_API_KEY` via `Settings` and is required at construction - never read from
YAML.

`ExaSearchProvider` (`providers/exa.py`, Milestone 5.2, ADR-0016) is a second
implementation used only for shadow evaluation. It calls `POST https://api.exa.ai/search`
(`type: "auto"`, `numResults`, `startPublishedDate`, optional `includeDomains`, highlights
capped at 400 characters, never full text), with its key from `EXA_API_KEY`. Its results
normalise into the same `SearchResult`; nothing downstream can tell the providers apart
except `SearchResult.provider`. `collection.search_provider` in `config/app.yaml`
(`brave`) selects the provider through the two-entry `build_search_provider`; only the
manual `collection.poc` and `extraction.smoke` commands take `--provider`. There is no
blending, routing, fallback or "both" mode.

Two provider-neutral contract fields exist for this. `SearchRequest.include_domains`
restricts results to bare domains; a provider that cannot express it refuses it - Brave
raises `ValueError` before any request, because silently ignoring a restriction would
widen the search (Brave's sweeps use `site:` in the query instead).
`SearchResponse.reported_cost_usd` carries a provider's own reported per-request cost
(Exa's `costDollars.total`); it is never estimated.

### 7.1a Freshness is a filter, not event-recency proof

`SearchRequest.freshness_days` restricts *which pages Brave returns*, by page age.
`BraveSearchProvider` maps it to Brave's documented `freshness` codes - `FRESHNESS_CODES`
in `providers/brave.py` - `1 -> pd` (24h), `7 -> pw` (7d), `31 -> pm` (31d), `365 -> py`
(365d). A `freshness_days` value outside that set raises `ValueError` before any request
is sent, rather than constructing an undocumented value: Milestone 5's own code briefly
sent `f"pd{n}"`, so a 7-day request produced `pd7`, which is not a documented Brave value
and appears to be silently ignored (corrected in Milestone 5.1; see
`docs/evaluations/milestone_5_government_regulation_retrieval_noise.md` for the
comparison that surfaced it). Explicit `YYYY-MM-DDtoYYYY-MM-DD` date-range freshness is
not built yet - nothing in the application has the reference-date semantics an arbitrary
window needs, and brief section 13 rules out building it before something requires it.

Freshness is Brave's own filter, not this system's evidence. Brave documents the page age
it filters on as "the most relevant date reported by the content, such as its published
or last modified date" - not necessarily first publication. A result that passed the
filter is not proof the underlying development is current, and a source with no fresh,
dated result is not proof nothing happened there - only that Brave's index has no recent
dated page for it (see 7.3's `NO_NEW_CONTENT` note). Nothing in collection or extraction
infers an event date from `freshness` or from Brave's `page_age`; deciding whether a
development is current, an update, stale or a repeat of something already tracked is
verification's job, made from evidence, never inferred from the retrieval filter that
happened to surface it (§9).

Exa expresses freshness as `startPublishedDate = reference_time - freshness_days`, where
`reference_time` is a constructor argument (default: now, per request). A comparison pins
one `RUN_NOW` so every query and every inside/outside-window classification counts back
from the same instant. Exa documents `publishedDate` as an estimate, and a live probe
showed static regulation pages carrying recent crawl dates - the same caution as Brave's
`page_age` applies.

### 7.2 Query construction

Deterministic and inspectable: a pure function from configuration to an ordered tuple of
`SearchQuery`, with no model and no network. The same configuration always produces the
same queries in the same order, so two runs differ only in what the web returned. Every
query issued is written to the run directory, so "what did we actually ask?" is always
answerable.

The shipped configuration produces **19 queries**:

| Kind | Count | Source |
|---|---|---|
| `CARRIER` | 5 | one per carrier in `carriers.yaml`, Gulf-scoped |
| `THEMATIC` | 7 | service/port-call change, alliances, surcharges, insurance and war risk, fleet/capacity, and two Jebel Ali / Gulf |
| `CORRIDOR` | 3 | one per Shipping-monitored corridor in `corridors.yaml` |
| `MANDATORY_SOURCE` | 4 | `site:<domain>` sweep per source in `sources.yaml` |

Carriers are deliberately **not** crossed with themes. That product would be 35 queries
for this configuration and would grow multiplicatively with every addition.
`collection.max_queries_per_run` caps the total regardless.

### 7.3 Mandatory source coverage

Brief section 8 requires that a failed check never silently count as successful
coverage. That only holds if a missing row is impossible, so **every configured
mandatory source gets a `SourceCoverage` row on every run** - including sources no
query covered, which are reported as failed (or, on a deliberately scoped run, not
attempted - see below) with a reason rather than omitted.

| Status | When |
|---|---|
| `CHECKED` | Search succeeded, at least one result |
| `NO_NEW_CONTENT` | Search succeeded, zero results. A valid answer, not a failure |
| `SOURCE_FAILED` | *Our* check failed: timeout, 5xx, rate limit exhausted, auth error, unparseable response. Also a full run's uncovered mandatory source - budget trimming is never `NOT_ATTEMPTED` |
| `SOURCE_UNAVAILABLE` | The *source itself* is gone or unreachable. Rare while collection goes through a search provider, which cannot establish it; ambiguity resolves to `SOURCE_FAILED` |
| `NOT_ATTEMPTED` | Deliberately not run because *this run* was scoped smaller than full coverage (`collect(..., scoped=True)`) - the collection PoC's three-query demonstration, for instance. See ADR-0009 |

`failure_reason` carries the specifics, keeping the vocabulary compact. `scoped`
defaults to `False`; only `collection/poc.py` sets it.

**`NO_NEW_CONTENT` means the configured search completed and matched nothing - not that
the source published nothing.** It proves the check ran and Brave returned zero results
for that query, no more. It does not prove the underlying website itself was silent: a
site can publish something that Brave has not yet indexed, or has indexed without a
dated `page_age`, which a freshness-filtered query then excludes or a snippet-only
`site:` sweep never surfaces (see 7.1a). This gap is largest for official government and
regulatory sites, where search-engine indexing and dating both tend to lag (Milestone
5.1; `milestone_5_government_regulation_retrieval_noise.md`). No new coverage status
exists for this - `NO_NEW_CONTENT` already means exactly "our search found nothing",
and a five-status vocabulary that also had to distinguish *why* nothing was found would
be guessing at a cause collection cannot establish. Direct source monitoring (brief
section 4.2), not another search-coverage status, is the eventual answer if live
operation shows this is a material gap.

### 7.4 Run artefacts and telemetry

Each run writes `runs/<run_id>/` (gitignored): `run.json`, `queries.json`,
`results.jsonl`, `coverage.json`, `errors.json`. Complete provider responses are **not**
written unless `--debug-raw` is passed or a response failed to parse (ADR-0008).

Telemetry is a `ProviderUsage` record per run - provider, query count, retry count and
elapsed time, with `model` left `None` because a search provider has no model. Result
count is derived from the results themselves.

### 7.5 Running it

The automated suite never calls a live API: an autouse fixture blocks real HTTP
transports, and the one live test is marked `integration` and deselected by default.
To run collection for real:

```bash
export BRAVE_SEARCH_API_KEY=...
python -m daily_digest.collection.poc     # three queries, deliberately tiny
BRAVE_SEARCH_API_KEY=... pytest -m integration
export EXA_API_KEY=...                   # shadow evaluation only
python -m daily_digest.collection.poc --domain GOVERNMENT_REGULATION --provider exa
```

The Brave vs Exa shadow comparison (`python -m daily_digest.verification.shadow`,
Milestone 5.2) runs a fixed configured query subset per domain, plus an official-source
sub-test, through both providers against one pinned `RUN_NOW`. It sends each provider's
results separately through the same `CandidateExtractor` and a bounded `CandidateVerifier`
whose evidence always comes from Brave, so the discovery provider is the only variable.
It writes a JSON report to `evals/results/` (gitignored) and never touches the Story
Ledger. The results are in `docs/evaluations/milestone_5_2_brave_vs_exa_shadow.md`.

---

## 8. Candidate extraction

Converts a `SearchResult` into a validated `CandidateEvent`, using a configured model.
Answers exactly one question per result - is this a concrete development relevant to
the run's monitoring domain (section 10), and what is it - never NEW/UPDATE, duplicate status, materiality
or Story Ledger fit (ADR-0011). Extraction never imports `daily_digest.ledger`, enforced
the same way collection's isolation is (§6.1a).

### 8.1 Model provider abstraction

`ModelProvider` (`providers/model.py`) mirrors `SearchProvider` exactly: one method,
`generate()`, taking a `ModelRequest` (instructions, input) and a `response_model` type,
returning a `ModelResponse[T]` with the validated `parsed: T`, token usage and retry
count. `parsed` is always present on success - a valid "no candidate" decision is an
ordinary instance of `T`, never an exception. Reuses the *same*
`daily_digest.providers.errors` hierarchy as search: a model-provider failure means
exactly the same thing (auth, rate limit, transient, malformed response) as a
search-provider one.

`OpenAIProvider` is the only implementation, calling the Responses API directly over
`httpx` rather than through the official SDK (ADR-0010). Its key comes from
`OPENAI_API_KEY` via `Settings`, required at construction, never read from YAML. Its
model id comes from `config/models.yaml`'s `candidate_extraction` stage, never
hard-coded.

`generate()` accepts an optional `json_schema` override, used when the allowed values
depend on configuration rather than the static Python type - extraction's event-type
taxonomy, specifically.

### 8.2 The two-schema boundary

`ExtractionOutcome` (`extraction/schema.py`) is what the model is allowed to decide -
deliberately not `CandidateEvent`. Absent by design: `candidate_id` (application-minted),
`intelligence_domain` (derived from the resolved event type's configured domain),
`publication_date` (already known from the `SearchResult`, sent as context only),
`sources` and `collection_method` (assembled deterministically, always `SEARCH` this
milestone).

Every field is typed `X | None` with no default rather than optional-with-a-default -
this is what makes the generated JSON schema already satisfy OpenAI Structured Outputs'
strict mode (`additionalProperties: false`, every key required) with no post-processing,
confirmed directly against this Pydantic version. The one exception,
`schema_for_event_types`, patches only `event_type`'s allowed values to the currently
configured taxonomy immediately before a request is sent.

`CandidateExtractor.extract_one()`: builds `instructions` from the version-controlled
the monitoring domain's prompt (`prompts/shipping_extraction.md`, or
`prompts/government_regulation_extraction.md` - named in `config/monitoring_domains.yaml`) and `input` from the result's fields plus a small
context block (configured event type ids, labels **and descriptions**, corridor names, a
short static GCC/Jebel Ali/Red Sea geography list - never the full configuration
universe, never the ledger) →
calls the model → if `is_candidate` is false, returns a no-candidate decision, not an
error → otherwise resolves `event_type` against the registry (substituting the
taxonomy's configured fallback and recording `used_fallback_event_type` if the model's
choice is not configured) → parses `possible_event_date` defensively, mirroring Brave's
own date parsing (unparseable is unknown, never an error, never guessed) → assembles a
`CandidateEvent` with a freshly minted `candidate_id` → **validates the assembly through
ordinary Pydantic construction**. A `ValidationError` here is caught per-result and
reported as a schema failure; the batch continues, mirroring `Collector`'s
resilience policy for a failing query.

`EventTypeDefinition.is_fallback` marks the taxonomy's configured catch-all
(`OTHER_SHIPPING_EVENT`); `EventTypesConfig.fallback()` returns it. A registry property,
not a hardcoded id, so renaming or reorganising the taxonomy at Milestone 5 cannot break
the substitution path.

**`EventTypeDefinition.description` (Milestone 3.1)** is a short, optional semantic
definition - what distinguishes one event type from an adjacent one (for instance,
`SERVICE_SUSPENSION`'s own operating decision versus `ROUTE_DISRUPTION`'s shared,
corridor-wide event, or `ALLIANCE_CHANGE`'s network redesign versus a single carrier's
own `SERVICE_ROTATION_CHANGE`). `config/event_types.yaml` remains the sole source of
truth for it: `extraction/context.py` reads `definition.description` straight from the
loaded `EventTypesConfig` when building each call's context, so nothing is duplicated in
the prompt or in application code - the same "configuration, not a parallel enum"
principle `is_fallback` already established, extended to event-type semantics rather than
just membership. This was a calibration of the existing taxonomy - a live evaluation run
found the plain labels ambiguous for closely related types - rather than a new
architectural decision, so no new ADR was filed for it.

### 8.3 Telemetry, cost, and run artefacts

`ProviderUsage` gained `cached_tokens` and `model_calls` (ADR-0011) - the latter kept
separate from collection's `search_requests` rather than overloading it. Cost estimation
is one pure function, `estimate_cost_usd`, driven by two optional per-stage price fields
on `StageModelConfig`; unset rates report `0.0` rather than a guessed number.

Extends the same `runs/<run_id>/` bundle collection writes: `candidates.jsonl` (one line
per `ExtractionDecision`, including no-candidate decisions - the trace
`SearchResult → decision → CandidateEvent | none`), `extraction_usage.json`,
`extraction_errors.jsonl`. No chain-of-thought, no raw provider payload by default, no
API keys - the same rule as collection (ADR-0008), extended here.

### 8.4 Evaluation

`evals/cases/shipping_extraction_v1.jsonl` - 26 hand-labelled cases spanning every
category the build brief's Milestone 3 section names. `extraction/evaluation.py` is pure
scoring logic (unit-tested directly, no live call needed); `python -m
daily_digest.extraction.evaluate --fixture <path>` is the live harness, reporting raw
counts and percentages against four gates - schema reliability, relevant-event recall
(≥90%), candidate precision (≥80%), event-type accuracy (≥85%) - and an invented-dates
check that should always read zero. A gate with a zero denominator (for instance every
call failing at the provider) reports `NOT_MEASURABLE` rather than a silent 100%, and
never counts as passing. Results are written to `evals/results/` (gitignored -
reproducible by rerunning, not a repository archive).

**Early-signal readiness (Milestone 9A).** `evals/cases/early_signal_extraction_v1.jsonl`
(26 cases across all seven domains) asks one question before verification: does
extraction admit a credible developing signal (a draft, tender, preferred bidder, filing,
confirmed or credibly reported talks, a stated consideration, a commissioned study, an
unfolding disruption) and an established future action, while declining rumour,
speculation, commentary, opinion, social posts and calendar notices? Only a candidate
can become a MONITOR (ADR-0026). `python -m daily_digest.extraction.early_signal` scores
it against gates frozen before its first run. Its one calibration round added a shared
"credible developing signals are candidates" rule to the Shipping, Competitors &
Infrastructure, Trade Corridors, Economic Zones and Logistics prompts; extraction still
never decides MONITOR, NEW, eligibility or tracking.

**`evals/cases/shipping_extraction_regression_v1.jsonl`** (Milestone 3.1) is a separate,
small (5-case) fixture targeting exactly the failure modes a live baseline run surfaced:
a carrier's own suspension/reroute versus a corridor-wide disruption, an alliance's own
network redesign versus a single carrier's rotation change, a retrospective/roundup
mention of an old event, and geography precision (only the directly-involved countries,
not every market a carrier's wider network happens to serve). Run separately from the
26-case baseline (`--fixture evals/cases/shipping_extraction_regression_v1.jsonl`) and
reported as raw counts, not against the four percentage gates - five cases is too small
for a numeric threshold to mean anything, and the two fixtures must stay independently
comparable over time rather than merged into one score.

### 8.5 Running it

Same guarantee as collection: the automated suite never calls a live API. To run
extraction for real:

```bash
export OPENAI_API_KEY=...
python -m daily_digest.extraction.evaluate          # score against the labelled fixture
export BRAVE_SEARCH_API_KEY=...
python -m daily_digest.extraction.smoke             # a few real Brave results through real extraction
```

---

## 9. Verification, deduplication and tracking (Milestone 4 - exists)

Answers what a candidate *means* relative to what is already known. The pipeline is
deliberately linear, and Python owns every step except the judgement itself:

```text
SearchResults  -> canonical-URL dedup (Python; one extraction per page, §9.7)
               -> CandidateEvents -> within-run consolidation (Python, §9.7)
               -> duplicate adjudication of the ambiguous tail (gpt-6-luna; shadow, ADR-0030)
CandidateGroup representative
               -> historical shortlist (Python, deterministic)
               -> verification evidence (Brave, 1-3 targeted queries)
               -> EvidencePacket
               -> gpt-6-sol  (the only model step)
               -> VerificationOutcome -> semantic validation -> VerifiedEvent
               -> LedgerMutationPlan (Python, deterministic)
               -> CREATE-collision preflight (Python; refuses the batch, or in shadow
                  operation flags possible duplicates and refuses only hard ones, §9.7)
               -> StoryLedger
```

### 9.1 What the model is and is not asked

`VerificationOutcome` (`verification/schema.py`) is the narrow model-facing schema, the
same two-schema pattern extraction uses (ADR-0011). It carries the decision, an optional
matched story id, a confirmed date, confidence, the material-change flag and description,
`report_eligible`, `should_track`, both rationales, the cited source URLs, notes and
evidence conflicts. It does not carry canonical ids (minted in Python), the candidate
(already known), the `Source` objects (resolved from the packet by URL, so a verdict
cannot cite provenance that was never supplied) or `verified_at` (a clock reading).

Fields are bare `str | None` with no `Field` constraints: an id type would contribute a
`pattern` keyword, which OpenAI strict mode rejects. `schema_for_shortlist` patches
`matched_story_id`'s allowed values to exactly the ids shortlisted for *this* candidate,
and emits a null-only property when the shortlist is empty - so inventing a story id is
structurally impossible rather than merely forbidden.

### 9.2 The shortlist, and what the model never sees

`shortlist_stories` scores prior stories on structured overlap alone - shared entity, same
event type, shared corridor, shared geography, date proximity, normalised title overlap -
ranks deterministically, and returns at most five. No embeddings, no vector store, no
model choosing what to compare against; the selection stays inspectable, and each match
carries the reasons it was offered.

One shared signal is enough to be *compared* and never enough to be *matched*: the
shortlist exists to avoid missing the right story, and the verifier is what rules the
wrong ones out. An empty shortlist is a normal, informative answer.

The verifier receives only the candidate, its sources, the targeted verification evidence,
those ≤5 story summaries, the relevant event-type definitions and the materiality
guidance. Never the whole ledger, never prior digests, never unrelated configuration.

### 9.3 Evidence

Python builds and runs the searches (Brave, never OpenAI web search), so what the verifier
saw is a recorded, replayable list rather than a side effect of a model's own exploration.
Up to three queries per candidate, in descending value: corroboration, a
`site:<official_domain>` primary-source query when an entity matches a configured carrier,
and a recency query only when the existing evidence is thin. They are not
freshness-limited - confirming an event often means finding the original announcement.
A failing search degrades the evidence rather than losing the candidate.

### 9.4 Two decisions the model makes, one the application makes

`report_eligible` and `should_track` answer different questions and frequently differ: a
one-off operating development can be worth reporting and not worth tracking, and a credible
unconfirmed proposal the reverse. Both are judged against `config/materiality.yaml` -
qualitative guidance only, no weights or scores.

The *third* decision is not the model's. `plan_for` derives a `LedgerMutationPlan` from the
validated verdict: NEW+track → CREATE/ACTIVE, MONITOR+track → CREATE/MONITORING (or, when
the MONITOR is matched to a tracked story, UPDATE of that story: ADR-0026), UPDATE →
UPDATE, everything else → NONE. See ADR-0013 for why the separation is load-bearing.
`apply_plan` goes only through existing ledger operations, never truncates history, and
never changes status - Milestone 4 neither promotes nor closes stories.

### 9.5 Validation in two stages

Structured Outputs settles shape; `semantic_conflicts` settles coherence. A contradictory
verdict gets one bounded repair attempt with the broken rules stated, then becomes a
recorded failure - never coerced into looking valid (ADR-0013).

The rules, which match the verifier prompt one for one:

| Decision | `report_eligible` | `should_track` | Matched story id | Ledger effect |
|---|---|---|---|---|
| `NEW` | either | either | must be null | CREATE (ACTIVE) only if tracked |
| `UPDATE` | either | either | required; `material_change` true | UPDATE |
| `MONITOR` | either (ADR-0026) | **always true** | optional; if given, `material_change` true | CREATE (MONITORING) if unmatched; UPDATE of the matched story if matched |
| `DUPLICATE` | false | false | required | none |
| `STALE` | false | false | optional - names the old story if it is tracked | none |
| `REJECT` | false | false | - | none |

A second publisher confirming a tracked story is `DUPLICATE` and adds nothing to the
ledger: corroborating sources stay in the run's audit artefacts, and the ledger records
material development history rather than every publisher (ADR-0013's `ADD_SOURCES` note
stands).

### 9.5a MONITOR is an evidentiary state, not a reporting verdict (ADR-0026)

Verification status and reporting eligibility are orthogonal.
- MONITOR is a credible developing signal whose underlying development is not yet
  established: proposed, under negotiation, tendered, awaiting a decisive step, reported
  but awaiting confirmation, or still unfolding.
- **Established is not the same as happened.** A development formally decided, signed,
  awarded, adopted or officially announced is established even when its implementation,
  commencement or effectiveness lies in the future. It is NEW or UPDATE under the normal
  rules and each domain's event-stage taxonomy, never MONITOR because of a future date.
  A formal step towards a decision is MONITOR. Formal steps include a published draft, a
  tender, a shortlist, a filing, a preferred-bidder designation, or talks confirmed by a
  party.
- **Every MONITOR is tracked** (validation refuses an untracked one). A signal not worth
  following is REJECT.
- A MONITOR is report-eligible when the development would be reportable if it happened
  and the signal is already concrete. It is then presented as developing intelligence
  (the Daily Digest Watchlist). A non-reportable MONITOR is tracked but not reported.
- Weak rumour, uncorroborated speculation, commentary and scheduled future events stay
  REJECT.
- A tracked developing story is confirmed (UPDATE), progresses (MONITOR matched to it),
  collapses (UPDATE) or repeats (DUPLICATE), always on the same story.

**Limitation, and a design constraint on M7 and M8.** Verification does not move story
status, so a confirmed or collapsed developing story stays MONITORING.
- Until a deterministic transition rule exists, no consumer may read
  `StoryStatus.MONITORING` as "unresolved".
- Weekly reporting takes lifecycle context from the latest verified milestone, its
  decision and the story's history (`StoryLifecycle`, section 12.1). It never reads
  status.
- M7 added no status-transition rule. **M8's answer: V1 does not need one.** No consumer's
  objective behaviour depends on status. The Daily writer was the one consumer still
  shown it, and no longer is (M8). A status rule stays out of V1 unless M9 review asks
  for it.

Baselines: [`evaluations/milestone_6_monitor_semantics.md`](evaluations/milestone_6_monitor_semantics.md).

### 9.6 Evaluation

`evals/cases/shipping_verification_v2.jsonl` - 28 frozen cases spanning all six decisions
plus the awkward ones: same carrier with an unrelated event, one event across publishers,
republished announcements, genuine later milestones, immaterial follow-ups, date
corrections, conflicting sources, weak single-source evidence, three distinct STALE
patterns, and both reportable-not-trackable and trackable-not-yet-reportable. v2 is v1
after the Milestone 4.1 corrections; every change and its reason, and the accepted
scores, are recorded in [`evaluations/milestone_4_baseline.md`](evaluations/milestone_4_baseline.md).

**Dates are scored in both directions.** A labelled `event_date` is scored for accuracy.
A null one is a claim that the evidence establishes no date, and any date returned there
is an *invented date*, gated at zero - the same check extraction has. A case whose date
was simply never labelled carries `event_date_scored: false` and is scored neither way,
so a correct date is never counted as an invention.

The **evidence** is frozen, so a score moves only when the model, prompt or taxonomy does.
The **shortlist is not** - it is recomputed by the real selection logic, which makes "the
shortlist never offered the right story" a measurable failure of this pipeline rather than
something the fixture papers over. Failures bucket by cause (provider / schema / semantic),
and false-positive matches are reported separately because a wrong link corrupts a tracked
story's history, which is worse than failing to link at all.

```bash
export OPENAI_API_KEY=...
python -m daily_digest.verification.evaluate        # frozen cases, no search runs
export BRAVE_SEARCH_API_KEY=...
python -m daily_digest.verification.smoke           # Brave -> Luna -> shortlist -> Brave -> Sol
```

Neither touches canonical state. `evaluate` produces mutation plans and never applies
them; `smoke` applies only to a scratch ledger named with `--apply-to`, and refuses the
canonical state directory outright.

### 9.7 Within-run duplicate protection (Milestone 5.4.1)

The historical shortlist compares a candidate with *tracked stories*. It cannot see the
run's other candidates. So before Milestone 5.4.1, one development covered by ten
outlets was verified ten times against an empty ledger, and more than one copy could
open a story. Two deterministic stages now sit in front of verification, and a third in
front of the ledger (ADR-0019):

1. **Canonical-URL dedup, before extraction.** `CandidateExtractor.extract_all`
   extracts each `canonical_url` once.
   - The key is conservative: case, default port, fragment, trailing slash and
     click-tracking parameters only.
   - Repeats are kept on the decision as `duplicate_origins`, so every query that found
     a page stays on record.
2. **Consolidation, after extraction.** `verification/consolidation.py` groups
   candidates that describe one development. It uses the same event type, compatible
   dates and countries, a shared canonical entity or corridor, no two-sided exclusive
   entity or headline name, and enough shared evidence.
   - Grouping is complete-linkage over configured competitor, carrier, authority and
     corridor aliases.
   - When in doubt, candidates stay apart. There is no event-type compatibility matrix;
     a pair split only by type is recorded as a disagreement.
   - The representative (source tier, then known date, then entity count, then order)
     carries up to five members' sources to the verifier.
   - A group of one is the candidate exactly as extracted.

One group gets one shortlist, one evidence packet, one verification and at most one
plan. `check_group_plans` enforces this before anything is applied.

3. **CREATE-collision preflight, before persistence.** `apply_plans` first runs
   `verification/preflight.py` over the batch's CREATE plans.
   - The rule is deliberately broader than consolidation: the event type counts as
     evidence, the entity mention test is loose, and there is no headline-name rule.
   - If two CREATEs may be one development, the whole batch is refused
     (`CreateCollisionError`, `mutation_preflight.json`) and nothing is written.
   - Nothing is ever merged or dropped here. UPDATE plans are not examined.

4. **Duplicate adjudication and the backstop (M9A closeout, ADR-0030; shadow operation).**
   Between consolidation and verification, `verification/adjudication.py` finds pairs of
   groups the preflight's rule calls possible duplicates (`find_ambiguous_pairs`; never
   release pairs) and asks `gpt-6-luna` one question per pair: SAME_DEVELOPMENT,
   DIFFERENT_DEVELOPMENT or UNCERTAIN, with a reason.
   - Only SAME merges, by complete linkage, through consolidation's own group builder;
     failures are UNCERTAIN.
   - Decisions are cached by `dfp_` fingerprint (both sides' canonical URLs).
   - Zero calls for everything deterministic code settles.
   - `apply_plans(collision_policy=REFUSE_HARD_ONLY)` then applies a remaining possible
     duplicate as separate stories and reports it (`flagged`). Only a hard collision, two
     stories for one release identity, refuses the batch.
   - Every other caller keeps `REFUSE_ALL`.

Each run writes `consolidation.jsonl` (members, queries, URLs, reasons, verdict, plan) and
`consolidation_summary.json` (before/after counts). The frozen fixture is
`evals/cases/within_run_consolidation_v1.jsonl`, scored offline by
`tests/test_within_run_consolidation.py`. Results are in
[`evaluations/milestone_5_4_1_within_run_dedup.md`](evaluations/milestone_5_4_1_within_run_dedup.md).

---

## 10. Monitoring domains (Milestone 5)

A **monitoring domain** is the unit one run is scoped to. Shipping & Maritime was the
first, Government & Regulation the second, Competitors & Infrastructure (ports and
terminals, Milestone 5.3) the third, Trade Corridors (Milestone 5.4) the fourth,
Economic Zones & Industrial Cities (Milestone 5.5) the fifth, Logistics (Milestone 5.6)
the sixth, and Macroeconomic & Trade Releases (Milestone 5.7) the seventh and last for V1
(ADR-0023). Marine Services, in the brief's list, is out of scope. It is not an
`IntelligenceDomain`, which classifies events. Shipping's candidates fall into
`OCEAN_CARRIERS` and `FREIGHT_SHIPPING_MARKETS`, Government & Regulation's into
`GOVERNMENT_REGULATION`, Competitors & Infrastructure's into `PORTS_TERMINALS`, Trade
Corridors' into `TRADE_CORRIDORS`, Economic Zones' into
`ECONOMIC_ZONES_INDUSTRIAL_CITIES`, Logistics' into `LOGISTICS`, and Macroeconomic & Trade
Releases' into `MACROECONOMICS_TRADE` (ADR-0014, ADR-0017, ADR-0018, ADR-0020, ADR-0021,
ADR-0024).

Every domain runs the **same** code: `Collector`, `CandidateExtractor`, the shortlist,
`EvidenceGatherer`, `CandidateVerifier`, semantic validation and `plan_for`. What differs
is configuration:

| | Where | Shipping & Maritime | Government & Regulation | Competitors & Infrastructure | Trade Corridors | Economic Zones & Industrial Cities | Logistics | Macroeconomic & Trade Releases |
|---|---|---|---|---|---|---|---|---|
| Profile | `monitoring_domains.yaml` | label, prompt, 6 geographies | label, prompt, GCC geographies (UAE first), sweep terms, 10 themes | label, prompt, GCC + Red Sea geographies, sweep terms, competitor terms, 8 themes | label, prompt, GCC + corridor geographies, sweep terms, corridor terms, 6 themes | label, prompt, GCC geographies, sweep terms, zone terms, 6 themes | label, prompt, GCC geographies, sweep terms, geography-scoped competitor terms, 10 themes | label, prompt, GCC + country + emirate geographies, sweep terms, `tracks_indicator_releases`, 3 themes |
| Queries | `collection/queries.py` | 19, built from carriers + corridors + fixed themes (unchanged) | 30: 20 mandatory sweeps, reserved, + 10 themes | 26: 5 sweeps, reserved, + 13 competitor queries + 8 themes | 22: 8 sweeps, reserved, + 8 corridor queries + 6 themes | 30: 4 sweeps, reserved, + 20 zone queries + 6 themes | 23: 4 sweeps, reserved, + 9 competitor queries + 10 themes | 28: 5 sweeps, reserved, + 20 indicator queries (one each, plain keywords) + 3 themes |
| Mandatory sources | `sources.yaml` `monitored_by` | the 4 brief sources | the same 4 + 16 official GCC sources (9 UAE official in all) | the same 4 + the Saudi Ports Authority | the same 4 + Etihad Rail, Hafeet Rail, SAR, TITR association | the same 4 (zone pages come from zone queries) | the same 4 (provider pages come from competitor queries) | the same 4 + the Saudi Press Agency (issuers live in `economic_indicators.yaml`) |
| Named entities | | `carriers.yaml` | - | `competitors.yaml` (13) | `corridors.yaml` (8 monitored) | `economic_zones.yaml` (20) | `competitors.yaml` `monitored_by: LOGISTICS` (9: 7 providers + AD Ports Group, Asyad Group) | `economic_indicators.yaml`: 18 issuers, 20 indicators (identity by id, not by name) |
| Event types | `event_types.yaml` | 16, fallback `OTHER_SHIPPING_EVENT` | 8, fallback `OTHER_REGULATORY_DEVELOPMENT` | 12, fallback `OTHER_PORT_TERMINAL_DEVELOPMENT` | 8, fallback `OTHER_TRADE_CORRIDOR_DEVELOPMENT` | 8, fallback `OTHER_ZONE_DEVELOPMENT` | 8, fallback `OTHER_LOGISTICS_DEVELOPMENT` | 4 release stages (`release_kind`), no fallback |
| Extraction prompt | `prompts/` | `shipping_extraction.md` | `government_regulation_extraction.md` | `competitors_infrastructure_extraction.md` | `trade_corridors_extraction.md` | `economic_zones_industrial_cities_extraction.md` | `logistics_extraction.md` | `macroeconomics_trade_extraction.md` |
| Verifier guidance | `materiality.yaml` | materiality lists | materiality lists + source hierarchy | materiality lists + source hierarchy | materiality lists + source hierarchy | materiality lists + source hierarchy | materiality lists + source hierarchy | registry-as-threshold materiality + source hierarchy |
| Fixtures | `evals/cases/` | `shipping_*` | `government_regulation_*` | `competitors_infrastructure_*` | `trade_corridors_*` | `economic_zones_*` (incl. a cross-domain routing fixture) | `logistics_*` (routing fixture incl. an unowned Marine Services case) | `macro_trade_*` (extraction, routing, verification v1/v2, release lifecycle) |

**Query budget.** A run covers one domain, so `max_queries_per_run` (30) is the domain
cap. Configured domains issue their mandatory-source sweeps first, then one
name-and-alias query per configured competitor where the profile sets
`competitor_query_terms`, then one per monitored corridor where it sets
`corridor_query_terms`, then one per configured zone where it sets `zone_query_terms`, then each configured
economic indicator's own plain-keyword query where it sets `tracks_indicator_releases`,
then themes. The cap trims from the end. Sweeps that alone exceed the cap raise `QueryBudgetError`, and are never silently
dropped.

**Evidence.** The primary-source verification query targets a configured carrier's
domain, then a configured competitor's first official domain, then a configured economic
zone's, and failing all three the domain of a configured source whose authority the
candidate names (`MandatorySource.aliases`). A page on a competitor's or zone's own domain
is classified first-party (`TIER_1`, `COMPANY_NEWSROOM`) unless it is a configured
mandatory source, which keeps its own classification. For an indicator release, the
primary-source query targets the configured issuer's first domain instead, and the
recency query names the indicator and its reference period. An issuer's own page takes
the issuer's configured tier and type. This happens only in a Macroeconomic & Trade
Releases run, the one domain whose entry points pass the indicator registry
(`MonitoringDomainConfig.indicators_for`).

**Competitor identity is deterministic** (ADR-0017). The shortlist compares entities with
an `entity_key`. The competitor-aware key maps a configured competitor's name and aliases
to its canonical name ("AD Ports" = "Abu Dhabi Ports" = "AD Ports Group"), and casefolds
everything else exactly as before. The model's entity strings are never rewritten.
One shared operator or port is a reason to compare, never a match.

**Zone identity is deterministic too** (ADR-0020). `economic_zones.yaml` holds 20 zones,
industrial cities and zone authorities. `competitor_entity_key(competitors, zones)`
resolves competitors first, then zones ("KEZAD" = "Khalifa Economic Zones Abu Dhabi"), and
casefolds everything else; consolidation and the CREATE preflight fold zones the same way.
Validation rejects an alias naming two zones, an alias made only of generic zone words,
and any `reserved_names` entry: bare place names a port, city or plant shares with a zone
("Jebel Ali", "Sohar", "Duqm"). A sub-zone is never an alias of its parent. One shared
zone, like one shared operator, is a reason to compare, never a match: a zone's other
tenants are exactly what the verifier must rule out. Every existing domain's
verification-fixture shortlist, verification queries and query set are pinned identical
with and without zones.

**Logistics providers are competitors, scoped by domain** (ADR-0021). `competitors.yaml`
is the one company-identity registry for every domain that searches by competitor. Each
entry's `monitored_by` decides which domains' runs query it (`CompetitorsConfig.for_domain`,
applied in query construction only). Identity is global: DHL's aliases fold in every
domain's run. A division trading under the group's own brand is the group ("DHL Supply
Chain" = "DHL" = "DHL Group"). A separately branded subsidiary (CEVA, Noatum, Schenker) is
never an alias. Aliases added from Milestone 5.6 cite first-party `alias_evidence`.

**Known company aliases are exact and evidenced** (ADR-0020 amendment).
`entity_aliases.yaml` lists companies in no other registry that a cited source establishes
under several names ("SABIC AN" = "SABIC Agri-Nutrients"). The keys resolve competitors,
then zones, then known aliases. Matching is exact; `ambiguous_names` ("SABIC") never
resolve. This is what keeps a tenant project one story when a later stage names the
company differently: stages are UPDATE milestones, not new event types.

**A known "Name (Alias)" form resolves only when both parts name the same entry**
(ADR-0022, M5.6.1). One resolver in `config/schema.py` backs every registry's `find()`:
sources, carriers, competitors, zones, entity aliases and corridors. The whole text is
matched exactly first. Only if that fails, and the text is exactly one name followed by
one terminal parenthetical, are the two parts matched, each exactly, and the text
resolves only when both name the same entry. "Gulf Warehousing Company (GWC Group)"
resolves. "International Logistics Company (ILC)", "GWC (UAE)" and "Company A (NewCo)" do
not. A parenthesis never teaches an alias, and no acronym, prefix or similarity is tried.
The shortlist, consolidation, the preflight and the evidence query all see it through
`find()`.

**Corridors are one registry, scoped by domain** (ADR-0018). `corridors.yaml` holds
Shipping's three maritime lanes, searched with their `terms`, and Trade Corridors' eight
overland and multimodal corridors, which are identities with aliases. Each corridor's
`monitored_by` decides which domains query it and list it in extraction context:
`CorridorsConfig.for_domain`. No other domain's input moved. The shortlist's
`corridor_key` resolves a corridor's aliases, including "Name (ACRONYM)" when both parts
name it (ADR-0022), to one canonical name for `SHARED_CORRIDOR`. A shared corridor, like a shared operator, is a
reason to compare, never a match.

**Release identity is deterministic and exact** (ADR-0024). An indicator release belongs
to exactly one story: its indicator and reference period (section 6.7).
- **Shortlist:** a story with the same identity is ranked first (`SAME_RELEASE`). A
  release story of any other indicator or period is never offered.
- **Validation:** a release may match only a same-identity story, and may not open a
  second one beside it (NEW, or a tracked MONITOR).
- **Consolidation:** one release's coverage by several outlets is one development when
  indicator, period, stage and issuer match. Entity names and headline words decide
  nothing for releases, so an official release, a wire and a newspaper naming the
  statistics office differently still group.
- **CREATE preflight:** collides on identity alone, and different releases never collide.

This is the one place a shared identity is a match rather than a reason to compare,
because the identity is exact configuration, not a name. A release candidate is still
compared with non-release stories as before.

**Domain ownership follows the central development** (ADR-0018):
- Shipping owns carrier services, port calls and maritime routing and disruption.
- Competitors & Infrastructure owns a port or terminal's concessions, ownership, berths
  and capacity.
- Government & Regulation owns national customs, trade rules, trade agreements and
  sanctions.
- Trade Corridors owns multimodal, route-level connectivity: corridor agreements,
  infrastructure milestones, service launches, capacity and transit time,
  corridor-specific border and customs facilitation, land, rail and border disruption,
  and route realignment.
- Economic Zones & Industrial Cities owns zone launches and expansions (including new
  clusters inside a zone), tenant-serving zone infrastructure, material tenant
  investments and their start of operations, zone operators entering new markets, and
  a zone's own commercial incentive programmes (ADR-0020). A zone law, SEZ regulation or
  tax rule stays Government & Regulation's; a berth or terminal next to a zone stays
  Competitors & Infrastructure's; a rail link from a zone stays Trade Corridors'.
  `python -m daily_digest.extraction.routing` checks this on a frozen fixture: each owner
  accepts its case and the Economic Zones extractor rejects the others.
- Logistics owns a logistics provider's facilities (including one inside a zone),
  contract logistics and forwarding, customers' outsourcing contracts, logistics
  acquisitions and joint ventures, market entry, new service lines and material
  automation (ADR-0021). Ownership follows the event, not the company: Maersk's new
  ocean service is Shipping's, while its contract-logistics warehouse is Logistics'. A
  zone's own warehousing is Economic Zones', and a dry port is Competitors &
  Infrastructure's. Marine services (towage, pilotage, ship agency, bunkering and the
  rest) belong to no domain. The Logistics extractor must reject them, and the routing
  fixture marks such a case `owner: null`.
- Macroeconomic & Trade Releases owns the statistical release itself: a configured
  indicator's forecast, estimate, official figure or revision by a configured issuer
  (ADR-0024). An economic, tax, customs, trade or FDI policy stays Government &
  Regulation's even when it quotes figures. A tenant's investment stays Economic Zones',
  a logistics facility or contract Logistics', and corridor connectivity or traffic Trade
  Corridors'. The national or regional trade-volume or FDI release is this domain's.
  `macro_trade_routing_v1` checks each boundary.

**Shipping is pinned.** `tests/golden/` holds Shipping's query set, extraction input,
structured-output schema and verifier input, captured from the Milestone 4.1 code. A test
fails if adding a domain moves any of them. The shared verifier prompt's neutral wording is
the one deliberate Shipping-visible change. It is re-evaluated against the Milestone 4
baseline.

Every entry point takes `--domain` (default `SHIPPING_MARITIME`):

```bash
python -m daily_digest.collection.poc          --domain GOVERNMENT_REGULATION
python -m daily_digest.extraction.evaluate     --domain GOVERNMENT_REGULATION
python -m daily_digest.verification.evaluate   --domain GOVERNMENT_REGULATION
python -m daily_digest.verification.smoke      --domain GOVERNMENT_REGULATION
python -m daily_digest.verification.smoke      --domain COMPETITORS_INFRASTRUCTURE
python -m daily_digest.verification.shadow     --domain COMPETITORS_INFRASTRUCTURE --skip-official
python -m daily_digest.verification.smoke      --domain TRADE_CORRIDORS
python -m daily_digest.verification.shadow     --domain TRADE_CORRIDORS --skip-official
python -m daily_digest.verification.smoke      --domain ECONOMIC_ZONES_INDUSTRIAL_CITIES
python -m daily_digest.verification.shadow     --domain ECONOMIC_ZONES_INDUSTRIAL_CITIES --skip-official
python -m daily_digest.verification.smoke      --domain LOGISTICS
python -m daily_digest.verification.shadow     --domain LOGISTICS --skip-official
python -m daily_digest.extraction.routing
python -m daily_digest.extraction.routing      --fixture evals/cases/logistics_routing_v1.jsonl
python -m daily_digest.extraction.evaluate     --domain MACROECONOMICS_TRADE
python -m daily_digest.verification.evaluate   --domain MACROECONOMICS_TRADE
python -m daily_digest.verification.evaluate   --domain MACROECONOMICS_TRADE --fixture evals/cases/macro_trade_release_lifecycle_v1.jsonl
python -m daily_digest.verification.smoke      --domain MACROECONOMICS_TRADE
python -m daily_digest.extraction.routing      --fixture evals/cases/macro_trade_routing_v1.jsonl
```

The Macroeconomic & Trade Releases extraction evaluation adds four gates, fixed before its
first run: release-stage, indicator and reference-period accuracy (each at least 90%),
and zero invented previous values. It also reports issuer accuracy. Fixtures without
release labels report none of these.

The evaluate commands write each case's expectation and verdict to their results file,
and the shadow report keeps every verified candidate's verdict. A miss can therefore be
diagnosed from the run that produced it.

---

## 11. Daily Executive Digest (Milestone 6)

The reporting pipeline turns one reporting window's verified developments into a short
executive report. It is a presentation and synthesis layer, not another research or
verification layer (ADR-0025).

```text
verified developments (verification_results.jsonl)
        +  read-only Story Ledger snapshot
        ↓
assemble_daily_input      (Python: window, eligibility, grouping, routing, context)
        ↓
DailyDigestInput  ──── excluded developments recorded, never sent
        ↓
DailyDigestWriter         (gpt-6-sol, Structured Outputs, refs bound to the packet)
        ↓
draft_conflicts           (Python: fail, never coerce; one bounded repair)
        ↓
compose_digest            (Python: sections, sources, provenance, figure lines)
        ↓
render_markdown           (Python: deterministic layout)
```

### 11.1 The input packet

- **Window.** `ReportingWindow(start, end, timezone)` is explicit; nothing reads the clock.
  A development belongs to the digest when it was *verified* in `[start, end)`. The
  timezone is `reporting.timezone` (`Asia/Dubai`). The digest date is the local date at the
  window's end. The shadow Daily window is set by the orchestrator (section 14).
- **Eligibility.** A development is excluded, with its reason recorded, when:
  - it was verified outside the window;
  - it is REJECT, STALE or DUPLICATE (whatever its flag says);
  - it is not `report_eligible`.

  `should_track` alone is never permission to report. `DigestDevelopment` refuses to be
  constructed for an ineligible verdict, so no packet can carry one.
- **One story, one entry.** Developments of one story in the window become one entry,
  which is how one development appears only once in the body. The link to the ledger is
  exact, from the mutation layer's own provenance:
  - an UPDATE uses `canonical_event_id`;
  - a created story is matched on `first_seen == verified_at`, the title, and a milestone
    with the verdict's decision.

  An UPDATE naming a story the ledger does not hold raises `DigestInputError`. A
  development verification judged reportable but not worth tracking has no story, and is
  still reported.
- **Section routing** (`route_section`), never the writer's choice:

  | Entry | Section |
  |---|---|
  | macro release, NEW or UPDATE | Macro & Trade Pulse |
  | otherwise any NEW (the story is new today) | New Developments |
  | otherwise UPDATE | Updates to Tracked Developments |
  | MONITOR only | Watchlist |

- **Bounded story context.** At most `max_prior_milestones` (3) earlier milestones: the
  original one and the most recent ones, with a count of what was left out. It never
  includes today's own milestones, or anything recorded after the window.
- **Release context.** Built from `ledger.releases.release_history`:
  - the stages on record by the window's end;
  - the configured indicator, issuer names, measure labels and units;
  - exact comparisons, only when today's stage is the latest outturn.

  A stage the ledger does not hold is today's own release. The writer is never asked to
  reconstruct a release from prose.
- **Sources.** Those verification approved: the verifier's cited sources, else the
  candidate's own.
  - Deduplicated, then ranked: first-party or official first, then established media,
    then trade press.
  - Bounded by `max_sources_offered`.
  - Offered by reference (`E03-S1`); URLs never reach the model.

### 11.2 The writer and its limits

`DailyDigestDraft` holds only editorial choices:
- body items (entry reference, headline, development, why it matters, source references,
  selection rationale);
- Executive Summary bullets that reference body items;
- an omission reason for every entry left out.

`schema_for_packet` binds every reference field to the packet's own references. The writer
has no section, URL, date or Markdown field.

Validation refuses a draft for any of these:
- an unknown or cross-entry reference;
- an entry in both the body and the omissions, or in neither;
- a duplicate body item;
- an empty body when entries exist;
- body over `max_body_items` (12), Watchlist over `max_watchlist_items` (3), or summary
  over `max_summary_bullets` (5) or over the body count;
- sources outside 1..`max_sources_per_item` (2);
- a word cap exceeded;
- a URL or an internal reference in prose;
- a number or date that the entry's supplied facts do not contain (`grounding.py`).

The grounding rule turns a computed difference, a converted unit or a figure borrowed from
another entry into a rejection. One bounded repair attempt follows; after that the draft
is a failure and nothing is published.

### 11.3 Output and provenance

`compose_digest` assembles the validated `DailyDigest`:
- items in fixed section order, and the writer's order within each section;
- sources resolved to URLs;
- per-item provenance (development, story, milestone, decision, verified time, evidence
  URLs);
- omissions with their reasons, writer usage, and a `DigestRecord`.

A release item carries **figure lines rendered by Python** from verified facts. Each line
sets beside a figure only the same measure: latest forecasts, the figure it replaces, and
the previous comparable value the source stated. `render_markdown` owns all layout and
leaves out empty sections. With no eligible entry, the digest is the fixed low-news text,
and no model is called.

Artefacts go to the gitignored `digests/daily/<date>/<digest_id>/`:
- `digest_input.json`, with the exclusions;
- `daily_digest.json`;
- `daily_digest.md`.

Nothing is committed, and the ledger is not written.

### 11.4 The Watchlist: developing intelligence (ADR-0026)

A MONITOR that verification judged report-eligible is a credible, material developing
signal. It goes to the Watchlist, capped at `max_watchlist_items` (3), and never to New
Developments. It is written as developing:
- its entry states its evidentiary status;
- earlier milestones recorded as MONITOR are marked "recorded then as a developing
  signal";
- validation refuses a Watchlist item whose headline or development carries no status
  language ("reported", "proposed", "in talks", "awaiting approval" and so on).

When the story is later confirmed or collapses, verification answers UPDATE on the same
story. The item then moves to Updates, with the earlier signal as context.

### 11.5 Running it

```bash
export OPENAI_API_KEY=...
python -m daily_digest.reporting.evaluate                      # frozen fixture, no search
python -m daily_digest.reporting.daily --run-dir runs/<run_id> \
    [--run-dir runs/<another>] --window-end 2026-09-25T06:00:00+04:00 \
    [--window-start ...] [--ledger-dir <scratch>] [--input-only]
```

The frozen fixture is `evals/cases/daily_digest_v2.jsonl`: v1's scenarios plus a two-day
developing-signal lifecycle (ADR-0026). v1 (`daily_digest_v1.jsonl`) holds five
scenarios:
- a 29-development day across all seven domains;
- the four macro cases;
- three stage-change updates;
- a one-item day;
- an empty day.

Each development is labelled for evaluation only (MUST_INCLUDE, MAY_INCLUDE,
SHOULD_OMIT, expected section, key numbers and dates); labels never reach the writer.
Results are in
[`evaluations/milestone_6_daily_digest.md`](evaluations/milestone_6_daily_digest.md).

---

## 12. Weekly Executive Digest (Milestone 7)

```text
Daily Digest  = what materially changed today
Weekly Digest = how the most important stories evolved across the week
```

**Weekly reporting consumes verified developments and Story Ledger history directly, not
Daily Digest prose or Daily Digest selection** (ADR-0027). A report-eligible development
the Daily Digest left out for space is exactly as available to the week as one it
published. The weekly package imports no Daily Digest packet, draft, digest, renderer or
artefact (`tests/test_weekly_independence.py`). There is no weekly search.

```text
the week's verification_results.jsonl (+ earlier runs, for carry-forward only)
        +  read-only Story Ledger snapshot
        ↓
assemble_weekly_input     (Python: window, story aggregation, end state, bounds, routing)
        ↓
WeeklyDigestInput: one WeeklyStoryBundle per story ── excluded developments and
        ↓                                              non-reportable stories recorded
WeeklyDigestWriter        (weekly_writer: gpt-6-sol, Structured Outputs, refs bound)
        ↓
weekly_draft_conflicts    (fail, never coerce; one bounded repair)
        ↓
compose + render          (Python: sections, links, figure lines, carry-forward note)
```

### 12.1 The story bundle

- **Window.** It is an explicit `ReportingWindow` in `Asia/Dubai`. A development belongs
  to the week when it was *verified* in `[start, end)`, and ledger history recorded
  after the end is ignored. The CLI defaults the start to seven days before the explicit
  end. Nothing reads the clock.
- **One story, one bundle.** Every in-window verdict on a story joins one bundle, linked
  exactly as in section 11.1. A bundle is a writer candidate only when at least one of
  its developments this week is report-eligible and not REJECT, STALE or DUPLICATE.
  - Those developments are the item's news.
  - Every other verified milestone is shown as **context only** and can never become an
    item.
  - A story with only non-reportable activity is recorded as `NO_REPORTABLE_DEVELOPMENT`.
  - An untracked reportable development is its own bundle.
- **End state from the latest verified milestone, never `StoryStatus`.**
  - `StoryLifecycle.DEVELOPING` means the latest milestone is a MONITOR; `ESTABLISHED`
    means NEW or UPDATE.
  - An UPDATE may confirm, advance, delay, cancel or end a story. The writer is told so,
    and never sees status.
  - `open_signal` means a report-eligible MONITOR follows the last NEW or UPDATE.
- **Bounded history.**
  - Before the week: the origin and where the story stood when it began
    (`max_prior_milestones`, 2).
  - Inside it: at most `max_week_milestones` (6), keeping the first, the last and every
    change of decision first.
- **Carry-forward.** A story can be carried forward when:
  - a report-eligible MONITOR from an earlier run the caller supplied is still the
    story's open state at the end of the week;
  - the story gained nothing reportable this week.

  It is offered to Watch Ahead marked `carry_forward`, with the date it last changed.
  Eligibility comes from the verdict, never from a Daily Digest. No age threshold is
  imposed.
- **Release context** comes from `ledger.releases.release_history` at the window's end:
  - every stage, marked by whether it came this week;
  - each institution's original and latest forecast, paired by issuer;
  - exact comparisons, only when the latest outturn came this week.

  Another reference period is another story.
- **Sources.** The approved sources of the reportable developments, ranked by authority
  and then recency, capped at 4. Coverage volume is never counted.
- **Source conflicts.** The verifier's recorded `evidence_conflicts` are passed
  verbatim, with a rule not to state a disputed fact as settled. They are never parsed.

### 12.2 Sections and limits

| Bundle | Section |
|---|---|
| open report-eligible developing signal, or carry-forward | Watch Ahead |
| macro release story | Macro & Trade Weekly Pulse |
| first seen this week (a MONITOR confirmed this week included) | New Developments |
| tracked before the week | Story Progression |

`config/app.yaml` `reporting.weekly` sets the limits:
- at most 12 body stories (the prompt asks for six to ten), of which at most 3 in Watch
  Ahead;
- between 3 and 5 summary bullets (fewer only when there are fewer stories);
- 1-2 sources per item;
- word caps.

`weekly_draft_conflicts` reuses the Daily Digest's grounding. Every number and date must
appear in the story's block or the reporting period. It also refuses:
- a bad reference, a duplicate, an orphan or a cap breach;
- a Watch Ahead headline or what-changed without status language;
- a URL or an internal reference in prose.

Packet validation recomputes every route. An empty week is the fixed low-news text, with
no model call.

### 12.3 Output and running it

Artefacts go to the gitignored `digests/weekly/<date at window end>/<digest_id>/`:
- `weekly_input.json`;
- `weekly_digest.json`, with per-item story, milestone, decision and evidence provenance,
  the rationale, and every omission's reason;
- `weekly_digest.md`.

The ledger is never written.

```bash
python -m daily_digest.reporting.weekly_evaluate                 # frozen fixture, no search
python -m daily_digest.reporting.weekly --run-dir runs/<run_id> [--run-dir ...] \
    --window-end 2026-09-27T00:00:00+04:00 [--window-start ...] [--ledger-dir <scratch>] \
    [--input-only]
```

The frozen fixture is `evals/cases/weekly_digest_v1.jsonl`:
- **`full_week`:** 41 verified developments, 23 candidate stories and all seven domains,
  built with the real mutation layer;
- **`quiet_week`;**
- **`empty_week`.**

Results are in
[`evaluations/milestone_7_weekly_digest.md`](evaluations/milestone_7_weekly_digest.md).

---

## 13. Objective end-to-end system validation (Milestone 8)

M8 answers one question: **does the complete V1 system behave correctly according to its
architecture and contracts across several consecutive runs?** It validates machine and
system correctness. Subjective editorial and executive-usefulness evaluation is
intentionally deferred to M9, on real shadow output (ADR-0028).

```text
frozen search results ─► CandidateExtractor (real; model replayed or live)
                      ─► consolidate ─► EvidenceGatherer (shortlist real, evidence frozen)
                      ─► CandidateVerifier (real; model replayed or live)
                      ─► check_group_plans ─► preflight ─► apply_plans ─► ONE scratch ledger
per day:   read_verified ─► assemble_daily_input ─► DailyDigestWriter ─► compose ─► render
per week:  read_verified ─► assemble_weekly_input ─► WeeklyDigestWriter ─► compose ─► render
```

- **Frozen at the network boundary only.** Search results, verification evidence and
  model answers are frozen; every Python stage is the production code. A replayed
  verdict names its matched story by key, and the harness resolves it to the id minted
  earlier in the run. So a story the shortlist fails to offer fails verification as in
  production. The writers are a deterministic draft builder behind the same provider
  interface; validation, composition and rendering are real.
- **One ledger across the timeline.** Runs execute in time order. Each Daily Digest is
  built as soon as its window closes. The Weekly Digests are built at the end, from a
  ledger that already holds history recorded after their windows (the leakage they must
  ignore).
- **The harness is the clock.** Each verdict is re-stamped with the scenario's fixed
  Asia/Dubai run time before its plan is applied.
- **Objective gates only** (`e2e/gates.py`): pipeline, state, Daily, Weekly and
  operational. A gate with nothing to measure fails, and each has a negative control.
- **Idempotency ownership.**
  - Within a run: canonical-URL dedup, then consolidation.
  - Across runs: the shortlist and the verifier's DUPLICATE.
  - Reporting is read-only. `add_sources` and `record_digest_appearance` are idempotent.
  - `apply_plans` replaying the same verdict batch is not idempotent, and never was
    promised to be. M9A adds the run-completion record that makes a retried window a
    no-op (section 14).
- **Atomicity.** `apply_plans` applies a batch inside `StoryLedger.atomic()`: one write,
  memory and file restored on any failure, no write when nothing changed. A run the
  preflight refused is not reportable (`read_verified` raises `BlockedRunError`).

```bash
python -m daily_digest.e2e.evaluate                 # replay: network-free
python -m daily_digest.e2e.evaluate --models live   # frozen search, real models
```

Results: [`evaluations/milestone_8_end_to_end_validation.md`](evaluations/milestone_8_end_to_end_validation.md).

---

## 14. Shadow operation (Milestone 9A)

The production-intended orchestration, run by hand in M9A and on a schedule in M9B
(ADR-0029). It composes the existing stages; it adds no pipeline logic.

```text
daily:  identity -> refuse if settled / waiting on BLOCKED -> stage the shadow ledger
        -> 7 x run_domain (collection -> extraction -> consolidation -> duplicate
           adjudication -> evidence -> verification -> preflight backstop ->
           apply_plans on the STAGED ledger)
        -> window -> assemble (from the domain runs' verdicts) -> writer -> validate -> render
        -> digest artefacts -> promote the staged ledger -> record.json (last)
        -> one commit, pushed without force to shadow-state
weekly: identity -> refuse if settled / waiting -> read the retained COMPLETED dailies'
        verdicts (RuntimeStore.verified_developments)
        -> assemble -> writer -> validate -> render -> record -> commit + push
```

- **Where state lives.** An orphan branch, `shadow-state`, never merged into `main`:
  the shadow ledger (same format and operations as the canonical one), run records,
  review packets and the existing run and digest artefacts. A run refuses a directory
  that is, contains or sits inside the canonical state directory, and checks the
  canonical ledger's checksum around every run.
- **Storage seams.** The orchestrator reaches state only through a `RuntimeStore`
  (`shadow/runtime.py`), one unit of work per command: `verify` returns the base version,
  writes in between (records, decisions, the promoted ledger) are provisional, and
  `persist` is where they become durable. It offers run records and collision decisions,
  the adjudication cache, a read-only `stories()` snapshot and an opaque `ledger_version()`
  token, a staged working ledger, and completed runs' verdicts
  (`verified_developments`, a read that applies no rule). `GitStateStore` and
  `LocalStateStore` are the one file layout above and differ only in how it is made
  durable. `StoryLedger` keeps every ledger rule over a `LedgerBackend`
  (`ledger/backend.py`) that only loads and saves: `JsonlLedgerBackend` is ADR-0005's file
  and `MemoryLedgerBackend` is an in-process working copy. These are the insertion points
  ADR-0031 names for a later PostgreSQL store; none exists yet, and behaviour is
  unchanged. A run's own verdicts go to its Daily Digest in memory, with the same
  `verification_results.jsonl` files still written as diagnostics and for Weekly. Weekly
  refuses a run whose record says its batch was blocked (`preflight` on its domain runs),
  never by reading `mutation_preflight.json`; and the pairs `allow-distinct` accepts come
  from `RunRecord.collision_pairs()`, whose serialised form is unchanged.
- **Identity and windows.** `shadow-daily-<D>-asia-dubai` reports the completed day
  `[D-1 00:00, D 00:00)` Asia/Dubai; `shadow-weekly-<start>-<end>-asia-dubai` is
  `[Sunday, Sunday)`, exactly its seven daily windows. Windows follow from the run id
  alone. Verdicts are stamped with the run's logical time (the last hour of its window,
  as the M8 harness stamps scenario time), so they fall inside the window whenever the
  run executes; real execution times are in the record.
- **Collision decisions.** A person may record ALLOW_DISTINCT for one exact pair a
  BLOCKED run reported, by the fingerprint of both sides' source URLs;
  `apply_plans(allowed_collisions=...)` then lets only that pair through (ADR-0019
  amendment). A hard release-identity collision (two stories for one indicator release) is
  never allowed: `allow-distinct` refuses it and a retry ignores an older decision on it
  (ADR-0029 amendment, V2 wiring).
- **Lifecycle.** Durable statuses COMPLETED, BLOCKED, FAILED, ABANDONED. A completed or
  abandoned window is a no-op (`ALREADY_COMPLETED`, `ABANDONED`); a FAILED one may be
  retried from the untouched state; a BLOCKED one only with `--retry-blocked`. While a
  daily is BLOCKED, later runs return `WAITING_ON_BLOCKED`; a weekly waits for its seven
  days (`WAITING_ON_DAILY`).
- **Atomic completion.** Only a COMPLETED run promotes the staged ledger, and only after
  the digest is validated and written. A BLOCKED or FAILED run writes its record and
  diagnostics, never a digest, never the ledger.
- **Concurrency.** The workflow's concurrency group serialises runs; the push is a
  compare-and-swap and is refused if the branch moved (`FAILED_STATE_PERSISTENCE`).
- **Provider failures.** The orchestrator's fail-fast wrappers abort the run on any
  provider failure other than an item-level response error; `insufficient_quota` is a
  non-retryable `ProviderQuotaExhaustedError`. A stage that attempted three or more
  items and failed on all is a failed run, never a quiet day.
- **Outcomes and exit codes.** 0 COMPLETED / ALREADY_COMPLETED / ABANDONED,
  1 FAILED_PIPELINE, 2 FAILED_CONFIG, 3 BLOCKED_COLLISION, 4 WAITING_ON_BLOCKED,
  5 FAILED_PROVIDER, 6 FAILED_VALIDATION, 7 FAILED_STATE_PERSISTENCE, 8 WAITING_ON_DAILY,
  9 RUNTIME_BUSY (PostgreSQL runtime only: another state-changing command currently holds
  the advisory lock, so nothing ran or was written; run it again later)
  (and 0 DECISION_RECORDED for `allow-distinct`). Each run prints a
  summary (also written to the Actions job summary) and writes
  `shadow_runs/<run_id>/review.md` for the human reviewer.

Operations: [`operations/shadow_runbook.md`](operations/shadow_runbook.md). Results:
[`evaluations/milestone_9a_shadow_readiness.md`](evaluations/milestone_9a_shadow_readiness.md).

---

## 15. Quality gates

`ruff check` (lint), `ruff format --check` (formatting), `mypy` in strict mode (static
types), and `pytest` with coverage. CI runs exactly these four on pull requests and on
pushes to `main`, with no credentials and no external calls.

---

## 16. V1 roadmap and scope (ADR-0023)

V1 domain scope froze after Milestone 5.7. The seven V1 domains are those in section 10.
The remaining V1 milestones build and prove the product:

```text
M5.7  Macroeconomic & Trade Release Tracker   (complete)
      ↓
V1 DOMAIN FREEZE
      ↓
M6    Daily Executive Digest                  (complete)
      ↓
M7    Weekly Executive Digest                 (complete)
      ↓
M8    Objective End-to-End System Validation  (complete)
      ↓
M9A   Shadow Operation Readiness              (this milestone)
      ↓
M9B   7-14 Day Scheduled Shadow Operation + Human Product Review   (next)
      ↓
M10   V1 Production
```

Structured market data (the brief's original Milestone 8), freight indices, dedicated
Geopolitics & Security, Marine Services, direct source/RSS monitoring, provider blending,
further domains, semantic matching, a database, historical analytics and dashboards are
in the V2 / Later Backlog (`BUILD_BRIEF.md` section 18). Earlier documents use the
brief's original milestone numbers; ADR-0023 maps them.
