"""Environment settings: defaults, overrides, and secret handling."""

from pathlib import Path

import pytest

from daily_digest.config import Settings


def _settings() -> Settings:
    # _env_file=None keeps a developer's real .env out of these assertions.
    return Settings(_env_file=None)


@pytest.mark.usefixtures("clean_env")
def test_defaults_when_environment_is_clean() -> None:
    settings = _settings()

    assert settings.app_env == "development"
    assert settings.config_dir == Path("config")


@pytest.mark.usefixtures("clean_env")
def test_credentials_default_to_none() -> None:
    settings = _settings()

    assert settings.brave_search_api_key is None
    assert settings.openai_api_key is None
    assert settings.anthropic_api_key is None


@pytest.mark.usefixtures("clean_env")
def test_environment_variables_override_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("CONFIG_DIR", "/etc/daily-digest")

    settings = _settings()

    assert settings.app_env == "production"
    assert settings.config_dir == Path("/etc/daily-digest")


@pytest.mark.usefixtures("clean_env")
def test_invalid_app_env_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "staging")

    with pytest.raises(ValueError, match="app_env"):
        _settings()


@pytest.mark.usefixtures("clean_env")
def test_secrets_are_not_exposed_by_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "super-secret-value")

    settings = _settings()

    assert settings.anthropic_api_key is not None
    assert settings.anthropic_api_key.get_secret_value() == "super-secret-value"
    assert "super-secret-value" not in repr(settings)
    assert "super-secret-value" not in str(settings)


@pytest.mark.usefixtures("clean_env")
def test_unrelated_environment_variables_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_UNRELATED_VARIABLE", "value")

    assert _settings().app_env == "development"
