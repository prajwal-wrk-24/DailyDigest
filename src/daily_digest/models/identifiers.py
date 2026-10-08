"""Canonical identifier generation.

Canonical IDs are minted by application code and never supplied by a model.
The format is ``<prefix>_<uuid7>`` - a short type prefix so an audit trail is
readable at a glance (brief section 4.5), and an RFC 9562 UUIDv7 body so IDs
sort by creation time. That sortability is what lets the Story Ledger write a
deterministic, minimally-diffing file.

UUIDv7 is implemented here rather than taken from a dependency: it is roughly
forty lines of standard library, against ADR-0002's three-dependency budget.
Python 3.14 adds ``uuid.uuid7()`` producing this same wire format, so this
helper can be replaced by it later with no data migration. See ADR-0006.
"""

import os
import threading
import time
import uuid
from typing import Annotated, Final

from pydantic import StringConstraints

_UUID_VERSION_7: Final = 0x7
_RFC_VARIANT: Final = 0b10

# rand_a doubles as a monotonic counter within a millisecond (RFC 9562 method
# 1). Seeded low so there is room to increment before the millisecond rolls.
_COUNTER_BITS: Final = 12
_MAX_COUNTER: Final = (1 << _COUNTER_BITS) - 1
_COUNTER_SEED_MASK: Final = 0x3FF
_RAND_B_MASK: Final = (1 << 62) - 1

_lock = threading.Lock()
_last_timestamp_ms = -1
_counter = 0


def uuid7() -> uuid.UUID:
    """Return a time-ordered UUIDv7.

    Monotonic even when called repeatedly inside one millisecond: successive
    calls increment a counter held in ``rand_a``, so string-sorting a batch of
    IDs recovers the order they were created in.
    """
    global _last_timestamp_ms, _counter

    with _lock:
        timestamp_ms = time.time_ns() // 1_000_000
        if timestamp_ms > _last_timestamp_ms:
            _last_timestamp_ms = timestamp_ms
            _counter = int.from_bytes(os.urandom(2)) & _COUNTER_SEED_MASK
        else:
            # Same millisecond, or the clock stepped backwards. Either way,
            # stay monotonic by keeping the previous timestamp and counting on.
            _counter += 1
            if _counter > _MAX_COUNTER:
                # Counter exhausted: borrow the next millisecond. Harmless -
                # the value is still unique and still ordered.
                _last_timestamp_ms += 1
                _counter = 0
            timestamp_ms = _last_timestamp_ms
        counter = _counter

    value = (
        (timestamp_ms & 0xFFFF_FFFF_FFFF) << 80
        | _UUID_VERSION_7 << 76
        | counter << 64
        | _RFC_VARIANT << 62
        | int.from_bytes(os.urandom(8)) & _RAND_B_MASK
    )
    return uuid.UUID(int=value)


CANDIDATE_ID_PREFIX: Final = "cnd"
STORY_EVENT_ID_PREFIX: Final = "evt"
MILESTONE_ID_PREFIX: Final = "mst"
RESEARCH_RUN_ID_PREFIX: Final = "run"
DIGEST_ID_PREFIX: Final = "dig"
LOGICAL_CALL_ID_PREFIX: Final = "pcl"
INVOCATION_ID_PREFIX: Final = "inv"

# Canonical lowercase UUIDv7 text form: version nibble 7, RFC variant nibble.
_UUID7_PATTERN: Final = r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"

CandidateId = Annotated[
    str, StringConstraints(pattern=rf"^{CANDIDATE_ID_PREFIX}_{_UUID7_PATTERN}$")
]
StoryEventId = Annotated[
    str, StringConstraints(pattern=rf"^{STORY_EVENT_ID_PREFIX}_{_UUID7_PATTERN}$")
]
MilestoneId = Annotated[
    str, StringConstraints(pattern=rf"^{MILESTONE_ID_PREFIX}_{_UUID7_PATTERN}$")
]
ResearchRunId = Annotated[
    str, StringConstraints(pattern=rf"^{RESEARCH_RUN_ID_PREFIX}_{_UUID7_PATTERN}$")
]
DigestId = Annotated[str, StringConstraints(pattern=rf"^{DIGEST_ID_PREFIX}_{_UUID7_PATTERN}$")]
LogicalCallId = Annotated[
    str, StringConstraints(pattern=rf"^{LOGICAL_CALL_ID_PREFIX}_{_UUID7_PATTERN}$")
]
InvocationId = Annotated[
    str, StringConstraints(pattern=rf"^{INVOCATION_ID_PREFIX}_{_UUID7_PATTERN}$")
]


def new_candidate_id() -> str:
    """Mint an identifier for a :class:`~daily_digest.models.events.CandidateEvent`."""
    return f"{CANDIDATE_ID_PREFIX}_{uuid7()}"


def new_story_event_id() -> str:
    """Mint a canonical identifier for a :class:`~daily_digest.models.story.StoryEvent`."""
    return f"{STORY_EVENT_ID_PREFIX}_{uuid7()}"


def new_milestone_id() -> str:
    """Mint an identifier for a :class:`~daily_digest.models.story.StoryMilestone`."""
    return f"{MILESTONE_ID_PREFIX}_{uuid7()}"


def new_research_run_id() -> str:
    """Mint an identifier for a :class:`~daily_digest.models.operations.ResearchRun`."""
    return f"{RESEARCH_RUN_ID_PREFIX}_{uuid7()}"


def new_digest_id() -> str:
    """Mint an identifier for a :class:`~daily_digest.models.operations.DigestRecord`."""
    return f"{DIGEST_ID_PREFIX}_{uuid7()}"


def new_logical_call_id() -> str:
    """Mint an identifier for one logical provider call (``provider_calls.logical_call_id``):
    the actual requests a retry loop makes for one ``generate()`` or ``search()`` share it."""
    return f"{LOGICAL_CALL_ID_PREFIX}_{uuid7()}"


def new_invocation_id() -> str:
    """Mint an identifier for one command execution (``provider_calls.invocation_id``)."""
    return f"{INVOCATION_ID_PREFIX}_{uuid7()}"
