# Flex processing for verification

`config/models.yaml` → `stages.verification.service_tier` selects the processing tier
(ADR-0033). It was enabled as `flex` on 2026-10-20. Do not change it, and do not update the production pin,
outside this procedure.

## What the smoke test measured (2026-10-18)

Forty retained verification packets (the 2026-10-17 and 2026-10-18 Dailies, six of seven
domains) were replayed sequentially through the real `CandidateVerifier` and
`OpenAIProvider(service_tier="flex")`, with the first twelve also run on Standard straight
after, over about 24 minutes (09:30 to 09:54 UTC). Telemetry was in memory; nothing touched
PostgreSQL, the ledger or Brave.

| | Flex (40 calls) | Standard (12 paired) | Production Standard (163 calls) |
|---|---|---|---|
| Median latency | 27.9 s | 7.8 s | 8.0 s |
| p90 / p95 | 59.9 s / 69.7 s | 16.0 s / 19.6 s | 12.1 s / 13.9 s |
| Max | 87.8 s | 19.6 s | 37.8 s |
| Mean estimated cost per call | $0.0112 | $0.0250 | $0.0236 |
| Reported tier | `flex` 40/40 | `default` 12/12 | `default` |
| Failures, capacity 429s, fallbacks | 0, 0, 0 | 0 | 0 |

Flex was about 3.2 times slower per call (median of paired ratios). Paired decisions agreed
11 of 12, report eligibility 12 of 12; the one difference was NEW against MONITOR on a
Government case, within the stochastic variation this pipeline already has. Cost at the same
tokens is exactly half; the sample's mean was a little lower still because its outputs were
shorter.

**Not measured:** a capacity refusal never occurred, so the fallback is proven by tests with
scripted responses only and the real refusal body is unseen. The sample ran in the
afternoon Dubai time, not at the 05:00 Dubai schedule.

## Enable

1. Merge the PR and update the production pin through `docs/operations/vps_production.md`.
2. Confirm `health.sh` and a fresh backup (cutover runbook).
3. In `config/models.yaml`, set `service_tier: flex` under `verification`. Nothing else.
4. Let the scheduled Daily run.

## Check after the first Flex Daily

```sql
-- tiers actually served, by stage
SELECT stage, service_tier, count(*), round(sum(estimated_cost_usd), 4)
  FROM dailydigest.provider_calls WHERE run_id = :run AND stage = 'verification'
 GROUP BY 1, 2;
-- capacity refusals and fallbacks (a 429 followed by a served request of one logical call)
SELECT logical_call_id, retry_number, http_status, error_code, service_tier
  FROM dailydigest.provider_calls
 WHERE run_id = :run AND stage = 'verification' AND (http_status = 429 OR retry_number > 0);
-- latency
SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms),
       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)
  FROM dailydigest.provider_calls WHERE run_id = :run AND stage = 'verification' AND success;
```

Expected: every successful verification row `flex`; any `default` row is a fallback or a
Flex request served on Standard and is priced as Standard. Compare the run's total with
`provider_calls` before and after.

## Roll back

Set `service_tier: standard`. The next run sends the same requests as before Flex existed. No
data, schema or ledger state is involved, and a half-finished run is handled by the normal
failed-attempt rules.

## Failure behaviour

| What happens | What the provider does |
|---|---|
| 429 with "resource unavailable" in `code`, `type` or `message` | One Standard request at once; rest of the call stays Standard; no attempt spent |
| Timeout, connection error, 5xx | Same-tier retry, as today; never Standard |
| Ordinary 429, or any 429 not clearly a capacity refusal | Same-tier retry with `Retry-After`; fails the run when attempts run out |
| `insufficient_quota` | `ProviderQuotaExhaustedError`, never retried, never a fallback |

If the first Flex Daily fails with an exhausted rate-limit on verification, check
`provider_calls.error_code` of the 429s. If it is OpenAI's capacity refusal worded differently,
extend `_is_flex_capacity_refusal` with that wording (and a test) rather than loosening it.
