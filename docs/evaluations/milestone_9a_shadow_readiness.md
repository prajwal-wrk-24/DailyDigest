# Milestone 9A - Shadow Operation Readiness

*Draft: the gates below were frozen and committed before the live readiness run. The
results are recorded in a later commit.*

## Frozen objective gates (set before the live readiness run)

Only objective operational failures can fail M9A. Digest length, story selection and
wording are M9B's human review and are never a gate here (ADR-0028).

| Area | Gate |
|---|---|
| Provider | exhausted credit (`insufficient_quota`) classified non-retryable, one attempt |
| Provider | auth and quota errors never retried |
| Provider | transient retries bounded (3 attempts) and the attempt count observable |
| Run safety | deterministic run id; a completed run's record persists |
| Run safety | a repeated completed window is a no-op: no ledger write, no second digest, no model call |
| Run safety | a failed run is never COMPLETED; a blocked run is never COMPLETED |
| State | shadow state persists across separate executions (separate clones) |
| State | the canonical ledger is byte-identical before and after every run |
| State | concurrent mutation is serialised (workflow) and a lost race fails safely (push refused, nothing overwritten) |
| Collision | a blocked run keeps its diagnostics and writes no digest; the procedure is documented |
| Early warning | early-signal gates (frozen in commit `8d033a4`): developing recall >= 90%, established-future recall = 100%, weak false positives = 0, schema = 100%, provider failures = 0, invented dates = 0 |
| Early warning | every accepted extraction baseline the calibration touched still passes its gates |
| Reporting | the Daily and Weekly shadow commands complete; the Weekly reads retained daily runs; review artefacts exist |
| Workflow | a manual workflow exists; no recurring schedule is enabled |
| Live smoke | one live Daily shadow run on real Brave, Luna and Sol completes on isolated persistent state, and the same window rerun returns `ALREADY_COMPLETED` with the branch head unchanged |
