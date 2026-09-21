# Architecture

Companion to the specification in [`BUILD_BRIEF.md`](BUILD_BRIEF.md). This document
records what exists today, what the end state looks like, and the conventions that get
us from one to the other.

**Current milestone: 0 - Repository Bootstrap (complete). Next: Milestone 1.**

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
└── models.yaml                 Per-stage provider/model assignment (placeholders)

src/daily_digest/
├── __init__.py                 Package version
├── py.typed                    Ships type information to consumers
├── logging_setup.py            Logging foundation (text + JSON formatters)
└── config/
    ├── errors.py               ConfigError
    ├── loader.py               YAML reading + validation
    ├── schema.py               Typed schemas for config/*.yaml
    └── settings.py             Environment/.env settings (credentials)

tests/                          Test suite for the above
.github/workflows/ci.yml        Lint, format, types, tests
```

No collection, extraction, verification, ledger, reporting, provider, market-data or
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
| `models/` | Pydantic domain contracts (`CandidateEvent`, `VerifiedEvent`, `StoryEvent`, …) | Milestone 1 |
| `ledger/` | Story/Event Ledger persistence and queries (JSONL) | Milestone 1 |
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
| `event_types.yaml` | Event type taxonomy | Milestone 1 |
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

## 6. Event lifecycle (reference, Milestone 4)

Every verified candidate receives exactly one of `NEW`, `UPDATE`, `DUPLICATE`, `STALE`,
`MONITOR`, `REJECT` (brief section 6). Publication date and underlying event date are
always separate fields - that separation is what allows recycled coverage of an old
event to be rejected.

---

## 7. Quality gates

`ruff check` (lint), `ruff format --check` (formatting), `mypy` in strict mode (static
types), and `pytest` with coverage. CI runs exactly these four on pull requests and on
pushes to `main`, with no credentials and no external calls.
