# Milestone 5.5 - Economic Zones: Brave vs Exa retrieval sub-test

A small, one-run comparison, because zone and operator searches might behave differently
from the domains measured before. It is evidence only: **Brave remains the production
default**, and nothing was switched, blended or routed.

## Setup

| | |
|---|---|
| Command | `python -m daily_digest.verification.shadow --domain ECONOMIC_ZONES_INDUSTRIAL_CITIES --skip-official` |
| Run | 2026-09-24 15:16 UTC, window 2026-09-17 to 2026-09-24 (7-day freshness) |
| Queries (5, identical text to both providers) | `zone:khalifa-economic-zones-abu-dhabi`, `zone:sohar-freezone`, `zone:saudi-authority-for-industrial-cities-and-technology-zones`, `theme:gcc-zone-expansion`, `theme:anchor-tenant` |
| Pipeline after search | identical: Luna extraction with the Economic Zones profile, Brave evidence gathering, Sol verification (up to 8 candidates per provider) |

## Results

| | Brave | Exa |
|---|---|---|
| Results (in window) | 15 (15) | 50 (50) |
| Unique domains | 14 | 41 |
| Top-domain share / top-3 share | 13% / 27% | 4% / 12% |
| First-party results (configured zone, competitor or official domains) | 0 | 3 (6%) |
| Luna candidates | 3 (2.0 per 10 results) | 9 (1.8 per 10 results) |
| Sol decisions | NEW 1, STALE 2 | NEW 3, STALE 5 |
| Useful developments (NEW/UPDATE) | 1 | 3 |
| Report eligible / trackable | 1 / 0 | 3 / 2 |
| Search latency (mean) | 0.56 s | 2.47 s |
| Provider-reported search cost | - | $0.035 |

## Developments

| Development | Brave | Exa | Verdict |
|---|---|---|---|
| GalvaHub starts hot-dip galvanising at Metal Park, KEZAD | yes | yes | NEW, reportable, not trackable |
| SABIC Agri-Nutrients takes FID on a new ammonia and urea complex at Jubail | - | yes (two outlets) | NEW, reportable, trackable (both copies) |
| Orbitworks KEZAD satellite production | yes (two outlets) | - | STALE (the facility opened in 2025) |
| Jotun, Al Jazeera Steel, Tubacex, OQ PTA/PET, ASG Plastic | - | yes | STALE: older tenant investments on pages dated inside the window |

## Reading

- **Exa reached more of the zone ecosystem.** It returned more results, from more varied
  and more first-party domains, on the same five queries. Brave's `site:`-free zone queries
  returned about three results each.
- **The provider-unique finding was Exa's.** The SABIC AN Jubail FID was the only trackable
  development either provider found this week. Brave missed it.
- **Exa's extra volume was mostly older tenant news.** Five of its eight verified
  candidates were STALE: announcements from earlier years on pages whose own date fell
  inside the window. Freshness filters page metadata, not event recency (architecture
  §7.1a). Verification caught every one.
- **The duplicate finding** (SABIC AN under two names) is recorded in the verification
  baseline as a limitation of the duplicate layers, not of either provider.

This is consistent with the Milestone 5.2 finding that the providers are complementary,
with Exa reaching pages Brave's queries miss. It is one run of five queries, and it is not
grounds to change the default. It adds to the shadow data M5.2 asked for.
