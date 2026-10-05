# ADR-0002: Python tooling and dependencies

- **Status:** Accepted
- **Date:** 2026-09-21
- **Milestone:** 0

## Context

The brief specifies Python 3.12, Pydantic and pytest, and requires that "lint/check
commands work" (section 12, Milestone 0) and that Claude Code runs static checks before
committing (section 13). It does not name specific lint, format or type-checking tools.

The brief also warns against unnecessary abstraction and, in section 15, against
uncontrolled complexity generally. Every dependency added now is one that later
milestones inherit.

## Decision

We will use:

- **Python 3.12**, pinned `>=3.12,<3.13`, with a `src/` layout.
- **hatchling** as the build backend.
- **ruff** for both linting and formatting, replacing black, isort and flake8.
- **mypy in strict mode** as the static check required by section 13.
- **pytest** with **pytest-cov**.

Runtime dependencies are limited to three: `pydantic` (typed contracts, mandated by
sections 4.3 and 11), `pydantic-settings` (typed environment loading) and `pyyaml`
(reading `config/*.yaml`, mandated by section 9).

Logging uses the standard library only. No `structlog` or equivalent.

## Consequences

One tool covers lint and format, so there is a single configuration block, one cache,
and no possibility of black and isort disagreeing. CI runs four commands.

Strict mypy from the first commit is materially cheaper than retrofitting types once the
domain models, providers and orchestration code exist. The cost is friction now: strict
mode rejects untyped definitions and implicit `Any`, so later milestones must annotate
provider adapters and third-party boundaries properly rather than deferring.

The `src/` layout means the package must be installed (`pip install -e ".[dev]"`) before
tests run - tests cannot accidentally import from the working tree. This is deliberate:
`tests/test_package.py` asserts the installed distribution version, so a broken package
build fails the suite rather than passing silently.

Standard-library logging costs roughly sixty lines for a JSON formatter, against a
dependency that every later milestone would carry.

## Alternatives considered

**black + isort + flake8.** The established combination, but three tools and three
configurations for what ruff does in one, and considerably slower.

**No type checker, or mypy in non-strict mode.** Cheaper today. Rejected because
section 13 requires static checks, and because non-strict mode permits exactly the
untyped model-output boundaries that section 4.3 is trying to eliminate.

**setuptools.** Works, but needs more configuration for a `src/` layout than hatchling.

**structlog.** Better ergonomics for structured logging, but not enough better to
justify a runtime dependency for the formatting this project needs.

## Amendment (V2 runtime, ADR-0031): the runtime dependency count

The sentence "Runtime dependencies are limited to three" no longer describes the
project:
- ADR-0007 added `httpx` as a fourth runtime dependency;
- ADR-0031 authorises `psycopg` 3 as a fifth, for V2's PostgreSQL runtime store only.

It is added to `pyproject.toml` when V2 implementation begins, not before. It was added
in the V2 foundation as `psycopg[binary]>=3.2` (synchronous, no pool); why that form, and
the alternative if the bundled libpq becomes a concern, are in
[`docs/operations/database.md`](../operations/database.md). It brings no
ORM and no migration framework: migrations are ordered SQL files run by a small
project-owned runner. The principle stands: every runtime dependency needs an ADR that
justifies it.
