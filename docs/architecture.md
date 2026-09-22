# Architecture

Companion to the specification in [`BUILD_BRIEF.md`](BUILD_BRIEF.md). This document
records what exists today, what the end state looks like, and the conventions that get
us from one to the other.

**Current milestone: 1 - Data Contracts and Story Ledger (complete). Next: Milestone 2.**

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

---

## 2. What exists today

```text
config/
├── app.yaml                    Application behaviour
├── event_types.yaml            Business event taxonomy (shipping only, for now)
└── models.yaml                 Per-stage provider/model assignment (placeholders)

state/
└── story_ledger.jsonl          Canonical, version-controlled memory (ADR-0005)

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
│   └── operations.py           ResearchRun, SourceCoverage, MarketObservation,
│                               DigestRecord, ProviderUsage
└── ledger/
    ├── errors.py               LedgerError and subclasses
    └── store.py                StoryLedger - JSONL persistence and queries

tests/                          Test suite for the above
.github/workflows/ci.yml        Lint, format, types, tests
```

No collection, extraction, verification, reporting, provider, market-data or
orchestration code exists yet. Nothing makes an external API call.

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
| `collection/` | Direct source monitoring, search adapters, coverage logging | Milestone 2 |
| `providers/` | Search and model provider interfaces and adapters | Milestone 2-3 |
| `extraction/` | Candidate event extraction from retrieved sources | Milestone 3 |
| `verification/` | Verification, deduplication, lifecycle decisions | Milestone 4 |
| `reporting/` | Daily and weekly digest generation | Milestone 6-7 |
| `market_data/` | Structured numeric indicator observations | Milestone 8 |
| `orchestration/` | Run sequencing, budgets, failure handling | Milestone 6+ |

Top-level directories `prompts/`, `evals/`, `state/`, `runs/` and `digests/` follow the
same rule. The last three are runtime artefacts and are gitignored.

### 3.2 End-state configuration files

From brief section 9. `app.yaml` and `models.yaml` exist today.

| File | Purpose | Introduced by |
|---|---|---|
| `app.yaml` | Environment, logging, core paths | **Milestone 0** |
| `models.yaml` | Per-stage provider and model assignment | **Milestone 0** |
| `event_types.yaml` | Business event taxonomy | **Milestone 1** |
| `sources.yaml` | Mandatory and monitored sources, tiers | Milestone 2 |
| `carriers.yaml` | Ocean carriers relevant to GCC trade | Milestone 2 |
| `corridors.yaml` | Trade corridors | Milestone 2-3 |
| `geographies.yaml` | Countries, markets, priority weighting | Milestone 3-5 |
| `materiality.yaml` | Thresholds for publication-worthiness | Milestone 4 |
| `competitors.yaml` | Regional competitors by business line | Milestone 5 |
| `economic_indicators.yaml` | Macro indicator definitions | Milestone 8 |
| `freight_indices.yaml` | Freight-rate index definitions | Milestone 8 |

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
| `CandidateEvent` | Extraction (M3) | A proposed development. Unverified: `possible_event_date` is a guess and `event_type` may be outside the taxonomy. Requires at least one `Source`. |
| `VerifiedEvent` | Verification (M4) | A decision about one candidate. **Composes** the candidate verbatim rather than subclassing it, so what was proposed stays distinguishable from what was concluded. |
| `StoryEvent` | Ledger (M1) | The canonical tracked development, with its milestone, source and digest history embedded. |
| `DigestRecord` | Reporting (M6/M7) | A generated digest and the stories it carried. `DigestAppearance` is the back-reference stored on the story. |

Each stage preserves the one before it, so brief section 4.5's audit trail
(`Source → Candidate → Verification → Ledger → Digest`) is reconstructible from stored
data alone.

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
| `MONITOR` | May create, or move a story to, `MONITORING`. |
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

`config/event_types.yaml` currently covers Shipping & Maritime only, because Milestones
2-4 are restricted to that domain. Other domains add theirs in Milestone 5. Types
describe the underlying business event - not the article format, not its materiality,
and not its lifecycle.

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

---

## 7. Quality gates

`ruff check` (lint), `ruff format --check` (formatting), `mypy` in strict mode (static
types), and `pytest` with coverage. CI runs exactly these four on pull requests and on
pushes to `main`, with no credentials and no external calls.
