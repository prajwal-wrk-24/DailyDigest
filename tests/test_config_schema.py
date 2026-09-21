"""Schema validation: required keys, invalid values, defaults, strictness."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from daily_digest.config import AppConfig, LoggingConfig, ModelsConfig, StageModelConfig


class TestAppConfig:
    def test_minimal_payload_applies_defaults(self) -> None:
        config = AppConfig.model_validate({"environment": "ci"})

        assert config.logging == LoggingConfig(level="INFO", format="text")
        assert config.paths.runs_dir == Path("runs")

    def test_environment_is_required(self) -> None:
        with pytest.raises(ValidationError, match="environment"):
            AppConfig.model_validate({})

    def test_unknown_environment_rejected(self) -> None:
        with pytest.raises(ValidationError):
            AppConfig.model_validate({"environment": "staging"})

    def test_unknown_key_rejected(self) -> None:
        # A typo must fail rather than silently fall back to a default.
        with pytest.raises(ValidationError, match="loging"):
            AppConfig.model_validate({"environment": "ci", "loging": {"level": "DEBUG"}})

    def test_is_immutable(self) -> None:
        config = AppConfig.model_validate({"environment": "ci"})

        with pytest.raises(ValidationError):
            config.environment = "production"  # type: ignore[misc]


class TestLoggingConfig:
    def test_invalid_level_rejected(self) -> None:
        with pytest.raises(ValidationError):
            LoggingConfig.model_validate({"level": "VERBOSE"})

    def test_invalid_format_rejected(self) -> None:
        with pytest.raises(ValidationError):
            LoggingConfig.model_validate({"format": "xml"})


class TestModelsConfig:
    def test_valid_payload(self) -> None:
        config = ModelsConfig.model_validate(
            {"stages": {"verification": {"provider": "anthropic", "model": "some-model"}}}
        )

        assert config.stages["verification"] == StageModelConfig(
            provider="anthropic", model="some-model"
        )

    def test_empty_stages_rejected(self) -> None:
        with pytest.raises(ValidationError, match="at least one workflow stage"):
            ModelsConfig.model_validate({"stages": {}})

    def test_stages_is_required(self) -> None:
        with pytest.raises(ValidationError, match="stages"):
            ModelsConfig.model_validate({})

    def test_unknown_provider_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ModelsConfig.model_validate(
                {"stages": {"verification": {"provider": "acme", "model": "m"}}}
            )

    def test_blank_model_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ModelsConfig.model_validate(
                {"stages": {"verification": {"provider": "anthropic", "model": ""}}}
            )
