# ADR-0014: Monitoring domains share one pipeline, configured per domain

- **Status:** Accepted
- **Date:** 2026-09-23
- **Milestone:** 5 (Government & Regulation)

## Context

Milestones 2-4 built one pipeline: Brave collection, `gpt-6-luna` extraction, a
deterministic shortlist, Brave verification evidence, `gpt-6-sol` verification, semantic
validation and a deterministic mutation plan. All of it was wired for Shipping &
Maritime. Milestone 5 adds domains one at a time, and the brief says each domain gets its
own configuration, prompt and evaluation, not its own framework (section 12, M5).

Adding Government & Regulation showed what was really domain-specific and what only had a
domain-specific name:

- `ShippingCollector`, `ShippingExtractor` and `ShippingVerifier` contained nothing
  specific to shipping. The one exception was that the collector built the Shipping query
  set itself.
- The extractor loaded a fixed prompt file with a fixed geography list, and offered the
  model the whole taxonomy. It substituted the first fallback type in the file.
- The verifier loaded a prompt titled "Shipping & Maritime verification" and a flat
  materiality file, and labelled the guidance "(Shipping & Maritime)".
- `sources.yaml` was one list, and the Shipping query builder swept all of it.
- The primary-source verification query could only target a carrier's domain.

The unit a run is scoped to had no name either. "Shipping & Maritime" is not an
`IntelligenceDomain`: its candidates are classified into two of them, `OCEAN_CARRIERS` and
`FREIGHT_SHIPPING_MARKETS`.

## Decision

**We name the run unit a monitoring domain.** `MonitoringDomain` is a closed enum
(`SHIPPING_MARITIME`, `GOVERNMENT_REGULATION`) in `models/enums.py`. It is an enum because
code branches on it: `build_domain_queries` builds Shipping's set from carriers and
corridors and every other domain's set from configuration. It is kept separate from
`IntelligenceDomain`, which still classifies events. Government & Regulation maps to
exactly one intelligence domain, and Shipping maps to two.

**Everything else about a domain is configuration:**

| What | Where |
|---|---|
| Label, intelligence domains offered, extraction prompt file, priority geographies, and (for configuration-only query sets) source-sweep terms and thematic queries | `config/monitoring_domains.yaml` (new) |
| Mandatory sources a domain checks | `config/sources.yaml`, per source `monitored_by: [...]`; `aliases` name the authority |
| Materiality guidance, plus an optional `source_hierarchy` | `config/materiality.yaml`, keyed by monitoring domain |
| Event types | `config/event_types.yaml`, unchanged in shape; a domain is offered the types of its intelligence domains |

**The pipeline classes take the domain's configuration and are renamed:** `Collector`,
`CandidateExtractor` and `CandidateVerifier`.

- `Collector.collect(queries, *, sources, scoped)` receives the plan from the caller.
- `CandidateExtractor` receives the domain profile. It narrows the taxonomy with
  `EventTypesConfig.for_domains`, so each domain's own fallback is the one substituted.
- `CandidateVerifier` receives the domain's guidance and label.

The verifier prompt becomes `prompts/verification.md`, shared by every domain. Its only
changes are domain-neutral wording: "companies, authorities" where it said "carriers",
and "the text of a rule itself" plus "a supplied source hierarchy" in the evidence-strength
rule. Domain-specific guidance reaches the verifier as configuration, not prompt text.

**Mandatory checks are reserved in the query budget.** `build_configured_queries` issues
every mandatory-source sweep first and trims only thematic queries to fit
`max_queries_per_run`. If the sweeps alone exceed the cap, it raises `QueryBudgetError`
instead of quietly dropping a mandatory check. A run covers one domain, so the per-run
cap is the per-domain cap (brief section 15). It rises from 25 to 30 so that Government
& Regulation's 20 sweeps and 10 themes fit. Shipping still issues 19.

**The primary-source verification query can target an authority.** After carriers, an
entity matching a configured source's name or alias aims one `site:` query at that
source's domain. Carriers are checked first, so Shipping queries do not move.

**The event-type registry allows at most one fallback per intelligence domain.** A test
asserts that each monitoring domain's subset has exactly one.

## Consequences

Adding a domain is now mostly configuration: a profile, sources tagged with the domain, a
materiality section, event types, a prompt and fixtures. The code branches on the domain
in exactly one place, which is query construction.

Shipping & Maritime's model inputs are provably unchanged. Golden files captured from the
Milestone 4.1 code before any change pin four things: the Shipping query set, the
extraction input and structured-output schema, the extraction prompt's hash, and the
verifier input. Two Shipping-visible changes remain, each deliberate:

1. **The shared verifier prompt's wording.** It was re-evaluated against the Milestone 4
   baseline rather than assumed neutral, and that re-evaluation mattered. A first version
   also added a sentence saying the domain's materiality is supplied, and a multi-date
   rule. A controlled check (three runs per prompt on the affected case) showed that
   version consistently flipped one Shipping tracking decision. Both additions were
   removed as the single correction. They were redundant: the context names the
   guidance, and each Government & Regulation type's description states its date. See
   `docs/evaluations/milestone_5_government_regulation_verification.md`.
2. **Classification of newly configured official domains.** A Shipping search result from
   a domain Milestone 5 configured (for example `mawani.gov.sa`) is now classified as the
   TIER_1 source it is, instead of as unclassified.

The costs:

- **The config layout is asymmetric.** Shipping's query set is still built in Python from
  carriers, corridors and fixed themes. Other domains' sets are configuration only. Moving
  Shipping's themes into YAML would be mechanical, but it would change Milestone 2 code
  that nothing needs changed.
- **Three class renames touched many tests.** The renames were mechanical, and the
  alternative was a regulatory verifier named `ShippingVerifier`.
- **`materiality.yaml` changed shape.** Anything that read the flat lists must now name a
  domain. Only the verifier and its entry points did.
- **Shipping's own builder still trims mandatory sweeps last in its order.** The real
  configuration never reaches its cap, and changing it would alter Shipping behaviour
  outside this milestone. It is recorded as a follow-up.

## Alternatives considered

**A separate Government & Regulation pipeline or package.** Ruled out by the brief and by
this milestone's instructions. It would also duplicate every safety property Milestone 4
tested, including the import-graph isolation, fail-don't-coerce validation and
deterministic mutation.

**Key everything by `IntelligenceDomain`.** Shipping would need its materiality, sources
and prompt duplicated across two intelligence domains, or an arbitrary choice between
them. The run unit and the event classification are genuinely different things.

**A configuration-only domain registry with no enum.** Query construction still has to
branch on "is this Shipping", and branching on a free string would lose the loader's
check that every domain the code knows about is configured.

**A separate per-domain query cap.** It would duplicate `max_queries_per_run` and create a
precedence question for no benefit while a run covers exactly one domain.
