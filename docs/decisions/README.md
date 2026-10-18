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
| [0008](0008-collection-output-is-transient.md) | Collection output is transient | Accepted (extended by ADR-0009) |
| [0009](0009-not-attempted-coverage-status.md) | `NOT_ATTEMPTED` for deliberately scoped runs | Accepted |
| [0010](0010-openai-provider-hand-rolled-httpx.md) | OpenAI model provider over hand-rolled `httpx` | Accepted |
| [0011](0011-extraction-boundary-and-schema-corrections.md) | Extraction boundary and two contract corrections | Accepted |
| [0012](0012-optional-occurrence-dates.md) | An occurrence date may be unknown | Accepted |
| [0013](0013-verification-separated-from-mutation.md) | Verification separated from ledger mutation; V1 is OpenAI-only | Accepted |
| [0014](0014-monitoring-domains-share-one-pipeline.md) | Monitoring domains share one pipeline, configured per domain | Accepted |
| [0015](0015-government-regulation-taxonomy-by-kind-of-action.md) | Government & Regulation events typed by the kind of government action | Accepted |
| [0016](0016-exa-shadow-search-provider.md) | Exa as a second, shadow-only search provider | Accepted |
| [0017](0017-competitors-infrastructure-ports-terminals.md) | Competitors & Infrastructure: ports and terminals typed by kind of development, deterministic competitor identity | Accepted |
| [0018](0018-trade-corridors-corridor-registry.md) | Trade Corridors: one corridor registry scoped by domain, deterministic corridor identity, ownership by central development | Accepted |
| [0019](0019-within-run-duplicate-protection.md) | Within-run duplicate protection: canonical URLs before extraction, deterministic consolidation after it, CREATE-collision preflight before persistence | Accepted |
| [0020](0020-economic-zones-zone-registry.md) | Economic Zones & Industrial Cities: a zone registry folded into the shared entity key, reserved place names, ownership by central development | Accepted |
| [0021](0021-logistics-one-competitor-registry.md) | Logistics: one competitor registry scoped by domain, brand-division identity, ownership by central development, Marine Services excluded | Accepted |
| [0022](0022-known-name-alias-display-form.md) | Known "Name (Alias)" display forms resolve only when both parts name the same registry entry | Accepted |
| [0023](0023-v1-scope-freeze-after-macro-trade-releases.md) | V1 scope freezes after the Macroeconomic & Trade Release Tracker; digests are next | Accepted |
| [0024](0024-macro-trade-release-tracker.md) | Macroeconomic & Trade Releases: one story per indicator and reference period, typed release facts, a curated registry | Accepted |
| [0025](0025-daily-digest-verified-packet-writer-renderer.md) | The Daily Digest is written from a deterministic verified packet by a bounded writer, then validated and rendered by Python | Accepted |
| [0026](0026-monitor-is-an-evidentiary-state-not-a-reporting-verdict.md) | Verification status and reporting eligibility are orthogonal; a credible developing signal may be reported | Accepted |
| [0027](0027-weekly-digest-story-centric-aggregation.md) | The Weekly Digest aggregates verified developments by story, from the ledger, never from Daily Digests | Accepted |
| [0028](0028-objective-system-validation-before-subjective-review.md) | M8 validates system correctness objectively; subjective product review is M9's | Accepted |
| [0029](0029-shadow-state-on-a-git-branch-with-durable-run-records.md) | Shadow state lives on a dedicated Git branch, with durable run records and fail-safe sequencing | Accepted |
| [0030](0030-model-assisted-duplicate-adjudication-and-backstop-preflight.md) | A cheap model adjudicates the ambiguous duplicate tail; the CREATE-collision preflight becomes a backstop | Accepted |
| [0031](0031-v2-postgresql-vps-runtime-persistence.md) | V2 runtime persistence moves to PostgreSQL on a VPS, behind two seams, without changing the intelligence pipeline | Accepted |
| [0032](0032-provider-call-telemetry-and-cost-accounting.md) | Provider call telemetry and cost accounting: one non-authoritative row per actual external request, estimated cost from versioned configuration with a stored price snapshot | Accepted |
| [0033](0033-flex-service-tier-for-verification.md) | An optional Flex service tier for the verification stage, with a single confirmed-capacity fallback to Standard | Accepted |
