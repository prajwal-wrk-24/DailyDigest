# ADR-0011: The extraction boundary, and two contract corrections it required

- **Status:** Accepted
- **Date:** 2026-09-23
- **Milestone:** 3

## Context

Milestone 3 is the first stage to reason about content rather than only retrieve or
persist it, which makes its boundary the most important thing to get right: extraction
must decide relevance and content, and nothing else - not novelty, not duplication, not
materiality, not Story Ledger fit (brief section 6; this milestone's own instructions 3
and 8). Building it also exposed two places where the Milestone 1/2 contracts, written
before any real search result had been extracted from, did not quite fit reality.

## Decision

### The boundary: two schemas, not one

`ExtractionOutcome` (what the model is asked to decide) is a deliberately separate,
narrower type from `CandidateEvent` (the application's stage-handoff contract). The
model is never asked for `candidate_id` (application-minted, never a model job),
`intelligence_domain` (derived from the resolved event type's configured domain, not a
second independent judgement), `publication_date` (already known from the `SearchResult`
and given to the model only as context), or `sources` / `collection_method` (assembled
deterministically). Narrowing what is asked removes whole categories of possible
self-contradiction rather than validating them away after the fact.

`ShippingExtractor` runs every `ExtractionOutcome` through two more checks before it
becomes a candidate: `event_type` against the configured registry (substituting the
taxonomy's configured fallback, marking `used_fallback_event_type`, per instruction 7 -
see the `EventTypeDefinition.is_fallback` addition below), and the full assembled object
through ordinary `CandidateEvent` Pydantic validation (instruction 10's second stage). A
`ValidationError` here - a blank headline on an otherwise "is_candidate" decision, for
instance - is caught per-result and reported as a schema failure; it never aborts the
batch, mirroring `ShippingCollector`'s existing resilience policy for a failing query.

**Extraction never imports `daily_digest.ledger`**, enforced by the same `ast`-based
import-graph test collection already has (ADR-0008), extended to this package. Whether a
candidate is worth tracking is Milestone 4's decision, made with the ledger in view -
extraction cannot reach it even by accident.

**A registry-driven fallback, not a hardcoded id.** `EventTypeDefinition` gains
`is_fallback: bool = False`; `event_types.yaml` marks `OTHER_SHIPPING_EVENT` with it;
`EventTypesConfig.fallback()` returns the marked definition. Instruction 7's "the
configured fallback type if one exists" is a registry property precisely so renaming or
reorganising the taxonomy at Milestone 5 cannot silently break the substitution path.

### Two contract corrections, found while wiring extraction to real data

**`CandidateEvent.publication_date` becomes optional (`date | None = None`).** It was
required. But `Source.publication_date` - and therefore every `SearchResult`'s - is
already optional, and Brave's own code documents it as "frequently absent." A required
field one stage downstream of an optional one would force extraction to either invent a
publication date or silently drop every result Brave didn't timestamp, purely to satisfy
the schema - directly against this milestone's instruction 5 ("optional or unknown
information should remain absent/null") and the standing rule that publication date and
retrieval time must never be conflated. This is the same category of fix Milestone 2
made twice already (`SourceCoverage.error` → `failure_reason`,
`ProviderUsage.model` → optional): small, additive, low-risk, found by building the next
stage rather than guessed at in advance.

**`ProviderUsage` gains `cached_tokens: int = 0` and `model_calls: int = 0`.** Instruction
11 asks for cached tokens where a provider reports them. `model_calls` is new because
reusing `search_requests` - a field named for, and populated by, the collection stage -
to also mean "model completions requested" would be a misleading overload the first time
someone reads a `ProviderUsage` record without also knowing which stage produced it. Both
default to zero and are additive; no Milestone 2 usage record changes shape or meaning.

### Cost estimation stays isolated and honest about what is unknown

`StageModelConfig` gains two optional fields, `input_price_per_million_tokens` and
`output_price_per_million_tokens`. One pure function, `estimate_cost_usd`, multiplies
configured rates by actual token counts and returns `0.0` when either rate is unset -
brief section 15's "do not scatter token prices throughout application code," applied as
narrowly as possible. `gpt-6-luna`'s real per-token pricing is not published anywhere this
project can verify, so `config/models.yaml` leaves both fields unset rather than
recording an invented number: `estimated_cost_usd` correctly reports zero until real
pricing is entered, which is a one-line configuration change, not a code change.

## Consequences

The two-schema split means a future prompt or model change can only ever affect what
`ExtractionOutcome` looks like - it cannot, even by a bug, cause a candidate to appear
with a fabricated `candidate_id` or a duplicated `sources` list, because those fields are
structurally unreachable from the model's output.

The registry-driven fallback and the two-stage validation together mean the event-type
taxonomy can grow at Milestone 5 without touching extraction's Python code at all - only
`config/event_types.yaml` changes.

Correcting `CandidateEvent.publication_date` now, before any `CandidateEvent` has ever
been persisted anywhere, costs nothing: no migration, no reinterpretation of stored data.
Making the same correction after Milestone 4 started reading `CandidateEvent.publication_date`
as a guaranteed-present field would have cost considerably more.

The costs, stated plainly:

- **A schema failure and a "genuinely no candidate" decision are visible in different
  places** (`ExtractionError` versus a decision with `is_candidate=False`), which is
  correct but means a caller has to check both to get a complete picture of one batch -
  `ExtractionRunResult` groups them for exactly this reason.
- **The fallback substitution is silent to the model.** The model is never told its
  choice was overridden; only `used_fallback_event_type` on the resulting decision
  records it. Repeated fallback use is a taxonomy-expansion signal (instruction 7) that
  requires a human to notice it in the run artefacts - nothing here surfaces it
  proactively yet.
- **`CandidateEvent.publication_date` being optional pushes an old assumption forward.**
  Any code written against `CandidateEvent` from here on must handle its absence
  explicitly; Milestone 4's verification logic is the first real test of that.

## Alternatives considered

**Reuse `CandidateEvent` directly as the model-facing schema**, with application code
overwriting the fields the model must not control after the fact. Rejected: it means the
model's structured-output schema literally contains fields like `candidate_id` and
`sources` that must be sent to OpenAI but then discarded, which is confusing to read,
wasteful of tokens, and offers no defence if a future change forgets to overwrite one of
them before use.

**Ask the model to also name `intelligence_domain` directly**, independent of
`event_type`. Rejected: `config/event_types.yaml` already maps every event type to
exactly one domain, so asking twice invites the two answers to disagree, with no
principled way to resolve the conflict other than trusting one of them anyway.

**Leave `CandidateEvent.publication_date` required, and default it to `retrieved_at.date()`
when the source has none.** Considered and rejected specifically because it is the exact
conflation `Source.retrieved_at`'s own docstring warns against ("Never conflate with
publication_date") - substituting one for the other as a fallback is still substituting
it.
