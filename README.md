# DailyDigest

Strategic intelligence monitoring for **DP World GCC**.

**V1** is a strategic intelligence system for DP World GCC. It detects, verifies and
tracks material developments across seven domains:
- Shipping & Maritime;
- Government & Regulation;
- Competitors & Infrastructure;
- Trade Corridors;
- Economic Zones & Industrial Cities;
- Logistics;
- key Macroeconomic & Trade releases.

It then produces **Daily** and **Weekly** executive intelligence. It distinguishes
genuinely new developments from updates to known ones, rejects recycled coverage and
maintains persistent event history.

V1 scope is frozen (ADR-0023). Structured market data, dedicated geopolitical
monitoring, Marine Services and further domains are in the
[V2 / Later Backlog](docs/BUILD_BRIEF.md#18-v2--later-backlog). The digests are the
next milestones, and V1 is not in production until Milestone 10.

The authoritative specification is [`docs/BUILD_BRIEF.md`](docs/BUILD_BRIEF.md).
Architecture and the phased plan are in [`docs/architecture.md`](docs/architecture.md).

## Status

| | |
|---|---|
| **Current milestone** | **M9A - Shadow Operation Readiness (ADR-0029).** Operational hardening for the scheduled shadow period: one command (`python -m daily_digest.shadow`) runs all seven domains into an isolated, persistent shadow Story Ledger on the `shadow-state` branch, writes the Daily Digest and a durable run record, and builds the Weekly Digest from the retained daily runs. Deterministic run ids make a completed window a no-op; a CREATE-collision refusal blocks the day and pauses later runs until a person resolves it ([runbook](docs/operations/shadow_runbook.md)); exhausted OpenAI credit fails fast. Extraction now admits credible developing signals (early-signal check). The workflow runs by hand and, since M9B, on a schedule (daily 05:00, weekly Sunday 07:30 Asia/Dubai); nothing is delivered. M8 (objective validation), M7 and M6 are complete. V1 domain scope is frozen (ADR-0023). |
| **Next milestone** | **M9B - 7-14 Day Scheduled Shadow Operation + Human Product Review**, then M10 V1 Production. No further domain is added to V1. |
| **Quality baselines** | [`milestone_4_baseline.md`](docs/evaluations/milestone_4_baseline.md) (Shipping verification), [`milestone_5_government_regulation_extraction.md`](docs/evaluations/milestone_5_government_regulation_extraction.md), [`milestone_5_government_regulation_verification.md`](docs/evaluations/milestone_5_government_regulation_verification.md), [`milestone_5_1_freshness_fix_regression.md`](docs/evaluations/milestone_5_1_freshness_fix_regression.md), [`milestone_5_2_brave_vs_exa_shadow.md`](docs/evaluations/milestone_5_2_brave_vs_exa_shadow.md), [`milestone_5_3_competitors_infrastructure_extraction.md`](docs/evaluations/milestone_5_3_competitors_infrastructure_extraction.md), [`milestone_5_3_competitors_infrastructure_verification.md`](docs/evaluations/milestone_5_3_competitors_infrastructure_verification.md), [`milestone_5_3_competitors_infrastructure_retrieval.md`](docs/evaluations/milestone_5_3_competitors_infrastructure_retrieval.md), [`milestone_5_4_trade_corridors_extraction.md`](docs/evaluations/milestone_5_4_trade_corridors_extraction.md), [`milestone_5_4_trade_corridors_verification.md`](docs/evaluations/milestone_5_4_trade_corridors_verification.md), [`milestone_5_4_trade_corridors_retrieval.md`](docs/evaluations/milestone_5_4_trade_corridors_retrieval.md), [`milestone_5_4_1_within_run_dedup.md`](docs/evaluations/milestone_5_4_1_within_run_dedup.md), [`milestone_5_5_economic_zones_extraction.md`](docs/evaluations/milestone_5_5_economic_zones_extraction.md), [`milestone_5_5_economic_zones_verification.md`](docs/evaluations/milestone_5_5_economic_zones_verification.md), [`milestone_5_5_economic_zones_retrieval.md`](docs/evaluations/milestone_5_5_economic_zones_retrieval.md), [`milestone_5_6_logistics_extraction.md`](docs/evaluations/milestone_5_6_logistics_extraction.md), [`milestone_5_6_logistics_verification.md`](docs/evaluations/milestone_5_6_logistics_verification.md), [`milestone_5_6_logistics_retrieval.md`](docs/evaluations/milestone_5_6_logistics_retrieval.md), [`milestone_5_6_1_name_alias_normalization.md`](docs/evaluations/milestone_5_6_1_name_alias_normalization.md), [`milestone_5_7_macro_trade_extraction.md`](docs/evaluations/milestone_5_7_macro_trade_extraction.md), [`milestone_5_7_macro_trade_verification.md`](docs/evaluations/milestone_5_7_macro_trade_verification.md), [`milestone_5_7_macro_trade_retrieval.md`](docs/evaluations/milestone_5_7_macro_trade_retrieval.md), [`milestone_6_daily_digest.md`](docs/evaluations/milestone_6_daily_digest.md), [`milestone_6_monitor_semantics.md`](docs/evaluations/milestone_6_monitor_semantics.md), [`milestone_7_weekly_digest.md`](docs/evaluations/milestone_7_weekly_digest.md), [`milestone_8_end_to_end_validation.md`](docs/evaluations/milestone_8_end_to_end_validation.md), [`milestone_9a_shadow_readiness.md`](docs/evaluations/milestone_9a_shadow_readiness.md) |

The data contracts, the Story Ledger, retrieval, candidate extraction and verification all
exist for the seven V1 domains, and so do the **Daily Executive Digest** (Milestone 6) and
the **Weekly Executive Digest** (Milestone 7), and the **shadow orchestration** that M9B
will schedule (Milestone 9A). Nothing runs on a schedule yet, and nothing is ever delivered
before M10. The test suite makes **no external API calls**; collection, extraction and
verification reach the network only when run deliberately.

## Quickstart

Requires Python 3.12.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### Checks

All four must pass before any commit:

```bash
ruff check .            # lint
ruff format --check .   # formatting
mypy                    # static types (strict)
pytest                  # tests + coverage
```

The PostgreSQL tests (`pytest -m postgres`) are deselected by default and need an explicit
test database; see [`docs/operations/database.md`](docs/operations/database.md).

### Configuration

```bash
cp .env.example .env    # then fill in locally; .env is gitignored
```

Two layers, with **no overlapping keys**:

- **`config/*.yaml`** - application behaviour. Version-controlled, never secret.
- **Environment / `.env`** - credentials and deployment context.

```python
from daily_digest.config import Settings, load_app_config, load_models_config
from daily_digest.logging_setup import configure_logging

settings = Settings()
app_config = load_app_config(settings.config_dir)
configure_logging(app_config.logging.level, app_config.logging.format)
```

## The Story Ledger

`state/story_ledger.jsonl` is the system's memory and is **version-controlled**, so a
fresh clone starts with the known state of every tracked development rather than an
empty slate (see [ADR-0005](docs/decisions/0005-canonical-story-ledger-persistence.md)).
Everything else under `state/` is transient and gitignored.

Never edit it by hand. All changes go through explicit ledger operations, which maintain
history and write the file atomically:

```python
from daily_digest.config import load_event_types_config
from daily_digest.ledger import StoryLedger, default_ledger_path

ledger = StoryLedger(
    default_ledger_path("state"),
    event_types=load_event_types_config("config"),
)

ledger.create_story(story)  # canonical id must be unique
ledger.append_milestone(story.event_id, milestone)  # history is append-only
ledger.update_state(story.event_id, summary="Revised.")  # status unchanged unless asked
ledger.add_sources(story.event_id, sources)  # deduplicated on URL

# The query verification uses to find a candidate's story:
ledger.search(
    entity="Example Carrier",
    event_type="SERVICE_LAUNCH",
    event_date_from=date(2026, 1, 1),
    event_date_to=date(2026, 1, 31),
)
```

Tests must never write to the canonical ledger; use `tmp_path`.

## Collection

Retrieval of Shipping & Maritime source material, with no model involved. Nineteen
deterministic queries built from `carriers.yaml`, `corridors.yaml` and `sources.yaml`,
covering carriers, service and port-call changes, alliances, surcharges, insurance and
war risk, fleet and capacity, Jebel Ali / Gulf, trade corridors, and a `site:` sweep of
every mandatory source.

**Collection output is transient.** Search results are never written to the Story
Ledger, and no `StoryEvent` is created - the ledger holds only developments later judged
worth tracking (see
[ADR-0008](docs/decisions/0008-collection-output-is-transient.md)). Each run writes
normalised results, queries, coverage and telemetry to the gitignored `runs/<run_id>/`.

To run a small live collection:

```bash
export BRAVE_SEARCH_API_KEY=...          # never stored in the repository
python -m daily_digest.collection.poc    # three queries, to limit API spend
```

The automated suite makes **no external API calls**: an autouse fixture blocks real HTTP
transports, and the single live test is marked `integration` and deselected by default.
Run it deliberately with `BRAVE_SEARCH_API_KEY=... pytest -m integration`.

## Candidate extraction

Converts a `SearchResult` into a validated `CandidateEvent` using a configured model
(`config/models.yaml`'s `candidate_extraction` stage - currently `gpt-6-luna` via
OpenAI's Responses API, called directly over `httpx` rather than the official SDK; see
[ADR-0010](docs/decisions/0010-openai-provider-hand-rolled-httpx.md)). Answers exactly
one question - is this a concrete, relevant Shipping & Maritime development, and what is
it - never NEW/UPDATE, duplicate status, materiality or Story Ledger fit (see
[ADR-0011](docs/decisions/0011-extraction-boundary-and-schema-corrections.md)).
Extraction never imports the ledger, enforced the same way collection's isolation is.
Each configured event type in `config/event_types.yaml` may carry a short `description`
distinguishing it from adjacent types (e.g. a carrier's own `SERVICE_SUSPENSION` versus a
corridor-wide `ROUTE_DISRUPTION`); the taxonomy is the only place these live -
`extraction/context.py` reads them at call time rather than duplicating them in the
prompt.

To run extraction for real:

```bash
export OPENAI_API_KEY=...                          # never stored in the repository
python -m daily_digest.extraction.evaluate         # score against the labelled fixture
export BRAVE_SEARCH_API_KEY=...
python -m daily_digest.extraction.smoke            # a few real Brave results through real extraction
```

`evals/cases/shipping_extraction_v1.jsonl` is a 26-case labelled fixture covering carrier
service changes, alliances, surcharges, insurance/war-risk, fleet and capacity,
congestion/disruption, and deliberately negative cases (routine PR, general commentary,
old events, irrelevant content, an ambiguous snippet). `evals/results/` (gitignored) holds
scored run output.

`evals/cases/shipping_extraction_regression_v1.jsonl` is a separate 5-case fixture added
in Milestone 3.1, targeting the specific boundary cases a live baseline run surfaced
(carrier-specific vs. corridor-wide disruption, alliance vs. rotation change, retrospective
mentions, geography precision). Run it independently
(`--fixture evals/cases/shipping_extraction_regression_v1.jsonl`); it is reported as raw
counts, not against the percentage gates, and is kept separate from the 26-case baseline
so both stay comparable over time.

## Verification

Decides what a candidate *means* relative to what is already tracked: the underlying
event, its best-supported date, whether it matches an existing story, its
`VerificationDecision`, whether it is **report-eligible**, and whether it is **worth
tracking**. Those last two are separate judgements - a one-off operating event can be
worth reporting and not worth tracking, and a credible unconfirmed proposal the reverse.

Python owns everything except the judgement. It shortlists at most five plausible prior
stories from the ledger on structured overlap alone (no embeddings, no model), runs one to
three targeted Brave queries for corroboration, and assembles the evidence packet that is
the verifier's entire world. `gpt-6-sol` at high reasoning effort judges it; the same
`OpenAIProvider` serves both model stages, differing only in configured model and effort.

**The verifier never writes the ledger.** A `LedgerMutationPlan` (`NONE` / `CREATE` /
`UPDATE`) is derived deterministically from the validated verdict, so a model cannot cause
a write it did not earn, and a plan can be inspected and tested with no ledger present at
all (see [ADR-0013](docs/decisions/0013-verification-separated-from-mutation.md)).
`should_track` - not the decision alone - gates creation: the ledger holds developments
worth following over time, not every candidate and not every article.

A verdict that contradicts itself (a DUPLICATE that is somehow report-eligible, an UPDATE
with nothing changed) gets one bounded repair attempt and is then recorded as a failure.
It is never quietly rewritten into something valid.

```bash
export OPENAI_API_KEY=...
python -m daily_digest.verification.evaluate       # 28 frozen cases, no search runs
export BRAVE_SEARCH_API_KEY=...
python -m daily_digest.verification.smoke          # Brave -> Luna -> shortlist -> Brave -> Sol
export EXA_API_KEY=...                             # shadow evaluation only
python -m daily_digest.verification.shadow         # Brave vs Exa, same Luna + bounded Sol
```

Neither touches canonical state: `evaluate` plans and never applies, and `smoke` applies
only to a scratch ledger named with `--apply-to`, refusing the canonical state directory.

## Daily Executive Digest

Two pipelines, one trust boundary (ADR-0025):

```text
Intelligence pipeline = discovery -> verification -> state
Reporting pipeline    = verified state/change -> editorial synthesis -> report
```

The reporting layer (`daily_digest.reporting`) turns one reporting window's verified
developments into a short executive report. **It cannot bypass verification.** It never
searches, never re-verifies and never writes the Story Ledger, and a test enforces this
against the import graph.

1. **Python assembles the input packet.** It filters the window's verdicts: a development
   reaches the writer only if it is inside the window, is not REJECT, STALE or DUPLICATE,
   and is `report_eligible` (`should_track` alone never qualifies). Python then groups
   one story's developments into one entry and routes it to its section:
   - macro releases to Macro & Trade Pulse;
   - otherwise NEW to New Developments, UPDATE to Updates and MONITOR to the Watchlist.

   Each entry carries bounded story history, release context from `ledger.releases`, and
   approved sources by reference, never URL.

   The Watchlist carries **credible developing signals**: MONITOR developments that
   verification judged report-eligible (ADR-0026: MONITOR is an evidentiary state, not
   "never report"). They are written as unconfirmed and capped at 3. When such a story is
   confirmed or collapses, it moves to Updates as the same story.
2. **`gpt-6-sol` selects and words**, through Structured Outputs. Every reference is bound
   to the packet, and every entry is either included or omitted with a reason.
3. **Python validates and renders.** A draft is refused, with one repair, for any of these:
   - an unknown or cross-entry reference;
   - a duplicate or orphaned item;
   - a broken cap;
   - **any number or date not in the facts it was given**.

   Python then composes the digest with per-item provenance, renders deterministic figure
   lines for releases, and writes Markdown. A quiet day is fixed low-news text with no
   model call.

```bash
export OPENAI_API_KEY=...
python -m daily_digest.reporting.evaluate          # frozen five-scenario fixture, no search
python -m daily_digest.reporting.daily --run-dir runs/<run_id> \
    --ledger-dir <scratch-ledger-dir> --window-end 2026-09-25T06:00:00+04:00
```

Output goes to the gitignored `digests/daily/<date>/<digest_id>/`: the input packet, the
structured digest with provenance, and the Markdown.

## Weekly Executive Digest

```text
Daily Digest  = what materially changed today
Weekly Digest = how the most important stories evolved across the week
```

**Weekly reporting consumes verified developments and Story Ledger history directly, not
Daily Digest prose or Daily Digest selection** (ADR-0027). A development the Daily Digest
had no room for is exactly as available to the week. There is no weekly search.

1. **Python builds one bundle per story.** Every verified development of the week on one
   story joins one bundle, and one story is at most one body item. Each bundle carries:
   - where the story stood when the week began;
   - its verified milestones this week, with non-reportable ones marked context only;
   - where it stands at the end of the week, read from the **latest verified milestone,
     never `StoryStatus`**;
   - its report-eligible developments;
   - release context from `ledger.releases`.

   History is bounded.
2. **Python routes each story:**
   - an open, report-eligible developing signal goes to **Watch Ahead** (at most 3);
     carry-forward signals from earlier weeks are allowed there, marked;
   - macro releases go to **Macro & Trade Weekly Pulse**;
   - stories first seen this week go to **New Developments**;
   - stories tracked before the week go to **Story Progression**.
3. **`gpt-6-sol` selects and words** each story's progression: where it started, what
   changed, and where it stands. It writes 3-5 summary bullets that cite body stories, and
   gives an omission reason for every story left out.
4. **Python validates and renders**, with the Daily Digest's grounding and one repair. An
   empty week is fixed text, with no model call.

```bash
python -m daily_digest.reporting.weekly_evaluate    # frozen three-scenario fixture, no search
python -m daily_digest.reporting.weekly --run-dir runs/<run_id> [--run-dir ...] \
    --ledger-dir <scratch-ledger-dir> --window-end 2026-09-27T00:00:00+04:00
```

Output goes to the gitignored `digests/weekly/<date>/<digest_id>/`.

## Objective end-to-end validation (Milestone 8)

One frozen scenario, `evals/cases/e2e_week_v1.json`, runs the whole system across a
simulated week on one scratch Story Ledger: extraction, consolidation, shortlist,
evidence, verification, mutation plans, the CREATE-collision preflight, the ledger, a
Daily Digest each day and Weekly Digests at the end. Only what crosses the network is
frozen (search results, evidence, model answers), so every Python stage is the real
code. The gate matrix (`daily_digest.e2e.gates`) is objective only: it never scores
which valid story a writer chose, length or tone (ADR-0028).

```bash
python -m daily_digest.e2e.evaluate                 # replay: network-free, runs in CI's test suite too
python -m daily_digest.e2e.evaluate --models live   # same frozen search, real Luna, Sol and writers
```

Everything goes to a scratch directory under the gitignored `evals/results/e2e/`. The
canonical ledger's checksum is taken before and after, and is itself a gate.

## Shadow operation (Milestone 9A)

The production-intended path, run by hand in M9A and on a schedule in M9B. Shadow state
lives on the orphan `shadow-state` branch, never on `main` and never in `state/`
(ADR-0029).

```bash
git clone --branch shadow-state <repo url> shadow-state
python -m daily_digest.shadow daily  --state-dir shadow-state   # all 7 domains -> Daily Digest
python -m daily_digest.shadow weekly --state-dir shadow-state   # last closed week, no search
python -m daily_digest.shadow status --state-dir shadow-state
```

Each outcome is one commit pushed to the branch (never forced). Rerunning a completed day
or week returns `ALREADY_COMPLETED` without any work. Outcomes, exit codes, the blocked-run
procedure and the planned M9B cadence are in
[`docs/operations/shadow_runbook.md`](docs/operations/shadow_runbook.md). In GitHub:
**Actions → Shadow run** (manual only).

## Layout

```text
config/                 app, models, event_types, sources, carriers, competitors, corridors, economic_zones, economic_indicators, entity_aliases, materiality, monitoring_domains
state/                  story_ledger.jsonl - canonical, version-controlled
prompts/                Version-controlled model prompts
evals/                  cases/ (labelled fixtures) and results/ (gitignored)
runs/                   Transient run artefacts (gitignored)
digests/                Generated digests (gitignored)
docs/                   Build brief, architecture, decision records
src/daily_digest/       Application package
  config/               Typed YAML schemas, loader, environment settings
  models/               Pydantic data contracts, enums, identifiers
  ledger/               Story Ledger persistence and queries
  providers/            Search (Brave; Exa for shadow evaluation) and model (OpenAI) adapters
  collection/           Query construction, collection runs, run artefacts
  extraction/           Candidate extraction, evaluation, run artefacts
  verification/         Shortlisting, evidence, verdicts, ledger mutation plans
  reporting/            Daily and Weekly Digests: input packets, writers, validation, rendering
  e2e/                  M8 end-to-end harness: frozen scenario, replay providers, objective gates
  shadow/               M9A shadow orchestration: Git-backed state, run records, Daily/Weekly runs
  logging_setup.py      Logging foundation (text and JSON formats)
tests/                  Test suite
.github/workflows/      CI (lint, format, types, tests); Shadow run (manual, M9A)
```

Packages and configuration files are created by the milestone that first needs them
rather than scaffolded in advance. The intended end-state structure is documented in
[`docs/architecture.md`](docs/architecture.md).
