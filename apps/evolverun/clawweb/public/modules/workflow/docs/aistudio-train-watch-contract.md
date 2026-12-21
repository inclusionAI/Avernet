# AIStudio training watch: browser status and diagnostics

ClawWeb projects the persisted watch into the existing browser DTO for
`GET /api/runs/:flowId/nodes/:nodeId/aistudio-train` and the successful manual
poll response. The [projection](../server/contracts/aistudio-train.ts) does not
query AIS or change the node, workflow, or watch phase.

- `lastStatus` preserves allowlisted AIS statuses, including the AIS failure
  value `error` (matched case-insensitively). Other non-null status text is
  redacted to `unknown`; `null` remains `null`.
- `lastError` is a display-only watch diagnostic. The exact watcher message
  `AIStudio status unknown` becomes `AIStudio returned an unrecognized status`:
  AIS returned a status the watcher could not interpret. Other non-null
  diagnostics retain the redacted `AIStudio status query failed` fallback;
  arbitrary diagnostic strings are never returned. `null` remains `null`.
- The card displays AIS status, watch phase, and server-owned node status
  separately. A watch diagnostic does not assign a node outcome.

## Empty polls across Bots

For signed `GET /api/internal/aistudio-train-watches/due` requests on MySQL
and ZDAS, the [repository](../server/repositories/aistudio-train-watch-repository.ts)
shares one validated set of active Bot/Owner IDs per database handle. The
30-second window starts with the metadata scan; hits do not extend it. An
absent owner needs no payload query. For present owners, the repository
reads current JSON with an exact owner match and evaluates time, leases,
manual requests, cursors and run liveness on every request. No response
or permission decision is cached.

A committed create, CAS or manual request invalidates the local snapshot.
If another process creates the first active watch for an owner, a cached
absence can delay discovery on this process for up to 30 seconds, plus the
wait for the next poll. This also applies to manual requests for that new
watch. A scan failure propagates instead of returning an empty result.
SQLite reads stay transaction-local. A one-shot MCP recovery scan at the
maximum supported epoch also bypasses the cache: unlike a normal poll, an
empty result can put the consumer to sleep until its next dispatch.
The [query-count tests](../server/repositories/__tests__/aistudio-train-due-cache.test.ts)
cover concurrent callers, expiry and overlapping writes. No schema or wire
change is required; older polling clients benefit independently.
