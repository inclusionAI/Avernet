# Preserve routine trigger reasons

## Goal and boundary
The runtime may acknowledge a trigger with `ran=false` and a controlled reason
such as `already-running`. The OpenAPI log projection currently replaces it
with `cron_api_failed`, and its response projection omits the reason entirely.
Preserve these business outcomes without exposing arbitrary provider text.

Existing chain: runtime result → Cron relay → routines log/response projection.
Allowed changes: routines converter/schema, owning API documentation and tests.
Do not change runtime execution, target selection, auth, persistence or providers.

## Contract and implementation plan
- Preserve existing completed/failed/unknown trigger status for compatibility.
  A failed trigger attempt does not imply failure of an already-running task.
- Add optional `RoutineRun.reason`: controlled trigger/failure category when
  reported for an unexecuted trigger; null for successful/missing reasons.
- Preserve `already-running`, `not-due`, `invalid-spec` in the existing reason
  whitelist. Arbitrary upstream strings remain `cron_api_failed`.
- Reuse the existing `openapi.routines.request/success/failure` logs and projection;
  do not add generic log filters or duplicate events.
- Apply the same projection to single and per-instance batch trigger results.

## Test plan
1. Add failing handler/projection tests for known reasons, unknown private text,
   success and absent reason, and per-instance results.
2. Implement the smallest converter/schema change and update the API contract.
3. Run affected routines and real endpoint suites, static checks and diff checks.
4. Independent review and regression gates run before PR creation.

## Review and delivery
No new external calls or dependency edges. Diagnostic evidence must show known
business reasons survive while private reason text is absent from logs/JSON.
Source PR targets GitHub dev with one focused commit; no runtime deployment or
OCB gitlink update is part of this change.
