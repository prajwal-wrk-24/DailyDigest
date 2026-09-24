"""Search provider selection: Brave by default, Exa only when named."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr

from daily_digest.config import CollectionConfig, Settings, load_app_config
from daily_digest.providers import (
    BraveSearchProvider,
    ExaSearchProvider,
    ProviderNotConfiguredError,
    SearchRequest,
)
from daily_digest.providers.factory import build_search_provider

RUN_NOW = datetime(2026, 9, 24, 6, 30, tzinfo=UTC)


def settings(**keys: str) -> Settings:
    return Settings(_env_file=None).model_copy(
        update={name: SecretStr(value) for name, value in keys.items()}
    )


class TestSelection:
    def test_brave_remains_the_configured_default(self, config_dir: Path) -> None:
        assert load_app_config(config_dir).collection.search_provider == "brave"
        assert CollectionConfig().search_provider == "brave"

    def test_an_unknown_provider_is_rejected_by_configuration(self) -> None:
        with pytest.raises(ValueError, match="search_provider"):
            CollectionConfig.model_validate({"search_provider": "both"})

    def test_brave_is_built_by_name(self, clean_env: None) -> None:
        provider = build_search_provider(
            "brave",
            settings=settings(brave_search_api_key="b"),
            collection=CollectionConfig(),
        )

        assert isinstance(provider, BraveSearchProvider)
        assert provider.name == "brave"

    def test_exa_is_built_by_name_with_a_pinned_window(self, clean_env: None) -> None:
        provider = build_search_provider(
            "exa",
            settings=settings(exa_api_key="e"),
            collection=CollectionConfig(),
            reference_time=RUN_NOW,
        )

        assert isinstance(provider, ExaSearchProvider)
        body = provider.request_body(SearchRequest(query="x", freshness_days=7))
        assert body["startPublishedDate"] == "2026-09-17T06:30:00.000Z"

    def test_each_provider_requires_its_own_key(self, clean_env: None) -> None:
        only_brave = settings(brave_search_api_key="b")

        with pytest.raises(ProviderNotConfiguredError, match="EXA_API_KEY"):
            build_search_provider("exa", settings=only_brave, collection=CollectionConfig())

    def test_the_exa_key_is_read_from_the_environment(
        self, clean_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EXA_API_KEY", "from-env")

        key = Settings(_env_file=None).exa_api_key

        assert key is not None
        assert key.get_secret_value() == "from-env"
        assert "from-env" not in repr(Settings(_env_file=None))
