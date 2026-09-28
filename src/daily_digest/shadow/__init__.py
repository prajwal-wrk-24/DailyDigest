"""Scheduled shadow operation (Milestone 9A, ADR-0029).

The orchestration M9B schedules: all seven domains into an isolated,
persistent shadow Story Ledger, a Daily Digest, and a durable run record; and
a Weekly Digest over the retained daily runs. Like ``daily_digest.e2e`` it
sits above every package, and nothing in the product imports it.

    python -m daily_digest.shadow {init,daily,weekly,status,resolve} --state-dir <dir>
"""
