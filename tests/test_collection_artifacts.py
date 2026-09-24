"""Run artefacts: what a run leaves behind, and what it deliberately does not."""

import json
from datetime import UTC, datetime
from pathlib import Path

from daily_digest.collection.artifacts import (
    COVERAGE_FILENAME,
    ERRORS_FILENAME,
    QUERIES_FILENAME,
    RAW_DIRNAME,
    RESULTS_FILENAME,
    RUN_FILENAME,
    run_directory,
    write_raw_payload,
    write_run_artifacts,
)
from daily_digest.collection.queries import build_shipping_queries
from daily_digest.collection.runner import Collector, research_run_for
from daily_digest.models.search import CollectionResult
from tests.factories_search import (
    brave_payload,
    brave_result,
    json_response,
    make_carriers,
    make_collection_config,
    make_corridors,
    make_sources,
    mock_provider,
)


def collect(*, failing: bool = False) -> CollectionResult:
    import httpx

    response = (
        httpx.Response(500, text="boom")
        if failing
        else json_response(brave_payload(brave_result()))
    )
    provider, _ = mock_provider(response)
    sources = make_sources("wam.ae")
    queries = build_shipping_queries(
        carriers=make_carriers("Maersk"), corridors=make_corridors("Gulf-Asia"), sources=sources
    )
    return Collector(provider, collection=make_collection_config()).collect(
        queries, sources=sources
    )


class TestWrittenFiles:
    def test_creates_a_directory_named_for_the_run(self, tmp_path: Path) -> None:
        result = collect()

        directory = write_run_artifacts(result, runs_dir=tmp_path)

        assert directory == run_directory(tmp_path, result.run_id)
        assert directory.is_dir()

    def test_writes_every_expected_file(self, tmp_path: Path) -> None:
        directory = write_run_artifacts(collect(), runs_dir=tmp_path)

        written = {p.name for p in directory.iterdir()}
        assert written == {
            RUN_FILENAME,
            QUERIES_FILENAME,
            RESULTS_FILENAME,
            COVERAGE_FILENAME,
            ERRORS_FILENAME,
        }

    def test_queries_are_inspectable_after_the_run(self, tmp_path: Path) -> None:
        # "What did we actually ask?" must be answerable later.
        result = collect()
        directory = write_run_artifacts(result, runs_dir=tmp_path)

        queries = json.loads((directory / QUERIES_FILENAME).read_text())

        assert len(queries) == result.query_count
        assert all(q["text"] for q in queries)

    def test_results_are_one_json_object_per_line(self, tmp_path: Path) -> None:
        result = collect()
        directory = write_run_artifacts(result, runs_dir=tmp_path)

        lines = (directory / RESULTS_FILENAME).read_text().splitlines()

        assert len(lines) == result.result_count
        assert all(isinstance(json.loads(line), dict) for line in lines)

    def test_coverage_is_written_for_every_source(self, tmp_path: Path) -> None:
        result = collect()
        directory = write_run_artifacts(result, runs_dir=tmp_path)

        coverage = json.loads((directory / COVERAGE_FILENAME).read_text())

        assert len(coverage) == len(result.coverage)
        assert coverage[0]["status"]

    def test_usage_telemetry_is_written(self, tmp_path: Path) -> None:
        directory = write_run_artifacts(collect(), runs_dir=tmp_path)

        summary = json.loads((directory / RUN_FILENAME).read_text())

        assert summary["usage"]["provider"] == "brave"
        assert summary["query_count"] >= 1
        assert "result_count" in summary

    def test_errors_file_is_empty_on_a_clean_run(self, tmp_path: Path) -> None:
        directory = write_run_artifacts(collect(), runs_dir=tmp_path)

        assert json.loads((directory / ERRORS_FILENAME).read_text()) == []

    def test_errors_are_recorded_when_queries_fail(self, tmp_path: Path) -> None:
        result = collect(failing=True)
        directory = write_run_artifacts(result, runs_dir=tmp_path)

        errors = json.loads((directory / ERRORS_FILENAME).read_text())

        assert len(errors) == len(result.errors)
        assert errors[0]["error_type"] == "ProviderTransientError"

    def test_research_run_is_included_when_supplied(self, tmp_path: Path) -> None:
        result = collect()
        directory = write_run_artifacts(
            result,
            runs_dir=tmp_path,
            research_run=research_run_for(result, started_at=datetime.now(UTC)),
        )

        summary = json.loads((directory / RUN_FILENAME).read_text())

        assert summary["research_run"]["status"] == "COMPLETED"

    def test_nested_runs_directory_is_created(self, tmp_path: Path) -> None:
        directory = write_run_artifacts(collect(), runs_dir=tmp_path / "a" / "b")

        assert directory.is_dir()


class TestRawPayloads:
    def test_no_raw_directory_on_a_normal_run(self, tmp_path: Path) -> None:
        # The repository must not become an archive of web-search responses.
        directory = write_run_artifacts(collect(), runs_dir=tmp_path)

        assert not (directory / RAW_DIRNAME).exists()

    def test_raw_payload_written_only_when_asked(self, tmp_path: Path) -> None:
        result = collect()
        write_run_artifacts(result, runs_dir=tmp_path)

        path = write_raw_payload(
            '{"web": {}}', runs_dir=tmp_path, run_id=result.run_id, query_id="carrier:maersk"
        )

        assert path.read_text() == '{"web": {}}'
        assert path.parent.name == RAW_DIRNAME

    def test_query_id_colon_is_made_filesystem_safe(self, tmp_path: Path) -> None:
        path = write_raw_payload("{}", runs_dir=tmp_path, run_id="run_x", query_id="source:wam-ae")

        assert path.name == "source_wam-ae.json"


class TestDeterminismAndReadability:
    def test_json_files_are_sorted_and_indented(self, tmp_path: Path) -> None:
        # Artefacts exist to be read by a person reviewing a run.
        directory = write_run_artifacts(collect(), runs_dir=tmp_path)

        text = (directory / RUN_FILENAME).read_text()

        assert "\n  " in text
        keys = list(json.loads(text).keys())
        assert keys == sorted(keys)
