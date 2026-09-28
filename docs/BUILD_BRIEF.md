# ClaudeDailyDigest V2

> **V1 scope and roadmap (ADR-0023, 25 September 2026).** V1 scope froze after
> Milestone 5.7, the Macroeconomic & Trade Release Tracker. V1 has seven intelligence
> domains: Shipping & Maritime, Government & Regulation, Competitors & Infrastructure,
> Trade Corridors, Economic Zones & Industrial Cities, Logistics, and Macroeconomic &
> Trade Releases. The roadmap after M5.7 is **M6 Daily Executive Digest → M7 Weekly
> Executive Digest → M8 Objective End-to-End System Validation → M9A Shadow Operation Readiness →
> M9B 7-14 Day Scheduled Shadow Operation + Human Product Review → M10 V1 Production** (section 12). Structured market data, Geopolitics & Security,
> Marine Services and the other deferred items are in the **V2 / Later Backlog**
> (section 18). They are recorded there and are not V1 work.
>
> This brief is titled "ClaudeDailyDigest V2" because it is the second generation of the
> product. Inside this repository, "V1" means the first release of this build, and "V2"
> means the later-enhancement backlog.
>
> Where a section below still describes the original plan, the note in that section says
> what changed. The original text is kept so the history of the decision stays readable.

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

### V1 product definition (ADR-0023)

A strategic intelligence system for DP World GCC that detects, verifies and tracks
material developments across Shipping & Maritime, Government & Regulation, Competitors &
Infrastructure, Trade Corridors, Economic Zones & Industrial Cities, Logistics, and key
Macroeconomic & Trade releases. It then produces Daily and Weekly executive
intelligence.

The list above is the long-term scope. For V1:
- ports and terminals are Competitors & Infrastructure;
- macroeconomic and trade indicators are tracked as **release announcements**, not
  structured data (ADR-0024);
- marine services, freight markets as structured data, and dedicated geopolitical
  monitoring are deferred to the V2 / Later Backlog (section 18).

Geopolitical developments reach V1 through the domain that owns their commercial
consequence: route disruption to Shipping or Trade Corridors, sanctions to Government &
Regulation.

V1 is not production-ready until Milestone 10 (V1 Production) is complete.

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

**V1 (ADR-0023):**
- V1 monitors seven domains. Ports & Terminals is Competitors & Infrastructure.
- Ocean Carriers and Freight & Shipping Markets are Shipping & Maritime's two
  intelligence domains.
- Macroeconomics & Trade is the Macroeconomic & Trade Release Tracker (ADR-0024).
- Marine Services (ADR-0021) and Geopolitics & Security are deferred to the V2 / Later
  Backlog.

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

**As amended (ADR-0026).** MONITOR is a credible developing signal whose outcome is not yet
sufficiently established. It describes evidentiary state, not whether to publish: a
credible, strategically material developing signal may be report-eligible. Such a signal is
shown in the Daily Digest's Watchlist as developing intelligence, and is tracked so its
confirmation or collapse attaches to the same story. Weak rumour and speculation remain
REJECT.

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

**V1 (Milestone 5.7, ADR-0024):** tracked as release announcements of a curated indicator
registry (`config/economic_indicators.yaml`). One story is one indicator (which fixes the
geography) for one reference period. Forecasts, estimates, official figures and revisions
attach to it as milestones. Previous comparable values are kept only where a release
states them. No time series is ingested.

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

**Deferred to the V2 / Later Backlog (ADR-0023).** V1 covers shipping-market developments
only as Shipping & Maritime extracts them.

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

**As built:**
- `economic_indicators.yaml` exists from Milestone 5.7 as the release tracker's indicator
  and issuer registry. It holds metadata, not values.
- `freight_indices.yaml` belongs to structured market data and is deferred (section 18).
- `geographies.yaml` has not been needed. Each monitoring domain's profile carries its
  own short geography list.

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

**V1 note (ADR-0023):** `market_data/`, `state/market_data/`, `freight_indices.yaml` and
a geopolitical prompt belong to deferred scope. They are not created in V1.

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

**As delivered, and V1 domain freeze (ADR-0023).** Milestone 5 added, one at a time:
Government & Regulation (M5, M5.1), Competitors & Infrastructure scoped to ports and
terminals (M5.3), Trade Corridors (M5.4; closure deferred on one gate), Economic Zones &
Industrial Cities (M5.5), Logistics without Marine Services (M5.6, ADR-0021) and the
Macroeconomic & Trade Release Tracker (M5.7, ADR-0024). Cross-domain milestones M5.2
(Exa shadow provider), M5.4.1 (within-run duplicate protection) and M5.6.1 (name alias
normalization) ran alongside. **Domain expansion stops here for V1.** Geopolitics &
Security and Marine Services are in the V2 / Later Backlog (section 18).

---

## Milestone 6 - Daily Executive Digest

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

In V1, **Market Pulse** draws on tracked Macroeconomic & Trade releases (ADR-0024) and
shipping-market developments. There is no structured market data in V1. A release story's
history already gives expectation, outturn, revision and any stated previous value
(`daily_digest.ledger.releases`).

**As built (Milestone 6, ADR-0025).** The Daily Digest is a reporting pipeline downstream
of the intelligence pipeline:

```text
Intelligence pipeline = discovery -> verification -> state
Reporting pipeline    = verified state/change -> editorial synthesis -> report
```

The reporting layer cannot bypass verification.
- **The input packet.** Python assembles it from one explicit reporting window's verdicts
  and a read-only ledger snapshot. Only developments that are not REJECT, STALE or
  DUPLICATE and are `report_eligible` reach the writer. Each packet entry is one story,
  with bounded history and `ledger.releases` context.
- **Sections.** Python routes each entry: Executive Summary, New Developments, Updates to
  Tracked Developments, **Macro & Trade Pulse** (the Market Pulse above, holding
  Macroeconomic & Trade releases; shipping-market items stay in their own sections), and
  Watchlist.
- **The writer.** `gpt-6-sol` selects and words through Structured Outputs, with every
  reference bound to the packet.
- **Validation and rendering.** Python validates the draft, including that every number
  and date appears in the supplied facts, and fails rather than coercing. Python then
  renders the Markdown with per-item provenance. A quiet day is fixed low-news text with
  no model call.

Evaluation: `docs/evaluations/milestone_6_daily_digest.md`. The **Watchlist** carries
credible, material developing signals: MONITOR developments that verification judged
report-eligible (ADR-0026). They are written as unconfirmed and capped at 3.

### Acceptance criteria

A stored set of VerifiedEvents consistently generates a useful executive report.

Commit.

---

## Milestone 7 - Weekly Executive Digest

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

**As built (Milestone 7, ADR-0027).** The Weekly Digest reuses the Daily Digest's
architecture, one level up:

```text
Daily Digest  = what materially changed today
Weekly Digest = how the most important stories evolved across the week
```

**Weekly reporting consumes verified developments and Story Ledger history directly, not
Daily Digest prose or Daily Digest selection.** A report-eligible development the Daily
Digest omitted for space stays available to the week. Two things changed from the
original plan above:
- **No weekly gap search.** A search inside a reporting step would put unverified content
  into a report (ADR-0025). New discovery stays in the daily intelligence runs.
- **Sections.** The sections are:
  - Executive Summary;
  - New Developments;
  - Story Progression (the updates above);
  - Macro & Trade Weekly Pulse (the market pulse);
  - Watch Ahead (the themes to watch, as credible unresolved developing signals).

  Competitive, shipping and corridor stories sit in the section their weekly state gives
  them. There are no domain sections or quotas.

How it works:
- Python builds one bundle per story. Each bundle holds its bounded history, its verified
  milestones this week (non-reportable ones as context only), and its state at the end of
  the week from the latest verified milestone, never `StoryStatus`.
- Python routes each bundle. A still-open, report-eligible developing signal may be
  carried forward from an earlier week, marked, into Watch Ahead.
- `gpt-6-sol` selects and words through Structured Outputs.
- Python validates, with the Daily Digest's grounding and one repair, and renders. An
  empty week needs no model.

Cross-story statements in the Executive Summary must cite the body stories they rest on.
Evaluation: `docs/evaluations/milestone_7_weekly_digest.md`.

Commit.

---

## Milestone 8 - Objective End-to-End System Validation

*Originally Milestone 9, "Full Evaluation Run" (renumbered by ADR-0023). Retitled from
"End-to-End Digest Evaluation" by ADR-0028.*

Evaluate the whole path end to end, from search to the Daily and Weekly Digests, across
all seven V1 domains.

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

**As built (Milestone 8, ADR-0028).** M8 answers one question: does the complete V1
system behave correctly according to its architecture and contracts across consecutive
runs? **It validates machine and system correctness. Subjective editorial and executive
usefulness evaluation (important-event recall as a reader judges it, DP World relevance,
length, prominence, tone) is intentionally deferred to M9, using real shadow outputs.**
- **One frozen multi-day scenario** (`evals/cases/e2e_week_v1.json`) runs the real
  pipeline on one scratch Story Ledger: a pre-week day, seven reporting days and a day
  after the week, all seven domains, a Daily Digest each day and Weekly Digests at the
  end. Only search results, evidence and model answers are frozen.
- **An objective gate matrix** (`daily_digest.e2e.gates`), fixed before any live model
  run, covers the pipeline, state, Daily reporting, Weekly reporting and operational
  behaviour. It includes duplicate rejection, NEW versus UPDATE continuity, event dates,
  provenance and cost measurement from the list above. Cost and latency are recorded,
  not gated.
- **The same scenario ran with live models**, and a bounded live smoke ran against real
  search. Search variability never entered the baseline.

Results: `docs/evaluations/milestone_8_end_to_end_validation.md`.

---

## Milestone 9 - Scheduled Shadow Operation + Human Product Review

*Originally Milestone 10, "GitHub Actions Shadow Run" (renumbered by ADR-0023).*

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

**Human product review (ADR-0028).** M9 is where the subjective questions M8 set aside
are answered, on real shadow output: too long, missed important item, irrelevant item,
wrong prominence, useful early warning, weak explanation. M8 records what each shadow run
must retain for that review (the M8 evaluation, "M9 carry-forward").

**Split into M9A and M9B (M9A, ADR-0029).**

**M9A - Shadow Operation Readiness** (operational hardening, not a domain or digest
milestone): make the whole V1 system safe to run automatically for 7-14 days without
publishing anything.
- One command, `python -m daily_digest.shadow`, runs all seven domains into an
  isolated, persistent shadow Story Ledger on the `shadow-state` branch, writes the Daily
  Digest and a durable run record, and builds the Weekly Digest from the retained daily
  runs.
- Deterministic run ids and completion records make a completed window a no-op; a
  CREATE-collision refusal blocks the day and pauses later runs until a person resolves
  it (`docs/operations/shadow_runbook.md`).
- Exhausted OpenAI credit (`insufficient_quota`) is non-retryable and fails the run fast.
  This was the operational backlog item recorded in M6, M7 and M8.
- Extraction admits credible developing signals (a focused early-signal check).
- A manual workflow exists. No schedule is enabled.

Results: `docs/evaluations/milestone_9a_shadow_readiness.md`.

**M9B - 7-14 Day Scheduled Shadow Operation + Human Product Review**: enable the
schedule, run for at least 7-14 days, and review the output as above.

---

## Milestone 10 - V1 Production

*Originally Milestone 11, "Production" (renumbered by ADR-0023).*

Only after shadow testing:

* enable normal daily delivery
* enable weekly delivery
* create manual workflow
* create failure notifications
* create API usage limits
* retain run histories

Do not publish a normal digest when a critical verification stage failed.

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

(In this repository's terms, that is the V1 release at Milestone 10, ADR-0023.)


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

---

# 18. V2 / Later Backlog

Deferred from V1 by ADR-0023 (25 September 2026). These ideas are kept on record here
so they are not lost, and so that they do not creep back into V1. None of them is to be
started before V1 Production (Milestone 10) unless a later ADR says so, and each should
come back only when evaluation or operating evidence shows a real benefit.

* **Structured economic time series** - recurring indicator ingestion, economic-data
  APIs (FRED, IMF, World Bank, central banks), CSV series, historical backfills,
  charting. V1 tracks release announcements instead (ADR-0024), and this can augment
  them later without changing the release-story concept.
* **Freight indices and market-data feeds** - freight-rate indices and shipping-market
  indicators as stored observations.
* **Dedicated Geopolitics & Security monitoring** - a domain of its own. In V1,
  geopolitical developments reach the digests through the domain that owns their
  commercial consequence.
* **Marine Services**, if reconsidered - towage, pilotage, ship agency, bunkering,
  vessel repair, offshore support, dredging and harbour craft (ADR-0021).
* **Direct official-source monitoring and RSS** - polling newsrooms and statistics
  release calendars directly, rather than through a search provider.
* **Provider blending and routing** - deeper Brave and Exa combination. Exa stays
  shadow-only in V1 (ADR-0016).
* **Broader domain expansion** beyond the seven V1 domains.
* **Richer historical analytics** - competitor timelines, corridor dashboards,
  quarterly synthesis.
* **Semantic or embedding-based matching**, if later justified. V1 identity is
  deterministic.
* **A persistent database** (SQL/PostgreSQL) if scale requires it. V1 keeps the JSONL
  Story Ledger (ADR-0005).
* **Dashboards and query interfaces.**

The original milestone text for the two deferred milestones is kept below.

### Originally Milestone 8 - Structured Market Data (deferred)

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

### Originally Milestone 12 - Scale Only From Evidence (deferred)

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
