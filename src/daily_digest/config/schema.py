"""Typed schemas for the YAML files under ``config/``.

These models describe *application behaviour*, never secrets. Credentials live
in the environment and are modelled by :mod:`daily_digest.config.settings`.
"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from daily_digest.models.common import EventTypeId
from daily_digest.models.enums import IntelligenceDomain, SourceTier, SourceType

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
    Story Ledger (see ADR-0005). ``prompts_dir`` holds version-controlled
    prompt templates. ``runs_dir`` and ``digests_dir`` hold runtime artefacts
    and are gitignored.

    None of these are created at import time; the milestone that first writes
    to one is responsible for creating it.
    """

    state_dir: Path = Path("state")
    prompts_dir: Path = Path("prompts")
    runs_dir: Path = Path("runs")
    digests_dir: Path = Path("digests")


class CollectionConfig(_StrictModel):
    """Caps on retrieval volume and effort.

    Brief section 15 requires configuration to set maximums for search
    requests and retries. These are those maximums: every query costs money,
    so the ceiling is configuration rather than a constant in code.
    """

    max_queries_per_run: int = Field(default=25, ge=1, le=200)
    max_results_per_query: int = Field(default=10, ge=1, le=50)
    freshness_days: int | None = Field(default=7, ge=1, le=365)
    request_timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    max_retry_attempts: int = Field(default=3, ge=1, le=10)


class VerificationConfig(_StrictModel):
    """Caps on verification effort, per candidate.

    Verification searches are per *candidate*, not per run, so
    ``CollectionConfig``'s run-level ceiling does not bound them. Without a cap
    here a large candidate set would multiply into an unbounded number of
    search requests.
    """

    max_searches_per_candidate: int = Field(default=3, ge=0, le=10)
    max_results_per_search: int = Field(default=5, ge=1, le=20)
    max_shortlist_stories: int = Field(default=5, ge=1, le=20)
    """How many prior stories the verifier may compare against. The whole
    ledger is never sent (brief section 12's shortlist requirement)."""


class AppConfig(_StrictModel):
    """Root schema for ``config/app.yaml``."""

    environment: Environment
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    collection: CollectionConfig = Field(default_factory=CollectionConfig)
    verification: VerificationConfig = Field(default_factory=VerificationConfig)


class StageModelConfig(_StrictModel):
    """Provider and model assigned to a single workflow stage.

    Model identifiers not yet pinned against current provider documentation
    remain placeholders. Nothing constructs a client from an unpinned value.
    """

    provider: Provider
    model: str = Field(min_length=1)

    reasoning_effort: str | None = None
    """Reasoning effort for stages whose model supports it.

    Kept a plain optional string rather than an enum: the vocabulary belongs
    to the provider, and a stage whose provider has no such concept simply
    leaves it unset, where it is omitted from the request entirely. Verification
    runs deliberately higher than extraction (ADR-0013).
    """

    input_price_per_million_tokens: float | None = Field(default=None, ge=0.0)
    output_price_per_million_tokens: float | None = Field(default=None, ge=0.0)
    """Pricing for :func:`daily_digest.extraction.cost.estimate_cost_usd`.

    Both absent by default. Cost estimation is a configuration-driven,
    isolated helper (brief section 15: no scattered token prices) - it is not
    this project's job to guess a provider's published rates, so a stage
    reports zero estimated cost until its rates are entered here.
    """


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

    description: str | None = None
    """A short, general semantic definition - what distinguishes this event
    type from adjacent ones (brief section 4.3's structured-handoff spirit
    applied to configuration: the taxonomy is the source of truth for event
    semantics, so extraction reads this rather than a copy embedded in the
    prompt). Optional so existing minimal entries stay valid; absent for a
    type simply means the label alone is expected to be unambiguous."""

    is_fallback: bool = False
    """Whether this is the taxonomy's controlled catch-all.

    Extraction substitutes this event type when a real development does not
    fit any configured type (instruction: "use the configured fallback type
    if one exists"). A registry property rather than a hardcoded id in Python,
    so renaming or reorganising the taxonomy never breaks the fallback path.
    """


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

    def fallback(self) -> EventTypeDefinition | None:
        """The configured fallback type, or ``None`` if the taxonomy has none.

        At most one is expected; if more than one is marked, the first in
        file order is used rather than raising, since the taxonomy is
        reviewed configuration, not a place to fail a whole run over.
        """
        return next((d for d in self.event_types if d.is_fallback), None)


class MandatorySource(_StrictModel):
    """A source that must be checked on every run (brief section 8)."""

    name: str = Field(min_length=1)
    domain: str = Field(min_length=1, pattern=r"^[a-z0-9.-]+\.[a-z]{2,}$")
    tier: SourceTier
    source_type: SourceType


class SourcesConfig(_StrictModel):
    """Root schema for ``config/sources.yaml``."""

    mandatory: tuple[MandatorySource, ...]

    @field_validator("mandatory")
    @classmethod
    def _non_empty_and_unique(
        cls, value: tuple[MandatorySource, ...]
    ) -> tuple[MandatorySource, ...]:
        if not value:
            raise ValueError("at least one mandatory source must be configured")
        seen: set[str] = set()
        duplicates: set[str] = set()
        for source in value:
            if source.domain in seen:
                duplicates.add(source.domain)
            seen.add(source.domain)
        if duplicates:
            raise ValueError(f"duplicate mandatory source domains: {', '.join(sorted(duplicates))}")
        return value

    def domains(self) -> tuple[str, ...]:
        """Every configured mandatory domain, in file order."""
        return tuple(source.domain for source in self.mandatory)


class Carrier(_StrictModel):
    """An ocean carrier monitored for GCC-relevant activity."""

    name: str = Field(min_length=1)
    aliases: tuple[str, ...] = ()

    official_domain: str | None = Field(default=None, pattern=r"^[a-z0-9.-]+\.[a-z]{2,}$")
    """The carrier's own newsroom/advisory domain, where one is known.

    Used to aim a primary-source verification query at what the company
    itself said (brief section 8's source hierarchy). A company announcement
    establishes what that company announced - broader commercial consequences
    still need independent evidence, which is why this only shapes one of the
    queries rather than settling the verdict.
    """

    def matches(self, text: str) -> bool:
        """Whether ``text`` names this carrier, by name or any alias."""
        folded = text.casefold()
        return folded == self.name.casefold() or any(
            folded == alias.casefold() for alias in self.aliases
        )


class CarriersConfig(_StrictModel):
    """Root schema for ``config/carriers.yaml``."""

    carriers: tuple[Carrier, ...]

    @field_validator("carriers")
    @classmethod
    def _non_empty_and_unique(cls, value: tuple[Carrier, ...]) -> tuple[Carrier, ...]:
        if not value:
            raise ValueError("at least one carrier must be configured")
        seen: set[str] = set()
        duplicates: set[str] = set()
        for carrier in value:
            if carrier.name in seen:
                duplicates.add(carrier.name)
            seen.add(carrier.name)
        if duplicates:
            raise ValueError(f"duplicate carrier names: {', '.join(sorted(duplicates))}")
        return value

    def find(self, entity: str) -> Carrier | None:
        """The configured carrier this entity names, by name or alias."""
        return next((carrier for carrier in self.carriers if carrier.matches(entity)), None)


class MaterialityConfig(_StrictModel):
    """Root schema for ``config/materiality.yaml``.

    Qualitative guidance the verifier is given when judging whether a
    development is worth reporting or worth tracking. Deliberately three
    lists of prose and nothing else: no weights, no scores, no thresholds.
    Materiality here is a judgement made against stated guidance, not a
    number computed from one (brief section 13's rule against machinery
    nobody asked for).
    """

    normally_reportable: tuple[str, ...] = Field(min_length=1)
    normally_trackable: tuple[str, ...] = Field(min_length=1)
    normally_below_threshold: tuple[str, ...] = Field(min_length=1)


class Corridor(_StrictModel):
    """A trade corridor and the vocabulary used to search for it."""

    name: str = Field(min_length=1)
    terms: tuple[str, ...] = Field(min_length=1)


class CorridorsConfig(_StrictModel):
    """Root schema for ``config/corridors.yaml``."""

    corridors: tuple[Corridor, ...]

    @field_validator("corridors")
    @classmethod
    def _non_empty_and_unique(cls, value: tuple[Corridor, ...]) -> tuple[Corridor, ...]:
        if not value:
            raise ValueError("at least one corridor must be configured")
        seen: set[str] = set()
        duplicates: set[str] = set()
        for corridor in value:
            if corridor.name in seen:
                duplicates.add(corridor.name)
            seen.add(corridor.name)
        if duplicates:
            raise ValueError(f"duplicate corridor names: {', '.join(sorted(duplicates))}")
        return value
