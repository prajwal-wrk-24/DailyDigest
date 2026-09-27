"""Stand-ins for what crosses the network, and nothing else.

The end-to-end harness runs the real pipeline. Only the providers are
replaced, and only behind their own interfaces, so everything on this side of
a provider - schema binding, validation, repair, assembly - is the production
code path:

* :class:`ReplayModelProvider` is a :class:`~daily_digest.providers.model.ModelProvider`
  whose answers come from the frozen scenario (or, for the digest writers,
  from a deterministic draft built from the packet it was sent). Every answer
  is validated against the caller's response model exactly as the OpenAI
  adapter validates a real one.
* :class:`FrozenSearchProvider` is a :class:`~daily_digest.providers.base.SearchProvider`
  serving each development's frozen verification evidence.

Both record every call and can be told to fail a call with a provider error,
which is how failure behaviour is tested without a live outage.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any, Final

from pydantic import BaseModel, HttpUrl

from daily_digest.config.schema import DailyDigestLimits, WeeklyDigestLimits
from daily_digest.models.digest import DailyDigestInput, DigestSection
from daily_digest.models.search import SearchResult
from daily_digest.models.weekly import WeeklyDigestInput, WeeklySection
from daily_digest.providers.base import SearchProvider, SearchRequest, SearchResponse
from daily_digest.providers.errors import ProviderError
from daily_digest.providers.model import ModelProvider, ModelRequest, ModelResponse
from daily_digest.reporting.schema import (
    DailyDigestDraft,
    DraftBodyItem,
    DraftOmission,
    DraftSummaryBullet,
)
from daily_digest.reporting.validation import reads_as_developing
from daily_digest.reporting.weekly_schema import (
    WeeklyDigestDraft,
    WeeklyDraftBullet,
    WeeklyDraftItem,
    WeeklyDraftOmission,
)
from daily_digest.reporting.weekly_validation import summary_minimum

REPLAY_PROVIDER: Final = "replay"
_URL_LINE: Final = re.compile(r"^URL: (\S+)$", re.MULTILINE)
_VERIFY_QUERY: Final = re.compile(r"^verify:(cnd_[0-9a-f-]+):(\d+)$")

Answer = Callable[[ModelRequest, str], BaseModel | Mapping[str, Any]]
"""Given the request and its call id, the structured answer to return."""

OMITTED_FOR_SPACE: Final = "Left out for space: lower priority than today's other items."
LOWER_PRIORITY: Final = "Lower priority than the selected stories."
DEFAULT_WHY: Final = "It bears on trade and logistics conditions in DP World GCC's markets."


class ReplayModelProvider(ModelProvider):
    """A model provider that answers from frozen or derived structured output."""

    name = REPLAY_PROVIDER

    def __init__(self, answer: Answer | None = None, *, model: str = REPLAY_PROVIDER) -> None:
        self.answer = answer
        self.model = model
        self.calls: list[str] = []
        self.failures: dict[str, ProviderError] = {}
        """Call ids that raise instead of answering."""

    def generate[T: BaseModel](
        self,
        request: ModelRequest,
        *,
        response_model: type[T],
        call_id: str,
        json_schema: dict[str, Any] | None = None,
    ) -> ModelResponse[T]:
        self.calls.append(call_id)
        failure = self.failures.get(call_id)
        if failure is not None:
            raise failure
        if self.answer is None:
            raise ProviderError(f"no replayed answer is configured for {call_id}")
        answer = self.answer(request, call_id)
        payload = answer.model_dump(mode="json") if isinstance(answer, BaseModel) else answer
        return ModelResponse[T](
            provider=REPLAY_PROVIDER,
            model=self.model,
            parsed=response_model.model_validate(payload),
            elapsed_seconds=0.0,
        )


def result_url(request: ModelRequest) -> str:
    """The URL of the search result an extraction request is about."""
    match = _URL_LINE.search(request.input)
    if match is None:
        raise ProviderError("the extraction request names no result URL")
    return match.group(1)


class FrozenSearchProvider(SearchProvider):
    """Serves frozen verification evidence, keyed by candidate id.

    The evidence gatherer names each query ``verify:<candidate_id>:<n>``. The
    development's evidence is returned for its first query only, so the packet
    holds each frozen result once; later queries return nothing.
    """

    name = "frozen"

    def __init__(self, *, retrieved_at: datetime) -> None:
        self.retrieved_at = retrieved_at
        self.evidence: dict[str, Sequence[Mapping[str, Any]]] = {}
        self.queries: list[tuple[str, str]] = []
        self.failures: dict[str, ProviderError] = {}
        """Candidate ids whose evidence searches all fail."""

    def search(self, request: SearchRequest, *, query_id: str) -> SearchResponse:
        self.queries.append((query_id, request.query))
        match = _VERIFY_QUERY.match(query_id)
        candidate_id = match.group(1) if match else ""
        failure = self.failures.get(candidate_id)
        if failure is not None:
            raise failure
        first = match is not None and match.group(2) == "0"
        items = self.evidence.get(candidate_id, ()) if first else ()
        return SearchResponse(
            provider=self.name,
            query_id=query_id,
            results=tuple(
                SearchResult(
                    title=item["title"],
                    url=HttpUrl(item["url"]),
                    publisher=item["publisher"],
                    snippet=item.get("snippet", ""),
                    publication_date=item.get("publication_date"),
                    retrieved_at=self.retrieved_at,
                    provider=self.name,
                    query_id=query_id,
                )
                for item in items
            ),
            elapsed_seconds=0.0,
        )


def _developing(text: str) -> str:
    """A replayed developing signal must read as one; the scenario's own
    wording normally does, and "Reported:" marks it where it does not."""
    return text if reads_as_developing(text) else f"Reported: {text}"


def daily_draft(
    packet: DailyDigestInput, *, limits: DailyDigestLimits, omit: frozenset[str] = frozenset()
) -> DailyDigestDraft:
    """A valid Daily Digest draft, deterministic in the packet.

    Selects entries in packet order within the caps, words each only from its
    own facts (headline, summary, relevance), and leaves out any entry holding
    a development in ``omit`` with the reason a full body gives. It stands in
    for the writer's editorial choice, which M8 does not score."""
    items: list[DraftBodyItem] = []
    omitted: list[DraftOmission] = []
    watch = 0
    for entry in packet.entries:
        watchlist = entry.section is DigestSection.WATCHLIST
        if set(entry.development_ids) & omit:
            omitted.append(DraftOmission(entry_ref=entry.ref, reason=OMITTED_FOR_SPACE))
            continue
        if len(items) == limits.max_body_items or (
            watchlist and watch == limits.max_watchlist_items
        ):
            omitted.append(DraftOmission(entry_ref=entry.ref, reason=LOWER_PRIORITY))
            continue
        watch += int(watchlist)
        last = entry.developments[-1]
        relevance = last.dpworld_relevance
        items.append(
            DraftBodyItem(
                entry_ref=entry.ref,
                headline=_developing(last.headline) if watchlist else last.headline,
                development=_developing(last.summary) if watchlist else last.summary,
                why_it_matters=relevance.rationale if relevance is not None else DEFAULT_WHY,
                source_refs=(entry.sources[0].ref,),
                selection_rationale="Material and eligible today.",
            )
        )
    bullets = tuple(
        DraftSummaryBullet(text=item.headline, entry_refs=(item.entry_ref,))
        for item in items[: min(3, limits.max_summary_bullets)]
    )
    return DailyDigestDraft(
        body_items=tuple(items), executive_summary=bullets, omitted_entries=tuple(omitted)
    )


def weekly_draft(packet: WeeklyDigestInput, *, limits: WeeklyDigestLimits) -> WeeklyDigestDraft:
    """A valid Weekly Digest draft, deterministic in the packet: Watch Ahead
    bundles first up to their cap (so developing signals are always written
    and validated), then the rest in packet order within the body cap, each
    worded from its own latest reportable development."""
    watch_ahead = [b for b in packet.bundles if b.section is WeeklySection.WATCH_AHEAD]
    chosen = watch_ahead[: min(limits.max_watch_ahead_items, limits.max_body_items)]
    for bundle in packet.bundles:
        if len(chosen) >= limits.max_body_items:
            break
        if bundle.section is not WeeklySection.WATCH_AHEAD:
            chosen.append(bundle)
    items: list[WeeklyDraftItem] = []
    for bundle in chosen:
        developing = bundle.section is WeeklySection.WATCH_AHEAD
        last = bundle.developments[-1]
        relevance = last.dpworld_relevance
        items.append(
            WeeklyDraftItem(
                entry_ref=bundle.ref,
                headline=_developing(last.headline) if developing else last.headline,
                what_changed=_developing(last.summary) if developing else last.summary,
                why_it_matters=relevance.rationale if relevance is not None else DEFAULT_WHY,
                source_refs=(bundle.sources[0].ref,),
                selection_rationale="Material this week.",
            )
        )
    selected = {b.ref for b in chosen}
    bullets = tuple(
        WeeklyDraftBullet(text=item.headline, entry_refs=(item.entry_ref,))
        for item in items[: summary_minimum(len(items), limits)]
    )
    return WeeklyDigestDraft(
        body_items=tuple(items),
        executive_summary=bullets,
        omitted_entries=tuple(
            WeeklyDraftOmission(entry_ref=b.ref, reason=LOWER_PRIORITY)
            for b in packet.bundles
            if b.ref not in selected
        ),
    )
