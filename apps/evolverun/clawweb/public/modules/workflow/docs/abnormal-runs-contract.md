# Abnormal workflow runs — read-only Service API

ClawWeb workbench calls `GET /api/workflows/:workflowId/abnormal-runs` when the
**异常流程** overview tab is open. This adds only a read: no DDL (including
indexes), background scheduler, timeout change, operation record, abort or
rerun endpoint is introduced. The web module and HTTP adapter do not call the
workflow engine. The workflow service owns the rule, its reader uses existing
run data, and app hosts inject verified identity and workflow/Bot read scope.

## Detection

- Production runs only (exclude trial runs in the existing release ledger).
- Both the run and its current node attempt must be recorded `running` and
  have no completion time. Queued, waiting, blocked and terminal runs are
  excluded, including a waiting run with a parallel branch still marked running.
- Compare the node attempt's valid Unix-seconds start (not before the Run's
  start) against a single server observation time. **At least 30 minutes**
  matches; elapsed Run time is not a substitute for missing node evidence.
- Partition by runtime node ID within the Run. Prefer the highest attempt
  before testing status or age; do not treat an older unfinished attempt as
  current. Conflicting records for one attempt are treated conservatively.
- One item per matching Run: the oldest matched attempt is shown, with a
  count of matched nodes. This is a projection-based suspicion, not a liveness
  verdict or an engine timeout; no automatic action follows. It cannot resolve
  all stale telemetry when the runtime has not persisted distinct attempts.

## Request and response

`query` is an optional trimmed literal substring (up to 120 characters) for
Run ID, or ID/title of any matching node. Search does not change the
representative node. `limit` defaults to 20, accepts 1–50. `cursor` is an
opaque keyset returned by this endpoint; omit it to run a new detection.
Pagination uses ascending node start then Run ID. It keeps the observation
clock fixed, not a database snapshot; concurrently completed runs can leave
the results. Use refresh to restart on the first page with a new clock.

`200` returns `{ observedAt, thresholdSeconds, items, nextCursor }`.
Times and durations are seconds. Each item contains `runId`, nullable
`workflowVersion` and `engine`, `matchCount` and
`node: { id, title, attempt, startedAt, elapsedSeconds }`. `title` can be null.
No origin identity, run input/output or credentials are returned.

- `400`: invalid input or a cursor not matching the workflow/search.
- `401`: no host-verified principal (browser-supplied user IDs do not grant access).
- `403`: authenticated but no workflow/run view scope.
- `503`: dependencies unavailable or query failed, not an empty result.

All responses are `Cache-Control: no-store`. Authorization is recalculated per
request and before pagination; Bot-restricted scopes require the authorized
Bot/owner pair (or an explicitly granted owner wildcard). Public standalone
has no verified identity resolver for this data and returns `401`, including
in loopback development; the enterprise host uses its verified identity
resolver. Before rollout, validate the query and its plan on the target
MySQL/OceanBase versions with the existing schema and indexes. Include
full-scope, exact and wildcard Bot scopes, Unicode keys, and paginated search.
