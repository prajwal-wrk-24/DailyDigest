# ADR-0012: An occurrence date may be unknown

- **Status:** Accepted
- **Date:** 2026-09-23
- **Milestone:** 4

## Context

`StoryEvent.event_date` and `StoryMilestone.occurred_on` were required. Milestone 4 is the
first stage that actually creates stories, and it immediately hit the consequence:
verification may judge a development worth tracking without the evidence establishing when
it happened or will happen. The ordinary case is a MONITORING story about a credible but
unconfirmed proposal - "carrier X is said to be weighing a new service" - which is exactly
the category the tracking decision exists to capture.

With the field required, three options were available at story creation, and all three were
wrong:

1. Substitute the publication date, the retrieval date, `first_seen` or today. This
   conflates when something was *reported* with when it *happened* - the single distinction
   the whole system is built on (brief section 6), and the thing that lets recycled coverage
   be told from current news.
2. Ask the verifier for a date anyway. That trains it to invent one, against the standing
   rule that an unknown field stays unknown, and against the evaluation gate that counts
   invented dates.
3. Refuse to create the story. That silently discards trackable developments in precisely
   the category most likely to lack a date, and produces the contradiction of
   `should_track=true` with nothing tracked.

The same argument applies to `StoryMilestone.occurred_on`, which carries the same meaning
for one entry in a story's history.

## Decision

**Both become optional.** `event_date` and `occurred_on` mean only the best-supported
occurrence date of the underlying real-world event, and `None` means the evidence does not
establish one.

- They are **never** defaulted from a publication date, a retrieval date, `first_seen` or
  the current date.
- `first_seen` and `recorded_at` stay required. When the system learned of something is
  always known, so history remains orderable and the audit trail stays complete without
  borrowing from the occurrence date.
- A MONITORING story may be created with no event date; an ACTIVE story is not required to
  have one either. Status and date knowledge are independent questions.
- **A known date is never overwritten.** `StoryLedger.update_state` gains an `event_date`
  parameter that *fills* an unknown date and ignores a supplied date when one is already
  recorded. The guard lives in the ledger, not in the caller, so no code path can lose a
  date that was once established. Later coverage is not automatically better evidence, and
  a canonical date that silently moves is worse than one that is missing.
- Date-bounded `StoryLedger.search` treats an unknown date as **not matching**. Counting it
  as a match would silently widen every window. (This also fixes a latent `TypeError`: the
  comparison would have raised against `None`.)

## Consequences

Mirrors the correction ADR-0011 already made for `CandidateEvent.publication_date`, and for
the same reason: a required field one stage downstream of an optional one forces the stage
in between to invent data. Two milestones running, the fix has been to let the unknown stay
unknown.

The cost is that consumers must handle `None`. That is the honest shape of the data - a
tracked development whose start date has not been announced is a normal thing for an
intelligence system to hold - and the type system now forces every consumer to confront it
rather than silently trusting a fabricated date.

Digest generation (Milestone 6) will need a presentation rule for an undated story. That is
a display decision, and deliberately not made here.
