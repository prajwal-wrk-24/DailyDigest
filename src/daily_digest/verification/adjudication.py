"""Ask a cheap model about the ambiguous tail deterministic consolidation leaves.

Consolidation (``verification.consolidation``) merges only when its rules are
sure, so one development reported by two outlets in different words can reach
verification as two groups. Before Milestone 9A's decision (ADR-0030), each
became a CREATE, the preflight refused the batch, and the whole day blocked.

This stage sits between consolidation and verification:

    consolidate (deterministic, unchanged)
      -> find_ambiguous_pairs (deterministic: the preflight's broader rule)
      -> one cheap model call per ambiguous pair, unless cached
      -> SAME_DEVELOPMENT clusters merged (complete linkage)
      -> evidence -> Sol -> plans -> preflight backstop -> apply

**Zero calls for what code can settle.** A pair consolidation merged is one
group already; a pair the preflight's plausibility rule rejects (disjoint
countries, conflicting dates, no shared identity, unrelated entities on both
sides, too little shared evidence) is a different development. Only a pair of
groups that *might* be one development is asked about. Indicator releases are
never asked: their identity is exact configuration (ADR-0024).

**The model answers one narrow question** - same development, different
development, or cannot tell - about the two groups' extracted material, and
never decides NEW/UPDATE, materiality or anything about the ledger.

**Conservative by construction.** Only SAME_DEVELOPMENT merges, and only when
every pair across the two clusters was judged SAME, so nothing chains. A
failure, a refusal or an empty reason is UNCERTAIN. DIFFERENT and UNCERTAIN
keep the groups apart; the run continues, and UNCERTAIN is reported. A false
duplicate costs a second story; a false merge would hide a development.

**Cached by fingerprint.** A decision is keyed by both sides' canonical page
URLs and reused only for the same model and prompt, so the exact same pair is
never asked twice. Errors are never cached.

Nothing here reads or writes the Story Ledger.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, Protocol

from pydantic import ValidationError

from daily_digest.config.schema import CorridorsConfig, StageModelConfig
from daily_digest.extraction.cost import estimate_cost_usd
from daily_digest.logging_setup import get_logger
from daily_digest.models.common import DomainModel
from daily_digest.models.events import CandidateEvent
from daily_digest.models.identifiers import new_research_run_id
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.search import ResultOrigin, canonical_url
from daily_digest.models.verification import (
    AdjudicationResult,
    AdjudicationVerdict,
    CandidateGroup,
    ConsolidationResult,
    DuplicateAdjudication,
)
from daily_digest.providers.errors import ProviderError
from daily_digest.providers.model import ModelProvider, ModelRequest
from daily_digest.verification.consolidation import _build_group, _profile
from daily_digest.verification.preflight import possible_duplicate_reasons
from daily_digest.verification.shortlist import EntityKey, corridor_key

logger = get_logger(__name__)

ADJUDICATION_STAGE: Final = "duplicate_adjudication"
PROMPT_FILENAME: Final = "duplicate_adjudication.md"
CACHE_DIRNAME: Final = "duplicate_adjudications"
ADJUDICATION_FILENAME: Final = "duplicate_adjudication.jsonl"

MAX_REPORTS_PER_SIDE: Final = 6
"""Reports shown per group: enough to see how outlets describe it, bounded so
a development covered twenty times does not flood a cheap call."""

MAX_SNIPPET_CHARS: Final = 600


class DuplicateAdjudicationOutcome(DomainModel):
    """What the model may answer. Every field required and unconstrained, so
    the generated schema satisfies Structured Outputs' strict mode (the same
    reasoning as ``verification.schema``)."""

    verdict: AdjudicationVerdict
    reason: str


class AdjudicationCache(Protocol):
    """Where earlier decisions are kept.

    A decision is reused only for the same pair of pages **and** the same model and
    prompt, so ``get`` asks for all three; a cache holding a decision made under
    another model or prompt answers ``None``. The file caches keep one decision per
    fingerprint; the PostgreSQL cache keeps one per (fingerprint, model, prompt).
    """

    def get(
        self, fingerprint: str, model: str, prompt_sha256: str
    ) -> DuplicateAdjudication | None: ...

    def put(self, adjudication: DuplicateAdjudication) -> None: ...


def _matching(
    record: DuplicateAdjudication | None, model: str, prompt_sha256: str
) -> DuplicateAdjudication | None:
    """The record, only if it was decided under this model and prompt."""
    if record is not None and record.model == model and record.prompt_sha256 == prompt_sha256:
        return record
    return None


class MemoryAdjudicationCache:
    """A cache that lives for one process: nothing persists."""

    def __init__(self) -> None:
        self._records: dict[str, DuplicateAdjudication] = {}

    def get(self, fingerprint: str, model: str, prompt_sha256: str) -> DuplicateAdjudication | None:
        return _matching(self._records.get(fingerprint), model, prompt_sha256)

    def put(self, adjudication: DuplicateAdjudication) -> None:
        self._records[adjudication.fingerprint] = adjudication


class DirectoryAdjudicationCache:
    """One JSON file per fingerprint - in shadow operation, on the shadow
    state branch, committed with the run's outcome."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, fingerprint: str) -> Path:
        return self.root / f"{fingerprint}.json"

    def get(self, fingerprint: str, model: str, prompt_sha256: str) -> DuplicateAdjudication | None:
        path = self._path(fingerprint)
        if not path.exists():
            return None
        try:
            record = DuplicateAdjudication.model_validate_json(path.read_text(encoding="utf-8"))
        except (ValidationError, ValueError):
            logger.warning(
                "unreadable adjudication cache record ignored", extra={"path": str(path)}
            )
            return None
        if record.fingerprint != fingerprint:
            return None
        return _matching(record, model, prompt_sha256)

    def put(self, adjudication: DuplicateAdjudication) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = json.loads(adjudication.model_dump_json())
        self._path(adjudication.fingerprint).write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )


def side_urls(group: CandidateGroup) -> tuple[str, ...]:
    """Every page a group's members were found at, canonicalised and sorted."""
    return tuple(sorted({canonical_url(url) for url in group.urls}))


def pair_fingerprint(left: CandidateGroup, right: CandidateGroup) -> str:
    """A stable identity for one pair of groups: both sides' canonical page
    URLs, order-insensitive within and between sides, built exactly as
    :func:`~daily_digest.verification.preflight.collision_fingerprint` is.
    Candidate, group and run ids change every run and are never used."""
    sides = sorted("\n".join(side_urls(group)) for group in (left, right))
    digest = hashlib.sha256("\x1f".join(sides).encode("utf-8")).hexdigest()
    return f"dfp_{digest[:32]}"


def find_ambiguous_pairs(
    groups: Sequence[CandidateGroup],
    *,
    entity_key: EntityKey | None = None,
    corridor_keys: CorridorsConfig | None = None,
) -> tuple[tuple[int, int, tuple[str, ...]], ...]:
    """Pairs of groups that may be one development: ``(i, j, signals)``.

    The preflight's plausibility rule, applied before verification to each
    pair of group representatives with the extractor's dates. Release pairs
    are settled by their exact identity and never returned. Deterministic:
    pairs come in group order.
    """
    key = entity_key or (lambda entity: entity.strip().casefold())
    corridor = corridor_key(corridor_keys)
    profiles = [
        _profile(group.representative, entity_key=key, corridors=corridor) for group in groups
    ]
    pairs: list[tuple[int, int, tuple[str, ...]]] = []
    for i, left in enumerate(groups):
        for j in range(i + 1, len(groups)):
            right = groups[j]
            if left.representative.release is not None or right.representative.release is not None:
                continue
            signals = possible_duplicate_reasons(
                profiles[i],
                profiles[j],
                left_date=left.representative.possible_event_date,
                right_date=right.representative.possible_event_date,
            )
            if signals is not None:
                pairs.append((i, j, signals))
    return tuple(pairs)


def _report(candidate: CandidateEvent, snippets: Mapping[str, str]) -> list[str]:
    lines = [
        f"  Headline: {candidate.headline}",
        f"  Summary: {candidate.summary}",
        f"  Event type: {candidate.event_type}",
        f"  Entities: {', '.join(candidate.entities) or '-'}",
        f"  Countries: {', '.join(candidate.countries) or '-'}",
    ]
    if candidate.corridors:
        lines.append(f"  Corridors: {', '.join(candidate.corridors)}")
    date = candidate.possible_event_date
    lines.append(f"  Event date (as extracted): {date.isoformat() if date else 'unknown'}")
    source = candidate.sources[0]
    published = source.publication_date.isoformat() if source.publication_date else "unknown"
    lines.append(f"  Source: {source.publisher} - {source.title} (published {published})")
    lines.append(f"  URL: {source.url}")
    snippet = snippets.get(canonical_url(str(source.url)), "").strip()
    if snippet:
        lines.append(f"  Search snippet: {snippet[:MAX_SNIPPET_CHARS]}")
    return lines


def build_input(
    left: Sequence[CandidateEvent],
    right: Sequence[CandidateEvent],
    *,
    snippets: Mapping[str, str] | None = None,
) -> str:
    """The two groups' extracted material, report by report."""
    text = snippets or {}
    lines: list[str] = []
    for label, members in (("A", left), ("B", right)):
        shown = members[:MAX_REPORTS_PER_SIDE]
        lines.append(f"GROUP {label} ({len(members)} report(s), {len(shown)} shown)")
        for number, candidate in enumerate(shown, start=1):
            lines.append(f"Report {label}{number}")
            lines += _report(candidate, text)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


class DuplicateAdjudicator:
    """Adjudicates one run's ambiguous group pairs with a configured model."""

    def __init__(
        self,
        provider: ModelProvider,
        *,
        prompts_dir: Path | str,
        model: StageModelConfig,
        cache: AdjudicationCache | None = None,
        stage: str = ADJUDICATION_STAGE,
    ) -> None:
        self._provider = provider
        self._instructions = (Path(prompts_dir) / PROMPT_FILENAME).read_text(encoding="utf-8")
        self._prompt_sha = hashlib.sha256(self._instructions.encode("utf-8")).hexdigest()
        self._model = model
        self._cache: AdjudicationCache = cache or MemoryAdjudicationCache()
        self._stage = stage

    def adjudicate(
        self,
        consolidation: ConsolidationResult,
        candidates: Sequence[CandidateEvent],
        *,
        entity_key: EntityKey | None = None,
        corridor_keys: CorridorsConfig | None = None,
        snippets: Mapping[str, str] | None = None,
    ) -> AdjudicationResult:
        """Adjudicate every ambiguous pair and merge SAME clusters.

        Args:
            consolidation: deterministic consolidation's result.
            candidates: the candidates it grouped, in extraction order.
            snippets: search snippets by canonical URL, shown to the model.
        """
        groups = consolidation.groups
        by_id = {c.candidate_id: c for c in candidates}
        pairs = find_ambiguous_pairs(groups, entity_key=entity_key, corridor_keys=corridor_keys)

        decisions: list[DuplicateAdjudication] = []
        verdicts: dict[frozenset[int], DuplicateAdjudication] = {}
        calls = input_tokens = output_tokens = cached_tokens = retries = 0
        seconds = 0.0
        for i, j, signals in pairs:
            left, right = groups[i], groups[j]
            fingerprint = pair_fingerprint(left, right)
            base = {
                "fingerprint": fingerprint,
                "group_ids": (left.group_id, right.group_id),
                "headlines": (left.representative.headline, right.representative.headline),
                "urls": (side_urls(left), side_urls(right)),
                "signals": signals,
                "model": self._model.model,
                "prompt_sha256": self._prompt_sha,
            }
            cached = self._cache.get(fingerprint, self._model.model, self._prompt_sha)
            if cached is not None and cached.error is None:
                decision = DuplicateAdjudication.model_validate(
                    {**base, "verdict": cached.verdict, "reason": cached.reason, "cached": True}
                )
            else:
                request = ModelRequest(
                    instructions=self._instructions,
                    input=build_input(
                        [by_id[m] for m in left.member_candidate_ids if m in by_id],
                        [by_id[m] for m in right.member_candidate_ids if m in by_id],
                        snippets=snippets,
                    ),
                )
                try:
                    calls += 1
                    response = self._provider.generate(
                        request,
                        response_model=DuplicateAdjudicationOutcome,
                        call_id=fingerprint,
                    )
                except ProviderError as exc:
                    decision = DuplicateAdjudication.model_validate(
                        {
                            **base,
                            "verdict": AdjudicationVerdict.UNCERTAIN,
                            "reason": "no valid answer; kept separate",
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
                else:
                    input_tokens += response.input_tokens
                    output_tokens += response.output_tokens
                    cached_tokens += response.cached_tokens
                    retries += response.retry_count
                    seconds += response.elapsed_seconds
                    reason = response.parsed.reason.strip()
                    tokens = {
                        "input_tokens": response.input_tokens,
                        "output_tokens": response.output_tokens,
                    }
                    if reason:
                        decision = DuplicateAdjudication.model_validate(
                            {**base, **tokens, "verdict": response.parsed.verdict, "reason": reason}
                        )
                        self._cache.put(decision)
                    else:
                        decision = DuplicateAdjudication.model_validate(
                            {
                                **base,
                                **tokens,
                                "verdict": AdjudicationVerdict.UNCERTAIN,
                                "reason": "no valid answer; kept separate",
                                "error": "the answer gave no reason",
                            }
                        )
            decisions.append(decision)
            verdicts[frozenset((i, j))] = decision

        merged_groups, merged, not_merged = _merge(groups, candidates, verdicts)
        logger.info(
            "duplicate adjudication",
            extra={"ambiguous_pairs": len(pairs), "calls": calls, "merged": len(merged)},
        )
        return AdjudicationResult(
            consolidation=consolidation.model_copy(update={"groups": merged_groups}),
            adjudications=tuple(decisions),
            merged=merged,
            not_merged=not_merged,
            usage=ProviderUsage(
                run_id=new_research_run_id(),
                provider=self._provider.name,
                model=self._model.model,
                stage=self._stage,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                model_calls=calls,
                retry_count=retries,
                duration_seconds=seconds,
                estimated_cost_usd=estimate_cost_usd(
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    input_price_per_million_tokens=self._model.input_price_per_million_tokens,
                    output_price_per_million_tokens=self._model.output_price_per_million_tokens,
                ),
            ),
        )


def _same(decision: DuplicateAdjudication | None) -> bool:
    return decision is not None and decision.verdict is AdjudicationVerdict.SAME_DEVELOPMENT


def _merge(
    groups: Sequence[CandidateGroup],
    candidates: Sequence[CandidateEvent],
    verdicts: Mapping[frozenset[int], DuplicateAdjudication],
) -> tuple[tuple[CandidateGroup, ...], tuple[tuple[str, ...], ...], tuple[str, ...]]:
    """Merge SAME clusters by complete linkage; every other group unchanged."""
    cluster_of = {i: [i] for i in range(len(groups))}
    not_merged: list[str] = []
    for pair in sorted(verdicts, key=sorted):
        if not _same(verdicts[pair]):
            continue
        i, j = sorted(pair)
        left, right = cluster_of[i], cluster_of[j]
        if left is right:
            continue
        blocking = [
            (x, y) for x in left for y in right if not _same(verdicts.get(frozenset((x, y))))
        ]
        if blocking:
            x, y = blocking[0]
            found = verdicts.get(frozenset((x, y)))
            why = found.verdict if found is not None else "not a possible duplicate"
            not_merged.append(
                f"{groups[i].group_id} and {groups[j].group_id} judged SAME_DEVELOPMENT but "
                f"kept apart: {groups[x].group_id} vs {groups[y].group_id} is {why}"
            )
            continue
        left.extend(right)
        for member in right:
            cluster_of[member] = left

    position = {c.candidate_id: n for n, c in enumerate(candidates)}
    out: list[CandidateGroup] = []
    merged: list[tuple[str, ...]] = []
    seen: set[int] = set()
    for i in range(len(groups)):
        cluster = sorted(cluster_of[i])
        if i in seen:
            continue
        seen.update(cluster)
        if len(cluster) == 1:
            out.append(groups[i])
            continue
        merged.append(tuple(groups[g].group_id for g in cluster))
        out.append(_merged_group([groups[g] for g in cluster], candidates, position, verdicts))
    return tuple(out), tuple(merged), tuple(not_merged)


def _merged_group(
    cluster: Sequence[CandidateGroup],
    candidates: Sequence[CandidateEvent],
    position: Mapping[str, int],
    verdicts: Mapping[frozenset[int], DuplicateAdjudication],
) -> CandidateGroup:
    """One group from several, through consolidation's own group builder: the
    same representative ranking, and a source bundle led by each merged
    group's representative so every group keeps its attribution."""
    ids = {g.group_id for g in cluster}
    notes = tuple(
        f"adjudicated {d.verdict} ({d.fingerprint}): {d.reason}"
        for d in verdicts.values()
        if set(d.group_ids) <= ids and _same(d)
    )
    members: list[int] = []
    origins: dict[str, tuple[ResultOrigin, ...]] = {}
    reasons: dict[int, tuple[str, ...]] = {}
    leads: set[int] = set()
    for group in cluster:
        leads.add(position[group.representative.candidate_id])
        for member in group.members:
            index = position[member.candidate_id]
            members.append(index)
            origins[member.candidate_id] = member.origins
            reasons[index] = (*member.grouped_because, *notes)
    return _build_group(
        sorted(members), candidates, origins=origins, reasons=reasons, leads=frozenset(leads)
    )
