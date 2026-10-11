"""A scripted world for shadow orchestration tests (Milestone 9A).

Only what crosses the network is scripted, as in the M8 harness: search pages
per domain, the extraction model's answer per page, the verifier's answer per
headline, and deterministic writer drafts built from the real packet. Every
stage between them is production code. Nothing here reaches the network.
"""

import re
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import BaseModel, HttpUrl

from daily_digest.collection.queries import build_domain_queries
from daily_digest.e2e.replay import daily_draft, weekly_draft
from daily_digest.e2e.scenario import FrozenExtraction, FrozenVerdict, not_a_candidate
from daily_digest.models.digest import DailyDigestInput
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.search import SearchResult
from daily_digest.models.weekly import WeeklyDigestInput
from daily_digest.providers.base import SearchProvider, SearchRequest, SearchResponse
from daily_digest.providers.errors import ProviderError
from daily_digest.providers.model import ModelProvider, ModelRequest, ModelResponse
from daily_digest.reporting.schema import DailyDigestDraft
from daily_digest.reporting.weekly_schema import WeeklyDigestDraft
from daily_digest.shadow import orchestrator
from daily_digest.shadow.gitstate import GitStateStore, LocalStateStore, write_layout
from daily_digest.shadow.orchestrator import Providers, ShadowContext
from daily_digest.shadow.pipeline import Registries
from daily_digest.shadow.runtime import RuntimeStore
from daily_digest.verification.adjudication import DuplicateAdjudicationOutcome
from daily_digest.verification.schema import VerificationOutcome

DUBAI = ZoneInfo("Asia/Dubai")
_URL_LINE = re.compile(r"^URL: (\S+)$", re.MULTILINE)
_STORY = re.compile(r"- id: (evt_[0-9a-f-]+)\n  title: (.+)")


class Clock:
    """The one clock a run reads, ticking a second per read so every
    timestamp is distinct and ordered."""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now

    def at(self, moment: datetime) -> None:
        self.now = moment


def dubai(day: date, hour: int = 5) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=DUBAI)


@dataclass
class Page:
    """One search result, and what the scripted models say about it."""

    url: str
    title: str
    extraction: FrozenExtraction | None = None
    verdict: FrozenVerdict | None = None
    snippet: str = ""


@dataclass
class World:
    """Pages per domain, served on each domain's first configured query."""

    registries: Registries
    pages: dict[MonitoringDomain, list[Page]] = field(default_factory=dict)
    search_failures: dict[str, ProviderError] = field(default_factory=dict)
    model_failures: dict[str, ProviderError] = field(default_factory=dict)
    """Stage name -> the error every call of that stage raises."""

    writer_calls: int = 0
    verifier_calls: int = 0
    extraction_calls: int = 0
    adjudicator_calls: int = 0
    adjudications: dict[frozenset[str], Mapping[str, Any]] = field(default_factory=dict)
    """Headline pair -> the adjudicator's scripted answer. A pair asked about
    without one is answered DIFFERENT_DEVELOPMENT."""
    daily_packet: DailyDigestInput | None = None
    weekly_packet: WeeklyDigestInput | None = None
    matches: dict[str, str] = field(default_factory=dict)

    def _plan(self, domain: MonitoringDomain) -> list[str]:
        reg = self.registries
        return [
            q.query_id
            for q in build_domain_queries(
                domain,
                domains=reg.domains,
                sources=reg.sources,
                carriers=reg.carriers,
                corridors=reg.corridors,
                competitors=reg.competitors,
                zones=reg.zones,
                indicators=reg.domains.get(domain).indicators_for(reg.indicators),
                max_queries=reg.app.collection.max_queries_per_run,
            )
        ]

    def first_query(self, domain: MonitoringDomain) -> str:
        """The domain's first query that no other domain also issues (mandatory
        source sweeps are shared), so its pages reach only its own run."""
        others = {q for d in MonitoringDomain if d is not domain for q in self._plan(d)}
        return next(q for q in self._plan(domain) if q not in others)

    def providers(self) -> Providers:
        return Providers(
            search=ScriptedSearch(self),
            extraction=ScriptedModel(self, "extraction"),
            adjudication=ScriptedModel(self, "duplicate_adjudication"),
            verification=ScriptedModel(self, "verification"),
            daily_writer=ScriptedModel(self, "daily_writer"),
            weekly_writer=ScriptedModel(self, "weekly_writer"),
        )

    def page(self, url: str) -> Page | None:
        return next((p for ps in self.pages.values() for p in ps if p.url == url), None)


class ScriptedSearch(SearchProvider):
    name = "scripted"

    def __init__(self, world: World) -> None:
        self.world = world
        self._first = {world.first_query(d): d for d in world.pages}

    def search(self, request: SearchRequest, *, query_id: str) -> SearchResponse:
        failure = self.world.search_failures.get(query_id) or self.world.search_failures.get("*")
        if failure is not None:
            raise failure
        domain = self._first.get(query_id)
        pages = self.world.pages.get(domain, []) if domain else []
        return SearchResponse(
            provider=self.name,
            query_id=query_id,
            results=tuple(
                SearchResult(
                    title=p.title,
                    url=HttpUrl(p.url),
                    publisher="Example Wire",
                    snippet=p.snippet or p.title,
                    retrieved_at=datetime.now(UTC),
                    provider=self.name,
                    query_id=query_id,
                )
                for p in pages
            ),
            elapsed_seconds=0.0,
        )


class ScriptedModel(ModelProvider):
    name = "scripted"

    def __init__(self, world: World, stage: str) -> None:
        self.world = world
        self.stage = stage

    def generate[T: BaseModel](
        self,
        request: ModelRequest,
        *,
        response_model: type[T],
        call_id: str,
        json_schema: dict[str, Any] | None = None,
    ) -> ModelResponse[T]:
        failure = self.world.model_failures.get(self.stage)
        if failure is not None:
            raise failure
        payload: Mapping[str, Any] | BaseModel
        if response_model is DailyDigestDraft:
            self.world.writer_calls += 1
            assert self.world.daily_packet is not None
            limits = self.world.registries.app.reporting.daily
            payload = daily_draft(self.world.daily_packet, limits=limits)
        elif response_model is WeeklyDigestDraft:
            self.world.writer_calls += 1
            assert self.world.weekly_packet is not None
            payload = weekly_draft(
                self.world.weekly_packet, limits=self.world.registries.app.reporting.weekly
            )
        elif response_model is DuplicateAdjudicationOutcome:
            self.world.adjudicator_calls += 1
            payload = self._adjudication(request)
        elif response_model is VerificationOutcome:
            self.world.verifier_calls += 1
            payload = self._verdict(request)
        else:
            self.world.extraction_calls += 1
            payload = self._extraction(request, "release" in response_model.model_fields)
        data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
        return ModelResponse[T](
            provider=self.name,
            model="scripted",
            parsed=response_model.model_validate(data),
            elapsed_seconds=0.0,
        )

    def _extraction(self, request: ModelRequest, with_release: bool) -> Mapping[str, Any]:
        match = _URL_LINE.search(request.input)
        page = self.world.page(match.group(1)) if match else None
        if page is None or page.extraction is None:
            return not_a_candidate(with_release=with_release)
        return page.extraction.outcome(with_release=with_release)

    def _adjudication(self, request: ModelRequest) -> Mapping[str, Any]:
        headlines = frozenset(
            line.removeprefix("  Headline: ")
            for line in request.input.splitlines()
            if line.startswith("  Headline: ")
        )
        for pair, answer in self.world.adjudications.items():
            if pair <= headlines:
                return answer
        return {"verdict": "DIFFERENT_DEVELOPMENT", "reason": "unscripted pair"}

    def _verdict(self, request: ModelRequest) -> VerificationOutcome:
        page = next(
            p
            for ps in self.world.pages.values()
            for p in ps
            if p.extraction is not None and p.extraction.headline in request.input
        )
        assert page.verdict is not None
        matched = None
        if page.verdict.matches is not None:
            titles = {title: story for story, title in _STORY.findall(request.input)}
            matched = titles.get(page.verdict.matches, f"unresolved:{page.verdict.matches}")
        return page.verdict.outcome(matched)


def capture_packets(monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    """Hand the real packets to the scripted writers, which draft from them."""
    from daily_digest.reporting.assembler import assemble_daily_input as real_daily
    from daily_digest.reporting.weekly_assembler import assemble_weekly_input as real_weekly

    def daily(*args: Any, **kwargs: Any) -> DailyDigestInput:
        world.daily_packet = real_daily(*args, **kwargs)
        return world.daily_packet

    def weekly(*args: Any, **kwargs: Any) -> WeeklyDigestInput:
        world.weekly_packet = real_weekly(*args, **kwargs)
        return world.weekly_packet

    monkeypatch.setattr(orchestrator, "assemble_daily_input", daily)
    monkeypatch.setattr(orchestrator, "assemble_weekly_input", weekly)


def verifier_clock(monkeypatch: pytest.MonkeyPatch, clock: Clock) -> None:
    """The verifier stamps ``verified_at`` from the wall clock; in tests it
    reads the scripted one."""
    from daily_digest.verification import verifier

    class _Now(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> "_Now":
            moment = clock()
            return cls.fromtimestamp(moment.timestamp(), tz=tz)

    monkeypatch.setattr(verifier, "datetime", _Now)


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def git_remote(tmp_path: Path, branch: str = "shadow-state") -> tuple[Path, GitStateStore]:
    """A bare remote with an initialised shadow branch, and one checkout of it."""
    remote = tmp_path / "remote.git"
    git("init", "--bare", "--quiet", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    git("init", "--quiet", "-b", branch, str(seed))
    git("remote", "add", "origin", str(remote), cwd=seed)
    GitStateStore(seed, branch=branch).initialise()
    return remote, GitStateStore(clone(remote, tmp_path / "runner-1", branch), branch=branch)


def clone(remote: Path, where: Path, branch: str = "shadow-state") -> Path:
    git("clone", "--quiet", "--branch", branch, str(remote), str(where))
    return where


def local_state(tmp_path: Path) -> LocalStateStore:
    root = tmp_path / "shadow"
    write_layout(root, branch="shadow-state")
    return LocalStateStore(root)


def context(
    registries: Registries, store: RuntimeStore, clock: Clock, canonical: Path
) -> ShadowContext:
    return ShadowContext(
        registries=registries,
        store=store,
        canonical_ledger=canonical,
        config_fingerprint="test",
        code_version="test",
        clock=clock,
    )


def extraction(headline: str, event_type: str, **fields: Any) -> FrozenExtraction:
    return FrozenExtraction(
        **({"headline": headline, "summary": f"{headline}.", "event_type": event_type} | fields)
    )


def verdict(**fields: Any) -> FrozenVerdict:
    base: dict[str, Any] = {"decision": "NEW", "report_eligible": True, "should_track": True}
    return FrozenVerdict.model_validate(base | fields)


def files_under(root: Path) -> Iterator[Path]:
    return (p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)


def tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in files_under(root)}


def domains_of(summary: Mapping[str, Any]) -> Sequence[str]:
    return list(summary.get("domains_run", []))
