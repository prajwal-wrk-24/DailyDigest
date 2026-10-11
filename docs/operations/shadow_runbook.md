# Shadow operation runbook (M9A prepared it; M9B runs it on a schedule)

How to run, read and recover the scheduled shadow operation. The design is ADR-0029.
Nothing here delivers a digest to anyone: shadow digests are for human review only,
and M10 decides production distribution.

This runbook is for the Git runtime (the scheduled GitHub workflow). Moving the schedule to the
PostgreSQL runtime is a separate, staged procedure: [`cutover.md`](cutover.md).

## 1. What a run is

| | Daily | Weekly |
|---|---|---|
| Command | `python -m daily_digest.shadow daily --state-dir shadow-state [--date D]` | `python -m daily_digest.shadow weekly --state-dir shadow-state [--week-ending SUNDAY]` |
| Identity | `shadow-daily-<D>-asia-dubai` (D defaults to today, Asia/Dubai) | `shadow-weekly-<Sunday>-<next Sunday>-asia-dubai` |
| Window (fixed by the id) | the completed day before D: `[D-1 00:00, D 00:00)` Asia/Dubai | `[Sunday 00:00, next Sunday 00:00)`: the seven daily windows of run dates Monday..Sunday |
| When it may run | after its window has ended, and after every earlier completed day (window order) | when all seven days are COMPLETED or ABANDONED |
| Does | all seven domains: Brave, Luna, consolidation, evidence, Sol, preflight, `apply_plans` on a staged ledger, Daily Digest, promote | reads the retained completed daily runs and the shadow ledger, Weekly Digest |
| Never | touches `state/`, delivers anything | searches, verifies, writes a ledger |

Shadow state lives on the `shadow-state` branch (never merged into `main`):

```text
state/story_ledger.jsonl            the shadow Story Ledger
shadow_runs/<run_id>/record.json    status, window, attempts, checksums, summary
shadow_runs/<run_id>/review.md      the human review packet
runs/<research_run_id>/             each domain run's artefacts (see below)
digests/daily/<date>/<digest_id>/   digest_input.json, daily_digest.json, daily_digest.md
digests/weekly/<date>/<digest_id>/  weekly_input.json, weekly_digest.json, weekly_digest.md
```

Per domain run (`runs/<id>/`): `queries.json`, `results.jsonl`, `coverage.json`,
`errors.json` (collection); extraction decisions and usage; `verification_evidence.jsonl`,
`verification_results.jsonl`, `verification_errors.jsonl`, `ledger_mutations.jsonl`,
`mutation_preflight.json`, `consolidation.jsonl`, `consolidation_summary.json`.

## 2. One-time setup

1. Repository secrets: `BRAVE_SEARCH_API_KEY`, `OPENAI_API_KEY`. The workflow needs
   `contents: write` (it pushes to `shadow-state` only).
2. Create the branch once: run the **Shadow run** workflow with `kind: init`. It creates
   an orphan `shadow-state` worktree, writes the layout and pushes the first commit.
   Refused if the branch already exists.
   Locally instead: `git init -b shadow-state shadow-state`,
   `git -C shadow-state remote add origin <repo url>`,
   `python -m daily_digest.shadow init --state-dir shadow-state`.

Verdicts are stamped with the run's **logical time** (the last hour of its window),
so a retry hours later reports the identical window with identical stamps. The real
execution times are in `record.json` (each attempt, and each domain run in the
summary's `per_domain`).

## 3. Running by hand

- In GitHub: **Actions → Shadow run → Run workflow**, `kind: daily` (or `weekly`,
  `status`). The job summary shows the run summary; the run's record, review and
  digest are also attached as an artifact.
- Locally: `git clone --branch shadow-state <repo url> shadow-state`, then the command
  above with the two keys exported. `--local-only` runs on a plain directory and pushes
  nothing: development only, never the scheduled path.

## 4. Outcomes

| Outcome | Exit | Meaning | Action |
|---|---|---|---|
| `COMPLETED` | 0 | Everything succeeded; ledger promoted, digest written, record committed | review `review.md` |
| `ALREADY_COMPLETED` | 0 | This window already completed; nothing was processed | none |
| `ABANDONED` | 0 | An operator closed this window; nothing was processed | none |
| `DECISION_RECORDED` | 0 | An ALLOW_DISTINCT decision was committed (section 5) | retry the blocked day with `--retry-blocked` |
| `RUNTIME_BUSY` | 9 | PostgreSQL runtime only (`--runtime postgres`): another state-changing command holds the runtime lock; nothing ran | run it again when the other command has finished |
| `FAILED_PIPELINE` | 1 | Unexpected error; recorded as FAILED, nothing promoted | read the attempt's error; fix; rerun the same day |
| `FAILED_CONFIG` | 2 | Preflight failed (key, config, prompt, model stage), a day that has not ended, a day out of window order, or a bad invocation | fix the configuration or the date; rerun |
| `BLOCKED_COLLISION` | 3 | A hard collision: two stories for one indicator release (ADR-0030) | section 5 |
| `WAITING_ON_BLOCKED` | 4 | An earlier daily is BLOCKED | resolve it (section 5) |
| `FAILED_PROVIDER` | 5 | Quota, auth, missing key, or a rate limit/transient failure that outlasted 3 attempts; or every item of a stage failed | check the classification in the record; top up / rotate the key / wait; rerun the same day |
| `FAILED_VALIDATION` | 6 | The draft was refused after its repair, the packet could not be assembled, or a group got two plans | read the error; rerun the same `--date` |
| `FAILED_STATE_PERSISTENCE` | 7 | The checkout was dirty, stale or not shadow state; the push was refused because another run moved the branch; or the canonical ledger changed | nothing was pushed; rerun from a fresh checkout |
| `WAITING_ON_DAILY` | 8 | A weekly whose seven days are not all COMPLETED or ABANDONED | run or retry the missing day with `--date`, or abandon it |

A FAILED day promoted nothing, so rerunning it (`--date D`, any time, as long as no
later day has completed) starts from the untouched durable state, reports the same
window and cannot apply anything twice. A day that cannot or should not run is closed
with `resolve --abandon` (a BLOCKED or FAILED day, or a closed day that never ran). A local checkout left ahead of or behind the remote is
refused; reset it with `git fetch origin shadow-state && git reset --hard
origin/shadow-state && git clean -fd` (it is a dedicated checkout; nothing else lives
there).

## 5. Duplicates: automatic adjudication, flags, and the one case that still blocks

**Automatic (ADR-0030).** A possible duplicate no longer stops a day.
- Deterministic consolidation groups what it is sure of.
- Each remaining *ambiguous* pair of groups (the preflight's plausibility rule) is asked
  of a cheap model (`duplicate_adjudication`, Luna) before verification:
  `SAME_DEVELOPMENT` merges them (one Sol call, one story, both outlets' sources);
  `DIFFERENT_DEVELOPMENT` and `UNCERTAIN` keep them apart.
- Decisions are cached on the shadow branch under `duplicate_adjudications/<dfp_...>.json`
  and reused for the same pages, model and prompt. Never edit them by hand.
- A pair still left as two CREATEs is applied as two stories and **flagged**: the domain
  run's `preflight` is `flagged`, `mutation_preflight.json` lists it under
  `possible_duplicates`, and `review.md` has "Duplicate adjudication" (with UNCERTAIN
  marked "flag: kept separate") and "Possible duplicate stories". Nothing to do during the
  run; judge these in the M9B product review. Per-run counts are in
  `summary.duplicate_adjudication`.
- Exhausted credit or an auth failure in the adjudicator fails the run
  (`FAILED_PROVIDER`), like any other stage.

**What still blocks.** Only a *hard* collision: two CREATEs for one indicator and
reference period (for example two issuers' first forecasts of one GDP year on an empty
ledger). One release is one story by definition (ADR-0024), so this is refused as before,
and the rest of this section applies to it. The preflight is **never** weakened to get a
run through.

1. **How you know.** The workflow fails with `BLOCKED_COLLISION` (exit 3); the job
   summary and `shadow_runs/<run_id>/review.md` say so; `record.json` has
   `status: BLOCKED`. Every later daily run, and every weekly run whose week covers
   or follows the blocked day, fails with `WAITING_ON_BLOCKED` (exit 4) naming the
   blocked run.
2. **Where the details are.** `review.md` lists each suspected pair: its fingerprint
   (`cfp_...`), both group ids, both headlines, each side's source URLs and the reasons.
   `record.json` has the same under `summary.collision.pairs`. The blocked domain's
   `runs/<id>/mutation_preflight.json` holds the full collision records; the same run's
   `ledger_mutations.jsonl` holds every plan, `verification_results.jsonl` every
   verdict, `consolidation.jsonl` which candidates and URLs formed each group, and
   `verification_evidence.jsonl` the evidence and shortlist behind each verdict.
3. **What to inspect.** For each pair: the two groups' member URLs and headlines, both
   verdicts (decision, entities, countries, dates), both CREATE plans, and whether the
   shadow ledger already holds a story for the development
   (`state/story_ledger.jsonl`, by title and entities).
4. **Permitted resolutions.**
   - *Retry* (`--retry-blocked`): when the day is still open and the collision came from
     extraction variance (for example one copy listing places as entities, M8 section
     11). Nothing from the blocked attempt was applied, so the retry starts clean; if the
     preflight refuses again, it is BLOCKED again.
   - *Record that the pair is distinct, then retry* (ADR-0029 6a, the ADR-0019
     amendment). **Not for a release-identity collision**: the pair a shadow run blocks on
     is two stories for one indicator release (`same release: ...`), which can never be
     two developments, so `allow-distinct` refuses it (`FAILED_CONFIG`, nothing recorded).
     Retry or abandon instead. For any other pair, only when you can confidently say, from the sources, that the two are
     different developments (different asset, route, measure, party or event), not two
     reports of one:
     `python -m daily_digest.shadow allow-distinct --state-dir shadow-state --run <run_id>
     --fingerprint <cfp_...> --reviewer "<your name>" --reason "<why they differ>"`,
     then `daily --date D --retry-blocked`. The decision names that exact pair only (both
     sides' source URLs). If either side is later reported by a different set of pages,
     it is a different pair and blocks again. If you are not sure, do not decide: the day
     stays BLOCKED, or is abandoned. A *genuine* duplicate, meaning one development
     reported by two outlets that consolidation kept apart, is never ALLOW_DISTINCT. Today
     it can only be retried (if extraction variance may merge the copies) or abandoned
     (M9A evaluation section 15).
   - *Fix the cause through a normal change on `main`*, then retry or abandon: for
     example an evidenced alias in `config/entity_aliases.yaml` that lets consolidation
     merge the two copies. Such a change follows its own milestone rules.
   - *Abandon* (`python -m daily_digest.shadow resolve --state-dir shadow-state --run
     <run_id> --abandon --reason "<what you found>"`): when the day cannot or should not
     complete. Safe, because nothing was applied: the next daily run's search (7-day
     freshness) finds the period's news again and reports it in its own window.
   - **Never**: edit `state/story_ledger.jsonl` or `record.json` by hand, apply part of
     the batch, drop the conflicting developments and continue, or disable or weaken the
     preflight.
5. **Retrying or abandoning safely.** Both are ordinary runs of the command, so they
   verify the checkout, commit one outcome and push without force. A retry
   (`--date D --retry-blocked`) reports the same fixed window whenever it runs, as long as
   no later day has completed; otherwise abandon.
6. **Never twice.** A BLOCKED attempt applied nothing and wrote no digest; a COMPLETED
   window is never processed again; an ALLOW_DISTINCT decision only lets a *new* attempt
   apply its own batch; `resolve` never touches a COMPLETED day. There is no path that
   applies a blocked batch later.
7. **Later runs while blocked.** They refuse with `WAITING_ON_BLOCKED` and do no work.
   Automatic reporting pauses until the blocked day is retried or abandoned. That is
   intended: correctness over continuous output.

## 6. Concurrency

Both kinds share the workflow concurrency group `shadow-state` with
`cancel-in-progress: false`:
- A second Daily started while one runs waits; when it starts, the first has completed,
  so it returns `ALREADY_COMPLETED`.
- A Weekly overlapping a Daily waits for it, then reads the Daily's committed state.
- GitHub keeps at most one pending run per group; a third trigger replaces the pending
  one.
- If two runs ever did start from the same commit, the second push is refused
  (`FAILED_STATE_PERSISTENCE`) and the first run's state stands.

## 7. M9B schedule (enabled)

Asia/Dubai is UTC+4 all year (no daylight saving). The **Shadow run** workflow runs on
this schedule from the default branch, and stays runnable by hand (section 3).

| Run | Local time | Cron (UTC) | Kind |
|---|---|---|---|
| Daily (run date D, reports D-1) | 05:00 every day | `0 1 * * *` | `daily` |
| Weekly (week ending that Sunday 00:00) | Sunday 07:30, after Sunday's daily (which reports Saturday) | `30 3 * * 0` | `weekly` |

- **How the kind is chosen.** A scheduled event carries no `workflow_dispatch` inputs.
  The job therefore derives `KIND` once:
  - a manual run uses the selected `kind`;
  - a scheduled run maps the exact cron that fired (`0 1 * * *` → `daily`,
    `30 3 * * 0` → `weekly`).

  Anything else leaves `KIND` empty, and the Run step fails with "unknown kind" (exit 2)
  rather than guessing. A scheduled run passes no `--date` or `--week-ending`, so it uses
  the defaults: today (Asia/Dubai) for a daily, and the last closed Sunday for a weekly.
- **Late runs.** Windows are fixed by the run id, so a slow or late run still reports its
  own day. GitHub may start a scheduled run late.
- **Overlap.** If the weekly starts while Sunday's daily is still running, it queues
  behind it (concurrency group). If Sunday's daily has not completed, the weekly returns
  `WAITING_ON_DAILY`.
- **Missed days.** GitHub may occasionally skip a scheduled run. A missed day is never
  backfilled automatically. Run it by hand (`kind: daily`, `date: D`) before any later
  day completes, or abandon it locally (`resolve --abandon`). Until then, the weekly for
  its week returns `WAITING_ON_DAILY`.
- **The first week.** A weekly needs all seven of its days (run dates Monday to Sunday)
  COMPLETED or ABANDONED. Days of that week before the shadow started must be run by
  hand in date order, or abandoned locally. Only `init`, `daily`, `weekly` and `status`
  are available in the workflow.
- **Stopping.** Disable the workflow in the Actions tab (or revert the `schedule:`
  block); shadow state is unaffected.

## 8. Human review in M9B

For each completed run, start at `shadow_runs/<run_id>/review.md`: outcome, window,
selected items with their decisions, story ids and source links, what the writer left
out and why, what was excluded before the writer and why, the Watchlist or Watch Ahead,
any block or error, and the metrics. The rendered digest is `digests/.../*.md`; the
packet the writer saw is `digest_input.json` / `weekly_input.json`.

Feedback categories M9B records per run (not gates, and never read by the pipeline):
missed important story; irrelevant story included; wrong prominence; digest too long or
too short; duplicated or repetitive; early warning useful; early warning too late;
Watchlist or Watch Ahead useful or not; weak "Why it matters"; incorrect emphasis;
Weekly progression useful or not; macro section too detailed or not detailed enough;
source conflict should have been surfaced.
