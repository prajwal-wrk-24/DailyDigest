"""Typed schemas for the YAML files under ``config/``.

These models describe *application behaviour*, never secrets. Credentials live
in the environment and are modelled by :mod:`daily_digest.config.settings`.
"""

import re
from collections.abc import Callable, Iterable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from daily_digest.models.common import EventTypeId
from daily_digest.models.enums import (
    IntelligenceDomain,
    MonitoringDomain,
    ReleaseKind,
    SourceTier,
    SourceType,
)
from daily_digest.models.release import PeriodGranularity, Slug

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LogFormat = Literal["text", "json"]
Environment = Literal["development", "ci", "production"]
Provider = Literal["openai", "anthropic"]
SearchProviderName = Literal["brave", "exa"]


_BARE_DOMAIN = re.compile(r"[a-z0-9.-]+\.[a-z]{2,}")
_DISPLAY_FORM = re.compile(r"\s*([^()]*?[^()\s])\s*\(\s*([^()]*?[^()\s])\s*\)\s*")
"""Exactly "A (B)": one terminal parenthetical, no parenthesis anywhere else."""


def _resolve[T](text: str, match: Callable[[str], T | None]) -> T | None:
    """The configured entry ``text`` names, by exact name or alias.

    Sources often write a name followed by another of its names: "Gulf
    Warehousing Company (GWC Group)", "Trans-Caspian International Transport
    Route (TITR)". When the whole text names nothing and has exactly that
    shape, the part before the parenthesis and the part inside it are each
    matched exactly, and the text resolves only when *both* name the same
    entry (Milestone 5.6.1, ADR-0022).

    This normalises names already known; it never discovers one. A part that
    names nothing - "International Logistics Company (ILC)", "DP World (UAE)",
    "X (formerly Y)" - leaves the whole text unresolved, and so does a pair
    naming two different entries. No acronym, similarity or prefix is tried,
    and nested or repeated parentheses are not parsed.
    """
    whole = match(text)
    if whole is not None:
        return whole
    parts = _DISPLAY_FORM.fullmatch(text)
    if parts is None:
        return None
    name, alias = (match(part) for part in parts.groups())
    return name if name is not None and name is alias else None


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

    search_provider: SearchProviderName = "brave"
    """Which search provider collection uses. Brave is the production default;
    Exa exists for shadow evaluation (Milestone 5.2, ADR-0016) and is selected
    explicitly per command. Changing this is a production-provider decision,
    not a configuration tweak."""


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


class DailyDigestLimits(_StrictModel):
    """Bounds on what the Daily Digest writer is offered and may produce
    (Milestone 6, ADR-0025).

    Every output cap is enforced by validation, which refuses a draft that
    breaks one; nothing is ever trimmed to fit. The input bounds keep what the
    writer sees small: the strongest approved sources and a bounded slice of
    each story's earlier history, never the whole record.
    """

    max_body_items: int = Field(default=12, ge=1, le=30)
    """Body items across every section, the Watchlist included."""

    max_watchlist_items: int = Field(default=3, ge=0, le=10)
    max_summary_bullets: int = Field(default=5, ge=1, le=10)
    max_sources_per_item: int = Field(default=2, ge=1, le=5)
    max_sources_offered: int = Field(default=4, ge=1, le=10)
    max_prior_milestones: int = Field(default=3, ge=0, le=10)
    max_headline_words: int = Field(default=20, ge=5, le=60)
    max_development_words: int = Field(default=110, ge=20, le=400)
    max_why_it_matters_words: int = Field(default=50, ge=10, le=200)
    max_summary_bullet_words: int = Field(default=50, ge=10, le=200)


class WeeklyDigestLimits(_StrictModel):
    """Bounds on what the Weekly Digest writer is offered and may produce
    (Milestone 7, ADR-0027).

    As for the Daily Digest, every output cap is enforced by validation and
    nothing is trimmed to fit. The input bounds keep each story's history
    small: the story's origin and where it stood when the week began, and a
    bounded selection of the week's own milestones that always keeps the
    first, the last and every change of state.
    """

    max_body_items: int = Field(default=12, ge=1, le=30)
    """Body stories across every section, Watch Ahead included. The prompt
    asks for six to ten on an ordinary week; this is the hard cap."""

    max_watch_ahead_items: int = Field(default=3, ge=0, le=10)
    min_summary_bullets: int = Field(default=3, ge=1, le=10)
    """Required unless the body has fewer items: a quiet week of two stories
    needs no more than two bullets."""

    max_summary_bullets: int = Field(default=5, ge=1, le=10)
    max_sources_per_item: int = Field(default=2, ge=1, le=5)
    max_sources_offered: int = Field(default=4, ge=1, le=10)
    max_prior_milestones: int = Field(default=2, ge=1, le=10)
    """Before the week: the story's origin and the latest milestone before the
    window opened - where the story started the week."""

    max_week_milestones: int = Field(default=6, ge=2, le=20)
    """Inside the week: first, last and every change of state are kept first."""

    max_headline_words: int = Field(default=20, ge=5, le=60)
    max_what_changed_words: int = Field(default=130, ge=20, le=400)
    max_why_it_matters_words: int = Field(default=50, ge=10, le=200)
    max_summary_bullet_words: int = Field(default=55, ge=10, le=200)

    @model_validator(mode="after")
    def _bullet_bounds(self) -> "WeeklyDigestLimits":
        if self.min_summary_bullets > self.max_summary_bullets:
            raise ValueError("min_summary_bullets cannot exceed max_summary_bullets")
        return self


class ReportingConfig(_StrictModel):
    """How reports are produced from verified developments (Milestones 6-7)."""

    timezone: str = "Asia/Dubai"
    """The IANA timezone the reporting window and digest date are read in."""

    daily: DailyDigestLimits = Field(default_factory=DailyDigestLimits)
    weekly: WeeklyDigestLimits = Field(default_factory=WeeklyDigestLimits)

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value


Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WEEKDAYS: tuple[Weekday, ...] = get_args(Weekday)


class ShadowConfig(_StrictModel):
    """Scheduled shadow operation (Milestone 9A, ADR-0029).

    Shadow state lives on its own Git branch, never on ``main`` and never in
    ``paths.state_dir``: the canonical Story Ledger is not a shadow run's to
    touch. Windows are read in ``reporting.timezone``.
    """

    state_branch: str = Field(default="shadow-state", pattern=r"^[a-z0-9][a-z0-9._/-]*$")
    """The branch holding the shadow Story Ledger, run records and artefacts."""

    week_ends_on: Weekday = "sunday"
    """The weekly window ends at local midnight starting this day, and covers
    the seven days before it: Sunday means Sunday 00:00 to Sunday 00:00."""

    first_window_hours: int = Field(default=24, ge=1, le=168)
    """A daily run with no completed daily before it reports this many hours
    before its end. Every later window starts where the last completed one
    ended, so coverage has no gaps and no overlaps."""

    @field_validator("state_branch")
    @classmethod
    def _not_main(cls, value: str) -> str:
        if value in {"main", "master"}:
            raise ValueError("shadow state must never live on the production branch")
        return value


class AppConfig(_StrictModel):
    """Root schema for ``config/app.yaml``."""

    environment: Environment
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    collection: CollectionConfig = Field(default_factory=CollectionConfig)
    verification: VerificationConfig = Field(default_factory=VerificationConfig)
    reporting: ReportingConfig = Field(default_factory=ReportingConfig)
    shadow: ShadowConfig = Field(default_factory=ShadowConfig)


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

    service_tier: Literal["standard", "flex"] = "standard"
    """OpenAI processing tier for this stage. ``standard`` sends no tier, exactly as before;
    ``flex`` requests half-price Flex processing, answered with one Standard request only if
    OpenAI confirms it has no Flex capacity (``OpenAIProvider``). Cost is attributed from the
    tier the response reports, never from this setting."""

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


def _quoted_decimal(value: object) -> object:
    """A rate is written as a quoted string, never a YAML number: a bare ``2.50`` is read
    as a binary float, and money arithmetic must not start from one."""
    if isinstance(value, str):
        return value
    raise ValueError(
        f'write a rate as a quoted decimal string such as "2.50", not {type(value).__name__}'
    )


Rate = Annotated[Decimal, BeforeValidator(_quoted_decimal), Field(ge=0, allow_inf_nan=False)]
"""A non-negative decimal price, read from a quoted string (``Decimal`` arithmetic only)."""

_PRICING_SLUG = re.compile(r"^[a-z][a-z0-9_.-]*$")


class TokenRates(_StrictModel):
    """USD per one million tokens, for one token-priced product in one context band."""

    input_per_million: Rate
    """Ordinary (uncached) input tokens."""

    cached_input_per_million: Rate | None = None
    """Input tokens read from the provider's cache. Absent: a call that reports any is
    left unpriced rather than guessed."""

    cache_write_per_million: Rate | None = None
    """Input tokens written to the provider's cache. Absent: as for cached input."""

    output_per_million: Rate
    """Every output token. Reasoning tokens are already counted in it."""


class ContextBand(_StrictModel):
    """Rates that apply while a request's input stays within ``max_input_tokens``."""

    name: str
    max_input_tokens: int | None = Field(default=None, ge=1)
    """Inclusive upper bound on the request's *total* input tokens (cached included), as
    the provider defines its bands. ``None`` is the open-ended last band."""

    tokens: TokenRates

    @field_validator("name")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not _PRICING_SLUG.match(value):
            raise ValueError("a band name is a lowercase slug such as 'short'")
        return value


class RequestRate(_StrictModel):
    """USD per one thousand requests, for a request-priced product."""

    per_thousand_requests: Rate


class PriceEntry(_StrictModel):
    """The list price of one product, for one processing tier, from one date.

    An entry applies from ``effective_from`` until a later entry with the same provider,
    product and tier. Prices are *estimates at public list price* (ADR-0032): credits,
    discounts and invoices are never applied here.
    """

    provider: str
    product: str
    """The model id as the request names it (token-priced), or the operation (request-priced)."""

    service_tier: str | None = None
    """The processing tier as the provider's response reports it. ``None`` for a product
    with no tiers. A call whose response reports no tier is not priced from a tiered entry."""

    effective_from: date
    retrieved_on: date
    """When these rates were last checked against ``source``."""

    source: str
    note: str | None = None

    bands: tuple[ContextBand, ...] = ()
    requests: RequestRate | None = None

    @field_validator("provider")
    @classmethod
    def _provider_slug(cls, value: str) -> str:
        if not _PRICING_SLUG.match(value):
            raise ValueError("a provider is a lowercase slug such as 'openai'")
        return value

    @field_validator("product", "service_tier")
    @classmethod
    def _not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("source")
    @classmethod
    def _cited(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("a price must cite an https:// source")
        return value

    @model_validator(mode="after")
    def _one_pricing_shape(self) -> "PriceEntry":
        if (self.requests is None) == (not self.bands):
            raise ValueError(
                "an entry is priced per token (bands) or per request, not both or neither"
            )
        names = [band.name for band in self.bands]
        if len(set(names)) != len(names):
            raise ValueError("band names must be unique")
        bounds = [band.max_input_tokens for band in self.bands]
        if any(bound is None for bound in bounds[:-1]):
            raise ValueError("only the last band may be open-ended")
        bounded = [bound for bound in bounds if bound is not None]
        if bounded != sorted(set(bounded)):
            raise ValueError("band limits must increase")
        return self


class PricingConfig(_StrictModel):
    """Root schema for ``config/pricing.yaml``: estimated list prices, versioned in Git."""

    prices: tuple[PriceEntry, ...]

    @model_validator(mode="after")
    def _unique(self) -> "PricingConfig":
        keys = [(p.provider, p.product, p.service_tier, p.effective_from) for p in self.prices]
        if len(set(keys)) != len(keys):
            raise ValueError("two prices share a provider, product, tier and effective date")
        return self

    def entry_for(
        self, provider: str, product: str, service_tier: str | None, on: date
    ) -> PriceEntry | None:
        """The entry in force on ``on`` (UTC date): the latest ``effective_from`` not after it,
        matching provider, product and tier exactly. ``None`` when there is none."""
        candidates = [
            entry
            for entry in self.prices
            if entry.provider == provider
            and entry.product == product
            and entry.service_tier == service_tier
            and entry.effective_from <= on
        ]
        return max(candidates, key=lambda entry: entry.effective_from, default=None)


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

    release_kind: ReleaseKind | None = None
    """The release stage this type names - Macroeconomic & Trade Releases
    types only (Milestone 5.7, ADR-0024). The model chooses the event type;
    the stage is read from here, so it is never asked for twice."""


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
        fallback_domains = [d.domain for d in value if d.is_fallback]
        repeated = sorted({str(d) for d in fallback_domains if fallback_domains.count(d) > 1})
        if repeated:
            raise ValueError(f"more than one fallback event type for: {', '.join(repeated)}")
        release = IntelligenceDomain.MACROECONOMICS_TRADE
        misplaced = sorted(
            d.id for d in value if (d.release_kind is not None) != (d.domain is release)
        )
        if misplaced:
            raise ValueError(
                "release_kind is required on every MACROECONOMICS_TRADE type and "
                f"allowed on no other: {', '.join(misplaced)}"
            )
        kinds = [d.release_kind for d in value if d.release_kind is not None]
        doubled = sorted({str(k) for k in kinds if kinds.count(k) > 1})
        if doubled:
            raise ValueError(f"more than one event type for release kind: {', '.join(doubled)}")
        return value

    def for_domains(self, domains: Iterable[IntelligenceDomain]) -> "EventTypesConfig":
        """The subset of the taxonomy belonging to ``domains``, in file order.

        What one monitoring domain's extraction is offered: Government &
        Regulation is never asked to choose a shipping type, nor Shipping a
        regulatory one. Raises ``ValueError`` when nothing is configured for
        those domains, since an extractor with no types could not work.
        """
        wanted = frozenset(domains)
        return EventTypesConfig(
            event_types=tuple(d for d in self.event_types if d.domain in wanted)
        )

    def ids(self) -> frozenset[str]:
        """Every configured event type id."""
        return frozenset(definition.id for definition in self.event_types)

    def is_known(self, event_type: str) -> bool:
        """Whether ``event_type`` is in the configured taxonomy."""
        return any(definition.id == event_type for definition in self.event_types)

    def get(self, event_type: str) -> EventTypeDefinition | None:
        """The definition for ``event_type``, or ``None`` if unconfigured."""
        return next((d for d in self.event_types if d.id == event_type), None)

    def for_release_kind(self, kind: ReleaseKind) -> EventTypeDefinition | None:
        """The event type that names ``kind``, if one is configured."""
        return next((d for d in self.event_types if d.release_kind is kind), None)

    def fallback(self) -> EventTypeDefinition | None:
        """The configured fallback type, or ``None`` if the taxonomy has none.

        Validation allows at most one per intelligence domain, so on the
        per-monitoring-domain subset an extractor actually receives (see
        :meth:`for_domains`) this is that domain's own catch-all. On the whole
        taxonomy it is simply the first in file order.
        """
        return next((d for d in self.event_types if d.is_fallback), None)


class MandatorySource(_StrictModel):
    """A source that must be checked on every run (brief section 8)."""

    name: str = Field(min_length=1)
    domain: str = Field(min_length=1, pattern=r"^[a-z0-9.-]+\.[a-z]{2,}$")
    tier: SourceTier
    source_type: SourceType

    monitored_by: tuple[MonitoringDomain, ...] = Field(min_length=1)
    """The monitoring domains whose runs must check this source. A run checks,
    and reports coverage for, only the sources of its own domain."""

    aliases: tuple[str, ...] = ()
    """Other names an extracted entity may use for the authority behind this
    source. Used to aim one primary-source verification query at the
    authority's own domain, exactly as ``Carrier.official_domain`` does."""

    def matches(self, text: str) -> bool:
        """Whether ``text`` names this source's authority, by name or alias."""
        folded = text.casefold()
        return folded == self.name.casefold() or any(
            folded == alias.casefold() for alias in self.aliases
        )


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

    def for_domain(self, domain: MonitoringDomain) -> "SourcesConfig":
        """The sources one monitoring domain's run must check, in file order."""
        return SourcesConfig(
            mandatory=tuple(source for source in self.mandatory if domain in source.monitored_by)
        )

    def find(self, entity: str) -> MandatorySource | None:
        """The configured source whose authority this entity names (see :func:`_resolve`)."""
        return _resolve(
            entity, lambda text: next((s for s in self.mandatory if s.matches(text)), None)
        )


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
        """The configured carrier this entity names, by name or alias (see :func:`_resolve`)."""
        return _resolve(
            entity, lambda text: next((c for c in self.carriers if c.matches(text)), None)
        )


class Competitor(_StrictModel):
    """A port or terminal operator monitored as a competitor (Milestone 5.3).

    Competitors are to Competitors & Infrastructure what carriers are to
    Shipping & Maritime: one name-and-alias query each, and an official domain
    to aim the primary-source verification query at. Aliases are also what
    makes entity comparison deterministic - see
    :meth:`CompetitorsConfig.canonical_key`.
    """

    name: str = Field(min_length=1)
    """The canonical name. Stored history and comparisons resolve to it."""

    aliases: tuple[str, ...] = ()
    """Other unambiguous names for the same company. Never a bare word that
    another company could be called."""

    official_domains: tuple[str, ...] = Field(min_length=1)
    """The company's own corporate or newsroom domains, verified before being
    added - never a guess. The first is the primary-source verification
    target; all of them classify a retrieved page as first-party."""

    headquarters: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    """Why this company is in the universe, in one line. Every entry needs one:
    the list is a deliberate competitor set, not a directory."""

    monitored_by: tuple[MonitoringDomain, ...] = Field(min_length=1)
    """The monitoring domains that search for this company (Milestone 5.6,
    ADR-0021): one name-and-alias query in each of their runs. Identity is not
    scoped - a competitor's aliases are one entity whoever is reading."""

    alias_evidence: tuple[str, ...] = ()
    """``https://`` URLs of first-party sources establishing the aliases, as
    ``config/entity_aliases.yaml`` requires. Every entry added from Milestone
    5.6 on cites one for each alias; the Milestone 5.3 entries predate it."""

    @field_validator("official_domains")
    @classmethod
    def _bare_domains(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for domain in value:
            if not _BARE_DOMAIN.fullmatch(domain):
                raise ValueError(f"official_domains must be bare domains, got {domain!r}")
        return value

    @field_validator("alias_evidence")
    @classmethod
    def _https_evidence(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for url in value:
            if not url.startswith("https://"):
                raise ValueError(f"alias_evidence must be https:// URLs, got {url!r}")
        return value

    def names(self) -> tuple[str, ...]:
        """The canonical name followed by every alias."""
        return (self.name, *self.aliases)

    def matches(self, text: str) -> bool:
        """Whether ``text`` names this competitor, by name or any alias."""
        folded = text.strip().casefold()
        return any(folded == name.casefold() for name in self.names())


class CompetitorsConfig(_StrictModel):
    """Root schema for ``config/competitors.yaml``."""

    competitors: tuple[Competitor, ...]

    @field_validator("competitors")
    @classmethod
    def _non_empty_and_unambiguous(cls, value: tuple[Competitor, ...]) -> tuple[Competitor, ...]:
        if not value:
            raise ValueError("at least one competitor must be configured")
        owners: dict[str, str] = {}
        clashes: set[str] = set()
        for competitor in value:
            for name in competitor.names():
                folded = name.casefold()
                if folded in owners and owners[folded] != competitor.name:
                    clashes.add(name)
                owners.setdefault(folded, competitor.name)
            if len({name.casefold() for name in competitor.names()}) != len(competitor.names()):
                clashes.add(competitor.name)
        if clashes:
            raise ValueError(
                f"competitor names or aliases are not unique: {', '.join(sorted(clashes))}"
            )
        return value

    def for_domain(self, domain: MonitoringDomain) -> "CompetitorsConfig":
        """The competitors one monitoring domain searches for, in file order.

        Only query construction narrows by domain. Identity uses the whole
        registry, so Logistics' companies fold together in every run.

        Raises:
            ValueError: the domain searches for no competitor.
        """
        return CompetitorsConfig(
            competitors=tuple(c for c in self.competitors if domain in c.monitored_by)
        )

    def find(self, entity: str) -> Competitor | None:
        """The configured competitor this entity names, by name or alias (see :func:`_resolve`)."""
        return _resolve(
            entity, lambda text: next((c for c in self.competitors if c.matches(text)), None)
        )

    def canonical_key(self, entity: str) -> str:
        """A deterministic comparison key for an entity name.

        A configured competitor's name or alias resolves to its casefolded
        canonical name, so "AD Ports", "Abu Dhabi Ports" and "AD Ports Group"
        compare equal. Anything else - an unconfigured company, a port, an
        authority - is just casefolded, exactly as before. The model's own
        entity strings are never rewritten; this only decides equality.
        """
        competitor = self.find(entity)
        return (competitor.name if competitor is not None else entity).casefold()

    def official_domains(self) -> frozenset[str]:
        """Every configured competitor domain."""
        return frozenset(d for c in self.competitors for d in c.official_domains)


ZoneType = Literal[
    "free_zone",
    "economic_zone",
    "special_economic_zone",
    "industrial_city",
    "logistics_zone",
    "zone_authority",
]

_GENERIC_ZONE_WORDS: frozenset[str] = frozenset(
    {
        "free", "freezone", "zone", "zones", "economic", "special", "industrial",
        "city", "cities", "park", "parks", "logistics", "area", "district", "authority",
        "group", "company", "the", "of", "and", "at", "for",
    }
)  # fmt: skip
"""Words that name a kind of zone, not a zone. An alias built only from these
("Free Zone", "Industrial City") would name every zone at once."""


class EconomicZone(_StrictModel):
    """A free zone, economic zone, industrial city or zone authority (Milestone 5.5).

    Zones are to Economic Zones & Industrial Cities what competitors are to
    Competitors & Infrastructure: one name-and-alias query each, official
    domains for the primary-source verification query and first-party
    classification, and deterministic identity through
    :meth:`EconomicZonesConfig.canonical_key` (ADR-0020). Nothing else: no
    tenants, parcels, boundaries, capacity or ownership graph.
    """

    name: str = Field(min_length=1)
    """The canonical name. Comparisons resolve every alias to it."""

    aliases: tuple[str, ...] = ()
    """Other unambiguous names for the same zone. Never a bare place name that a
    port, city or other asset shares (see ``reserved_names``), and never a
    generic phrase such as "Free Zone"."""

    country: str = Field(min_length=1)

    operator: str | None = None
    """Who runs it, for people reading the file. Never used for identity: one
    operator's zones are different zones."""

    official_domains: tuple[str, ...] = ()
    """The zone's or authority's own domains, verified before being added -
    never a guess. May be empty where none could be verified."""

    zone_type: ZoneType
    reason: str = Field(min_length=1)
    """Why this zone is in the universe, in one line."""

    @field_validator("official_domains")
    @classmethod
    def _bare_domains(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for domain in value:
            if not _BARE_DOMAIN.fullmatch(domain):
                raise ValueError(f"official_domains must be bare domains, got {domain!r}")
        return value

    @field_validator("aliases")
    @classmethod
    def _specific_aliases(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for alias in value:
            words = {w.casefold() for w in re.split(r"[^\w]+", alias) if w}
            if not words - _GENERIC_ZONE_WORDS:
                raise ValueError(f"alias {alias!r} names a kind of zone, not a zone")
        return value

    def names(self) -> tuple[str, ...]:
        """The canonical name followed by every alias."""
        return (self.name, *self.aliases)

    def matches(self, text: str) -> bool:
        """Whether ``text`` names this zone, by name or any alias."""
        folded = text.strip().casefold()
        return any(folded == name.casefold() for name in self.names())


class EconomicZonesConfig(_StrictModel):
    """Root schema for ``config/economic_zones.yaml``."""

    reserved_names: tuple[str, ...] = ()
    """Bare place names shared by a zone and a port, city or other asset
    ("Jebel Ali", "Sohar", "Duqm"). No zone may use one as its name or alias,
    so a port story is never folded into a zone."""

    zones: tuple[EconomicZone, ...]

    @model_validator(mode="after")
    def _non_empty_and_unambiguous(self) -> "EconomicZonesConfig":
        if not self.zones:
            raise ValueError("at least one zone must be configured")
        reserved = {name.casefold() for name in self.reserved_names}
        owners: dict[str, str] = {}
        clashes: set[str] = set()
        ambiguous: set[str] = set()
        for zone in self.zones:
            for name in zone.names():
                folded = name.casefold()
                if folded in reserved:
                    ambiguous.add(name)
                if folded in owners and owners[folded] != zone.name:
                    clashes.add(name)
                owners.setdefault(folded, zone.name)
            if len({name.casefold() for name in zone.names()}) != len(zone.names()):
                clashes.add(zone.name)
        if ambiguous:
            raise ValueError(f"zone names or aliases are reserved: {', '.join(sorted(ambiguous))}")
        if clashes:
            raise ValueError(f"zone names or aliases are not unique: {', '.join(sorted(clashes))}")
        return self

    def find(self, entity: str) -> EconomicZone | None:
        """The configured zone this entity names, by name or alias (see :func:`_resolve`)."""
        return _resolve(entity, lambda text: next((z for z in self.zones if z.matches(text)), None))

    def canonical_key(self, entity: str) -> str:
        """A deterministic comparison key for an entity name.

        A configured zone's name or alias resolves to its casefolded canonical
        name, so "KEZAD" and "Khalifa Economic Zones Abu Dhabi" compare equal.
        Anything else is casefolded, exactly as before. Stored entity strings
        are never rewritten; this only decides equality.
        """
        zone = self.find(entity)
        return (zone.name if zone is not None else entity).casefold()

    def official_domains(self) -> frozenset[str]:
        """Every configured zone domain."""
        return frozenset(d for z in self.zones for d in z.official_domains)


class KnownEntity(_StrictModel):
    """One company known under several names (Milestone 5.5 closeout, ADR-0020).

    Only for a company that is in no other identity registry - typically a
    zone tenant - and only where a cited first-party or official source
    establishes the names. Not a company database: no sectors, zones,
    projects or ownership.
    """

    name: str = Field(min_length=1)
    """The canonical name. Comparisons resolve every alias to it."""

    aliases: tuple[str, ...] = Field(min_length=1)
    """Other names the cited evidence establishes for the same company."""

    evidence: tuple[str, ...] = Field(min_length=1)
    """``https://`` URLs of the sources establishing the names - the audit
    trail for why these strings are one company."""

    reason: str = Field(min_length=1)

    @field_validator("evidence")
    @classmethod
    def _https_urls(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for url in value:
            if not url.startswith("https://"):
                raise ValueError(f"evidence must be https:// URLs, got {url!r}")
        return value

    def names(self) -> tuple[str, ...]:
        """The canonical name followed by every alias."""
        return (self.name, *self.aliases)

    def matches(self, text: str) -> bool:
        """Whether ``text`` names this company exactly, by name or any alias."""
        folded = text.strip().casefold()
        return any(folded == name.casefold() for name in self.names())


class EntityAliasesConfig(_StrictModel):
    """Root schema for ``config/entity_aliases.yaml``.

    Matching is exact (casefolded) and nothing else: no prefixes, initials or
    similarity, so "Gulf Cables" never matches "Gulf Cables & Wires" and an
    abbreviation resolves only when it is listed. "Name (Alias)" resolves only
    when both parts are listed for the same company (ADR-0022).
    """

    ambiguous_names: tuple[str, ...] = ()
    """Short names that could mean more than one company ("SABIC" is the
    parent and every subsidiary). No entry may use one as its name or alias."""

    entities: tuple[KnownEntity, ...] = ()

    @model_validator(mode="after")
    def _unambiguous(self) -> "EntityAliasesConfig":
        ambiguous = {name.casefold() for name in self.ambiguous_names}
        owners: dict[str, str] = {}
        clashes: set[str] = set()
        refused: set[str] = set()
        for entity in self.entities:
            for name in entity.names():
                folded = name.casefold()
                if folded in ambiguous:
                    refused.add(name)
                if folded in owners and owners[folded] != entity.name:
                    clashes.add(name)
                owners.setdefault(folded, entity.name)
            if len({name.casefold() for name in entity.names()}) != len(entity.names()):
                clashes.add(entity.name)
        if refused:
            raise ValueError(f"names are listed as ambiguous: {', '.join(sorted(refused))}")
        if clashes:
            raise ValueError(f"names or aliases are not unique: {', '.join(sorted(clashes))}")
        return self

    def find(self, entity: str) -> KnownEntity | None:
        """The known company this entity names exactly, if any (see :func:`_resolve`)."""
        return _resolve(
            entity, lambda text: next((e for e in self.entities if e.matches(text)), None)
        )


class MaterialityGuidance(_StrictModel):
    """One monitoring domain's qualitative materiality guidance.

    Given to the verifier when it judges whether a development is worth
    reporting or worth tracking. Deliberately lists of prose and nothing
    else: no weights, no scores, no thresholds. Materiality here is a
    judgement made against stated guidance, not a number computed from one
    (brief section 13's rule against machinery nobody asked for).
    """

    normally_reportable: tuple[str, ...] = Field(min_length=1)
    normally_trackable: tuple[str, ...] = Field(min_length=1)
    normally_below_threshold: tuple[str, ...] = Field(min_length=1)

    source_hierarchy: tuple[str, ...] = ()
    """Domain-specific evidence precedence, most authoritative first.

    Optional: the verifier prompt already states the general rule (primary
    sources outweigh secondary reporting). A domain adds this only where it
    has more to say - Government & Regulation, where the text of the rule
    itself outranks any account of it."""


class MaterialityConfig(_StrictModel):
    """Root schema for ``config/materiality.yaml``: guidance per monitoring domain."""

    domains: dict[MonitoringDomain, MaterialityGuidance] = Field(min_length=1)

    def for_domain(self, domain: MonitoringDomain) -> MaterialityGuidance:
        """The guidance for one monitoring domain.

        Raises:
            KeyError: no guidance is configured for it.
        """
        try:
            return self.domains[domain]
        except KeyError:
            raise KeyError(f"no materiality guidance is configured for {domain}") from None


CorridorMode = Literal["sea", "rail", "road", "multimodal"]


class Corridor(_StrictModel):
    """A trade corridor: its identity, and the vocabulary used to search for it.

    One registry serves two uses (ADR-0018). For Shipping & Maritime a corridor
    is a maritime lane searched with ``terms`` (Milestone 2). For Trade
    Corridors it is an entity-like identity: a canonical name and unambiguous
    aliases that :meth:`CorridorsConfig.canonical_key` resolves
    deterministically. ``monitored_by`` decides which domains see a corridor,
    so adding Trade Corridors' corridors leaves every other domain's queries
    and extraction context exactly as they were.
    """

    name: str = Field(min_length=1)
    """The canonical name. Comparisons resolve every alias to it."""

    aliases: tuple[str, ...] = ()
    """Other unambiguous names for the same corridor. Never a bare word another
    corridor could be called."""

    terms: tuple[str, ...] = ()
    """Shipping & Maritime's search vocabulary for the lane. Required for a
    corridor Shipping monitors; unused otherwise."""

    geographies: tuple[str, ...] = ()
    """The participating or anchor geographies, for people reading the file
    and for the corridor query. Not a route graph."""

    modes: tuple[CorridorMode, ...] = ()
    reason: str = Field(min_length=1)
    """Why this corridor is configured, in one line."""

    monitored_by: tuple[MonitoringDomain, ...] = Field(min_length=1)
    """The monitoring domains whose runs use this corridor: in their queries
    and in the corridor list their extraction model is given."""

    @model_validator(mode="after")
    def _shipping_needs_terms(self) -> "Corridor":
        if MonitoringDomain.SHIPPING_MARITIME in self.monitored_by and not self.terms:
            raise ValueError(f"corridor {self.name!r} is monitored by Shipping and needs terms")
        return self

    def names(self) -> tuple[str, ...]:
        """The canonical name followed by every alias."""
        return (self.name, *self.aliases)

    def matches(self, text: str) -> bool:
        """Whether ``text`` names this corridor, by name or any alias."""
        folded = text.strip().casefold()
        return any(folded == name.casefold() for name in self.names())


class CorridorsConfig(_StrictModel):
    """Root schema for ``config/corridors.yaml``."""

    corridors: tuple[Corridor, ...]

    @field_validator("corridors")
    @classmethod
    def _non_empty_and_unambiguous(cls, value: tuple[Corridor, ...]) -> tuple[Corridor, ...]:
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
        owners: dict[str, str] = {}
        clashes: set[str] = set()
        for corridor in value:
            for name in corridor.names():
                folded = name.casefold()
                if folded in owners and owners[folded] != corridor.name:
                    clashes.add(name)
                owners.setdefault(folded, corridor.name)
            if len({name.casefold() for name in corridor.names()}) != len(corridor.names()):
                clashes.add(corridor.name)
        if clashes:
            raise ValueError(
                f"corridor names or aliases are not unique: {', '.join(sorted(clashes))}"
            )
        return value

    def for_domain(self, domain: MonitoringDomain) -> "CorridorsConfig":
        """The corridors one monitoring domain's run uses, in file order.

        Raises:
            ValueError: the domain monitors no corridor.
        """
        return CorridorsConfig(
            corridors=tuple(c for c in self.corridors if domain in c.monitored_by)
        )

    def find(self, text: str) -> Corridor | None:
        """The configured corridor this text names, by name or alias.

        "Name (ACRONYM)" resolves only when both parts name the same corridor,
        by the rule every registry shares (ADR-0022).
        """
        return _resolve(
            text, lambda part: next((c for c in self.corridors if c.matches(part)), None)
        )

    def canonical_key(self, text: str) -> str:
        """A deterministic comparison key for a corridor name.

        A configured corridor's name or alias resolves to its casefolded
        canonical name, so "Middle Corridor", "TITR" and "Trans-Caspian
        International Transport Route" compare equal. Anything else - an
        unconfigured corridor named as the source names it - is just
        casefolded, exactly as before. Stored corridor strings are never
        rewritten; this only decides equality.
        """
        corridor = self.find(text)
        return (corridor.name if corridor is not None else text).casefold()


GeographyLevel = Literal["regional", "country", "emirate"]
IssuerType = Literal[
    "statistics_office",
    "central_bank",
    "ministry",
    "investment_agency",
    "supranational",
    "survey_compiler",
]


class ReleaseIssuer(_StrictModel):
    """An institution whose releases or forecasts of an indicator count
    (Milestone 5.7, ADR-0024).

    The source universe is curated: an official statistics office, central
    bank or ministry; a supranational forecaster; or, for a survey such as a
    PMI, its named compiler. A commercial bank's or consultancy's forecast is
    never an issuer.
    """

    id: Slug
    name: str = Field(min_length=1)
    aliases: tuple[str, ...] = ()
    """Other names sources use, for the extraction context. Never used to
    resolve entity strings: the model names the issuer by id."""

    official_domains: tuple[str, ...] = Field(min_length=1)
    """The issuer's own domains, verified before being added - never a guess.
    The first is the primary-source verification target; all of them classify
    a retrieved page as the issuer's own."""

    issuer_type: IssuerType
    tier: SourceTier
    source_type: SourceType
    reason: str = Field(min_length=1)

    @field_validator("official_domains")
    @classmethod
    def _bare_domains(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for domain in value:
            if not _BARE_DOMAIN.fullmatch(domain):
                raise ValueError(f"official_domains must be bare domains, got {domain!r}")
        return value

    def names(self) -> tuple[str, ...]:
        """The name followed by every alias."""
        return (self.name, *self.aliases)


class IndicatorMeasure(_StrictModel):
    """One comparable figure an indicator's releases state.

    The id fixes basis and unit together ("real-growth-yoy-pct",
    "non-oil-real-growth-yoy-pct"): two figures are comparable exactly when
    their measure ids are equal, so real and nominal, total and non-oil, and
    year-on-year and quarter-on-quarter figures are never compared."""

    id: Slug
    label: str = Field(min_length=1)
    unit: str = Field(min_length=1)


class EconomicIndicator(_StrictModel):
    """One indicator family monitored for one geography (Milestone 5.7).

    Metadata about what to monitor, never a store of values: no series, no
    history, no targets.
    """

    id: Slug
    name: str = Field(min_length=1)
    """The display name shown to the models, e.g. "UAE GDP"."""

    aliases: tuple[str, ...] = ()
    """Other names sources use for it, shown to the extraction model."""

    query: str = Field(min_length=1)
    """The one search this indicator issues, written by a person. Plain
    keywords: quoted names ORed together match almost nothing, because
    sources write "the UAE's GDP", not "UAE GDP"."""

    geography: str = Field(min_length=1)
    geography_level: GeographyLevel
    periods: tuple[PeriodGranularity, ...] = Field(min_length=1)
    """The period granularities its releases use. A release for any other
    granularity is not this indicator's."""

    measures: tuple[IndicatorMeasure, ...] = Field(min_length=1)
    issuers: tuple[Slug, ...] = Field(min_length=1)
    """The configured issuers whose releases or forecasts of this indicator
    count, by id."""

    release_kinds: tuple[ReleaseKind, ...] = Field(min_length=1)
    """The stages this indicator's releases can reach. A PMI, for instance, is
    published once and never forecast by a configured institution."""

    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_measures(self) -> "EconomicIndicator":
        ids = [measure.id for measure in self.measures]
        if len(set(ids)) != len(ids):
            raise ValueError(f"indicator {self.id!r} repeats a measure id")
        return self

    def names(self) -> tuple[str, ...]:
        """The name followed by every alias."""
        return (self.name, *self.aliases)

    def measure(self, measure_id: str) -> IndicatorMeasure | None:
        """The configured measure with this id, if the indicator has it."""
        return next((m for m in self.measures if m.id == measure_id), None)


class EconomicIndicatorsConfig(_StrictModel):
    """Root schema for ``config/economic_indicators.yaml`` (Milestone 5.7)."""

    issuers: tuple[ReleaseIssuer, ...] = Field(min_length=1)
    indicators: tuple[EconomicIndicator, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> "EconomicIndicatorsConfig":
        for label, ids in (
            ("issuer", [issuer.id for issuer in self.issuers]),
            ("indicator", [indicator.id for indicator in self.indicators]),
        ):
            repeated = sorted({i for i in ids if ids.count(i) > 1})
            if repeated:
                raise ValueError(f"duplicate {label} ids: {', '.join(repeated)}")
        known = {issuer.id for issuer in self.issuers}
        unknown = sorted({i for indicator in self.indicators for i in indicator.issuers} - known)
        if unknown:
            raise ValueError(f"indicators name unconfigured issuers: {', '.join(unknown)}")
        owners: dict[str, str] = {}
        clashes: set[str] = set()
        for indicator in self.indicators:
            for name in indicator.names():
                folded = name.casefold()
                if folded in owners and owners[folded] != indicator.id:
                    clashes.add(name)
                owners.setdefault(folded, indicator.id)
        if clashes:
            raise ValueError(
                f"indicator names or aliases are not unique: {', '.join(sorted(clashes))}"
            )
        return self

    def get(self, indicator_id: str) -> EconomicIndicator | None:
        """The configured indicator with this id."""
        return next((i for i in self.indicators if i.id == indicator_id), None)

    def issuer(self, issuer_id: str) -> ReleaseIssuer | None:
        """The configured issuer with this id."""
        return next((i for i in self.issuers if i.id == issuer_id), None)

    def measure_ids(self) -> tuple[str, ...]:
        """Every configured measure id, each once, sorted."""
        return tuple(sorted({m.id for i in self.indicators for m in i.measures}))

    def classify(self, host: str) -> ReleaseIssuer | None:
        """The issuer whose own domain ``host`` is, if any."""
        return next((i for i in self.issuers if host in i.official_domains), None)


class ThematicQuery(_StrictModel):
    """One configured thematic search for a monitoring domain."""

    id: str = Field(min_length=1, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    text: str = Field(min_length=1)


class MonitoringDomainConfig(_StrictModel):
    """What distinguishes one monitoring domain's run of the shared pipeline."""

    label: str = Field(min_length=1)
    """Display name, used where a prompt names the domain."""

    intelligence_domains: tuple[IntelligenceDomain, ...] = Field(min_length=1)
    """Which event types extraction is offered: those configured for these."""

    extraction_prompt: str = Field(pattern=r"^[a-z0-9_]+\.md$")
    """File name of the extraction prompt under ``paths.prompts_dir``."""

    priority_geographies: tuple[str, ...] = Field(min_length=1)
    """The short geography list sent as extraction context."""

    source_sweep_terms: str | None = None
    """Terms appended to each ``site:`` sweep of a mandatory source.

    Absent for Shipping & Maritime, whose Milestone 2 query set is built in
    ``collection/queries.py`` from ``carriers.yaml`` and ``corridors.yaml``
    and was deliberately left as it was."""

    competitor_query_terms: str | None = None
    """Terms appended to one name-and-alias query per configured competitor
    (``config/competitors.yaml``). Absent for every domain that does not
    search by competitor."""

    corridor_query_terms: str | None = None
    """Terms appended to one name-and-alias query per corridor this domain
    monitors (``config/corridors.yaml``). Absent for every domain that does
    not search by corridor name; Shipping's lane queries are built in Python."""

    zone_query_terms: str | None = None
    """Terms appended to one name-and-alias query per configured economic zone
    (``config/economic_zones.yaml``). Absent for every domain that does not
    search by zone."""

    tracks_indicator_releases: bool = False
    """Whether this domain tracks the configured economic indicators
    (``config/economic_indicators.yaml``, Milestone 5.7): each indicator's own
    query, and release facts in extraction. False for every other domain,
    which then sees exactly what it saw before the registry existed."""

    def indicators_for(
        self, indicators: EconomicIndicatorsConfig
    ) -> EconomicIndicatorsConfig | None:
        """The indicator registry if this domain tracks releases, else ``None``.

        What every entry point passes on, so no other domain's extraction,
        classification or evidence is touched by the registry."""
        return indicators if self.tracks_indicator_releases else None

    thematic_queries: tuple[ThematicQuery, ...] = ()

    @field_validator("thematic_queries")
    @classmethod
    def _unique_ids(cls, value: tuple[ThematicQuery, ...]) -> tuple[ThematicQuery, ...]:
        ids = [query.id for query in value]
        duplicates = sorted({query_id for query_id in ids if ids.count(query_id) > 1})
        if duplicates:
            raise ValueError(f"duplicate thematic query ids: {', '.join(duplicates)}")
        return value


class MonitoringDomainsConfig(_StrictModel):
    """Root schema for ``config/monitoring_domains.yaml``.

    Every :class:`MonitoringDomain` must be configured: code branches on the
    enum, so a member with no configuration would fail at run time instead
    of at load.
    """

    domains: dict[MonitoringDomain, MonitoringDomainConfig]

    @field_validator("domains")
    @classmethod
    def _every_domain_configured(
        cls, value: dict[MonitoringDomain, MonitoringDomainConfig]
    ) -> dict[MonitoringDomain, MonitoringDomainConfig]:
        missing = sorted(str(domain) for domain in MonitoringDomain if domain not in value)
        if missing:
            raise ValueError(f"monitoring domains not configured: {', '.join(missing)}")
        return value

    def get(self, domain: MonitoringDomain) -> MonitoringDomainConfig:
        """The configuration for ``domain`` (always present once loaded)."""
        return self.domains[domain]
