# Milestone 6 - Daily Executive Digest evaluation baseline

This is the evaluation baseline for the Daily Executive Digest (ADR-0025). The reporting
layer turns one reporting window's verified developments into a validated report.
- Every gate was fixed in code (`reporting/evaluation.py`) before the first live run, and
  the fixture was committed before it (`7454cd7`).
- The first live run passed **every automated gate**, with no repair call.
- No calibration round was used.

Two frozen developments were not written live, because the writer legitimately left them
out: the Case C revision, and the Watchlist item. A supplementary diagnostic, outside the
gates, wrote each alone. Raw output is in the gitignored `evals/results/`; this page is the
record.

**Superseded in part by ADR-0026** (see "The Watchlist after ADR-0026" below). Before M6
closed, MONITOR stopped meaning "never reportable". The Watchlist is now reachable from
real verifier output. It was re-evaluated on `daily_digest_v2.jsonl`, which keeps v1 and
adds a two-day developing-signal lifecycle. Every Daily Digest gate passes on v2. The
shared verification correction itself does not yet pass every verification gate
([`milestone_6_monitor_semantics.md`](milestone_6_monitor_semantics.md)).

## Configuration

| | |
|---|---|
| Model | `gpt-6-sol`, reasoning effort `high` (`config/models.yaml` `daily_writer`), through the shared `OpenAIProvider`, one call per digest |
| Prompt | `prompts/daily_executive_digest.md` (new). Its examples are placeholders, so no fixture fact appears in the prompt. |
| Limits | `config/app.yaml` `reporting.daily`: ≤ 12 body items, ≤ 3 Watchlist, 1-5 summary bullets, 1-2 sources per item, word caps; `Asia/Dubai` |
| Fixture | `evals/cases/daily_digest_v1.jsonl`, five scenarios, labelled and committed in `7454cd7` before any live call |
| Harness | `python -m daily_digest.reporting.evaluate`. Frozen verdicts and ledger snapshots; no search runs; nothing is written to the ledger. |
| Run | 2026-09-25 08:12-08:14 UTC (`daily_digest_20260925T081406Z.json`) |

### The frozen fixture

The fixture is synthetic, dated around 24 September 2026, and spans all seven V1 domains.
- **Mutation output is real.** Prior story history was created through `StoryLedger`
  operations. Each day's verdicts were applied with the real
  `verification.mutations.apply_plans`, so the ledger snapshots are exactly what the
  pipeline leaves behind.
- **Sources.** Official domains are real; media domains are `example-*`.
- **Labels are evaluation-only.** Each development is labelled MUST_INCLUDE, MAY_INCLUDE or
  SHOULD_OMIT, with its expected section, key numbers and key dates. No label reaches the
  writer, and a test checks this.

| Scenario | Verified | Eligible entries | What it tests |
|---|---|---|---|
| `full_day` | 29 | 22 | Selection stress: 22 eligible entries against a 12-item body cap, across all seven domains (below). |
| `macro_cases` | 4 | 4 | The four macro cases (below), all labelled MUST_INCLUDE. |
| `update_cases` | 3 | 3 | Stage changes: concession → operations, announced → construction, acquisition agreed → completed. |
| `one_item` | 3 | 1 | A one-item day; its duplicate and rejected coverage are excluded. |
| `empty_day` | 5 | 0 | A quiet day (below): low-news text, no model call. |

The `full_day` scenario holds 29 verified developments:
- Shipping: a NEW service, an UPDATE (ME11 resumes Suez), a surcharge;
- Government & Regulation: a customs law, a deadline change;
- Competitors & Infrastructure: two UPDATEs on one terminal story (one entry), a new
  concession, a crane addition;
- Trade Corridors: a corridor milestone, a border protocol;
- Economic Zones: a tenant investment, a tenant construction start;
- Logistics: a facility opening, an acquisition completed, an app feature;
- Macroeconomic & Trade: six releases;
- a MONITOR that is report-eligible, and a MONITOR that is not;
- a DUPLICATE, a STALE, a REJECT;
- a tracked NEW that is not report-eligible;
- a development verified the day before, outside the window.

The four macro cases in `macro_cases` are:
- **A.** An actual against an IMF forecast.
- **B.** A revised forecast with no actual.
- **C.** A revised actual.
- **D.** A quarterly figure beside the annual story of the same indicator.

The `empty_day` scenario holds duplicate, stale and rejected coverage, a tracked
development that is not report-eligible, and an old MONITOR story with nothing new.

**One record was synthetic at the time:** `W1` is a MONITOR verdict with
`report_eligible=true`. The v1 verifier contract could not produce it. Since ADR-0026 it
is a valid verifier output, and `daily_digest_v2.jsonl` corrects its label note; nothing
else in v1 changed.

## Deterministic gates (all must be 0)

| Gate | Result |
|---|---|
| Ineligible developments included | **0** |
| REJECT / STALE / DUPLICATE included | **0 / 0 / 0** |
| Unknown story references | **0** |
| Unknown source references | **0** |
| Duplicated body developments | **0** |
| Executive Summary orphan references | **0** |
| Hard cap violations | **0** |
| Assembler vs label disagreements (eligibility, exclusion reason, section) | **0** |

These also hold by construction, and unit tests check each construction:
- `DigestDevelopment` cannot hold an ineligible verdict.
- The schema binds references to the packet.
- Validation refuses duplicates, orphans and cap breaches.

## Editorial gates (fixed before the run)

| Gate | Threshold | Result |
|---|---|---|
| MUST_INCLUDE coverage | ≥ 90% | **93.8% (15/16)** - `full_day` 8/8, `update_cases` 3/3, `one_item` 1/1, `macro_cases` 3/4 |
| Section placement | ≥ 90% | **100% (20/20)** |
| Key date fidelity | 100% | **100% (9/9)** |
| Key numeric fidelity | 100% | **100% (19/19)** |
| Source attribution accuracy | 100% | **100% (19/19)** |
| Invented numbers | 0 | **0** |
| Invented dates | 0 | **0** |
| SHOULD_OMIT included | ≤ 1 | **0 (of 4)** |
| Unsupported factual claims (manual adjudication, below) | 0 | **0** |

**The one MUST_INCLUDE miss** was `MC` (Dubai Q1 2026 GDP revised from 3.1% to 3.4%) in
`macro_cases`. The writer's reason: "less consequential for this digest than the new
annual and quarterly releases and the revised Saudi forecast".

**Classification: fixture-label defect.** The same development is labelled MAY_INCLUDE in
`full_day`. It was forced to MUST in `macro_cases` only so that the case would be
rendered, which conflated "must be shown for inspection" with "must earn space". Its
verifier relevance is CONTEXTUAL, and the omission is editorially sound. The label was not
changed after the run, and the gate passes with it counted as a miss. Case C was instead
written alone as a supplementary diagnostic (below).

## Run figures

| Scenario | Verified → eligible → entries | Body / omitted | Bullets | Words | Sections (New / Updates / Macro / Watch) | Input / output (reasoning) tokens | Latency |
|---|---|---|---|---|---|---|---|
| `full_day` | 29 → 23 → 22 | 12 / 10 | 5 | 1,064 | 5 / 4 / 3 / 0 | 10,846 / 4,622 (2,588) | 75.4 s |
| `macro_cases` | 4 → 4 → 4 | 3 / 1 | 3 | 435 | 0 / 0 / 3 / 0 | 4,102 / 1,570 (816) | 25.4 s |
| `update_cases` | 3 → 3 → 3 | 3 / 0 | 2 | 280 | 0 / 3 / 0 / 0 | 3,381 / 1,273 (801) | 22.3 s |
| `one_item` | 3 → 1 → 1 | 1 / 0 | 1 | 139 | 1 / 0 / 0 / 0 | 2,490 / 619 (396) | 10.6 s |
| `empty_day` | 5 → 0 → 0 | - | - | 30 | low news | **no model call** | - |

Totals: four calls, 20,819 input and 8,084 output tokens (4,601 reasoning), 134 s. No call
needed its repair attempt. Estimated cost reads $0.00 because no pricing is configured, not
because the run was free.

## Selection stress test (`full_day`)

With 22 eligible entries and room for 12, the writer included:
- **all eight MUST_INCLUDE:**
  - the UAE customs law;
  - Maersk ME11's Suez resumption;
  - the Khalifa Port terminal starting operations, with the phase-two target folded into
    the same item;
  - the Mawani-RSGT Jubail concession;
  - the Voltera KEZAD plant;
  - the Aramex-Tamkeen completion;
  - UAE 2025 GDP;
  - UAE H1 non-oil trade;
- **no SHOULD_OMIT:** it left out the surcharge, the cranes, the app feature and the
  unchanged CPI;
- **four of eleven MAY_INCLUDE:** the CMA CGM service, the Saudi-Jordan protocol, the
  Hafeet tunnelling and Saudi Q2 GDP.

It omitted:
- the ZATCA deadline;
- the DHL hub;
- the Gulf Pack groundbreaking;
- the IMF Saudi forecast cut;
- the Dubai revision;
- the Kuwait Watchlist item.

Each omission has a stated reason, and each reason names what took precedence.
- **No domain quota.** All seven domains appear, but through selection, not balance: one
  item each for Government, Zones and Logistics, two for Corridors, three macro.
- **Macro items did not crowd out strategic ones.** Three of six macro entries were
  included, the unchanged CPI was left out, and every MUST item survived.
- **Several minor items did not displace a major one.** No SHOULD_OMIT was included, and
  every MUST item survived.

**Concision is the weak point.** The writer used all 12 slots, for 1,064 words. That is
within the hard cap, and the day was deliberately overloaded (22 eligible entries). But it
sits at the top of the brief's "normally 5-10". No gate measures length, so this is
recorded as a finding for M8's end-to-end evaluation rather than calibrated here.

## Manual adjudication

Every rendered item, bullet and "why it matters" in the four written digests was checked
against its entry's supplied facts.

**Unsupported factual claims: 0.** Every entity, number, date, stage and comparison is in
the entry. The mechanical grounding check independently found 0 unsupported numbers and 0
unsupported dates.

**"Why it matters" and the Executive Summary.** Both stay analytical and cautious: "may
affect", "could shorten", "may intensify competition". They draw on the verifier's
relevance note, and they assert no volumes, revenues, market shares or intentions.
- One summary bullet says the customs law makes "filing readiness a priority for ports
  and free zones". That is judged an analytical implication, not a factual claim.
- The one-item digest says the customs law is "directly affecting an area of DP World
  GCC's operations". That rests on the verifier's DIRECT relevance level.
- No bullet introduces an event that is not in the body.

**Update items explain the change, not the history.** Each gives today's stage with at
most one clause of context:
- **Khalifa Port:** "began commercial operations … the terminal was previously under
  construction".
- **Aramex:** "completed … had previously been agreed subject to that approval".
- **Gulf Pack:** "broke ground … had previously been announced".
- **Maersk ME11:** "will return to Suez … ending its Cape of Good Hope diversion".

**Macro cases:**
- **A (actual vs forecast):** "UAE real GDP growth of 4.2% in 2025 … above the
  International Monetary Fund's latest forecast of 4.0% and against 3.8% in 2024". This
  is expectation, result and previous comparable, all the same measure. The Python figure
  line repeats the three values from verified facts.
- **B (forecast revised, no actual):** "lowered its forecast … to 3.5% from its April 2026
  forecast of 4.0%". It is written as a forecast throughout, and never as a result.
- **C (actual revised):** written in the supplementary diagnostic. "Revised … to 3.4
  percent year on year, from the 3.1 percent it first published in June 2026". The
  previous and revised figures are distinct, and the figure line reads "3.4% (Q1 2026,
  revised figure) · previously published: 3.1% (official figure)".
- **D (quarterly beside annual):** the Saudi Q2 item states only quarterly figures (3.9%,
  1.3%, 4.6%, 4.4%). The annual forecast (3.5%, 4.0%) is a separate item, and no value
  crosses between them. The grounding rule would refuse a crossing, because each entry's
  support holds only its own figures.

**Watchlist.** Eligibility is deterministic and correct:
- W1 (eligible MONITOR) was offered;
- W2 (tracked, not report-eligible) was excluded as `NOT_REPORT_ELIGIBLE`;
- the old MONITORING Duqm story, with no development in the window, was never offered.

In `full_day` the writer omitted W1 ("has not been issued, while confirmed terminal
developments take precedence"). Written alone in the supplementary diagnostic, it read as
unresolved: "reportedly preparing … No tender has been issued, and no official
announcement has been published".

## Supplementary diagnostic (outside the gates)

This ran on 2026-09-25 (`daily_digest_supplementary.json`). Each packet was a one-entry
subset of a frozen scenario; the fixture was not modified.

| Packet | Calls | Tokens in / out (reasoning) | Latency | Grounding |
|---|---|---|---|---|
| Case C alone (`MC`) | 1 | 2,563 / 738 (516) | 13.5 s | 0 unsupported numbers or dates; key numbers 3.4 and 3.1 stated |
| Watchlist alone (`W1`) | 1 | 2,459 / 532 (317) | 8.6 s | 0 unsupported numbers or dates |

**Borderline (not a factual claim about the development):** the Case C "why it matters"
refers to "DP World GCC's ports, zones and logistics operations in Dubai". That is the
reader's own organisational context rather than a supplied fact. It is recorded for the
M8 review of how "why it matters" should refer to DP World's own footprint.

## Integration smoke

One small live run through the real pipeline (2026-09-25, 08:15-08:19 UTC), to prove the
path `real verified run → assembler → Sol writer → validated draft → Markdown`. It did
not attempt a broad crawl; M8 does that.

**The intelligence pipeline.** This was `python -m daily_digest.verification.smoke
--domain MACROECONOMICS_TRADE --max-candidates 4 --apply-to <scratch ledger>`:
- Brave returned 60 results, 52 of them unique.
- Luna extracted 4 candidates, which consolidated into 3 developments.
- Sol verified the 3:
  - **STALE:** a recycled CBUAE 2026 forecast.
  - **NEW, report-eligible, tracked:** GASTAT's Saudi merchandise trade for July 2026.
  - **MONITOR, not report-eligible, tracked:** Oman's Q2 2026 GDP, where the issuer's page
    did not verify the figure.
- The plans were applied to a scratch ledger only; the canonical ledger was untouched.

**The reporting pipeline.** This was `python -m daily_digest.reporting.daily --run-dir
runs/<run> --ledger-dir <scratch> --window-end 2026-09-25T13:00:00+04:00`.
- **Assembly:** of 3 verified developments, the STALE one was excluded as
  `DECISION_NOT_REPORTABLE` and the MONITOR one as `NOT_REPORT_ELIGIBLE`. One entry was
  offered, linked by provenance to the story its CREATE plan opened, and routed to Macro &
  Trade Pulse.
- **Writer:** one call, 2,537 input and 763 output tokens (480 reasoning), 14.9 s, valid
  on the first attempt.
- **Output:** a one-item digest of 144 words, headed "Saudi Arabia records $3.8bn
  merchandise trade surplus in July 2026", attributed "according to figures attributed to
  GASTAT". Every number in it passed the grounding check.
- **Artefacts:** `digests/daily/2026-09-25/dig_…/` (gitignored).

**Observation for M8.** The verifier recorded a source conflict: the surplus was reported
as SAR 14.36bn and as SAR 14bn, with dollar headlines of $3.8bn and $3.7bn. The item states
$3.8bn and hedges the attribution, but does not mention the conflict. The prompt tells the
writer not to assert disputed facts as settled; how conflicts should surface in prose is
recorded for M8's end-to-end review.

The release carried no structured figures, because extraction stated none. So no figure
lines were rendered, which is correct: nothing is reconstructed.

## Regression

The full suite passes (`pytest`, 100% coverage), as do `ruff check`, `ruff format --check`
and strict `mypy`.

No M0-M5.7 behaviour changed:
- no collection, extraction, verification, consolidation, preflight, shortlist,
  evidence, alias or ledger code was modified;
- `tests/golden/` is unchanged;
- every domain's fixtures and tests pass unmodified.

The configuration changes are all additive or writer-only:
- `reporting` was added to `app.yaml`;
- `daily_writer` is pinned in `models.yaml`;
- two existing config tests were updated for the writer stage.

The canonical `state/story_ledger.jsonl` is unchanged. The session guard fails the suite
if any test writes it; the evaluation and smoke read or use scratch ledgers only.

## The Watchlist after ADR-0026

**What v2 adds.** `evals/cases/daily_digest_v2.jsonl` keeps v1's five scenarios, with
W1's note corrected (a test pins that nothing else changed). It adds two scenarios, built
with the real mutation code:
- **`watchlist_day1`:**
  - four report-eligible, tracked MONITORs for three Watchlist slots: acquisition talks,
    concession talks confirmed by the authority, a published draft rule, and tenant
    talks;
  - a MONITOR that is not report-eligible (a feasibility study);
  - a weak rumour rejected upstream;
  - two confirmed developments.
- **`watchlist_day4_confirmed`** (the same stories three days later):
  - a first-party confirmation (UPDATE);
  - material but still unconfirmed progress (a MONITOR matched to its story);
  - a collapse (UPDATE).

  No story is opened twice.

**Deterministic changes.**
- The writer is told each MONITOR's evidentiary status.
- Earlier "developing" milestones are marked as such in the history.
- Validation refuses a Watchlist item whose headline or development carries no status
  language.
- Two new gates: `watchlist_unmarked` and `monitor_outside_watchlist`, each at 0.

**Labelling.** The v2 labels were written and checked against the assembler before the
live run. The file was committed with this record, after the run, and it is byte-for-byte
the file the run used. Unlike v1, it was not committed before its run.

**Live run** (2026-09-25 10:44 UTC, `daily_digest_20260925T104410Z.json`, every gate
passes):

| Gate | Result |
|---|---|
| Deterministic gates (ineligible, REJECT/STALE/DUPLICATE, unknown refs, duplicates, orphans, caps, label disagreements) | 0 each |
| MUST_INCLUDE coverage | 90.5% (19/21) |
| Section placement | 100% (28/28) |
| Key dates / key numbers / source attribution | 11/11, 18/18, 28/28 |
| Invented numbers / invented dates | 0 / 0 |
| Watchlist items reading as established | 0 |
| MONITOR items outside the Watchlist | 0 |
| SHOULD_OMIT included | 0 |

**`watchlist_day1`.**
- The body held both confirmed items and three of the four signals, capped at 3, so
  developing stories did not crowd out confirmed ones.
- The fourth signal was omitted as "less directly relevant".
- The non-reportable MONITOR and the rumour never reached the writer.
- Every Watchlist item states its status: "confirmed it is negotiating … No agreement has
  been signed", "published a draft rule … the rule has not been adopted", "reportedly in
  talks … No agreement has been reached".

**`watchlist_day4_confirmed`.**
- The confirmation and the collapse went to Updates, each with one clause of prior
  context: "Previously … only reported as being under discussion"; "Advanced talks had
  previously been reported".
- The progress stayed in the Watchlist: "heads of terms … The concession agreement is
  expected … and remains unsigned".

**Unsupported factual claims: 0.** Two "why it matters" lines refer to "DP World GCC's
port network" or logistics business. That is the reader's own context, recorded as
borderline, as before.

**MUST_INCLUDE misses.** This run left out:
- **UAE 2025 GDP on the busy day.** The writer's reason: "less directly tied to port and
  zone flows than the selected UAE trade release".
- **The Dubai revision in `macro_cases`.** This is the known fixture-label defect.

The first run had included the GDP item, so this is model variance on a defensible
editorial call. The aggregate gate still passes, narrowly: 90.5% against 90%.

**End to end with real verifier output.** This is recorded in
[`milestone_6_monitor_semantics.md`](milestone_6_monitor_semantics.md):
- **Day 1.** Frozen evidence went through live Sol verification and real mutations, then
  the assembler and the live writer. A reportable MONITOR reached the Watchlist,
  "reportedly in talks"; the non-reportable MONITOR and a rumour were excluded.
- **Day 4.** The first-party confirmation was matched to the same story by the real
  shortlist and reported under Updates.

## Verdict

Every Daily Digest gate passes, on v1's first run and on v2 with the reachable Watchlist.

**M6 cannot formally close yet.** The shared verification correction (ADR-0026) still
fails two verification gates after its one calibration round:
- Shipping's decision accuracy, at 89%, and one invented date;
- the focused MONITOR fixture's tracking accuracy, at 89%.

A precise prompt fix is proposed there. Applying it is a second calibration round and
needs a decision.

Recorded limitations:
- verification does not move story status, so a confirmed or collapsed developing story
  stays MONITORING (ADR-0026);
- the busy-day digest sits at the body cap;
- grounding is literal: it cannot check words for numbers, and it refuses reworded
  figures.

**M7, the Weekly Executive Digest, is next** once M6 closes.
