# Milestone 4 verification baseline

> **Superseded in part (ADR-0026).** MONITOR may now be report-eligible. This domain's verification was re-run against the changed shared prompt; the current labels, results and adjudication are in [`milestone_6_monitor_semantics.md`](milestone_6_monitor_semantics.md).

The accepted quality baseline for Shipping & Maritime verification, recorded when
Milestone 4 closed (4.1 closeout). Raw run output lives in the gitignored `evals/results/`
and is not an archive; this page is the record. A later change to the verifier, its
prompt, `config/materiality.yaml` or the model should be judged against the numbers here.

## Configuration

| | |
|---|---|
| Model | `gpt-6-sol` (OpenAI Responses API, via `OpenAIProvider`) |
| Reasoning effort | `high` |
| Fixture | `evals/cases/shipping_verification_v2.jsonl` - 28 cases |
| Prompt | `prompts/shipping_verification.md`, unchanged since `4371a26` |
| Materiality | `config/materiality.yaml` with the one 4.1 clarification below |
| Harness | `python -m daily_digest.verification.evaluate` - frozen evidence, no search |
| Run | 2026-09-23 10:48 UTC, one run, exit code 0 |

## Results

The earlier run is Milestone 4's own calibrated run (commit `4371a26`, fixture v1, 26
cases), kept for comparison. The two are not the same test: v2 corrects labels, adds two
cases and adds the invented-date gate. The gates are unchanged.

| Gate | Threshold | M4 (v1, 26 cases) | M4.1 (v2, 28 cases) | Passed |
|---|---|---|---|---|
| Schema reliability | 100% | 100% (26/26) | 100% (28/28) | yes |
| Verification decision accuracy | ≥ 90% | 92% (24/26) | 100% (28/28) | yes |
| Historical match accuracy | ≥ 90% | 100% (26/26) | 100% (28/28) | yes |
| False-positive historical matches | reported | 0 | 0 | - |
| Event-date accuracy | ≥ 90% | 82% (9/11) | 100% (11/11) | yes |
| Invented dates | = 0 | not measured | 0 (of 10 undated; 10 returned null) | yes |
| Report-eligibility accuracy | ≥ 90% | 85% (22/26) | 100% (28/28) | yes |
| Tracking accuracy | ≥ 90% | 100% (26/26) | 100% (28/28) | yes |

Provider failures 0, schema failures 0, semantic contradictions 0, repair attempts 0 (28
model calls for 28 cases). Usage: 85,699 input tokens (21,937 cached), 15,657 output
tokens of which 10,426 reasoning, 8.5 s average per case. Estimated cost reads $0.00
because no per-token pricing is configured (`config/models.yaml`), not because it was free.

## Fixture corrections, v1 → v2

Each change was decided from the frozen evidence and the written materiality guidance,
and made before the v2 run.

| Case | Field | v1 | v2 | Reason |
|---|---|---|---|---|
| vcase-12 | `event_date` | `2026-03-16` | null | The only date in the evidence is the CMA CGM release's *publication* date. It says members "confirmed" the extension but never when they agreed it, so the label conflated publication with occurrence. |
| vcase-07 | `report_eligible` | true | false | The delivered vessel "will enter the Asia-Europe network". Fleet deliveries are normally reportable only when "affecting Gulf services", and the evidence gives none. It remains NEW and tracked: the first of a delivery series. |
| vcase-20 | `report_eligible` | true | false | Steel cutting with the 2028 delivery schedule explicitly unchanged, and no Gulf service effect. It is a milestone worth recording on a tracked story (UPDATE, tracked), but no reportable item covers it. The v1 label treated "UPDATE" as "reportable", which the contract keeps separate. |
| vcase-25 | candidate/source `publication_date` | `2026-03-18` | `2026-03-24` | Input defect, not a label change. The article reports a grounding on 21 March and recovery on 23 March in the past tense, so it cannot have been published on 18 March. Labels unchanged. |
| 03, 08, 14, 16, 18, 23, 26 | `event_date_scored` | (absent) | false | The evidence or matched story states a specific day, but the date was never labelled. Without the marker, invented-date scoring would count a correct date as an invention. Scored neither way, as v1 effectively did. |
| vcase-27 | new | - | STALE, date `2025-10-12` | Recycled news: a fresh article presents an October 2025 port call as new, and the carrier's own release dates it. Not tracked, so not DUPLICATE. |
| vcase-28 | new | - | STALE, date null | Background piece on a surcharge applied and withdrawn in 2025, with no day established. Also exercises invented dates on stale material. |

Renamed so names describe their labels (labels untouched): vcase-14 →
`reject-below-threshold-interruption`, vcase-16 → `duplicate-retrospective-of-tracked-event`,
vcase-26 → `duplicate-republished-announcement`, and vcase-25's category →
`reportable_not_trackable`.

### The four v1 report-eligibility disagreements

| Case | Classification | Label after review |
|---|---|---|
| vcase-07 | Fixture-label defect | true → false |
| vcase-20 | Fixture-label defect | true → false |
| vcase-24 | Verifier judgement error | true, unchanged. A widened Gulf war-risk area is explicitly "normally reportable", and a verdict of NEW already accepts the evidence as sufficient. |
| vcase-25 | Materiality-guidance ambiguity, plus the input date defect above | true, unchanged. A 36-hour berth closure delaying four services has wider consequences. The guidance, however, said nothing about short operational interruptions, so its boundary with vcase-14's six-hour single-crane outage rested on an unwritten rule. |

The single materiality clarification, added to `normally_below_threshold`: *"Short,
isolated operational interruptions with no wider consequence for services, capacity or
connectivity."*

## Limitations

- **One run on 28 hand-made cases.** 100% here means no disagreement on this set, not a
  perfect verifier. Run-to-run variance is unmeasured: the two v1 decision errors
  disappeared with no prompt change, so sampling variation likely explains some of the
  movement.
- **Two label changes agree with the direction the model took in v1** (07, 20). Each is
  justified by guidance written before either run, but they were identified *because*
  the model disagreed. That is the known bias of calibrating against a model; new
  domains should label cases before first contact with the model.
- **Frozen evidence.** Retrieval quality, and the shortlist against a real ledger, are
  measured only by the manual `smoke` command, not this gate.
- **No cost figure** until real pricing is configured.
- **DUPLICATE adds no provenance to a tracked story** (ADR-0013). Deliberate for V1.
