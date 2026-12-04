# Abnormal workflow runs — read-only Service API

ClawWeb workbench calls `GET /api/workflows/:workflowId/abnormal-runs` when the
**异常流程** overview tab is open. This is a read: no DDL (including indexes),
background scheduler, timeout change, operation record, abort or rerun endpoint
is introduced. The web module and HTTP adapter do not call the workflow engine.
The workflow service owns the rule; its reader uses existing run and node
projections. App hosts inject verified identity and workflow/Bot read scope.

## Detection

Both rules require a production Run recorded as `running`, a valid Run start
and no Run completion time. Queued, waiting, blocked, terminal and trial Runs
are excluded. The workbench defaults to **全部异常** and a **6 hour** flow
threshold. A match is evidence for investigation, not an engine timeout or a
liveness verdict. Neither rule triggers an automatic action.

| Kind | Detection and evidence |
| --- | --- |
| `node-long-running` (节点运行过久) | A current node attempt is recorded `running`, has no completion time, and has run **at least 30 minutes**. Its valid start must not precede the Run start. Show the oldest qualifying attempt and the number of matched nodes. |
| `flow-no-running-node` (流程运行过久（无运行节点）) | The Run is still recorded as `running` at scan time, its age since **Run start** has reached the selected threshold, and no current node attempt is running. A young running node also prevents this match. Show elapsed Run time, zero running nodes, and the latest recorded node completion if available. A Run with no node execution records can match. |

Partition by runtime node ID within a Run. The node kind uses only the
highest attempt and suppresses ties. For the flow kind, a current post-action,
tied latest attempts, or unrecognized current node status prevents a zero-node
inference. Manual retry can also reuse a lower attempt number. Only treat a
lower-numbered active row as stale if it clearly started before the highest
attempt; otherwise withhold the flow finding. These rules cannot recover
runtime state that the projection did not persist.

The recent completion is only diagnostic evidence: it does **not** start or
reset the threshold clock. The rule does not claim that there have been zero
running nodes continuously for the selected period.

## Request and response

- `kind`: `all`, `node-long-running` or `flow-no-running-node`. Omit it for
  the original node-only request and response shape.
- `flowThresholdSeconds`: valid with `all` or `flow-no-running-node` only. It
  defaults to `21600` (6 hours). Accepts integers from `1800` through `604800`
  (0.5 to 168 hours), in increments of `1800` seconds. It never changes the
  node threshold. The workbench offers 1/3/6/12/24 hour presets and custom hours.
- `query`: optional trimmed literal substring, up to 120 characters. Searches
  Run ID and the ID/title of any matched node for the node kind, or Run ID
  and the displayed last finished node's ID/title for the flow kind. Search
  does not change which node is shown.
- `limit`: defaults to 20, accepts 1–50. `cursor` is an opaque keyset returned
  by the endpoint. Results are ordered by evidence start ascending (attempt
  start for the node kind, Run start for the flow kind), then exact Run ID
  ascending. Each Run appears at most once. The cursor keeps the observation
  clock fixed, not the database snapshot; persisted state can change between
  pages. Refresh restarts at the first page with a new observation time.

`200` returns `{ observedAt, thresholdSeconds, items, nextCursor }` and adds
`flowThresholdSeconds` when the request includes flow detection. Both times
and durations are in seconds. Each item has a `runId`, nullable
`workflowVersion` and `engine`, plus the following evidence:

- Node: `kind: "node-long-running"` (omitted on the original response),
  `matchCount`, and `node: { id, title, attempt, startedAt, elapsedSeconds }`.
- Flow: `kind: "flow-no-running-node"` and
  `flow: { startedAt, elapsedSeconds, runningNodeCount, hasNodeHistory, lastFinishedNode }`.
  `runningNodeCount` is always `0`. `hasNodeHistory` distinguishes a Run with
  no execution records from one whose latest finished node is unavailable.
  `lastFinishedNode` is either `null` or `{ id, title, attempt, completedAt }`.

Node `title` can be null. No origin identity, Run input/output or credentials
are returned.

- `400`: invalid input or a cursor not matching the workflow, search, kind or
  effective flow threshold.
- `401`: no host-verified principal (browser-supplied user IDs do not grant access).
- `403`: authenticated but no workflow/Run view scope.
- `503`: dependencies unavailable or query failed, not an empty result.

All responses are `Cache-Control: no-store`. Authorization is recalculated per
request and before pagination; Bot-restricted scopes require the authorized
Bot/owner pair (or an explicitly granted owner wildcard). Public standalone
has no verified identity resolver for this data and returns `401`, including
in loopback development; the enterprise host uses its verified identity
resolver.

Before rollout, validate the flow-only and combined queries and plans on the
target MySQL/OceanBase versions with the existing schema and indexes. Include
full, exact and wildcard Bot scopes, Unicode keys, and paginated search. Serve
the new frontend with a backend that supports the new filters. The workbench's
node-only option uses the original request shape, so it remains usable while
serving instances are on mixed versions.
