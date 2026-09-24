# Milestone 5.4 - Trade Corridors extraction baseline

This is the extraction baseline for the Trade Corridors monitoring domain. Every
extraction gate passed on the first run. Raw run output lives in the gitignored
`evals/results/` and is not an archive; this page is the record. Judge later changes to
the prompt, taxonomy, corridor configuration or model against these numbers.

## Configuration

| | |
|---|---|
| Model | `gpt-6-luna` (OpenAI Responses API, through the shared `OpenAIProvider`); no reasoning effort configured for this stage |
| Extractor | the shared `CandidateExtractor`, with the Trade Corridors profile and `corridors.for_domain(TRADE_CORRIDORS)` as context |
| Fixture | `evals/cases/trade_corridors_extraction_v1.jsonl`, version 1: 24 cases (17 candidates, 7 not) |
| Prompt | `prompts/trade_corridors_extraction.md`, as committed in `ff39b6b` |
| Taxonomy | the 8 `TRADE_CORRIDORS` types in `config/event_types.yaml` (ADR-0018) |
| Labelling | every label committed in `4f6fbe1`, before any live call |
| Harness | `python -m daily_digest.extraction.evaluate --domain TRADE_CORRIDORS` |
| Run | 2026-09-24 09:05 UTC, one gated run, exit code 0 |

## Results

The methodology and gates are those of Milestones 3 and 5. No gate was changed.

| Gate | Threshold | Result | Passed |
|---|---|---|---|
| Schema reliability | 100% | 100% (24/24) | yes |
| Relevant-event recall | ≥ 90% | 100% (17/17) | yes |
| Candidate precision | ≥ 80% | 100% (17/17) | yes |
| Event-type accuracy | ≥ 85% | 94% (16/17) | yes |
| Invented dates | = 0 | 0 | yes |

There were no provider failures, schema failures or retries.

**Usage:**
- 24 model calls;
- 70,005 input tokens, 48,346 of them cached;
- 7,204 output tokens;
- 4.3 s average per call, 102.9 s in total.

The estimated cost reads $0.00 because no per-token pricing is configured in
`config/models.yaml`, not because the run was free.

**The one type miss.** It was identified by a diagnostic rerun, because the gated run's
results file did not yet keep per-case verdicts; it does now. The rerun reproduced every
gated number.
- The miss is **tc-09**: SAR introduces an express Dammam-Riyadh train that cuts transit
  from 12 to 7 hours.
- It was labelled `CORRIDOR_CAPACITY_CHANGE`, because transit time on an operating
  corridor changed, and extracted as `CORRIDOR_SERVICE_LAUNCH`, because a new express
  train is a new service.
- Classified as **taxonomy ambiguity**: a new faster service on an existing corridor is
  both. It is recorded, not calibrated, because the gate passed.

### What the fixture covers

| Category | Case | Expected |
|---|---|---|
| Rail-sea service launch (Jebel Ali-ICAD) | tc-01 | `CORRIDOR_SERVICE_LAUNCH`, first-train date |
| Multimodal corridor launch (TITR through service) | tc-02 | `CORRIDOR_SERVICE_LAUNCH` |
| Corridor expansion (a port added to an operating rail network) | tc-03 | `CORRIDOR_CAPACITY_CHANGE` |
| Construction milestone (first Development Road rail contract) | tc-04 | `CORRIDOR_INFRASTRUCTURE_MILESTONE`, signing date |
| First commercial freight movement after long construction (UAE-Saudi) | tc-05 | `CORRIDOR_SERVICE_LAUNCH` |
| New border crossing (Ovaköy) | tc-06 | `BORDER_CUSTOMS_FACILITATION` |
| Corridor customs facilitation (India-UAE Virtual Trade Corridor) | tc-07 | `BORDER_CUSTOMS_FACILITATION` |
| Corridor disruption (Habur closed) | tc-08 | `CORRIDOR_DISRUPTION` |
| Transit-time reduction | tc-09 | `CORRIDOR_CAPACITY_CHANGE` (**missed**: extracted as `CORRIDOR_SERVICE_LAUNCH`) |
| Route realignment (Iraqi grain from Umm Qasr to Mersin overland) | tc-10 | `ROUTE_REALIGNMENT` |
| Rail-port connection completed (Hafeet Rail into Sohar) | tc-11 | `CORRIDOR_INFRASTRUCTURE_MILESTONE` |
| Corridor agreement in implementation (Development Road company) | tc-12 | `CORRIDOR_AGREEMENT` |
| Unconfigured corridor with clear GCC relevance (Ashgabat Agreement corridor to Sohar) | tc-20 | `CORRIDOR_SERVICE_LAUNCH` |
| Same project, second outlet, undated | tc-21 | `CORRIDOR_SERVICE_LAUNCH`, **no date** |
| Publication date vs event date (financing signed; construction 2027; trains 2030) | tc-22 | `CORRIDOR_INFRASTRUCTURE_MILESTONE`, signing date |
| The M5.3 Etihad Rail / AD Ports Fujairah-ICAD case, undated | tc-23 | `CORRIDOR_SERVICE_LAUNCH`, **no date** |
| Capacity increase (Caspian ferries) | tc-24 | `CORRIDOR_CAPACITY_CHANGE` |
| Vague MoU, political support, old explainer, passenger station, **port berths (Competitors)**, **carrier rotation (Shipping)**, **national customs rule (Government)** | tc-13 to tc-19 | no candidate |

All eight types except the fallback are exercised. The model substituted no publication
date or planned date for any of the date traps (tc-21, tc-22, tc-23). It returned the
signing date for tc-22, not the 2027 construction start or the 2030 target.

## Cross-domain routing

The fixture holds the three "belongs elsewhere" cases as negatives, and the Trade
Corridors extractor rejected all three. The same results were also run once through each
owner domain's own extractor with a scratch script. No code was added for this.

| Result | Owner | Trade Corridors extractor | Owner's extractor |
|---|---|---|---|
| tc-17: AD Ports adds two berths at Khalifa Port | Competitors & Infrastructure | no candidate | `CAPACITY_EXPANSION` |
| tc-18: MSC adds a Sohar call to its India-Gulf rotation | Shipping & Maritime | no candidate | `PORT_CALL_CHANGE` |
| tc-19: UAE requires advance declarations for all imports | Government & Regulation | no candidate | `REGULATION_ADOPTED` |
| tc-01: DP World and Etihad Rail rail-sea service Jebel Ali-ICAD | Trade Corridors | `CORRIDOR_SERVICE_LAUNCH` | Shipping: no candidate |
| tc-23: the M5.3 Etihad Rail / AD Ports Fujairah-ICAD service | Trade Corridors | `CORRIDOR_SERVICE_LAUNCH` | Competitors: `OTHER_PORT_TERMINAL_DEVELOPMENT` |

Each development is taken by its owner. The last row is the remaining overlap: the
Competitors & Infrastructure extractor still picks up a port-to-inland rail service and
puts it in its fallback, as it did in Milestone 5.3. Its prompt was deliberately not
changed in this milestone, because a Competitors change needs its own re-evaluation (see
ADR-0018).

## Corridor identity observed

The model wrote corridors as the source named them, as the prompt asks:
- "Development Road" (three cases);
- "GCC Railway";
- "Saudi Landbridge";
- "Middle Corridor";
- the unconfigured "Virtual Trade Corridor" and "Ashgabat Agreement corridor";
- free descriptions such as "overland route from Mersin through the Habur crossing".

It also wrote "Trans-Caspian International Transport Route (TITR)", a name followed by its
acronym, which no alias matched. That was an evaluation-demonstrated identity gap:
- `CorridorsConfig.find` now tries each part of "Name (ACRONYM)".
- It matches only when every part that names a corridor names the same one.
- `tests/test_corridors_config.py` pins this.

The change is deterministic and corridor-only. Competitor matching is unchanged.

## Calibration

None for extraction. Every gate passed on the first run, and no prompt, taxonomy or
configuration change was made in response to extraction output.

## Known limitations

- **The fixture is synthetic and single-snippet,** as for the earlier domains. Real
  snippets are thinner: in the live smoke test most candidates had no event date, and
  corridor strings were often free descriptions.
- **Entities are labelled but not scored.** Luna also tends to list corridor nodes
  (Aktau, Baku, Poti) as entities. That is harmless for matching, but noisier than the
  prompt's entity order asks for.
- **tc-11's wording is ambiguous.** "Hafeet Rail said on 30 August it had completed…" can
  be read as the completion date or only the announcement date. The label (30 August) and
  the model agree, so nothing moved. The same wording in the verification fixture was
  corrected as a fixture error (see the verification baseline).
- **One gated run.** Luna is not fully deterministic. The diagnostic rerun matched the
  gated run on every scored field.
