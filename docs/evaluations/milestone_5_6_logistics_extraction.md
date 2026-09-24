# Milestone 5.6 - Logistics extraction baseline

This is the extraction and cross-domain routing baseline for the Logistics monitoring
domain. Every gate passed on the first run, and no extraction calibration was needed. Raw
run output lives in the gitignored `evals/results/` and is not an archive; this page is
the record. Judge later changes to the prompt, taxonomy, competitor configuration or model
against these numbers.

## Configuration

| | |
|---|---|
| Model | `gpt-6-luna` (OpenAI Responses API, through the shared `OpenAIProvider`); no reasoning effort configured for this stage |
| Extractor | the shared `CandidateExtractor`, with the Logistics profile, `corridors.for_domain(LOGISTICS)` (the three maritime lanes), and `config/competitors.yaml` and `config/economic_zones.yaml` for first-party classification |
| Fixture | `evals/cases/logistics_extraction_v1.jsonl`, version 1: 25 cases (15 candidates, 10 not) |
| Routing fixture | `evals/cases/logistics_routing_v1.jsonl`, version 1: 6 cases, 10 checks |
| Prompt | `prompts/logistics_extraction.md`, as committed in `4a0a555` |
| Taxonomy | the 8 `LOGISTICS` types in `config/event_types.yaml` (ADR-0021) |
| Labelling | every label committed in `b4818f1`, before any live call |
| Harness | `python -m daily_digest.extraction.evaluate --domain LOGISTICS` and `python -m daily_digest.extraction.routing --fixture evals/cases/logistics_routing_v1.jsonl` |
| Run | 2026-09-24 19:01 UTC (extraction) and 19:03 UTC (routing), one gated run each, both exit code 0 |

## Results

The methodology and gates are those of Milestones 3 and 5. No gate was changed.

| Gate | Threshold | Result | Passed |
|---|---|---|---|
| Schema reliability | 100% | 100% (25/25) | yes |
| Relevant-event recall | ≥ 90% | 100% (15/15) | yes |
| Candidate precision | ≥ 80% | 100% (15/15) | yes |
| Event-type accuracy | ≥ 85% | 100% (15/15) | yes |
| Invented dates | = 0 | 0 | yes |
| Cross-domain routing | 100% | 100% (10/10) | yes |

There were no provider failures, schema failures or retries. The extracted event date
matched the label in all 15 candidates. That includes:
- the undated GCC cold-chain network (lg-06), where the model returned no date;
- the signing-vs-go-live trap (lg-15), where it returned the 12 September signing, not the
  April 2027 go-live or the 20 September publication date;
- the ground-breaking of an already announced hub (lg-12), dated 1 September, not the
  March announcement or the 2028 completion.

**Usage:**

| | Extraction | Routing |
|---|---|---|
| Model calls | 25 | 10 |
| Input tokens | 70,926 (52,248 cached) | not recorded |
| Output tokens | 5,241 | not recorded |
| Time | 3.1 s average per call, 77.5 s in total | |

The estimated cost reads $0.00 because no per-token pricing is configured in
`config/models.yaml`, not because the run was free.

### What the fixture covers

| Category | Case | Expected |
|---|---|---|
| New logistics hub (DHL Supply Chain, Riyadh) | lg-01 | `LOGISTICS_FACILITY_PROJECT` |
| Facility expansion (GWC, Logistics Village Qatar) | lg-02 | `LOGISTICS_FACILITY_PROJECT` |
| Contract logistics launch - **a carrier's warehouse** (Maersk, Jebel Ali) | lg-03 | `LOGISTICS_FACILITY_OPENING` |
| Acquisition (Aramex agrees to buy a Saudi road freight operator) | lg-04 | `LOGISTICS_ACQUISITION` |
| Major customer contract (a 640-store retailer outsources to DHL) | lg-05 | `LOGISTICS_CONTRACT` |
| Cold-chain capability (Aramex GCC network, undated) | lg-06 | `LOGISTICS_MARKET_EXPANSION`, **no date** |
| Automotive logistics (CEVA, an OEM's Saudi plant) | lg-07 | `LOGISTICS_CONTRACT` |
| Pharma logistics - **a provider's hub inside a zone** (DSV, Dubai South) | lg-08 | `LOGISTICS_FACILITY_OPENING` |
| Fulfilment centre (Kuehne+Nagel, Dubai) | lg-09 | `LOGISTICS_FACILITY_PROJECT` |
| Market entry (DSV enters Oman) | lg-10 | `LOGISTICS_MARKET_EXPANSION` |
| Logistics automation (Aramex robotic sortation) | lg-11 | `LOGISTICS_AUTOMATION` |
| Construction milestone (DHL breaks ground, Jeddah) | lg-12 | `LOGISTICS_FACILITY_PROJECT` |
| Operations start (Agility Logistics Parks, Jeddah) | lg-13 | `LOGISTICS_FACILITY_OPENING` |
| Joint venture (Asyad Group) | lg-14 | `LOGISTICS_PARTNERSHIP` |
| Publication vs event date (signed 12 Sept, live 2027, published 20 Sept) | lg-15 | `LOGISTICS_CONTRACT`, signing date |
| The negatives (list below) | lg-16 to lg-25 | no candidate |

The ten negatives are:
- a small warehouse lease;
- a routine renewal;
- a one-off heavy-lift move;
- an executive appointment;
- a DHL marketing page;
- **towage, pilotage and bunkering at Sohar (Marine Services)**;
- **a CMA CGM Jebel Ali call (Shipping)**;
- **an Etihad Rail rail-road service (Trade Corridors)**;
- **a KEZAD land and warehouse expansion (Economic Zones)**;
- a stale hub feature.

Every type except the fallback is exercised. The boundaries most likely to blur held:
- a carrier's contract-logistics warehouse was taken as Logistics (lg-03), and the same
  domain rejected a carrier's port call (lg-22), so classification followed the event,
  not the company;
- a logistics provider's hub inside Dubai South was taken as Logistics (lg-08), while a
  zone's own land and ready-built warehousing was rejected (lg-24);
- a customer's outsourcing was typed `LOGISTICS_CONTRACT`, a JV `LOGISTICS_PARTNERSHIP`
  (lg-05, lg-14).

### Cross-domain routing

| Case | Owner | Owner's extractor | Logistics extractor |
|---|---|---|---|
| lgr-01 Maersk Gulf-East Africa service, Jebel Ali call | Shipping & Maritime | candidate, `SERVICE_LAUNCH` | no candidate |
| lgr-02 Jebel Ali-Dammam rail-road freight route | Trade Corridors | candidate, `CORRIDOR_SERVICE_LAUNCH` | no candidate |
| lgr-03 AD Ports Khalifa Port terminal expansion | Competitors & Infrastructure | candidate, `CAPACITY_EXPANSION` | no candidate |
| lgr-04 KEZAD 2 million sqm Al Ma'mourah phase | Economic Zones | candidate, `ZONE_EXPANSION` | no candidate |
| lgr-05 DSV regional pharmaceutical distribution hub | Logistics | (owner) | candidate, `LOGISTICS_FACILITY_OPENING` |
| lgr-06 towage and bunker supply contract at Khalifa Port | none (Marine Services is out of scope) | - | no candidate |

Each owner took its own development. Logistics absorbed none of the adjacent ones, and it
rejected the marine-services contract. The other domains' prompts were not changed.

`extraction/routing.py` accepts `owner: null` for a development no configured domain
monitors: every domain the row lists must then reject it. This was the one harness change,
so that Marine Services needed no domain to be routed away.

## Taxonomy decisions

The milestone suggested eleven types, to be reviewed rather than adopted. Eight remain.
They are typed by what changed for a logistics business; customer sector and size are
never types.

| Suggested | Outcome |
|---|---|
| `LOGISTICS_FACILITY_LAUNCH`, `LOGISTICS_FACILITY_EXPANSION` | one commitment type, `LOGISTICS_FACILITY_PROJECT`, covering announced, committed or construction started, for a new or expanded facility. "New" vs "expanded" is not reliably separable in coverage. |
| (new) `LOGISTICS_FACILITY_OPENING` | the facility's completion or start of operations, dated when operations began. The two facility types fix which date is the event date, so a facility's lifecycle becomes UPDATE milestones on one story. |
| `LOGISTICS_NETWORK_EXPANSION`, `LOGISTICS_CAPABILITY_EXPANSION`, `LOGISTICS_SERVICE_LAUNCH`, `LOGISTICS_MARKET_ENTRY` | one type, `LOGISTICS_MARKET_EXPANSION`, for a new country, a regional network, or a new service line or sector capability, used only when no facility, contract or acquisition is the news. |
| `MAJOR_LOGISTICS_CONTRACT` | `LOGISTICS_CONTRACT`. "Major" is materiality. A customer relationship is a contract even when called a partnership. |
| `LOGISTICS_ACQUISITION`, `LOGISTICS_PARTNERSHIP`, `LOGISTICS_AUTOMATION`, `OTHER_LOGISTICS_DEVELOPMENT` | kept, with precedence stated in the descriptions: acquisition > contract > facility > market expansion; a new automated facility is a facility type |

## Limitations

- The fixture is hand-written, and every snippet states its date and stage clearly. A
  perfect score is evidence that the prompt and taxonomy are coherent. It is not evidence
  of performance on messy live pages; the live smoke run is the check on that.
- Only 10 routing checks. The other domains' extractors were run on one case each.
- `OTHER_LOGISTICS_DEVELOPMENT` was not exercised. Repeated live use would signal a
  taxonomy gap.
- In the live runs, Luna twice extracted a financing MoU or a supplier contract that the
  verifier then judged STALE (see the retrieval page). Live extraction precision is lower
  than the fixture's; verification is where those were caught.
