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

**2. Deterministic run identity and fixed calendar windows** (revised at the M9A
closeout; an earlier draft let the daily window end when verification finished).
- **Daily** `shadow-daily-<D>-asia-dubai` reports the completed calendar day before D:
  `[D-1 00:00, D 00:00)` Asia/Dubai. The window follows from the run id alone, is fixed
  before any search or model call, and never depends on when the run executes, how long
  it takes or when it is retried. The scheduled run executes after its window has
  closed (planned 05:00 on D). `--date D` runs a closed day explicitly; a day that has
  not ended is refused, and days run in window order only (a day at or before the last
  completed one is refused, so the ledger's history stays in window order).
- **Weekly** `shadow-weekly-<start>-<end>-asia-dubai` is `[Sunday 00:00, Sunday
  00:00)`: exactly the union of the seven daily windows of the run dates Monday to the
  closing Sunday. It runs only when all seven days are settled (COMPLETED or ABANDONED);
  otherwise it returns `WAITING_ON_DAILY` (exit 8).
- **Logical time.** A development belongs to a digest when it was *verified* inside the
  window (ADR-0025), but a daily run executes after its window. So a shadow run stamps
  its verdicts with its logical time: one second apart from an hour before its window's
  end, in verification order. That is the M8 harness's rule ("the harness is the
  clock"), and batch schedulers' data-interval convention. The ledger's `first_seen`
  and milestone `recorded_at` follow the verdict. The real execution times stay in the
  run record (attempt start and finish; each domain run's start and finish).
- A record whose window does not match its run id cannot be constructed.

**3. Durable run records, written last.** `record.json` holds the run id, kind, window,
status, every attempt (start, end, outcome, error classification, base commit), the
domain runs, the digest directory, the code commit, a fingerprint of `config/` and
`prompts/`, the shadow ledger's checksum before and after, the canonical ledger's
checksum, and the run summary. Durable statuses are only COMPLETED, BLOCKED, FAILED and
ABANDONED (an operator's closure of a BLOCKED or FAILED day, or of a closed day that
never ran, so the week can settle). There is no STARTED state: the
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

**6. Fail-safe sequencing.** While any daily run is BLOCKED, later daily runs, and any
weekly run whose week covers or follows the blocked day, return `WAITING_ON_BLOCKED`
(exit 4) until an operator retries or abandons it (docs/operations/shadow_runbook.md).
A blocked run applied nothing, so continuing would be state-safe, but a scheduled
system that silently moves past an unreviewed refusal is how the refusal gets
forgotten; correctness beats continuous output for a 7-14 day shadow period.

**6a. An audited decision for a reviewed pair (ADR-0019 amendment).** The preflight is
unchanged for every pair. The M9A live run showed that one real, recurring pair could
stall the period: abandoning a day does not help when the next day's search finds the
same two reports again. So a person may record, for **one exact pair a BLOCKED run
reported**, that the two are distinct developments:

```text
BLOCKED_COLLISION -> inspect review.md -> allow-distinct --fingerprint cfp_... -> --retry-blocked
```

- The pair is named by a **fingerprint** of both sides' canonical source URLs (each
  side's full set, order-insensitive). Run, group and candidate ids are never part of
  it, so the same two reports match on any later run; a pair differing by any source is
  a different pair and still blocks. No entity, word, domain or wildcard can be waived.
- The decision (`collision_decisions/<fingerprint>.json`: reviewer, reason, time, the
  blocked run, both headlines and source lists, the collision's reasons) is committed to
  the shadow branch like any run outcome. It is only ever created by
  `python -m daily_digest.shadow allow-distinct`, only for a fingerprint the named
  BLOCKED run reported, once.
- A retry that relies on it records the fingerprint in the attempt
  (`waivers_used`), writes the waived collision to the domain run's
  `collision_waivers.json`, and lists it in `review.md`. `apply_plans` takes the set of
  decided fingerprints (`allowed_collisions`, empty for every other caller) and still
  refuses every other collision.
- If the reviewer cannot confidently say the pair is distinct, there is no decision and
  the day stays BLOCKED (or is abandoned).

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
- **Windows are the reporting period, not a retrieval bound.** Retrieval stays Brave's
  freshness filter (ADR-0016's rule: a filter, never evidence), so a run for D may find
  a page published early on D and report it in the D-1 digest. `verified_at` in shadow
  state is logical time; the record keeps the real times.
- **A day that could not complete** is abandoned by a person, or run late with `--date`
  while no later day has completed. Its news is otherwise collected by the next run
  (7-day freshness) and reported in that run's window.
- **A BLOCKED day pauses automatic reporting** until a person acts. A recurring,
  genuinely distinct pair is resolved by one audited decision (6a), not by abandoning
  day after day.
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
- **A window that ends when verification finishes** (this ADR's first draft). Rejected at
  the M9A closeout: the window depended on runtime and retry time, so the same run id
  could name different periods.
- **Stamping verdicts with the wall clock and reporting by verification time.**
  Rejected: a run at 05:00 on D would place its verdicts outside `[D-1, D)`, and weeks
  would not compose from days.
- **A broad collision bypass** (by entity, domain, flag or time). Rejected: it would
  weaken ADR-0019 for pairs nobody reviewed.
- **Continue past a BLOCKED day automatically.** State-safe, but rejected for M9B: it
  makes an unreviewed refusal easy to forget.
- **Change every stage to raise on a fatal provider error.** Rejected: it would change
  the per-item failure contracts of collection, extraction and verification that
  earlier milestones' tests and baselines rest on. The wrapper gives the run fail-fast
  behaviour without moving them.

## Amendment (Milestone 9A closeout, ADR-0030)

A shadow daily no longer blocks on an ordinary possible duplicate. Ambiguous group pairs
are adjudicated automatically by a cheap model before verification (decisions cached in
`duplicate_adjudications/` on the shadow branch). A remaining possible duplicate is applied
as separate stories and flagged in `review.md` and the record (`preflight: flagged`).
`BLOCKED_COLLISION` now arises only for a hard collision, two stories for one indicator
release. Decision 6a (ALLOW_DISTINCT) and the BLOCKED procedure are unchanged for it.

## Amendment (V2 runtime, ADR-0031)

This decision stays in force for M9B, and `shadow-state` is not changed during the M9B
evaluation. For the V2 VPS runtime, ADR-0031 replaces:
- the Git branch, with PostgreSQL databases per mode;
- the workflow concurrency group, with a session-scoped PostgreSQL advisory lock;
- the push compare-and-swap, with an optimistic version check in one short completion
  transaction.

Unchanged:
- run identity, fixed windows and logical time;
- the retry contract, staging then promotion, and fail-safe sequencing;
- ALLOW_DISTINCT.

After V2 cutover the `shadow-state` branch is frozen as historical evidence and never
written again.

## Amendment (V2 wiring): a hard release-identity collision cannot be allowed

Decision 6a said a person may record ALLOW_DISTINCT for one exact pair a BLOCKED run
reported. After ADR-0030 the only pair a shadow run blocks on is a **hard** collision: two
CREATEs for one indicator release identity (`same release: <identity>`). Allowing it would
open two stories for one release, which ADR-0024 forbids and the PostgreSQL runtime's
unique index refuses at commit. So the decision is corrected:

- `allow-distinct` **refuses** a hard pair, immediately, before anything is recorded or
  committed, and says so (exit 2, `FAILED_CONFIG`). The BLOCKED run stays BLOCKED; the ways
  out are a retry once the cause is gone (extraction variance) and `resolve --abandon`.
- "Hard" is read from the pair's stored `reasons` (`CollisionPair.hard`,
  `verification.preflight.reasons_are_hard`), so it holds for records written before the
  rule, in the Git and PostgreSQL runtimes alike.
- A retry **ignores** a decision recorded earlier for a hard pair (`run_domain` waives only
  non-hard fingerprints), so the invariant never depends on how a decision was made.
- A pair that is not a release collision can still be allowed exactly as before (the
  decision, `waivers_used`, `collision_waivers.json`). The shadow policy no longer produces
  such a BLOCKED pair, so in practice this serves records an earlier policy wrote.

This is a deliberate behaviour correction, not a relaxation of anything else: the preflight,
the fingerprint, once-only decisions and the BLOCKED procedure are unchanged.
