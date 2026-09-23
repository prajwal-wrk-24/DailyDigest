"""Extraction run artefacts: what is written, and where."""

import json
from pathlib import Path

from daily_digest.extraction.artifacts import (
    CANDIDATES_FILENAME,
    EXTRACTION_ERRORS_FILENAME,
    EXTRACTION_USAGE_FILENAME,
    write_extraction_artifacts,
)
from daily_digest.models.extraction import ExtractionDecision, ExtractionError, ExtractionRunResult
from daily_digest.models.identifiers import new_research_run_id
from daily_digest.models.operations import ProviderUsage
from tests.factories import make_candidate


def make_result(**overrides: object) -> ExtractionRunResult:
    fields: dict[str, object] = {
        "run_id": new_research_run_id(),
        "decisions": (),
        "errors": (),
        "usage": ProviderUsage(
            run_id=new_research_run_id(), provider="openai", stage="candidate_extraction"
        ),
    }
    return ExtractionRunResult(**(fields | overrides))


class TestWrittenFiles:
    def test_creates_a_directory_named_for_the_run(self, tmp_path: Path) -> None:
        result = make_result()

        directory = write_extraction_artifacts(result, runs_dir=tmp_path)

        assert directory == tmp_path / result.run_id
        assert directory.is_dir()

    def test_writes_every_expected_file(self, tmp_path: Path) -> None:
        directory = write_extraction_artifacts(make_result(), runs_dir=tmp_path)

        written = {p.name for p in directory.iterdir()}
        assert written == {
            CANDIDATES_FILENAME,
            EXTRACTION_ERRORS_FILENAME,
            EXTRACTION_USAGE_FILENAME,
        }

    def test_candidates_file_has_one_line_per_decision_including_no_candidate(
        self, tmp_path: Path
    ) -> None:
        result = make_result(
            decisions=(
                ExtractionDecision(query_id="a", is_candidate=False),
                ExtractionDecision(query_id="b", is_candidate=True, candidate=make_candidate()),
            )
        )

        directory = write_extraction_artifacts(result, runs_dir=tmp_path)
        lines = (directory / CANDIDATES_FILENAME).read_text().splitlines()

        assert len(lines) == 2
        parsed = [json.loads(line) for line in lines]
        assert parsed[0]["is_candidate"] is False
        assert parsed[0]["candidate"] is None
        assert parsed[1]["is_candidate"] is True
        assert parsed[1]["candidate"] is not None

    def test_errors_file_is_empty_on_a_clean_run(self, tmp_path: Path) -> None:
        directory = write_extraction_artifacts(make_result(), runs_dir=tmp_path)

        assert (directory / EXTRACTION_ERRORS_FILENAME).read_text() == ""

    def test_errors_are_recorded(self, tmp_path: Path) -> None:
        result = make_result(
            errors=(ExtractionError(query_id="a", error_type="ProviderAuthError", message="401"),)
        )

        directory = write_extraction_artifacts(result, runs_dir=tmp_path)
        lines = (directory / EXTRACTION_ERRORS_FILENAME).read_text().splitlines()

        assert len(lines) == 1
        assert json.loads(lines[0])["error_type"] == "ProviderAuthError"

    def test_usage_is_written(self, tmp_path: Path) -> None:
        directory = write_extraction_artifacts(make_result(), runs_dir=tmp_path)

        usage = json.loads((directory / EXTRACTION_USAGE_FILENAME).read_text())

        assert usage["provider"] == "openai"
        assert usage["stage"] == "candidate_extraction"


class TestSharedRunDirectory:
    def test_can_write_into_an_existing_collection_run_directory(self, tmp_path: Path) -> None:
        # A smoke test chaining collection -> extraction wants both stages'
        # artefacts under the one run id.
        collection_run_id = "run_shared"
        (tmp_path / collection_run_id).mkdir()

        directory = write_extraction_artifacts(
            make_result(), runs_dir=tmp_path, run_id=collection_run_id
        )

        assert directory == tmp_path / collection_run_id
        assert (directory / CANDIDATES_FILENAME).exists()

    def test_defaults_to_its_own_run_id_when_none_given(self, tmp_path: Path) -> None:
        result = make_result()

        directory = write_extraction_artifacts(result, runs_dir=tmp_path)

        assert directory.name == result.run_id
