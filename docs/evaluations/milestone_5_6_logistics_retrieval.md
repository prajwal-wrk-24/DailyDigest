# Milestone 5.6 - Logistics: Brave vs Exa retrieval sub-test

A small, one-run comparison, because company-led logistics searches might behave
differently from the domains measured before. It is evidence only: **Brave remains the
production default**, and nothing was switched, blended or routed.

## Setup

| | |
|---|---|
| Command | `python -m daily_digest.verification.shadow --domain LOGISTICS --skip-official --max-verify 6` |
| Run | 2026-09-24 19:18 UTC, window 2026-09-17 to 2026-09-24 (7-day freshness) |
| Queries (5, identical text to both providers) | `competitor:dhl-group`, `competitor:kuehne-nagel`, `competitor:aramex`, `theme:contract-logistics`, `theme:cold-chain` |
| Pipeline after search | identical: Luna extraction with the Logistics profile, Brave evidence gathering, Sol verification (up to 6 candidates per provider) |
| Configuration | including the `GWC Group` aliases (commit `a04d45f`) |

## Results

| | Brave | Exa |
|---|---|---|
| Results (in window) | 26 (26) | 50 (50) |
| Unique domains | 24 | 29 |
| Top-domain share / top-3 share | 8% / 19% | 28% / 38% (linkedin.com 14 of 50) |
| First-party results (configured competitor, zone or official domains) | 1 (4%) | 7 (14%) |
| Luna candidates | 3 (1.15 per 10 results) | 8 (1.6 per 10 results) |
| Sol decisions | STALE 3 | NEW 1, STALE 5 |
| Useful developments (NEW/UPDATE/MONITOR) | 0 | 1 |
| Report eligible / trackable | 0 / 0 | 1 / 0 |
| Search latency (mean) | 0.34 s | 1.84 s |
| Provider-reported search cost | - | $0.035 |
| Luna / Sol calls | 26 / 3 | 46 / 6 |

## Developments

| Development | Brave | Exa | Verdict |
|---|---|---|---|
| ASMO (the Aramco-DHL joint venture) signs pipe logistics agreements with three OCTG manufacturers | - | yes | NEW, reportable, not trackable |
| GWC's two new UAE subsidiaries | yes (three outlets) | yes (two outlets) | STALE in every copy: GWC's own release was earlier |
| GWC's Al Nakheel cross-docking facility in Jeddah | - | yes | STALE |
| Swisslog automating a warehouse for a Saudi aviation MRO facility | - | yes | STALE |
| LogiPoint and Al Rajhi Capital financing MoU for a South Jeddah logistics park | - | yes | STALE |

## Reading

- **Exa reached more first-party pages** (7 vs 1) and produced the only provider-unique
  useful development. That is consistent with M5.2 and M5.5.
- **Exa's volume was concentrated and mostly old.** 14 of its 50 results were LinkedIn
  posts, and five of its six verified candidates were STALE.
- **Brave's company queries returned about five results each**, with no dominant domain.
- **Company identity held across providers.** Every GWC copy, from either provider and
  under "GWC" or "GWC Group", was judged STALE once GWC's own site was reachable through
  the registry. In the first smoke run before the alias, one copy was not (see the
  verification page).
- **Two Exa candidates were weak extractions**: a financing MoU and a supplier's
  automation contract. The verifier caught both. Live extraction precision is lower than
  the fixture's.

This is one run of five queries, and it is not grounds to change the default. It adds to
the shadow data M5.2 asked for.
