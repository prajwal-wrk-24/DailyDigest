# DailyDigest

Strategic intelligence monitoring for **DP World GCC**.

The system monitors the external environment across ports and terminals, economic
zones, logistics, marine services, ocean shipping, trade corridors, government policy,
macroeconomics, freight markets and commercially relevant geopolitics. It distinguishes
genuinely new developments from updates to known developments, rejects recycled
coverage, maintains persistent event history, and produces separate **Daily** and
**Weekly** Strategic Intelligence Digests.

The authoritative specification is [`docs/BUILD_BRIEF.md`](docs/BUILD_BRIEF.md).
Architecture and the phased plan are in [`docs/architecture.md`](docs/architecture.md).

## Status

| | |
|---|---|
| **Current milestone** | **0 - Repository Bootstrap (complete)** |
| **Next milestone** | 1 - Data Contracts and Story Ledger |

Milestone 0 is the engineering foundation only. There is **no** search, model-provider
or digest functionality yet, and the project makes **no external API calls**.

## Quickstart

Requires Python 3.12.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### Checks

All four must pass before any commit:

```bash
ruff check .            # lint
ruff format --check .   # formatting
mypy                    # static types (strict)
pytest                  # tests + coverage
```

### Configuration

```bash
cp .env.example .env    # then fill in locally; .env is gitignored
```

Two layers, with **no overlapping keys**:

- **`config/*.yaml`** - application behaviour. Version-controlled, never secret.
- **Environment / `.env`** - credentials and deployment context.

```python
from daily_digest.config import Settings, load_app_config, load_models_config
from daily_digest.logging_setup import configure_logging

settings = Settings()
app_config = load_app_config(settings.config_dir)
configure_logging(app_config.logging.level, app_config.logging.format)
```

## Layout

```text
config/                 Application configuration (app.yaml, models.yaml)
docs/                   Build brief, architecture, decision records
src/daily_digest/       Application package
  config/               Typed YAML schemas, loader, environment settings
  logging_setup.py      Logging foundation (text and JSON formats)
tests/                  Test suite
.github/workflows/      CI (lint, format, types, tests)
```

Packages and configuration files are created by the milestone that first needs them
rather than scaffolded in advance. The intended end-state structure is documented in
[`docs/architecture.md`](docs/architecture.md).
