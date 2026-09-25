# ADR-0021: Logistics - one competitor registry scoped by domain, brand-division identity, ownership by central development, Marine Services excluded

- **Status:** Accepted (amended by ADR-0022)
- **Date:** 2026-09-24
- **Milestone:** 5.6

## Context

Logistics is the sixth monitoring domain (brief section 12, M5), run through the shared
pipeline (ADR-0014). The prompt, taxonomy and materiality are ordinary configuration.
Four things about the domain were architectural.

**Logistics is company-led, and the companies already half-exist in registries.**
- Its news is what named providers do: facilities, contracts, acquisitions, market entry.
  It therefore needs the name-and-alias queries, verified official domains and
  deterministic identity that competitors (ADR-0017) and zones (ADR-0020) have.
- Two logistics competitors, AD Ports Group and Asyad Group, were already
  `competitors.yaml` entries as port operators.
- Maersk and CMA CGM are carriers.
- ADR-0020 warned that a further registry would face the ordering question, and named one
  shared key builder as the place to consolidate "but not before a third registry exists".
  `entity_aliases.yaml` is that third registry.

**Logistics companies have divisions and separately branded subsidiaries.** "DHL", "DHL
Supply Chain" and "DHL Express" are one company to a reader. CEVA Logistics (CMA CGM),
Noatum (AD Ports Group) and Schenker (now DSV) trade under their own brands.

**Ownership is contested.** Carriers run logistics businesses, port groups run warehouses,
zones build warehousing, and corridors move freight.

**Marine Services is in the brief's list** (section 5) but is explicitly out of the
current roadmap.

## Decision

**One company-identity registry, scoped by domain, like corridors (ADR-0018).**
- Logistics providers are entries in `config/competitors.yaml`, not a fourth registry.
- `Competitor` gains a required `monitored_by`, which decides which domains' runs search
  for a company:
  - the 13 port operators keep `[COMPETITORS_INFRASTRUCTURE]`;
  - AD Ports Group and Asyad Group add `LOGISTICS`;
  - seven providers are `[LOGISTICS]` only: DHL Group, Kuehne+Nagel, DSV, CEVA Logistics,
    Aramex, Agility Global and Gulf Warehousing Company.
- `CompetitorsConfig.for_domain` narrows **query construction only**. `build_domain_queries`
  applies it for a profile with `competitor_query_terms`.
- Identity stays global. The canonical key uses the whole registry in every domain's run,
  as the zone key does, because an alias is an alias whoever is reading.
  `competitor_entity_key` and `consolidation_entity_key` did not change.

**Aliases carry evidence.**
- `Competitor` gains `alias_evidence`: `https://` first-party sources, the discipline of
  `entity_aliases.yaml`.
- Every entry added from M5.6 on cites one for each alias; the M5.3 entries predate this.
- Matching stays exact casefold. There is no parsing of "Name (Alias)" strings, no
  prefixes and no similarity.

**Brand-division identity rule:**
- A division that trades under the group's own brand is the group: DHL Supply Chain, DHL
  Global Forwarding and DHL Express are DHL Group; Agility Logistics Parks is Agility
  Global.
- A separately branded subsidiary is its own company and never an alias: CEVA, Noatum,
  Schenker, Menzies, and Aramex (under ADQ).
- "CEVA" alone is never an alias, because it names other companies too.

Every official domain was verified with a Brave `site:` search. The following are
recorded in the file and not configured:
- GXO: no GCC footprint;
- DB Schenker: part of DSV;
- Maersk and CMA CGM: carriers already;
- Al-Futtaim Logistics: no verifiable domain;
- digital-freight platforms: not shown to be material;
- GAC and Milaha: mostly marine services;
- DP World: the principal.

**Ownership follows the central development, not the company** (the ADR-0018/0020 rule,
extended):

| Domain | Owns, where logistics is involved |
|---|---|
| Shipping & Maritime | a carrier's ocean service, rotation, port calls, vessels, surcharges or capacity |
| Trade Corridors | a new corridor-level rail, road-rail, sea-rail or multimodal link or service, border flow, route substitution |
| Competitors & Infrastructure | a terminal, berth, concession, port acquisition, terminal automation, dry port |
| Economic Zones | a zone's launch, expansion or zone-built warehousing; a non-logistics company's plant in a zone |
| Government & Regulation | a logistics law, licensing rule or government incentive |
| **Logistics** | a logistics provider's facility (including one inside a zone), contract logistics and forwarding, a customer's outsourcing contract, a logistics acquisition or JV, market entry, a new service line, material automation |

So Maersk's new service is Shipping, while its contract-logistics warehouse or a forwarder
it buys is Logistics. The rule is stated in the prompt, the type descriptions and the
materiality. No other domain's prompt or taxonomy changed.

**Marine Services is excluded, not routed.**
- There are no Marine Services types, queries or domain.
- The Logistics prompt and materiality reject towage, pilotage, ship agency, bunkering,
  vessel repair, offshore vessels, marine engineering, dredging and harbour craft, unless
  the central development is clearly logistics.
- `extraction/routing.py` accepts `owner: null` for a development no configured domain
  monitors, so the fixture can require Logistics to reject a towage contract without a
  Marine Services domain existing.

**A compact taxonomy typed by what changed for a logistics business, never by sector or
size:**
- `LOGISTICS_FACILITY_PROJECT`
- `LOGISTICS_FACILITY_OPENING`
- `LOGISTICS_CONTRACT`
- `LOGISTICS_ACQUISITION`
- `LOGISTICS_PARTNERSHIP`
- `LOGISTICS_MARKET_EXPANSION`
- `LOGISTICS_AUTOMATION`
- `OTHER_LOGISTICS_DEVELOPMENT`, the fallback

Precedence is acquisition > contract > facility > market expansion. A facility's or a
deal's later stages are UPDATE milestones on one story, with no new type or schema, as in
the M5.5 tenant lifecycle.

## Consequences

The domain is configuration plus two optional competitor fields, one `for_domain`, one
narrowing line in `build_domain_queries` and an optional routing owner. The consolidation
and preflight rules did not change. A before/after snapshot of every existing domain's
deterministic model inputs was identical, and the Shipping golden files are untouched.

Costs:

- **`competitors.yaml` now mixes port operators and logistics providers.** This is
  deliberate. Each entry's `monitored_by` says who searches for it. A test pins that
  Competitors & Infrastructure still sees exactly its 13, in order.
- **First-party classification is global.** A page from `dhl.com` is now TIER_1 in any
  domain's run. The snapshot showed that no existing fixture page moved. The M5.5 zone
  domains have the same property.
- **The Economic Zones overlap remains.** EZ's unchanged `TENANT_INVESTMENT` still names a
  logistics or distribution centre in a zone. A provider's zone facility can be seen by
  both domains, and the shared ledger makes the second sighting an UPDATE or DUPLICATE
  (fixture case lgv-13). Narrowing EZ's description would change EZ's behaviour and needs
  its own evaluation.
- **Exact matching leaves combined strings unresolved.** An extracted "Gulf Warehousing
  Company (GWC Group)" matches nothing. The M5.6 live smoke showed the consequence:
  - the copy got no primary-source evidence query and was judged NEW where its twin was
    STALE;
  - listing GWC's own group names fixed the common form;
  - the combined form is a cross-domain question left for a decision. *Decided in
    ADR-0022 (M5.6.1): it resolves because both parts are GWC's names.*

## Alternatives considered

**A separate `config/logistics_competitors.yaml`.** Rejected. It would be a fourth
identity registry: another ordered fold in both key builders, another cross-registry
uniqueness test, and AD Ports Group and Asyad Group in two files. That is the duplication
ADR-0020 anticipated.

**Logistics companies in `entity_aliases.yaml`.** Rejected. That file is exact aliases for
companies in no other registry. It has no queries or official domains, and it is not a
company database. Giving it those would make it one.

**One shared key builder over every registry, now.** Deferred. Folding logistics into
`competitors.yaml` means the order question does not grow. Refactoring both key builders
would touch every domain's identity path for no behaviour change.

**A `MARINE_SERVICES` monitoring domain to receive the rejected case.** Rejected by the
milestone's scope. `owner: null` in the routing fixture expresses "nobody owns this" with
no domain.

**Division aliases resolved by prefix ("DHL *") or by a model.** Rejected, for the reasons
in ADR-0017 and ADR-0020: unauditable, and a prefix would fold any unrelated company whose
name happens to begin with a brand. Every division alias is listed and cited.
