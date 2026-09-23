# ClaudeDailyDigest V2

## 1. Project Context

This is a new repository.

There is no legacy implementation to preserve, migrate or remain compatible with.

Build the system cleanly from first principles using a phased implementation approach.

Do not attempt to implement the entire system in one pass.

Each major phase must:

1. Have a defined objective.
2. Produce a testable output.
3. Pass its acceptance criteria.
4. Be documented.
5. Be committed before the next major phase begins.

The application will ultimately run automatically through GitHub Actions.

Claude Code is the development environment.

Python is the production control layer.

---

# 2. Product Objective

Build a strategic intelligence monitoring system focused on the external environment relevant to DP World GCC.

The system should monitor and maintain intelligence across:

* Ports and terminals
* Parks, free zones, economic zones and industrial cities
* Logistics
* Marine services
* Ocean shipping
* Trade corridors
* Government policy and regulation
* Macroeconomic and trade indicators
* Freight markets
* Geopolitical developments with direct commercial relevance

The system must distinguish genuinely new developments from updates to known developments and reject recycled or duplicate coverage.

It must maintain persistent event history and generate separate Daily and Weekly Strategic Intelligence Digests.

---

# 3. Primary Architecture

Do not build the system as unrestricted AI agents independently browsing the internet.

Use a controlled pipeline.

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

Python owns execution and state.

Models perform tasks requiring language interpretation, classification, verification, reasoning and synthesis.

Deterministic tasks should remain in Python.

---

# 4. Key Design Rules

## 4.1 Provider Neutrality

Do not hard-code model providers throughout application logic.

Implement provider interfaces.

Model assignment must be configurable.

Example:

```yaml
candidate_extraction:
  provider: openai
  model: configurable

verification:
  provider: anthropic
  model: claude-sonnet-5

daily_writer:
  provider: anthropic
  model: claude-sonnet-5

weekly_writer:
  provider: anthropic
  model: claude-sonnet-5
```

It must be possible to benchmark or replace providers without rewriting the core workflow.

---

## 4.2 Search and Reasoning Are Separate

Collection should eventually support three methods:

### Direct source monitoring

Known government sources, company newsrooms, carrier advisories, RSS feeds, official announcement pages and similar sources.

### Search

External search API for broader coverage.

### Targeted deeper research

Used selectively for important events that are conflicting, unclear or insufficiently sourced.

Routine collection should not require an autonomous research agent where normal search and extraction are sufficient.

---

## 4.3 Structured Model Handoffs

Do not pass narrative text between system stages when a structured object can be used.

Use Pydantic data models.

Use provider structured-output capabilities where supported.

Model output entering the application must be validated before being persisted or used by another stage.

---

## 4.4 Event Memory

Markdown reports are outputs.

They are not the main memory mechanism.

Maintain a persistent Story/Event Ledger containing the known state and history of each tracked development.

---

## 4.5 Full Audit Trail

A published story should be traceable through:

```text
Source/Search
    ↓
Candidate Event
    ↓
Verification
    ↓
Story Ledger
    ↓
Digest
```

During development, rejected and duplicate candidates should also remain inspectable.

---

# 5. Intelligence Domains

Implement the following high-level domains.

1. Government & Regulation
2. Ports & Terminals
3. Economic Zones & Industrial Cities
4. Logistics
5. Marine Services
6. Ocean Carriers
7. Trade Corridors
8. Macroeconomics & Trade
9. Freight & Shipping Markets
10. Geopolitics & Security

Every candidate must also identify DP World business relevance:

* Ports
* Parks & Zones
* Logistics
* Marine Services
* Cross-business

---

# 6. Event Lifecycle

Every verified candidate must receive one of:

```text
NEW
UPDATE
DUPLICATE
STALE
MONITOR
REJECT
```

## NEW

No corresponding underlying event exists in the Story Ledger.

## UPDATE

A known event has experienced a material new milestone or change.

## DUPLICATE

New coverage exists but the underlying event has not materially changed.

## STALE

The article is newly published but describes an older event without a meaningful new development.

## MONITOR

Potentially relevant but currently insufficiently developed or verified for publication.

## REJECT

Irrelevant, insufficiently supported or below materiality requirements.

Publication date and underlying event date must always remain separate fields.

---

# 7. Initial Intelligence Requirements

The monitoring system should specifically cover:

## Regulation

* customs rules
* trade regulation
* shipping regulation
* sanctions
* foreign ownership
* economic-zone regulation
* industrial policy
* incentives
* FDI-related policy
* logistics regulation
* major business-related government announcements

## Competitors

Monitor regional competitors across:

* Ports
* Parks and economic zones
* Logistics
* Marine services

Track:

* investments
* acquisitions
* concessions
* capacity additions
* new facilities
* new services
* partnerships
* major customers
* corridor investments
* geographic expansion

## Maritime and Shipping

Monitor important regional and global carriers relevant to GCC trade.

Track:

* port-call changes
* service rotations
* new services
* suspended services
* alliances
* vessel-sharing arrangements
* surcharges
* war-risk charges
* insurance changes
* capacity deployment
* fleet orders
* vessel deliveries
* blank sailings
* congestion
* dangerous-goods restrictions

## Trade Corridors

Track infrastructure and commercial developments across corridors relevant to Dubai and Jebel Ali.

Include:

* maritime
* rail
* road
* multimodal
* cross-border logistics
* trade agreements
* corridor operating milestones

## Economic Zones

Monitor:

* free zones
* economic zones
* industrial cities
* logistics zones
* new sector clusters
* incentives
* regulation
* investment announcements
* anchor tenants
* expansions

## Macroeconomics

Track major releases including:

* GDP
* non-oil GDP
* PMI
* merchandise trade
* re-exports
* FDI
* industrial output
* other business-relevant official releases

## Freight Markets

Maintain structured history for selected freight-rate and shipping-market indicators.

---

# 8. Mandatory Sources

The source configuration should initially include at least:

* WAM
* The National
* Gulf News
* Government of Dubai Media Office

Also establish equivalent official government and business-information sources for priority GCC markets.

Mandatory coverage must be auditable.

Each run should create a source status such as:

```text
CHECKED
NO_NEW_CONTENT
SOURCE_FAILED
SOURCE_UNAVAILABLE
```

A failed check must never silently count as successful coverage.

---

# 9. Configuration

Do not bury changing intelligence requirements inside Python code.

Create configuration files such as:

```text
config/
├── competitors.yaml
├── carriers.yaml
├── corridors.yaml
├── sources.yaml
├── geographies.yaml
├── economic_indicators.yaml
├── freight_indices.yaml
├── event_types.yaml
├── materiality.yaml
└── models.yaml
```

Keep the initial content small and deliberate.

Configuration will be expanded after testing.

---

# 10. Recommended Repository Structure

Use a standard Python package structure.

```text
ClaudeDailyDigest/
│
├── src/
│   └── daily_digest/
│       ├── collection/
│       ├── extraction/
│       ├── verification/
│       ├── ledger/
│       ├── reporting/
│       ├── providers/
│       ├── market_data/
│       ├── orchestration/
│       └── models/
│
├── prompts/
│   ├── candidate_extractor.md
│   ├── shipping_specialist.md
│   ├── regulation_specialist.md
│   ├── competitor_specialist.md
│   ├── corridor_specialist.md
│   ├── macro_specialist.md
│   ├── geopolitical_specialist.md
│   ├── verifier.md
│   ├── collator.md
│   ├── daily_writer.md
│   └── weekly_writer.md
│
├── config/
│
├── state/
│   ├── story_ledger.jsonl
│   ├── market_data/
│   └── source_coverage/
│
├── runs/
│
├── digests/
│   ├── daily/
│   └── weekly/
│
├── evals/
│   ├── cases/
│   ├── fixtures/
│   └── results/
│
├── tests/
│
├── docs/
│   ├── architecture.md
│   ├── intelligence_taxonomy.md
│   ├── source_policy.md
│   ├── event_lifecycle.md
│   └── decisions/
│
├── .github/
│   └── workflows/
│
├── CLAUDE.md
├── pyproject.toml
├── .env.example
├── .gitignore
└── README.md
```

Adjust only where there is a clear technical reason.

---

# 11. Core Data Objects

Use Pydantic.

At minimum define:

## Source

* URL
* title
* publisher
* publication date
* source tier
* source type
* retrieval timestamp

## CandidateEvent

* candidate ID
* headline
* summary
* publication date
* possible event date
* entities
* countries
* business lines
* intelligence domain
* event type
* corridors
* sources
* reason for candidate
* collection method

## VerifiedEvent

Candidate information plus:

* verification decision
* canonical event ID
* confirmed event date
* confidence
* material change flag
* previous state
* new state
* verification notes
* verified sources
* DP World GCC relevance

## StoryEvent

* event ID
* canonical title
* event date
* first seen
* last material update
* current status
* entities
* geography
* business lines
* domains
* event type
* corridors
* current summary
* DP World relevance
* milestones
* source history
* digest history

Also define:

* StoryMilestone
* ResearchRun
* SourceCoverage
* MarketObservation
* DigestRecord
* ProviderUsage

---

# 12. Build Milestones

## Milestone 0 - Repository Bootstrap

### Objective

Create a sound engineering foundation.

### Build

Create:

* Python project
* pyproject.toml
* package structure
* test framework
* linting/formatting configuration
* environment configuration
* logging
* README
* CLAUDE.md
* architecture documentation
* decision log

Use:

* Python 3.12
* Pydantic
* pytest

Do not implement external APIs yet.

### Acceptance criteria

* package installs locally
* tests run
* lint/check commands work
* configuration can be loaded
* `.env` is ignored
* repository structure is documented

Commit before Milestone 1.

---

## Milestone 1 - Data Contracts and Story Ledger

### Objective

Build system memory before adding AI.

### Implement

All major Pydantic models.

Story Ledger using JSONL.

Support:

* create story
* retrieve story
* search story
* add milestone
* update current state
* register digest appearance
* preserve source history

Create tests covering invalid and valid state transitions.

### Acceptance criteria

A synthetic story can move through:

```text
NEW
↓
milestone
↓
UPDATE
↓
another milestone
```

without any external API.

Commit before Milestone 2.

---

## Milestone 2 - Search and Collection

### Objective

Prove external retrieval independently of LLM processing.

Start with Shipping & Maritime only.

### Implement

Generic SearchProvider interface.

Initial Brave Search adapter.

Query templates loaded from configuration.

Mandatory-source search.

Source-coverage logging.

Raw retrieval snapshots for debugging.

Retries and rate limiting.

Usage tracking.

### Acceptance criteria

For a test date/search:

* search works
* sources are persisted
* publication dates are retained where available
* mandatory-source checks are visible
* failures are explicit
* request volume is recorded

No model calls yet.

Commit.

---

## Milestone 3 - Candidate Extraction

### Objective

Convert retrieval output into validated CandidateEvent records.

Start with Shipping & Maritime only.

### Implement

Generic ModelProvider interface.

First low-cost production model adapter.

Structured model responses.

Candidate extraction prompt.

Shipping specialist prompt.

Validation and retry behaviour for invalid output.

### Evaluate

Create at least 20 labelled examples containing:

* relevant stories
* irrelevant stories
* duplicate coverage
* old events
* routine PR
* material shipping developments

Measure:

* relevant candidate recall
* false-positive rate
* schema failure rate
* cost
* execution time

### Acceptance criteria

Do not expand to other domains until Shipping & Maritime performs acceptably.

Commit.

---

## Milestone 4 - Verification and Deduplication

### Objective

Implement the core intelligence decision process.

### Implement

Python candidate matching against the Story Ledger.

Retrieve only likely matching prior stories.

Verifier prompt.

Verifier structured response.

Support decisions:

* NEW
* UPDATE
* DUPLICATE
* STALE
* MONITOR
* REJECT

Verify:

* event date
* previous event state
* material change
* source quality
* conflicting reporting
* relevance

### Acceptance criteria

Create historical cases specifically designed to test:

* newly published old events
* new milestones to existing events
* repeated press coverage
* multiple publishers reporting the same event
* minor versus material changes

The verifier must pass the agreed evaluation threshold before reporting is added.

Commit.

---

## Milestone 5 - Add Remaining Domains

Add domains one at a time.

Suggested sequence:

1. Government & Regulation
2. Competitors & Infrastructure
3. Trade Corridors
4. Economic Zones & Industrial Cities
5. Macroeconomics & Trade
6. Logistics & Marine Services
7. Geopolitics & Security

Reuse the same technical framework.

Each new domain gets:

* configuration
* specialist prompt
* test/eval examples
* acceptance test

Do not create separate application frameworks per domain.

Commit each meaningful addition.

---

## Milestone 6 - Daily Digest

### Objective

Generate the first human-facing product.

The writer receives verified events only.

It must not conduct new web research.

Structure:

```text
EXECUTIVE SUMMARY

NEW DEVELOPMENTS

UPDATES TO TRACKED DEVELOPMENTS

MARKET PULSE

WATCHLIST
```

Each reportable story contains:

* headline
* NEW / UPDATE
* event date
* geography
* business relevance
* what happened
* what changed
* relevance to DP World GCC
* sources

### Acceptance criteria

A stored set of VerifiedEvents consistently generates a useful executive report.

Commit.

---

## Milestone 7 - Weekly Digest

### Objective

Build weekly synthesis as a separate intelligence product.

Query the Story Ledger for:

* stories first seen during the week
* stories materially changed during the week
* major unresolved monitor items

Run one weekly gap search.

Any new candidate still passes through normal verification.

Structure:

```text
EXECUTIVE SUMMARY

NEW DEVELOPMENTS

UPDATES TO EXISTING DEVELOPMENTS

COMPETITIVE LANDSCAPE

SHIPPING & TRADE CORRIDORS

MARKET PULSE

THEMES TO WATCH
```

The weekly report should identify supported cross-story patterns instead of concatenating daily reports.

Commit.

---

## Milestone 8 - Structured Market Data

Move recurring numeric indicators out of general research.

Store observations for:

* freight-rate indices
* GDP
* PMI
* trade
* FDI
* selected shipping-market indicators

Store:

* observation date
* current value
* previous value
* relevant movement
* source
* retrieval date

Models interpret stored observations rather than repeatedly searching historical numbers.

Commit.

---

## Milestone 9 - Full Evaluation Run

Before automation, create a broader evaluation suite.

Measure:

* important-event recall
* false positives
* duplicate rejection
* event-date accuracy
* NEW versus UPDATE accuracy
* mandatory-source coverage
* citation/source quality
* DP World relevance
* cost
* latency
* failure frequency

Run several manual daily cycles.

Fix major gaps before scheduling production.

---

## Milestone 10 - GitHub Actions Shadow Run

Automate the Daily Digest.

Do not initially send the result externally.

Run for at least 7-14 days.

Store every run.

Review:

* accepted stories
* rejected stories
* missed stories
* duplicates
* usage
* cost
* failed sources
* failed providers

At least one Weekly Digest should also complete successfully.

---

## Milestone 11 - Production

Only after shadow testing:

* enable normal daily delivery
* enable weekly delivery
* create manual workflow
* create failure notifications
* create API usage limits
* retain run histories

Do not publish a normal digest when a critical verification stage failed.

---

## Milestone 12 - Scale Only From Evidence

Possible future additions:

* direct RSS/newsroom polling
* Exa monitoring
* semantic event matching
* targeted autonomous research for difficult events
* SQL/PostgreSQL storage
* intelligence search/query interface
* competitor timelines
* corridor dashboards
* quarterly intelligence synthesis

Only add these where evaluation or operating evidence indicates a real benefit.

---

# 13. Claude Code Development Rules

Claude Code must work milestone by milestone.

For substantial tasks:

1. Read `CLAUDE.md`.
2. Read relevant documentation.
3. Inspect existing code.
4. Enter plan mode first.
5. State which files will change.
6. Implement only the requested milestone.
7. Add or update tests.
8. Run tests.
9. Run static checks.
10. Inspect the diff.
11. Update documentation.
12. Summarise completed work, unresolved issues and the next milestone.

Do not silently proceed into the next milestone.

Do not create unnecessary abstractions for possible future requirements.

Do not replace deterministic code with model calls where normal Python logic is sufficient.

Do not store secrets in the repository.

For current Claude API behaviour, use current Anthropic documentation rather than remembered syntax.

---

# 14. Model Use During Development

Use Claude Opus 5 for:

* initial architecture
* major design decisions
* data model design
* verifier architecture
* orchestration
* complex debugging
* major refactors
* milestone reviews
* final code review

Use Claude Sonnet 5 for:

* well-defined implementation work
* writing tests
* provider adapters
* configuration
* documentation
* small bug fixes
* repetitive scoped changes

If only one Claude Code model is being used, use Claude Opus 5 until the system reaches stable shadow testing.

---

# 15. Production Cost Controls

Every provider call must record:

* provider
* model
* workflow stage
* input tokens
* output tokens
* search requests
* retry count
* estimated cost
* duration

Configuration should set maximums for:

* search requests per domain
* model calls per stage
* candidate count
* verifier calls
* retries
* run spend

Initial production must not support uncontrolled recursive agent creation.

---

# 16. Security

Credentials must only exist in environment variables or GitHub Secrets.

`.env.example` should contain names only.

Expected variables may eventually include:

```text
BRAVE_SEARCH_API_KEY=
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
```

Never commit actual values.

---

# 17. Definition of Done

V2 is ready for normal use when it can:

* collect relevant information consistently
* prove mandatory-source coverage
* distinguish article date from event date
* reject recycled stories
* recognise genuine updates
* maintain event history
* support configurable watchlists
* produce concise Daily Digests
* produce useful Weekly synthesis
* record its operating cost
* recover cleanly from external API errors
* change model/search providers through configuration
* demonstrate acceptable results through historical and live evaluations
