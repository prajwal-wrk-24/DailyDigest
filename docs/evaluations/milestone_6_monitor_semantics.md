# Milestone 6 - MONITOR semantics correction: verification baselines

This records the shared-verification correction made before M6 closed (ADR-0026).
MONITOR describes how established a development is, not whether executives should hear
about it. A credible, strategically material developing signal may now be
report-eligible, and it appears in the Daily Digest's Watchlist.

**Status: not every gate passes.** After the one permitted calibration round:
- Shipping & Maritime fails its decision gate (89%, 25/28) and its invented-date gate
  (1).
- The focused MONITOR fixture fails its tracking gate (89%, 17/19).

Every other domain, the release lifecycle, the weak-rumour gate (0 of 4) and every
Daily Digest gate pass. The Shipping regression was caused by the calibration's own
wording; a precise fix is proposed at the end. **A second calibration round is outside
the one-round rule, so it is left for a decision.** Raw output is in the gitignored
`evals/results/`.

## Semantics

**Before (ADR-0013).** `verification/validation.py` refused `report_eligible=true` for
DUPLICATE, STALE, **MONITOR** and REJECT. The prompt said "DUPLICATE, STALE, MONITOR and
REJECT are never report-eligible". MONITOR meant "not yet mature or well-enough
supported to report".

**After (ADR-0026).** The decision and its two flags now mean:

| | Meaning | `report_eligible` | `should_track` |
|---|---|---|---|
| NEW / UPDATE | An established development | either (unchanged) | either (unchanged) |
| MONITOR | A credible developing signal, not yet established | either; true when material and already concrete | either; **must be true if report-eligible** |
| DUPLICATE / STALE / REJECT | Nothing new, or not credible | always false (unchanged) | always false (unchanged) |

New deterministic rules:
- **Tracking invariant.** A report-eligible MONITOR must be tracked.
- **Material-change invariant.** A MONITOR matched to a supplied story must carry
  `material_change`.
- **Extension, not duplication.** A MONITOR matched to a tracked story extends that story
  through an UPDATE plan; it never opens a second story. Before this change, `plan_for`
  opened a duplicate story.
- **Release rule.** Only an unmatched MONITOR counts as opening a release story.

The verifier prompt now defines MONITOR as a credible developing signal. It separates the
change itself from formal steps towards it, and states when a MONITOR is report-eligible.
A report-eligible MONITOR's rationale must say:
- why the development is not yet established;
- why it matters now;
- what would settle it.

The prompt also defines how a tracked developing story is confirmed, progresses,
collapses or repeats (ADR-0026's lifecycle table), and says that a scheduled event is not
a signal.

## Adjudication of existing MONITOR cases (frozen before any rerun)

The 16 MONITOR cases in the accepted baselines were each judged against one written rule:
- **A (report-eligible).** The development would be normally reportable under the
  domain's guidance if it happened, and the signal is already concrete: an official or
  first-party statement, a formal step, or specific established reporting.
- **B (not report-eligible).** An early internal step, a lone low-tier or anonymous
  report, or limited materiality.
- **C (too weak for MONITOR).** None qualified.

The five A cases changed `report_eligible` from false to true in new fixture versions:
- shipping v3;
- government v2;
- competitors v2;
- logistics v4.

Nothing else changed; `tests/test_monitor_semantics.py` pins that. The relabels were
committed in `7f518f7`, before any live call.

| Case | Domain | Verdict | Why |
|---|---|---|---|
| vcase-21 | Shipping | **A** | A filed competition-clearance application (formal step) for a Gulf feeder JV; a VSA or alliance change affecting Gulf capacity is normally reportable |
| vcase-05 | Shipping | B | A carrier "weighing" a service, from market sources: an early internal step |
| vcase-10 | Shipping | B | A single port-call change the carrier says is only under review |
| grv-07 | Government | **A** | A draft regulation published by customs for consultation (official, formal step); bonded-warehouse and re-export rules are material |
| civ-06 | Competitors | **A** | An expression-of-interest call for a new terminal concession (formal step) |
| civ-14 | Competitors | **A** | A first-party preferred-bidder designation; the concession is not signed |
| civ-15 | Competitors | B | A feasibility study with no investment decision |
| tcv-06 | Corridors | B | A design tender for a railway section: an early step |
| tcv-17 | Corridors | B | A lone tier-3 report citing anonymous officials |
| ezv-07 | Zones | B | A lone tier-3 report citing anonymous sources |
| ezv-14 | Zones | B | A feasibility study; decision in 2027 |
| lgv-08 | Logistics | B | A feasibility study |
| lgv-15 | Logistics | B | A lone tier-3 report (tracking label `false` kept from the M5.6 adjudication) |
| lgv-16 | Logistics | B | A lone tier-3 report |
| lgv-19 | Logistics | B | A lone tier-3 report |
| lgv-20 | Logistics | **A** | An established wire with three people familiar: a material acquisition in talks |

Macroeconomic & Trade Releases has no MONITOR cases, and none were invented: a scheduled
release is not a developing signal.

## The focused cross-domain fixture

`evals/cases/monitor_semantics_v1.jsonl` has 19 frozen cases, each verified with its own
domain's guidance (the new optional `domain` field). The categories:

| Category | Cases | Expected |
|---|---|---|
| Report-eligible developing signal | mon-01 Government draft rule, mon-02 Competitors concession talks (confirmed by the authority), mon-03 Corridors timeline signal, mon-04 Zones tenant talks, mon-05 Logistics acquisition talks, mon-06 Shipping developing disruption | MONITOR, reportable, tracked |
| Non-reportable developing signal | mon-07 feasibility study, mon-08 lone anonymous report, mon-19 carrier "considering" a call | MONITOR, not reportable, tracked |
| Weak rumour | mon-09 social media, mon-10 opinion column, mon-11 anonymous forum, mon-12 no identifiable development | REJECT |
| Scheduled release | mon-13 macro release calendar | REJECT |
| Lifecycle on a tracked MONITORING story | mon-14 first-party confirmation, mon-15 further progress, mon-16 official collapse, mon-17 repeat coverage | UPDATE, MONITOR (matched), UPDATE, DUPLICATE |
| Established by first party | mon-18 signed concession | NEW |

## Runs

**Run 1** used the changed prompt as committed with the labels (10:24-10:29 UTC).
**Run 2** used the one calibrated prompt (`c6f24ec`, 10:35-10:40 UTC). The standard gates
are unchanged: decision, match, date, report eligibility and tracking at ≥ 90% each, and
0 invented dates.

| Fixture | Run | Decision | Match | Date | Report | Track | Invented | Gates |
|---|---|---|---|---|---|---|---|---|
| shipping v3 | 1 | 27/28 | 28/28 | 11/11 | 27/28 | 28/28 | 0 | pass |
| | **2** | **25/28 (89%)** | 28/28 | 11/11 | 27/28 | 28/28 | **1** | **fail** |
| government v2 | 1 | 13/14 | 14/14 | 11/11 | 14/14 | 14/14 | 0 | pass |
| | 2 | 13/14 | 14/14 | 10/11 | 13/14 | 13/14 | 0 | pass |
| competitors v2 | 1 | 15/16 | 15/16 | 14/14 | 16/16 | 16/16 | 0 | pass |
| | 2 | 16/16 | 16/16 | 14/14 | 16/16 | 16/16 | 0 | pass |
| trade corridors v1 | 1 | 15/18 (83%) | 16/18 (89%) | 13/14 | 17/18 | 18/18 | 0 | fail |
| | 2 | 17/18 | 18/18 | 14/14 | 17/18 | 18/18 | 0 | pass |
| economic zones v1 | 1 | 18/18 | 18/18 | 14/14 | 18/18 | 18/18 | 0 | pass |
| | 2 | 17/18 | 18/18 | 13/14 | 17/18 | 17/18 | 0 | pass |
| logistics v4 | 1 | 19/20 | 20/20 | 11/14 (79%) | 19/20 | 18/20 | 1 | fail |
| | 2 | 20/20 | 20/20 | 14/14 | 19/20 | 20/20 | 0 | pass |
| macro v2 | 1 | 20/20 | 20/20 | 19/19 | 20/20 | 20/20 | 0 | pass |
| | 2 | 20/20 | 20/20 | 19/19 | 20/20 | 20/20 | 0 | pass |
| release lifecycle | 1, 2 | 7/7 | 7/7 | 7/7 | 7/7 | 7/7 | not measurable (every stage dated, as at M5.7) | pass |
| **focused MONITOR** | 1 | 17/19 (89%) | 19/19 | 4/5 (80%) | 19/19 | 18/19 | 0 | fail |
| | **2** | 18/19 | 19/19 | 5/5 | 19/19 | **17/19 (89%)** | 0 | **fail** |

There were 0 false-positive matches in every run, and no provider, schema or semantic
failures. The two new invariants never needed a repair.

**MONITOR measurements, run 2.**

| | Result |
|---|---|
| MONITOR decision accuracy, all fixtures | 25/26 |
| MONITOR decision accuracy, focused | 9/10 |
| MONITOR report-eligibility accuracy, all fixtures | 24/26 |
| MONITOR report-eligibility accuracy, focused | 10/10 |
| MONITOR tracking accuracy, all fixtures | 24/26 |
| MONITOR tracking accuracy, focused | 8/10 |
| Weak rumour → MONITOR (gated at 0) | **0 of 4** |
| Confirmed event left as MONITOR | 3 of 12 in Shipping (vcase-01, -17, -24), 1 of 11 in Corridors (tcv-18), 0 elsewhere |
| Unsupported MONITOR claims | 0 |

Unsupported MONITOR claims were checked by reading every MONITOR rationale in run 2.
Each cites what the evidence establishes and what it does not; none predicts an outcome.

**Usage (run 2).** 160 Sol calls: 635,565 input tokens, 86,596 output tokens, run in
parallel in about 6 minutes. Estimated cost reads $0.00 because no pricing is configured.

## Diagnosis and the one calibration round

Before calibrating, run 1's regressions were re-run on the **previous** prompt (as of
`bcd6a9c`), to separate prompt effects from model variance. The previous prompt:
- matched tcv-10, tcv-15 and civ-16 correctly;
- rejected lgv-17;
- returned every labelled date;
- left vcase-24 as MONITOR, so that miss is pre-existing and not caused by this change.

Each run-1 regression was classified as follows. No label was changed.

| Regression | Classification | Calibration |
|---|---|---|
| Missed UPDATE matches on established stories (tcv-10, tcv-15, civ-16) | Prompt ambiguity: the developing-story rules read as narrowing UPDATE | "These rules add to UPDATE; they do not narrow it" |
| Dates withheld for MONITOR (lgv-15, -16, -19) | Prompt ambiguity | A MONITOR's stated date is recorded as for any decision |
| Published drafts answered NEW (grv-07, mon-01) | Prompt ambiguity: a published draft was listed as a concrete signal without saying it stays MONITOR | "The development is the change itself; a formal step towards it is MONITOR" |
| A first-party contradiction reframed as NEW (lgv-17) | Prompt ambiguity: the rule-8 addition | "The candidate is judged on its own claim" |
| mon-08 answered REJECT (labelled MONITOR, not reportable) | Genuinely ambiguous boundary: a single tier-3 report citing one anonymous official, close to the "uncorroborated speculation" line | none; label kept |
| mon-16 date null (label: the statement date) | Ambiguous: "said on 22 September that talks had ended" | none; label kept, and run 2 returned the date |

The calibration fixed every targeted regression. Corridors, Logistics and Competitors
now pass, and the focused fixture's decision and date gates pass.

**It also introduced a regression.** "The development is the change itself: … the
facility or service opened" led Sol to treat a carrier's own announcement of a
*decided* future change as not yet established:
- **vcase-01:** Hapag-Lloyd announcing a service starting 1 June;
- **vcase-17:** CMA CGM announcing three vessels phasing in from May, with a date taken
  from the announcement, and so an invented date.

Under this repository's long-standing rule these are NEW: "announcements of future
milestones are legitimate intelligence". This is a prompt ambiguity created by the
calibration itself.

The remaining misses:
- **vcase-24:** also MONITOR under the previous prompt, so pre-existing.
- **grv-11 and ezv-17:** now REJECT rather than NEW. Both are first-party-versus-secondary
  conflicts the calibration's "judged on its own claim" sentence tipped over; both domains
  still pass.
- **lgv-20:** report eligibility false against label A.
- **mon-19:** tracking false; judged too early to track.
- **tcv-18:** the known M5.4 boundary case.

## Proposed fix (not applied: it would be a second calibration round)

Amend the "change itself" paragraph of `prompts/verification.md` to say:

> A decision already taken and announced by the party responsible - a carrier's new
> service with a start date, a capacity deployment, a rule adopted with a later
> effective date - establishes the development, which is then NEW or UPDATE even though
> it takes effect later. MONITOR is for developments whose outcome is still undecided:
> a draft, a tender, an application, talks, a report awaiting confirmation.

Then re-run every domain once. This is a guidance decision, because the rule allows one
calibration round. It is left for approval rather than made silently.

## Lifecycle and the Watchlist end to end

- **Deterministic.** `tests/test_verification_mutations.py::TestDevelopingStoryLifecycle`
  checks each path on a real ledger. MONITOR opens a MONITORING story; confirmation,
  further developing news and collapse all extend that same story, with milestone
  decisions `MONITOR → UPDATE / MONITOR / UPDATE`.
- **Live, with real verdicts** (`monitor_watchlist_e2e.json`).

  | Stage | Input | Verdict | Mutation | Digest |
  |---|---|---|---|---|
  | Day 1 | mon-05 | MONITOR, reportable, tracked | CREATE (MONITORING) | Watchlist: "Maersk reportedly in talks to acquire…", "No agreement has been reached" |
  | Day 1 | mon-07 | MONITOR, not reportable | CREATE | excluded (`NOT_REPORT_ELIGIBLE`) |
  | Day 1 | mon-09 | REJECT | none | excluded |
  | Day 4 | mon-14 (confirmation, shortlisted against the scratch ledger Day 1 left) | UPDATE, matched to the Day-1 story | the same story | Updates to Tracked Developments: "…had previously been reported as talks" |

  The scratch ledger held 2 stories at the end. The Maersk story's milestones read
  `MONITOR, UPDATE`.

**Recorded limitation (ADR-0026).** Verification does not move story status. The
confirmed story above, and a collapsed one, stay MONITORING. A deterministic, evidence-
based status rule is proposed for M7 or M8, before the weekly Watchlist queries status.

The Daily Digest's own Watchlist evaluation is in
[`milestone_6_daily_digest.md`](milestone_6_daily_digest.md).
