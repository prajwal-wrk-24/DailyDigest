"""Deterministic validation of a Weekly Digest packet and draft.

The Daily Digest's policy, unchanged (ADR-0013, ADR-0025): **fail, never
coerce**. A draft that breaks a rule is refused with every rule it broke, gets
one bounded repair attempt, and is then a failure. Nothing is trimmed,
reordered or patched into compliance.

The packet rules are the lock behind the assembler: no story in two bundles,
no development in two bundles or both offered and excluded, a development
outside the week only as a carry-forward, and every bundle in the section
:func:`~daily_digest.reporting.weekly_assembler.route_weekly_section` gives
it - so Watch Ahead can never hold an established story.

The draft rules add to the Daily Digest's:

* **Story level.** Every story is a body item or an omission, never both and
  never neither; one story is at most one body item.
* **Bounds.** Body and Watch Ahead caps; between ``min_summary_bullets`` (or
  the body count, if smaller) and ``max_summary_bullets`` bullets.
* **Grounding.** Every number and date in an item appears in that story's
  supplied facts or the reporting period; in a bullet, in those of the
  stories it cites.
* **Developing stays developing.** A Watch Ahead headline and what-changed
  each carry status language (ADR-0026).
"""

from daily_digest.config.schema import WeeklyDigestLimits
from daily_digest.models.weekly import WeeklyDigestInput, WeeklySection
from daily_digest.reporting.grounding import Support
from daily_digest.reporting.validation import prose_conflicts, reads_as_developing
from daily_digest.reporting.weekly_assembler import is_macro, route_weekly_section
from daily_digest.reporting.weekly_context import bundle_support
from daily_digest.reporting.weekly_schema import WeeklyDigestDraft


def weekly_packet_conflicts(packet: WeeklyDigestInput) -> tuple[str, ...]:
    """Rules the packet itself breaks. Empty for anything the assembler built."""
    conflicts: list[str] = []
    refs = [b.ref for b in packet.bundles]
    for ref in sorted({r for r in refs if refs.count(r) > 1}):
        conflicts.append(f"story {ref} appears more than once in the packet.")
    excluded = {e.development_id for e in packet.excluded}
    developments: dict[str, str] = {}
    stories: dict[str, str] = {}
    for bundle in packet.bundles:
        if bundle.story_id is not None:
            if bundle.story_id in stories:
                conflicts.append(
                    f"story {bundle.story_id} is in both {stories[bundle.story_id]} and "
                    f"{bundle.ref}."
                )
            stories[bundle.story_id] = bundle.ref
        for development in bundle.developments:
            if development.development_id in developments:
                conflicts.append(
                    f"development {development.development_id} is in both "
                    f"{developments[development.development_id]} and {bundle.ref}."
                )
            developments[development.development_id] = bundle.ref
            inside = packet.window.contains(development.verified_at)
            if bundle.carry_forward and development.verified_at >= packet.window.start:
                conflicts.append(
                    f"story {bundle.ref} is carried forward but carries a development from "
                    "the week or after it."
                )
            if not bundle.carry_forward and not inside:
                conflicts.append(
                    f"story {bundle.ref} carries a development verified outside the window."
                )
        if excluded & set(bundle.development_ids):
            conflicts.append(f"story {bundle.ref} carries a development recorded as excluded.")
        expected = route_weekly_section(
            open_signal=bundle.open_signal,
            carry_forward=bundle.carry_forward,
            macro=is_macro(bundle.developments),
            tracked_before_window=bundle.tracked_before_window,
        )
        if bundle.section is not expected:
            conflicts.append(
                f"story {bundle.ref} is in {bundle.section}; it belongs in {expected}."
            )
    return tuple(conflicts)


def summary_minimum(body_items: int, limits: WeeklyDigestLimits) -> int:
    """The fewest bullets a summary of ``body_items`` stories may have."""
    return min(limits.min_summary_bullets, body_items)


def weekly_draft_conflicts(
    draft: WeeklyDigestDraft, packet: WeeklyDigestInput, *, limits: WeeklyDigestLimits
) -> tuple[str, ...]:
    """Every rule ``draft`` breaks against ``packet``, in a stable order."""
    conflicts = list(weekly_packet_conflicts(packet))
    bundles = {b.ref: b for b in packet.bundles}
    supports = {ref: bundle_support(packet, b) for ref, b in bundles.items()}

    body_refs = [item.entry_ref for item in draft.body_items]
    omitted_refs = [o.entry_ref for o in draft.omitted_entries]
    for ref in sorted({r for r in body_refs if body_refs.count(r) > 1}):
        conflicts.append(f"story {ref} appears more than once in the body.")
    for ref in sorted({r for r in omitted_refs if omitted_refs.count(r) > 1}):
        conflicts.append(f"story {ref} is omitted more than once.")
    for ref in sorted((set(body_refs) | set(omitted_refs)) - bundles.keys()):
        conflicts.append(f"story {ref} was not supplied.")
    for ref in sorted(set(body_refs) & set(omitted_refs)):
        conflicts.append(f"story {ref} is both a body item and omitted.")
    for ref in sorted(bundles.keys() - set(body_refs) - set(omitted_refs)):
        conflicts.append(f"story {ref} is neither a body item nor omitted.")

    if packet.bundles and not draft.body_items:
        conflicts.append("the body is empty, but candidate stories were supplied.")
    if len(draft.body_items) > limits.max_body_items:
        conflicts.append(
            f"the body has {len(draft.body_items)} stories; the limit is {limits.max_body_items}."
        )
    watch = [
        r for r in body_refs if r in bundles and bundles[r].section is WeeklySection.WATCH_AHEAD
    ]
    if len(watch) > limits.max_watch_ahead_items:
        conflicts.append(
            f"Watch Ahead has {len(watch)} stories; the limit is {limits.max_watch_ahead_items}."
        )

    for item in draft.body_items:
        bundle = bundles.get(item.entry_ref)
        if bundle is None:
            continue
        label = f"body item {item.entry_ref}"
        if not item.source_refs:
            conflicts.append(f"{label} cites no source.")
        if len(item.source_refs) > limits.max_sources_per_item:
            conflicts.append(
                f"{label} cites {len(item.source_refs)} sources; the limit is "
                f"{limits.max_sources_per_item}."
            )
        if len(set(item.source_refs)) != len(item.source_refs):
            conflicts.append(f"{label} cites a source more than once.")
        for ref in item.source_refs:
            if ref not in bundle.source_refs:
                conflicts.append(f"{label} cites {ref}, which is not one of its own sources.")
        support = supports[item.entry_ref]
        conflicts += prose_conflicts(
            f"{label} headline", item.headline, limits.max_headline_words, support
        )
        conflicts += prose_conflicts(
            f"{label} what_changed", item.what_changed, limits.max_what_changed_words, support
        )
        if bundle.section is WeeklySection.WATCH_AHEAD:
            for part, text in (("headline", item.headline), ("what_changed", item.what_changed)):
                if not reads_as_developing(text):
                    conflicts.append(
                        f"{label} {part} reads as established, but this Watch Ahead story is "
                        "still developing at the end of the week: say it is reported, "
                        "proposed, under discussion, expected, being considered or awaiting "
                        "confirmation."
                    )
        conflicts += prose_conflicts(
            f"{label} why_it_matters", item.why_it_matters, limits.max_why_it_matters_words, support
        )

    bullets = draft.executive_summary
    if draft.body_items:
        low = summary_minimum(len(draft.body_items), limits)
        if len(bullets) < low:
            conflicts.append(
                f"the Executive Summary has {len(bullets)} bullets; it needs at least {low}."
            )
    if len(bullets) > limits.max_summary_bullets:
        conflicts.append(
            f"the Executive Summary has {len(bullets)} bullets; the limit is "
            f"{limits.max_summary_bullets}."
        )
    if len(bullets) > len(draft.body_items):
        conflicts.append("the Executive Summary has more bullets than the body has stories.")
    in_body = set(body_refs) & bundles.keys()
    for index, bullet in enumerate(bullets, start=1):
        label = f"summary bullet {index}"
        if not bullet.entry_refs:
            conflicts.append(f"{label} references no body story.")
        orphans = [ref for ref in bullet.entry_refs if ref not in in_body]
        if orphans:
            conflicts.append(
                f"{label} references {', '.join(orphans)}, which is not in the body; the "
                "summary may only summarise body stories."
            )
        support = Support()
        for ref in bullet.entry_refs:
            if ref in supports:
                support = support.merge(supports[ref])
        conflicts += prose_conflicts(label, bullet.text, limits.max_summary_bullet_words, support)

    return tuple(conflicts)


def weekly_repair_instruction(conflicts: tuple[str, ...]) -> str:
    """The correction sent with the single repair attempt. It states the
    rules broken and never suggests which stories to select."""
    listed = "\n".join(f"- {conflict}" for conflict in conflicts)
    return (
        "Your previous draft broke these rules and was rejected:\n"
        f"{listed}\n"
        "Return one complete draft from the same stories that breaks none of them. Keep "
        "every other editorial choice unless a rule requires changing it. Use only the "
        "facts supplied for each story."
    )
