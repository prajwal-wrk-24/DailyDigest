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
        assert config.paths.prompts_dir == Path("prompts")

    def test_environment_is_required(self) -> None:
        with pytest.raises(ValidationError, match="environment"):
            AppConfig.model_validate({})

    def test_unknown_environment_rejected(self) -> None:
        with pytest.raises(ValidationError):
            AppConfig.model_validate({"environment": "staging"})

    def test_reporting_defaults(self) -> None:
        reporting = AppConfig.model_validate({"environment": "ci"}).reporting

        assert reporting.timezone == "Asia/Dubai"
        assert reporting.daily.max_body_items == 12

    def test_reporting_rejects_an_unknown_timezone(self) -> None:
        with pytest.raises(ValidationError, match="unknown timezone"):
            AppConfig.model_validate(
                {"environment": "ci", "reporting": {"timezone": "Gulf/Nowhere"}}
            )

    def test_weekly_reporting_defaults(self) -> None:
        weekly = AppConfig.model_validate({"environment": "ci"}).reporting.weekly

        assert weekly.max_body_items == 12
        assert weekly.max_watch_ahead_items == 3
        assert (weekly.min_summary_bullets, weekly.max_summary_bullets) == (3, 5)

    def test_weekly_summary_bounds_must_be_ordered(self) -> None:
        with pytest.raises(ValidationError, match="min_summary_bullets"):
            AppConfig.model_validate(
                {
                    "environment": "ci",
                    "reporting": {"weekly": {"min_summary_bullets": 5, "max_summary_bullets": 3}},
                }
            )

    def test_reporting_rejects_an_unknown_limit(self) -> None:
        with pytest.raises(ValidationError, match="max_items"):
            AppConfig.model_validate(
                {"environment": "ci", "reporting": {"daily": {"max_items": 3}}}
            )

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

    def test_pricing_fields_default_to_none(self) -> None:
        stage = StageModelConfig(provider="openai", model="m")

        assert stage.input_price_per_million_tokens is None
        assert stage.output_price_per_million_tokens is None

    def test_pricing_fields_accept_configured_rates(self) -> None:
        stage = StageModelConfig(
            provider="openai",
            model="m",
            input_price_per_million_tokens=1.5,
            output_price_per_million_tokens=6.0,
        )

        assert stage.input_price_per_million_tokens == 1.5
        assert stage.output_price_per_million_tokens == 6.0

    def test_negative_pricing_rejected(self) -> None:
        with pytest.raises(ValidationError):
            StageModelConfig(provider="openai", model="m", input_price_per_million_tokens=-1.0)

    def test_real_candidate_extraction_model_is_pinned(self, config_dir: Path) -> None:
        from daily_digest.config import load_models_config

        stage = load_models_config(config_dir).stages["candidate_extraction"]

        assert stage.provider == "openai"
        assert stage.model == "gpt-6-luna"
