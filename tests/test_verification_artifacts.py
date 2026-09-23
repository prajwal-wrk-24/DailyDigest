"""Verification run artefacts.

Completes the audit trail: candidate -> evidence -> verdict -> mutation plan,
one file each, all inside the gitignored run directory. Never chain-of-thought,
never raw provider payloads, never credentials.
"""

import json
from pathlib import Path

from daily_digest.models.enums import VerificationDecision
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.verification import VerificationError, VerificationRunResult
from daily_digest.verification.artifacts import (
    ERRORS_FILENAME,
    EVIDENCE_FILENAME,
    MUTATIONS_FILENAME,
    RESULTS_FILENAME,
    USAGE_FILENAME,
    write_verification_artifacts,
)
from daily_digest.verification.mutations import plan_for
from tests.factories import make_verified
from tests.factories_verification import make_packet


def make_result(**overrides: object) -> VerificationRunResult:
    verified = make_verified(decision=VerificationDecision.NEW, should_track=True)
    fields: dict[str, object] = {
        "run_id": "run_01a0ccd9-db83-7071-8105-654bf717eb96",
        "verified": (verified,),
        "plans": (plan_for(verified),),
        "errors": (),
        "usage": ProviderUsage(
            run_id="run_01a0ccd9-db83-7071-8105-654bf717eb96",
            provider="openai",
            model="gpt-6-sol",
            stage="verification",
            reasoning_effort="high",
            input_tokens=900,
            output_tokens=300,
            reasoning_tokens=220,
            model_calls=1,
        ),
    }
    return VerificationRunResult(**(fields | overrides))


class TestWriting:
    def test_writes_every_file_of_the_trail(self, tmp_path: Path) -> None:
        result = make_result()

        directory = write_verification_artifacts(
            result, runs_dir=tmp_path, packets=(make_packet(),)
        )

        for name in (
            EVIDENCE_FILENAME,
            RESULTS_FILENAME,
            USAGE_FILENAME,
            ERRORS_FILENAME,
            MUTATIONS_FILENAME,
        ):
            assert (directory / name).exists()

    def test_one_line_per_record(self, tmp_path: Path) -> None:
        directory = write_verification_artifacts(
            make_result(), runs_dir=tmp_path, packets=(make_packet(),)
        )

        lines = (directory / RESULTS_FILENAME).read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        assert json.loads(lines[0])["decision"] == "NEW"

    def test_the_mutation_plan_is_recorded(self, tmp_path: Path) -> None:
        directory = write_verification_artifacts(make_result(), runs_dir=tmp_path)

        plan = json.loads((directory / MUTATIONS_FILENAME).read_text(encoding="utf-8"))
        assert plan["action"] == "CREATE"
        assert plan["reason"]

    def test_usage_records_the_reasoning_telemetry(self, tmp_path: Path) -> None:
        directory = write_verification_artifacts(make_result(), runs_dir=tmp_path)

        usage = json.loads((directory / USAGE_FILENAME).read_text(encoding="utf-8"))
        assert usage["reasoning_effort"] == "high"
        assert usage["reasoning_tokens"] == 220

    def test_errors_carry_their_semantic_conflicts(self, tmp_path: Path) -> None:
        result = make_result(
            verified=(),
            plans=(),
            errors=(
                VerificationError(
                    candidate_id="cnd_01a0ccda-378c-70c2-8d64-36921bd2f894",
                    error_type="SemanticValidationError",
                    message="REJECT cannot be tracked.",
                    semantic_conflicts=("REJECT cannot be tracked.",),
                ),
            ),
        )

        directory = write_verification_artifacts(result, runs_dir=tmp_path)

        error = json.loads((directory / ERRORS_FILENAME).read_text(encoding="utf-8"))
        assert error["semantic_conflicts"] == ["REJECT cannot be tracked."]

    def test_writes_into_a_shared_run_directory_when_asked(self, tmp_path: Path) -> None:
        directory = write_verification_artifacts(
            make_result(), runs_dir=tmp_path, run_id="run_01a0ccbe-658f-712f-bc57-17112fed3def"
        )

        assert directory.name == "run_01a0ccbe-658f-712f-bc57-17112fed3def"

    def test_empty_collections_write_empty_files(self, tmp_path: Path) -> None:
        directory = write_verification_artifacts(
            make_result(verified=(), plans=()), runs_dir=tmp_path
        )

        assert (directory / RESULTS_FILENAME).read_text(encoding="utf-8") == ""

    def test_no_api_key_reaches_an_artefact(self, tmp_path: Path) -> None:
        directory = write_verification_artifacts(
            make_result(), runs_dir=tmp_path, packets=(make_packet(),)
        )

        written = "".join(
            path.read_text(encoding="utf-8") for path in directory.iterdir() if path.is_file()
        )
        assert "sk-" not in written
        assert "Authorization" not in written
