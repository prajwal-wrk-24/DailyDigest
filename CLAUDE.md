# CLAUDE.md

Guidance for Claude Code working in this repository.

## What this is

Strategic intelligence monitoring for DP World GCC, producing Daily and Weekly digests.
The authoritative specification is **`docs/BUILD_BRIEF.md`** - read it before any
substantial change. Architecture and the phased plan: `docs/architecture.md`.
Decision history: `docs/decisions/`.

## Current state

**Milestone 2 (Search and Collection) is complete. Milestone 3 (Candidate Extraction)
is next and is not started.**

What exists: packaging, configuration, logging, the `daily_digest.models` data
contracts, the JSONL Story Ledger, the search provider abstraction with a Brave adapter,
and Shipping & Maritime collection. What does not exist, by design: model providers,
prompts, extraction, verification logic, digest generation.

**The test suite makes no external API calls** and must stay that way.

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

**Two state vocabularies, never interchangeable.** `VerificationDecision`
(NEW/UPDATE/DUPLICATE/STALE/MONITOR/REJECT) describes incoming evidence. `StoryStatus`
(ACTIVE/MONITORING/CLOSED) describes a persisted development. Story status is set
explicitly; never infer it from a candidate decision. See `docs/architecture.md` section
6.2.

**Canonical ids are minted by application code**, never supplied by a model. Use the
`new_*_id()` helpers in `daily_digest.models.identifiers`.

**Event types are configuration, not an enum.** Models validate the shape; membership is
checked against `config/event_types.yaml` at the boundary holding the registry.

**Collection output is transient, and never reaches the ledger.** Search results are
not stored; the ledger holds only developments verification judged worth tracking.
`daily_digest.collection` must not import `daily_digest.ledger` - a test enforces this
against the import graph. "Reportable" and "worth tracking" are separate questions, both
for verification to answer. See `docs/architecture.md` section 6.1a and ADR-0008.

**Never call a live API from a test.** Provider tests use `httpx.MockTransport`; an
autouse fixture blocks real transports, and the one live test is marked `integration`
and deselected by default. Credentials are read from the environment at the point of
use, never from YAML.

**The Story Ledger.** `state/story_ledger.jsonl` is canonical version-controlled state
(ADR-0005). Never hand-edit it, and never add a public API that writes the file
directly - all mutation goes through `StoryLedger` operations, which preserve history
and write atomically. **Tests must use `tmp_path`**; a session fixture fails the run if
the canonical ledger is modified. Nothing secret may ever be written into a story.

**For Anthropic API behaviour, consult current documentation** rather than remembered
syntax. The model identifiers in `config/models.yaml` are placeholders until Milestone 3.

## Logging

Use `daily_digest.logging_setup.get_logger(__name__)`. Call `configure_logging()` once at
an application entry point, never at import time. `text` format for local work, `json`
for automated runs.
