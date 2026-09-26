"""The Weekly Digest never inherits Daily Digest editorial omissions (ADR-0027).

A report-eligible development the Daily Digest left out for space is exactly
as available to the week as one it published, because the weekly layer reads
verified developments and the Story Ledger - never a Daily Digest.
"""

import ast
import inspect
from datetime import UTC, datetime
from pathlib import Path

import daily_digest.reporting as reporting_package
from daily_digest.models import new_digest_id
from daily_digest.models.digest import ReportingWindow
from daily_digest.reporting.compose import compose_digest
from daily_digest.reporting.weekly_assembler import assemble_weekly_input
from tests.factories_reporting import assemble, draft_for, limits
from tests.factories_weekly import (
    label_key_ref,
    weekly_draft_for,
    weekly_packet,
    weekly_scenario,
)

_TUESDAY = ReportingWindow(
    start=datetime(2026, 9, 21, 20, 0, tzinfo=UTC),
    end=datetime(2026, 9, 22, 20, 0, tzinfo=UTC),
    timezone="Asia/Dubai",
)


def test_a_development_the_daily_digest_omitted_is_still_a_weekly_candidate() -> None:
    s = weekly_scenario("full_week")
    label = next(label for label in s.story_labels if label.daily_omitted)
    wanted = {d.development_id for d in s.developments if d.story_key == label.key}

    # Tuesday's Daily Digest, built from the same verified runs and ledger,
    # selects every entry except the bonded zone: it had no room for it.
    daily = assemble(s.verified, s.stories, window=_TUESDAY)
    omitted_ref = next(e.ref for e in daily.entries if set(e.development_ids) & wanted)
    chosen = [e.ref for e in daily.entries if e.ref != omitted_ref]
    digest = compose_digest(
        daily,
        draft_for(daily, chosen),
        limits=limits(),
        digest_id=new_digest_id(),
        generated_at=_TUESDAY.end,
    )
    assert omitted_ref in {o.entry_ref for o in digest.omitted}
    assert not wanted & {p.development_id for item in digest.items for p in item.provenance}

    # The week still offers it, and a weekly draft may select it.
    packet = weekly_packet()
    ref = label_key_ref("full_week", label.key)
    bundle = packet.bundle(ref)
    assert bundle is not None and set(bundle.development_ids) == wanted
    weekly = weekly_draft_for(packet, [ref])
    assert weekly.body_items[0].entry_ref == ref


def test_the_weekly_assembler_takes_no_daily_digest() -> None:
    parameters = set(inspect.signature(assemble_weekly_input).parameters)
    assert parameters == {
        "verified",
        "stories",
        "window",
        "event_types",
        "domains",
        "indicators",
        "limits",
    }


_DAILY_OUTPUTS = {
    "DailyDigest",
    "DailyDigestInput",
    "DailyDigestDraft",
    "DigestEntry",
    "assemble_daily_input",
    "compose_digest",
    "generate_daily_digest",
    "render_markdown",
    "write_digest_artifacts",
    "DIGEST_FILENAME",
    "MARKDOWN_FILENAME",
    "INPUT_FILENAME",
}


def test_no_weekly_module_reads_a_daily_digest() -> None:
    """Weekly modules share the Daily Digest's building blocks, never its
    products: no packet, draft, digest, rendering or artefact of a day."""
    offenders = []
    for path in Path(reporting_package.__path__[0]).glob("weekly*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                offenders += [
                    f"{path.name}: {alias.name}"
                    for alias in node.names
                    if alias.name in _DAILY_OUTPUTS
                ]
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and ("daily_digest.md" in node.value or "daily_digest.json" in node.value)
            ):
                offenders.append(f"{path.name}: {node.value}")
    assert offenders == []
