"""Deterministic validation of a Daily Digest draft.

Structured Outputs settles the draft's shape; these rules settle whether it
may be published. The same policy as verification (ADR-0013): **fail, never
coerce**. A draft that breaks a rule is refused with every rule it broke, gets
one bounded repair attempt, and is then a failure - it is never trimmed,
reordered or patched into compliance, because a digest quietly fixed by code
would hide exactly the writer behaviour the evaluation must see.

The rules:

* **References.** Every entry and source reference is one the packet offered;
  a source is cited only for the entry it belongs to.
* **Accountability.** Every entry is either a body item or an omission, never
  both and never neither; no entry appears twice in the body.
* **The packet.** No development is outside the window, recorded as excluded,
  or in two entries. (An ineligible development cannot even be constructed as
  a ``DigestDevelopment``, so REJECT, STALE, DUPLICATE and anything not
  report-eligible never reach this far.)
* **Bounds.** Body, Watchlist, summary and source counts, and word limits.
* **Executive Summary.** Each bullet rests only on body items.
* **Grounding.** Every number and date in an item, and in a bullet, appears in
  the facts supplied for the entries it is about (``reporting.grounding``).
* **No layout or links.** No URLs, and no internal references in prose.
* **Developing signals stay developing.** A Watchlist item's headline and
  development each say the development is reported, proposed, under
  discussion, expected, awaiting confirmation or the like (ADR-0026).
"""

import re
from typing import Final

from daily_digest.config.schema import DailyDigestLimits
from daily_digest.models.digest import DailyDigestInput, DigestSection
from daily_digest.reporting.context import entry_support
from daily_digest.reporting.grounding import Support, unsupported_dates, unsupported_numbers
from daily_digest.reporting.schema import DailyDigestDraft

_URL: Final = re.compile(r"https?://|www\.", re.IGNORECASE)
_DEVELOPING: Final = re.compile(
    r"\b(report(s|ed|edly)?|according to|sources?|said to|propos(e|ed|al|als)|draft|"
    r"consultation|discuss(es|ed|ing|ion|ions)?|talks|negotiat\w*|expect(s|ed)?|"
    r"consider(s|ed|ing)?|weigh(s|ing)?|plan(s|ned|ning)?|stud(y|ies|ying)|feasibility|"
    r"await(s|ing)?|pending|not yet|unconfirmed|preferred bidder|shortlist(s|ed)?|"
    r"tender(s|ed)?|expressions? of interest|bid(s|ders?)?|appl(y|ied|ication)|seek(s|ing)?|"
    r"review(s|ed|ing)?|assess(es|ed|ing)?|prepar(e|es|ed|ing)|may|could|possible|"
    r"potential|would|developing|under way|uncertain|unclear|(still|yet) to be)\b",
    re.IGNORECASE,
)
"""Words that mark a development as not yet established. A Watchlist item's
headline and development must each carry one, so a developing signal can never
read as a confirmed fact (ADR-0026). A floor, not a style guide."""
_REF_IN_PROSE: Final = re.compile(r"\bE\d{2}(?:-S\d+)?\b")


def reads_as_developing(text: str) -> bool:
    """Whether ``text`` marks a development as not yet established."""
    return _DEVELOPING.search(text) is not None


def packet_conflicts(packet: DailyDigestInput) -> tuple[str, ...]:
    """Rules the packet itself breaks. Empty for anything the assembler built.

    The assembler is the gate; this is the lock behind it, so a packet built
    or edited by other means cannot carry another day's development, or one
    development twice, to the writer."""
    conflicts: list[str] = []
    refs = [entry.ref for entry in packet.entries]
    for ref in sorted({r for r in refs if refs.count(r) > 1}):
        conflicts.append(f"entry {ref} appears more than once in the packet.")
    seen: dict[str, str] = {}
    for entry in packet.entries:
        for development in entry.developments:
            if not packet.window.contains(development.verified_at):
                conflicts.append(
                    f"entry {entry.ref} carries a development verified outside the window."
                )
            if development.development_id in seen:
                conflicts.append(
                    f"development {development.development_id} is in both "
                    f"{seen[development.development_id]} and {entry.ref}."
                )
            seen[development.development_id] = entry.ref
        excluded = {e.development_id for e in packet.excluded}
        if excluded & set(entry.development_ids):
            conflicts.append(f"entry {entry.ref} carries a development recorded as excluded.")
    return tuple(conflicts)


def _words(text: str) -> int:
    return len(text.split())


def _prose_conflicts(label: str, text: str, limit: int, support: Support) -> list[str]:
    conflicts: list[str] = []
    if not text.strip():
        conflicts.append(f"{label} is empty.")
        return conflicts
    if _words(text) > limit:
        conflicts.append(f"{label} has {_words(text)} words; the limit is {limit}.")
    if _URL.search(text):
        conflicts.append(f"{label} contains a URL; cite sources only by reference.")
    if _REF_IN_PROSE.search(text):
        conflicts.append(f"{label} names an internal reference; refs belong only in ref fields.")
    numbers = unsupported_numbers(text, support)
    if numbers:
        conflicts.append(
            f"{label} states numbers not in the facts supplied for it: {', '.join(numbers)}. "
            "State figures exactly as supplied; never calculate, convert or round."
        )
    dates = unsupported_dates(text, support)
    if dates:
        conflicts.append(
            f"{label} states dates not in the facts supplied for it: {', '.join(dates)}."
        )
    return conflicts


def draft_conflicts(
    draft: DailyDigestDraft, packet: DailyDigestInput, *, limits: DailyDigestLimits
) -> tuple[str, ...]:
    """Every rule ``draft`` breaks against ``packet``, in a stable order.

    Each entry is a short sentence, usable both as a diagnostic and verbatim
    in the single repair instruction.
    """
    conflicts = list(packet_conflicts(packet))
    entries = {entry.ref: entry for entry in packet.entries}
    supports = {ref: entry_support(entry) for ref, entry in entries.items()}

    body_refs = [item.entry_ref for item in draft.body_items]
    omitted_refs = [o.entry_ref for o in draft.omitted_entries]

    for ref in sorted({r for r in body_refs if body_refs.count(r) > 1}):
        conflicts.append(f"entry {ref} appears more than once in the body.")
    for ref in sorted({r for r in omitted_refs if omitted_refs.count(r) > 1}):
        conflicts.append(f"entry {ref} is omitted more than once.")
    for ref in sorted((set(body_refs) | set(omitted_refs)) - entries.keys()):
        conflicts.append(f"entry {ref} was not supplied.")
    for ref in sorted(set(body_refs) & set(omitted_refs)):
        conflicts.append(f"entry {ref} is both a body item and omitted.")
    for ref in sorted(entries.keys() - set(body_refs) - set(omitted_refs)):
        conflicts.append(f"entry {ref} is neither a body item nor omitted.")

    if packet.entries and not draft.body_items:
        conflicts.append("the body is empty, but eligible entries were supplied.")
    if len(draft.body_items) > limits.max_body_items:
        conflicts.append(
            f"the body has {len(draft.body_items)} items; the limit is {limits.max_body_items}."
        )
    watchlist = [
        ref
        for ref in body_refs
        if ref in entries and entries[ref].section is DigestSection.WATCHLIST
    ]
    if len(watchlist) > limits.max_watchlist_items:
        conflicts.append(
            f"the Watchlist has {len(watchlist)} items; the limit is {limits.max_watchlist_items}."
        )

    for item in draft.body_items:
        entry = entries.get(item.entry_ref)
        if entry is None:
            continue
        label = f"body item {item.entry_ref}"
        offered = set(entry.source_refs)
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
            if ref not in offered:
                conflicts.append(f"{label} cites {ref}, which is not one of its own sources.")
        support = supports[item.entry_ref]
        conflicts += _prose_conflicts(
            f"{label} headline", item.headline, limits.max_headline_words, support
        )
        conflicts += _prose_conflicts(
            f"{label} development", item.development, limits.max_development_words, support
        )
        if entry.section is DigestSection.WATCHLIST:
            for part, text in (("headline", item.headline), ("development", item.development)):
                if not reads_as_developing(text):
                    conflicts.append(
                        f"{label} {part} reads as established, but this Watchlist item is a "
                        "developing signal: say it is reported, proposed, under discussion, "
                        "expected, being considered or awaiting confirmation."
                    )
        conflicts += _prose_conflicts(
            f"{label} why_it_matters",
            item.why_it_matters,
            limits.max_why_it_matters_words,
            support,
        )

    bullets = draft.executive_summary
    if draft.body_items and not bullets:
        conflicts.append("the Executive Summary is empty.")
    if len(bullets) > limits.max_summary_bullets:
        conflicts.append(
            f"the Executive Summary has {len(bullets)} bullets; the limit is "
            f"{limits.max_summary_bullets}."
        )
    if len(bullets) > len(draft.body_items):
        conflicts.append("the Executive Summary has more bullets than the body has items.")
    in_body = set(body_refs) & entries.keys()
    for index, bullet in enumerate(bullets, start=1):
        label = f"summary bullet {index}"
        if not bullet.entry_refs:
            conflicts.append(f"{label} references no body item.")
        orphans = [ref for ref in bullet.entry_refs if ref not in in_body]
        if orphans:
            conflicts.append(
                f"{label} references {', '.join(orphans)}, which is not in the body; the "
                "summary may only summarise body items."
            )
        support = Support()
        for ref in bullet.entry_refs:
            if ref in supports:
                support = support.merge(supports[ref])
        conflicts += _prose_conflicts(label, bullet.text, limits.max_summary_bullet_words, support)

    return tuple(conflicts)


def repair_instruction(conflicts: tuple[str, ...]) -> str:
    """The correction sent with the single repair attempt.

    States the rules broken and asks for a compliant draft from the same
    entries. It never suggests which entries to select."""
    listed = "\n".join(f"- {conflict}" for conflict in conflicts)
    return (
        "Your previous draft broke these rules and was rejected:\n"
        f"{listed}\n"
        "Return one complete draft from the same entries that breaks none of them. Keep "
        "every other editorial choice unless a rule requires changing it. Use only the "
        "facts supplied for each entry."
    )
