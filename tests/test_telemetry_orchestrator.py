"""Provider-call telemetry through the real orchestrator (ADR-0032), without a server.

The scripted providers send a real request through a ``TelemetryClient`` for every call they
answer, so the records show what the orchestrator's scopes label them with: the run, the
attempt, the invocation, the domain and the stage. The sink here is in memory; the PostgreSQL
behaviour of the same scenarios is in ``test_postgres_telemetry.py``.
"""

import inspect
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from daily_digest.models.enums import MonitoringDomain
from daily_digest.providers.errors import ProviderAuthError
from daily_digest.shadow.orchestrator import run_daily, run_weekly
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.providers import FailFastModelProvider, FailFastSearchProvider
from daily_digest.shadow.records import Outcome
from daily_digest.telemetry.context import Stage
from tests.factories_shadow import (
    Clock,
    World,
    capture_packets,
    context,
    dubai,
    local_state,
)
from tests.factories_telemetry import FailingSink, RecordingSink, scripted_pipeline_spends
from tests.test_duplicate_adjudication import PAIR, _limad_pages
from tests.test_shadow_orchestrator import (
    DAY1,
    gwc_park,
    macro_forecast,
    msc_service,
    settle_week,
    world_with,
)

REPO = Path(__file__).resolve().parent.parent
DOMAINS = {str(d) for d in MonitoringDomain}
WRITERS = {"daily_writer", "weekly_writer"}


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture
def clock() -> Clock:
    return Clock(dubai(DAY1))


@pytest.fixture
def canonical(tmp_path: Path) -> Path:
    path = tmp_path / "canonical" / "state" / "story_ledger.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    return path


def three_stories(registries: Registries) -> World:
    return world_with(
        registries,
        SHIPPING_MARITIME=[msc_service()],
        LOGISTICS=[gwc_park()],
        MACROECONOMICS_TRADE=[macro_forecast("imf", 3.4)],
    )


def never_providers() -> Any:
    raise AssertionError("a completed window must not create a provider")


class TestADailyIsLabelledByTheOrchestrator:
    def test_every_request_names_its_run_attempt_invocation_domain_and_stage(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        sink = RecordingSink()

        with scripted_pipeline_spends(monkeypatch, sink) as spent:
            result = run_daily(
                context(registries, local_state(tmp_path), clock, canonical), world.providers
            )

        assert result.outcome is Outcome.COMPLETED
        rows = sink.records
        assert len(rows) == len(spent.brave_requests) + len(spent.openai_requests) > 20
        assert {r.run_id for r in rows} == {result.run_id}
        assert {(r.run_kind, r.attempt_number) for r in rows} == {("daily", 1)}
        assert len({r.invocation_id for r in rows}) == 1
        assert {r.stage for r in rows} >= {
            "collection",
            "candidate_extraction",
            "verification_evidence",
            "verification",
            "daily_writer",
        }
        assert "unscoped" not in {r.stage for r in rows}
        # One request per scripted call, so every logical call is its own and none retried.
        assert len({r.logical_call_id for r in rows}) == len(rows)
        assert {r.retry_number for r in rows} == {0}
        # A domain labels every request except the writer's, which belongs to no domain.
        assert all((r.domain in DOMAINS) for r in rows if r.stage not in WRITERS)
        assert all(r.domain is None for r in rows if r.stage in WRITERS)
        assert {r.domain for r in rows if r.stage == "collection"} == DOMAINS

    def test_evidence_searches_are_told_apart_from_collection_by_the_caller(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        sink = RecordingSink()

        with scripted_pipeline_spends(monkeypatch, sink) as spent:
            run_daily(context(registries, local_state(tmp_path), clock, canonical), world.providers)

        searches = [r for r in sink.records if r.provider == "brave"]
        asked = [dict(req.url.params)["qid"] for req in spent.brave_requests]
        assert len(searches) == len(asked)
        for row, query_id in zip(searches, asked, strict=True):
            expected = "verification_evidence" if query_id.startswith("verify:") else "collection"
            assert row.stage == expected, query_id
        assert any(q.startswith("verify:") for q in asked)

    def test_each_model_stage_is_priced_with_its_own_model(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        sink = RecordingSink()

        with scripted_pipeline_spends(monkeypatch, sink):
            run_daily(context(registries, local_state(tmp_path), clock, canonical), world.providers)

        models = {(r.stage, r.model) for r in sink.records if r.provider == "openai"}
        assert ("candidate_extraction", "gpt-6-luna") in models
        assert ("verification", "gpt-6-sol") in models and ("daily_writer", "gpt-6-sol") in models
        assert all(r.estimated_cost_usd is not None for r in sink.records)

    def test_a_retry_of_a_failed_day_is_a_new_attempt_in_a_new_invocation(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        world.model_failures["daily_writer"] = ProviderAuthError("401")
        capture_packets(monkeypatch, world)
        sink = RecordingSink()
        store = local_state(tmp_path)

        with scripted_pipeline_spends(monkeypatch, sink):
            failed = run_daily(context(registries, store, clock, canonical), world.providers)
            spent_by_the_failure = len(sink.records)
            world.model_failures.clear()
            completed = run_daily(context(registries, store, clock, canonical), world.providers)

        assert failed.outcome is Outcome.FAILED_PROVIDER and completed.outcome is Outcome.COMPLETED
        first, second = sink.records[:spent_by_the_failure], sink.records[spent_by_the_failure:]
        assert first and second  # the failed run's spend is not lost
        assert {r.attempt_number for r in first} == {1} and {r.attempt_number for r in second} == {
            2
        }
        assert {r.run_id for r in first} == {r.run_id for r in second}
        assert {r.invocation_id for r in first}.isdisjoint({r.invocation_id for r in second})
        assert any(r.stage == "daily_writer" for r in first)  # it spent on the writer, then failed

    def test_the_spend_of_a_domain_that_aborted_the_run_is_kept(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        world.model_failures["extraction"] = ProviderAuthError("401")
        capture_packets(monkeypatch, world)
        sink = RecordingSink()

        with scripted_pipeline_spends(monkeypatch, sink):
            result = run_daily(
                context(registries, local_state(tmp_path), clock, canonical), world.providers
            )

        assert result.outcome is Outcome.FAILED_PROVIDER and result.record is not None
        recorded = {str(ref.domain) for ref in result.record.domain_runs}
        spent = {r.domain for r in sink.records}
        aborted = spent - recorded
        assert aborted  # a domain that spent money and never became a DomainRun
        assert {r.stage for r in sink.records if r.domain in aborted} >= {
            "collection",
            "candidate_extraction",
        }

    def test_a_duplicate_adjudication_is_labelled_and_every_daily_stage_is_explicit(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Two pages about one stake rise: the only way a daily asks the adjudicator.
        world = world_with(registries, COMPETITORS_INFRASTRUCTURE=_limad_pages())
        world.adjudications[PAIR] = {"verdict": "SAME_DEVELOPMENT", "reason": "one stake rise"}
        capture_packets(monkeypatch, world)
        sink = RecordingSink()

        with scripted_pipeline_spends(monkeypatch, sink):
            result = run_daily(
                context(registries, local_state(tmp_path), clock, canonical), world.providers
            )

        assert result.outcome is Outcome.COMPLETED, result.message
        assert world.adjudicator_calls == 1
        (judged,) = [r for r in sink.records if r.stage == Stage.DUPLICATE_ADJUDICATION]
        assert (judged.provider, judged.model) == ("openai", "gpt-6-luna")
        assert judged.domain == str(MonitoringDomain.COMPETITORS_INFRASTRUCTURE)
        assert judged.run_id == result.run_id and judged.estimated_cost_usd is not None
        # Every stage a daily makes, each under its own label and none unscoped.
        assert {r.stage for r in sink.records} == set(Stage) - {Stage.WEEKLY_WRITER}

    def test_no_provider_wrapper_can_be_built_without_naming_its_telemetry_stage(self) -> None:
        for wrapper in (FailFastSearchProvider, FailFastModelProvider):
            parameter = inspect.signature(wrapper).parameters["call_stage"]
            assert parameter.default is inspect.Parameter.empty
            assert parameter.kind is inspect.Parameter.KEYWORD_ONLY

    def test_a_completed_window_makes_no_request_and_so_no_record(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        sink = RecordingSink()
        store = local_state(tmp_path)

        with scripted_pipeline_spends(monkeypatch, sink):
            run_daily(context(registries, store, clock, canonical), world.providers)
            before = len(sink.records)
            again = run_daily(context(registries, store, clock, canonical), never_providers)

        assert again.outcome is Outcome.ALREADY_COMPLETED
        assert len(sink.records) == before

    def test_a_sink_that_raises_cannot_change_the_run(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)

        with scripted_pipeline_spends(monkeypatch, FailingSink()):
            result = run_daily(
                context(registries, local_state(tmp_path), clock, canonical), world.providers
            )

        assert result.outcome is Outcome.COMPLETED and result.exit_code == 0


class TestARunNeedsNoPricing:
    def test_a_daily_with_no_sink_completes_when_pricing_yaml_is_absent(
        self,
        tmp_path: Path,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        copy = tmp_path / "config"
        shutil.copytree(REPO / "config", copy)
        (copy / "pricing.yaml").unlink()
        registries = load_registries(copy)
        world = three_stories(registries)
        capture_packets(monkeypatch, world)

        result = run_daily(
            context(registries, local_state(tmp_path), clock, canonical), world.providers
        )

        assert result.outcome is Outcome.COMPLETED and result.exit_code == 0
        assert world.verifier_calls == 3


class TestAWeeklyIsLabelled:
    def test_the_weekly_writer_is_a_weekly_call_with_no_domain(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        sink = RecordingSink()
        ctx = context(registries, local_state(tmp_path), clock, canonical)
        # Seven dailies with one story among them (no sink is open for them), so the weekly
        # has something to write about and really calls its writer.
        settle_week(
            ctx,
            world,
            clock,
            pages={DAY1 - timedelta(days=3): {MonitoringDomain.LOGISTICS: [gwc_park()]}},
        )

        with scripted_pipeline_spends(monkeypatch, sink):
            weekly = run_weekly(ctx, world.providers)

        assert weekly.outcome is Outcome.COMPLETED
        assert {(r.stage, r.run_kind, r.domain) for r in sink.records} == {
            ("weekly_writer", "weekly", None)
        }
        assert {(r.run_id, r.attempt_number) for r in sink.records} == {(weekly.run_id, 1)}
