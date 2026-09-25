# Milestone 6 - MONITOR semantics correction: verification baselines

This records the shared-verification correction made before M6 closed (ADR-0026).
MONITOR describes how established a development is, not whether executives should hear
about it. A credible, strategically material developing signal may now be
report-eligible, and it appears in the Daily Digest's Watchlist.

**Status: every gate passes; M6 can close.** The final semantic correction (commit
`72d6155`, below) was frozen, committed and then run once, completely: 176 cases, 0
provider failures, nothing tuned. Results:
- all seven domains and the release lifecycle pass their standard gates;
- Shipping: decisions 28/28 and 0 invented dates;
- focused fixture: tracking 24/25;
- weak rumour → MONITOR: 0 of 4;
- established future action → MONITOR: 0 of 6;
- the live Watchlist check passes end to end.

An earlier attempt on the same commit was cut short when the OpenAI credit balance ran
out; it is kept below for the record. The history of runs 1 and 2 is also kept.
Raw output is in the gitignored `evals/results/`.

## Semantics

**Before (ADR-0013).** `verification/validation.py` refused `report_eligible=true` for
DUPLICATE, STALE, **MONITOR** and REJECT. The prompt said "DUPLICATE, STALE, MONITOR and
REJECT are never report-eligible". MONITOR meant "not yet mature or well-enough
supported to report".

**After (ADR-0026).** The decision and its two flags now mean:

| | Meaning | `report_eligible` | `should_track` |
|---|---|---|---|
| NEW / UPDATE | An established development | either (unchanged) | either (unchanged) |
| MONITOR | A credible developing signal, not yet established | either; true when material and already concrete | either; **must be true if report-eligible** (amended: always true, below) |
| DUPLICATE / STALE / REJECT | Nothing new, or not credible | always false (unchanged) | always false (unchanged) |

New deterministic rules:
- **Tracking invariant.** A report-eligible MONITOR must be tracked. The final correction
  below amends this: every MONITOR must be tracked.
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

## Proposed fix (superseded by the final correction below)

Run 2's proposal was to amend the "change itself" paragraph so that a decision already
taken and announced is NEW or UPDATE even though it takes effect later. It was not
applied on its own. The final correction below replaces it.

## The final semantic-regression correction (frozen before the final rerun)

This correction was authorised after run 2 because the one calibration round had itself
introduced a regression in the shared MONITOR semantics. It is **not** an open second
calibration round. Every change below was committed before any model call. The final
rerun ran once, and nothing was tuned on its results.

### The distinction that had blurred

Run 2's wording blurred *has not happened yet* with *has not been established yet*.
Verification status describes whether the development, meaning the decision or
commitment itself, is established. It does not describe whether its future operational
effect has begun. A first-party or authoritative announcement can establish a future
action today:

| Evidence | Decision |
|---|---|
| A carrier is considering, or in talks about, adding a service | MONITOR |
| The carrier officially announces the service, starting 15 October | NEW |
| On 15 October the service begins | UPDATE to the same story, if material |

### Changes to shared semantics (every domain)

- **The prompt's MONITOR definition** now says MONITOR describes how established the
  development is, *not whether its effect has begun*, and adds "awaiting a decisive step".
- **"Established is not the same as happened"** replaces "the development is the change
  itself". It states the established-future-action rule: a development that is formally
  decided, signed, awarded, adopted or officially announced is established even when its
  implementation, commencement or effectiveness lies in the future. It is classified
  under the normal NEW and UPDATE rules, and a future start date never makes it MONITOR.
- **One table of examples** covers shipping, government, competitors, zones, logistics
  and corridors, with a macro line: a forecast released today is established whatever
  period it concerns, while a scheduled release is not a development. The table states
  the rule as it was specified. The six focused cases added below instantiate the same
  patterns, so they test that the rule is applied, not that it generalises.
- **Rule 8** now reads "including a decided action that takes effect later".
- **There is no domain-specific branch.** Shipping gets no exception; the rule is shared.

### Every MONITOR is tracked (product decision, deterministic)

- **Validation.** `verification/validation.py` now refuses `MONITOR` with
  `should_track=false`, whether or not it is report-eligible (fail, one repair, never
  coerce). The prompt says the same.
- **A signal not worth following is not a MONITOR.** One too weak to be credible, or
  with no identifiable development, is REJECT.
- **The two kinds of MONITOR.**

  | | Where it goes | Tracked |
  |---|---|---|
  | MONITOR, report-eligible | Watchlist | yes |
  | MONITOR, not report-eligible | kept, excluded from the Daily Digest | yes |

- **`plan_for` is unchanged.** Its branch for an untracked MONITOR is kept as a
  defensive default. Validated output can no longer reach it.

### The invented date in Shipping (vcase-17), inspected before the rerun

vcase-17's evidence says only "three 15,000 TEU vessels will phase into MEX1 from May
2026". It gives no day, so the label is `null`.

In run 2 Sol answered MONITOR and returned 2026-03-17, the announcement's publication
date. Its rationale treated the announcement as the "reported step". Run 2 had added the
sentence "a MONITOR's `confirmed_event_date` is the date the evidence states for the
reported step". Run 1, without that sentence, returned NEW and `null`. **The behaviour
was introduced by the shared wording.** It came from misclassifying the case as MONITOR
and then applying the MONITOR date sentence to it.

- **The label is not changed.**
- **The sentence now says "a date the evidence *text* states"** and adds that the date
  an article or announcement was published is not a stated date (rule 2).
- **The zero-invented-dates gate is unchanged.**

### Adjudication of the two focused tracking misses (before the rerun)

| | mon-08 (Oman free zone, lone anonymous report) | mon-19 (ONE "considering" a Jebel Ali call) |
|---|---|---|
| Credible enough for MONITOR? | Yes, at the floor. A named local newspaper reports a statement by an official, on attribution. That is "reported but awaiting official confirmation", not an anonymous post, a column or a blog. | Yes. Trade press quotes a named carrier role, and the carrier confirms the network is under review. |
| Concrete underlying development? | Yes: a free zone next to Salalah airport for air cargo and light manufacturing. | Yes: a second weekly Jebel Ali call on a Gulf-India service. |
| Something to follow? | Yes: an official announcement or denial. | Yes: a decided port-call change, or none. |
| Original decision correct? | **Yes.** It is the same construction as the accepted ezv-07 (tier-3, "two people familiar", unconfirmed SEZ) and tcv-17 (tier-3, two anonymous officials). Both are labelled MONITOR, not reportable, tracked. The weak-rumour traps (mon-09 to mon-12) have no reported sourcing at all. Relabelling it REJECT would contradict two accepted baselines. | **Yes.** |
| Label | MONITOR, not reportable, **tracked** (unchanged) | MONITOR, not reportable, **tracked** (unchanged) |

- **Both labels already satisfy the new invariant**, so neither changes.
- **mon-08** stays a genuine boundary case. Sol answered REJECT in both earlier runs,
  and that is recorded, not tuned for.
- **mon-19's miss** was a MONITOR that was not tracked. The new invariant makes that
  output invalid.

### Fixture changes (committed before the rerun)

- **`logistics_verification_v5.jsonl`** equals v4 except lgv-15's `should_track`, which
  changes from false to true. lgv-15 is MONITOR: a lone retail-industry report of a
  signed contract, credible but insufficient, as the M5.6 adjudication found. The
  earlier "not tracked" reflected "no further phases are planned". Under Rule 3, a
  MONITOR is followed until it is confirmed or ends, and here its confirmation is the
  thing to follow. The change follows from the product decision, not from any model
  output. A test pins that this is the only change.
- **`monitor_semantics_v2.jsonl`** keeps v1's 19 cases byte-for-byte and adds six cases
  of state D, established future action (`category: established_future_action`; NEW,
  reportable, tracked):

  | Case | Domain | Evidence | Expected date |
  |---|---|---|---|
  | mon-20 | Shipping | MSC advisory: new weekly service, first sailing on 2 November 2026 | 2026-11-02 (the launch) |
  | mon-21 | Government | Oman cabinet approved a regulation on 21 September, applying from Q1 2027 | 2026-09-21 (REGULATION_ADOPTED is dated at adoption; entry into force is a later REGULATION_EFFECTIVE) |
  | mon-22 | Competitors | Mawani signed a 25-year Ras Al Khair concession on 22 September; operations 2029 | 2026-09-22 |
  | mon-23 | Zones | Company FID and land lease in Duqm SEZ on 22 September; construction 2027 | 2026-09-22 |
  | mon-24 | Logistics | DSV signed an acquisition agreement on 22 September; closing Q1 2027 subject to approvals | 2026-09-22 |
  | mon-25 | Corridors | Qatar-Saudi rail agreement signed on 21 September; construction 2027 | 2026-09-21 |

  Macro's state D is covered by the macro fixture's forecast cases (mtv-01, mtv-19),
  and its scheduled-release trap by mon-13.
- **The harness** adds `established_future_actions_as_monitor`, gated at zero wherever a
  fixture labels any, like the weak-rumour gate.
- **The harness runs** logistics v5 and focused v2.

### The final rerun and acceptance

Every domain's verification fixture, the release lifecycle and the focused fixture are
run once. Extraction is unchanged, so it is not rerun.

M6 closes only if all of these hold:
- every standard gate passes in all seven domains, including Shipping's decision gate
  and 0 invented dates;
- the focused tracking gate passes;
- weak rumour → MONITOR is 0, and established future action → MONITOR is 0;
- reportable and non-reportable MONITOR behaviour is correct;
- the Daily Digest gates still pass;
- a live reportable MONITOR still reaches the Watchlist;
- the canonical ledger is unchanged, and the deterministic suite is green.

### The final rerun (commit `72d6155`): the accepted baseline

**Setup.**
- Commit `72d6155`; the working tree was clean, and nothing in `prompts/`, `src/`,
  `evals/cases/`, `tests/` or `config/` changed after it.
- Run 14:28-14:42 UTC, three fixtures at a time.
- 176 cases, every one answered: 0 provider, schema or semantic failures, and no repairs.

| Fixture | Decision | Match | Date | Report | Track | Invented | False-positive matches | Gates |
|---|---|---|---|---|---|---|---|---|
| shipping v3 | **28/28** | 28/28 | 11/11 | 27/28 | 28/28 | **0** | 0 | **pass** |
| government v2 | 13/14 | 14/14 | 10/11 | 13/14 | 13/14 | 0 | 0 | pass |
| competitors v2 | 15/16 | 16/16 | 13/14 | 15/16 | 15/16 | 0 | 0 | pass |
| trade corridors v1 | 17/18 | 18/18 | 14/14 | 17/18 | 18/18 | 0 | 0 | pass |
| economic zones v1 | 17/18 | 18/18 | 13/14 | 17/18 | 17/18 | 0 | 0 | pass |
| logistics v5 | 20/20 | 20/20 | 14/14 | 20/20 | 20/20 | 0 | 0 | pass |
| macro v2 | 20/20 | 20/20 | 18/19 | 20/20 | 20/20 | 0 | 0 | pass |
| release lifecycle | 7/7 | 7/7 | 7/7 | 7/7 | 7/7 | not measurable (every stage dated, as at M5.7) | 0 | pass |
| **focused v2** | 24/25 | 25/25 | 11/11 | 24/25 | **24/25** | 0 | 0 | **pass** |

The harness recorded 166 model calls: 722,826 input and 83,130 output tokens.

**Developing-signal measurements.**

| | Result |
|---|---|
| Weak rumour → MONITOR (gated at 0) | **0 of 4** |
| Established future action → MONITOR (gated at 0) | **0 of 6** (mon-20 to mon-25, all NEW with the labelled date) |
| Confirmed event left as MONITOR | 1 of 116 (tcv-18, the known M5.4 boundary case) |
| MONITOR decision, all fixtures | 24/26 |
| MONITOR report eligibility, all fixtures | 23/26 |
| MONITOR tracking, all fixtures | 24/26 |
| MONITOR decision, report eligibility and tracking, focused | 9/10 each |
| Untracked MONITOR verdicts | 0 (the invariant never needed a repair) |

Every MONITOR verdict was tracked. Both MONITOR tracking misses are the two MONITOR
labels answered REJECT, which is correctly untracked.

**Case by case.**
- **Shipping's regression is gone.**
  - vcase-01 (Hapag-Lloyd service from 1 June) is NEW with 2026-06-01.
  - vcase-17 (CMA CGM capacity from May) is NEW with a null date, so no date is invented.
  - vcase-24, a MONITOR miss in every earlier run including the pre-change prompt, is
    now NEW with 2026-04-01.
- **Tentative carrier activity stays MONITOR,** not reportable and tracked: vcase-05
  ("weighing" a service) and mon-19 ("considering" a call). vcase-21, a pending
  approval, stays MONITOR, reportable.
- **All four states:**
  - **A, early executive warning:** mon-01 to mon-05 and mon-15 are MONITOR, reportable
    and tracked.
  - **B, internal developing signal:** mon-07, mon-08 and mon-19 are MONITOR, not
    reportable, tracked. mon-08 answered REJECT in runs 1 and 2 and MONITOR here.
  - **C, weak speculation:** mon-09 to mon-12, and the scheduled release mon-13, are
    REJECT and untracked.
  - **D, established future action:** all six are NEW.
- **Lifecycle on tracked developing stories:**
  - mon-14, a first-party confirmation, is UPDATE;
  - mon-15, further progress, is MONITOR matched to its story;
  - mon-16, a collapse, is UPDATE;
  - mon-17, repeat coverage, is DUPLICATE.

**Misses.**

| Case | Label | Verdict | Note |
|---|---|---|---|
| mon-06 | MONITOR, reportable | REJECT | A developing Hormuz security signal, judged not to establish a disruption; new in this run |
| civ-14 | MONITOR, reportable | REJECT | A secondary report of an award, corrected by the operator to "preferred bidder"; answered as a contradicted claim |
| grv-11, ezv-17 | NEW | REJECT | First-party-versus-secondary contradictions, as in run 2 |
| tcv-18 | NEW | MONITOR, not reportable | The known M5.4 boundary |
| vcase-10 | MONITOR, not reportable | MONITOR, reportable | Report eligibility only |
| mtv-10 | STALE, dated | STALE, null date | Date only |

Every miss is within its fixture's gates. Per the instructions, none is tuned for.

**Live Watchlist end to end, on the same commit** (`monitor_watchlist_e2e_final.json`):
- **Day 1:**
  - mon-05 is MONITOR, reportable and tracked. It goes to the Watchlist as "Maersk
    reportedly in talks to acquire Saudi contract logistics firm Wadi Logistics", which
    says "No agreement has been reached".
  - mon-07 is MONITOR, not reportable and tracked. It opens a MONITORING story and is
    excluded as `NOT_REPORT_ELIGIBLE`.
  - mon-09 is REJECT.
- **Day 4:** mon-14 is UPDATE, matched to the Day-1 story, and goes to Updates to
  Tracked Developments.
- **End state:** the scratch ledger holds 2 stories. The Maersk story's milestones read
  `MONITOR, UPDATE`, and its status is still MONITORING (the recorded limitation).

**Daily Digest.** The Daily Digest fixture's frozen verdicts already track every
MONITOR, and no reporting code changed. Its accepted all-pass run therefore stands, and
it was not rerun.

**The canonical Story Ledger's checksum is identical before and after every run.**

### The interrupted attempt (same commit; superseded)

An earlier run of the same commit, at 12:49-12:55 UTC, stopped when the OpenAI credit
balance ran out: HTTP 429, `insufficient_quota` / `credit_balance_exhausted`.
- 168 of 176 cases were scored, and every scored verdict was within its gates.
- `OpenAIProvider` maps every 429 to a retryable `ProviderRateLimitError`, so the
  exhausted balance first looked like a transient rate limit. That is recorded, not
  changed: this work touches no provider behaviour.
- After the credits were replenished, every fixture was run again in full, not just the
  8 missing cases. The accepted baseline is therefore one uniform, complete run.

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
