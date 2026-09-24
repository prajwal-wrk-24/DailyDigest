# ADR-0020: Economic Zones & Industrial Cities - a zone registry folded into the shared entity key, reserved place names, ownership by central development

- **Status:** Accepted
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
- **Tenants are not configured.** "SABIC AN" and "Sabic Agri-Nutrients" are two
  entities. When two copies of one tenant investment share no configured identity,
  neither consolidation nor the preflight links them (the M5.5 shadow run showed the
  shape). This is accepted: a tenant database is out of scope, and ADR-0019 requires a
  shared identity before either layer acts.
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
