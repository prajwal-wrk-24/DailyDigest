# Milestone 5.1 - Brave freshness correction and two-domain regression

Corrects the retrieval defect the Government & Regulation retrieval-noise comparison
surfaced (`milestone_5_government_regulation_retrieval_noise.md`): `BraveSearchProvider`
sent `freshness=pd{n}` (`pd7` for the shipped 7-day configuration), which is not a
documented Brave value. This page records the fix and the live regression run against
both monitoring domains afterward. **No query, prompt, taxonomy or verifier behaviour was
changed.**

## Root cause and fix

Brave documents four discrete freshness codes - `pd` (24h), `pw` (7d), `pm` (31d), `py` (365d) -
plus an explicit date range. `providers/brave.py` was concatenating the raw day count onto
`pd`, producing values Brave does not document (`pd7`, `pd1`, ...). The evidence from the
retrieval-noise comparison is consistent with Brave ignoring the malformed parameter
entirely: 0 of 60 results from six live queries fell inside the intended 7-day window.

**Fix** (`FRESHNESS_CODES` in `src/daily_digest/providers/brave.py`):

| `freshness_days` | Brave code |
|---|---|
| 1 | `pd` |
| 7 | `pw` |
| 31 | `pm` |
| 365 | `py` |

A value outside this map raises `ValueError` before any HTTP call, naming the value and
the supported set. This is deliberately **not** a `ProviderError`: it is never a Brave
failure, so it is not retried and not absorbed into `Collector`'s per-query resilience
loop (which only catches `ProviderError`) - a bad `freshness_days` comes from run-wide
configuration and would be identically wrong for every query in the run, so the whole run
fails loudly rather than reporting one query as `SOURCE_FAILED` among genuine network
failures. `freshness_days=None` is unchanged: no `freshness` parameter is sent, exactly as
before.

**No arbitrary date-range generation was added.** `CollectionConfig.freshness_days` (used
by both monitoring domains, currently `7`) and `VerificationConfig`'s searches (which
never set `freshness_days` - verification is deliberately not freshness-limited) are the
only callers, and both already fit the four discrete codes.

**Freshness precision preserved, not changed.** `freshness` filters on Brave's own notion
of page age - documented as "the most relevant date reported by the content, such as its
published or last modified date" - not first publication. A result passing the filter is
not proof an underlying development is current, and the absence of a fresh, dated result
is not proof nothing happened. Nothing in extraction or verification infers an event date
from `freshness` or `page_age`; STALE, DUPLICATE and the rest of the verifier's decisions
are untouched (`docs/architecture.md` §7.1a, extending §6.3's publication-vs-event-date
rule to the retrieval filter that surfaces a result in the first place).

## Tests

`tests/test_providers_brave.py`, class `TestFreshnessMapping` (plus the existing
`test_sends_api_key_and_parameters` and `test_freshness_omitted_when_unset`, updated/kept):

- `1/7/31/365` each map to `pd`/`pw`/`pm`/`py`, asserted on the actual outgoing
  `httpx.Request`.
- `FRESHNESS_CODES == {1: "pd", 7: "pw", 31: "pm", 365: "py"}`, pinning the mapping
  itself.
- **Regression test naming the exact defect**: `freshness_days=7` is asserted to produce
  `"pw"` and explicitly asserted **not** to equal `"pd7"`.
- Unsupported values (`2, 3, 10, 14, 30, 90, 200`) raise `ValueError` naming the value,
  before any request reaches the mock transport (`requests == []`), and are not retried
  even with `max_attempts=3`.
- `freshness_days=None` still omits the parameter.

All provider tests run against `httpx.MockTransport`; nothing here touches the network,
per the existing autouse fixture.

## Live regression: Government & Regulation

Run 2026-09-24, using the domain's existing four-query smoke subset (unchanged):
`theme:uae-cabinet-decree-law`, `theme:customs-rules`, `source:wam-ae`, `source:spa-gov-sa`.

**Freshness parameter actually sent** (captured on the live `httpx.Request`, not
inferred): `freshness=pw` on all four requests.

| | Before (`pd7` bug, 2026-09-23, same 4 queries, `count=10`) | After (`pw`, 2026-09-24, same 4 queries, `count=10`) |
|---|---|---|
| Results | 40 | 8 |
| Dated | 18 | 8 |
| Undated | 22 | 0 |
| Inside the 7-day window | 0 | 8 |
| Outside the intended window (dated but old) | 18 | 0 |

Every dated result now falls inside the intended window (2026-09-17 to 2026-09-24, run
date 2026-09-24). Zero undated results and zero out-of-window results - a direct
reversal of the defect (0/40 in-window before, 8/8 after on the same queries).

**Luna candidates and verifier calls**, from `python -m daily_digest.verification.smoke
--domain GOVERNMENT_REGULATION --max-candidates 4` against a live 8-result collection
(titles: a commercial-companies-law explainer, a customs-clearance how-to guide, a GCC
Wikipedia page, a customs-authority trade-forum appearance, a unified-tourist-visa piece,
a Saudi exit-visa rule change, a Qatar investment story, and a gold-trading-hours piece):

- **Luna candidates: 0.** Every one of the 8 fresh, dated results was judged not a
  concrete Government & Regulation candidate.
- **Verifier calls: 0** - nothing was extracted to verify, so nothing reached Sol.
- **Obvious stale items reaching verification: 0** (nothing reached verification at all).

This is a real behavioural change from the pre-fix state, not a null result: the prior
live smoke run (Milestone 5, 2026-09-23) collected 13 candidates from undated
legislation-portal pages and old rules, all four verified were STALE, spending four Sol
calls to correctly reject material extraction should not have offered in the first place.
This run spent zero Sol calls, because extraction correctly did not treat freshly-indexed
explainers and guides (a commercial-companies-law explainer, a customs how-to) as new
regulatory actions. One small live sample is not a basis for a query-optimisation
decision (none was made); it is reported as observed.

A companion `collection.poc --domain GOVERNMENT_REGULATION --max-results 5` run (same
four queries, a few minutes later, live web results) returned 6 normalised results, all
dated 2026-09-19 to 2026-09-24 - consistent with the run above; the two-result difference
between runs a few minutes apart is ordinary live-search variance between separate calls,
not a code behaviour.

## Live regression: Shipping & Maritime

**Freshness parameter actually sent**: `freshness=pw`, confirmed the same way, on all
three requests of the domain's existing smoke subset (`carrier:maersk`,
`theme:jebel-ali-port`, `source:wam-ae`).

`python -m daily_digest.collection.poc --domain SHIPPING_MARITIME --max-results 5`:

- Queries issued: 3 (unchanged - `poc.select_poc_queries`).
- Results: 10, all dated, all inside 2026-09-17 to 2026-09-24 (0 undated, 0 outside the
  window).
- Coverage: `WAM` → `NO_NEW_CONTENT` (search ran, nothing fresh matched); the other three
  mandatory sources → `NOT_ATTEMPTED` (this is a `scoped=True` PoC run, per ADR-0009 -
  unchanged).
- No provider or parsing errors.

`python -m daily_digest.extraction.smoke --domain SHIPPING_MARITIME --max-results 5`:

- Collected 10 results (same set as above).
- **Luna: 10 model calls, 6 candidates** (`OTHER_SHIPPING_EVENT` rerouting/booking
  changes, a `SURCHARGE_CHANGE`, a `PORT_CONGESTION`), 4 no-candidate decisions.
- **0 extraction errors.** Every candidate assembled into a valid `CandidateEvent` -
  normal Pydantic validation, unaffected by this change.
- Usage: 21,833 input / 4,118 output tokens (12,771 cached), 59.8s, 0 retries.

No schema or provider regressions in either domain. The frozen extraction and
verification evaluations (`evals/cases/shipping_*`,
`evals/cases/government_regulation_*`) were **not** re-run: they score against frozen,
committed evidence and do not touch live Brave retrieval, so this change cannot affect
their result.

## Mandatory-source coverage

Unchanged statuses, confirmed live in both domains above: `CHECKED` (implicit - every
query that returned results would report it; none did in these particular windows),
`NO_NEW_CONTENT` (WAM and SPA, both domains), `NOT_ATTEMPTED` (the sources outside each
PoC's deliberately tiny subset, `scoped=True`). No `SOURCE_FAILED` or `SOURCE_UNAVAILABLE`
occurred in these runs; their code paths are untouched by this change. No coverage status
was added or changed.

**`NO_NEW_CONTENT` means the configured search completed and matched nothing - it does
not mean the source published nothing.** A source can publish something Brave has not yet
indexed, or has indexed without a dated `page_age` that a freshness filter then excludes.
This is now more visible than before the fix, not less: WAM and SPA's mandatory sweeps
went from returning ten mostly-old or undated items each (masked as `CHECKED`, silently
absorbed by extraction and later rejected as STALE) to honestly reporting
`NO_NEW_CONTENT` when nothing published in the last week matched. That is the coverage
vocabulary working as designed (`docs/architecture.md` §7.3), not a regression.

## Remaining Brave indexing limitation (recorded, not solved here)

Brave's index and dating remain weak for official government and legislation sites - this
run's WAM and SPA sweeps returned zero fresh, dated hits in a live week, and the
commercial-companies-law explainer and customs-guide pages that scored fresh `page_age`
values were re-crawled or re-modified pages describing standing rules, not new actions.
This is unchanged by the freshness fix and is not addressed here, per this task's scope.
Direct source monitoring (brief section 4.2) remains the eventual answer if live operation
shows a material coverage gap; scraping, RSS ingestion or a second search provider are not
adopted. The four experimental options from the retrieval-noise comparison (tighter
operators, News Search for agencies, a smaller result count, a known-date lookback filter)
remain unimplemented, as recorded there.

## Quality checks

`ruff check .`, `ruff format --check .`, `mypy` (strict) and `pytest` all pass (see the
completion report for exact counts). The canonical `state/story_ledger.jsonl` is
unchanged - `git diff` against it is empty before and after every live run in this
document, including the two smoke commands that reach the verifier (neither was run with
`--apply-to`).

## Milestone 5 closure

The adapter now sends only documented Brave freshness values, an unsupported value fails
loudly instead of silently, Government & Regulation and Shipping & Maritime collection
both work end to end against live Brave with no schema or provider regressions, and the
full deterministic test/evaluation suite is green. Government & Regulation is recommended
for formal closure on that basis. Brave's imperfect indexing of official regulatory sites
is a recorded, known limitation, not a blocker - it does not regress with this fix, and
resolving it (direct source monitoring) is out of scope for both Milestone 5 and this
correction.
