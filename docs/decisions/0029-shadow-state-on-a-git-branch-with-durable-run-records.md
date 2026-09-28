# ADR-0029: Shadow state lives on a dedicated Git branch, with durable run records and fail-safe sequencing

- **Status:** Accepted
- **Date:** 2026-09-28
- **Milestone:** 9A

## Context

M9B runs the whole V1 system on a schedule for 7-14 days without delivering anything.
Each run must build on the state the previous runs left, so the shadow Story Ledger,
the record of which runs completed and the artefacts a Weekly Digest and a human
reviewer need must outlive the job that produced them. A scheduled runner's disk is
thrown away after every job.

M8 left three prerequisites that turn on the same question:
- **Re-applying a verified batch is not idempotent.** A retried or crashed job must
  not apply one day's plans twice, and a reportable development that was not tracked
  (so has no story to match against) must not be published twice.
- **A CREATE-collision refusal (ADR-0019) needs an operating procedure.** It halts
  that day until a person reviews it.
- **Exhausted OpenAI credit was retried as a rate limit** (fixed separately, below).

Constraints: no database, object store, Redis or hosted service (brief section 13,
ADR-0005); the canonical `state/story_ledger.jsonl` must never be touched by a shadow
run; state must be inspectable by a person; GitHub Actions is the execution
environment (brief section 1).

## Decision

**1. Shadow state lives on an orphan Git branch, `shadow-state`** (`shadow.state_branch`
in `config/app.yaml`), in the same repository and never merged into `main`. It holds:

```text
state/story_ledger.jsonl          the shadow Story Ledger: same format, same StoryLedger
shadow_runs/<run_id>/record.json  the durable run record
shadow_runs/<run_id>/review.md    the human review packet
runs/<research_run_id>/...        each domain run's existing artefacts
digests/daily|weekly/...          the existing digest artefacts
```

The workflow checks the branch out into a gitignored `shadow-state/` directory; the run
works there; its outcome is **one commit, pushed without force**. Before any work the
checkout must be clean, on the shadow branch, initialised (a marker file) and exactly at
the remote's head. Before pushing, the branch is fetched again and the push is refused
if it moved; the push is itself a compare-and-swap, so a race lost after that check is
also refused. A refused push is `FAILED_STATE_PERSISTENCE` and leaves the remote exactly
as it was.

**2. Deterministic run identity.** `shadow-daily-<local date>-asia-dubai`, one per
Asia/Dubai day; `shadow-weekly-<start>-<end>-asia-dubai` on a fixed Sunday-00:00 grid
(M8's week). A daily window starts where the last *completed* daily window ended (or
24 hours before its end, the first time) and ends when the run has finished verifying.
Coverage therefore has no gaps and no overlaps, and every verdict lies inside its own
run's window: a development belongs to a digest when it was *verified* inside the
window (ADR-0025), and verification stamps the wall clock. A run that overruns local
midnight is refused, and the next day's run covers its period.

**3. Durable run records, written last.** `record.json` holds the run id, kind, window,
status, every attempt (start, end, outcome, error classification, base commit), the
domain runs, the digest directory, the code commit, a fingerprint of `config/` and
`prompts/`, the shadow ledger's checksum before and after, the canonical ledger's
checksum, and the run summary. Durable statuses are only COMPLETED, BLOCKED, FAILED and
ABANDONED (an operator's closure of a BLOCKED run). There is no STARTED state: the
workflow's concurrency group already serialises runs, and a crashed job leaves nothing
behind to clean up.

**4. Retry contract.** A COMPLETED or ABANDONED window is never processed again: the
command returns `ALREADY_COMPLETED` (or `ABANDONED`), exit 0, without a search, a model
call, a ledger write or a digest. A FAILED window may be retried and starts from the
untouched durable state. A BLOCKED window is rerun only with `--retry-blocked`.

**5. Staging and promotion.** A daily run applies each domain's plans (through the
unchanged `apply_plans`, all-or-nothing per batch) to a staged copy of the shadow
ledger. Only after all seven domains, the window check, the digest's validation and its
artefacts does the staged file replace the durable one (`os.replace`), and the record is
written after that. A BLOCKED or FAILED run discards the staged copy and writes no
digest; its record and its diagnostic artefacts are committed so sequencing and review
can see them. The staged file is written by `StoryLedger` itself; promotion only moves
it into place.

**6. Fail-safe sequencing.** While any daily run is BLOCKED, later daily and weekly
runs return `WAITING_ON_BLOCKED` (exit 4) until an operator retries or abandons it
(docs/operations/shadow_runbook.md). A blocked run applied nothing, so continuing would
be state-safe, but a scheduled system that silently moves past an unreviewed refusal is
how the refusal gets forgotten; correctness beats continuous output for a 7-14 day
shadow period. Abandoning is safe for the same reason: the next window starts at the
last completed end and re-collects the period.

**7. A run fails fast on a provider failure it cannot outlast.** Stage contracts are
unchanged: every stage still records an item-level failure and continues. The shadow
orchestrator wraps each provider so that any failure other than an item-level
`ProviderResponseError` (exhausted quota, authentication, missing configuration, or a
rate limit or transient error that outlasted the provider's own three attempts) aborts
the run as `FAILED_PROVIDER`, and a stage that attempted three or more items and failed
on all of them is a failed run, never a quiet day. OpenAI's `insufficient_quota` 429 is
now a non-retryable `ProviderQuotaExhaustedError`.

**8. Isolation.** A run refuses a state directory that is, contains or sits inside the
canonical state directory, and records the canonical ledger's checksum before and after;
a change fails the run before anything is promoted.

**9. The workflow** (`.github/workflows/shadow.yml`) is `workflow_dispatch` only in
M9A, in the `shadow-state` concurrency group with `cancel-in-progress: false`, reads
`BRAVE_SEARCH_API_KEY` and `OPENAI_API_KEY` from secrets, and uploads each run's record,
review and digest as an Actions artifact as well. It delivers nothing.

## Consequences

- The canonical ledger's persistence model (ADR-0005) is reused rather than rivalled:
  same file format, same operations, Git for history. `git log shadow-state` is the
  shadow period's audit trail, one commit per run outcome, readable on GitHub.
- Retries are safe by construction. The question "has this exact window completed?"
  has one durable answer, checked before any work.
- **The branch grows.** Each daily run commits its domain artefacts (search results,
  evidence, verdicts), a few megabytes a day before compression. Acceptable for 7-14
  days; M10 decides retention.
- **Serialisation is the concurrency model.** GitHub keeps at most one pending run per
  concurrency group, so a burst of manual triggers collapses to the latest. The Git
  compare-and-swap is the backstop, not a lock: two runs that both start work on the
  same base both spend the money, and the second is refused at push.
- **A retried FAILED day repeats every domain.** Nothing partial is promoted, so a
  failure in the last domain costs a full rerun. Correctness over cost.
- **A daily run can only report the day it runs on.** A day that could not complete is
  missed, not backfilled; its news is collected by the next run (7-day freshness) and
  reported in the next window.
- **A BLOCKED day pauses automatic reporting** until a person acts. The M9A live
  readiness run showed the cost: one real collision recurred on retry, the day was
  abandoned, and because the next day's search can find the same coverage again, a
  recurring collision can pause several days. Whether M9B accepts that, or needs an
  audited operator decision on a reviewed pair, is an open decision recorded in the M9A
  evaluation (section 14); no such mechanism exists.
- The Brave quota code could not be verified against primary documentation from this
  environment, so Brave's 429 stays a bounded rate limit; after three attempts it
  aborts the run like any other exhausted retry.

## Alternatives considered

- **GitHub Actions artifacts or cache as the store.** Rejected: artifacts expire and
  cache entries can be evicted, neither is atomic across jobs nor offers a
  compare-and-swap, and neither is easy to inspect as history.
- **Commit shadow state to `main`.** Rejected: it would mix shadow and production state
  on the production branch, trigger CI on every run, and invite exactly the
  contamination this milestone must prevent.
- **A database, object store or hosted state service.** Rejected: new infrastructure
  the brief rules out without evidence (ADR-0005); Git already gives atomic, auditable,
  inspectable history.
- **A STARTED claim pushed at the start of each run.** Rejected: it would make Git a
  lock, and a crashed job would leave a claim someone must clear. The workflow's
  concurrency group already serialises runs.
- **Fixed daily windows (for example 24 hours ending 07:00).** Rejected: a run that
  finished after the cutoff would place its own verdicts outside its window, so a late
  retry could never complete that day.
- **Continue past a BLOCKED day automatically.** State-safe, but rejected for M9B: it
  makes an unreviewed refusal easy to forget.
- **Change every stage to raise on a fatal provider error.** Rejected: it would change
  the per-item failure contracts of collection, extraction and verification that
  earlier milestones' tests and baselines rest on. The wrapper gives the run fail-fast
  behaviour without moving them.
