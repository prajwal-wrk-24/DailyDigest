"""``config/pricing.yaml``: the schema, the loader, and the entries the repository ships."""

import dataclasses
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from daily_digest.config import ConfigError, load_models_config, load_pricing_config
from daily_digest.config.schema import PricingConfig
from daily_digest.shadow.orchestrator import config_fingerprint
from daily_digest.shadow.pipeline import load_registries
from tests.factories_telemetry import request_price, token_price

REPO = Path(__file__).resolve().parent.parent
SHORT_LIMIT = 272_000


def entry(**changes: Any) -> dict[str, Any]:
    return token_price() | changes


def build(*entries: dict[str, Any]) -> PricingConfig:
    return PricingConfig.model_validate({"prices": list(entries)})


class TestTheSchema:
    def test_rates_are_decimals_read_from_quoted_strings(self) -> None:
        config = build(entry())
        rates = config.prices[0].bands[0].tokens
        assert rates.input_per_million == Decimal("2.00")
        assert isinstance(rates.output_per_million, Decimal)

    @pytest.mark.parametrize("bad", [2.5, 2, True])
    def test_a_yaml_number_is_not_a_rate(self, bad: object) -> None:
        bands = [{"name": "s", "tokens": {"input_per_million": bad, "output_per_million": "1"}}]
        with pytest.raises(ValidationError, match="quoted decimal string"):
            build(entry(bands=bands))

    def test_a_rate_is_not_negative_or_infinite(self) -> None:
        for bad in ("-1", "NaN", "Infinity"):
            bands = [{"name": "s", "tokens": {"input_per_million": bad, "output_per_million": "1"}}]
            with pytest.raises(ValidationError):
                build(entry(bands=bands))

    def test_an_entry_cites_an_https_source(self) -> None:
        with pytest.raises(ValidationError, match="https"):
            build(entry(source="http://example.test"))

    def test_an_entry_is_per_token_or_per_request_not_both_or_neither(self) -> None:
        with pytest.raises(ValidationError, match="not both or neither"):
            build(entry(requests={"per_thousand_requests": "5"}))
        with pytest.raises(ValidationError, match="not both or neither"):
            build(entry(bands=[]))

    def test_band_names_are_unique_and_slugs(self) -> None:
        tokens = {"input_per_million": "1", "output_per_million": "1"}
        with pytest.raises(ValidationError, match="unique"):
            build(entry(bands=[{"name": "a", "tokens": tokens}, {"name": "a", "tokens": tokens}]))
        with pytest.raises(ValidationError, match="slug"):
            build(entry(bands=[{"name": "Short Band", "tokens": tokens}]))

    def test_only_the_last_band_is_open_ended_and_limits_increase(self) -> None:
        tokens = {"input_per_million": "1", "output_per_million": "1"}
        open_first = [
            {"name": "a", "tokens": tokens},
            {"name": "b", "max_input_tokens": 9, "tokens": tokens},
        ]
        with pytest.raises(ValidationError, match="last band"):
            build(entry(bands=open_first))
        backwards = [
            {"name": "a", "max_input_tokens": 9, "tokens": tokens},
            {"name": "b", "max_input_tokens": 5, "tokens": tokens},
        ]
        with pytest.raises(ValidationError, match="increase"):
            build(entry(bands=backwards))

    def test_a_provider_is_a_slug_and_a_product_is_not_blank(self) -> None:
        with pytest.raises(ValidationError, match="slug"):
            build(entry(provider="OpenAI"))
        with pytest.raises(ValidationError, match="blank"):
            build(entry(product=" "))
        with pytest.raises(ValidationError, match="blank"):
            build(entry(service_tier=""))

    def test_two_entries_may_not_share_a_key(self) -> None:
        with pytest.raises(ValidationError, match="share"):
            build(entry(), entry())

    def test_an_unknown_key_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            build(entry(price="2.00"))

    def test_the_entry_in_force_is_the_latest_not_after_the_day(self) -> None:
        config = build(entry(effective_from="2026-01-01"), entry(effective_from="2026-06-01"))
        found = config.entry_for("openai", "gpt-6-sol", "default", date(2026, 7, 1))
        assert found is not None and found.effective_from == date(2026, 6, 1)
        assert config.entry_for("openai", "gpt-6-sol", "default", date(2025, 12, 31)) is None
        assert config.entry_for("openai", "gpt-6-sol", None, date(2026, 7, 1)) is None


class TestTheLoader:
    def test_a_file_loads(self, tmp_path: Path) -> None:
        (tmp_path / "pricing.yaml").write_text(
            yaml.safe_dump({"prices": [request_price()]}), encoding="utf-8"
        )
        assert load_pricing_config(tmp_path).prices[0].provider == "brave"

    def test_a_missing_file_is_a_config_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not found"):
            load_pricing_config(tmp_path)

    def test_a_bad_file_names_the_field(self, tmp_path: Path) -> None:
        (tmp_path / "pricing.yaml").write_text("prices:\n  - provider: openai\n", encoding="utf-8")
        with pytest.raises(ConfigError, match=r"prices\.0"):
            load_pricing_config(tmp_path)

    def test_a_yaml_number_for_a_rate_is_refused_end_to_end(self, tmp_path: Path) -> None:
        raw = yaml.safe_dump({"prices": [request_price()]}).replace("'5.00'", "5.00")
        (tmp_path / "pricing.yaml").write_text(raw, encoding="utf-8")
        with pytest.raises(ConfigError, match="quoted decimal string"):
            load_pricing_config(tmp_path)


class TestPricingIsNotACoreDependency:
    """Telemetry is non-authoritative (ADR-0032): its price list is never needed to run."""

    def config_without_pricing(self, tmp_path: Path) -> Path:
        copy = tmp_path / "config"
        shutil.copytree(REPO / "config", copy)
        (copy / "pricing.yaml").unlink()
        return copy

    def test_the_core_registries_load_without_a_pricing_file(self, tmp_path: Path) -> None:
        registries = load_registries(self.config_without_pricing(tmp_path))

        assert not hasattr(registries, "pricing")
        assert {f.name for f in dataclasses.fields(registries)} == {
            "app",
            "carriers",
            "corridors",
            "competitors",
            "zones",
            "aliases",
            "event_types",
            "materiality",
            "sources",
            "domains",
            "indicators",
            "models",
        }

    def test_a_malformed_pricing_file_does_not_stop_the_core_registries(
        self, tmp_path: Path
    ) -> None:
        copy = self.config_without_pricing(tmp_path)
        (copy / "pricing.yaml").write_text("prices: [not, a, price]\n", encoding="utf-8")

        assert load_registries(copy).app is not None
        with pytest.raises(ConfigError, match="prices"):  # asking for the prices is strict
            load_pricing_config(copy)

    def test_pricing_yaml_is_part_of_the_config_fingerprint_by_design(self, tmp_path: Path) -> None:
        """The fingerprint hashes every ``config/*.yaml`` as bytes and parses none, so a price
        edit changes the fingerprint recorded on later runs, and a missing or malformed file
        cannot stop a run. Nothing compares fingerprints."""
        copy = self.config_without_pricing(tmp_path)
        prompts = REPO / "prompts"
        absent = config_fingerprint(copy, prompts)

        (copy / "pricing.yaml").write_text("prices: []\n", encoding="utf-8")
        present = config_fingerprint(copy, prompts)
        (copy / "pricing.yaml").write_text("prices: [broken\n", encoding="utf-8")
        broken = config_fingerprint(copy, prompts)

        assert len({absent, present, broken}) == 3


class TestTheShippedFile:
    @pytest.fixture
    def config(self) -> PricingConfig:
        return load_pricing_config(REPO / "config")

    def test_every_openai_model_the_pipeline_configures_is_priced_at_standard(
        self, config: PricingConfig
    ) -> None:
        models = {s.model for s in load_models_config(REPO / "config").stages.values()}
        today = date(2026, 12, 31)
        for model in sorted(models):
            found = config.entry_for("openai", model, "default", today)
            assert found is not None, f"{model} has no standard-tier price"
            assert found.source.startswith("https://") and found.bands

    def test_the_short_and_long_bands_split_at_the_documented_threshold(
        self, config: PricingConfig
    ) -> None:
        for model in ("gpt-6-sol", "gpt-6-luna"):
            found = config.entry_for("openai", model, "default", date(2026, 12, 31))
            assert found is not None
            assert [(b.name, b.max_input_tokens) for b in found.bands] == [
                ("short", SHORT_LIMIT),
                ("long", None),
            ]

    def test_the_rates_are_the_recorded_standard_list_prices(self, config: PricingConfig) -> None:
        def rates(model: str, band: int) -> tuple[Decimal, ...]:
            found = config.entry_for("openai", model, "default", date(2026, 12, 31))
            assert found is not None
            t = found.bands[band].tokens
            assert t.cached_input_per_million is not None and t.cache_write_per_million is not None
            return (
                t.input_per_million,
                t.cached_input_per_million,
                t.cache_write_per_million,
                t.output_per_million,
            )

        d = Decimal
        assert rates("gpt-6-sol", 0) == (d("2.00"), d("0.20"), d("2.50"), d("10.00"))
        assert rates("gpt-6-sol", 1) == (d("4.00"), d("0.40"), d("5.00"), d("15.00"))
        assert rates("gpt-6-luna", 0) == (d("0.10"), d("0.01"), d("0.125"), d("0.50"))
        assert rates("gpt-6-luna", 1) == (d("0.20"), d("0.02"), d("0.25"), d("0.75"))

    def test_brave_search_is_priced_per_request_without_credits(
        self, config: PricingConfig
    ) -> None:
        found = config.entry_for("brave", "web_search", None, date(2026, 12, 31))
        assert found is not None and found.requests is not None
        assert found.requests.per_thousand_requests == Decimal("5.00")
        assert "free credit is not" in (found.note or "")

    def test_flex_is_listed_only_for_the_one_model_that_may_use_it(
        self, config: PricingConfig
    ) -> None:
        listed = {(p.product, p.service_tier) for p in config.prices if p.provider == "openai"}
        assert listed == {
            ("gpt-6-sol", "default"),
            ("gpt-6-sol", "flex"),
            ("gpt-6-luna", "default"),
        }
