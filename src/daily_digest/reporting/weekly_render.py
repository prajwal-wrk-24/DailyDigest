"""Render a validated ``WeeklyDigest`` as Markdown, deterministically.

The renderer owns layout: the title and period, section order, empty sections
left out, the carry-forward note, figure lines and source links. The writer
owns only the words inside an item. Internal ids, lifecycle labels and
selection reasons stay in the structured artefact and are never rendered.
"""

from datetime import date

from daily_digest.models.digest import DigestStatus
from daily_digest.models.weekly import (
    WEEKLY_LOW_NEWS_TEXT,
    WEEKLY_SECTION_ORDER,
    WEEKLY_SECTION_TITLES,
    WeeklyDigest,
    WeeklyDigestItem,
)
from daily_digest.reporting.context import day_text

_DASH = "\u2013"
"""An en dash, as a date range is typeset."""


def period_heading(first: date, last: date) -> str:
    """``20-26 September 2026`` with an en dash; across months or years, each
    end in full."""
    if first == last:
        return day_text(first)
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day}{_DASH}{day_text(last)}"
    if first.year == last.year:
        return f"{first.day} {first:%B} {_DASH} {day_text(last)}"
    return f"{day_text(first)} {_DASH} {day_text(last)}"


def _window_line(digest: WeeklyDigest) -> str:
    window = digest.window
    start = window.local(window.start)
    end = window.local(window.end)
    return (
        f"_Verified developments from {day_text(start.date())} {start:%H:%M} to "
        f"{day_text(end.date())} {end:%H:%M} ({window.timezone})._"
    )


def _link_text(text: str) -> str:
    return text.replace("[", "(").replace("]", ")")


def _item(item: WeeklyDigestItem) -> list[str]:
    lines = [f"### {item.headline}", ""]
    if item.carry_forward:
        lines += [
            f"_Carried forward: still developing; last changed "
            f"{day_text(item.last_material_change_on)}._",
            "",
        ]
    lines += [item.what_changed, ""]
    if item.figures:
        lines += [f"- {line}" for line in item.figures]
        lines.append("")
    lines += [f"**Why it matters:** {item.why_it_matters}", ""]
    label = "Source" if len(item.sources) == 1 else "Sources"
    links = " · ".join(f"[{_link_text(s.publisher)}]({s.url})" for s in item.sources)
    lines += [f"{label}: {links}", ""]
    return lines


def render_weekly_markdown(digest: WeeklyDigest) -> str:
    """The digest as Markdown, ending in exactly one newline."""
    lines = [
        "# Weekly Executive Digest",
        period_heading(digest.period_start, digest.period_end),
        "",
        _window_line(digest),
        "",
    ]
    if digest.status is DigestStatus.LOW_NEWS or not digest.items:
        lines += [WEEKLY_LOW_NEWS_TEXT, ""]
        return "\n".join(lines).rstrip("\n") + "\n"

    lines += ["## Executive Summary", ""]
    lines += [f"- {bullet.text}" for bullet in digest.executive_summary]
    lines.append("")
    for section in WEEKLY_SECTION_ORDER:
        items = digest.items_in(section)
        if not items:
            continue
        lines += [f"## {WEEKLY_SECTION_TITLES[section]}", ""]
        for item in items:
            lines += _item(item)
    return "\n".join(lines).rstrip("\n") + "\n"
