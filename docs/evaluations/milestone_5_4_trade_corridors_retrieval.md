# Milestone 5.4 - Trade Corridors: Brave vs Exa retrieval sub-test

**Status:** evidence only. There is no provider change: Brave remains the production
default and Exa remains shadow only (ADR-0016). This is a deliberately small check,
because corridor searches are semantically broad and a neural index might behave
differently. It is not another provider study.

## Setup

| | |
|---|---|
| Command | `python -m daily_digest.verification.shadow --domain TRADE_CORRIDORS --skip-official --max-verify 3` |
| `RUN_NOW` | `2026-09-24T09:24:41Z`; window 7 days |
| Queries | 5, the same text to both providers: `corridor:middle-corridor`, `corridor:iraq-development-road`, `corridor:india-middle-east-europe-economic-corridor`, `theme:rail-sea-intermodal`, `theme:red-sea-land-bridge` |
| Brave | production adapter, `count=10`, `freshness=pw` |
| Exa | `type: "auto"`, `numResults: 10`, `startPublishedDate = RUN_NOW - 7d` |
| Extraction | `gpt-6-luna`, the Trade Corridors profile, separately per provider |
| Verification | `gpt-6-sol` (high) on the first 3 candidates per provider; evidence from Brave for both arms; empty ledger |
| Raw report | `evals/results/brave_vs_exa_shadow_20260924T092441Z.json` (gitignored) |

## Results

| | Brave | Exa |
|---|---|---|
| Queries / errors | 5 / 0 | 5 / 0 |
| Results (per query) | 41 (8.2) | 50 (10.0) |
| Unique URLs / repeated | 39 / 2 | 49 / 1 |
| Inside window / undated | 41 / 0 | 50 / 0 |
| Unique domains | 38 | 42 |
| Top-1 / top-3 domain share | 10% / 15% | 6% / 14% |
| Top domains | en.wikipedia.org 4, caliber.az 1, newscentralasia.net 1 | caspianpolicy.org 3, timesofindia.indiatimes.com 2, thenationalnews.com 2 |
| First-party results (configured official, carrier or competitor domain) | 1 (2%) | 4 (8%) |
| Luna calls / candidates / per 10 results | 39 / 10 / 2.44 | 49 / 12 / 2.40 |
| Sol-verified | 3: 2 NEW, 1 MONITOR | 3: 3 REJECT |
| Useful / report-eligible / trackable | 3 / 2 / 2 | 0 / 0 / 0 |
| Mean search latency | 0.34 s | 2.0 s |
| Provider-reported search cost | not reported | $0.035 |

**Usage:**

| | Brave arm | Exa arm |
|---|---|---|
| Evidence searches (Brave) | 9 | 6 |
| Luna calls / input / output tokens | 39 / 114,915 / 8,994 | 49 / 145,151 / 14,069 |
| Sol calls / input / output tokens | 3 / 13,307 / 2,818 | 3 / 10,960 / 2,372 |

## Developments

The shadow command's lexical matcher reported both 0, only Brave 1, only Exa 0 and 2 for
manual review. Reviewed by hand:

| Development | Brave | Exa |
|---|---|---|
| Etihad Rail and AD Ports Fujairah-ICAD rail service (NEW, report-eligible) | yes (2 verified articles) | extracted as a candidate, not among its first 3 verified |
| MSC agreement linking its network with Kazakhstan's Port of Kuryk (MONITOR) | yes | not verified |

Exa's first three verified candidates were all REJECTed. This run's report did not yet
record their headlines. The shadow report now keeps every verified candidate's verdict,
rejected ones included, so a rerun would show them.

## Reading

- **Source concentration.** Both providers spread results widely: top-1 domain share was
  10% for Brave and 6% for Exa. Neither showed the single-outlet dominance Exa showed on
  competitor queries in Milestone 5.3 (infomarine.net 25%).
- **First-party and official coverage.** Exa returned more pages on configured
  first-party domains (4 vs 1), consistent with Milestone 5.2's finding that Exa reaches
  official pages Brave's sweeps miss. With 5 queries, that is an observation, not a
  measurement.
- **Candidate yield.** Yield per result was level (2.44 vs 2.40 per 10 results). Useful
  verified yield favoured Brave in this run (3 vs 0 of 3 verified). The first-3 cut is in
  query order, so this mostly reflects which articles each provider ranked first for the
  Middle Corridor query.
- **Provider-unique developments.** No Exa-only development was found. The one Brave-only
  development (MSC-Kuryk) is a Central Asian port agreement at the domain's edge.
- **Commentary-heavy results for both.** Named-corridor queries return analysis, policy
  commentary and encyclopaedic pages on both providers. Extraction's rejection of these is
  what keeps the domain precise.

The conclusion is unchanged from Milestone 5.2: more shadow data before any provider
decision. Nothing here argues for blending, routing or switching.
