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
| **Current milestone** | **1 - Data Contracts and Story Ledger (complete)** |
| **Next milestone** | 2 - Search and Collection |

The typed data contracts and the Story Ledger exist. There is **no** search,
model-provider or digest functionality yet, and the project makes **no external API
calls**.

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

## The Story Ledger

`state/story_ledger.jsonl` is the system's memory and is **version-controlled**, so a
fresh clone starts with the known state of every tracked development rather than an
empty slate (see [ADR-0005](docs/decisions/0005-canonical-story-ledger-persistence.md)).
Everything else under `state/` is transient and gitignored.

Never edit it by hand. All changes go through explicit ledger operations, which maintain
history and write the file atomically:

```python
from daily_digest.config import load_event_types_config
from daily_digest.ledger import StoryLedger, default_ledger_path

ledger = StoryLedger(
    default_ledger_path("state"),
    event_types=load_event_types_config("config"),
)

ledger.create_story(story)  # canonical id must be unique
ledger.append_milestone(story.event_id, milestone)  # history is append-only
ledger.update_state(story.event_id, summary="Revised.")  # status unchanged unless asked
ledger.add_sources(story.event_id, sources)  # deduplicated on URL

# The query verification uses to find a candidate's story:
ledger.search(
    entity="Example Carrier",
    event_type="SERVICE_LAUNCH",
    event_date_from=date(2026, 1, 1),
    event_date_to=date(2026, 1, 31),
)
```

Tests must never write to the canonical ledger; use `tmp_path`.

## Layout

```text
config/                 app.yaml, models.yaml, event_types.yaml
state/                  story_ledger.jsonl - canonical, version-controlled
docs/                   Build brief, architecture, decision records
src/daily_digest/       Application package
  config/               Typed YAML schemas, loader, environment settings
  models/               Pydantic data contracts, enums, identifiers
  ledger/               Story Ledger persistence and queries
  logging_setup.py      Logging foundation (text and JSON formats)
tests/                  Test suite
.github/workflows/      CI (lint, format, types, tests)
```

Packages and configuration files are created by the milestone that first needs them
rather than scaffolded in advance. The intended end-state structure is documented in
[`docs/architecture.md`](docs/architecture.md).
