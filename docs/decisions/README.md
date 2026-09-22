# Architecture Decision Records

Each ADR captures one architecturally significant decision: the context that forced it,
what was decided, and what it costs. They are a log, not a specification - the current
design lives in [`../architecture.md`](../architecture.md).

## Conventions

- Files are named `NNNN-short-title.md`, numbered sequentially from `0001`.
- Copy [`0000-template.md`](0000-template.md) to start a new record.
- **ADRs are immutable once accepted.** To change a decision, write a new ADR that
  supersedes the old one, and mark the old one `Superseded by ADR-NNNN`.
- Status is one of `Proposed`, `Accepted`, `Superseded by ADR-NNNN`, or `Deprecated`.

## Index

| ADR | Title | Status |
|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Accepted |
| [0002](0002-python-tooling-and-dependencies.md) | Python tooling and dependencies | Accepted |
| [0003](0003-configuration-and-secrets-split.md) | Configuration and secrets split | Accepted |
| [0004](0004-defer-structure-to-first-use.md) | Defer structure to first use | Accepted |
| [0005](0005-canonical-story-ledger-persistence.md) | Canonical Story Ledger persistence | Accepted |
| [0006](0006-identifier-strategy.md) | Sortable canonical identifiers | Accepted |
| [0007](0007-http-client-and-provider-abstraction.md) | HTTP client and the search provider abstraction | Accepted |
| [0008](0008-collection-output-is-transient.md) | Collection output is transient | Accepted |
