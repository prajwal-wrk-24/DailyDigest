# ADR-0010: OpenAI model provider over hand-rolled `httpx`, not the official SDK

- **Status:** Accepted
- **Date:** 2026-09-23
- **Milestone:** 3

## Context

Milestone 3 needs the first model call: OpenAI's Responses API, using Structured
Outputs so candidate extraction is schema-constrained rather than free-form JSON
prompting. Two questions had to be settled together, because they constrain each other:
what makes the HTTP call, and how the model-provider abstraction stays as minimal as
`SearchProvider` already is.

The obvious choice for calling OpenAI is the official `openai` Python package - it is
actively maintained, documents the Responses API and Structured Outputs directly, and is
what "use the current official OpenAI API documentation" points a reader toward. But
ADR-0007 already weighed exactly this trade-off for Brave and chose to hand-roll:
`httpx.MockTransport` lets a test script the entire HTTP layer with no extra test
dependency, which is what keeps the suite fast, deterministic and free. Adding the
`openai` package would be the same test story only if its client accepts an injected
`httpx.Client`, and even then it is a real dependency addition on top of Milestone 2's
already-budget-breaking `httpx`.

There is a second, more specific problem: OpenAI Structured Outputs' `strict: true` mode
has real requirements a hand-built JSON schema must satisfy - `additionalProperties:
false` throughout, and every key listed in `required` regardless of nullability - and
getting these wrong silently produces a rejected request, not an obviously-wrong one.
This is normally the argument *for* the SDK, which handles the transformation from a
Pydantic model automatically.

## Decision

**Hand-roll the call over `httpx`, consistent with Brave, and rely on a specific
Pydantic construction rather than the SDK's schema transformation.**

The wire shape was confirmed by cross-referencing the current API reference against the
`openai-python` SDK's own typed source files on GitHub (`ResponseFormatTextJSONSchemaConfigParam`,
`ResponseUsage`, `Response`) rather than relying only on summarised documentation, which
proved unreliable in places during this research (one fetched summary invented a
non-existent "httpx2" package name for the SDK's own HTTP dependency - a strong signal to
verify against primary source files, not summaries, for anything load-bearing). The
confirmed shape: POST `https://api.openai.com/v1/responses` with `model`, `instructions`,
`input`, and `text.format = {"type": "json_schema", "name", "schema", "strict": true}`;
usage at `response.usage.{input_tokens,output_tokens}` and
`input_tokens_details.cached_tokens`; a refusal as a `{"type": "refusal", "refusal": ...}`
content item alongside the normal `{"type": "output_text", "text": ...}` one.

**The strict-mode schema requirement is satisfied by construction, not post-processing.**
Verified directly in this environment: a Pydantic model with `extra="forbid"` and no
field defaults - every field `X | None` where absence is meaningful, never `X | None =
None` - already produces `additionalProperties: false` throughout and every key in
`required` regardless of nullability. `ExtractionOutcome` (extraction/schema.py) is built
this way specifically so it needs no schema surgery, and the one dynamic patch it *does*
need - constraining `event_type` to the currently configured taxonomy, which cannot be a
static enum - is one targeted, directly tested function
(`schema_for_event_types`), not a general transformation layer reinventing what the SDK
would otherwise do.

**`ModelProvider.generate()` accepts an optional `json_schema` override**, defaulting to
`response_model.model_json_schema()` when absent. This is what lets extraction supply its
patched schema while the interface stays generic - nothing about `ModelProvider` itself
knows about event types or any other caller's configuration.

**`OpenAIProvider` reuses `daily_digest.providers.errors` unchanged**, matching Brave:
401/403 → auth, 429 → rate limit honouring `Retry-After`, 5xx → transient, unparseable
body or a refusal → response error, none retried except rate-limit and transient. A
second, model-specific error hierarchy would be pure duplication for failure modes that
mean exactly the same thing regardless of which HTTP API produced them.

## Consequences

Every OpenAI provider test runs against `MockTransport`, identically to Brave, with the
same autouse fixture and `integration` marker already enforcing "CI makes no external API
calls." No new test infrastructure was needed for a second provider - which is itself
evidence the original ADR-0007 abstraction was sized correctly.

Reusing the shared error hierarchy means the extraction layer (and anything using
`ModelProvider` later) already knows how to handle a model-provider failure: it is the
same handling collection already has for a search-provider failure.

The costs, stated plainly:

- **No SDK convenience.** Retries, typed response objects, and the SDK's own
  battle-tested strict-mode schema transformation are all reimplemented, in miniature,
  by this project. The schema-transformation risk in particular is real: it is mitigated
  here by *designing the schema class to need no transformation* rather than by writing
  one, which is a narrower and more auditable guarantee, but it depends on every future
  model-facing schema following the same discipline (no field defaults, `extra="forbid"`)
  - a schema that violates it would silently fail strict-mode validation without an
  obvious local cause.
- **Wire-shape fidelity is un-verified against the real API in this session.** The
  request format was cross-checked against typed source rather than executed against a
  live endpoint from this sandbox (egress to `platform.openai.com` is policy-blocked
  here, and this was not retried per that policy - see the environment's own guidance on
  organisation-denied hosts). The live evaluation and smoke-test runs (this milestone's
  completion steps) are the actual first execution against the real API.
- **A second hand-rolled HTTP client to maintain.** Brave's and OpenAI's providers are
  now two near-identical implementations of request construction, retry/backoff and
  error classification. Deliberately not factored into a shared base at two occurrences
  - see "Alternatives considered."

## Alternatives considered

**The official `openai` package**, with a custom `http_client=httpx.Client(...)` for
tests. Would gain the SDK's schema transformation and typed responses. Rejected: it is a
fifth-plus runtime dependency with its own transitive tree, for a call this project can
construct directly once the wire shape is known, and Brave's precedent (ADR-0007) already
settled this exact trade-off in favour of hand-rolling for the first search provider - a
second stage using a different rule without a new reason would be inconsistent for no
gain.

**A shared retry/backoff helper between `BraveSearchProvider` and `OpenAIProvider`.**
Would remove real duplication. Deferred: this is exactly the "abstraction for a third
provider" the brief warns against building before it is needed, and the duplicated logic
is small (roughly ten lines) and now proven twice - if a third provider needs it, that is
the point to extract it, not before.

**Dynamic Pydantic model construction (`pydantic.create_model`) to inject the event-type
enum directly into the class**, instead of patching the generated JSON schema. Verified
feasible in this environment. Rejected in favour of the schema patch: it would mean two
different `ExtractionOutcome`-shaped classes existing depending on configuration, which
complicates every place that imports the type directly (tests, mypy), for a benefit -
avoiding one small, well-tested dict-patching function - that does not justify the
added indirection.
