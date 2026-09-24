"""Environment-sourced settings: secrets and deployment context.

Kept deliberately disjoint from the YAML schemas in
:mod:`daily_digest.config.schema`. No key appears in both, so there is no
precedence chain to reason about: YAML owns application behaviour, the
environment owns credentials and where to find the config directory.
"""

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from daily_digest.config.schema import Environment


class Settings(BaseSettings):
    """Runtime settings read from the process environment and ``.env``.

    Every credential is optional because Milestone 0 makes no external calls.
    The milestone that introduces a provider is responsible for requiring its
    key at the point of use, so that a missing key fails loudly there rather
    than blocking unrelated commands here.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_env: Environment = "development"
    config_dir: Path = Path("config")

    brave_search_api_key: SecretStr | None = Field(default=None)
    openai_api_key: SecretStr | None = Field(default=None)
    exa_api_key: SecretStr | None = Field(default=None)
    """Exa search (Milestone 5.2). Used only when Exa is selected explicitly -
    Brave remains the default search provider."""
    anthropic_api_key: SecretStr | None = Field(default=None)
