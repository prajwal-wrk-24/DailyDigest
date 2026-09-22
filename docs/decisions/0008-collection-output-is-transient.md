# ADR-0008: Collection output is transient

- **Status:** Accepted
- **Date:** 2026-09-22
- **Milestone:** 2

## Context

Milestone 2 makes the system retrieve real material for the first time, which forces a
question Milestone 1 could leave open: what happens to everything collected?

The tempting answer is to keep it. The ledger already exists, retrieval is expensive,
and storing every result feels like prudence. It is not. The Story Ledger is the
system's memory of **tracked developments** (brief section 4.4) - the things worth
following over time. It is not an index of everything relevant, and certainly not of
everything a search returned. A ledger that absorbed every result would stop being
memory and become a scrape, and the question "what are we tracking?" would no longer
have an answer.

Retrieval also produces a second kind of output that needs a home: what was asked, what
came back, what was checked, what it cost. That is needed to debug a run, and it is
worthless a week later.

## Decision

**Search results are transient collection data. They are never written to the Story
Ledger.**

Concretely:

- Milestone 2 creates no `StoryEvent` and mutates no story.
- `SearchResult` is deliberately not a `CandidateEvent`; that conversion is Milestone 3.
- Nothing in `daily_digest.collection` imports `daily_digest.ledger`. A test walks the
  package's import graph with `ast` and fails if that ever changes, so the boundary is
  enforced rather than remembered.
- Whether a development is worth *tracking* is decided by verification, later, and is a
  separate question from whether it is worth *reporting* in a digest. Neither decision
  is made here, and **no tracking score or persistence framework is built now** - that
  machinery should be designed against real verification requirements, not guessed at.

**Run artefacts go to the gitignored `runs/<run_id>/`:** normalised results, the queries
issued, coverage rows, usage telemetry and structured errors. These are written on
every run, because they are small and they are what makes a run reviewable afterwards.

**Complete provider responses are not written.** Only under an explicit `--debug-raw`
flag, or when a response could not be parsed - the one case where the raw bytes are the
only way to find out why. Otherwise the working tree would fill with copies of
web-search results.

**Coverage statuses divide on whose failure it was:**

| Status | Meaning |
|---|---|
| `CHECKED` | The check succeeded and returned at least one item |
| `NO_NEW_CONTENT` | The check succeeded and matched nothing. A valid answer, not a failure |
| `SOURCE_FAILED` | *We* could not complete the check: timeout, 5xx, rate limit exhausted, auth error, unparseable response |
| `SOURCE_UNAVAILABLE` | The *source itself* is unreachable or gone: DNS failure, retired domain, discontinued publication |

`SOURCE_UNAVAILABLE` is rare and stays rare. While collection runs through a search
provider rather than fetching sources directly, the system cannot establish that a
publisher is down - searching *about* wam.ae tells you nothing about whether wam.ae is
up. Every ambiguous case is therefore `SOURCE_FAILED`. `SourceCoverage.failure_reason`
carries the specifics, so the status vocabulary stays at four rather than growing a
member per failure mode.

**A coverage row exists for every mandatory source on every run, unconditionally** -
including sources no query covered, which are reported as failed rather than omitted.

## Consequences

The ledger stays meaningful. Every story in it is there because something decided it was
worth tracking, so "what are we following?" has a real answer, and the file stays small
enough to review in a diff (ADR-0005).

Keeping collection ignorant of the ledger also keeps Milestone 3 and 4 honest: extraction
and verification have to make the tracking decision explicitly, because nothing upstream
can make it for them by accident.

Brief section 8's rule - a failed check must never silently count as successful coverage
- only holds if a missing row is impossible. Generating a row per configured source,
whatever happened, is what makes that true. A query budget that trims a mandatory source
shows up as `SOURCE_FAILED` with a reason, not as silence.

Separating `NO_NEW_CONTENT` from the failure statuses means "nothing happened in shipping
today" stays distinguishable from "we were broken today" - which matters a great deal on
the morning a digest is empty.

The costs:

- **Retrieved material is genuinely lost.** A result not turned into a candidate in the
  same run is gone; re-running tomorrow returns different results. That is the accepted
  price of not hoarding, and it puts real weight on Milestone 3 extracting well.
- **No raw responses by default** means some parse bugs are only diagnosable by
  re-running with `--debug-raw`, and the failing response may not recur.
- **`runs/` grows unbounded** on a developer machine. Gitignored, so it never reaches
  the repository, but nothing prunes it yet. Milestone 10 will need a retention rule
  once runs are scheduled.
- **`SOURCE_UNAVAILABLE` is nearly unused** in this milestone, so the four-value
  vocabulary is currently doing three values' work. That is deliberate: the distinction
  becomes real when direct source monitoring arrives, and inventing a different scheme
  now would mean changing it then.

## Alternatives considered

**Persist every search result to the ledger.** Nothing is ever lost. Rejected: it
destroys the ledger's meaning, makes its diffs unreadable, and defers the tracking
decision into a place that cannot make it.

**A separate persistent store for candidates.** A middle ground, and probably right
eventually. Rejected now because nothing reads it yet - Milestone 3 will know what shape
it needs, and building it first would be guessing.

**Always archive raw provider responses.** Best possible debugging. Rejected: large,
mostly noise, and it turns the working tree into an archive of web-search results - the
outcome explicitly ruled out.

**Treat zero results as a failed check.** Simpler: any empty answer is suspicious.
Rejected outright - it would make a genuinely quiet news day indistinguishable from an
outage, which is precisely the confusion section 8 exists to prevent.
