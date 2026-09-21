# CLAUDE.md

Guidance for Claude Code working in this repository.

## What this is

Strategic intelligence monitoring for DP World GCC, producing Daily and Weekly digests.
The authoritative specification is **`docs/BUILD_BRIEF.md`** - read it before any
substantial change. Architecture and the phased plan: `docs/architecture.md`.
Decision history: `docs/decisions/`.

## Current state

**Milestone 0 (Repository Bootstrap) is complete. Milestone 1 (Data Contracts and Story
Ledger) is next and is not started.**

What exists: packaging, configuration foundation, logging foundation, test suite, CI.
What does not exist, by design: search, model providers, prompts, the Story Ledger,
domain models, digest generation. The project makes **no external API calls**.

## Working rules

Work **one milestone at a time**. Do not silently proceed into the next milestone.

For substantial tasks:

1. Read this file and the relevant sections of `docs/BUILD_BRIEF.md`.
2. Inspect existing code.
3. Enter plan mode and state which files will change.
4. Implement only the requested milestone.
5. Add or update tests.
6. Run all checks (below).
7. Inspect the diff.
8. Update documentation and add an ADR for any architectural decision.
9. Summarise completed work, unresolved issues and the next milestone.

Commit before starting the next milestone.

## Checks

All four must pass before any commit. CI runs exactly these.

```bash
ruff check .            # lint
ruff format --check .   # formatting
mypy                    # static types (strict mode)
pytest                  # tests + coverage
```

## Conventions

**Add structure at first real use.** Do not create empty packages or placeholder config
files for future milestones. `docs/architecture.md` records the intended end state; the
milestone that first implements a capability creates its package and config file.

**Configuration has two disjoint layers.** No key appears in both, so there is no
precedence chain:

- `config/*.yaml` - application behaviour. Version-controlled, non-secret. Typed by
  `daily_digest.config.schema`, loaded by `daily_digest.config.loader`.
- Environment / `.env` - credentials and deployment context, via
  `daily_digest.config.Settings`.

Config models are `extra="forbid"` and frozen: a typo fails loudly instead of silently
falling back to a default.

**Never store secrets in the repository.** `.env` is gitignored; `.env.example` carries
variable names only. In automation, credentials come from GitHub Secrets.

**Keep deterministic work in Python.** Models are for language interpretation,
classification, verification, reasoning and synthesis - not for anything ordinary code
handles (brief section 3).

**Do not build abstractions for hypothetical future requirements** (brief section 13).

**Structured handoffs between stages.** Pass validated Pydantic objects, not narrative
text. Validate model output before persisting it or passing it on (brief section 4.3).

**Provider neutrality.** Do not hard-code providers in application logic. Stage-to-model
assignment lives in `config/models.yaml` (brief section 4.1).

**For Anthropic API behaviour, consult current documentation** rather than remembered
syntax. The model identifiers in `config/models.yaml` are placeholders until Milestone 3.

## Logging

Use `daily_digest.logging_setup.get_logger(__name__)`. Call `configure_logging()` once at
an application entry point, never at import time. `text` format for local work, `json`
for automated runs.
