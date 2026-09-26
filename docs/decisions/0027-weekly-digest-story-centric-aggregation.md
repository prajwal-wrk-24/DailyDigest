# ADR-0027: The Weekly Digest aggregates verified developments by story, from the ledger, never from Daily Digests

- **Status:** Accepted
- **Date:** 2026-09-26
- **Milestone:** 7

## Context

Milestone 7 adds the second V1 reporting product, the Weekly Executive Digest:

```text
Daily Digest  = what materially changed today
Weekly Digest = how the most important stories evolved across the week
```

The obvious shortcut is to build the week from the seven Daily Digests. It is wrong for
three reasons:
- **The Daily Digest is space-constrained.** A report-eligible development may have
  been left out on a busy day because stronger items took the space. The week must still
  be able to select it.
- **Daily prose is a derived artefact.** It has already been selected and worded.
  Summarising it would compound the writer's choices and lose provenance.
- **A day sees events, and a week must see stories.** A story that gained a MONITOR on
  Monday and two UPDATEs later in the week is one development, told once.

The original brief also asked for "one weekly gap search". A search inside a reporting
step would reintroduce unverified content into a report, which ADR-0025 forbids.

Five facts from the existing code shaped the decision:
1. `verification_results.jsonl` records every verdict of a run, eligible or not, with
   `report_eligible` and `should_track`.
2. `verification.mutations` records each applied verdict as a milestone at exactly
   `verified_at`, with the verdict's decision (the M6 provenance link).
3. **Verification never moves `StoryStatus`** (ADR-0026). A MONITOR confirmed or
   collapsed later still says MONITORING, so status cannot say whether a story is
   unresolved.
4. Ledger milestones do not record `report_eligible`. Only the verdict does.
5. `ledger.releases.release_history` already derives expectations, outturns and exact
   comparisons for a release story.

## Decision

**The Weekly Digest reuses ADR-0025's architecture one level up**:
- a deterministic packet;
- a bounded writer using Structured Outputs;
- fail-never-coerce validation with one repair;
- a Python-rendered report.

Its unit is the **story**.

```text
the week's verified developments (+ earlier runs, for carry-forward only)
        + read-only Story Ledger snapshot
        ↓
assemble_weekly_input     (Python: window, aggregation, state, bounds, routing)
        ↓
WeeklyDigestInput: one WeeklyStoryBundle per story
        ↓
WeeklyDigestWriter        (weekly_writer stage, refs bound to the packet)
        ↓
weekly_draft_conflicts    (one bounded repair)
        ↓
compose + render          (Python: sections, links, figure lines, carry-forward note)
```

1. **Sources of truth.** The packet is built only from verified developments and the
   ledger. The weekly package imports no Daily Digest packet, draft, digest, renderer or
   artefact, and a test enforces that. The assembler's signature has no digest
   parameter, and a regression test checks that a development the Daily Digest omitted
   for space is still a weekly candidate. **There is no weekly search.**
2. **Window.** It is an explicit `ReportingWindow` (`Asia/Dubai`). A development belongs
   to the week when it was *verified* inside `[start, end)`. Ledger history recorded
   after the window is ignored. The CLI defaults the start to seven days before the
   explicit end. Nothing reads the clock, and M9 chooses the production run time.
3. **Aggregation.** Every in-window verdict on one story joins one bundle, linked by
   the M6 provenance rules (`canonical_event_id`, or a created story's exact
   `first_seen`, title and milestone).
   - A story is a **writer candidate** when at least one of its developments this week
     is report-eligible and not REJECT, STALE or DUPLICATE. Only those developments are
     the item's news.
   - Its other verified milestones this week (a non-reportable MONITOR, say) are
     **context only**, marked as such, and never an item of their own.
   - A story whose only activity this week is non-reportable is recorded as
     `NO_REPORTABLE_DEVELOPMENT` and never offered.
   - An untracked reportable development is its own one-development bundle.
4. **State at the end of the week is the latest verified milestone, never
   `StoryStatus`.**
   - `StoryLifecycle.DEVELOPING` means the latest milestone is a MONITOR.
   - `ESTABLISHED` means it is NEW or UPDATE.
   - An UPDATE may confirm, advance, delay, cancel or end a story, and the writer is told
     so. Status is not even shown to it.
   - `open_signal` is true when a report-eligible MONITOR follows the last NEW or UPDATE.

   M7 adds no status lifecycle.
5. **Bounded history.**
   - Before the window, at most `max_prior_milestones` (2): the origin, and where the
     story stood when the week began.
   - Inside it, at most `max_week_milestones` (6). The first and the last are always
     kept, then every change of decision, then reportable steps.
   - Counts of what was left out stay in the packet, and are described to the writer in
     words.
6. **Routing** (`route_weekly_section`), in this order:

   | Condition | Section |
   |---|---|
   | an open report-eligible developing signal, or a carry-forward | Watch Ahead |
   | a macro release story | Macro & Trade Weekly Pulse |
   | first seen this week (including MONITOR then confirmed this week) | New Developments |
   | tracked before the week | Story Progression |

   The bundle model refuses Watch Ahead without an open signal. Packet validation
   recomputes each route.
7. **Carry-forward, by eligibility, never by Daily appearance.** A story can be carried
   forward from before the week only when all of the following hold:
   - a report-eligible MONITOR verified before the week, from a run the caller supplied;
   - that verdict produced a milestone on the story;
   - the story's latest milestone at the window's end is still a MONITOR, with no NEW or
     UPDATE after that verdict;
   - nothing reportable on the story this week.

   Such a story is offered to Watch Ahead marked `carry_forward`, with the date it last
   changed. Python renders the carry-forward note. No age threshold is imposed, because
   no evaluation asked for one. The writer omits unchanged lower-value signals, and the
   cap is 3.
8. **Macro.** A bundle's release context comes from `release_history` at the window's
   end:
   - every stage, marked by whether it came this week;
   - each institution's original and latest forecast, paired by issuer;
   - exact comparisons, only when the latest outturn came this week.

   Python renders one figure line per measure stated this week. Another reference period
   is another story.
9. **The writer only selects and words.** `WeeklyDigestDraft` has body items (headline,
   what changed, why it matters, source refs, rationale), 3-5 summary bullets citing body
   stories, and an omission reason for every story left out. It has no section, URL,
   story id, date or Markdown.
10. **Validation** reuses M6's grounding. Every number and date must appear in that
    story's block or the reporting period; for a bullet, in the blocks of the stories it
    cites. Validation also refuses:
    - bad references, duplicates, orphans and cap breaches;
    - a Watch Ahead headline or what-changed without status language;
    - a URL or an internal reference in prose.
11. **Reporting context.** A small static block in the prompt names the areas the reader
    follows. It is taken from the brief's product objective and asserts nothing about
    DP World's operations. The prompt forbids any new premise about DP World, and any
    comparison with an earlier state that the bundle does not supply.
12. **Source conflicts.** `VerifiedEvent.evidence_conflicts` is a structured *list*,
    but each entry is verifier prose. The bundle passes the recorded entries verbatim,
    with a rule not to state a disputed fact as settled. Nothing parses them. Detecting
    *which* fact conflicts is recorded for M8.
13. **Model.** `weekly_writer` is `gpt-6-sol` with high reasoning effort, through the
    shared `OpenAIProvider`, with no new provider.

## Consequences

- One story is at most one body item, whatever its milestones or coverage volume.
  Sources are ranked and capped, and coverage is never counted.
- A developing story that was confirmed or collapsed leaves Watch Ahead as soon as its
  UPDATE is verified, even though its status still reads MONITORING.
- The week can select what the days could not. It also cannot inherit a Daily Digest
  error, because it never reads one.
- Weekly reporting depends on the week's run artefacts being available. M9 must keep
  them for at least the lookback it wants for carry-forward.
- A verified development whose plan the ledger snapshot lacks still appears on the
  timeline, without a milestone id. Its release stage is shown, but it is never compared,
  because comparisons are the ledger's.
- Limitations carried forward:
  - status is not moved (ADR-0026);
  - conflicts are passed as verifier prose;
  - grounding is literal;
  - an unsupported comparative ("longer") is caught only by the prompt and manual
    adjudication (M7 evaluation).
