# ADR-0023: V1 scope freezes after the Macroeconomic & Trade Release Tracker; digests are next

- **Status:** Accepted
- **Date:** 2026-09-25
- **Milestone:** 5.7

## Context

The build brief (section 12) planned Milestone 5 as "add remaining domains" in a
suggested sequence ending with Logistics & Marine Services and Geopolitics & Security.
It then planned Milestone 6 (Daily Digest), 7 (Weekly Digest), 8 (Structured Market
Data), 9 (Full Evaluation Run), 10 (GitHub Actions Shadow Run), 11 (Production) and 12
(Scale Only From Evidence).

By September 2026 the intelligence engine covers:

- Shipping & Maritime;
- Government & Regulation;
- Competitors & Infrastructure (ports and terminals);
- Trade Corridors (implemented, closure deferred on one gate - report eligibility 89% vs
  90%);
- Economic Zones & Industrial Cities;
- Logistics;
- from this milestone, key Macroeconomic & Trade releases (ADR-0024).

Marine Services was already taken out of scope in Milestone 5.6 (ADR-0021). Nothing
human-facing exists yet: there is no digest, no scheduled run and no production path.
Every milestone since Milestone 4 has added inputs to a product nobody can read.

Structured Market Data (old Milestone 8) would bring:

- time-series storage;
- freight-index and economic-data API integrations;
- scheduled numeric pulls;
- historical backfills;
- normalisation.

That is a second data architecture beside the Story Ledger. It is substantial scope, and
none of it is needed to find out whether the Daily and Weekly Digests are useful.

## Decision

**V1 scope freezes after Milestone 5.7.** No further intelligence domain is added to V1.

V1 is a strategic intelligence system for DP World GCC that detects, verifies and tracks
material developments across seven domains:

1. Shipping & Maritime
2. Government & Regulation
3. Competitors & Infrastructure
4. Trade Corridors
5. Economic Zones & Industrial Cities
6. Logistics
7. Macroeconomic & Trade Releases

It then produces Daily and Weekly executive intelligence. It is not production-ready
until Milestone 10 is complete.

**The V1 roadmap after Milestone 5.7 is:**

```text
M5.7  Macroeconomic & Trade Release Tracker
      ↓
V1 DOMAIN FREEZE
      ↓
M6    Daily Executive Digest
      ↓
M7    Weekly Executive Digest
      ↓
M8    End-to-End Digest Evaluation
      ↓
M9    Scheduled Shadow Operation
      ↓
M10   V1 Production
```

**Macro and trade information enters V1 as release announcements** (ADR-0024). The
announcement is the intelligence event. Forecasts, estimates, official figures and
revisions are tracked as milestones of one release story per indicator and reference
period, from news and official releases only. Structured data ingestion can augment this
later without changing that concept.

**Deferred to V2 or later**, and not to be started under V1:

- a dedicated Geopolitics & Security domain;
- Marine Services, if reconsidered;
- structured macroeconomic time series, and recurring structured indicator ingestion;
- economic-data APIs (FRED, IMF, World Bank, central banks) and CSV series;
- freight indices and market-data feeds;
- direct official-source website and RSS monitoring;
- deeper Brave + Exa blending or routing (Exa stays shadow-only; ADR-0016);
- further intelligence domains;
- semantic or embedding-based matching;
- migration to a database, and richer historical analytics;
- dashboards and query interfaces.

The list lives in `docs/BUILD_BRIEF.md` ("V2 / Later Backlog") so it is kept, not lost.
Trade Corridors' deferred closure does not block V1 development. It is reviewed on its
own.

**Old and new milestone numbers.** Earlier ADRs and evaluations use the brief's original
numbering. Read them through this mapping:

| Original brief | Now |
|---|---|
| M5 suggested items 6-7 (Marine Services, Geopolitics & Security) | V2 backlog (Marine Services already out, ADR-0021) |
| M6 Daily Digest | M6 Daily Executive Digest |
| M7 Weekly Digest | M7 Weekly Executive Digest |
| M8 Structured Market Data | V2 backlog |
| M9 Full Evaluation Run | M8 End-to-End Digest Evaluation |
| M10 GitHub Actions Shadow Run | M9 Scheduled Shadow Operation |
| M11 Production | M10 V1 Production |
| M12 Scale Only From Evidence | V2 backlog |

So "Milestone 10 must decide how a scheduled run..." in ADR-0005, ADR-0008 and ADR-0009
now refers to M9, the first scheduled run.

## Consequences

**Easier:**
- The next milestones build the product itself. The Digests are the first point at which
  the whole engine can be judged by its reader, and M8 then evaluates it end to end.
- One data architecture (the Story Ledger) serves V1. No time-series store, API client or
  backfill has to be built, secured, scheduled or paid for before the product exists.
- The release tracker gives the Digests macro context now - "came in at X against an
  earlier forecast of Y" - from the ledger alone (ADR-0024).

**Harder:**
- Macro comparisons are limited to what releases state. A previous value is kept only
  when the source states it. No series is reconstructed, and a forecast is compared with
  an outturn only for the same configured measure.
- Freight rates and market indicators are not in V1. The Market Pulse sections of M6/M7
  can draw only on tracked releases and shipping-market developments already extracted.
- Geopolitical and security developments reach V1 only through the domains that own
  their commercial consequence: a route disruption is Shipping's or Trade Corridors', a
  sanction is Government & Regulation's.
- The brief's original numbering survives in historical documents, so the mapping above
  has to be consulted when reading them.

## Alternatives considered

- **Continue the original roadmap (Geopolitics & Security, then Structured Market Data
  before production).** Rejected: two more input milestones before any output, one of
  them a second data architecture. It would delay the first evidence of product value by
  the longest possible route.
- **Build structured macro data instead of a release tracker.** Rejected for V1: APIs,
  storage, scheduling and normalisation for a need the release announcement already
  meets well enough to validate the Digests.
- **Freeze without the release tracker.** Rejected: macro and trade releases are a
  standing part of an executive picture of the GCC, and the tracker fits the existing
  pipeline and ledger with no new architecture.
- **Renumber nothing and leave the brief as written.** Rejected: future sessions follow
  the brief and would resume domain expansion. The repository has to be the source of
  truth for the change, and history is kept by this ADR's mapping rather than rewritten.
