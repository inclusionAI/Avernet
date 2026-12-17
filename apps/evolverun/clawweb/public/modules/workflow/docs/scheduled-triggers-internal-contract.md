# Internal scheduled-trigger contract

`/api/internal/scheduled-triggers` is the ClawMind scheduler Service API.
In the public ClawWeb bootstrap it is mounted only when the trusted host passes
`enableSignedScheduler: true`. The route is protected by the shared internal
engine rate limit and the required Ed25519 engine signature middleware; it is
not a browser or unsigned development API.

## Request field compatibility

ClawMind sends **snake_case** for CRUD and **camelCase** for occurrence writes. The server accepts both spellings for the
same operation:

| Meaning | camelCase | snake_case |
| --- | --- | --- |
| trigger identity | `triggerId` | `trigger_id` |
| workflow | `workflowId` | `workflow_id` |
| Pack | `packId` | `pack_id` |
| cron expression | `cronExpression` | `cron_expression` |
| parameters | `paramsJson` | `params_json` |
| concurrency | `maxConcurrent` | `max_concurrent` |
| enabled | `enabled` | `enabled` |
| last occurrence | `lastFireTime` | `last_fire_time` |
| next occurrence | `nextFireTime` | `next_fire_time` |

The following operations are covered by this compatibility rule:

- `POST /api/internal/scheduled-triggers`
- `GET /api/internal/scheduled-triggers?workflowId=...`
- `PUT /api/internal/scheduled-triggers/:triggerId`
- `PUT /api/internal/scheduled-triggers/:triggerId/enable`
- `PUT /api/internal/scheduled-triggers/:triggerId/disable`
- `PUT /api/internal/scheduled-triggers/:triggerId/fire-times`

If both spellings are present with different values, the request is rejected
with HTTP 400 rather than choosing one value nondeterministically. Response
rows retain the historical database snake_case shape for existing callers.

`GET /due?now=<epoch-ms>` reads enabled triggers through that inclusive cutoff.
`GET /workflow/:workflowId/running-count` returns `{success:true,data:{count}}`
for running and blocked runs. `PUT /:triggerId/fire-times` requires both times
(null or nonnegative epoch milliseconds) and returns `data.affected:true` on
success. A create can supply its initial next occurrence; updates to the cron,
timezone, enabled state and next occurrence are written in one statement.

`maxConcurrent` defaults to `1` when omitted. The API-mode scheduler obtains a
workflow-wide running count and must treat a count of one as full capacity for
the default limit; a failed count read is an error, not an available slot.

The cross-boundary route contract is exercised in
[`scheduled-triggers.test.ts`](../server/routes/internal/__tests__/scheduled-triggers.test.ts).
