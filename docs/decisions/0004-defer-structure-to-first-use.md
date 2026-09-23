# ADR-0004: Defer structure to first use

- **Status:** Accepted
- **Date:** 2026-09-21
- **Milestone:** 0

## Context

The brief specifies a target repository structure of nine subpackages under
`src/daily_digest/` (section 10) and ten configuration files under `config/`
(section 9). At Milestone 0 only configuration and logging have any responsibility, and
only two configuration files have content that can be written honestly - the rest
describe capabilities that Milestones 1 through 8 introduce.

The brief also says to keep initial configuration content "small and deliberate"
(section 9) and not to create abstractions for possible future requirements
(section 13). Creating the full tree now would satisfy section 10 literally while
working against both.

## Decision

We will treat the structures in sections 9 and 10 as the **intended end state, not a
Milestone 0 deliverable**. A package or configuration file is created by the milestone
that gives it a real implementation.

Milestone 0 therefore creates `src/daily_digest/{config,logging_setup}`, `config/app.yaml`
and `config/models.yaml`, and nothing else. The full end-state package tree and
configuration set are documented in `docs/architecture.md` with the milestone that
introduces each, satisfying the "repository structure is documented" acceptance
criterion.

Runtime directories `state/`, `runs/` and `digests/` are gitignored and created by the
code that first writes to them.

## Consequences

The repository stays small enough to read in full, and every file present has a reason
to exist. Coverage numbers describe real code rather than being diluted by empty
`__init__.py` files. There is no empty `providers/` package inviting a speculative
interface before Milestone 2 knows what it needs.

The target architecture remains visible - in prose, in one place, with the milestone
mapping that the bare directory tree could not convey anyway.

The cost is that the on-disk tree does not match brief section 10 until Milestone 8, so
a reader comparing the two will find a discrepancy. `docs/architecture.md` and this ADR
exist to explain it. There is also a standing obligation: each milestone must update the
architecture document's tables as it fills them in, or the documented end state drifts
from reality.

## Alternatives considered

**Create all nine packages with empty `__init__.py` files.** Matches section 10 on disk
from day one. Rejected: nine files with no behaviour, reported as uncovered, that invite
imports of things not yet designed.

**Create all ten configuration files as stubs.** Matches section 9 on disk. Rejected:
eight of them would be guesses about later milestones' needs, written before the code
that reads them exists, and near-certain to be rewritten. Stub configuration that no
loader validates is also actively misleading - it looks like a contract and is not.
