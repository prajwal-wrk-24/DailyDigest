# ADR-0001: Record architecture decisions

- **Status:** Accepted
- **Date:** 2026-09-21
- **Milestone:** 0

## Context

The build brief mandates a decision log (section 12, Milestone 0) and a phased build in
which each milestone commits before the next begins. Decisions taken in early milestones
- provider neutrality, the shape of the Story Ledger, verification thresholds - will
constrain later ones, and will be revisited by contributors and by Claude Code sessions
that were not present when the decision was made.

Without a durable record, the reasoning behind a constraint is lost and the constraint
gets relitigated or, worse, silently violated.

## Decision

We will record architecturally significant decisions as numbered Markdown ADRs in
`docs/decisions/`, following Michael Nygard's format. ADRs are immutable once accepted;
a changed decision is a new ADR that supersedes the old one.

"Architecturally significant" means a decision that is expensive to reverse, constrains
future milestones, or deviates from `docs/BUILD_BRIEF.md`.

## Consequences

Contributors gain the reasoning behind existing constraints without archaeology, and
deviations from the brief become explicit and reviewable rather than implicit.

The cost is discipline: an ADR written after the fact, or not at all, makes the log
misleading. `CLAUDE.md` therefore lists adding an ADR as a step in the standard workflow.
The index in `docs/decisions/README.md` must be updated by hand with each new record.

## Alternatives considered

**A single running decision log file.** Simpler to add to, but merge-conflict prone and
offers no stable identifier to reference from code or other documents.

**Commit messages and PR descriptions as the record.** Already exist, but are ordered by
time rather than topic and are effectively unsearchable for "why is it like this".
