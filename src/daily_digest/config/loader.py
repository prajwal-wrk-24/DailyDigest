"""Load and validate the YAML files under ``config/``."""

from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from daily_digest.config.errors import ConfigError
from daily_digest.config.schema import (
    AppConfig,
    CarriersConfig,
    CompetitorsConfig,
    CorridorsConfig,
    EconomicIndicatorsConfig,
    EconomicZonesConfig,
    EntityAliasesConfig,
    EventTypesConfig,
    MaterialityConfig,
    ModelsConfig,
    MonitoringDomainsConfig,
    PricingConfig,
    SourcesConfig,
)

APP_CONFIG_FILENAME = "app.yaml"
MODELS_CONFIG_FILENAME = "models.yaml"
EVENT_TYPES_CONFIG_FILENAME = "event_types.yaml"
SOURCES_CONFIG_FILENAME = "sources.yaml"
CARRIERS_CONFIG_FILENAME = "carriers.yaml"
COMPETITORS_CONFIG_FILENAME = "competitors.yaml"
CORRIDORS_CONFIG_FILENAME = "corridors.yaml"
ECONOMIC_ZONES_CONFIG_FILENAME = "economic_zones.yaml"
ECONOMIC_INDICATORS_CONFIG_FILENAME = "economic_indicators.yaml"
ENTITY_ALIASES_CONFIG_FILENAME = "entity_aliases.yaml"
MATERIALITY_CONFIG_FILENAME = "materiality.yaml"
MONITORING_DOMAINS_CONFIG_FILENAME = "monitoring_domains.yaml"
PRICING_CONFIG_FILENAME = "pricing.yaml"


def load_yaml(path: Path) -> dict[str, object]:
    """Read a YAML file and return its top-level mapping.

    Raises:
        ConfigError: the file is missing, unreadable, not valid YAML, or does
            not have a mapping at its root.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"configuration file not found: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"could not read configuration file {path}: {exc}") from exc

    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc

    if parsed is None:
        raise ConfigError(f"configuration file is empty: {path}")
    if not isinstance(parsed, dict):
        raise ConfigError(f"expected a mapping at the root of {path}, got {type(parsed).__name__}")
    return parsed


def _validate[ModelT: BaseModel](
    model: type[ModelT], data: dict[str, object], path: Path
) -> ModelT:
    """Build ``model`` from ``data``, reporting field paths on failure."""
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
            for error in exc.errors()
        )
        raise ConfigError(f"invalid configuration in {path}: {problems}") from exc


def load_app_config(config_dir: Path | str) -> AppConfig:
    """Load and validate ``<config_dir>/app.yaml``."""
    path = Path(config_dir) / APP_CONFIG_FILENAME
    return _validate(AppConfig, load_yaml(path), path)


def load_models_config(config_dir: Path | str) -> ModelsConfig:
    """Load and validate ``<config_dir>/models.yaml``."""
    path = Path(config_dir) / MODELS_CONFIG_FILENAME
    return _validate(ModelsConfig, load_yaml(path), path)


def load_event_types_config(config_dir: Path | str) -> EventTypesConfig:
    """Load and validate ``<config_dir>/event_types.yaml``."""
    path = Path(config_dir) / EVENT_TYPES_CONFIG_FILENAME
    return _validate(EventTypesConfig, load_yaml(path), path)


def load_sources_config(config_dir: Path | str) -> SourcesConfig:
    """Load and validate ``<config_dir>/sources.yaml``."""
    path = Path(config_dir) / SOURCES_CONFIG_FILENAME
    return _validate(SourcesConfig, load_yaml(path), path)


def load_carriers_config(config_dir: Path | str) -> CarriersConfig:
    """Load and validate ``<config_dir>/carriers.yaml``."""
    path = Path(config_dir) / CARRIERS_CONFIG_FILENAME
    return _validate(CarriersConfig, load_yaml(path), path)


def load_competitors_config(config_dir: Path | str) -> CompetitorsConfig:
    """Load and validate ``<config_dir>/competitors.yaml``."""
    path = Path(config_dir) / COMPETITORS_CONFIG_FILENAME
    return _validate(CompetitorsConfig, load_yaml(path), path)


def load_corridors_config(config_dir: Path | str) -> CorridorsConfig:
    """Load and validate ``<config_dir>/corridors.yaml``."""
    path = Path(config_dir) / CORRIDORS_CONFIG_FILENAME
    return _validate(CorridorsConfig, load_yaml(path), path)


def load_economic_zones_config(config_dir: Path | str) -> EconomicZonesConfig:
    """Load and validate ``<config_dir>/economic_zones.yaml``."""
    path = Path(config_dir) / ECONOMIC_ZONES_CONFIG_FILENAME
    return _validate(EconomicZonesConfig, load_yaml(path), path)


def load_economic_indicators_config(config_dir: Path | str) -> EconomicIndicatorsConfig:
    """Load and validate ``<config_dir>/economic_indicators.yaml``."""
    path = Path(config_dir) / ECONOMIC_INDICATORS_CONFIG_FILENAME
    return _validate(EconomicIndicatorsConfig, load_yaml(path), path)


def load_entity_aliases_config(config_dir: Path | str) -> EntityAliasesConfig:
    """Load and validate ``<config_dir>/entity_aliases.yaml``."""
    path = Path(config_dir) / ENTITY_ALIASES_CONFIG_FILENAME
    return _validate(EntityAliasesConfig, load_yaml(path), path)


def load_materiality_config(config_dir: Path | str) -> MaterialityConfig:
    """Load and validate ``<config_dir>/materiality.yaml``."""
    path = Path(config_dir) / MATERIALITY_CONFIG_FILENAME
    return _validate(MaterialityConfig, load_yaml(path), path)


def load_monitoring_domains_config(config_dir: Path | str) -> MonitoringDomainsConfig:
    """Load and validate ``<config_dir>/monitoring_domains.yaml``."""
    path = Path(config_dir) / MONITORING_DOMAINS_CONFIG_FILENAME
    return _validate(MonitoringDomainsConfig, load_yaml(path), path)


def load_pricing_config(config_dir: Path | str) -> PricingConfig:
    """Load and validate ``<config_dir>/pricing.yaml``."""
    path = Path(config_dir) / PRICING_CONFIG_FILENAME
    return _validate(PricingConfig, load_yaml(path), path)
