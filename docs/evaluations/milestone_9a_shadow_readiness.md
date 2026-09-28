# Milestone 9A - Shadow Operation Readiness

M9A prepares the complete V1 system to run on a schedule for 7-14 days without
publishing anything (M9B). It is operational hardening. It adds no domain, it does not
tune a digest, it does not start the shadow period, and it does not judge the product.
The design is ADR-0029; operations are in
[`../operations/shadow_runbook.md`](../operations/shadow_runbook.md).

## Verdict

**M9A is not closed.** One readiness gate is not met, and it needs your decision.

- **Machine and system correctness: every objective gate holds offline.** The suite is
  network-free at 100% coverage. It covers end-to-end daily and weekly orchestration
  through the real stages, on a real Git remote.
- **Deterministic windows (closeout item 1): done.** A daily reports one fixed Asia/Dubai
  calendar day, derived from its run id alone (section 2).
- **Audited ALLOW_DISTINCT (closeout item 2): done.** It is narrow, exact-pair and
  persisted on the shadow branch (section 5).
- **Live COMPLETED daily with a same-window ALREADY_COMPLETED rerun (closeout item 3):
  not met.** Two live attempts on the fixed window 2026-09-27 were both refused by the
  CREATE-collision preflight (section 11).
  - The pairs were *genuine* duplicates: one development reported by two outlets, which
    conservative consolidation kept apart.
  - ALLOW_DISTINCT exists only for pairs that are different developments, so it was
    correctly not used.
  - No approved mechanism resolves a genuine duplicate except abandoning the day.
  - The diagnostic reproduction in section 14 shows the same pattern in Economic Zones.
    It is the dominant readiness risk for M9B: **MUST_FIX_BEFORE_M9B, pending your
    decision** (section 15).
- **Early signal: an explicitly approved exception**, not a passed gate (section 7).
- **Forensic diagnosis of the three live misses (closeout item 4): done**, on a
  separately labelled diagnostic reproduction. The original run's artefacts are not
  available (section 14).
- **M9B has not started, and no recurring schedule is enabled.**

## Frozen objective gates

Set and committed before the live readiness run (`e0d3836`); the early-signal gates
before its first run (`8d033a4`).

| Area | Gate | Result |
|---|---|---|
| Provider | `insufficient_quota` non-retryable, one attempt | **pass** (tests; section 1) |
| Provider | auth and quota never retried | **pass** |
| Provider | transient retries bounded (3), attempt count observable | **pass**; live: a timeout surfaced as "after 3 attempts" |
| Run safety | deterministic run id and window; a completed run's record persists | **pass** (tests; live records) |
| Run safety | a repeated completed window is a no-op | **pass** (tests daily and weekly; live weekly) |
| Run safety | failed never COMPLETED; blocked never COMPLETED | **pass** (tests; 5 live attempts) |
| State | persists across separate executions | **pass** (separate clones in tests; live commits on a remote) |
| State | canonical ledger byte-identical | **pass**: `e3b0c442…` before and after everything |
| State | concurrency serialised; a lost race fails safely | **pass** (workflow group; push refused in tests) |
| Collision | blocked run keeps diagnostics, no digest; procedure documented | **pass** (live, 4 times) |
| Collision | ALLOW_DISTINCT: exact pair only, audited, persisted, near-different pair still blocks | **pass** (tests; section 5) |
| Early warning | early-signal gates | **approved exception**: 5 of 6 on the run of record; invented dates 1 (section 7) |
| Early warning | touched extraction baselines still pass | **pass** (section 8) |
| Reporting | Daily and Weekly complete; Weekly reads retained dailies; review artefacts | **pass** offline. Live: a weekly completed; no daily completed |
| Workflow | manual workflow exists; no schedule | **pass** (a test asserts no `schedule:`) |
| Live smoke | a live daily COMPLETED, then the same window rerun is `ALREADY_COMPLETED` | **not met**: genuine-duplicate collisions (section 11) |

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

## 2. Run identity and reporting windows (closeout item 1)

**Rule.** The window is a pure function of the run id and the configured timezone. It is
fixed before any call, and never taken from the clock, the retry time or when a model
finished.

| Run | Id | Window (Asia/Dubai, `[start, end)`) |
|---|---|---|
| Daily for run date D | `shadow-daily-<D>-asia-dubai` | `D-1 00:00` to `D 00:00` |
| Weekly ending Sunday E | `shadow-weekly-<E-7>-<E>-asia-dubai` | `E-7 00:00` to `E 00:00`, exactly the dailies for run dates `E-6` to `E` |

**Exact windows used live.**
- `shadow-daily-2026-09-28-asia-dubai`: 2026-09-27 00:00 to 2026-09-28 00:00 Asia/Dubai.
  That is 2026-09-26 20:00Z to 2026-09-27 20:00Z. Both attempts, 26 minutes apart,
  reported exactly this window.
- The week containing it: `shadow-weekly-2026-09-27-2026-10-04-asia-dubai`, the dailies
  for 2026-09-28 to 2026-10-04.

**Logical time.**
- Verdicts are stamped with the run's logical time: the last hour of its window
  (`window.end - 1h`, plus one second per verdict), the M8 harness convention.
- Every verdict therefore belongs to its own day, whenever the run executed.
- The real start and end times of each attempt are kept in `record.json`.
- Search freshness stays a retrieval filter (7 days), unchanged.

**Enforcement.**
- `window_for(run_id)` derives the window. A record whose stored window or kind
  disagrees with its id is refused on load (`RunIdentityError`).
- A daily whose window has not yet closed is refused (`FAILED_CONFIG`).
- A daily for a day earlier than a completed one is refused (`FAILED_CONFIG`), so days
  complete in window order.
- FAILED and BLOCKED retries recompute the same window from the same id.
- A weekly waits (`WAITING_ON_DAILY`, exit 8) until all seven of its dailies are
  COMPLETED or ABANDONED, and composes from exactly those.

**Regression tests.**

| Test | Where |
|---|---|
| the same run id always gives the same window | `test_shadow_state.py::test_daily_and_weekly_ids_name_kind_window_timezone_and_mode` |
| consecutive dailies have no gap and no overlap | `…::test_consecutive_daily_windows_have_no_gap_or_overlap` |
| seven dailies compose exactly one weekly | `…::test_seven_daily_windows_compose_exactly_one_week` |
| a run id / window mismatch is refused | `…::test_a_record_whose_window_does_not_match_its_run_id_is_refused` |
| a retry hours later reports the identical window and stamps | `test_shadow_orchestrator.py::test_a_retry_hours_later_reports_the_identical_window_and_stamps` |
| days run in window order only; unclosed day refused | `test_shadow_orchestrator.py::TestWindowRules` |
| verdicts sit in the last hour of the window | `test_shadow_state.py::test_logical_stamps_sit_in_the_last_hour_of_the_window` |

This replaces the first M9A design: a rolling window from the previous completed
daily's end to the moment verification finished. That design made the window depend
on runtime and made a retried day's window differ from the first attempt's. The
"27 Sep 11:10 to 28 Sep 11:10" digest in section 14 had that shape.

## 3. Lifecycle, completion and retries

- **Durable statuses:** COMPLETED, BLOCKED, FAILED, ABANDONED.
- **Outcomes and exit codes:**

  | Outcome | Exit |
  |---|---|
  | COMPLETED, ALREADY_COMPLETED, ABANDONED, DECISION_RECORDED | 0 |
  | FAILED_PIPELINE | 1 |
  | FAILED_CONFIG | 2 |
  | BLOCKED_COLLISION | 3 |
  | WAITING_ON_BLOCKED | 4 |
  | FAILED_PROVIDER | 5 |
  | FAILED_VALIDATION | 6 |
  | FAILED_STATE_PERSISTENCE | 7 |
  | WAITING_ON_DAILY | 8 |
- **The record.** `record.json` is written last. It holds:
  - every attempt: times, outcome, error classification, base commit, domain runs, and
    the waivers used;
  - the window, the code commit, and the config and prompt fingerprint;
  - the shadow ledger checksums, the canonical ledger checksum, and the summary.
- **Retry contract.** Tests pin that:
  - a completed daily or weekly is not reprocessed: ledger bytes, digest files, branch
    head and model-call counts are unchanged;
  - an untracked reportable development is not published twice;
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
  around every run, and a change fails it before promotion (tested).
- **Staging.** Plans apply to `.staging/story_ledger.jsonl` through the unchanged
  `apply_plans`. Only a COMPLETED run `os.replace`s it over the durable file, after the
  digest validates and is written. Both live attempts staged Shipping's and
  Government's CREATEs, were refused in the third domain, and left the durable shadow
  ledger empty (0 bytes).
- **Concurrency.** The workflow concurrency group `shadow-state`, with
  `cancel-in-progress: false`, serialises Daily and Weekly. Git compare-and-swap is the
  backstop.

## 5. Blocked runs and collision decisions (closeout item 2)

A collision-refused day becomes BLOCKED:
- it applies nothing to the durable ledger and writes no digest;
- it keeps every domain run's artefacts (`mutation_preflight.json` with the pairs);
- `review.md` lists each pair with its fingerprint, headlines, reasons and each side's
  source URLs.

**Later runs.** A later daily waits (`WAITING_ON_BLOCKED`), and so does a weekly whose
week covers the blocked day. A plain rerun of the blocked day does no work.

### ALLOW_DISTINCT: a narrow, audited false-positive resolution

Flow: `BLOCKED_COLLISION` → inspect → `allow-distinct` → `daily --retry-blocked`.

- **Stable fingerprint.** `collision_fingerprint` hashes the two sides' canonical source
  URLs: each side sorted, the pair sorted. The result is `cfp_` + 32 hex characters.
  - It never uses run ids, candidate ids or group ids, which change on every attempt.
  - The same two sets of pages give the same fingerprint on any retry.
  - A side reported by any different set of pages is a different pair.
- **Explicit and audited.** The command is
  `python -m daily_digest.shadow allow-distinct --run <id> --fingerprint <cfp_…> --reviewer … --reason …`.
  - It is refused unless the run is BLOCKED and that exact fingerprint is one of the
    pairs the run reported.
  - A reviewer and a reason are required, and a pair can be decided only once.
  - It writes `collision_decisions/<fingerprint>.json` on the shadow branch in its own
    commit (`shadow: ALLOW_DISTINCT <fp> for <run>`). The record holds the run, the
    reviewer, the reason, the time, both headlines, both source lists and the reasons.
  - It returns `DECISION_RECORDED` and changes nothing else: the day stays BLOCKED
    until retried.
- **Applied narrowly.** On a retry, `run_domain` loads the decisions and computes each
  collision's fingerprint.
  - Only an exact match is waived: `apply_plans(allowed_collisions=…)` skips that pair,
    and every other pair still refuses the whole batch.
  - Waived pairs are written to `collision_waivers.json` in the domain run, to
    `Attempt.waivers_used`, and to the run's `review.md`.
- **Never.** No wildcard, entity-level, domain-level or automatic exemption. The
  preflight is not weakened, and ALLOW_DISTINCT is never used for two reports of one
  development. If the operator cannot confidently say the pair is distinct, the day stays
  BLOCKED or is abandoned. ADR-0019 is amended accordingly, and ADR-0029 records it
  (decision 6a).

**Tests** (`tests/test_collision_decisions.py`, all network-free):

| Requirement | Test |
|---|---|
| the fingerprint is stable and names only the two sides' sources | `TestFingerprint::test_it_is_stable_and_names_only_the_two_sides_sources` |
| a different source is a different pair | `TestFingerprint::test_a_different_source_is_a_different_pair` |
| an unresolved pair blocks | `TestApplyPlans::test_without_a_decision_the_pair_is_refused_as_before` |
| the reviewed exact pair proceeds | `TestApplyPlans::test_the_exact_reviewed_pair_is_applied` |
| an unrelated decision waives nothing | `TestApplyPlans::test_an_unrelated_decision_waives_nothing` |
| blocked → decision → retry on a **fresh runner** completes, records the waiver, canonical untouched | `TestShadowProcedure::test_blocked_inspect_allow_distinct_retry` |
| a near-different pair still blocks | `TestShadowProcedure::test_a_near_but_different_pair_still_blocks` |
| refused unless BLOCKED, reported, and with a reviewer | `TestShadowProcedure::test_a_decision_is_refused_unless_it_names_a_reported_pair_with_a_reviewer` |
| records validate their fingerprint | `TestShadowProcedure::test_decision_records_validate_their_fingerprint` |
| an unpushable decision is a persistence failure | `TestShadowProcedure::test_a_decision_that_cannot_be_pushed_is_a_persistence_failure` |

**The recurring live Shipping pair.** This was the tanker-premium pair that blocked the
morning sandbox. It did **not** recur on the fixed-window runs: Shipping cleared the
preflight on both attempts. No ALLOW_DISTINCT decision was needed or recorded, so the
live validation case for ALLOW_DISTINCT did not arise. Section 14 records the pair's
analysis. The C&I pairs that did block were genuine duplicates, for which
ALLOW_DISTINCT is the wrong tool (section 11).

## 6. Daily and Weekly orchestration

**Daily.** All seven domains in configured order with the full configured query set (no
manual queries, no fixtures). Each domain runs through the existing `run_domain`
composition:

```text
build_domain_queries -> Collector -> CandidateExtractor
  -> consolidate -> EvidenceGatherer -> CandidateVerifier
  -> check_group_plans -> find_create_collisions -> apply_plans (staged)
  -> the existing artefact writers
```

Then the existing Daily Digest steps run on the domain runs' verdicts.

**Weekly.** It reads the retained completed daily runs (only their final attempt's
domain runs) and the shadow ledger. It never searches, verifies or writes a ledger; the
ledger checksums are checked around it.

**Offline end-to-end tests** (scripted network, real stages):
- seven domains;
- sequential days on separate runners, where a later day's UPDATE extends the earlier
  story;
- a weekly over the settled days: one bundle per story, 0 searches.

## 7. Early-signal extraction readiness

**Fixture.** `evals/cases/early_signal_extraction_v1.jsonl` has 26 cases across all
seven domains:
- 13 credible developing signals;
- 6 established future actions;
- 7 weak traps.

It measures candidate admission only.

| Gate (frozen) | Run 1 (before) | Run 2 (after calibration, **of record**) | Repeat of run 2, unchanged |
|---|---|---|---|
| Developing recall ≥ 90% | 6/13 (46%) | **13/13** | 13/13 |
| Established future = 100% | 6/6 | **6/6** | 6/6 |
| Weak false positives = 0 | 0 | **0** | 0 |
| Schema = 100% | 100% | **100%** | 100% |
| Provider failures = 0 | 0 | **0** | 0 |
| Invented dates = 0 | 0 | **1** | 0 |

**Run 1's seven misses.** No fixture defect and no domain boundary issue. Each of the
five affected prompts described only decided stages, so talks, a consideration, a
commissioned study and a formal proposal were declined. That is an extraction prompt
gap around credible developing signals, the one case the calibration policy allows.

**The one calibration** (`45b1c9e`). One shared "credible developing signals are
candidates" rule was added identically to the Shipping, Competitors & Infrastructure,
Trade Corridors, Economic Zones and Logistics prompts. It keeps weak material out, it
describes the stage as reported, and it never decides MONITOR.

### Approved exception: the invented-date gate

Approved by the product owner as a documented stochastic model-variance exception.

- **The frozen run of record is unchanged:** 13/13 developing recall, 6/6 established
  future actions, 0 weak false positives, **1 invented date**. The date is on es-08, a
  carrier "considering" a call: the snippet gives no date, and Luna returned the
  publication date.
- **The unchanged repeat had 0 invented dates.**
- **The previous extraction regressions remained within their accepted gates**
  (section 8).
- **Classification:** stochastic model variance. No further tuning; the fixture was not
  recalibrated or rerun to obtain a passing score.
- **The frozen invented-date gate did not pass.** M9A may close with this explicitly
  approved exception only if every other readiness gate passes. Section 11's live gate
  does not yet pass.
- **To monitor during M9B:** whether extraction-origin date errors survive
  verification. The first data point is the section 14 diagnostic:
  - Luna gave two ALIF pages their publication date as the event date;
  - Sol refused both ("publication date cannot be used as the event date",
    `confirmed_event_date` null);
  - so neither reached a verdict.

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

The M9B schedule is written as a comment and is **not enabled**; a test asserts it:
- daily 05:00 Asia/Dubai, `0 1 * * *`, reporting the previous calendar day;
- weekly Sunday 07:30 Asia/Dubai, `30 3 * * 0`, after Sunday's daily.

The workflow can only be dispatched once it is on the default branch.

## 10. Artefacts, run summary and the review packet

- **On the branch.**
  - `state/story_ledger.jsonl`;
  - `shadow_runs/<run_id>/record.json` and `review.md`;
  - `collision_decisions/<fingerprint>.json`;
  - each domain run's existing artefacts under `runs/`;
  - the existing digest artefacts under `digests/`.
- **Run summary** (stdout, the Actions job summary, `record.json`): run id, outcome and
  exit code, window, domains run and not run, searches, raw results, Luna candidates,
  verdicts by decision, plans, ledger created and updated, reportable, errors per stage,
  collision status with pairs and waivers, retries, usage by stage, runtime, paths.
- **`review.md`.** Outcome, window, attempts, error; selected and omitted items; each
  blocked pair with fingerprint, source URLs and reasons; waivers used; metrics; the M9B
  feedback checklist, which the pipeline never reads.

## 11. Live readiness (28 September 2026)

Real Brave, Luna (`gpt-6-luna`) and Sol (`gpt-6-sol`, high effort). A scratch bare
repository stood in for the remote: `init`, a separate clone as the runner, then the
exact CLI path M9B schedules. It ran on this development container, not GitHub Actions.

### 11a. Closeout run on the fixed window (the run of record)

Fresh sandbox. Canonical ledger before: `e3b0c442…`.

| # | Invocation | Outcome | Runtime |
|---|---|---|---|
| 1 | `daily --date 2026-09-28` | **BLOCKED_COLLISION** (exit 3) in Competitors & Infrastructure, 4 pairs | 26.7 min |
| 2 | `daily --date 2026-09-28 --retry-blocked` (the runbook's one retry) | **BLOCKED_COLLISION** (exit 3) in Competitors & Infrastructure, 2 pairs | 25.8 min |

| | Attempt 1 | Attempt 2 |
|---|---|---|
| Window | 2026-09-27 00:00 to 2026-09-28 00:00 Asia/Dubai | identical |
| Domains run | Shipping, Government & Regulation, Competitors & Infrastructure | identical |
| Not run | Trade Corridors, Economic Zones, Logistics, Macro | identical |
| Searches / raw results | 75 / 271 | 75 / 273 |
| Luna candidates | 58 | 51 |
| Verified | 51 (NEW 16, MONITOR 9, STALE 25, REJECT 1) | 48 (NEW 16, MONITOR 8, STALE 23, REJECT 1) |
| Plans | CREATE 20 | CREATE 19 |
| Reportable | 22 | 20 |
| Errors (collection / extraction / verification) | 0 / 0 / 0 | 0 / 0 / 0 |
| Shipping preflight | clear | clear |
| Government preflight | clear | clear |
| Luna calls / Sol calls | 230 / 51 | 231 / 48 |

**The pairs.** Every pair is one development reported by different outlets:

| Fingerprint | Development | Sides | Why consolidation kept them apart |
|---|---|---|---|
| `cfp_82e9637a…` (both attempts) | L'IMAD increases its stake in AD Ports Group | meconstructionnews vs pressbee; "L'IMAD Holding Company" vs "L'imad" | the extended-names guard: "L'IMAD Holding Company" reads as a different company extending "L'imad" |
| `cfp_21922192…`, `cfp_36f2b522…`, `cfp_8617a67e…` (attempt 1) | TiL selected for Dunkirk's second container terminal | worldcargonews, allaboutshipping, lavoixdunord | extended names ("Port of Dunkirk's second container terminal" vs "Second Container Terminal"); exclusive entities on each side ("Port of Dunkirk Authority" vs "Conseil de surveillance du port") |
| `cfp_eaf19c32…` (attempt 2) | the same TiL selection | the two English outlets merged this time; lavoixdunord (French) separate, typed OTHER_PORT_TERMINAL_DEVELOPMENT vs CONCESSION_TENDER | exclusive entities on each side |

The rule replay was checked by running the unchanged `_compare` on the stored
candidates. These are the documented conservative misses (ADR-0019: "a missed merge is
an accepted conservative miss"). The preflight then did its job: it refused to open two
stories for one development.

**Why nothing further was done.**
- ALLOW_DISTINCT would assert that one development is two. That is false, and it would
  put duplicate stories in the shadow ledger, so it was not used.
- There is no evidenced alias for "L'imad", and none is added from memory.
- The runbook's retry was spent, and the day stays BLOCKED for your decision. It was
  not abandoned, so that the decision can still be exercised on it.

**Continuity.** The shadow branch audit trail is 3 commits: `dacc134` init, then
`cb3f39a` BLOCKED, then `386339f` BLOCKED. The durable shadow ledger is 0 bytes, because
nothing was promoted. The canonical ledger was `e3b0c442…` before and after.

**Not observed live, therefore:**
- a COMPLETED daily with content;
- the same-window `ALREADY_COMPLETED` for a daily (zero calls, zero ledger change, no
  second digest, remote head unchanged);
- live sequential continuity.

All are proven offline, including a separate runner retrying the completed window
(`test_a_separate_runner_retrying_the_window_also_does_nothing`). None is claimed live.

### 11b. Morning sandbox (superseded window semantics)

The earlier sandbox ran before the window change, so its day id was settled under the
old rolling-window rule. It is kept as a record of the failure paths, not as the run of
record.
- FAILED_PROVIDER: a Sol timeout at 30 s. Fixed by giving every Sol stage 300 s
  (`8033e56`).
- BLOCKED_COLLISION twice, on the Shipping tanker-insurance pair (section 14).
- WAITING_ON_BLOCKED. A weekly-sequencing defect was found and fixed (`d4291d7`).
- A weekly COMPLETED, then ALREADY_COMPLETED with the remote head unchanged.
- The day was ABANDONED with a reason.

## 12. Usage and runtime (recorded, not gated)

| Attempt | Brave collection | Luna calls (in / out tokens) | Sol calls (in / out / reasoning) | Runtime |
|---|---|---|---|---|
| 11a-1 (3 domains) | 75 queries, 271 results | 230 (617k / 58k) | 51 (269k / 39k / 25k) | 26.7 min |
| 11a-2 (3 domains) | 75 queries, 273 results | 231 (621k / 56k) | 48 (252k / 37k / 24k) | 25.8 min |

**Full-day estimate.** Three domains take about 26 min, so seven should take about an
hour. That is well inside the workflow's 240-minute timeout. Cost reads $0 only because
no pricing is configured.

## 13. Regression and quality

- `ruff check`, `ruff format --check` and strict `mypy` are clean.
- **2,295 tests pass at 100% coverage** (1 live integration test deselected), network-free. It makes no external call and
  never touches the canonical ledger.
- The M8 frozen scenario, the M6/M7 fixtures, the MONITOR semantics, the macro
  lifecycle, duplicate protection and every domain's tests pass. Deliberate changes:
  - the M8 quota test;
  - the Exa 402 test;
  - the Shipping prompt pin;
  - `apply_plans` gained an `allowed_collisions` argument, empty by default, so every
    existing caller behaves as before.

## 14. Forensic diagnosis of three live misses (closeout item 4)

**The original artefacts are unavailable.** The "28 Sep live Daily Digest (27 Sep 11:10
to 28 Sep 11:10)" was not produced in this container: no run directory, digest or
record for it exists here, and no daily completed in this session. Its window shape
matches the superseded rolling-window design (section 2). The historical run was
**not** recreated and is not presented as the same run.

**What the evidence is instead:**
- (a) the retained artefacts of every live domain run made on 28 Sep in this session:
  4 Shipping, 3 Government, 2 Competitors & Infrastructure;
- (b) a separately labelled **DIAGNOSTIC REPRODUCTION** run on 28 Sep, about 12:40 UTC,
  after the live runs, never concurrently. For each relevant domain it ran:
  - the configured production queries;
  - 1-2 human diagnostic queries per case, never added to production;
  - the real Luna extractor, consolidation, evidence gatherer and Sol verifier;
  - against an empty scratch ledger, so nothing was applied anywhere.

### Case A - Dubai RTA / Dubai Police truck restrictions from 1 October

| Question | Finding |
|---|---|
| Brave returned it? | **Yes**, repeatedly, but only to other domains |
| Which query? | `source:mediaoffice-ae` and `source:gulfnews-com` in all 4 Shipping runs; `source:mediaoffice-ae` in Competitors & Infrastructure. **Never** in any of 3 Government & Regulation runs |
| That URL or another? | mediaoffice.ae (the Dubai Media Office release, a TIER_1 government source) and gulfnews.com. The WAM and The National pages were not returned |
| Luna candidate? | Shipping and C&I: **not a candidate**, correctly for their scope. Diagnostic, G&R extractor on the same retained pages: **candidate on both**, REGULATION_ADOPTED, business line LOGISTICS, no event date (no invented date) |
| Domain / type? | Government & Regulation, REGULATION_ADOPTED |
| Consolidated? / historical match? / evidence / Sol / eligibility / mutation / packet / selection | Not reached in production: G&R never retrieved it. Diagnostic (8 pages via human queries): 3 groups (5 + 2 + 1), the same development split by entity strings; no shortlist (empty ledger); Sol **NEW, report_eligible true, should_track true** on all three ("changes truck operating conditions across Dubai"); event date null (the 1 October effective date recognised, the announcement date not invented); 3 CREATEs, which the preflight would refuse |

- **Why G&R missed it.** Its `mediaoffice.ae` sweep appends
  `(regulation OR decree OR law OR resolution OR customs OR tariff OR "free zone" OR investment OR incentive OR trade)`.
  The page is titled "…Announce Truck Movement Restrictions…", with none of those words.
  No G&R thematic query covers road or freight-operating restrictions.
- **Primary failure point: RETRIEVAL_QUERY_GAP** (Government & Regulation).
- **Architecture.** G&R's prompt covers actions with a consequence for "logistics …
  or business operating conditions", the UAE first. Nothing excludes an emirate
  authority, and the Dubai Media Office is already one of G&R's mandatory sources.
  So G&R does intend sub-national freight rules.
- **How such rules are discovered today.** Only through the source sweeps' vocabulary,
  which is legal-instrument words, so operational restrictions fall through.
- **Why no other domain catches it.** Pages retrieved by another domain are not handed
  across (by design: each domain retrieves its own, ADR-0014).
- **Smallest fix (not implemented).** Add `restrictions` to G&R's
  `source_sweep_terms`: one config word, followed by a G&R retrieval re-baseline.
  - **Probe.** G&R's exact `mediaoffice.ae` sweep with `restrictions` appended, run as
    a diagnostic query, returned the Dubai Media Office release. The unchanged sweep did
    not return it in any of the 3 G&R runs.
  - **Caveat.** Retrieving it would add one more reportable development, and also one
    more multi-outlet split. The fix therefore depends on the genuine-duplicate decision
    below.

### Case B - SCZone digital truck yard at Sokhna (with Nafeza)

| Question | Finding |
|---|---|
| Brave returned it? | **Yes** in the diagnostic's production queries. None of today's live runs reached Economic Zones (every attempt blocked earlier) |
| Which query? | `zone:suez-canal-economic-zone` (the configured zone query): dailynewsegypt 26 Sep, newsbeep, see.news |
| That URL or another? | dailynewsegypt (the cited source); arabfinance was not returned; diagnostic queries also found enterpriseam and logupdateafrica |
| Luna candidate? | **Yes**: ZONE_INFRASTRUCTURE_MILESTONE, entities SCZone, Sokhna Port, Nafeza, no event date. see.news was declined, a thin snippet |
| Domain / type? | Economic Zones & Industrial Cities / ZONE_INFRASTRUCTURE_MILESTONE |
| Consolidation | dailynewsegypt + newsbeep merged into one group. enterpriseam (diagnostic) formed a separate group, with entities "Ain Sokhna" vs "Sokhna Port" |
| Historical match / evidence | no shortlist (empty ledger); 10-15 evidence results |
| Sol verdict | **NEW, report_eligible true, should_track true**: "a signed contract for an EGP 1bn-plus digital truck yard … a substantial logistics-infrastructure commitment". Date unknown, correctly not taken from publication. The logupdateafrica "Nafith to develop truck yard" page was STALE (a February concession restated) |
| Mutation / packet / selection | CREATE. It would enter the Daily packet as a New development. Not observable end to end: no daily completed |
| Trade Corridors / Logistics | Neither retrieves it with production queries. Logistics' extractor declines it |

- **Primary failure point: not identifiable.** The original artefacts are unavailable,
  and the reproduction passes every stage from retrieval to a reportable CREATE.
- **The only failure observed today** is run-level: Economic Zones never ran, because
  every live attempt was refused earlier by a collision.
- For the historical digest, the plausible points are REPORTING_SELECTION (the writer
  omitted it under the caps) or the run not reaching Economic Zones. Neither can be
  shown without the artefacts.
- **The reproduction also shows the M9B blocker.** Two outlets for one contract formed
  two CREATE groups, which the preflight would refuse.
- **Single owner: Economic Zones & Industrial Cities.** The development is a zone
  authority's own tenant-serving infrastructure (ZONE_INFRASTRUCTURE_MILESTONE). It is
  not a port berth (C&I), not a corridor-level link (Trade Corridors), and not a
  logistics provider's facility (Logistics). The routing replay agrees: TC and
  Logistics decline it.
- **Recommendation: no change.**

### Case C - Robo.ai / ALIF Holding Phase I industrial park groundbreaking, Umm Al Quwain

| Question | Finding |
|---|---|
| Brave returned it? | **No** with production queries (Economic Zones: 30 queries, 95 results; Logistics: 23 queries, 114 results; Trade Corridors: 22 queries, 92 results). **Yes** with the diagnostic query: prnewswire (the Nasdaq-listed company's release), stocktitan, gdnonline, gccbusinessnews, wilayah, moomoo, gurufocus |
| Which query? | diagnostic only: `ALIF industrial park Umm Al Quwain groundbreaking` |
| Luna candidate? | **Yes**, 7 of 9 pages: ZONE_INFRASTRUCTURE_MILESTONE. Two gave 2026-09-25, the publication date, as the event date: an extraction-origin date error |
| Consolidation | 3 groups (5 + 1 + 1): the same development, split by entity strings ("ALIF Holding Group Industrial Park" / "ALIF Holding Industrial Park" / "UAE Industrial Park") |
| Sol verdict | **NEW, should_track true, report_eligible false** on all three: a roughly 8,845 m² first phase, "not shown to be a major addition to zone capacity"; construction start not established. Sol **refused the extraction-origin dates** (`confirmed_event_date` null) |
| Mutation | 3 CREATEs, which the preflight would refuse |

- **Primary failure point: RETRIEVAL_QUERY_GAP.**
  - ALIF is in no registry. That is correct: a new entrant is discovered through
    thematic and media queries, never by adding it to an entity list.
  - `theme:industrial-cluster` has no groundbreaking terms ("launch OR opens OR
    expansion OR inaugurated").
  - `theme:gulf-factory-investment` has "breaks ground" but requires factory and zone
    words.
- **Decisive point, had it been retrieved: MATERIALITY_VERIFICATION_JUDGEMENT.** Sol
  would track it but not report it. That judgement is consistent with the Economic
  Zones materiality rule (scale and capacity), and whether executives want it is an M9B
  product question. It is not tuned now.
- **Smallest fix (not implemented).** Add `groundbreaking OR "breaks ground"` to
  `theme:industrial-cluster`. On its own it would add a tracked, unreported story, and a
  collision.

### The tanker-insurance "duplication"

- **The two pages.** MarineLink: quoted tanker premiums for ports south of Yanbu,
  Jizan about 1% → up to 7%, Hormuz 6-9%. AGBI: insurance cost for Gulf-bound cargo
  +80% in six months, a construction-sector analysis.
- **How they were handled.** Both were Shipping INSURANCE_CHANGE, NEW, reportable and
  tracked. They shared only "Strait of Hormuz" and the words "insurance, rise".
  Consolidation kept them apart, and the preflight flagged them.
- **Verdict: separate events, and conservative dedup as designed.** They are two
  different measures (hull war-risk premiums for tankers vs cargo insurance cost for
  importers) of one broad theme. They are not one story that should have consolidated.
  Dedup is not weakened.
- **If both appear as separate items** in a digest, that is one story, one entry,
  applied to two stories. Whether executives want them bundled is an M9B review
  question.
- **On the fixed-window runs**, Shipping cleared the preflight both times.

### Classification of findings

| Finding | Class |
|---|---|
| Genuine multi-outlet duplicates block whole days, with no resolution but abandonment (section 11a; each of A, B and C would add another) | **MUST_FIX_BEFORE_M9B**, decision needed (section 15) |
| A: G&R source sweeps miss operational restrictions (`restrictions`) | **MUST_FIX_BEFORE_M9B**, if you approve the one-word config change and its G&R retrieval re-baseline |
| C: no groundbreaking terms for industrial parks | OBSERVE_DURING_M9B (the fix alone adds no reported item) |
| C: Sol's materiality for small industrial-park phases | OBSERVE_DURING_M9B (human product review; no tuning) |
| B: historical miss cause | OBSERVE_DURING_M9B (the reproduction passes; watch whether Economic Zones' reportable items reach the digest) |
| Extraction-origin date errors | OBSERVE_DURING_M9B (so far Sol refused them) |
| Tanker pair | no action: separate developments, conservative as designed |
| Pages retrieved by another domain are not handed across | V2_OR_OUT_OF_SCOPE (ADR-0014: each domain retrieves its own) |

## 15. Decisions, M9B prerequisites and known limitations

**Decision needed before M9A can close: genuine-duplicate collisions.**
- **The problem.**
  - Multi-outlet coverage of one development routinely yields entity strings that
    conservative consolidation keeps apart. The preflight then refuses the whole day.
  - This happened on both fixed-window attempts. It would happen again for A (3
    groups), B (2 groups) and C (3 groups): in the diagnostic, each of the three misses
    was itself split across CREATE groups.
  - The only resolution today is abandoning the day, which loses every domain's work.
    With 7-day freshness, the same pages are likely to return the next day.
- **Smallest proposal (not implemented).** An audited, exact-pair `SAME_DEVELOPMENT`
  decision, the mirror of ALLOW_DISTINCT:
  - It is recorded against a BLOCKED run's reported fingerprint (both sides' source
    URLs), with a reviewer and a reason.
  - On the retry, consolidation merges exactly the two groups whose sources the decision
    names, before shortlisting, so one group gives one Sol call and at most one plan.
  - It never touches the preflight: the preflight is not weakened and never picks.
  - It is deterministic, adds no model call, and is not a wildcard or an entity rule.
  - It needs an ADR-0019 amendment, because consolidation would then read a person's
    recorded decision as well as configured aliases.
- **The alternative** is to accept blocking in M9B and measure its frequency. On
  today's evidence, most days would block.

**Other M9B prerequisites:**
- a live COMPLETED daily and its same-window `ALREADY_COMPLETED` (closeout item 3),
  after the decision above;
- the G&R sweep-term decision (case A);
- activation: the workflow on `main`, the two repository secrets, `kind: init` once;
- then enable the commented schedule (M9B).

**Known limitations:**
- A retried BLOCKED or FAILED day repeats every domain.
- A day that could not complete is not backfilled.
- The branch grows with each day's artefacts; M10 decides retention.
- A Brave quota error cannot be told from throttling (bounded, then aborts).

**M9B has not started. No recurring schedule is enabled. Nothing was delivered to
anyone.**
