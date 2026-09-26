# Milestone 7 - Weekly Executive Digest evaluation baseline

This is the evaluation baseline for the Weekly Executive Digest (ADR-0027).
- **Before any live call.** Every gate was fixed in code (`reporting/weekly_evaluation.py`),
  and the fixture was labelled and committed in `0396ebe`.
- **Run 1.** It passed every automated gate. Manual adjudication then found one unsupported
  comparative claim, which fails the pre-set "unsupported factual claims = 0" gate.
- **Calibration.** The one allowed round was a single prompt rule, frozen in `1cacaaf`
  before the rerun.
- **Run 2.** The calibrated rerun passes every gate, automated and manual.

Raw output is in the gitignored `evals/results/`; this page is the record.

## What the Weekly Digest is

```text
Daily Digest  = what materially changed today
Weekly Digest = how the most important stories evolved across the week
```

**Weekly reporting consumes verified developments and Story Ledger history directly, not
Daily Digest prose or Daily Digest selection.** The unit is the story. However many
milestones a story gained in the week, it is one bundle and at most one body item. Where a
story stands at the end of the week comes from its latest verified milestone, never from
`StoryStatus` (ADR-0026).

## Configuration

| | |
|---|---|
| Model | `gpt-6-sol`, reasoning effort `high` (`config/models.yaml` `weekly_writer`), through the shared `OpenAIProvider`, one call per week |
| Prompt | `prompts/weekly_executive_digest.md` (new). Its examples are placeholders, so no fixture fact appears in it. |
| Limits | `config/app.yaml` `reporting.weekly`: ≤ 12 body stories (six to ten asked for), ≤ 3 Watch Ahead, 3-5 summary bullets (fewer only for fewer stories), 1-2 sources per item, ≤ 2 prior and ≤ 6 in-week milestones per story, word caps |
| Fixture | `evals/cases/weekly_digest_v1.jsonl`, three scenarios, labelled and committed in `0396ebe` before any live call |
| Harness | `python -m daily_digest.reporting.weekly_evaluate`. It uses frozen verdicts and ledger snapshots, runs no search, and writes nothing to the ledger. |
| Runs | Run 1 at 2026-09-26 16:37-16:39 UTC (`weekly_digest_20260926T163900Z.json`). Run 2 (calibrated) at 16:40-16:41 UTC (`weekly_digest_20260926T164106Z.json`). |

## The frozen fixture

The fixture is synthetic and dated around 20-26 September 2026. It spans all seven V1
domains. Official domains are real and media domains are `example-*`; a few companies are
fictional so that no real company is given an invented deal.

**Mutation output is real.** A scratch script built every verdict as a real
`VerifiedEvent` and applied each day's verdicts, in order, as one batch through
`verification.mutations.plan_for` and `apply_plans` against a scratch `StoryLedger`. The
CREATE preflight ran on every batch. The ledger snapshot is exactly what the pipeline left
behind, including one milestone recorded after the window.

| Scenario | Window (Asia/Dubai) | Verified | Stories | Candidates | What it tests |
|---|---|---|---|---|---|
| `full_week` | 20-26 Sep 2026 | 41 (34 in the window, 6 from the previous week's runs, 1 after it) | 27 | 23 | Everything below; 23 candidates for a 12-item body |
| `quiet_week` | 13-19 Sep 2026 | 4 | 3 | 2 | Two stories and no padding; a rumour and a non-reportable development excluded |
| `empty_week` | 6-12 Sep 2026 | 4 | 2 | 0 | DUPLICATE, STALE, REJECT and a non-reportable MONITOR: fixed text, no model call |

`full_week` holds every required case:

| Case | Fixture story |
|---|---|
| MONITOR → confirmation → further UPDATE, all this week | Hapag-Lloyd Gulf India Express: reported Sunday, announced Tuesday, Khalifa Port call added Thursday |
| Pre-existing story progressing | Jubail CT3: tender → shortlist → preferred bidder → award (all before), then financial close and construction start this week |
| Collapsed MONITOR | Gulf Freight Holdings / Najd Logistics: report-eligible talks the previous week, ended this week |
| Unresolved Watch Ahead | Kuwait Ports Authority Shuwaikh tender (this week); Saudi-Kuwait rail talks, then a feasibility study (two MONITORs) |
| Non-reportable MONITOR | Bahrain Khalifa Bin Salman Port expansion study: tracked, excluded |
| Tracked but not report-eligible NEW | AD Ports Aqaba MoU: excluded (`should_track` alone never qualifies) |
| Context-only milestone | PSA/Sohar: Tuesday non-reportable MONITOR, Friday signed concession |
| Carry-forward | OPAZ Duqm park talks (previous week, unchanged); Mwani Qatar Hamad tender (previous week, with a context-only MONITOR this week) |
| Signal resolved before the week | Jeddah port charges: MONITOR then UPDATE, both the previous week, not carried |
| Old MONITORING story with nothing this week | Bahrain free zone (July): never offered |
| Status MONITORING but established | GCC e-commerce customs: draft (MONITOR, before) adopted this week |
| Negative UPDATE | Maersk postpones ME11's announced Suez return |
| Acquisition announced → approved → completed | DHL / Arabian Cold Chain |
| Announced → construction → operations | Gulf Float Glass, KEZAD |
| Macro: forecast → revised forecast → actual | Kuwait GDP 2025: IMF 2.6 and World Bank 2.3 (before), IMF revised to 2.9, official 2.7 |
| Macro: next reference period | Kuwait GDP 2026, IMF 3.1: a separate story |
| Macro: actual → revision | Oman GDP Q1 2026, 1.8 revised to 2.2 |
| Daily omission recovery | Jeddah bonded re-export zone, left out of Tuesday's Daily Digest for space |
| Low-value eligible stories | MSC surcharge, Salalah cranes, Aramex app feature, unchanged Saudi CPI |
| REJECT / STALE / DUPLICATE | A rumour; recycled DHL coverage; repeated Jubail coverage |
| History after the window | KPA bid-deadline extension on 27 September, applied to the ledger |

**Labels are evaluation-only.** They are never passed to the writer, and a test checks
this. Each development is labelled reportable or not, with its exclusion reason. Each
story is labelled with:
- whether it is a candidate, and its section and end-of-week lifecycle;
- carry-forward, and its start-of-week and latest milestones;
- whether it is an unresolved or resolved developing signal;
- MUST_INCLUDE, MAY_INCLUDE or SHOULD_OMIT (10 / 11 / 4 across the fixture);
- key numbers and dates;
- progression patterns: text each item must state (its end state) and must not (a
  reversed or misread outcome).

## Deterministic results (no model)

These hold by construction and are unit-tested. The frozen fixture checks them again.

| Gate | Result |
|---|---|
| Assembler vs label disagreements (reportability, exclusion, candidacy, section, lifecycle, carry-forward, reportable set) | **0** |
| Multi-milestone same-story grouping | **100% (6/6)** |
| Pre-window context on the correct story | **100% (10/10)** |
| Latest-week state (milestone and lifecycle) | **100% (21/21)** |
| Unresolved MONITOR identification (reportable → Watch Ahead; not reportable → absent) | **100% (6/6)** |
| Resolved or confirmed MONITOR not in Watch Ahead | **100% (4/4)** |

What the deterministic layer shows on `full_week`:
- **Windowing.** 34 of 41 verdicts are in the window.
  - The KPA extension verified on 27 September is excluded as `OUTSIDE_WINDOW`, and its
    milestone never reaches the bundle; the story's latest state stays Monday's tender.
  - The six previous-week verdicts are excluded, except the two carried forward.
- **Aggregation.** The 29 reportable developments make 23 candidates, one per story.
  - The Gulf India Express's three milestones are one bundle.
  - Tuesday's PSA MONITOR is shown as `context only`, and the development behind it is
    excluded as `NOT_REPORT_ELIGIBLE`.
  - The Aqaba MoU and the Bahrain expansion study are recorded as
    `NO_REPORTABLE_DEVELOPMENT`.
- **Status is not state.** The adopted GCC customs procedures still read `MONITORING` in
  the ledger, but end the week `ESTABLISHED` in Story Progression.
- **Bounded history.** Jubail CT3 has four milestones before the week. The bundle keeps
  the origin (the tender) and the start-of-week state (the award), and records two as
  omitted.
- **Routing:** 9 New Developments, 6 Story Progression, 4 Macro & Trade Weekly Pulse and
  4 Watch Ahead, 2 of them carry-forwards.
- **Macro.** Expectations are paired by institution: the IMF went from 2.6% originally to
  2.9% latest, and the World Bank stayed at 2.3%. The official 2.7% is compared exactly
  (BELOW the IMF, ABOVE the World Bank). Kuwait 2026 is a separate bundle.

**A defect caught before any live call.** The first build of the release context paired
the original and latest forecasts by position rather than by institution. The World Bank
line showed the IMF's original figure. It was found by reading the writer input, fixed to
pair by issuer, and pinned by
`test_expectations_are_paired_by_institution`.

**Daily vs Weekly regression** (`tests/test_weekly_independence.py`):
- Tuesday's Daily Digest is built from the same verified runs and ledger, and it omits
  the Jeddah bonded zone.
- The weekly packet still offers that story, and a weekly draft can select it.
- No weekly module imports a Daily Digest packet, draft, digest, renderer or artefact.
- `assemble_weekly_input` takes no digest.

**Empty week.** The fixed text "No material verified developments were identified during
the reporting period." No model call.

## Live evaluation

### Run 1 (uncalibrated)

| Scenario | Verified → reportable → candidates | Body / omitted | Bullets | Watch Ahead | Words | Sections (New / Progression / Macro / Watch) | Tokens in / out (reasoning) | Latency |
|---|---|---|---|---|---|---|---|---|
| `full_week` | 41 → 29 → 23 | 12 / 11 | 5 | 1 | 1,027 | 5 / 5 / 1 / 1 | 16,704 / 6,771 (4,274) | 77.5 s |
| `quiet_week` | 4 → 2 → 2 | 2 / 0 | 2 | 0 | 214 | 1 / 0 / 1 / 0 | 3,814 / 761 (415) | 9.9 s |
| `empty_week` | 4 → 0 → 0 | - | - | - | 30 | low news | **no model call** | - |

Every automated gate passed, with no repair call:
- MUST_INCLUDE 12/12;
- section placement 14/14;
- key dates 3/3, key numbers 6/6, sources 18/18;
- progression 8/8;
- 0 invented numbers or dates;
- 0 SHOULD_OMIT included.

**Manual adjudication found one unsupported factual claim.** The headline read "Oman
issues ports law allowing **longer** private terminal concessions". The bundle states
"up to 50 years" and nothing about any earlier limit, so "longer" asserts a change from an
unsupplied earlier state. Mechanical grounding cannot see a comparative word. Everything
else was supported.

### Miss classification and the calibration round

| Miss | Classification |
|---|---|
| "longer" concessions (Oman ports law) | **factual grounding problem**: an implied comparison with an earlier state the bundle does not supply |

No other miss. The one allowed calibration round was a single rule added to the prompt's
"must not" list:

> Do not imply a comparison the bundle does not make. Words such as longer, shorter,
> higher, lower, larger, more, fewer, first, record or expanded assert a change from an
> earlier state. Use one only where the bundle states both states.

Nothing else changed:
- no gate, fixture, label, limit or code;
- no verification semantics, and no earlier domain.

The rule was committed (`1cacaaf`) before the rerun.

### Run 2 (calibrated): the accepted baseline

| Scenario | Verified → reportable → candidates | Body / omitted | Bullets | Watch Ahead | Words | Sections (New / Progression / Macro / Watch) | Tokens in / out (reasoning) | Latency |
|---|---|---|---|---|---|---|---|---|
| `full_week` | 41 → 29 → 23 | 12 / 11 | 5 | 2 | 1,036 | 5 / 4 / 1 / 2 | 16,792 / 5,477 (2,957) | 62.6 s |
| `quiet_week` | 4 → 2 → 2 | 2 / 0 | 2 | 0 | 213 | 1 / 0 / 1 / 0 | 3,902 / 1,450 (1,034) | 18.6 s |
| `empty_week` | 4 → 0 → 0 | - | - | - | 30 | low news | **no model call** | - |

Totals: two calls, 20,694 input and 6,927 output tokens (3,991 reasoning), 81 s. No
repair. Estimated cost reads $0.00 because no pricing is configured, not because the run
was free.

| Gate | Threshold | Result |
|---|---|---|
| REJECT / STALE / DUPLICATE included | 0 | **0 / 0 / 0** |
| Non-reportable MONITOR (or any non-reportable development) included | 0 | **0** |
| Unknown story / milestone / source references | 0 | **0 / 0 / 0** |
| Duplicated body stories; same story in several sections | 0 | **0; 0** |
| Executive Summary orphan references | 0 | **0** |
| Hard cap violations | 0 | **0** |
| Watch Ahead confirmed-as-fact wording | 0 | **0** |
| Label disagreements | 0 | **0** |
| Story aggregation gates (six) | 100% | **100% each** (grouping 6/6, once in body 14/14, context 10/10, latest state 21/21, unresolved 6/6, resolved 4/4) |
| MUST_INCLUDE coverage | ≥ 90% | **91.7% (11/12)** |
| Section placement | ≥ 90% | **100% (14/14)** |
| Key date fidelity | 100% | **100% (3/3)** |
| Key numeric fidelity | 100% | **100% (6/6)** |
| Source attribution accuracy | 100% | **100% (19/19)** |
| Story progression accuracy | ≥ 90% | **100% (7/7)** |
| Invented numbers / invented dates | 0 | **0 / 0** |
| SHOULD_OMIT included | ≤ 1 | **0 (of 4)** |
| Unsupported factual claims (manual) | 0 | **0** |

**The one MUST_INCLUDE miss** was the collapsed Najd talks. The writer's reason was
"the acquisition will not proceed and has less continuing consequence than the selected
logistics developments".
- **Classification: editorial-selection judgement.** The story ended, and the writer said
  so accurately in its reason.
- The label stays MUST, because executives had been given the talks as a report-eligible
  signal the week before, so the resolution deserves space.
- Run 1 included it: "Gulf Freight Holdings confirmed this week that discussions ended
  without an agreement. The proposed acquisition will not proceed."
- The gate passes with the miss counted, and nothing was changed after the run.

## Manual adjudication (run 2)

Every rendered item, bullet and "why it matters" was checked against its bundle.

**Unsupported factual claims: 0.** Every entity, number, date, stage and outcome is in
the bundle. The Oman headline now reads "permitting private terminal concessions of up
to 50 years".

**No DP World premise.**
- No item states anything about DP World's operations, terminals, market share,
  customers, revenues or assets.
- "Why it matters" lines stay with the supplied relevance ("a competing Gulf terminal",
  "a logistics competitor", "a Red Sea gateway") and cautious consequence ("may", "could",
  "potential").

**Progression and chronology.** Every multi-step item states the start, the change and
the end, in order, and never reverses the chronology:

| Story | What the item says |
|---|---|
| Gulf India Express (MONITOR → confirmed → UPDATE) | "initially reported as under consideration. Hapag-Lloyd then announced … It subsequently added Khalifa Port" |
| PSA / Sohar (context only → confirmed) | "first reported this week to be considering an investment … then signed a 30-year concession". The context MONITOR is context, not an item. |
| Jubail CT3 (awarded → financial close → construction) | "entered the week with a signed 25-year concession … reached financial close … then construction began" |
| DHL (agreed → approved → completed) | "entered the week having agreed … subject to regulatory approval … approved the deal, and DHL Group then completed it" |
| GCC customs (draft → adopted) | "entered the week as a draft published for consultation … adopted them this week … effective 1 January 2027" |
| Maersk ME11 (announced → postponed) | "had announced … This week it postponed that return until further notice". A reversal, never progress. |
| Kuwait GDP (forecast → revised forecast → actual) | "raised its forecast … from 2.6% to 2.9% this week … subsequently reported growth of 2.7% … against 0.9% for calendar year 2024. The outturn was below the IMF's latest forecast." |

The collapse (run 1's wording, above) said plainly that the proposed acquisition will not
proceed.

**Watch Ahead.** Both items keep their uncertainty:
- "tendered; no operator selected … an award remains unconfirmed";
- "moves from reported talks to feasibility study … No agreement has been signed, and the
  link remains proposed".

The writer omitted both carry-forwards with reasons ("no reportable change this week";
"Mwani Qatar says the timeline remains under review"), as the prompt asks for unchanged,
lower-value signals.

**Macro.**
- Only the same measure and period is compared.
- The 2026 forecast (a separate story) was omitted as "a separate reference period" and
  never folded in.
- The revision (Oman) was omitted as lower priority.
- The Python figure line repeats the verified values: "2.7% (2025, official figure,
  Central Statistical Bureau) · World Bank forecast: 2.3% · International Monetary Fund
  forecast: 2.6% originally, 2.9% latest · 2024: 0.9%".

**Executive Summary.**
- Five bullets, each citing its body stories.
- Bullets that combine stories ("Hapag-Lloyd announced … Maersk postponed …") state each
  story's own fact.
- There is no trend claim (no "competition intensifying" or similar).

**Quiet week.** Two items and two bullets, 213 words, no padding.

## Watch Ahead evaluation

| Case | Fixture story | Result |
|---|---|---|
| A: reportable MONITOR this week, unresolved | KPA tender; Saudi-Kuwait rail | Watch Ahead (both written in run 2) |
| B: non-reportable MONITOR, unresolved | Bahrain port expansion study | excluded (`NO_REPORTABLE_DEVELOPMENT`) |
| C: reportable MONITOR from before the week, unresolved | Duqm park; Hamad tender | offered as carry-forward, dated; omitted by the writer as unchanged |
| D: MONITOR confirmed this week | Gulf India Express; PSA/Sohar; GCC customs | New Developments or Story Progression, never Watch Ahead |
| E: MONITOR collapsed this week | Najd talks | Story Progression, never Watch Ahead |
| Resolved before the week | Jeddah port charges | not offered |

## Selection stress test (`full_week`)

There were 23 candidates for 12 slots, and the writer used 12 slots in both runs.
- **MUST survived:** all 10 MUST stories in run 1, and 9 of 10 in run 2.
- **Low-value stories omitted:** the surcharge, the cranes, the app feature and the
  unchanged CPI were left out in both runs.
- **One slot per story:** the stories with several updates each took one slot:
  - Gulf India Express: three milestones;
  - Jubail CT3, DHL, Kuwait GDP and Saudi-Kuwait rail: two each.
- **No domain quota:** 1 macro item of 4 candidates.
- **Macro releases did not crowd out strategic stories.** The Kuwait 2026 forecast, the
  Oman revision and the CPI were omitted in favour of concessions, customs and logistics.
- **Coverage volume did not matter.** Sources are capped at 4 per bundle and never
  counted, and a unit test pins this.

**Concision is the weak point, as in M6.** Both runs used all 12 slots, for 1,027-1,036
words, against a prompt asking for six to ten on an ordinary week. The fixture's week is
deliberately heavy (10 MUST stories), and no gate measures length. This is recorded for
M8.

## Integration smoke

One small live run through the real pipeline (2026-09-26, 16:41-16:49 UTC) proved the
path:

```text
real verified runs → scratch ledger → weekly assembler → Sol → validation → Markdown
```

It was not a seven-day crawl; M8 does that.

**The intelligence pipeline.** Three runs of `python -m daily_digest.verification.smoke
--max-candidates 4 --apply-to <one scratch ledger>`, one per domain:

| Domain | Verdicts |
|---|---|
| Shipping & Maritime | 3 STALE: recycled Maersk routing coverage |
| Competitors & Infrastructure | 1 STALE; 1 NEW, report-eligible, not tracked (AD Ports Group and Etihad Rail freight link to Fujairah Terminals) |
| Macroeconomic & Trade | 1 STALE; 1 MONITOR, report-eligible, tracked (Saudi July 2026 trade surplus, with a recorded conflict on its release stage); 1 MONITOR, not report-eligible, tracked (Oman Q2 2026 GDP) |

The plans were applied to the scratch ledger only, and it ended with two stories.

**The weekly step.** `python -m daily_digest.reporting.weekly --run-dir <3 runs>
--ledger-dir <scratch> --window-end 2026-09-27T00:00:00+04:00`.
- **Assembly:** 8 verified developments were in the window.
  - The 5 STALE were excluded as `DECISION_NOT_REPORTABLE`.
  - The Oman MONITOR was excluded as `NOT_REPORT_ELIGIBLE`, and its story recorded as
    `NO_REPORTABLE_DEVELOPMENT`.
  - Two stories were offered: the untracked NEW to New Developments, and the tracked
    open MONITOR to Watch Ahead.
- **Writer:** one call, 4,049 input and 1,288 output tokens (882 reasoning), 16.4 s,
  valid on the first attempt.
- **Output:** two items, two bullets, 236 words, `digests/weekly/2026-09-27/dig_…/`
  (gitignored).
  - The Watch Ahead item reads "reported at $3.8bn; GASTAT confirmation awaited … The
    surplus figure and its release stage remain unconfirmed".
  - That is the verifier's recorded stage conflict, surfaced without being parsed. M6's
    smoke had noted the Daily Digest did not surface a conflict of this kind.
- **Adjudication:** every number (3.8bn, 67.4%, 71.0%) and statement is in the bundle.
  0 unsupported claims.

**The canonical `state/story_ledger.jsonl` checksum is identical before and after the
smoke.**

## Source conflicts (brief point 29)

`VerifiedEvent.evidence_conflicts` is a list, so whether verification recorded a
conflict is deterministic. Each entry, though, is verifier prose. There is no structured
record of which fact or which sources disagree.
- **What M7 does.** It passes the recorded entries verbatim in the bundle, with a rule
  not to state a disputed fact as settled. It parses nothing.
- **Recorded for M8.** A structured conflict record (fact, values, sources) would let a
  report flag a known conflict deterministically. It belongs to verification, not to
  reporting.

## Regression

- **Checks.** The full suite passes (`pytest`, 2,058 tests, 100% coverage), as do
  `ruff check`, `ruff format --check` and strict `mypy`.
- **M6 unchanged.** Private helpers in `reporting/assembler.py`, `context.py`,
  `validation.py` and `writer.py` became public for reuse; these are renames only.
  `DailyDigestWriter` now calls the shared `call_writer`. Every Daily Digest test passes
  unmodified.
- **Other code.** No collection, extraction, verification, consolidation, preflight,
  shortlist, evidence, alias or ledger code changed. `tests/golden/` is unchanged.
- **Configuration.** `reporting.weekly` was added, and `weekly_writer` was pinned from
  its placeholder to `gpt-6-sol`. Two config tests were updated, and one architecture
  test now covers both writers and the weekly ledger read.
- **Canonical ledger.** `state/story_ledger.jsonl` is byte-identical before and after
  every run. The test session guard, the evaluation and the smoke read or use scratch
  ledgers only.

## Limitations

- **Status is not moved** (ADR-0026). M7 reads the state from milestones, and adds no
  status lifecycle.
- **Grounding is literal.** It cannot see a comparative word ("longer") or a number
  written in words. The prompt rule and manual adjudication cover these.
- **Carry-forward depends on the caller.** It needs the earlier runs to be supplied, and
  M9 must keep run artefacts for the lookback it wants.
- **Concision.** The heavy week filled the 12-item cap (above).
- **Source conflicts are prose.** M7 passes them on and does not structure them.
- **Operational backlog, for M9 at the latest.** `OpenAIProvider` treats an exhausted
  credit balance (HTTP 429 `insufficient_quota`) as a retryable rate limit. It was not
  changed here (`BUILD_BRIEF.md`, Milestone 9).

## Verdict

**Every M7 gate passes on the calibrated run**, deterministic and editorial, within the
one calibration round. **M7 can close.** M8, End-to-End Digest Evaluation, is next.
