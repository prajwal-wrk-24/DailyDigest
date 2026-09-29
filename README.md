# Shadow state (Milestone 9A, ADR-0029)

This branch is **not code** and is never merged into `main`. It holds the state
of the scheduled shadow runs: nothing here is delivered to anyone.

    state/story_ledger.jsonl        the shadow Story Ledger (never the canonical one)
    shadow_runs/<run_id>/record.json the durable run record: status, window, attempts
    shadow_runs/<run_id>/review.md   the human review packet for the run
    runs/<research_run_id>/          each domain run's artefacts
    digests/daily|weekly/...         the digests the runs produced

One commit per run outcome. Never edit these files by hand: an operator acts
only through `python -m daily_digest.shadow` (see docs/operations/shadow_runbook.md
on `main`).
