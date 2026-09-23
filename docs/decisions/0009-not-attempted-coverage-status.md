# ADR-0009: `NOT_ATTEMPTED` for deliberately scoped runs

- **Status:** Accepted
- **Date:** 2026-09-23
- **Milestone:** 3 (Milestone 2 closeout correction)

## Context

Running the Milestone 2 PoC live against Brave exposed a gap in ADR-0008's coverage
model. `ShippingCollector.collect()` reports every mandatory source not covered by a
query in the plan as `SOURCE_FAILED`. That is correct for a full run, where a missing
mandatory source really is a coverage failure. But the PoC command deliberately runs
only three queries out of nineteen, by design (brief section 12: keep the live test
small). Its three uncovered mandatory sources were being reported as `SOURCE_FAILED`
too - indistinguishable, in the coverage table, from a source Brave genuinely failed to
return.

That is misleading in exactly the way section 8 warns against: it doesn't hide a
failure, but it manufactures one that never happened, for a run that was never supposed
to check that source in the first place. It also created a temptation in the wrong
direction - a future scheduled run could quietly shrink its query budget and lean on
`SOURCE_FAILED` looking routine rather than alarming, if there were no separate status
for "not attempted on purpose."

## Decision

Add a fifth `SourceCheckStatus` member: **`NOT_ATTEMPTED`** - the check was deliberately
not run because *this run* was scoped smaller than full coverage.

`ShippingCollector.collect()` gains a keyword-only `scoped: bool = False`. The default
is today's behaviour, unchanged: a mandatory source outside the plan is `SOURCE_FAILED`.
`collection/poc.py` passes `scoped=True`, since it always runs a fixed, named tiny
subset. A mandatory source outside a `scoped=True` run's plan is `NOT_ATTEMPTED`
instead.

The "planned but never executed" defensive branch - a query genuinely in the plan that
somehow produced no outcome - stays `SOURCE_FAILED` regardless of `scoped`. That case
means something in scope broke, which is never a matter of deliberate exclusion, and
`scoped` must not be able to launder it.

**`NOT_ATTEMPTED` must never appear on an unscoped (full) run.** A budget cap trimming
coverage on a real production run is still `SOURCE_FAILED` - visibly a problem, not a
quiet, expected gap. Tests assert this directly: a full run's coverage never contains
`NOT_ATTEMPTED`, however the query budget trims it.

## Consequences

The coverage table now answers a third question a reader needs distinguished: not just
"did this succeed" and "did we fail," but "did we even try." A person reviewing a PoC
run's coverage sees three honestly-unattempted sources and one genuinely checked one,
rather than four rows that look like four failures.

The `scoped` flag is the caller's assertion, not something the collector infers from the
query count - a caller that mislabels a real production shortfall as `scoped=True` would
hide it. This is a real risk, and the mitigation is organisational rather than
mechanical: only `collection/poc.py`, a fixed, reviewed, three-query command, sets it.
Nothing that reads live production configuration is expected to pass `scoped=True`.
Milestone 10, which introduces the real scheduled run, must not set it without a
documented reason.

This is additive to ADR-0008, not a reversal of it: `CHECKED`, `NO_NEW_CONTENT` and
`SOURCE_FAILED` keep their meanings unchanged, and `SOURCE_UNAVAILABLE` is untouched.
ADR-0008's body is left as-is per ADR-0001's immutability rule; its index row is
annotated "Extended by ADR-0009" rather than rewritten.

## Alternatives considered

**Leave it `SOURCE_FAILED` and explain the PoC's known-small scope in its own output
only.** Cheaper, no schema change. Rejected: the coverage table is meant to be read on
its own, including later from a stored run artefact, without also having memorised which
command produced it.

**Infer "scoped" from whether an explicit `queries` override was passed to `collect()`.**
Avoids a second parameter. Rejected: a future caller could pass an explicit `queries`
override for an unrelated reason - retrying just the sources that failed earlier in a
production run, for instance - and that call must still report `SOURCE_FAILED` for
anything still missing, not `NOT_ATTEMPTED`. An explicit flag says what is meant instead
of inferring it from an unrelated implementation detail.
