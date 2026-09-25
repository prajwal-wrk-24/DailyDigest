# ADR-0026: Verification status and reporting eligibility are orthogonal; a credible developing signal may be reported

- **Status:** Accepted
- **Date:** 2026-09-25
- **Milestone:** 6 (a correction to the shared verification contract, made before M6 closed)
- **Amends:** ADR-0013's decision-to-eligibility table; ADR-0025's recorded Watchlist limitation
- **Amended:** 2026-09-25, before M6 closed (see "Amendment: established is not the same
  as happened; every MONITOR is tracked")

## Context

Until now, verification treated MONITOR as never reportable. This rule was set in
ADR-0013 and enforced in `verification/validation.py`:

```text
DUPLICATE, STALE, MONITOR, REJECT  ->  report_eligible must be false
```

Building the Daily Digest (ADR-0025) exposed the product consequence. An executive heard
about a development only once it was fully established. Credible, strategically material
signals were tracked silently, and executives never saw them:
- negotiations before a deal;
- a published draft rule before adoption;
- a tender before award;
- an acquisition before signing;
- a disruption whose facts are still emerging.

The Digest's Watchlist, specified for exactly these signals, could never fire.

That is a conflation. MONITOR answers *how established the development is*.
`report_eligible` answers *whether executives should know about it now*. They are
different questions, just as `report_eligible` and `should_track` already were
(ADR-0013).

Implementing the change surfaced a latent defect in the mutation layer. `plan_for` turned
every tracked MONITOR into a CREATE, even when the verifier matched it to a story already
tracked. A developing story that received further developing news would split into a
second story. That was rare while MONITOR was a quiet backwater; it becomes common once
developing signals are followed and reported.

## Decision

**Verification status and reporting eligibility are orthogonal.**

- **MONITOR** is a credible developing signal whose outcome is not yet sufficiently
  established: a specific, identifiable development that is proposed, under
  negotiation, tendered but not awarded, reported but awaiting first-party or official
  confirmation, or still unfolding. A MONITOR may be report-eligible when its strategic
  materiality makes early executive awareness valuable.
- **The development is the change itself** (the rule adopted, the concession awarded, the
  acquisition agreed, the service opened). A formal step towards it is a developing
  signal (MONITOR), not NEW, however official its source. Formal steps include a
  published draft, a tender, a filing, a preferred-bidder designation, or talks confirmed
  by a party. NEW and UPDATE are for established developments.
- **MONITOR is not a soft landing.** These are REJECT, unchanged:
  - unsupported rumour;
  - uncorroborated speculation;
  - commentary;
  - weak inference;
  - an article with no identifiable development;
  - a scheduled event that has not yet happened, such as an upcoming statistical
    release.
- **When a MONITOR is report-eligible.** Two things must hold. The development would be
  reportable under the domain's materiality guidance if it happened. And the signal is
  already concrete: an official or first-party statement, a formal step, or specific
  reporting by an established outlet. An early internal step, a lone low-tier or
  anonymous report, or a signal of limited materiality stays not report-eligible, and may
  still be tracked.
- **Unchanged:** NEW and UPDATE semantics; DUPLICATE, STALE and REJECT are never
  report-eligible or tracked.

**Two deterministic invariants** (`verification/validation.py`, fail and repair once,
never coerce):

1. **Every MONITOR is tracked** (`should_track` true), whether or not it is
   report-eligible (as amended; originally only a report-eligible MONITOR). A developing
   signal is followed until it is confirmed or ends, so the outcome attaches to the same
   story rather than arriving later as an unrelated NEW.
2. **A MONITOR matched to a supplied story must carry `material_change`.** Repeated
   coverage of the same signal is DUPLICATE.

**One mutation change** (`verification/mutations.py`). A MONITOR matched to a tracked
story extends that story (an UPDATE plan: milestone appended, decision MONITOR, status
untouched). It never opens a second one. An unmatched tracked MONITOR still opens a
MONITORING story. The release rule counts only an unmatched MONITOR as opening a story.

**The lifecycle of a developing story** (verifier prompt):

| Later evidence about a tracked developing story | Decision | Ledger effect | Daily Digest |
|---|---|---|---|
| The change itself is now established | UPDATE | milestone on the same story | Updates to Tracked Developments |
| Material progress, still unconfirmed | MONITOR with the story's id | milestone on the same story | Watchlist (if report-eligible) |
| It will not proceed | UPDATE, stating so | milestone on the same story | Updates to Tracked Developments |
| Nothing new | DUPLICATE | none | nothing |

The history keeps each milestone's decision. The story's first milestone therefore
records that it began as a developing signal, and the Digest shows that to the writer as
context.

**The Daily Digest keeps its contract** (ADR-0025). Eligibility is `report_eligible AND
decision not in {REJECT, STALE, DUPLICATE}`, so NEW, UPDATE and MONITOR may all enter. An
entry made of MONITOR developments goes to the Watchlist, capped at 3, and never to New
Developments.

A report-eligible MONITOR is presented as developing, unconfirmed intelligence:
- the writer is told its evidentiary status;
- validation refuses a Watchlist item whose headline or development carries no status
  language ("reported", "proposed", "in talks", "awaiting approval" and so on).

## Consequences

- The Watchlist is production-reachable. Executives see credible, material developments
  while they develop, marked as such. Later confirmation, progress or collapse attaches
  to the same story.
- **Recorded limitation: status is not moved by verification.** When a developing story
  is confirmed or collapses, its status stays MONITORING. ADR-0013 deliberately left
  status transitions out of the verification milestone. Milestone history and the
  current summary are correct. But a status-based query ("unresolved developing
  stories", as M7's weekly Watchlist will want) would include confirmed and abandoned
  stories.
  - The ledger already allows MONITORING → ACTIVE and → CLOSED.
  - What is missing is a deterministic, evidence-based rule for when verification may
    apply them. That rule is a decision in its own right, and it is proposed for M7 or
    M8 rather than improvised here.
- The verifier prompt is shared, so every domain's baseline was re-run against the
  changed prompt, and relabelled cases were adjudicated and frozen before any rerun. The
  results are in `docs/evaluations/milestone_6_monitor_semantics.md`.
- MONITOR judgements carry an extra editorial burden. The reporting rationale must say
  why the evidence is not yet sufficient, why the signal matters now, and what would
  settle it. It must not predict the outcome.

## Amendment: established is not the same as happened; every MONITOR is tracked

The first calibration of this change wrote "the development is the change itself: … the
facility or service opened". Sol read it as "not yet happened means not yet
established". It then answered MONITOR for a carrier's own announcement of a new service
with a start date, and for a committed capacity deployment. For the second, it also
dated the announcement, which invented a date. The regression was in shared semantics,
so the correction is shared too. There is no domain exception.

**The rules. Future sessions must not regress to "MONITOR = never report" or to "a
future implementation date = MONITOR".**

1. **MONITOR means the underlying development is still unestablished**, not merely that
   its implementation lies in the future. It is proposed, under discussion, tendered,
   awaiting a decisive step, or reported but unconfirmed. A formal step towards a
   decision is MONITOR: a draft, a tender, a shortlist, an application, a preferred
   bidder, or confirmed talks.
2. **A future action that is formally decided, signed, awarded, adopted or officially
   announced is established.** Classify it under the normal NEW and UPDATE rules, and
   respect each domain's event-stage taxonomy. For example, a regulation adopted today
   that applies next quarter is REGULATION_ADOPTED, dated at adoption, and its entry
   into force is a later REGULATION_EFFECTIVE milestone. A signed acquisition awaiting
   closing is established, and completion is a later milestone. An official forecast
   released today is an established INDICATOR_FORECAST, even though it concerns a future
   period. A scheduled statistical release is not a development at all.
3. **Every MONITOR is tracked.** This is deterministic: validation refuses
   `MONITOR` with `should_track=false`. A signal too weak or immaterial to be worth
   following is not a MONITOR; it is REJECT.
4. **Reporting eligibility stays independent.** Only a strategically material MONITOR
   that needs early executive awareness is report-eligible and reaches the Daily
   Digest's Watchlist. The rest are tracked internally and not reported.
5. **Weak speculation stays REJECT.** Importance does not make it MONITOR: an important
   topic does not raise weak evidence to a developing signal.

| State | Decision | `report_eligible` | `should_track` | Daily Digest |
|---|---|---|---|---|
| A. Early executive warning: credible, developing, strategically material | MONITOR | true | true | Watchlist |
| B. Internal developing signal: credible, developing, worth following, not yet executive material | MONITOR | false | true | excluded, still tracked |
| C. Weak speculation | REJECT | false | false | excluded |
| D. Established future action: announced today, taking effect later | NEW or UPDATE | per materiality | per materiality | New Developments or Updates |

**Status transitions remain a design constraint for M7.** Verification still does not
move `StoryStatus`. A developing story that is later confirmed or collapses keeps
`MONITORING` until a deterministic transition rule is decided. Until one is implemented:
- M7, and any other consumer, must not read `StoryStatus.MONITORING` as "still
  unresolved";
- weekly reporting takes lifecycle context from the latest verified milestone, its
  decision, and the story's history, which are authoritative;
- status is never inferred from prose.

Whether a small status-transition milestone should come before M7 is decided
separately.

The frozen correction, its adjudications and the final rerun are recorded in
`docs/evaluations/milestone_6_monitor_semantics.md`.

## Alternatives considered

- **MONITOR ⇒ report_eligible.** Rejected: a credible but minor or very early signal
  should be retained without being reported, so the two stay independent judgements.
- **A new decision value (e.g. DEVELOPING).** Rejected: MONITOR already means exactly
  this. A seventh decision would ripple through every schema, fixture and ledger record
  for no gain.
- **Route developing news on a tracked story through UPDATE.** Rejected: UPDATE means an
  established development and routes to Updates, so an unconfirmed step would read as
  confirmed.
- **Forbid a MONITOR from matching a story.** Rejected: that forces progress on a
  developing story into UPDATE (the same misreading) or DUPLICATE (losing the progress).
- **Automatic status promotion or closure in this change.** Deferred, as recorded above:
  it needs its own rule and evaluation, not a side effect of a semantic correction.
- **A Shipping-only rule that an announced future service is NEW.** Rejected. The
  confusion between "established" and "happened" is shared. A domain branch would leave
  the same misreading in place for awards, adoptions, investments and acquisitions.
- **Allow an untracked MONITOR.** Rejected by product decision. A signal not worth
  following is not a developing signal; it is REJECT.
