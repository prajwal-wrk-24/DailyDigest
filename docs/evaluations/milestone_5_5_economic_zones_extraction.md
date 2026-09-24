# Milestone 5.5 - Economic Zones & Industrial Cities extraction baseline

This is the extraction and cross-domain routing baseline for the Economic Zones &
Industrial Cities monitoring domain. Every gate passed on the first run, so no calibration
was needed. Raw run output lives in the gitignored `evals/results/` and is not an archive;
this page is the record. Judge later changes to the prompt, taxonomy, zone configuration
or model against these numbers.

## Configuration

| | |
|---|---|
| Model | `gpt-6-luna` (OpenAI Responses API, through the shared `OpenAIProvider`); no reasoning effort configured for this stage |
| Extractor | the shared `CandidateExtractor`, with the Economic Zones profile, `corridors.for_domain(ECONOMIC_ZONES_INDUSTRIAL_CITIES)` (the three maritime lanes) and `config/economic_zones.yaml` for first-party classification |
| Fixture | `evals/cases/economic_zones_extraction_v1.jsonl`, version 1: 24 cases (15 candidates, 9 not) |
| Routing fixture | `evals/cases/economic_zones_routing_v1.jsonl`, version 1: 4 cases, 7 checks |
| Prompt | `prompts/economic_zones_industrial_cities_extraction.md`, as committed in `cc63f80` |
| Taxonomy | the 8 `ECONOMIC_ZONES_INDUSTRIAL_CITIES` types in `config/event_types.yaml` (ADR-0020) |
| Labelling | every label committed in `7c91345`, before any live call |
| Harness | `python -m daily_digest.extraction.evaluate --domain ECONOMIC_ZONES_INDUSTRIAL_CITIES` and `python -m daily_digest.extraction.routing` |
| Run | 2026-09-24 15:10 UTC (extraction) and 15:12 UTC (routing), one gated run each, both exit code 0 |

## Results

The methodology and gates are those of Milestones 3 and 5. No gate was changed.

| Gate | Threshold | Result | Passed |
|---|---|---|---|
| Schema reliability | 100% | 100% (24/24) | yes |
| Relevant-event recall | ≥ 90% | 100% (15/15) | yes |
| Candidate precision | ≥ 80% | 100% (15/15) | yes |
| Event-type accuracy | ≥ 85% | 100% (15/15) | yes |
| Invented dates | = 0 | 0 | yes |
| Cross-domain routing (new) | 100% | 100% (7/7) | yes |

There were no provider failures, schema failures or retries. The extracted event date
matched the label in all 15 candidates. That includes:
- the undated unconfigured zone (ez-24), where the model returned no date;
- the signing-vs-production trap (ez-23), where it returned the 15 September signing date,
  not the 2027 construction start, the 2028 production date or the 20 September
  publication date.

**Usage:**

| | Extraction | Routing |
|---|---|---|
| Model calls | 24 | 7 |
| Input tokens | 67,871 (48,185 cached) | not recorded |
| Output tokens | 5,208 | not recorded |
| Time | 4.4 s average per call, 106.6 s in total | |

The routing command writes per-check verdicts but not token usage.

The estimated cost reads $0.00 because no per-token pricing is configured in
`config/models.yaml`, not because the run was free.

### What the fixture covers

| Category | Case | Expected |
|---|---|---|
| Zone launch (Qatar Free Zones Authority, Al Karaana) | ez-01 | `ZONE_LAUNCH` |
| Zone expansion (Dubai Industrial City, 13.9m sq ft) | ez-02 | `ZONE_EXPANSION` |
| Industrial-city expansion (MODON, Sudair phase three) | ez-03 | `ZONE_EXPANSION` |
| Anchor manufacturing investment (EV plant at KAEC) | ez-04 | `TENANT_INVESTMENT` |
| Logistics / distribution investment (Dubai South) | ez-05 | `TENANT_INVESTMENT` |
| Industrial cluster inside an existing zone (KEZAD food cluster) | ez-06 | `ZONE_EXPANSION` |
| Major tenant expansion (SOHAR Freezone rolling mill) | ez-07 | `TENANT_INVESTMENT` |
| Zone infrastructure milestone (SEZAD utilities contract) | ez-08 | `ZONE_INFRASTRUCTURE_MILESTONE` |
| Zone operations start (SILZ phase one) | ez-09 | `ZONE_OPERATIONS_START` |
| Factory commissioning (Jazan polypropylene plant) | ez-10 | `ZONE_OPERATIONS_START` |
| Zone operator expansion (KEZAD Group in Kazakhstan) | ez-11 | `ZONE_OPERATOR_EXPANSION` |
| Zone incentive programme (RAKEZ land-rate scheme) | ez-12 | `ZONE_INCENTIVE_PROGRAMME` |
| Same tenant, different zone (EV maker's second plant at RAKEZ) | ez-22 | `TENANT_INVESTMENT` |
| Publication date vs event date (signed 15 Sept, production 2028) | ez-23 | `TENANT_INVESTMENT`, signing date |
| Unconfigured zone, undated (Khazaen anchor tenant) | ez-24 | `TENANT_INVESTMENT`, **no date** |
| Small office, warehouse lease, award, promotion article, vague MoU, old project explainer, **SEZ tax regulation (Government)**, **berths next to KEZAD (Competitors)**, **rail link from Dubai Industrial City (Corridors)** | ez-13 to ez-21 | no candidate |

Every type except the fallback is exercised. The two taxonomy boundaries most likely to
blur held:
- a dedicated cluster inside an existing zone was typed `ZONE_EXPANSION`, not a launch
  (ez-06);
- a tenant's plant starting production was typed `ZONE_OPERATIONS_START`, not an
  investment (ez-10).

### Cross-domain routing

| Case | Owner | Owner's extractor | Economic Zones extractor |
|---|---|---|---|
| ezr-01 Saudi SEZ tax regulation | Government & Regulation | candidate, `REGULATION_ADOPTED` | no candidate |
| ezr-02 two berths at CSP Abu Dhabi Terminal, next to KEZAD | Competitors & Infrastructure | candidate, `CAPACITY_EXPANSION` | no candidate |
| ezr-03 rail-sea service from a KEZAD rail terminal to Jebel Ali | Trade Corridors | candidate, `CORRIDOR_SERVICE_LAUNCH` | no candidate |
| ezr-04 KEZAD 5 sq km expansion with an anchor steel plant | Economic Zones | candidate, `ZONE_EXPANSION` | (owner) |

Each owner took its own development, and the new domain did not absorb adjacent topics.
The other domains' prompts were not changed.

## Taxonomy decisions

The milestone suggested twelve types, to be reviewed rather than adopted. Eight remain,
typed by what changed for a zone's offer to tenants. Sector and size were never made into
types.

| Suggested | Outcome |
|---|---|
| `ZONE_EXPANSION`, `ZONE_CAPACITY_CHANGE`, `INDUSTRIAL_CITY_EXPANSION`, `INDUSTRIAL_CLUSTER_LAUNCH` | one type, `ZONE_EXPANSION`. An industrial city is a zone, and a cluster inside a zone is an expansion of it. |
| `ANCHOR_TENANT_INVESTMENT`, `MAJOR_TENANT_EXPANSION` | one type, `TENANT_INVESTMENT`. "Anchor" and "major" are materiality, which the verifier judges. |
| `ZONE_PARTNERSHIP` | dropped. A binding agreement is typed by what it commits to, and a non-binding MoU is not a candidate. |
| `ZONE_LAUNCH`, `ZONE_INFRASTRUCTURE_MILESTONE`, `ZONE_OPERATIONS_START`, `ZONE_OPERATOR_EXPANSION`, `OTHER_ZONE_DEVELOPMENT` | kept |
| (new) `ZONE_INCENTIVE_PROGRAMME` | added for the milestone's "zone-level incentive programmes". An incentive set by law stays with Government & Regulation. |

## Limitations

- The fixture is hand-written and every snippet states its date and stage clearly. A
  perfect score on it is evidence that the prompt and taxonomy are coherent. It is not
  evidence of performance on messy live pages; the live smoke run is the check on that.
- Only 7 routing checks. The other domains' extractors were run on one case each.
- `OTHER_ZONE_DEVELOPMENT` was not exercised. Repeated live use would signal a taxonomy
  gap.
