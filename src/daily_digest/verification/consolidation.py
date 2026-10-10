"""Consolidate one run's candidates that describe the same development.

Collection and extraction treat every page independently, so a development
covered by ten outlets arrives here as ten candidates. Verified one by one
against an empty ledger, each is NEW, and more than one could open a story -
the Milestone 5.4 live run did exactly that. This stage groups them first, so
one development gets one shortlist, one evidence packet, one verification and
at most one mutation plan (ADR-0019).

**Deterministic and conservative.** Pure Python over fields extraction already
produced, with the same configured aliases the historical shortlist uses. No
model, no embeddings, no similarity search. A wrong merge would hide a real
development behind another one's verdict; a missed merge costs one extra
verification. So every rule below is a reason to *keep candidates apart*, and a
pair is grouped only when none of them fires:

1. **Same event type** (and so the same intelligence domain). No compatibility
   matrix: a pair that differs only here is recorded as a disagreement.
2. **No conflicting occurrence dates.** An unknown date conflicts with nothing;
   two known dates may differ by one day (time zones, overnight wires).
3. **No disjoint countries**, when both name any.
4. **A shared identity**: a canonical entity (configured competitor, zone,
   known-entity, carrier or authority aliases fold together) or a canonical
   corridor.
5. **No two-sided exclusive entity.** If each names an operator or asset the
   other neither shares nor mentions, they are different developments - an
   operator's two terminals, a port's two operators, an authority's two
   concessions.
   Nor may one side name a company that extends a name on the other with a
   distinctive word ("Gulf Cables" vs "Gulf Cables & Wires").
6. **No two-sided exclusive name in the headlines.** The same test on the
   capitalised words of each headline, which is where a node or asset appears
   when extraction did not list it as an entity.
7. **Enough shared evidence**: shared identities plus the distinctive words
   both headlines and summaries use beyond those names must reach
   :data:`MIN_SHARED_EVIDENCE` - two further words with one shared identity,
   one with two, none once operator, partner and asset all coincide. Words
   of a shared identity's canonical name, and the zone-investment vocabulary
   ("plant", "build", "lease"), never count as shared words.

**Indicator releases (Milestone 5.7, ADR-0024) replace rules 3-7 with their
configured identity.** Two release candidates are one development only when
they report the same indicator, reference period, stage (rule 1) and issuer,
with no conflicting dates (rule 2) - an official release and its wire and
newspaper coverage. One exception (M9B, ADR-0024 amendment): an ESTIMATE and an
ACTUAL report of one issuer's release are one development when both were
published within the date tolerance and every measure they both state has the
same value - "preliminary" is an outlet's wording, not a second release. A
FORECAST or REVISION, differing or disjoint figures, or a missing publication
date keep them apart. Different issuers' forecasts of one period stay apart:
each is attributed. Entities and headline words decide nothing here, because
outlets name a statistics office in a dozen ways while the release identity
is exact.

Grouping is complete-linkage: a candidate joins a group only if it passes every
rule against *every* member, so A~B and B~C never chain A into C's group.

This is not historical matching. It runs first, within the run, and never
consults the Story Ledger; the shortlist still decides what prior stories the
verifier sees (brief section 12).
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from daily_digest.config.schema import (
    CarriersConfig,
    CompetitorsConfig,
    CorridorsConfig,
    EconomicZonesConfig,
    EntityAliasesConfig,
    SourcesConfig,
)
from daily_digest.logging_setup import get_logger
from daily_digest.models.enums import ReleaseKind, SourceTier
from daily_digest.models.events import CandidateEvent, Source
from daily_digest.models.release import IndicatorRelease
from daily_digest.models.search import ResultOrigin
from daily_digest.models.verification import (
    CandidateGroup,
    ConsolidationResult,
    EventTypeDisagreement,
    GroupMember,
    LedgerMutationPlan,
    MutationAction,
)
from daily_digest.verification.shortlist import (
    EntityKey,
    corridor_key,
    date_gap,
    significant_words,
)

logger = get_logger(__name__)

MAX_GROUP_SOURCES: Final = 5
"""Sources the representative carries for its group, its own first.

Enough to show the verifier that several independent outlets report the same
thing, and past the evidence gatherer's thin-evidence threshold; few enough
that a development covered by twenty outlets does not flood the prompt. Only
titles, publishers and dates are carried - never article text."""

MIN_SHARED_EVIDENCE: Final = 3
"""Shared identities plus shared distinctive words a pair needs (rule 7).

One shared operator and one common word is how two different announcements
by one company look; three independent points of agreement, with none of the
conflict rules firing, is how one development reported twice looks."""

DATE_TOLERANCE_DAYS: Final = 1
"""Two known occurrence dates this close are one date reported across time
zones. Further apart, they are different events."""

_GENERIC_WORDS: Final[frozenset[str]] = frozenset(
    {
        # Words every development in these domains shares. Never evidence that
        # two candidates are the same one.
        "port", "ports", "terminal", "terminals", "corridor", "corridors",
        "service", "services", "rail", "railway", "railways", "logistics",
        "freight", "cargo", "container", "containers", "shipping", "line",
        "launch", "launches", "launched", "group", "company", "trade", "route",
        "routes", "network", "project", "deal", "agreement", "operator",
        "operators", "operations", "hub", "link", "new", "announces",
        "announced", "said", "says", "has", "have", "had", "will", "was",
        "were", "been", "that", "this", "which", "their", "after", "over",
        "between", "than", "also", "per", "its", "into", "via", "under",
    }
)  # fmt: skip

_INVESTMENT_WORDS: Final[frozenset[str]] = frozenset(
    {
        # What every zone and tenant-investment story says (Milestone 5.5
        # closeout). Removed from the shared-word count only (rule 7), never
        # from the headline-name rule, so it can only keep pairs apart: one
        # tenant's two plants in one zone both "sign" to "build" a "plant".
        "plant", "plants", "factory", "factories", "facility", "facilities",
        "build", "builds", "building", "built", "sign", "signs", "signed",
        "lease", "leases", "invest", "invests", "investment", "zone", "zones",
        "free", "freezone", "economic", "industrial", "city", "park",
    }
)  # fmt: skip

_TIER_RANK: Final[dict[SourceTier, int]] = {
    SourceTier.TIER_1: 0,
    SourceTier.TIER_2: 1,
    SourceTier.TIER_3: 2,
}


class ConsolidationInvariantError(Exception):
    """A run's mutation plans would let one development change the ledger twice."""


def consolidation_entity_key(
    *,
    competitors: CompetitorsConfig | None = None,
    carriers: CarriersConfig | None = None,
    sources: SourcesConfig | None = None,
    zones: EconomicZonesConfig | None = None,
    aliases: EntityAliasesConfig | None = None,
) -> EntityKey:
    """When two entity names are the same party, for within-run grouping.

    Every configured alias list folds together - competitors, economic zones
    and known entity aliases first, exactly as the shortlist's
    :func:`~daily_digest.verification.shortlist.competitor_entity_key` does,
    then carriers, then the authorities behind mandatory sources. Anything
    else is compared casefolded. The model's entity strings are never
    rewritten; this only decides equality.
    """

    def key(entity: str) -> str:
        if competitors is not None and (competitor := competitors.find(entity)) is not None:
            return competitor.name.casefold()
        if zones is not None and (zone := zones.find(entity)) is not None:
            return zone.name.casefold()
        if aliases is not None and (known := aliases.find(entity)) is not None:
            return known.name.casefold()
        if carriers is not None and (carrier := carriers.find(entity)) is not None:
            return carrier.name.casefold()
        if sources is not None and (source := sources.find(entity)) is not None:
            return source.name.casefold()
        return entity.strip().casefold()

    return key


def _distinctive(text: str) -> set[str]:
    return significant_words(text) - _GENERIC_WORDS


def _acronym(name: str) -> str | None:
    """Initials of a multi-word name: "Industrial City of Abu Dhabi" -> "icad".

    Sources and extraction name the same node both ways, and a name written
    out in one candidate must count as mentioned by the other's acronym."""
    words = [w for w in "".join(c if c.isalnum() else " " for c in name).split() if len(w) > 2]
    words = [w for w in words if w.casefold() not in {"and", "the", "for", "with"}]
    return "".join(w[0] for w in words).casefold() if len(words) >= 2 else None


def _headline_names(headline: str) -> set[str]:
    """Distinctive words of the headline's capitalised tokens - its names.

    Extraction writes headlines in sentence case, so capitals mark operators,
    assets, nodes and places. A title-cased headline makes every word a name,
    which only ever makes grouping stricter."""
    names: set[str] = set()
    for token in headline.split():
        if token[:1].isupper():
            names |= _distinctive(token)
    return names


@dataclass(frozen=True)
class _Profile:
    """What grouping compares, computed once per candidate."""

    candidate: CandidateEvent
    entities: dict[str, tuple[str, ...]]
    """Canonical entity key -> the raw names that produced it."""
    corridors: dict[str, tuple[str, ...]]
    countries: frozenset[str]
    words: frozenset[str]
    """Every word the candidate uses, plus acronyms of its multi-word names."""
    distinctive: frozenset[str]
    headline_names: frozenset[str]


def _keyed(values: Iterable[str], key: EntityKey) -> dict[str, tuple[str, ...]]:
    keyed: dict[str, tuple[str, ...]] = {}
    for value in values:
        keyed[key(value)] = (*keyed.get(key(value), ()), value)
    return keyed


def _profile(candidate: CandidateEvent, *, entity_key: EntityKey, corridors: EntityKey) -> _Profile:
    names = (*candidate.entities, *candidate.corridors, *candidate.countries)
    text = " ".join((candidate.headline, candidate.summary, *names))
    acronyms = {a for a in map(_acronym, names) if a is not None}
    return _Profile(
        candidate=candidate,
        entities=_keyed(candidate.entities, entity_key),
        corridors=_keyed(candidate.corridors, corridors),
        countries=frozenset(country.casefold() for country in candidate.countries),
        words=frozenset(significant_words(text) | acronyms),
        distinctive=frozenset(_distinctive(f"{candidate.headline} {candidate.summary}")),
        headline_names=frozenset(_headline_names(candidate.headline)),
    )


def _mentioned(name: str, other: _Profile) -> bool:
    """Whether ``other`` refers to ``name`` anywhere, by its words or acronym.

    Distinctive words decide where the name has any; a name built only from
    domain words ("AD Ports Group") is matched on those words instead, since
    as a whole it still names one party. A name with no significant word at
    all ("Port") distinguishes nothing and counts as mentioned."""
    words = _distinctive(name) or significant_words(name)
    acronym = _acronym(name)
    return words <= other.words or (acronym is not None and acronym in other.words)


def _extended_names(a: _Profile, b: _Profile, shared: Sequence[str]) -> bool:
    """Whether ``b`` names a different company that extends one of ``a``'s names.

    "Gulf Cables & Wires" is every word of "Gulf Cables" plus a distinctive
    one: a different company, not the same one written out. A generic suffix
    ("Company", "Group") is not distinctive, so "Etihad Rail Company" still
    reads as "Etihad Rail". Only names that are not a shared identity are
    compared; configured aliases have already folded (Milestone 5.5 closeout).
    """
    for key, names in a.entities.items():
        if key in shared:
            continue
        for other_key, other_names in b.entities.items():
            if other_key in shared or other_key == key:
                continue
            for name in names:
                words = significant_words(name)
                for other in other_names:
                    other_words = significant_words(other)
                    if words and words < other_words and _distinctive(other) - words:
                        return True
    return False


@dataclass(frozen=True)
class _Comparison:
    same: bool
    """Whether the pair passed every rule, event type included."""
    type_only: bool
    """Whether the event type was the only rule that kept them apart."""
    reasons: tuple[str, ...] = ()


def _compare_releases(left: CandidateEvent, right: CandidateEvent) -> _Comparison:
    """The release rules: same indicator, period, stage and issuer, and no
    conflicting dates. A release and a non-release are never one development."""
    apart = _Comparison(same=False, type_only=False)
    if left.release is None or right.release is None:
        return apart
    if (
        left.release.identity != right.release.identity
        or left.release.issuer_id != right.release.issuer_id
    ):
        return apart
    gap = date_gap(left.possible_event_date, right.possible_event_date)
    if gap is not None and gap > DATE_TOLERANCE_DAYS:
        return apart
    reasons = [
        f"same release: {left.release.identity.key}",
        f"same issuer: {left.release.issuer_id}",
    ]
    if gap is not None:
        reasons.append(f"event dates {gap} day(s) apart")
    if left.event_type != right.event_type:
        shared = _estimate_actual_shared_figures(left.release, right.release, left, right)
        if shared:
            return _Comparison(
                same=True,
                type_only=False,
                reasons=(
                    "ESTIMATE and ACTUAL coverage of one release with equal figures",
                    f"same figures: {', '.join(shared)}",
                    *reasons,
                ),
            )
        return _Comparison(same=False, type_only=True, reasons=tuple(reasons))
    return _Comparison(
        same=True, type_only=False, reasons=(f"same event type: {left.event_type}", *reasons)
    )


def _estimate_actual_shared_figures(
    left_release: IndicatorRelease,
    right_release: IndicatorRelease,
    left: CandidateEvent,
    right: CandidateEvent,
) -> list[str]:
    """The measures proving an ESTIMATE/ACTUAL split is one release, or none.

    Non-empty only when the stages are exactly ESTIMATE and ACTUAL, both reports
    carry a publication date within the tolerance, and every measure both state
    has the same value. Disjoint or contradicting figures prove nothing."""
    if {left_release.kind, right_release.kind} != {ReleaseKind.ESTIMATE, ReleaseKind.ACTUAL}:
        return []
    published = date_gap(left.publication_date, right.publication_date)
    if published is None or published > DATE_TOLERANCE_DAYS:
        return []
    mine = {f.measure: f.value for f in left_release.figures}
    theirs = {f.measure: f.value for f in right_release.figures}
    shared = sorted(mine.keys() & theirs.keys())
    if any(mine[m] != theirs[m] for m in shared):
        return []
    return shared


def _compare(a: _Profile, b: _Profile) -> _Comparison:
    """Apply the module's rules to one pair. See the module docstring."""
    left, right = a.candidate, b.candidate
    if left.release is not None or right.release is not None:
        return _compare_releases(left, right)
    apart = _Comparison(same=False, type_only=False)

    gap = date_gap(left.possible_event_date, right.possible_event_date)
    if gap is not None and gap > DATE_TOLERANCE_DAYS:
        return apart
    if a.countries and b.countries and not a.countries & b.countries:
        return apart

    shared_entities = sorted(a.entities.keys() & b.entities.keys())
    shared_corridors = sorted(a.corridors.keys() & b.corridors.keys())
    anchors = len(shared_entities) + len(shared_corridors)
    if not anchors:
        return apart

    anchor_words: set[str] = set()
    for shared, left_names, right_names in (
        (shared_entities, a.entities, b.entities),
        (shared_corridors, a.corridors, b.corridors),
    ):
        for key in shared:
            for name in (*left_names[key], *right_names[key]):
                anchor_words |= significant_words(name)

    def exclusive_entities(this: _Profile, other: _Profile) -> list[str]:
        return [
            name
            for key, names in this.entities.items()
            if key not in shared_entities
            for name in names
            if not _mentioned(name, other)
        ]

    if exclusive_entities(a, b) and exclusive_entities(b, a):
        return apart
    if _extended_names(a, b, shared_entities) or _extended_names(b, a, shared_entities):
        return apart
    if (a.headline_names - anchor_words - b.words) and (b.headline_names - anchor_words - a.words):
        return apart

    # A shared identity is counted once. The words of the canonical name it
    # resolves to ("RAKEZ" -> "Ras Al Khaimah Economic Zone") are that same
    # identity spelled out, never further evidence (Milestone 5.5); nor is the
    # zone-investment vocabulary every such story uses (Milestone 5.5
    # closeout). Both only ever remove words from the count, so they can only
    # keep pairs apart.
    neutral: set[str] = set(_INVESTMENT_WORDS)
    for key in (*shared_entities, *shared_corridors):
        neutral |= significant_words(key)
    common = sorted((a.distinctive & b.distinctive) - anchor_words - neutral)
    if anchors + len(common) < MIN_SHARED_EVIDENCE:
        return apart

    reasons = [f"shared entity: {key}" for key in shared_entities]
    reasons += [f"shared corridor: {key}" for key in shared_corridors]
    if common:
        reasons.append(f"shared words: {', '.join(common)}")
    if gap is not None:
        reasons.append(f"event dates {gap} day(s) apart")

    if (left.intelligence_domain, left.event_type) != (
        right.intelligence_domain,
        right.event_type,
    ):
        return _Comparison(same=False, type_only=True, reasons=tuple(reasons))
    return _Comparison(
        same=True, type_only=False, reasons=(f"same event type: {left.event_type}", *reasons)
    )


def _representative_rank(
    position: int, candidate: CandidateEvent
) -> tuple[int, int, int, int, int]:
    """Lower is better: the strongest source, then (a release only) the most
    stated figures, so a merged release keeps its fullest facts, then a known
    occurrence date, then the more fully identified candidate, then extraction
    order.

    Extraction order is search-plan order, so the tie-break is stable - but it
    comes last, so provider ranking never outranks a first-party source."""
    return (
        min(_TIER_RANK[source.tier] for source in candidate.sources),
        -(len(candidate.release.figures) if candidate.release is not None else 0),
        0 if candidate.possible_event_date is not None else 1,
        -len(candidate.entities),
        position,
    )


def _bundle_sources(
    representative: CandidateEvent,
    others: Sequence[tuple[int, CandidateEvent]],
    *,
    leads: frozenset[int] = frozenset(),
) -> tuple[Source, ...]:
    """The representative's sources, then the other members' by tier and order,
    without repeats and capped at :data:`MAX_GROUP_SOURCES`.

    ``leads`` are members whose sources go first: the representatives of
    groups merged by duplicate adjudication (ADR-0030), so every merged group
    keeps its attribution in the bundle. Empty for consolidation's own groups,
    whose bundles are therefore exactly as before."""
    ranked = sorted(
        (
            (0 if position in leads else 1, _TIER_RANK[s.tier], position, s)
            for position, c in others
            for s in c.sources
        ),
        key=lambda row: (row[0], row[1], row[2]),
    )
    bundled: dict[str, Source] = {s.dedupe_key: s for s in representative.sources}
    for _lead, _tier, _position, source in ranked:
        if len(bundled) >= MAX_GROUP_SOURCES:
            break
        bundled.setdefault(source.dedupe_key, source)
    return tuple(bundled.values())


def _group_id(candidate_id: str) -> str:
    return f"grp_{candidate_id.removeprefix('cnd_')}"


def consolidate(
    candidates: Sequence[CandidateEvent],
    *,
    provenance: Mapping[str, tuple[ResultOrigin, ...]] | None = None,
    entity_key: EntityKey | None = None,
    corridor_keys: CorridorsConfig | None = None,
) -> ConsolidationResult:
    """Group one run's candidates by underlying development.

    Args:
        candidates: in extraction order. Every one ends up in exactly one group.
        provenance: the (query, URL) pairs behind each candidate id, from
            :attr:`~daily_digest.models.extraction.ExtractionRunResult.provenance`.
        entity_key: when two entity names are one party - normally
            :func:`consolidation_entity_key`. Defaults to casefolding.
        corridor_keys: the full corridor registry, whose aliases fold together.

    Deterministic: the same candidates in the same order always produce the
    same groups, representatives and order. A comparison that fails keeps the
    pair apart and is reported in ``issues``; a candidate is never dropped.
    """
    key = entity_key or (lambda entity: entity.strip().casefold())
    corridor = corridor_key(corridor_keys)
    origins = provenance or {}

    issues: list[str] = []
    profiles: dict[int, _Profile] = {}
    apart = _Comparison(same=False, type_only=False)

    def compare(i: int, j: int) -> _Comparison:
        try:
            for index in (i, j):
                if index not in profiles:
                    profiles[index] = _profile(
                        candidates[index], entity_key=key, corridors=corridor
                    )
            return _compare(profiles[i], profiles[j])
        except Exception as exc:  # fail towards verifying separately, never dropping
            issues.append(
                f"{candidates[i].candidate_id} vs {candidates[j].candidate_id}: "
                f"not comparable ({type(exc).__name__}: {exc}); kept separate"
            )
            return apart

    groups: list[list[int]] = []
    reasons: dict[int, tuple[str, ...]] = {}
    disagreements: list[EventTypeDisagreement] = []
    for index in range(len(candidates)):
        placed = False
        for members in groups:
            comparisons = [compare(member, index) for member in members]
            if all(c.same for c in comparisons):
                members.append(index)
                reasons[index] = tuple(dict.fromkeys(r for c in comparisons for r in c.reasons))
                placed = True
                break
            disagreements.extend(
                EventTypeDisagreement(
                    candidate_ids=(candidates[member].candidate_id, candidates[index].candidate_id),
                    event_types=(candidates[member].event_type, candidates[index].event_type),
                )
                for member, c in zip(members, comparisons, strict=True)
                if c.type_only
            )
        if not placed:
            groups.append([index])

    for issue in issues:
        logger.warning("consolidation issue", extra={"issue": issue})

    return ConsolidationResult(
        groups=tuple(
            _build_group(members, candidates, origins=origins, reasons=reasons)
            for members in groups
        ),
        event_type_disagreements=tuple(disagreements),
        issues=tuple(issues),
    )


def _build_group(
    members: list[int],
    candidates: Sequence[CandidateEvent],
    *,
    origins: Mapping[str, tuple[ResultOrigin, ...]],
    reasons: Mapping[int, tuple[str, ...]],
    leads: frozenset[int] = frozenset(),
) -> CandidateGroup:
    lead = min(members, key=lambda i: _representative_rank(i, candidates[i]))
    ordered = [lead, *(i for i in members if i != lead)]
    chosen = candidates[lead]
    others = [(i, candidates[i]) for i in ordered[1:]]
    # A group of one keeps its candidate object exactly as extracted, so a
    # development reported once is verified exactly as it was before.
    representative = (
        chosen.model_copy(update={"sources": _bundle_sources(chosen, others, leads=leads)})
        if others
        else chosen
    )

    def member(i: int) -> GroupMember:
        candidate = candidates[i]
        found_at = origins.get(candidate.candidate_id) or tuple(
            ResultOrigin(query_id="unknown", url=str(s.url)) for s in candidate.sources
        )
        return GroupMember(
            candidate_id=candidate.candidate_id,
            headline=candidate.headline,
            event_type=candidate.event_type,
            origins=found_at,
            grouped_because=reasons.get(i, ()),
        )

    return CandidateGroup(
        group_id=_group_id(chosen.candidate_id),
        representative=representative,
        members=tuple(member(i) for i in ordered),
    )


def check_group_plans(
    groups: Sequence[CandidateGroup], plans: Sequence[LedgerMutationPlan]
) -> None:
    """Refuse a run whose plans could record one development twice.

    Every plan must belong to a group's representative, no candidate may have
    two plans, and a group may produce at most one CREATE or UPDATE. Two
    *different* groups may still update the same tracked story - two real
    milestones of one development in one day are legitimate.

    Raises:
        ConsolidationInvariantError: naming the plans that break the rule.
    """
    representatives = {g.representative.candidate_id: g.group_id for g in groups}
    members = {m: g.group_id for g in groups for m in g.member_candidate_ids}
    problems: list[str] = []
    seen: set[str] = set()
    changing: dict[str, int] = {}
    for plan in plans:
        if plan.candidate_id in seen:
            problems.append(f"{plan.candidate_id} has more than one plan")
        seen.add(plan.candidate_id)
        if plan.candidate_id not in representatives:
            where = members.get(plan.candidate_id)
            problems.append(
                f"{plan.candidate_id} is not a group representative"
                + (f" (member of {where})" if where else "")
            )
            continue
        if plan.action is not MutationAction.NONE:
            group_id = representatives[plan.candidate_id]
            changing[group_id] = changing.get(group_id, 0) + 1
    problems += [
        f"{group_id} has {count} ledger-changing plans"
        for group_id, count in changing.items()
        if count > 1
    ]
    if problems:
        raise ConsolidationInvariantError("; ".join(problems))
