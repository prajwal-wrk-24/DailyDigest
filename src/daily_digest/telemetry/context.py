"""Who is making a provider request: scoped context for provider-call telemetry (ADR-0032).

Three nested scopes, held in ``contextvars`` so each restores exactly when it exits and
nothing is global state across runs:

* **command** - one execution of a command (``invocation_id``) and the run and attempt it
  is making. The attempt number is the one being *attempted*; it may never become a
  durable attempt if persistence fails, which is why ``invocation_id`` exists.
* **domain** - the monitoring domain being run, when there is one.
* **logical call** - one ``generate()`` or ``search()``: its stage, its ``logical_call_id``
  and a counter that numbers the actual requests it makes (0, 1, 2, ...).

Opening a scope costs nothing and records nothing. A request is recorded only when a
command scope is open (a client used outside a command, such as by an evaluation, has no
run to attribute to).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal

from daily_digest.models.identifiers import new_invocation_id, new_logical_call_id

RunKind = Literal["daily", "weekly"]


class Stage(StrEnum):
    """The cost-producing pipeline stages. The database stores the string, and accepts any
    identifier-shaped value, so a new stage is added here without a migration."""

    COLLECTION = "collection"
    CANDIDATE_EXTRACTION = "candidate_extraction"
    DUPLICATE_ADJUDICATION = "duplicate_adjudication"
    VERIFICATION_EVIDENCE = "verification_evidence"
    VERIFICATION = "verification"
    DAILY_WRITER = "daily_writer"
    WEEKLY_WRITER = "weekly_writer"


UNSCOPED: Final = "unscoped"
"""The stage of a request made inside a command but outside any logical-call scope. It is
recorded rather than lost; a complete run should produce none."""


@dataclass(frozen=True)
class CommandContext:
    """One command execution, and the run and attempt it is making."""

    invocation_id: str
    run_id: str
    run_kind: RunKind
    attempt_number: int


@dataclass
class CallScope:
    """One logical provider call. ``next_request`` numbers its actual requests."""

    stage: str
    logical_call_id: str
    _requests: int = 0

    def next_request(self) -> int:
        number = self._requests
        self._requests += 1
        return number


_command: ContextVar[CommandContext | None] = ContextVar("telemetry_command", default=None)
_domain: ContextVar[str | None] = ContextVar("telemetry_domain", default=None)
_call: ContextVar[CallScope | None] = ContextVar("telemetry_call", default=None)


def current_command() -> CommandContext | None:
    return _command.get()


def current_domain() -> str | None:
    return _domain.get()


def current_call() -> CallScope | None:
    return _call.get()


@contextmanager
def command_scope(
    *,
    run_id: str,
    run_kind: RunKind,
    attempt_number: int,
    invocation_id: str | None = None,
) -> Iterator[CommandContext]:
    """Open a command scope. A fresh ``invocation_id`` is minted unless one is given, so two
    executions that claim the same run and attempt are told apart."""
    context = CommandContext(
        invocation_id=invocation_id or new_invocation_id(),
        run_id=run_id,
        run_kind=run_kind,
        attempt_number=attempt_number,
    )
    token = _command.set(context)
    try:
        yield context
    finally:
        _command.reset(token)


@contextmanager
def domain_scope(domain: str) -> Iterator[None]:
    token = _domain.set(domain)
    try:
        yield
    finally:
        _domain.reset(token)


@contextmanager
def call_scope(stage: str) -> Iterator[CallScope]:
    """Open one logical call. Every request made inside it shares its ``logical_call_id``;
    a second call (a repair, the next query) is a second scope and a new id."""
    scope = CallScope(stage=str(stage), logical_call_id=new_logical_call_id())
    token = _call.set(scope)
    try:
        yield scope
    finally:
        _call.reset(token)
