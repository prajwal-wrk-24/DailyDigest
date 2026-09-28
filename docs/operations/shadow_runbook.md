# Shadow operation runbook (M9A prepares it; M9B runs it)

How to run, read and recover the scheduled shadow operation. The design is ADR-0029.
Nothing here delivers a digest to anyone: shadow digests are for human review only,
and M10 decides production distribution.

## 1. What a run is

| | Daily | Weekly |
|---|---|---|
| Command | `python -m daily_digest.shadow daily --state-dir shadow-state` | `python -m daily_digest.shadow weekly --state-dir shadow-state` |
| Identity | `shadow-daily-<Asia/Dubai date>-asia-dubai` | `shadow-weekly-<Sunday>-<next Sunday>-asia-dubai` |
| Window | from the end of the last completed daily window to the moment verification finished | Sunday 00:00 to Sunday 00:00, Asia/Dubai |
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
| `FAILED_PIPELINE` | 1 | Unexpected error; recorded as FAILED, nothing promoted | read the attempt's error; fix; rerun the same day |
| `FAILED_CONFIG` | 2 | Preflight failed (key, config, prompt, model stage) or a bad invocation | fix the configuration; rerun |
| `BLOCKED_COLLISION` | 3 | The CREATE-collision preflight refused a batch | section 5 |
| `WAITING_ON_BLOCKED` | 4 | An earlier daily is BLOCKED | resolve it (section 5) |
| `FAILED_PROVIDER` | 5 | Quota, auth, missing key, or a rate limit/transient failure that outlasted 3 attempts; or every item of a stage failed | check the classification in the record; top up / rotate the key / wait; rerun the same day |
| `FAILED_VALIDATION` | 6 | The draft was refused after its repair, a group got two plans, or the run overran local midnight | read the error; rerun (the midnight case is covered by the next day's run) |
| `FAILED_STATE_PERSISTENCE` | 7 | The checkout was dirty, stale or not shadow state; the push was refused because another run moved the branch; or the canonical ledger changed | nothing was pushed; rerun from a fresh checkout |

A FAILED day promoted nothing, so rerunning it starts from the untouched durable state
and cannot apply anything twice. A local checkout left ahead of or behind the remote is
refused; reset it with `git fetch origin shadow-state && git reset --hard
origin/shadow-state && git clean -fd` (it is a dedicated checkout; nothing else lives
there).

## 5. A run refused by CREATE-collision protection (BLOCKED)

The preflight (ADR-0019) refuses a batch whose CREATE plans may be one development
twice. It is deliberately conservative and is **never** weakened to get a run through.

1. **How you know.** The workflow fails with `BLOCKED_COLLISION` (exit 3); the job
   summary and `shadow_runs/<run_id>/review.md` say so; `record.json` has
   `status: BLOCKED`. Every later daily run, and every weekly run whose week covers
   or follows the blocked day, fails with `WAITING_ON_BLOCKED` (exit 4) naming the
   blocked run.
2. **Where the details are.** `review.md` lists each suspected pair: both group ids,
   both headlines and the reasons. The blocked domain's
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
   - *Fix the cause through a normal change on `main`*, then retry or abandon: for
     example an evidenced alias in `config/entity_aliases.yaml` that lets consolidation
     merge the two copies. Such a change follows its own milestone rules.
   - *Abandon* (`python -m daily_digest.shadow resolve --state-dir shadow-state --run
     <run_id> --abandon --reason "<what you found>"`): when the day cannot or should not
     complete. Safe, because nothing was applied: the next daily window starts at the
     last completed one's end, and its search (7-day freshness) finds the period's news
     again.
   - **Never**: edit `state/story_ledger.jsonl` or `record.json` by hand, apply part of
     the batch, drop the conflicting developments and continue, or disable or weaken the
     preflight.
5. **Retrying or abandoning safely.** Both are ordinary runs of the command, so they
   verify the checkout, commit one outcome and push without force. Retry only on the
   same Asia/Dubai day (`--retry-blocked`); after that day, abandon.
6. **Never twice.** A BLOCKED attempt applied nothing and wrote no digest; a COMPLETED
   window is never processed again; `resolve` accepts only a BLOCKED run. There is no
   path that applies a blocked batch later.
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

## 7. Planned M9B cadence (not enabled in M9A)

Asia/Dubai is UTC+4 all year (no daylight saving).

| Run | Local time | Cron (UTC) |
|---|---|---|
| Daily | 05:00 every day | `0 1 * * *` |
| Weekly | Sunday 04:30, after Saturday's daily and before Sunday's | `30 0 * * 0` |

M9B enables it by adding the `schedule:` block (commented in the workflow) and mapping
`github.event.schedule` to the kind. The final times may be adjusted at activation. A
daily run must finish before local midnight (a full run takes well under that).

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
