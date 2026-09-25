"""Render a validated ``DailyDigest`` as Markdown, deterministically.

The renderer owns layout: headings, section order, dates, spacing, empty
sections left out, and source references turned into links. The writer owns
only the words inside an item. The same digest always renders to the same
text, readable both as GitHub Markdown and as plain text. Internal ids and
selection metadata stay in the structured artefact and are never rendered.
"""

import re

from daily_digest.models.digest import (
    LOW_NEWS_TEXT,
    SECTION_ORDER,
    SECTION_TITLES,
    DailyDigest,
    DigestItem,
    DigestStatus,
)
from daily_digest.reporting.context import day_text


def _window_line(digest: DailyDigest) -> str:
    window = digest.window
    start = window.local(window.start)
    end = window.local(window.end)
    return (
        f"_Verified developments from {day_text(start.date())} {start:%H:%M} to "
        f"{day_text(end.date())} {end:%H:%M} ({window.timezone})._"
    )


def _link_text(text: str) -> str:
    return text.replace("[", "(").replace("]", ")")


def _item(item: DigestItem) -> list[str]:
    lines = [f"### {item.headline}", "", item.development, ""]
    if item.figures:
        lines += [f"- {line}" for line in item.figures]
        lines.append("")
    lines += [f"**Why it matters:** {item.why_it_matters}", ""]
    label = "Source" if len(item.sources) == 1 else "Sources"
    links = " · ".join(f"[{_link_text(s.publisher)}]({s.url})" for s in item.sources)
    lines += [f"{label}: {links}", ""]
    return lines


def render_markdown(digest: DailyDigest) -> str:
    """The digest as Markdown, ending in exactly one newline."""
    lines = ["# Daily Executive Digest", day_text(digest.digest_date), "", _window_line(digest), ""]
    if digest.status is DigestStatus.LOW_NEWS or not digest.items:
        lines += [LOW_NEWS_TEXT, ""]
        return "\n".join(lines).rstrip("\n") + "\n"

    lines += ["## Executive Summary", ""]
    lines += [f"- {bullet.text}" for bullet in digest.executive_summary]
    lines.append("")
    for section in SECTION_ORDER:
        items = digest.items_in(section)
        if not items:
            continue
        lines += [f"## {SECTION_TITLES[section]}", ""]
        for item in items:
            lines += _item(item)
    return "\n".join(lines).rstrip("\n") + "\n"


_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def word_count(markdown: str) -> int:
    """Words in the rendered report, each link counted by its text."""
    return len(_LINK.sub(r"\1", markdown).split())
