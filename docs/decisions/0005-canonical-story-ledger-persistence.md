# ADR-0005: Canonical Story Ledger persistence

- **Status:** Accepted
- **Date:** 2026-09-22
- **Milestone:** 1

## Context

The Story Ledger is the system's memory (brief section 4.4): Markdown digests are
outputs, and the ledger holds the known state and history of every tracked
development. Losing it means losing the ability to tell a genuinely new development
from recycled coverage, which is the system's whole reason to exist.

Milestone 0 gitignored the entire `state/` directory as runtime artefacts. That was
written before there was any state, and it is wrong for the ledger: a file the system
cannot afford to lose should not be untracked.

Three things needed deciding: whether the ledger is version-controlled, what shape the
JSONL takes, and how it is written safely.

## Decision

**The ledger is canonical, version-controlled state.** `state/story_ledger.jsonl` is
tracked in Git. `.gitignore` becomes `state/*` with `!state/story_ledger.jsonl`, so
transient content under `state/` stays ignored. Tests never write to it; they use
`tmp_path`, and an autouse session fixture fails the run if the canonical file changes.

**One JSON object per line, one line per story, holding current state with its history
embedded** - a snapshot, not an append-only event log. `StoryEvent` already carries
milestone, source and digest history (brief section 11), so an event log would store the
same facts twice and require replay on every read. Git supplies the file-level history
that an event log would otherwise provide.

**Lines are sorted by `event_id`.** Since those are UUIDv7 (ADR-0006), id order is
creation order, so a given set of stories has exactly one byte-for-byte representation.

**Writes are atomic: temp file, `fsync`, `os.replace`.** The new content is written to
`story_ledger.jsonl.tmp` in the same directory, flushed and fsynced, then moved into
place. Same-directory replace is atomic on POSIX.

**Reads are strict.** Any line that is not valid JSON, not an object, or not a valid
`StoryEvent` raises `LedgerCorruptionError` naming the line number. Lines are never
skipped. A missing or empty file is a valid empty ledger.

## Consequences

Tracking the ledger means history is reviewable in `git log`, recoverable after a bad
run, and present in a fresh clone - a new environment starts with the system's memory
rather than an empty one.

Deterministic ordering is what makes that usable. Without it, an unrelated write would
reshuffle the file and every commit would show the whole ledger as changed. With it, a
diff shows exactly the stories that moved.

Atomic rewrite matters *because* the file is version-controlled: an in-place rewrite has
a real window in which the file is truncated, and a crash there would leave corruption
to be committed. `os.replace` means a reader, or an interrupted run, sees either the
complete old file or the complete new one.

Failing loudly on a bad line is the deliberate trade. Skipping it would let the system
keep running while quietly forgetting a tracked development - the silent failure mode
brief section 8 rules out for source coverage, applied to memory.

The costs are real:

- **Merge conflicts.** Two branches that both add stories conflict on the file. Sorted
  line-per-story keeps conflicts small and mechanically resolvable, but they will happen
  once runs are automated, and Milestone 10 will have to decide how a scheduled run
  commits its ledger changes.
- **Whole-file rewrite per write.** Every operation rewrites the file, which is O(n) in
  stories. Fine for the hundreds to low thousands of stories expected; if the ledger
  grows past that, this is the thing to revisit (and brief section 12, M12 already lists
  PostgreSQL as a possible future).
- **The ledger is in the repository.** Anything written into a story is published to
  everyone with repository access. Nothing secret may be stored in it.
- **Single process.** There is no file locking. Concurrent writers would lose data.
  Acceptable while runs are sequential; Milestone 10 must confirm it still holds.

## Alternatives considered

**Gitignore the ledger, treat it as a runtime artefact.** Simplest, no merge conflicts.
Rejected: a fresh clone or a new container would start with no memory, which defeats the
purpose of persistent event history.

**Append-only event log, replaying to derive current state.** Full history in the file
and cheap appends. Rejected: `StoryEvent` already embeds its history, so the log would
duplicate it; reads would need replay; and the file would grow without bound. Git
already gives us the audit of changes over time.

**A database (SQLite or PostgreSQL).** Better concurrency and indexed queries. Rejected:
brief section 12, M1 specifies JSONL, and section 12, M12 says to add a database only on
evidence. There is no such evidence yet.

## Amendment (V2 runtime, ADR-0031): PostgreSQL is the V2 runtime store

This decision stays in force for V1, the M9B shadow, and the development, evaluation and
M8 harness paths. For the V2 VPS runtime, ADR-0031 moves the durable home of the Story
Ledger to PostgreSQL, behind the existing `StoryLedger` rules.

The JSONL format and its deterministic, sorted serialiser remain. They serve as the
JSONL backend, the import source, and the byte-exact reconciliation and export format. A
JSONL export kept after V2 cutover is a backup/audit artefact only, never a second
source of truth.
