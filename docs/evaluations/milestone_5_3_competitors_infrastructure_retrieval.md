# Milestone 5.3 - Competitors & Infrastructure: Brave vs Exa retrieval sub-test

**Status:** evidence only. There is no provider change: Brave remains the production
default and Exa remains shadow only (ADR-0016).

This is a small, entity-heavy check on whether competitor searches change the Milestone
5.2 picture
([`milestone_5_2_brave_vs_exa_shadow.md`](milestone_5_2_brave_vs_exa_shadow.md)).

## Setup

| | |
|---|---|
| Command | `python -m daily_digest.verification.shadow --domain COMPETITORS_INFRASTRUCTURE --skip-official --max-verify 6` |
| `RUN_NOW` | `2026-09-24T08:07:42Z`; window 7 days, inclusive by date |
| Queries | 6 configured competitor queries, the same text to both providers: AD Ports Group, PSA International, Hutchison Ports, ICTSI, APM Terminals, COSCO Shipping Ports |
| Brave | production adapter, `count=10`, `freshness=pw` |
| Exa | `type: "auto"`, `numResults: 10`, `startPublishedDate = RUN_NOW - 7d`, highlights only |
| Extraction | `gpt-6-luna`, the Competitors & Infrastructure profile, run separately per provider |
| Verification | `gpt-6-sol` (high) on the first 6 candidates per provider; evidence from Brave for both arms; no stories to shortlist against |
| Raw report | `evals/results/brave_vs_exa_shadow_20260924T080742Z.json` (gitignored) |

## Results

| | Brave | Exa |
|---|---|---|
| Queries / errors | 6 / 0 | 6 / 0 |
| Results (per query) | 31 (5.2) | 59 (9.8) |
| Unique URLs / repeated URLs | 30 / 1 | 58 / 1 |
| Inside window / undated | 31 / 0 | 59 / 0 |
| Unique domains | 24 | 31 |
| Top-1 / top-3 domain share | 10% / 26% | **25% / 47%** |
| Top domains | enterpriseam.com 3, en.wikipedia.org 3, worldcargonews.com 2 | infomarine.net **15**, worldports.org 8, dataportuaria.com 5 |
| First-party results (configured competitor, carrier or official domain) | 1 | 1 |
| Luna calls / candidates / per 10 results | 30 / 8 / 2.58 | 58 / 15 / 2.54 |
| Sol-verified | 6: 5 NEW, 1 STALE | 6: 3 NEW, 3 STALE |
| Useful / report-eligible / trackable | 5 / 5 / 3 | 3 / 3 / 3 |
| Useful per Sol call | 0.83 | 0.50 |
| Mean search latency | 0.48 s | 2.16 s |
| Provider-reported search cost | not reported | $0.042 |

**Usage:**

| | Brave arm | Exa arm |
|---|---|---|
| Evidence searches (Brave) | 18 | 17 |
| Luna calls / input tokens / output tokens | 30 / 79,512 / 9,612 | 58 / 155,318 / 16,359 |
| Sol calls / input tokens | 6 / 26,346 | 6 / 25,644 |

## Distinct useful developments, reviewed by hand

The shadow command's lexical matcher reported both 0, only Brave 5, only Exa 3. Reviewed
by hand, the picture is as follows.

| Development | Brave | Exa |
|---|---|---|
| AD Ports Group ownership consolidation: tender-offer acceptances of about 23% taking the acquirer to about 98.93%, on course for delisting | yes (1 article, "L'imad acquires…") | yes (3 articles, "ADQ…") |
| Etihad Rail and AD Ports freight-rail service linking Fujairah Terminals with ICAD | yes (3 articles) | no |
| ICTSI secures a US$1 billion loan to fund port expansion projects | yes | no |

- **Brave found 3 distinct useful developments; Exa found 1.**
- The ownership story is very likely the same underlying development in both arms. The
  numbers and stage match, but the headlines name different acquirers ("L'imad" and
  "ADQ"). That is why the matcher missed it. The relationship between the two names is
  not established by the snippets, so this is a manual judgement, marked as such.
- Exa's other 3 verified candidates were judged STALE.

## Reading

- **Exa returns more results, but more concentrated and less fresh-useful.** It filled
  every query, and a quarter of its results came from one aggregator
  (`infomarine.net`). More of its verified candidates were stale restatements.
- **Neither provider reached first-party competitor pages well in a 7-day window:** one
  result each. That matches Milestone 5.2's finding that fresh first-party content is
  sparse at this window, whatever the provider.
- **Exa costs more to run here too:** twice the Luna calls for fewer useful developments,
  plus 4x search latency and a direct per-search charge.

**What this adds to the provider question: evidence for Brave remaining the default.**
On entity-heavy competitor queries, Exa showed no advantage in this run. It gives no
further support to a hybrid for this domain; M5.2's hybrid hint was specific to official
news-agency sweeps.

This is one run and one window of 6 queries, and all but one development involve one
competitor, so it does not overturn M5.2's "more shadow data" recommendation. No provider
default changed.

## Limitations

- One run, 6 queries, a 7-day window, and a news week dominated by AD Ports Group.
- Only 6 candidates per provider were verified, so 2 of Brave's 8 and 9 of Exa's 15 were
  not judged.
- No stories exist to deduplicate against, so repeated articles about one development
  each score as NEW. Distinct counts above are by hand.
- The same asymmetries as M5.2 apply: the providers count the date window from different
  clocks, Exa's publication dates are estimates, and the Boolean query syntax was written
  for Brave.
