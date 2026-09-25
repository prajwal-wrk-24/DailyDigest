# ADR-0018: Trade Corridors - one corridor registry scoped by domain, deterministic corridor identity, ownership by central development

- **Status:** Accepted (amended by ADR-0022)
- **Date:** 2026-09-24
- **Milestone:** 5.4

## Context

Trade Corridors is the fourth monitoring domain (brief section 12, M5), run through the
shared pipeline (ADR-0014). Three things about it were architectural rather than
taxonomic.

**`config/corridors.yaml` was already shared.** Shipping & Maritime builds one lane query
per corridor from it, and *every* domain's extraction input lists "Configured trade
corridors: …". The Shipping golden input pins that line. Adding Trade Corridors'
corridors to the file as it was would have changed the model inputs of Shipping,
Government & Regulation and Competitors & Infrastructure, and Shipping's query set.

**Corridors are entity-like.** One corridor has several names: "Middle Corridor",
"Trans-Caspian International Transport Route" and "TITR", or the Development Road's
several spellings. The shortlist compared the `corridors` field by exact casefolded
string, so two names for one corridor were two corridors.

**Ownership was ambiguous.** A rail link, a port and a carrier service can all appear in
one article. In Milestone 5.3 an Etihad Rail / AD Ports port-to-inland rail service fell
into Competitors & Infrastructure's fallback type, because no domain owned it.

## Decision

**One registry, scoped by `monitored_by`.** Each corridor carries:
- a canonical `name` and unambiguous `aliases`;
- `geographies` and `modes`;
- a one-line `reason`;
- `monitored_by`: the monitoring domains whose runs use it, the same pattern as
  `sources.yaml`.

`terms` stays as Shipping's lane vocabulary, and is required for a corridor that
Shipping monitors.

`CorridorsConfig.for_domain` narrows the registry:
- `build_domain_queries` uses it, so Shipping searches only its own lanes;
- every extraction entry point uses it, so each domain's model sees only its own
  corridors.

The three maritime lanes keep exactly the domains they had. The eight Trade Corridors
corridors are monitored by Trade Corridors alone. A test drives each domain through the
real extraction entry point and checks the corridor line it sends.

**Corridor identity is deterministic, resolved at comparison time.**
- `CorridorsConfig.canonical_key` maps a name or alias to the casefolded canonical name.
  "Name (ACRONYM)" resolves when every part that names a corridor names the same one.
  *Superseded by ADR-0022: both parts must name the same corridor.*
  Anything else is casefolded, exactly as before.
- `shortlist_stories` takes a `corridor_key` alongside the `entity_key` from ADR-0017,
  and `EvidenceGatherer` builds it from the configured corridors.
- The model is never asked for a canonical corridor. It names corridors as the source
  does, and stored strings are never rewritten.
- An unconfigured corridor is still extracted under its own name.
- Validation rejects an alias that would name two corridors.

A shared corridor is a reason to compare, never a match, as with shared operators. The
maritime lanes have no aliases, so Shipping's corridor comparisons are unchanged; a test
pins that every existing fixture's shortlist is identical with and without the key.

**Ownership follows the central development, not the companies involved.**

| Domain | Owns |
|---|---|
| Shipping & Maritime | carrier services, port calls, vessel deployment, surcharges, maritime routing and maritime disruption |
| Competitors & Infrastructure | a port or terminal's concessions, ownership, construction, berths and capacity |
| Government & Regulation | national customs procedures, tariffs, trade agreements (FTA/CEPA), sanctions and law |
| Trade Corridors | multimodal and route-level connectivity: corridor agreements, route infrastructure milestones, corridor service launches, corridor capacity and transit time, border and customs facilitation tied to corridor movement, land, rail and border disruption, and route realignment |

The rule is stated in the Trade Corridors prompt and type descriptions, and in its
materiality guidance: a port development on its own is Competitors & Infrastructure's,
even at a corridor node. The other domains' prompts are **not** changed, because moving
their ownership needs their own re-evaluation.

**A compact taxonomy typed by what changed for the movement of goods,** with the date
fixed by the type:
- `CORRIDOR_AGREEMENT`
- `CORRIDOR_INFRASTRUCTURE_MILESTONE`
- `CORRIDOR_SERVICE_LAUNCH`
- `CORRIDOR_CAPACITY_CHANGE`
- `BORDER_CUSTOMS_FACILITATION`
- `CORRIDOR_DISRUPTION`
- `ROUTE_REALIGNMENT`
- `OTHER_TRADE_CORRIDOR_DEVELOPMENT`, the fallback

Dropped from the suggested list:
- `CORRIDOR_LAUNCH` and `MULTIMODAL_LINK_LAUNCH` are a service launch or an agreement,
  by stage.
- `RAIL_LINK_MILESTONE`, `ROAD_LINK_MILESTONE` and `INFRASTRUCTURE_MILESTONE` are one
  milestone type, because mode belongs in the headline.
- `CORRIDOR_EXPANSION`, `CORRIDOR_SERVICE_CHANGE` and `TRANSIT_TIME_CHANGE` are one
  capacity-change type.
- `BORDER_FACILITATION_CHANGE` and `CUSTOMS_FACILITATION_CHANGE` are one type.
- `OPERATING_AGREEMENT` is an agreement.

## Consequences

Adding the domain was configuration plus three small, optional, domain-neutral
parameters:
- `corridor_query_terms` on the profile, giving one name-and-alias query per corridor;
- `corridors` on `build_configured_queries` and `EvidenceGatherer`;
- `corridor_key` on the shortlist.

Each defaults to the previous behaviour. The Shipping golden files are untouched.

The costs:

- **Callers must pass `corridors.for_domain(domain)` to the extractor.** A caller that
  passed the full registry would widen another domain's context. A test covers the
  extraction evaluate entry point for all four domains. The smoke and shadow commands
  follow the same one-line pattern.
- **The registry is curated.** A missing corridor is still extracted, but it is compared
  by exact name. Four rail and corridor bodies were added as sources, each verified with
  a live `site:` search. No Iraq Development Road source was added, because no official
  domain could be verified.
- **Competitors & Infrastructure still extracts port-to-inland rail services into its
  fallback** when they appear in its own runs. The boundary is written down, but that
  domain's prompt was not changed.
- **A new faster service is both a service launch and a capacity change.** This was
  recorded as taxonomy ambiguity in the baseline, not resolved.

## Alternatives considered

**A separate `trade_corridors.yaml`.** Rejected. It would give two files describing the
same corridors, with the Red Sea-Suez lane in one and the land bridges bypassing it in
the other. A later domain would then have to choose between them.

**Giving every domain the full corridor list.** Rejected. It would change Shipping,
Government & Regulation and Competitors & Infrastructure model inputs, which is a
behaviour change needing re-evaluation of all three for no benefit to them.

**Asking the model for a canonical corridor, or rewriting its corridor strings.**
Rejected, for the same reasons as competitor identity in ADR-0017.

**A route graph of nodes, legs and crossings.** Rejected. The brief rules out graph and
routing engines at this stage. A compact identity registry answers the question the
shortlist asks.

**Tightening the Competitors & Infrastructure prompt to exclude rail services.**
Deferred. It is a Competitors behaviour change that needs its own evaluation against its
baseline.

## Amendment: "Name (ACRONYM)" (M5.6.1)

ADR-0022 replaced the corridor-specific "Name (ACRONYM)" split with the rule every
identity registry shares. "Name (ACRONYM)" now resolves only when **both** parts name the
same corridor. Before, one known part was enough, so "Unconfigured wording (TITR)"
resolved to the Middle Corridor. It no longer does. Every form seen in real runs still
resolves, and no fixture input moved.
