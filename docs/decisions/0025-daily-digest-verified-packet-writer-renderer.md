# ADR-0025: The Daily Digest is written from a deterministic verified packet by a bounded writer, then validated and rendered by Python

- **Status:** Accepted
- **Date:** 2026-09-25
- **Milestone:** 6

## Context

Milestone 6 adds the first product output: the Daily Executive Digest for DP World GCC.
Until now every stage served the intelligence pipeline. That pipeline goes discovery, then
verification, then state. It decides what is true, current, new, a duplicate and worth
tracking, and it records that in the Story Ledger.

A report is a different kind of work: selection and wording. It is also where a fluent
model can undo the pipeline's discipline in several ways:
- introduce a story that never survived verification;
- re-judge a verdict;
- cite a source nobody checked;
- state a number or date that was never verified;
- work out a "difference" nobody published;
- repeat one development in two sections.

The architecture must make those failures impossible or detectable, not merely
discouraged.

Four facts from the existing code shaped the decision:

1. `VerifiedEvent` already carries `report_eligible` and `should_track`, judged
   separately. `verification/validation.py` forbids `report_eligible` on DUPLICATE,
   STALE, MONITOR and REJECT.
2. Run artefacts record verdicts (`verification_results.jsonl`), not the story a CREATE
   plan produced. `verification.mutations` records each verdict's milestone at exactly
   `verified_at`, with the verdict's decision.
3. `ledger.releases.release_history` already reconstructs a release story's
   expectations, outturns and exact per-measure comparisons (ADR-0024).
4. The canonical ledger must not change merely to demonstrate a milestone.

## Decision

**Two pipelines, one trust boundary.**

```text
Intelligence pipeline = discovery -> verification -> state   (M0-M5.7, unchanged)
Reporting pipeline    = verified state/change -> editorial synthesis -> report
```

The reporting layer (`daily_digest.reporting`) cannot bypass verification. It has no
search, extraction or verification imports, and it reads the ledger without writing it.
A test enforces this against the import graph.

**1. A deterministic input packet (`DailyDigestInput`).** Python assembles it from one
explicit reporting window's verdicts and a read-only ledger snapshot. There is no clock
in the core logic.
- **Window.** A development belongs to a digest when it was *verified* inside
  `[start, end)`. The timezone comes from configuration (`Asia/Dubai`). The digest date
  is the local date at the window's end.
- **Eligibility.** A development reaches the writer only if it is inside the window, is
  not REJECT, STALE or DUPLICATE, and is `report_eligible`. `should_track` alone is never
  enough. `DigestDevelopment` cannot even be constructed for an ineligible verdict.
  Exclusions are recorded with their reason and never sent to the model.
- **One story, one entry.** Developments of one story in the same window are one entry,
  so a story cannot appear twice in the body. The story link is an exact match on the
  mutation layer's own provenance: UPDATE via `canonical_event_id`, and a created story
  via `first_seen == verified_at`, the title and a milestone with the verdict's decision.
  An UPDATE naming a story the ledger does not hold fails loudly.
- **Section routing is Python's.** A macro NEW or UPDATE goes to Macro & Trade Pulse.
  Otherwise NEW goes to New Developments, UPDATE to Updates to Tracked Developments, and
  MONITOR to the Watchlist.
- **Bounded context.** An entry carries at most `max_prior_milestones` earlier milestones
  (the original and the most recent), never the whole history, and nothing recorded after
  the window. A release story carries `release_history`'s stages and
  comparisons. Comparisons are shown only when today's stage is the latest outturn.
- **Sources.** An entry offers the sources verification approved: those the verifier
  cited, or else the candidate's own. They are ranked first-party or official first,
  bounded, and given references (`E03-S1`). URLs never reach the model.

**2. A bounded writer with Structured Outputs (`DailyDigestDraft`).** Sol
(`config/models.yaml` `daily_writer`) makes one call per digest.
- **What it decides.** Only which entries earn space, and the wording: headline,
  development, why it matters, sources by reference, and summary bullets that reference
  body items. It records a selection rationale for each item and a reason for each
  omission. Every entry must be in the body or omitted.
- **What it cannot decide.** Section, URLs, ids beyond the given references, dates of the
  digest, or Markdown.
- **Bound references.** The schema binds every reference field to this packet's refs, so
  an unknown entry or invented source is structurally impossible.
- **Quiet days.** A day with no eligible entry is a fixed low-news text, with no model call.

**3. Deterministic validation: fail, never coerce (as ADR-0013).**
`reporting/validation.py` refuses a draft for any of these:
- an unknown or cross-entry reference;
- an entry in both the body and the omissions, or in neither;
- a duplicate body item;
- a summary bullet resting on a non-body item;
- exceeding a count or word cap;
- a URL or internal reference in prose;
- **any number or date not present in the facts supplied for that entry**
  (`reporting/grounding.py`).

The grounding rule makes a computed difference, a converted unit or a borrowed figure
from another entry a rejection, not a style issue. One bounded repair attempt follows.
Then the draft is a failure and nothing is published.

**4. Deterministic composition and rendering.** Python composes the validated `DailyDigest`:
- sections in a fixed order, the writer's order within each;
- sources resolved to URLs;
- per-item provenance (development, story, milestone, decision, verified time, evidence
  URLs);
- a `DigestRecord`;
- for a release, figure lines rendered from verified facts, setting only the same measure
  beside it.

The Markdown renderer owns all layout and leaves out empty sections. Artefacts
(`digest_input.json`, `daily_digest.json`, `daily_digest.md`) go to the gitignored
`digests/daily/<date>/<digest_id>/`. Nothing is committed, and the ledger is not written:
digest appearances are not recorded in M6.

## Consequences

- A digest item is traceable to its evidence and verdict. The writer cannot introduce,
  re-verify or re-route a development, and a wrong number or date blocks publication
  rather than reaching a reader.
- The grounding check is literal. Words for numbers and a bare month name are not checked.
  It is a floor, and the evaluation still scores key facts against labelled ground truth.
- The literal check can also refuse a correct but reworded figure: "AED 1.73 trillion"
  for "AED 1,730.5 billion". That costs a repair attempt, and the prompt says so. The
  constraint is deliberate: figures must stay as verified.
- **The Watchlist is unreachable from live runs today.** The verifier contract forbids
  `report_eligible` on MONITOR (point 1 above), so no validated MONITOR verdict can be
  eligible. The routing rule exists and is tested; the frozen fixture exercises it with
  one labelled MONITOR record that today's verifier could not produce. Making the
  Watchlist live means changing verification's contract. That needs its own decision
  and a re-run of every domain's verification baseline, so it is not done here.
- Plan-only runs work: a stage the ledger does not hold is today's stage. Its story
  context is then as the ledger stood.
- One writer call per digest. Cost and latency scale with the number of eligible entries,
  bounded by what a day's verification produces.

## Alternatives considered

- **Let the model write Markdown directly.** Rejected: layout, links and provenance would
  be unauditable, and a fabricated URL would be indistinguishable from a real one.
- **Let the model choose sections.** Rejected: routing is fully determined by decision and
  domain, and a model-chosen section would add a failure mode for no gain.
- **Send the whole ledger or every ACTIVE story.** Rejected: the current run says what
  changed, and the ledger only gives context. A dump of tracked stories is not a daily
  report, and it would let old items crowd out today's.
- **A numeric materiality or selection score.** Rejected, as in every earlier milestone:
  selection is an editorial judgement over a qualitative rubric, audited through recorded
  rationales and evaluated with fixed labels.
- **Trim or patch a non-compliant draft in code.** Rejected: silently fixing a draft would
  hide exactly the writer behaviour the evaluation must see (ADR-0013's reasoning).
- **Allow MONITOR to be report-eligible in verification now.** Rejected for M6: it changes
  upstream verification semantics, which this milestone must not do.
