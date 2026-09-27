"""Failure behaviour of the whole system, with provider failures injected.

No live outage is needed: the replayed providers fail on demand behind the
real interfaces. Each test asserts the same three things - the error is
surfaced, there is no fake success, and nothing is written that the failure
should have prevented (ledger, digest artefacts).
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from daily_digest.e2e.harness import (
    CanonicalStateError,
    Harness,
    Models,
    Registries,
    load_registries,
    replay_models,
)
from daily_digest.e2e.replay import FrozenSearchProvider, ReplayModelProvider, result_url
from daily_digest.e2e.scenario import Scenario, load_scenario
from daily_digest.models.digest import DailyDigestInput, DigestStatus
from daily_digest.models.weekly import WeeklyDigestInput
from daily_digest.providers.errors import (
    ProviderError,
    ProviderRateLimitError,
    ProviderTransientError,
)
from daily_digest.providers.model import ModelRequest, ModelResponse
from daily_digest.reporting.schema import DailyDigestDraft
from daily_digest.reporting.weekly_schema import WeeklyDigestDraft
from daily_digest.verification.consolidation import ConsolidationInvariantError
from daily_digest.verification.evidence import EvidenceGatherer
from tests.factories import FIXED_NOW, make_candidate
from tests.factories_openai import mock_model_provider

REPO = Path(__file__).resolve().parent.parent
FIXTURE = REPO / "evals" / "cases" / "e2e_week_v1.json"


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture(scope="module")
def scenario() -> Scenario:
    return load_scenario(FIXTURE)


def tampered(mutate: Callable[[dict[str, Any]], None]) -> Scenario:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    mutate(raw)
    return Scenario.model_validate(raw)


def run_payload(raw: dict[str, Any], run_id: str) -> dict[str, Any]:
    return next(r for r in raw["runs"] if r["id"] == run_id)


class FailWhen(ReplayModelProvider):
    """A replay provider that raises for requests whose input mentions a word."""

    def __init__(self, word: str, error: ProviderError) -> None:
        super().__init__()
        self.word = word
        self.error = error

    def generate[T: BaseModel](
        self,
        request: ModelRequest,
        *,
        response_model: type[T],
        call_id: str,
        json_schema: dict[str, Any] | None = None,
    ) -> ModelResponse[T]:
        if self.word in request.input:
            self.calls.append(call_id)
            raise self.error
        return super().generate(
            request, response_model=response_model, call_id=call_id, json_schema=json_schema
        )


def harness(
    scenario: Scenario, registries: Registries, tmp_path: Path, **models: ReplayModelProvider
) -> Harness:
    base = replay_models()
    chosen = Models(
        extraction=models.get("extraction", base.extraction),
        verification=models.get("verification", base.verification),
        daily=models.get("daily", base.daily),
        weekly=models.get("weekly", base.weekly),
    )
    return Harness(scenario, workdir=tmp_path, registries=registries, models=chosen)


def test_an_extraction_failure_is_recorded_and_the_batch_continues(
    scenario: Scenario, registries: Registries, tmp_path: Path
) -> None:
    h = harness(
        scenario,
        registries,
        tmp_path,
        extraction=FailWhen("Dammam", ProviderTransientError("timed out")),
    )

    run = h.execute(scenario.run("d1-log"))

    assert [e.error_type for e in run.extraction.errors] == ["ProviderTransientError"]
    assert [g.development for g in run.groups] == ["log-gwc-park", "log-kn-tihama"]
    assert run.stories_after == 2  # the failed page opened nothing, the others did


def test_a_verifier_failure_is_recorded_with_no_plan_and_no_write(
    scenario: Scenario, registries: Registries, tmp_path: Path
) -> None:
    h = harness(
        scenario,
        registries,
        tmp_path,
        verification=FailWhen("Dammam", ProviderTransientError("server error")),
    )

    run = h.execute(scenario.run("d1-log"))

    failed = run.group("log-dsv-dammam")
    assert failed is not None and failed.error is not None and failed.plan is None
    assert failed.applied is None
    assert run.stories_after == 2
    assert "log-dsv-dammam" not in h.trace.story_ids


def test_a_contradictory_verdict_after_its_repair_is_a_failure_not_a_write(
    registries: Registries, tmp_path: Path
) -> None:
    def contradict(raw: dict[str, Any]) -> None:
        dev = next(
            d for d in run_payload(raw, "d1-log")["developments"] if d["key"] == "log-dsv-dammam"
        )
        dev["verdict"] |= {"decision": "DUPLICATE", "report_eligible": True, "should_track": False}

    broken = tampered(contradict)
    h = Harness(broken, workdir=tmp_path, registries=registries)

    run = h.execute(broken.run("d1-log"))

    failed = run.group("log-dsv-dammam")
    assert failed is not None and failed.error is not None
    assert failed.error.semantic_conflicts  # the rules it broke are kept
    assert failed.plan is None and run.stories_after == 2
    assert isinstance(h.models.verification, ReplayModelProvider)
    assert len(h.models.verification.calls) == 4  # two answers, plus one repair for DSV


def test_a_story_the_shortlist_cannot_offer_fails_verification(
    scenario: Scenario, registries: Registries, tmp_path: Path
) -> None:
    """The World Bank forecast updates a story this fresh ledger does not hold:
    the verifier's match is outside the shortlist, so the verdict is refused."""
    h = Harness(scenario, workdir=tmp_path, registries=registries)

    run = h.execute(scenario.run("d0-mac"))

    group = run.group("mac-q25-wb-f")
    assert group is not None and group.error is not None
    assert "not one of the supplied story ids" in group.error.message
    assert run.ledger_before == run.ledger_after is None


def test_a_group_plan_invariant_violation_writes_nothing(
    scenario: Scenario, registries: Registries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object) -> None:
        raise ConsolidationInvariantError("grp_x has 2 ledger-changing plans")

    monkeypatch.setattr("daily_digest.e2e.harness.check_group_plans", refuse)
    h = Harness(scenario, workdir=tmp_path, registries=registries)

    run = h.execute(scenario.run("d1-log"))

    assert run.invariant_error == "grp_x has 2 ledger-changing plans"
    assert run.ledger_after is None and all(g.applied is None for g in run.groups)


@pytest.mark.parametrize("stage", ["daily", "weekly"])
def test_a_writer_failure_publishes_nothing(
    scenario: Scenario, registries: Registries, tmp_path: Path, stage: str
) -> None:
    failing = FailWhen("", ProviderTransientError("server error"))
    trace = harness(scenario, registries, tmp_path, **{stage: failing}).run_all()

    digests = trace.dailies if stage == "daily" else trace.weeklies
    published = [d for d in digests if has_content(d.packet)]
    quiet = [d for d in digests if not has_content(d.packet)]
    assert published and quiet
    for digest in published:
        assert digest.digest is None and digest.directory is None
        assert digest.error is not None and "ProviderTransientError" in digest.error
    for digest in quiet:  # a quiet day needs no model, so it still publishes
        assert digest.digest is not None and digest.digest.status is DigestStatus.LOW_NEWS
    written = list((tmp_path / "digests" / stage).glob("*/*"))
    assert sorted(written) == sorted(d.directory for d in quiet if d.directory is not None)


def has_content(packet: DailyDigestInput | WeeklyDigestInput) -> bool:
    return bool(packet.entries if isinstance(packet, DailyDigestInput) else packet.bundles)


def _url_in_every_headline(draft: BaseModel) -> BaseModel:
    items = tuple(
        item.model_copy(update={"headline": f"{item.headline} https://example.com"})
        for item in draft.body_items  # type: ignore[attr-defined]
    )
    return draft.model_copy(update={"body_items": items})


@pytest.mark.parametrize("stage", ["daily", "weekly"])
def test_a_draft_still_invalid_after_its_repair_publishes_nothing(
    scenario: Scenario, registries: Registries, tmp_path: Path, stage: str
) -> None:
    class Corrupting(ReplayModelProvider):
        def generate[T: BaseModel](
            self,
            request: ModelRequest,
            *,
            response_model: type[T],
            call_id: str,
            json_schema: dict[str, Any] | None = None,
        ) -> ModelResponse[T]:
            good = super().generate(
                request, response_model=response_model, call_id=call_id, json_schema=json_schema
            )
            assert isinstance(good.parsed, DailyDigestDraft | WeeklyDigestDraft)
            bad = _url_in_every_headline(good.parsed)
            return good.model_copy(update={"parsed": bad})

    writer = Corrupting()
    h = harness(scenario, registries, tmp_path, **{stage: writer})
    case = scenario.dailies[1] if stage == "daily" else scenario.weeklies[0]
    for run in scenario.runs:
        h.execute(run)

    result = h.daily(case) if stage == "daily" else h.weekly(case)  # type: ignore[arg-type]

    assert result.digest is None and result.directory is None
    assert result.error is not None and "DraftValidationError" in result.error
    assert "contains a URL" in result.error
    assert len(writer.calls) == 2  # one draft, one repair, then refused


def test_a_failing_evidence_search_degrades_the_packet_not_the_candidate(
    registries: Registries,
) -> None:
    search = FrozenSearchProvider(retrieved_at=FIXED_NOW)
    candidate = make_candidate()
    search.failures[candidate.candidate_id] = ProviderTransientError("timed out")
    gatherer = EvidenceGatherer(
        search,
        carriers=registries.carriers,
        sources=registries.sources,
        config=registries.app.verification,
    )

    packet = gatherer.gather(candidate)

    assert packet.verification_results == ()
    assert packet.queries_issued and len(search.queries) == len(packet.queries_issued)


def test_frozen_evidence_is_served_once_to_its_candidate(registries: Registries) -> None:
    search = FrozenSearchProvider(retrieved_at=FIXED_NOW)
    candidate = make_candidate()
    search.evidence[candidate.candidate_id] = [
        {"url": "https://example.com/a", "title": "A", "publisher": "Example"}
    ]
    gatherer = EvidenceGatherer(
        search,
        carriers=registries.carriers,
        sources=registries.sources,
        config=registries.app.verification,
    )

    packet = gatherer.gather(candidate)

    assert [str(r.url) for r in packet.verification_results] == ["https://example.com/a"]


def test_replay_providers_refuse_to_invent_answers() -> None:
    provider = ReplayModelProvider()
    request = ModelRequest(instructions="x", input="no url here")
    with pytest.raises(ProviderError, match="no replayed answer"):
        provider.generate(request, response_model=DailyDigestDraft, call_id="c1")
    with pytest.raises(ProviderError, match="names no result URL"):
        result_url(request)
    provider.failures["c2"] = ProviderTransientError("down")
    with pytest.raises(ProviderTransientError):
        provider.generate(request, response_model=DailyDigestDraft, call_id="c2")
    assert provider.calls == ["c1", "c2"]


def test_extraction_replay_refuses_an_unfrozen_result(
    scenario: Scenario, registries: Registries, tmp_path: Path
) -> None:
    h = Harness(scenario, workdir=tmp_path, registries=registries)
    answer = h._extraction_answer(scenario.run("d1-log"), with_release=False)
    with pytest.raises(ProviderError, match="no frozen result"):
        answer(ModelRequest(instructions="x", input="URL: https://example.com/other\n"), "q")


def test_the_harness_refuses_the_canonical_state_directory(
    scenario: Scenario, registries: Registries
) -> None:
    with pytest.raises(CanonicalStateError):
        Harness(scenario, workdir=REPO, registries=registries, canonical_state_dir=REPO / "state")


def test_exhausted_openai_credit_is_still_classified_as_a_retryable_rate_limit() -> None:
    """Documents current behaviour, an M9 prerequisite (BUILD_BRIEF.md, M9): an
    ``insufficient_quota`` 429 is retried as if it were transient throttling.
    A scheduled run should fail fast on it instead. When M9 fixes this, this
    test is expected to change."""
    body = json.dumps(
        {"error": {"message": "You exceeded your current quota", "code": "insufficient_quota"}}
    )
    provider, requests = mock_model_provider(httpx.Response(429, text=body), max_attempts=3)

    with pytest.raises(ProviderRateLimitError):
        provider.generate(
            ModelRequest(instructions="x", input="y"), response_model=DailyDigestDraft, call_id="q"
        )

    assert ProviderRateLimitError.retryable
    assert len(requests) == 3  # every attempt spent on a balance that will not recover
