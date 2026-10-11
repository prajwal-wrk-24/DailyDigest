# ADR-0024: Macroeconomic & Trade Releases - one story per indicator and reference period, typed release facts, a curated registry

- **Status:** Accepted
- **Date:** 2026-09-25
- **Milestone:** 5.7

## Context

Macroeconomic & Trade Releases is the seventh and last V1 monitoring domain (ADR-0023).
It runs through the shared pipeline (ADR-0014). Its news differs from every earlier
domain's in four ways.

**A release has a lifecycle keyed by a period, not by a project.** For "UAE GDP | 2026"
the stages can be:
- several institutions' forecasts, then revised forecasts;
- a flash estimate;
- the official figure;
- a revision of that figure.

These may be months apart. "UAE GDP | 2025" and "UAE GDP | 2026" are different
developments, and so are Saudi CPI for August and for September. An annual forecast and a
quarterly figure are never the same thing, although indicator and geography match.

**The numbers are the content.** The Digests (M6/M7) will need to say "came in at X
against an earlier forecast of Y, after Z previously". That needs typed facts that
survive in the ledger. Existing models carry text (`summary`, milestone `description`)
and no figures.

**Figures compare only like with like.** Real and nominal, total and non-oil, and
year-on-year and quarter-on-quarter figures look alike and must never be compared.

**Relevance is the registry, not the size of the move.** A small change in inflation is
as much a release as a large one. Prominence is the Digest's decision.

## Decision

**A curated indicator registry.** `config/economic_indicators.yaml` holds 18 issuers and
20 indicator families. It stores metadata about what to monitor, never values.
- Each indicator fixes exactly one geography: GCC, a country, Dubai or Abu Dhabi.
- Each indicator also names:
  - its period granularities (`year`, `fiscal_year`, `half`, `nine_months`, `quarter`,
    `month`);
  - its release stages;
  - the issuers whose figures count;
  - its comparable **measures**, whose id fixes basis and unit together
    (`real-growth-yoy-pct`, `non-oil-real-growth-yoy-pct`, `value-aed-bn`,
    `headline-index`);
  - one plain-keyword query written by a person.
- The issuers are:
  - official statistics offices, central banks and ministries;
  - supranational forecasters (IMF, World Bank, UNCTAD, GCC-Stat);
  - a PMI's named compiler (S&P Global, the QFC).
- A commercial bank's or consultancy's forecast is never an issuer.
- Every issuer domain was verified with a Brave `site:` search.
- Issuers are not mandatory sources in `sources.yaml`, so no other domain's source
  classification or evidence queries move.

**Release stages are event types.** `INDICATOR_FORECAST`, `INDICATOR_ESTIMATE`,
`INDICATOR_ACTUAL` and `INDICATOR_REVISION` each name one `ReleaseKind` through a new
`EventTypeDefinition.release_kind`. The model chooses the event type, and the stage is
read from configuration, so it is never asked for twice.
- A revised forecast is a FORECAST.
- A final figure replacing a flash estimate is an ACTUAL.
- A figure for a new period is never a REVISION.
- The domain has no fallback type, because the four stages are a closed set.

**Typed release facts, as small as the need.**
- `IndicatorRelease` holds indicator, reference period, stage, issuer and figures.
- Each `IndicatorFigure` holds the measure, the value, and a previous comparable value
  with its period, only where the source states them.
- `IndicatorRelease` is an optional field on `CandidateEvent` and `StoryMilestone`.
- `ReleaseIdentity` (indicator + reference period) is an optional field on `StoryEvent`.
- All three are omitted from serialised records when absent, so every other domain's
  ledger lines and artefacts are byte-identical.
- There is no dictionary of arbitrary macro fields and no time-series model.
- Each stage keeps its own facts on its milestone, so an initial figure and its revision
  both stay on record.

**Identity is deterministic and exact.** The story key is `indicator|period`, for
example `uae-gdp|2026` or `saudi-cpi|2026-08`. Periods compare only as equal strings, so
granularity must match. This is the one place the pipeline treats a shared identity as
more than a reason to compare:
- **Shortlist:** a story with the same identity is ranked first (`SAME_RELEASE`). A
  release story of another indicator or period is never offered, so the verifier cannot
  link the wrong period.
- **Validation:** a release may match only a same-identity story. It may not open a second
  story (NEW, or a tracked MONITOR) while one is shortlisted. A violation gets the usual
  single repair and is then a recorded failure.
- **The model:** `StoryEvent` refuses a milestone of another identity, and the ledger
  re-validates every write.
- **Consolidation:** one release's coverage is one development when indicator, period,
  stage and issuer match with no date conflict. Entity names and headline words decide
  nothing for releases. Different issuers' forecasts stay apart and attributed.
- **CREATE preflight:** two release CREATEs collide exactly when they share an identity.
  Different releases never collide, so a statistics office publishing CPI, trade and
  output in one week is not refused.

**Extraction** uses `ReleaseExtractionOutcome`, a subclass of `ExtractionOutcome`, only
when the profile sets `tracks_indicator_releases`. The indicator, issuer and measure ids
are enum-constrained per call. Assembly rejects any reading that does not fit the
registry: an issuer, stage, period granularity or measure the indicator does not have.
A stated previous period that is malformed, or not an earlier period of the same
granularity, is unknown and its value is kept, as an unparseable date is. An issuer's
own domain is first-party. No other domain's schema or input moves.

**Materiality.** A genuinely new, verified release of a configured indicator by a
configured issuer is reportable and worth tracking, however small the change. Later
stages for the same period are UPDATEs; another outlet's report of the same figures is
DUPLICATE; recycled figures are STALE; policy changes belong to Government & Regulation.
This lives in `materiality.yaml`. The shared verifier prompt is unchanged.

**Comparisons are derived, never stored.** `ledger/releases.py` reads a story's history
into:
- original and latest expectations per issuer (forecasts made before any outturn);
- estimates, the official figure and revisions;
- the latest outturn and its stated previous comparable values;
- exact comparisons of the latest outturn with each latest expectation, for the same
  measure only.

The relation is `ABOVE_EXPECTATION`, `IN_LINE` (equal) or `BELOW_EXPECTATION`. It has no
tolerance band, averaging, score or judgement of the economy.

**No structured data.** No API, series, backfill, chart or separate macro ledger
(ADR-0023).

## Consequences

**Easier:**
- M6/M7 can reconstruct expectation, outturn, revision and stated previous value from
  the ledger alone, with attribution.
- Wrong-period links are structurally impossible rather than discouraged.
- Duplicate media coverage of a release consolidates deterministically, even when outlets
  name the statistics office differently.

**Harder:**
- **One search result yields one release.** A result covering several indicators or
  periods (an IMF outlook with every GCC country, a forecast for 2026 and 2027) yields
  the one its headline is about, or the earliest open period. The others are missed.
- **Two first stages of one period in one run are refused together.** For example, two
  institutions' forecasts for an untracked period arriving the same day. The preflight
  collides on identity, and a person reviews the batch.
- **The stage is extraction's reading.** Where outlets disagree - "preliminary" in one,
  official in another - the verifier records the conflict but does not relabel. The
  live smoke run showed this once (Oman Q2 GDP).
- **Previous values are only as good as the source's statement.** Nothing is looked up.
- **The registry is curated.** A new indicator or issuer is a configuration change with
  a verified domain.

## Alternatives considered

- **One story per indicator (e.g. "UAE GDP") accumulating every period.** Rejected: it
  never closes, and "what changed" would mean nothing.
- **Publication date or release date as identity.** Rejected: a forecast and the actual
  for the same period would never link.
- **A separate macro ledger or a time-series store.** Rejected by ADR-0023. The Story
  Ledger already holds history per development.
- **Free-text measure, unit and basis fields.** Rejected: outlets word the same measure
  a dozen ways, so comparisons would silently fail or wrongly succeed. Configured measure
  ids make comparability an equality check.
- **Asking the verifier for the release facts.** Rejected: it would widen the shared
  verifier schema and move every domain's model inputs. Extraction owns content;
  verification judges it.
- **Tolerance bands for "in line".** Rejected: that is economic judgement. Exact
  relations and raw values let the Digest writer describe closeness.

## Amendment (M9B, 2026-10-10): an ESTIMATE/ACTUAL label split with equal figures is one development

`shadow-daily-2026-10-10-asia-dubai` was BLOCKED by a hard CREATE collision. Outlets
reported the FCSC's H1 2026 GDP release (`uae-gdp|2026-H1`) as `INDICATOR_ACTUAL` (Gulf
News: AED 961.9bn, +0.4%) and as `INDICATOR_ESTIMATE` (The Peninsula Qatar: "preliminary
estimate", +0.4%). Consolidation required equal event types, so the two stayed apart;
adjudication excludes releases; the ledger held no story to link; Sol returned NEW for
both; the preflight correctly refused two CREATEs for one identity.

"Preliminary" is an outlet's wording, and the ledger-side remedy (the verifier recording
the conflict) cannot work when the release first appears in the same run.

**Rule.** In `_compare_releases`, same identity, issuer and compatible dates, with event
types ESTIMATE and ACTUAL, are one development only when all of these hold:
- both reports have a publication date within `DATE_TOLERANCE_DAYS`;
- they share at least one measure id;
- every measure both state has an exactly equal value.

Anything else stays a type disagreement and apart: FORECAST or REVISION, differing or
disjoint figures, a missing publication date, coverage days apart, another issuer.

**Representative.** For releases, the candidate with the most stated figures leads (after
source tier), so the merged group does not lose the AED figure to a bare estimate.

**Unchanged.** `is_hard_collision`, the preflight, adjudication, verification and shadow
state. A split this rule cannot prove is one release still blocks the day, by design.
