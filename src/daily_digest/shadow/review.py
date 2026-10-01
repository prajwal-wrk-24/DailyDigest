"""Run summaries and the human review packet for a shadow run (Milestone 9A).

Two views of the same facts, both written beside the run record:

* ``summary`` (in ``record.json``): machine-readable counts - searches,
  candidates, verdicts, plans, reportable developments, digest items,
  collisions, retries, usage and runtime - so nobody has to read logs to know
  whether a run worked.
* ``review.md``: a short page for the M9B reviewer that points at the final
  digest and lists what was selected, what eligible entries the writer left
  out and why, the Watchlist or Watch Ahead, each item's sources, any block
  or error, and the basic metrics.

Neither adds anything to the intelligence pipeline: no score, no judgement.
The feedback categories at the end of ``review.md`` are headings for a
person to fill in during M9B, not fields any stage reads.
"""

from collections import Counter
from collections.abc import Sequence
from typing import Any, Final

from daily_digest.models.digest import (
    SECTION_TITLES,
    DailyDigest,
    DailyDigestInput,
    DigestSection,
)
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.verification import CreateCollision
from daily_digest.models.weekly import (
    WEEKLY_SECTION_TITLES,
    WeeklyDigest,
    WeeklyDigestInput,
    WeeklySection,
)
from daily_digest.reporting.render import word_count
from daily_digest.shadow.pipeline import DomainRun
from daily_digest.shadow.records import CollisionPair, RunRecord

FEEDBACK_CATEGORIES: Final[tuple[str, ...]] = (
    "missed important story",
    "irrelevant story included",
    "wrong prominence",
    "digest too long / too short",
    "duplicated or repetitive",
    "early warning useful",
    "early warning too late",
    "Watchlist / Watch Ahead useful or not",
    "weak 'Why it matters'",
    "incorrect emphasis",
    "Weekly progression useful or not",
    "macro section too detailed / not detailed enough",
    "source conflict should have been surfaced",
)
"""What M9B reviewers record per run. Documented here and in the runbook;
never a gate and never read by the pipeline."""


def usage_totals(usages: Sequence[ProviderUsage]) -> dict[str, int | float]:
    """Summed raw usage. Cost is left out: no pricing is configured, so an
    estimate would read $0 without being free."""
    return {
        "calls": sum(u.model_calls for u in usages),
        "searches": sum(u.search_requests for u in usages),
        "input_tokens": sum(u.input_tokens for u in usages),
        "output_tokens": sum(u.output_tokens for u in usages),
        "reasoning_tokens": sum(u.reasoning_tokens for u in usages),
        "retries": sum(u.retry_count for u in usages),
        "seconds": round(sum(u.duration_seconds for u in usages), 1),
    }


def pipeline_summary(runs: Sequence[DomainRun]) -> dict[str, Any]:
    """Counts across a daily run's domain runs."""
    decisions: Counter[str] = Counter()
    plans: Counter[str] = Counter()
    for run in runs:
        decisions.update(run.decisions)
        plans.update(run.plans)
    by_stage: dict[str, list[ProviderUsage]] = {}
    for run in runs:
        for stage, usage in run.usage.items():
            by_stage.setdefault(stage, []).append(usage)
    return {
        "domains_run": [str(r.domain) for r in runs],
        "searches": sum(r.queries for r in runs),
        "raw_results": sum(r.search_results for r in runs),
        "unique_pages": sum(r.unique_pages for r in runs),
        "luna_candidates": sum(r.candidates for r in runs),
        "developments_verified": sum(r.groups for r in runs),
        "evidence_searches": sum(r.evidence_searches for r in runs),
        "verdicts": dict(sorted(decisions.items())),
        "plans": dict(sorted(plans.items())),
        "ledger_created": sum(r.created for r in runs),
        "ledger_updated": sum(r.updated for r in runs),
        "reportable": sum(r.reportable for r in runs),
        "errors": {
            "collection": sum(r.collection_errors for r in runs),
            "extraction": sum(r.extraction_errors for r in runs),
            "verification": sum(r.verification_errors for r in runs),
        },
        "collision": _collision(runs),
        "duplicate_adjudication": _adjudication(runs),
        "usage": {stage: usage_totals(items) for stage, items in sorted(by_stage.items())},
        "retries": sum(u.retry_count for items in by_stage.values() for u in items),
        "per_domain": [
            {
                "domain": str(r.domain),
                "run_dir": r.run_dir.name,
                "searches": r.queries,
                "results": r.search_results,
                "candidates": r.candidates,
                "verdicts": r.decisions,
                "created": r.created,
                "updated": r.updated,
                "preflight": (
                    "blocked" if r.blocked else "flagged" if r.possible_duplicates else "clear"
                ),
                "duplicate_adjudication": (
                    r.adjudication.metrics() if r.adjudication is not None else None
                ),
                "seconds": round(r.seconds, 1),
            }
            for r in runs
        ],
    }


def _pair(
    collision: CreateCollision, fingerprint: str, sources: Sequence[Sequence[str]]
) -> dict[str, Any]:
    """One collision pair as the run summary records it. ``CollisionPair`` is the
    one definition of its shape, which ``allow-distinct`` reads back."""
    return CollisionPair.model_validate(
        {
            "fingerprint": fingerprint,
            "headlines": collision.headlines,
            "reasons": collision.reasons,
            "sources": sources,
        }
    ).model_dump(mode="json")


def _collision(runs: Sequence[DomainRun]) -> dict[str, Any]:
    """Whether a batch was refused, each refusing pair (with the fingerprint an
    operator records a decision against), and the reviewed pairs let through."""
    blocked = next((r for r in runs if r.blocked), None)
    result: dict[str, Any] = {"status": "blocked" if blocked else "clear"}
    if blocked is not None:
        result["domain"] = str(blocked.domain)
        result["pairs"] = [
            _pair(c, fp, blocked.sources[fp])
            for c, fp in zip(blocked.collisions, blocked.fingerprints, strict=True)
        ]
    result["waived"] = [fp for r in runs for fp in r.waived]
    flagged = [
        {"domain": str(r.domain), **_pair(c, fp, r.sources[fp])}
        for r in runs
        for c, fp in zip(r.possible_duplicates, r.possible_fingerprints, strict=True)
    ]
    if flagged:
        result["possible_duplicates"] = flagged
    return result


def _adjudication(runs: Sequence[DomainRun]) -> dict[str, int]:
    """Duplicate adjudication across the run's domains (ADR-0030): how many
    ambiguous pairs reached the cheap model, and what it said."""
    totals: Counter[str] = Counter()
    for run in runs:
        if run.adjudication is not None:
            totals.update(run.adjudication.metrics())
    keys = (
        "ambiguous_pairs", "adjudicator_calls", "cache_hits", "same", "different",
        "uncertain", "errors", "merged_clusters", "input_tokens", "output_tokens",
    )  # fmt: skip
    return {key: totals[key] for key in keys}


def daily_digest_summary(
    packet: DailyDigestInput, digest: DailyDigest, markdown: str
) -> dict[str, Any]:
    return {
        "status": str(digest.status),
        "verified_in_packet": packet.verified_count,
        "eligible": packet.eligible_count,
        "entries_offered": len(packet.entries),
        "items": len(digest.items),
        "watchlist": len(digest.items_in(DigestSection.WATCHLIST)),
        "omitted": len(digest.omitted),
        "excluded": dict(Counter(str(e.reason) for e in packet.excluded)),
        "words": word_count(markdown),
        "writer": usage_totals([digest.writer_usage]) if digest.writer_usage else None,
    }


def weekly_digest_summary(
    packet: WeeklyDigestInput, digest: WeeklyDigest, markdown: str
) -> dict[str, Any]:
    return {
        "status": str(digest.status),
        "verified_in_packet": packet.verified_count,
        "in_window": packet.in_window_count,
        "bundles_offered": len(packet.bundles),
        "bundles_by_section": dict(Counter(str(b.section) for b in packet.bundles)),
        "carry_forwards": sum(1 for b in packet.bundles if b.carry_forward),
        "items": len(digest.items),
        "watch_ahead": sum(1 for i in digest.items if i.section is WeeklySection.WATCH_AHEAD),
        "omitted": len(digest.omitted),
        "excluded_stories": len(packet.excluded_stories),
        "words": word_count(markdown),
        "writer": usage_totals([digest.writer_usage]) if digest.writer_usage else None,
    }


def _header(record: RunRecord, outcome: str) -> list[str]:
    lines = [f"# Shadow run review: {record.run_id}", "", f"- **Outcome:** {outcome}"]
    lines.append(f"- **Status recorded:** {record.status}")
    if record.window is not None:
        w = record.window
        lines.append(
            f"- **Window ({w.timezone}):** {w.local(w.start):%Y-%m-%d %H:%M} to "
            f"{w.local(w.end):%Y-%m-%d %H:%M}"
        )
    lines.append(f"- **Attempts:** {len(record.attempts)}")
    last = record.attempts[-1]
    if last.error:
        lines.append(f"- **Error ({last.error_classification or 'unclassified'}):** {last.error}")
    if record.digest_dir:
        lines.append(f"- **Digest:** `{record.digest_dir}/`")
    lines.append("")
    return lines


def _metrics(summary: dict[str, Any]) -> list[str]:
    keys = (
        "searches", "raw_results", "unique_pages", "luna_candidates", "developments_verified",
        "verdicts", "plans", "ledger_created", "ledger_updated", "reportable", "errors",
        "collision", "duplicate_adjudication", "retries", "runtime_seconds",
    )  # fmt: skip
    lines = ["## Metrics", "", "| | |", "|---|---|"]
    lines += [f"| {key} | {summary[key]} |" for key in keys if key in summary]
    lines.append("")
    return lines


def _feedback() -> list[str]:
    lines = ["## Reviewer feedback (M9B; not read by the pipeline)", ""]
    lines += [f"- [ ] {category}:" for category in FEEDBACK_CATEGORIES]
    return [*lines, ""]


def daily_review(
    record: RunRecord,
    *,
    outcome: str,
    packet: DailyDigestInput | None = None,
    digest: DailyDigest | None = None,
    runs: Sequence[DomainRun] = (),
) -> str:
    """The review page for a daily run, whatever its outcome."""
    lines = _header(record, outcome)
    if digest is not None and packet is not None:
        entries = {e.ref: e for e in packet.entries}
        lines += ["## Selected", ""]
        for section in DigestSection:
            items = digest.items_in(section)
            if items:
                lines.append(f"### {SECTION_TITLES[section]}")
                for item in items:
                    story = next((p.story_id for p in item.provenance if p.story_id), None)
                    decisions = ", ".join(sorted({str(p.decision) for p in item.provenance}))
                    lines.append(f"- **{item.headline}** ({decisions}; story `{story or '-'}`)")
                    lines += [f"  - {s.publisher}: {s.url}" for s in item.sources]
                lines.append("")
        if not digest.items:
            lines += ["Nothing selected: the low-news digest was published.", ""]
        lines += ["## Offered but omitted by the writer", ""]
        for omitted in digest.omitted:
            entry = entries.get(omitted.entry_ref)
            headline = entry.developments[0].headline if entry else omitted.entry_ref
            lines.append(f"- {headline}: {omitted.reason}")
        if not digest.omitted:
            lines.append("- none")
        lines += ["", "## Excluded before the writer", ""]
        for reason, count in sorted(Counter(str(e.reason) for e in packet.excluded).items()):
            lines.append(f"- {reason}: {count}")
        if not packet.excluded:
            lines.append("- none")
        lines.append("")
    blocked = [r for r in runs if r.blocked]
    for run in blocked:
        lines += [
            "## Blocked by the CREATE-collision preflight",
            "",
            f"Domain {run.domain}; see `runs/{run.run_dir.name}/mutation_preflight.json`.",
            "",
        ]
        for collision, fp in zip(run.collisions, run.fingerprints, strict=True):
            left, right = collision.headlines
            lines.append(f"- pair `{fp}`")
            lines.append(f"  - `{collision.group_ids[0]}` {left}")
            lines += [f"    - {url}" for url in run.sources[fp][0]]
            lines.append(f"  - vs `{collision.group_ids[1]}` {right}")
            lines += [f"    - {url}" for url in run.sources[fp][1]]
            lines.append(f"  - because: {'; '.join(collision.reasons)}")
        lines += ["", "Follow docs/operations/shadow_runbook.md before retrying.", ""]
    adjudicated = [(r, a) for r in runs if r.adjudication for a in r.adjudication.adjudications]
    if adjudicated:
        lines += ["## Duplicate adjudication (automatic; ADR-0030)", ""]
        for run, a in adjudicated:
            flag = " **(flag: kept separate)**" if a.verdict == "UNCERTAIN" else ""
            cached = ", cached" if a.cached else ""
            lines.append(f"- {run.domain}: `{a.fingerprint}` **{a.verdict}**{cached}{flag}")
            lines.append(f"  - `{a.group_ids[0]}` {a.headlines[0]}")
            lines.append(f"  - vs `{a.group_ids[1]}` {a.headlines[1]}")
            lines.append(f"  - reason: {a.reason}")
            if a.error:
                lines.append(f"  - error: {a.error}")
        for run in runs:
            if run.adjudication is not None:
                lines += [f"- {run.domain}: {note}" for note in run.adjudication.not_merged]
        lines.append("")
    possible = [
        (r, c, fp)
        for r in runs
        for c, fp in zip(r.possible_duplicates, r.possible_fingerprints, strict=True)
    ]
    if possible:
        lines += [
            "## Possible duplicate stories (flagged by the preflight backstop, not blocked)",
            "",
            "Each pair was applied as separate stories. Review whether they are one "
            "development (M9B product review).",
            "",
        ]
        for run, collision, fp in possible:
            left, right = collision.headlines
            lines.append(f"- {run.domain}: pair `{fp}`")
            lines.append(f"  - {left}")
            lines += [f"    - {url}" for url in run.sources[fp][0]]
            lines.append(f"  - vs {right}")
            lines += [f"    - {url}" for url in run.sources[fp][1]]
            lines.append(f"  - because: {'; '.join(collision.reasons)}")
        lines.append("")
    waived = [fp for r in runs for fp in r.waived]
    if waived:
        lines += ["## Reviewed collision decisions used (ALLOW_DISTINCT)", ""]
        lines += [f"- `{fp}` (see `collision_decisions/{fp}.json`)" for fp in waived]
        lines.append("")
    lines += _metrics(record.summary)
    lines += _feedback()
    return "\n".join(lines)


def weekly_review(
    record: RunRecord,
    *,
    outcome: str,
    packet: WeeklyDigestInput | None = None,
    digest: WeeklyDigest | None = None,
) -> str:
    """The review page for a weekly run."""
    lines = _header(record, outcome)
    if digest is not None and packet is not None:
        bundles = {b.ref: b for b in packet.bundles}
        lines += ["## Selected", ""]
        for section in WeeklySection:
            items = [i for i in digest.items if i.section is section]
            if items:
                lines.append(f"### {WEEKLY_SECTION_TITLES[section]}")
                for item in items:
                    carry = " (carry-forward)" if item.carry_forward else ""
                    lines.append(
                        f"- **{item.headline}** ({item.lifecycle}{carry}; story "
                        f"`{item.story_id or '-'}`)"
                    )
                    lines += [f"  - {s.publisher}: {s.url}" for s in item.sources]
                lines.append("")
        if not digest.items:
            lines += ["Nothing selected: the low-news digest was published.", ""]
        lines += ["## Offered but omitted by the writer", ""]
        for omitted in digest.omitted:
            bundle = bundles.get(omitted.entry_ref)
            lines.append(f"- {bundle.title if bundle else omitted.entry_ref}: {omitted.reason}")
        if not digest.omitted:
            lines.append("- none")
        lines += ["", "## Stories with activity but nothing reportable", ""]
        lines += [f"- {s.title} ({s.reason})" for s in packet.excluded_stories] or ["- none"]
        lines.append("")
    lines += _metrics(record.summary)
    lines += _feedback()
    return "\n".join(lines)
