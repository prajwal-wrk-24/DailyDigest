# Milestone 5 - Government & Regulation retrieval noise: controlled comparison

The Government & Regulation smoke run returned mostly undated or old legislation pages.
This page compares four proposed mitigations against the current Brave strategy. **No
change was implemented.** The comparison found that the root cause is none of the four
options, and that recall cannot yet be measured.

## Method

- **Run date:** 2026-09-23. The lookback is `collection.freshness_days` (7 days), so the
  cutoff is 2026-09-16.
- **Queries:** six current Government & Regulation queries.
  - Themes: `uae-cabinet-decree-law`, `customs-rules`.
  - Regulator and legislation sweeps: `dubaicustoms.gov.ae`, `uaelegislation.gov.ae`.
  - News-agency sweeps: `wam.ae`, `spa.gov.sa`.
- **Variants:** each variant issues its own Brave calls, 20 in total. No other search
  provider was used.
- **Extraction:** every unique result (110) went through the real Government & Regulation
  `CandidateExtractor` (`gpt-6-luna`) **once**, so every variant is scored on identical
  extraction decisions. Luna usage was 110 calls, 250,321 input tokens and 24,760 output
  tokens.
- **Projected Sol calls:** one per Luna candidate, which is what verification would
  spend.
- **Current relevant:** a candidate whose known publication date or extracted event date
  falls inside the lookback.
- **Scope:** a scratch script, not committed. No application code, configuration or
  Shipping behaviour changed.

## Results

| Variant | Results | Inside lookback | Stale (known date, older) | Undated | Luna candidates = projected Sol calls | Current relevant |
|---|---|---|---|---|---|---|
| **Current** (Web, count 10, `freshness=pd7`), 6 queries | 60 | 0 | 18 | 42 | 21 | 0 |
| Diagnostic: documented freshness `pw`, 6 queries | 11 | 11 | 0 | 0 | 0 | 0 |
| Current, 4 official-source sweeps only | 40 | 0 | 10 | 30 | 13 | 0 |
| **1. Tighter `intitle:` operators**, same 4 sweeps | 40 | 0 | 9 | 31 | 7 | 0 |
| Current, 2 agency sweeps only | 20 | 0 | 10 | 10 | 7 | 0 |
| **2. News Search for agencies** (`pd7`) | 10 | 0 | 10 | 0 | 1 | 0 |
| 2. News Search for agencies (`pw`) | 0 | 0 | 0 | 0 | 0 | 0 |
| **3. max_results 5** (current top 5 per query) | 30 | 0 | 8 | 22 | 8 | 0 |
| **4. Reject known dates outside the lookback** (on current) | 42 | 0 | 0 | 42 | 18 | 0 |
| 3 + 4 combined | 22 | 0 | 0 | 22 | 7 | 0 |

Relevant-result retention is **NOT_MEASURABLE** for every option: the current strategy
retrieved no current relevant development, so the denominator is zero. Following the
project's evaluation convention, a zero denominator does not count as "no recall loss".

## Findings

**1. Root cause: the freshness value is not a documented Brave value.**
`BraveSearchProvider` sends `freshness=pd{n}`, which is `pd7` for this configuration.
Brave documents `pd` (24 h), `pw` (7 d), `pm` (31 d), `py` (365 d) or
`YYYY-MM-DDtoYYYY-MM-DD`. The evidence is consistent with Brave ignoring `pd7`: none of
the 60 current results is inside the lookback, while the documented `pw` returns only
in-window pages. This lives in the shared adapter, so it applies to **Shipping &
Maritime collection too**. It was not changed, because that would change Shipping
search behaviour.

**2. A working freshness filter does not rescue Government & Regulation.**
With `pw`:
- every `site:` sweep of an official source returned zero results;
- the one theme that returned anything produced 11 fresh results that were all
  off-topic (Wikipedia, travel, appointments);
- Luna correctly extracted none of them.

Brave's index carries no reliable recent `page_age` for these official sites. With a
working filter, mandatory sweeps would read NO_NEW_CONTENT, which cannot be told apart
from index lag.

**3. Option 1, tighter operators.** Candidates fell from 13 to 7, but stale and undated
counts did not fall (10/30 became 9/31). The `intitle:` terms selected older decrees, for
example 2017 and 2021 resolutions, rather than newer material. The reduction is
selectivity, not freshness.

**4. Option 2, News Search for the agencies.** Everything News returned for WAM was dated
but old, the newest being 27 August, which suggests the News index lags about four weeks
for this site. SPA returned nothing, so SPA coverage would be lost entirely.

**5. Option 3, max_results 5.** This halves results and cuts candidates from 21 to 8, a
62% Sol reduction. The stale share (27%) and undated share (73%) are unchanged. That is
proportional truncation, not noise reduction, and it would cut real results equally.

**6. Option 4, known-date lookback filter.** It removes all 18 stale results and 3 of 21
candidates, a 14% Sol reduction. It does not touch undated results, which are 70% of the
set and produce most candidates. It only enforces what the configured freshness was
meant to do. On this sample it lost nothing, but that cannot be shown safe with a zero
relevance denominator. Brave's `page_age` can also reflect a page's last modification
rather than first publication. If finding 1 is fixed, most of its effect would be
redundant.

## Decision

**No change implemented.** None of the options shows a clear noise reduction with
demonstrated retention, because retention is not measurable on this sample, and the
largest source of noise is the freshness format in the shared adapter.

## Recommended next steps (for decision)

1. **Correct the freshness format in `BraveSearchProvider`**, mapping 1/7/31/365 days to
   `pd`/`pw`/`pm`/`py` or using an explicit date range. This changes Shipping collection
   too, so it needs an explicit decision and a Shipping re-run.
2. **Decide how Government & Regulation's official-source sweeps should be judged when
   Brave's index has no recent dated pages.** For example, run the sweeps unfiltered and
   let verification judge staleness (today's behaviour, costing Sol calls), or accept
   NO_NEW_CONTENT. Direct source monitoring (brief section 4.2) is the durable answer
   for official sites, and it is a later milestone.
3. **Repeat this comparison over several days after step 1**, so that the relevant-result
   denominator is non-zero before adopting Option 3 or Option 4.

## Addendum (Milestone 5.1)

Step 1 above is done: `BraveSearchProvider` now maps `freshness_days` to Brave's
documented `pd`/`pw`/`pm`/`py` codes and raises rather than sending an undocumented value
(`FRESHNESS_CODES` in `providers/brave.py`; `docs/architecture.md` §7.1a). Both Government
& Regulation and Shipping & Maritime were smoke-tested afterward - see
`milestone_5_1_freshness_fix_regression.md` for the queries, the freshness parameter
actually sent, and what changed and did not change in retrieval.

**Steps 2 and 3 are still open**, by design: this task was scoped to the freshness defect
alone, and the comparison above (options 1-4) remains unimplemented until a live run with
a non-zero relevant-result denominator can show one of them preserves recall.
