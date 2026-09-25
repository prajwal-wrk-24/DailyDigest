# ADR-0020: Economic Zones & Industrial Cities - a zone registry folded into the shared entity key, reserved place names, ownership by central development

- **Status:** Accepted (amended by ADR-0022)
- **Date:** 2026-09-24
- **Milestone:** 5.5

## Context

Economic Zones & Industrial Cities is the fifth monitoring domain (brief section 12, M5),
run through the shared pipeline (ADR-0014). The taxonomy, prompt and materiality are
ordinary configuration. Three things about the domain were architectural.

**Zones are entity-like, and their names collide with places.** One zone has several names
("KEZAD", "KEZAD Group", "Khalifa Economic Zones Abu Dhabi"; "SEZAD", "Special Economic Zone
at Duqm"). The obvious short names are also the names of ports, towns and plants: "Jebel
Ali" is a port as well as a free zone, and "Duqm" and "Sohar" are ports and towns. An
alias like that would fold a port story into a zone.

**Identity is compared in three places.** The historical shortlist, within-run
consolidation and the CREATE preflight (ADR-0019) each compare entities through a
configured key. Competitors fold through `CompetitorsConfig`; zones folded nowhere.

**Ownership is contested.** A zone article often also contains a law, a port project, a
rail link and a tenant.

## Decision

**A compact zone registry, `config/economic_zones.yaml`.** It has 20 entries: 7 UAE, 6
Saudi, 4 Oman, Qatar, Bahrain, and one secondary competitor (SCZONE). Each entry has:
- a canonical `name` and unambiguous `aliases`;
- `country`, and `operator` (informational only);
- `official_domains`, each verified with a live `site:` search and possibly empty;
- a `zone_type`;
- a one-line `reason`.

Zone authorities (MODON, ECZA, RCJY, OPAZ, QFZA) are entries too, because their launches
and expansions are the news. There are no tenants, parcels, boundaries, capacity figures
or ownership graph.

**Validation rejects ambiguity deterministically:**
- an alias that names two zones;
- an alias made only of generic zone words ("Free Zone", "Industrial City");
- any name in a top-level `reserved_names` list, which holds bare place names shared with
  a port, city or plant.

A sub-zone (ICAD, Ras Bufontas, Umm Alhoul) is never an alias of its parent. Tests pin that
no zone name is also a competitor or carrier. They also pin that a zone which is also a
mandatory source (Jafza, OPAZ) resolves to the same canonical name.

**Zones fold into the existing entity keys, after competitors.**
- `competitor_entity_key(competitors, zones)` (shortlist and evidence gatherer) and
  `consolidation_entity_key(..., zones=)` (consolidation and the preflight) resolve
  competitors first, then zones, then carriers and authorities where they already did.
  Anything else is casefolded.
- `EvidenceGatherer`, `build_verification_queries`, `CandidateExtractor` and the query
  builders take an optional `zones`.
- The primary-source query is aimed at a zone's first domain after carriers and
  competitors.
- A zone page is first-party unless it is a configured mandatory source, which keeps its
  own classification.
- Profiles with `zone_query_terms` get one name-and-alias query per zone.

The model's entity strings are never rewritten, and the model is never asked for a
canonical zone. An unconfigured zone is still extracted and compared by its name. One
shared zone is a reason to compare, never a match: a zone's other tenants are what the
verifier must rule out.

The zone key applies to every domain's run, as the competitor key already does. An alias
is an alias whoever is reading it. Deterministic regressions pin that, for each of the
four existing domains, all of the following are identical with and without zones:
- every verification-fixture shortlist;
- every verification query;
- the whole query set.

**Ownership follows the central development** (the ADR-0018 rule, extended):

| Domain | Owns, where a zone is involved |
|---|---|
| Government & Regulation | a law, decree or regulation, including SEZ legislation, zone tax or incentive rules set by law, foreign-ownership and customs rules |
| Competitors & Infrastructure | a berth, terminal or port concession, even beside a zone or inside a zone operator's group |
| Trade Corridors | a rail, road, sea-rail or multimodal link or service, even from a zone |
| Economic Zones & Industrial Cities | zone launch and expansion (including a new cluster inside a zone), tenant-serving zone infrastructure, material tenant investments and their start of operations, zone operators entering new markets, and a zone's own commercial incentive programmes |

The rule is stated in the new prompt, the type descriptions and the materiality guidance.
The other domains' prompts are not changed. A small, domain-neutral harness,
`extraction/routing.py`, checks it on a frozen fixture: each owner accepts its case, and
the Economic Zones extractor rejects the other three.

**A compact taxonomy typed by what changed for a zone's offer, never by sector or size:**
- `ZONE_LAUNCH`
- `ZONE_EXPANSION`
- `ZONE_INFRASTRUCTURE_MILESTONE`
- `ZONE_OPERATIONS_START`
- `TENANT_INVESTMENT`
- `ZONE_OPERATOR_EXPANSION`
- `ZONE_INCENTIVE_PROGRAMME`
- `OTHER_ZONE_DEVELOPMENT`, the fallback

An announcement and a start of operations are different types with different dates, so a
factory's lifecycle becomes UPDATE milestones on one story.

## Consequences

The domain is configuration plus one optional parameter (`zones`) on the functions that
already took `competitors`, one `QueryKind`, one profile field, and a 240-line routing
harness. The Shipping golden files are untouched.

Costs:

- **Two identity registries are consulted in a fixed order.** Competitors win, so a zone
  alias must never equal a competitor alias; a test pins it. A later domain with its own
  named entities will face the same choice. If it does, one shared key-builder is the
  place to consolidate, but not before a third registry exists.
- **The query set sits at the 30-query cap.** A 21st zone or a 7th theme trims a theme.
- **Tenants are not configured as zones.** Known company aliases are handled by the
  closeout amendment below. A tenant whose names are *not* listed is compared by its
  own spelling, as before.
- **Consolidation was tightened once.** The words of a shared identity's canonical name
  no longer count as further shared evidence (recorded in ADR-0019). This only removes
  evidence, and the frozen fixture still scores 24/24 with zero false merges.

## Alternatives considered

**Zones as `monitored_by` entries in `sources.yaml`.** Rejected. A source is something
swept every run. A zone is an identity with aliases, of which a handful have a newsroom
worth sweeping, and conflating the two would add 20 sweeps to the reserved budget.

**Merging zones into `competitors.yaml`.** Rejected. Competitors are port operators with a
competitor query per domain profile. Mixing zone authorities into them would change
Competitors & Infrastructure's query set and extraction context.

**A zone key applied only in the Economic Zones domain's runs.** Rejected. Identity does not
depend on who is reading, and the regressions show no existing domain moves.

**Asking the model for a canonical zone, embeddings, or fuzzy matching.** Rejected, for the
reasons in ADR-0017 and ADR-0019: unauditable, non-reproducible and a new cost per
comparison.

**Separate types for anchor and minor tenants, or per sector.** Rejected. Size is a
materiality judgement for the verifier, and sector belongs in the headline and entities.

## Amendment: tenant lifecycle and known entity aliases (M5.5 closeout)

**Context.** A material tenant investment must stay one story from announcement through
construction, completion, operations and later expansion. A story keeps the entity
strings it was created with; `mutations._update` appends milestones and never rewrites
entities. So a later stage reported under another name for the same company ("SABIC AN"
for "SABIC Agri-Nutrients") shared no identity with the story. The M5.5 shadow run showed
it also escaped consolidation and the CREATE preflight.

**Decision.** A third identity registry, `config/entity_aliases.yaml`
(`EntityAliasesConfig`). It is folded into the two existing key builders after
competitors and zones:
- `competitor_entity_key(competitors, zones, aliases)`;
- `consolidation_entity_key(..., aliases=)`.

Rather than a new shared builder, each takes one more optional argument; that is still
the smallest change.

Each group is a company in no other registry, with:
- a canonical name;
- exact aliases;
- at least one `https://` evidence URL establishing the names (SABIC AN: the company's own
  2023 annual report);
- a reason.

Constraints:
- `ambiguous_names` ("SABIC", "AN") may never be aliases;
- matching is exact casefold only, never by prefix, initials or similarity;
- aliases are never inferred from text and never supplied by a model;
- tests enforce that no listed name belongs to another registry;
- it holds no sectors, zones, projects or ownership, and is not a company database.

**No new event types and no schema change.** `TENANT_INVESTMENT` plus the story's
milestones represents the lifecycle unambiguously:
- `canonical_title` and `event_date` keep what was announced;
- each later stage is an UPDATE milestone with its own `occurred_on`, description,
  decision and sources;
- `current_summary` is the latest known stage.

Later stages may be extracted as `ZONE_INFRASTRUCTURE_MILESTONE` or
`ZONE_OPERATIONS_START`. The tenant identity, not the type, links them to the story.

**Consequences.**
- A listed alias preserves continuity in the shortlist, within-run consolidation and the
  preflight.
- An unlisted variant still behaves as today, as a conservative miss. Growing the list is
  a person's decision, with evidence.
- Two consolidation tightenings (ADR-0019) keep one tenant's different projects, and
  similarly named companies, apart.
- The preflight still refuses one tenant's two same-zone, same-day CREATEs for review.
  That is by design: it never merges them.

**Alternatives rejected:**
- inferring aliases from "Full Name (ABBR)" text or initials, which is fuzzy abbreviation
  matching and would resolve ambiguous abbreviations;
- aliases supplied by the verifier, which is model identity resolution;
- writing new entity strings onto the story at UPDATE, which is unverified identity
  accumulating in canonical state;
- a tenant database.

## Amendment: known "Name (Alias)" forms (M5.6.1)

ADR-0022 lets a zone or known entity written "Name (Alias)" resolve, but only when both
parts are already configured names of the same entry. This is consistent with the
rejection above: nothing is inferred from the parenthesis. "Full Name (ABBR)" resolves
only when ABBR is already listed, and an ambiguous or reserved name never resolves.
