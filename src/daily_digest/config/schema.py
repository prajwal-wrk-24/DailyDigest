"""Typed schemas for the YAML files under ``config/``.

These models describe *application behaviour*, never secrets. Credentials live
in the environment and are modelled by :mod:`daily_digest.config.settings`.
"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from daily_digest.models.common import EventTypeId
from daily_digest.models.enums import IntelligenceDomain

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LogFormat = Literal["text", "json"]
Environment = Literal["development", "ci", "production"]
Provider = Literal["openai", "anthropic"]


class _StrictModel(BaseModel):
    """Base for config models: unknown keys are an error, not a silent no-op.

    A typo in a YAML key would otherwise be ignored and the default used, which
    is exactly the kind of silent misconfiguration the brief's audit
    requirements rule out.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)


class LoggingConfig(_StrictModel):
    """How the application emits logs."""

    level: LogLevel = "INFO"
    format: LogFormat = "text"


class PathsConfig(_StrictModel):
    """Filesystem locations for run state and generated output.

    ``state_dir`` holds canonical, version-controlled application state - the
    Story Ledger (see ADR-0005). ``runs_dir`` and ``digests_dir`` hold runtime
    artefacts and are gitignored.

    None of these are created at import time; the milestone that first writes
    to one is responsible for creating it.
    """

    state_dir: Path = Path("state")
    runs_dir: Path = Path("runs")
    digests_dir: Path = Path("digests")


class AppConfig(_StrictModel):
    """Root schema for ``config/app.yaml``."""

    environment: Environment
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)


class StageModelConfig(_StrictModel):
    """Provider and model assigned to a single workflow stage.

    Model identifiers are placeholders until Milestone 3 pins them against
    current provider documentation. Nothing in this milestone constructs a
    client from these values.
    """

    provider: Provider
    model: str = Field(min_length=1)


class ModelsConfig(_StrictModel):
    """Root schema for ``config/models.yaml``.

    Stages are a mapping rather than named fields so that adding a stage is a
    configuration change, not a code change - brief section 4.1 requires model
    assignment to be configurable without rewriting the core workflow.
    """

    stages: dict[str, StageModelConfig]

    @field_validator("stages")
    @classmethod
    def _reject_empty(cls, value: dict[str, StageModelConfig]) -> dict[str, StageModelConfig]:
        if not value:
            raise ValueError("at least one workflow stage must be configured")
        return value


class EventTypeDefinition(_StrictModel):
    """One business event type from ``config/event_types.yaml``."""

    id: EventTypeId
    label: str = Field(min_length=1)
    domain: IntelligenceDomain


class EventTypesConfig(_StrictModel):
    """Root schema for ``config/event_types.yaml``, and the runtime registry.

    Event types are configuration rather than a Python enum because the
    taxonomy is expected to change: adding one must not require a code change.
    Models therefore validate the *shape* of an event type and defer membership
    to this registry, which is checked at the boundary that has it.
    """

    event_types: tuple[EventTypeDefinition, ...]

    @field_validator("event_types")
    @classmethod
    def _non_empty_and_unique(
        cls, value: tuple[EventTypeDefinition, ...]
    ) -> tuple[EventTypeDefinition, ...]:
        if not value:
            raise ValueError("at least one event type must be configured")
        seen: set[str] = set()
        duplicates: set[str] = set()
        for definition in value:
            if definition.id in seen:
                duplicates.add(definition.id)
            seen.add(definition.id)
        if duplicates:
            raise ValueError(f"duplicate event type ids: {', '.join(sorted(duplicates))}")
        return value

    def ids(self) -> frozenset[str]:
        """Every configured event type id."""
        return frozenset(definition.id for definition in self.event_types)

    def is_known(self, event_type: str) -> bool:
        """Whether ``event_type`` is in the configured taxonomy."""
        return any(definition.id == event_type for definition in self.event_types)

    def get(self, event_type: str) -> EventTypeDefinition | None:
        """The definition for ``event_type``, or ``None`` if unconfigured."""
        return next((d for d in self.event_types if d.id == event_type), None)
