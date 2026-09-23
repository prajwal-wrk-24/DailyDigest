# ADR-0013: Verification is separated from ledger mutation, and V1 is OpenAI-only

- **Status:** Accepted
- **Date:** 2026-09-23
- **Milestone:** 4

## Context

Milestone 4 is the first stage whose output changes canonical, version-controlled state. It
is also the stage most exposed to a model's judgement. Those two facts together decide the
shape of the whole thing: the question is not only "is the verdict right?" but "what can a
wrong verdict actually do?"

Three sub-decisions followed, each recorded below.

## Decision

### 1. The model judges; the application persists

The verifier returns a `VerificationOutcome`. It never writes, and it cannot: a
`LedgerMutationPlan` (`NONE` / `CREATE` / `UPDATE`) is **derived deterministically** from
the validated verdict by pure application logic, and applying one goes only through
existing `StoryLedger` operations.

Two properties fall out of that separation, and both are worth the extra object:

- A plan can be built, inspected, written to run artefacts and asserted against in tests
  **without a ledger existing at all**. Evaluation and smoke runs exercise the entire
  decision path while touching nothing persistent.
- The blast radius of a wrong verdict is bounded by a mapping we control. A model that
  answers DUPLICATE cannot create a story however it fills the other fields, because
  DUPLICATE maps to `NONE` in Python.

Ledger access is confined to `mutations.py` (the only writer) and the `smoke.py` entry
point (which reads to shortlist against, and writes only to a scratch directory named
explicitly on the command line). An import-graph test enforces the confinement, extending
the isolation tests that already protect collection and extraction (ADR-0008, ADR-0011).

`should_track` - not the verification decision alone - gates creation. The ledger holds
developments worth following over time, not every candidate and not every article, so a NEW
development that is worth reporting once and will never develop further is reported and
never persisted.

### 2. Semantic validation fails; it does not coerce

Structured Outputs settles the *shape* of an answer. A separate pure function,
`semantic_conflicts`, settles whether the answer is *coherent* - DUPLICATE cannot be
report-eligible, UPDATE needs both a supplied story id and a material change, REJECT cannot
be tracked, and so on.

A contradiction gets **one bounded repair attempt** over the same evidence with the broken
rules stated, and is then recorded as a failure. It is never rewritten into something valid.
Silently flipping `report_eligible` to false would make a systematically confused verifier
score as accurate, and the evaluation would never see the problem.

These rules live in a pure function rather than in `VerifiedEvent`'s validator on purpose.
A contradictory judgement must be a *scoreable, repairable* outcome; an object that cannot
be constructed would surface as a schema-plumbing error and would be filed against the
wrong gate. Only the structural invariant - which decisions may carry a canonical id at all
- stays on the model, because that one must hold for every instance however it was built.

### 3. V1 uses OpenAI for both model stages, through one provider

`candidate_extraction` runs `gpt-6-luna`; `verification` runs `gpt-6-sol` at
`reasoning_effort: high`. The split is by value, not preference: extraction is high-volume
and comparatively mechanical, verification is lower-volume and higher-consequence, and only
the latter configures reasoning effort.

Both are served by the **same** `OpenAIProvider` class, one instance per stage. They differ
only in the configured model and effort, so a second provider class would be duplication.
The generalisation needed was one optional constructor argument and one optional request
field.

Deliberately **not** built: a second provider implementation, provider discovery, dynamic
registration, model routing, automatic escalation, fallback providers. The
provider-neutral interfaces from ADR-0007 and ADR-0010 remain, so another provider stays
possible - but provider neutrality is an architectural option, not an obligation to
maintain implementations nothing calls. Anthropic integration waits for evaluation evidence
that asks for it.

`reasoning_effort` sits on the shared `StageModelConfig` as an optional string. It is
mildly provider-flavoured, which is the cost; a stage whose provider has no such concept
leaves it unset and it is omitted from the request entirely.

`ProviderUsage` gains `reasoning_tokens` alongside `reasoning_effort`. At high effort most
of a call's output budget can be reasoning, and a cost report that cannot see that is
misleading rather than merely incomplete.

## Consequences

Persistence safety is testable as a property rather than hoped for: the deterministic tests
establish that DUPLICATE, STALE and REJECT never mutate, that an untracked NEW creates
nothing, that a tracked NEW creates exactly one story, that UPDATE modifies the matched
story instead of adding another, and that milestone and source history survive.

The mutation vocabulary is deliberately minimal. One known limitation: a second publisher
confirming an already-tracked story is DUPLICATE, which maps to `NONE`, so its URL is not
added to the story's source history. Adding an `ADD_SOURCES` action would fix that, and is
left for when the provenance is actually wanted rather than added speculatively.
