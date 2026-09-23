"""Story Ledger error types."""


class LedgerError(Exception):
    """Base for every Story Ledger failure."""


class StoryNotFoundError(LedgerError):
    """No story exists for the requested canonical event id."""


class DuplicateStoryError(LedgerError):
    """A story with this canonical event id is already on record."""


class LedgerCorruptionError(LedgerError):
    """The ledger file could not be read as valid, schema-conforming JSONL.

    Raised rather than skipping the offending line: the ledger is canonical
    version-controlled state, so silently dropping a record would lose tracked
    history without anyone noticing.
    """


class InvalidStatusTransitionError(LedgerError):
    """The requested story status change is not an allowed transition."""


class UnknownEventTypeError(LedgerError):
    """The story's event type is not in the configured taxonomy."""


class InvalidStoryError(LedgerError):
    """A write would have produced a story that violates a model invariant.

    Ledger operations build their result with ``model_copy``, which skips
    validation. Persisting an invalid record would write a file the ledger
    cannot load back, so the write is refused instead.
    """
