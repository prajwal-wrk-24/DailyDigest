# Production operations log

Dated record of operational changes to the production runtime (`/home/pj/dailydigest/`):
schedule changes, pauses and their reasons. It records what was done and why; the procedures
themselves stay in `vps_production.md`, `cutover.md` and `shadow_runbook.md`.

## 2026-10-25: all schedules paused

**Why.** The Brave Search account ran out of credit. Every Brave request since the
2026-10-23 Daily has returned HTTP 402 (`CREDIT_EXHAUSTED` in `provider_calls`). Three
scheduled Dailies failed at collection with `FAILED_PROVIDER`, before any ledger write:

| Run | Attempt | Outcome | First error | Recorded calls | Estimated cost |
|---|---|---|---|---|---|
| `shadow-daily-2026-10-23-asia-dubai` | 1 | FAILED_PROVIDER | TRADE_CORRIDORS: every collection item failed (22); Brave HTTP 402 | 570 | $1.58 |
| `shadow-daily-2026-10-24-asia-dubai` | 1 | FAILED_PROVIDER | SHIPPING_MARITIME: every collection item failed (19); Brave HTTP 402 | 19 | $0.00 |
| `shadow-daily-2026-10-25-asia-dubai` | 1 | FAILED_PROVIDER | SHIPPING_MARITIME: every collection item failed (19); Brave HTTP 402 | 19 | $0.00 |

On 2026-10-23 the earlier domains completed collection, extraction and verification before
Brave ran out, so OpenAI calls were spent; FAILED attempts persist control state only, never
stories, verdicts or a digest. The last completed Daily is `shadow-daily-2026-10-22-asia-dubai`.
The schedules are paused, also to hold cost down, until a decision on search spend.

**State of the schedules after the pause:**

| Schedule | Before | After |
|---|---|---|
| `dailydigest-daily.timer` (05:00 Asia/Dubai) | enabled | disabled and stopped |
| `dailydigest-backup.timer` (22:00 UTC) | enabled | disabled and stopped |
| `dailydigest-weekly.timer` | disabled (never enabled) | disabled |
| GitHub Actions `Shadow run` (Git runtime) | disabled_manually since the cutover | unchanged |

The pause was made with:

```bash
sudo systemctl disable --now dailydigest-daily.timer dailydigest-backup.timer dailydigest-weekly.timer
systemctl list-timers --all 'dailydigest-*'        # CHECK: no dailydigest timer is listed as active
systemctl is-enabled dailydigest-{daily,weekly,backup}.timer   # CHECK: all "disabled"
```

Nothing else changed: the production checkout stays at `ced0781` (Flex for verification), the
database, environment files and units are untouched, and the latest backup is the 2026-10-24
22:00 UTC run (database and artefacts, synced off-host to R2). With no Daily running, the
database does not change, so pausing the backup loses nothing.

### Before resuming

1. **Restore Brave credit** (or change the search provider through an ADR) and confirm one
   request succeeds.
2. **Settle the missed days first.** 2026-10-23, 24 and 25, and every later day the pause
   covers, are not completed. A dateless Daily runs *today*, and once a later day completes,
   every earlier incomplete date can only be abandoned (the missed-day rule, `cutover.md`).
   So, with the timers still disabled, either:
   - run each missing date by hand, in chronological order (each is a full, paid run, about $3
     at current prices):
     ```bash
     cd /home/pj/dailydigest/app && set -a && . ../env/dailydigest.env && set +a
     .venv/bin/python -m daily_digest.shadow daily --runtime postgres \
       --state-dir /home/pj/dailydigest/artifacts --date YYYY-MM-DD
     ```
   - or abandon the dates that are not worth paying for (`resolve --abandon`,
     `shadow_runbook.md`).
3. **Take a fresh backup and run `health.sh --require-idle`.**
4. **Re-enable the timers.** The Daily timer has `Persistent=true`: if a 05:00 run was missed
   while it was disabled, enabling it can start a catch-up Daily immediately. Re-enable only
   after step 2, and preferably not within an hour of 05:00 Asia/Dubai.
   ```bash
   sudo systemctl enable --now dailydigest-daily.timer dailydigest-backup.timer
   systemctl list-timers --all 'dailydigest-*'      # CHECK: next Daily 01:00 UTC, backup 22:00 UTC
   ```
   The Weekly timer was never enabled; enabling it is a separate decision.
