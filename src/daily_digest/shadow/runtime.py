"""What a shadow run reads from, and makes durable in, its runtime state.

The orchestrator decides *what* a run does: windows, refusals, ordering,
outcomes. This module is *where* the state it works from lives. A
:class:`RuntimeStore` is the one object between them, so the orchestrator never
builds a path, copies a file or parses a record directory (ADR-0031):

* **Run control** - the run records and the reviewed collision decisions that
  decide whether a window runs, waits or is already settled.
* **The Story Ledger** - a read-only snapshot of the shadow ledger, and a
  working copy a run mutates.
* **Reporting inputs** - the verdicts of completed runs the Weekly Digest reads.
* **The duplicate-adjudication cache.**
* **Durability** - ``verify`` before a run and ``persist`` after it.

**A store is one unit of work.** One instance serves one state-changing command:

1. ``verify`` checks the state is safe to run on and returns the base version.
2. Between ``verify`` and ``persist`` a command may write: save records and
   decisions, stage and promote the ledger. Those writes are *provisional*. The
   same store reads its own provisional state back - ``stories`` and
   ``ledger_version`` after ``promote_staged_ledger``, ``records`` after
   ``save_record`` - which the orchestrator relies on.
3. ``persist(base=...)`` makes them durable, only on top of the version
   ``verify`` returned. Abandoning the unit of work means not calling it.

Promoting the staged ledger therefore does **not** mean the state has been
committed: it means the ledger a later ``persist`` will commit. Durability
happens at ``persist``, and nowhere else. (The adjudication cache is the one
exception: a decision is kept as soon as it is made, because it is a cache.)

The store does not decide anything about a run. Whether a refused batch may be
reported, whether a window is settled and which verdicts count are the
orchestrator's rules, applied to what the store returns.

:class:`FileRuntimeStore` is today's one layout: a directory (ADR-0029). The Git
branch store and the local directory store inherit it and add only ``verify``
and ``persist``. Nothing here changes what is written or where.
"""

import hashlib
import os
import shutil
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path
from typing import Final, Protocol

from daily_digest.config.schema import EventTypesConfig
from daily_digest.ledger.store import StoryLedger, default_ledger_path
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.story import StoryEvent
from daily_digest.shadow.outcome import RunOutcome
from daily_digest.shadow.records import (
    REVIEW_FILENAME,
    CollisionDecision,
    RunRecord,
    load_decisions,
    load_records,
    record_path,
    write_decision,
    write_record,
)
from daily_digest.verification.adjudication import (
    CACHE_DIRNAME as ADJUDICATION_CACHE_DIRNAME,
)
from daily_digest.verification.adjudication import AdjudicationCache, DirectoryAdjudicationCache
from daily_digest.verification.artifacts import read_verdicts, verdicts_path

SHADOW_LEDGER_DIRNAME: Final = "state"
"""The directory holding the shadow Story Ledger, inside the state root."""

STAGING_DIRNAME: Final = ".staging"
"""Where a run stages its ledger before promotion. Ignored on the branch."""


def sha256_of(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


class RuntimeStore(Protocol):
    """The state a shadow run reads, mutates and makes durable: one unit of work
    per instance (see the module docstring)."""

    root: Path
    """Where this store's artefacts live: the ``runs/`` and ``digests/`` a run
    writes. Artefacts are never the authority for a later run's decisions."""

    wants_outcome: bool
    """Whether ``persist`` needs a :class:`~daily_digest.shadow.outcome.RunOutcome`. A
    file store reads what a run produced from the files beside its record, so it does not;
    a database store is the authority and cannot, so the orchestrator builds one for it
    only."""

    # -- durability --------------------------------------------------------

    def verify(self) -> str | None:
        """Check the state is safe to run on; return the base version it is at."""
        ...

    def persist(
        self, message: str, *, base: str | None, outcome: RunOutcome | None = None
    ) -> str | None:
        """Make everything written since ``verify`` durable, only on top of
        ``base``; return the new version. Nothing written before this is durable.
        ``outcome`` is the attempt's facts that a record cannot carry; a store with
        ``wants_outcome`` requires it for an attempt, the others ignore it."""
        ...

    # -- run control -------------------------------------------------------

    def records(self) -> dict[str, RunRecord]:
        """Every run record, by run id, including ones saved but not yet persisted."""
        ...

    def decisions(self) -> dict[str, CollisionDecision]:
        """Every reviewed collision decision, by fingerprint."""
        ...

    def save_record(self, record: RunRecord, *, review: str | None = None) -> None:
        """Provisionally write a run's record, after its review packet when there
        is one: the record is what a retry trusts, so it goes last."""
        ...

    def save_decision(self, decision: CollisionDecision) -> None:
        """Provisionally write a reviewed collision decision."""
        ...

    def adjudication_cache(self) -> AdjudicationCache:
        """Earlier duplicate-adjudication decisions, by fingerprint. Unlike every
        other write, a decision put here is kept at once."""
        ...

    # -- the Story Ledger --------------------------------------------------

    def ledger_version(self) -> str | None:
        """An opaque token for the shadow ledger's current state, ``None`` while
        it has none. Equal tokens mean an unchanged ledger. It is recorded before
        and after a run, and compared to prove a weekly run wrote nothing. What
        it is made of - a checksum, a counter - is the store's business."""
        ...

    def stories(self) -> tuple[StoryEvent, ...]:
        """A read-only snapshot of the shadow ledger as this store now holds it,
        in canonical order."""
        ...

    def stage_ledger(self) -> None:
        """Begin a working copy of the ledger, discarding any earlier one."""
        ...

    def open_staged_ledger(self, event_types: EventTypesConfig) -> StoryLedger:
        """The working copy, which a run mutates. Its changes are not part of
        ``stories`` until promoted."""
        ...

    def promote_staged_ledger(self) -> None:
        """Make the working copy the ledger the next ``persist`` will commit. It is
        not durable yet. Only a completed run does this."""
        ...

    def discard_staged_ledger(self) -> None:
        """Drop the working copy, promoted or not."""
        ...

    # -- reporting inputs --------------------------------------------------

    def verified_developments(self, records: Sequence[RunRecord]) -> tuple[VerifiedEvent, ...]:
        """The validated verdicts the given runs recorded: in run order, then
        domain order, then verification order. A read, not a rule - whether a
        run may be reported is for the caller to decide first."""
        ...


class FileRuntimeStore(ABC):
    """The runtime state as a directory (ADR-0029).

    ``<root>/state/story_ledger.jsonl`` is the shadow ledger,
    ``<root>/shadow_runs/<run_id>/record.json`` the records,
    ``<root>/collision_decisions/`` the reviewed decisions and
    ``<root>/duplicate_adjudications/`` the cache. Subclasses decide how that
    directory is made durable. It satisfies :class:`RuntimeStore` structurally.
    """

    wants_outcome = False

    def __init__(self, root: Path) -> None:
        self.root = root

    @abstractmethod
    def verify(self) -> str | None: ...

    @abstractmethod
    def persist(
        self, message: str, *, base: str | None, outcome: RunOutcome | None = None
    ) -> str | None: ...

    @property
    def _ledger_path(self) -> Path:
        return default_ledger_path(self.root / SHADOW_LEDGER_DIRNAME)

    @property
    def _staging_dir(self) -> Path:
        return self.root / STAGING_DIRNAME

    def records(self) -> dict[str, RunRecord]:
        return load_records(self.root)

    def decisions(self) -> dict[str, CollisionDecision]:
        return load_decisions(self.root)

    def save_record(self, record: RunRecord, *, review: str | None = None) -> None:
        if review is not None:
            directory = record_path(self.root, record.run_id).parent
            directory.mkdir(parents=True, exist_ok=True)
            (directory / REVIEW_FILENAME).write_text(review, encoding="utf-8")
        write_record(self.root, record)

    def save_decision(self, decision: CollisionDecision) -> None:
        write_decision(self.root, decision)

    def adjudication_cache(self) -> AdjudicationCache:
        return DirectoryAdjudicationCache(self.root / ADJUDICATION_CACHE_DIRNAME)

    def ledger_version(self) -> str | None:
        """The file layout's token is the checksum of the ledger file."""
        return sha256_of(self._ledger_path)

    def stories(self) -> tuple[StoryEvent, ...]:
        return StoryLedger(self._ledger_path).list_stories()

    def stage_ledger(self) -> None:
        shutil.rmtree(self._staging_dir, ignore_errors=True)
        self._staging_dir.mkdir(parents=True)
        if self._ledger_path.exists():
            shutil.copy2(self._ledger_path, default_ledger_path(self._staging_dir))

    def open_staged_ledger(self, event_types: EventTypesConfig) -> StoryLedger:
        return StoryLedger(default_ledger_path(self._staging_dir), event_types=event_types)

    def promote_staged_ledger(self) -> None:
        staged = default_ledger_path(self._staging_dir)
        if staged.exists():
            os.replace(staged, self._ledger_path)

    def discard_staged_ledger(self) -> None:
        shutil.rmtree(self._staging_dir, ignore_errors=True)

    def verified_developments(self, records: Sequence[RunRecord]) -> tuple[VerifiedEvent, ...]:
        events: list[VerifiedEvent] = []
        for record in records:
            for ref in record.domain_runs:
                events.extend(read_verdicts(verdicts_path(self.root / ref.run_dir)))
        return tuple(events)
