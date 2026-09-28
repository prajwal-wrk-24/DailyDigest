# Milestone 9A - Shadow Operation Readiness

M9A prepares the complete V1 system to run on a schedule for 7-14 days without
publishing anything (M9B). It is operational hardening. It adds no domain, it does not
tune a digest, it does not start the shadow period, and it does not judge the product.
The design is ADR-0029; operations are in
[`../operations/shadow_runbook.md`](../operations/shadow_runbook.md).

## Verdict

- **Machine and system correctness: every objective gate holds in the network-free
  suite.** 2,272 tests pass at 100% coverage, including end-to-end daily and weekly
  orchestration through the real stages on a real Git remote.
- **Live readiness: every failure path was exercised on real Brave, Luna and Sol, and
  each behaved as designed.** FAILED_PROVIDER, BLOCKED_COLLISION, a blocked-day rerun,
  WAITING_ON_BLOCKED, abandon, ABANDONED, and a weekly COMPLETED then ALREADY_COMPLETED.
  The live run found and fixed two defects (a verifier timeout, weekly sequencing).
- **Not met live: a COMPLETED daily with real content.** The live day was blocked twice
  by the same real CREATE collision, and then abandoned under the runbook (section 11).
  So the live same-window `ALREADY_COMPLETED` for a *daily*, live sequential
  continuity, and a live weekly with content were not observed. All three are proven
  offline.
- **Early signal: 5 of 6 frozen gates on the run of record.** Developing-signal recall
  went from 6/13 to 13/13 after the one calibration round. Established future actions
  were 6/6, weak false positives 0, and every touched extraction baseline passed. One
  invented date is the one miss: model variance, per an unchanged repeat (section 7).
- **M9A cannot formally close without a decision from you** on two items (section 14).
  M9B has not started, and no schedule is enabled.

## Frozen objective gates

Set and committed before the live readiness run (`e0d3836`); the early-signal gates
before its first run (`8d033a4`).

| Area | Gate | Result |
|---|---|---|
| Provider | `insufficient_quota` non-retryable, one attempt | **pass** (tests; section 1) |
| Provider | auth and quota never retried | **pass** |
| Provider | transient retries bounded (3) and the attempt count observable | **pass**. Live: a timeout surfaced as "after 3 attempts" |
| Run safety | deterministic run id; a completed run's record persists | **pass** (tests; live weekly) |
| Run safety | a repeated completed window is a no-op | **pass** (tests daily and weekly; live weekly) |
| Run safety | failed never COMPLETED; blocked never COMPLETED | **pass** (tests; live attempts 1-3) |
| State | persists across separate executions | **pass** (separate clones in tests; live commits on a remote) |
| State | canonical ledger byte-identical | **pass**: `e3b0c442…` before and after everything |
| State | concurrency serialised; a lost race fails safely | **pass** (workflow group; push refused in tests) |
| Collision | blocked run keeps diagnostics, no digest; procedure documented | **pass** (live, twice) |
| Early warning | early-signal gates | **5 of 6** on the run of record: invented dates 1 (section 7) |
| Early warning | touched extraction baselines still pass | **pass** (section 8) |
| Reporting | Daily and Weekly commands complete; Weekly reads retained dailies; review artefacts | **pass** offline. Live: the weekly completed; no daily completed |
| Workflow | manual workflow exists; no schedule | **pass** (a test asserts no `schedule:`) |
| Live smoke | a live daily COMPLETED, and the same window rerun is `ALREADY_COMPLETED` | **not met**: the day was blocked, then abandoned (section 11) |

## 1. Provider error handling and retry policy

- **The fix.** OpenAI reports exhausted credit as HTTP 429 with `error.code` /
  `error.type` `insufficient_quota`. That is now `ProviderQuotaExhaustedError`:
  non-retryable and raised on the first attempt. Any other 429 is still a
  `ProviderRateLimitError` retried up to 3 attempts. Exa's 402 moved to the same class.
  The M8 test pinning the old behaviour now pins the fix.
- **Classes.** Every provider error carries a `classification`:
  - retryable: `rate_limited`, `transient`;
  - never retried: `quota_exhausted`, `auth`, `not_configured`, `response`.

  The retry loops record `attempts` on the error they raise. The primary OpenAI
  error-code page was not reachable from this environment (egress blocked); the codes
  above are OpenAI's documented error body.
- **Retry policy** (unchanged and bounded): 3 attempts, exponential backoff with jitter,
  honouring `Retry-After`, capped at 30 s.
- **Brave.** Brave's quota error code could not be verified against primary
  documentation, so it was not guessed. A Brave 429 stays a bounded rate limit, and
  after 3 attempts it aborts the run like any exhausted retry.
- **Run-level fail-fast.** The stages keep their per-item failure contracts. The
  orchestrator wraps each provider so that anything but an item-level response error
  aborts the run (`RunAbortedError` then `FAILED_PROVIDER`). A stage that tried 3 or more
  items and failed on every one is a failed run, never a quiet day.

## 2. Run identity

- `shadow-daily-<Asia/Dubai date>-asia-dubai`.
- `shadow-weekly-<Sunday>-<next Sunday>-asia-dubai`.

The mode (`shadow`), kind, window and timezone are all in the id. The daily window runs
from the last completed daily window's end to the moment verification finished (24 h
the first time). That keeps coverage gap-free and non-overlapping, and it puts every
verdict inside its own run's window. A run that overruns local midnight is refused
(test).

## 3. Lifecycle, completion and retries

- **Durable statuses:** COMPLETED, BLOCKED, FAILED, ABANDONED.
- **Outcomes and exit codes:** COMPLETED / ALREADY_COMPLETED / ABANDONED 0,
  FAILED_PIPELINE 1, FAILED_CONFIG 2, BLOCKED_COLLISION 3, WAITING_ON_BLOCKED 4,
  FAILED_PROVIDER 5, FAILED_VALIDATION 6, FAILED_STATE_PERSISTENCE 7.
- **The record.** `record.json` is written last. It holds every attempt (times, outcome,
  error classification, base commit, domain runs), the window, the code commit, the
  config and prompt fingerprint, the shadow ledger checksums, the canonical ledger
  checksum and the summary.
- **Retry contract.** Tests pin that:
  - a completed daily or weekly is not reprocessed: ledger bytes, digest files, branch
    head and model-call counts are unchanged;
  - an untracked reportable development is not published twice (only one digest
    exists);
  - a failed day retries from the untouched state and applies once;
  - a blocked day reruns only with `--retry-blocked`.

## 4. Shadow state persistence, isolation and concurrency

- **Storage.** The orphan `shadow-state` branch (ADR-0029), one commit per outcome,
  pushed without force. A dirty, stale, uninitialised or wrong-branch checkout is
  refused. The branch is fetched again before pushing, and the push is refused if it
  moved. Tests use a bare remote and separate clones as separate runners:
  - state persists;
  - a stale base is refused;
  - a push rejected after the check (the race) is refused;
  - the winner's state stands.
- **Isolation.** A state directory that is, contains or sits inside the canonical
  state directory is refused (4 variants tested). The canonical checksum is taken
  around every run, and a change fails it before promotion (tested). The canonical
  `state/story_ledger.jsonl` stayed `e3b0c44298fc…` throughout.
- **Staging.** Plans apply to `.staging/story_ledger.jsonl` through the unchanged
  `apply_plans`. Only a COMPLETED run `os.replace`s it over the durable file, after the
  digest validates and is written. Live attempt 1 staged 13 CREATEs, failed, and left
  the durable ledger empty.
- **Concurrency.** The workflow concurrency group `shadow-state`, with
  `cancel-in-progress: false`, serialises Daily and Weekly. A second Daily waits and
  then returns `ALREADY_COMPLETED`; a Weekly waits for a running Daily. Git
  compare-and-swap is the backstop.

## 5. Blocked runs and sequencing

A collision-refused day becomes BLOCKED:
- it applies nothing to the durable ledger and writes no digest;
- it keeps every domain run's artefacts (`mutation_preflight.json` with the pairs);
- `review.md` lists each pair with reasons.

**Later runs.** A later daily waits with `WAITING_ON_BLOCKED`, and so does a weekly
whose week covers or follows the blocked day. A plain rerun of the blocked day does no
work.

**Resolution.** `--retry-blocked`, or `resolve --abandon --reason`, or a fix on `main`.
The operating procedure is in the runbook, section 5. The preflight is never weakened,
and there is no path that applies a blocked batch later.

## 6. Daily and Weekly orchestration

**Daily.** All seven domains in configured order with the full configured query set
(no manual queries, no fixtures). Each domain runs through the existing
`run_domain` composition:

```text
build_domain_queries -> Collector -> CandidateExtractor
  -> consolidate -> EvidenceGatherer -> CandidateVerifier
  -> check_group_plans -> find_create_collisions -> apply_plans (staged)
  -> the existing artefact writers
```

Then the existing Daily Digest steps run on the domain runs' verdicts.

**Weekly.** It reads the retained completed daily runs (only their final attempt's
domain runs) and the shadow ledger. It never searches, verifies or writes a ledger;
the ledger checksums are checked around it.

**Offline end-to-end tests** (scripted network, real stages):
- seven domains;
- two sequential days on separate runners, where the day-2 UPDATE extends the day-1
  story and window 2 starts where window 1 ended;
- a weekly over both days: one bundle per story, 0 searches.

## 7. Early-signal extraction readiness

**Fixture.** `evals/cases/early_signal_extraction_v1.jsonl` has 26 cases across all
seven domains:
- 13 credible developing signals: an official draft (x2), a preferred bidder, a formal
  tender, first-party confirmed talks, credibly reported talks, a commissioned study, an
  unfolding disruption, a carrier's stated consideration, a logistics deal under
  discussion, tenant talks, a proposed corridor, a regulatory filing;
- 6 established future actions;
- 7 weak traps: an anonymous rumour, vague speculation (x2), commentary, opinion, an
  unsourced social post, a scheduled statistics release.

It measures candidate admission only.

| Gate (frozen) | Run 1 (before) | Run 2 (after calibration, **of record**) | Repeat of run 2, unchanged |
|---|---|---|---|
| Developing recall ≥ 90% | 6/13 (46%) | **13/13** | 13/13 |
| Established future = 100% | 6/6 | **6/6** | 6/6 |
| Weak false positives = 0 | 0 | **0** | 0 |
| Schema = 100% | 100% | **100%** | 100% |
| Provider failures = 0 | 0 | **0** | 0 |
| Invented dates = 0 | 0 | **1** | 0 |

**Classification of run 1's seven misses.** No fixture defect, no domain boundary
issue. Each of the five affected prompts described only decided stages ("agreed,
approved or completed", "sign, ratify"), so talks, a consideration, a commissioned study
and a formal proposal were declined. That is an *extraction prompt gap around credible
developing signals*, the one case the calibration policy allows. The admitted six were
exactly the types the prompts already named (draft, tender, preferred bidder, filing,
disruption).

**The one calibration** (`45b1c9e`). One shared "credible developing signals are
candidates" rule was added identically to the Shipping, Competitors & Infrastructure,
Trade Corridors, Economic Zones and Logistics prompts. It:
- keeps weak material out explicitly;
- describes the stage as reported;
- never decides MONITOR.

Government & Regulation and Macro already admit their developing stages and were not
changed. Verification semantics were not touched.

**Run 2's invented date.** es-08 is a carrier "considering" a call, and the snippet
gives no date; Luna returned the publication date. The gate of record therefore misses
by one. An unchanged repeat returned no date for es-08 and passed all six gates, so this
is model variance. Nothing was tuned after seeing it. Event types matched on every
labelled admitted case (19/19).

## 8. Extraction regression after the calibration

Every baseline the five changed prompts feed was rerun once.

| Fixture | Recall | Precision | Event type | Schema | Invented dates | Accepted gate |
|---|---|---|---|---|---|---|
| Shipping extraction (26) | 20/20 | 20/20 | 19/20 | 26/26 | 0 | pass |
| Competitors & Infrastructure (22) | 14/14 | 14/14 | 14/14 | 22/22 | 0 | pass |
| Trade Corridors (24) | 17/17 | 17/17 | 16/17 | 24/24 | 0 | pass |
| Economic Zones (24) | 15/15 | 15/15 | 15/15 | 24/24 | 0 | pass |
| Logistics (25) | 15/15 | 15/15 | 15/15 | 25/25 | 0 | pass |
| Shipping regression (5, never gated) | 4/4 | 4/4 | 3/4 | 5/5 | 0 | same as its M5 record |
| Routing: zones / logistics / macro | 7/7, 10/10, 18/18 | | | | | pass |

No rumour explosion: weak precision held at 0 false positives, and every baseline's
precision is 100%.

**Deliberate side effect.** The Shipping prompt's pinned hash moves once. The Shipping
golden inputs (context and schema) do not move.

## 9. Workflow

`.github/workflows/shadow.yml`:
- `workflow_dispatch` only, with kinds daily, weekly, status and init;
- `permissions: contents: write`;
- concurrency `shadow-state` with `cancel-in-progress: false`;
- secrets `BRAVE_SEARCH_API_KEY` and `OPENAI_API_KEY`;
- inputs passed through the environment, never interpolated into the script;
- a second checkout of `shadow-state`;
- the run's record, review and digests uploaded as a 30-day artifact;
- no delivery channel.

The M9B schedule is written as a comment (daily 05:00 and Sunday 04:30 Asia/Dubai,
`0 1 * * *` and `30 0 * * 0` UTC; UTC+4, no DST) and is **not enabled**; a test asserts
it. The workflow can only be dispatched once it is on the default branch, so its first
real run, and the `init` of the branch, happen after merge (section 14).

## 10. Artefacts, run summary and the review packet

- **On the branch.**
  - `state/story_ledger.jsonl`;
  - `shadow_runs/<run_id>/record.json` and `review.md`;
  - each domain run's existing artefacts under `runs/`: search results, queries,
    coverage, extraction decisions and usage, evidence, verdicts, plans, preflight,
    consolidation;
  - the existing digest artefacts under `digests/`: packet, structured digest with
    provenance and omissions, and Markdown.
- **Size.** The whole live scratch remote, after three daily attempts and a weekly, is
  1.1 MB.
- **Run summary** (stdout, the Actions job summary, and `record.json`): run id,
  outcome and exit code, window, domains run and not run, searches, raw results, unique
  pages, Luna candidates, developments verified, evidence searches, verdicts by
  decision, plans, ledger created and updated, reportable, errors per stage, collision
  status, retries, usage by stage (calls, tokens, reasoning, seconds), runtime, and
  record, review and digest paths. For a digest it adds status, items, Watchlist or
  Watch Ahead, omitted, exclusions by reason, words and writer usage.
- **`review.md`.** Outcome, window, attempts, error; the selected items by section with
  decisions, story ids and source links; what the writer omitted and why; what was
  excluded before the writer and why; for a weekly, carry-forwards and stories with
  nothing reportable; each blocked pair with reasons; metrics; and the M9B feedback
  checklist, which the pipeline never reads.

## 11. Live readiness smoke (28 September 2026)

**Setup.** Real Brave, Luna (`gpt-6-luna`) and Sol (`gpt-6-sol`, high effort). A scratch
bare repository stood in for the remote: `init`, then a separate clone as the runner,
then the exact CLI path M9B schedules. It was run on this development container, not
through GitHub Actions.

| # | Invocation | Outcome | What it shows |
|---|---|---|---|
| 1 | `daily` | **FAILED_PROVIDER** (exit 5), 27.8 min | Shipping and Government completed (13 CREATEs staged). One Sol verification call in the third domain timed out on all 3 attempts at the provider's 30 s default. The run stopped at once: record FAILED pushed, durable ledger still empty, no digest. **Defect fixed** (`8033e56`): every Sol stage gets 300 s, as the Sol writers already did |
| 2 | `daily` (a retry of a FAILED day) | **BLOCKED_COLLISION** (exit 3), 8.4 min | Restarted cleanly from the untouched state. The Shipping preflight refused two CREATEs (below); nothing applied, no digest, diagnostics kept |
| 3 | `daily` again | BLOCKED_COLLISION, **no API call** | The blocked day does no work without `--retry-blocked`; remote head unchanged |
| 4 | `weekly --week-ending 2026-09-27` | WAITING_ON_BLOCKED (exit 4) | **Defect found**: it waited on a day *after* its week. Fixed (`d4291d7`): a weekly waits only on blocked days it covers or follows |
| 5 | `daily --retry-blocked` | BLOCKED_COLLISION, 8.6 min | The same pair again; recorded as attempt 3 |
| 6 | `weekly` (20-27 Sep) | **COMPLETED** (exit 0) | Low-news week, no writer call, record and digest committed |
| 7 | `weekly` again | **ALREADY_COMPLETED** | No commit; remote head unchanged |
| 8 | `resolve --abandon --reason …` | **ABANDONED** | The operator's closure, committed with its reason |
| 9 | `daily` again | ABANDONED, no API call | The settled day is a no-op |

**The collision.** Both copies were Shipping, `INSURANCE_CHANGE`, and both were judged
NEW, reportable and worth tracking:
- *Quoted tanker insurance premiums rise sharply for ports south of Yanbu* (MarineLink;
  premiums near Jizan, and 6-9% for Hormuz transits);
- *Shipping insurance costs for Gulf-bound cargo rise at least 80% in six months*
  (AGBI).

They share only "Strait of Hormuz" and the words "insurance, rise". Plausibly one broad
development (the Gulf war-risk insurance surge) reported with different figures, or
plausibly two. That is exactly the uncertainty the preflight exists to hand to a person.
Attempt 1 had cleared Shipping; attempts 2 and 3 were refused. The runbook's retry was
spent on the extraction-variance hypothesis, the block recurred, and the day was
abandoned. No evidenced alias resolves it, and the preflight was not weakened.

The branch's audit trail is 6 commits: init, FAILED, BLOCKED, BLOCKED, weekly
COMPLETED, ABANDONED. The canonical ledger checksum was unchanged throughout.

## 12. Usage and runtime (recorded, not gated)

| Attempt | Brave collection | Evidence searches | Luna calls (in / out tokens) | Sol calls (in / out / reasoning) | Runtime |
|---|---|---|---|---|---|
| 1 (2 domains) | 49 queries, 151 results | 62 | 124 (299k / 31k) | 29 (144k / 23k / 15k) | 27.8 min |
| 2 (Shipping) | 19, 80 | 34 | 59 (149k / 19k) | 16 (79k / 13k / 8k) | 8.4 min |
| 3 (Shipping) | 19, 80 | 34 | 59 (149k / 18k) | 15 (74k / 14k / 10k) | 8.6 min |
| Weekly (empty) | 0 | 0 | 0 | 0 | 0 s |

**Full-day estimate.** Shipping took about 9 min and Government about 7 min, so a full
seven-domain day should take about an hour. That is well inside the workflow's 240-min
timeout and a daily run's local-midnight limit. Cost reads $0 because no pricing is
configured, not because the runs were free.

## 13. Regression and quality

- `ruff check`, `ruff format --check` and strict `mypy` are clean.
- **2,272 tests pass with 100% coverage** (2,169 at M8), network-free. The suite makes
  no external call and never touches the canonical ledger.
- The shared `Registries` loader moved from `e2e/harness.py` to `shadow/pipeline.py`
  (the harness imports it); nothing else in M8 changed.
- The M8 frozen scenario, the M6/M7 fixtures, the MONITOR semantics, the macro
  lifecycle, duplicate protection and every domain's tests pass unmodified. The
  exceptions are the M8 test that pinned the quota bug, the Exa 402 test and the
  Shipping prompt pin, each changed deliberately.

## 14. Known limitations and M9B prerequisites

**Decisions needed from you before M9B** (M9A cannot formally close without them):

1. **Recurring genuine collisions can stall the shadow period.**
   - The live day showed a real, recurring collision between two plausibly related
     developments.
   - Abandoning releases the day, but the next day's search (7-day freshness) is likely
     to find both pages again, so days may keep blocking until the coverage ages out.
     While blocked, reporting pauses by design.
   - Options:
     - (a) accept this for M9B and measure how often it happens;
     - (b) approve a narrow, audited operator decision on a reviewed pair (a change to
       ADR-0019's procedure, not a weaker preflight);
     - (c) something else.

   Nothing was built for (b) without your decision.
2. **The early-signal invented-date gate** missed by one on the run of record (model
   variance by an unchanged repeat). Accept that classification, or ask for another
   measurement.

**Still to observe live** (proven offline, not yet on real output):
- a COMPLETED daily with content and its same-window rerun;
- sequential continuity across two real days;
- a weekly with content.

These need a day whose batch the preflight accepts.

**Operational follow-ups for activation** (not design gaps):
- the first `workflow_dispatch` run needs the workflow on `main`, the two repository
  secrets, and `kind: init` once;
- then enable the commented schedule (M9B).

**Known limitations:**
- A retried FAILED day repeats every domain.
- A day that could not complete is not backfilled.
- The branch grows with each day's artefacts; M10 decides retention.
- A Brave quota error cannot be told from throttling (bounded, then aborts).
- The M8 limitations stand: duplicate stories through extraction variance, and which
  date an announced future action carries.

**M9B has not started. No recurring schedule is enabled. Nothing was delivered to
anyone.**
