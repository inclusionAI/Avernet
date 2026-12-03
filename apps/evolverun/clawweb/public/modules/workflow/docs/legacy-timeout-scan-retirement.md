# Temporary containment: disable legacy timeout discovery

Date: 2026-12-03. Scope: the root internal runs list route only.

Emergency-only change. No new endpoint, no new timeout implementation, no changes
to latest Mind code. Revisit timeout design later; existing independent local/node
timers are not disabled. The only product change is an early empty-list response,
not a complete timeout fix.

## Temporary running-list response

`GET /api/internal/runs?status=running` returns HTTP 200 and the normal JSON
list envelope, without calling any repository or database:

```json
{ "success": true, "data": [], "total": 0, "limit": 50, "offset": 0 }
```

`limit` and `offset` retain the route's existing parsing and defaults, including
its maximum limit of 200. A `workflowId`, `identityKey`, `botId`, claimed Bot
header, or client-version header cannot opt out of the empty response. The
shortcut also applies when the repository/database is not configured. There is
no configuration escape hatch, version negotiation, or new caller header.

The comparison applies to a **single string** `status` query parameter, trimmed
and compared case-insensitively: `Running` and URL-encoded surrounding spaces
also receive the empty response. This avoids common database-collation aliases
reaching the repository. Normalization is only for this comparison; other status
values are passed through unchanged. Empty, comma-separated, or repeated
mixed-status query values are not reinterpreted as a running-only scan.

## Containment scope versus generic read availability

Old API timeout pollers that discover candidates using this running-only list
receive **no runs/workflows**. This temporarily removes candidate discovery for
the old global watchdog's total-flow timeout scan, including its non-recovery
scan, through this entrypoint. That scan can no longer obtain orphaned/foreign
running flows from this list. The watchdog code and its timers are not changed;
this does not shut down every timeout path. No replacement scan or timeout
controller is introduced.

Unchanged background only: the existing new ClawMind runtime enumerates local
journal candidates and reads individual runs by ID. That runtime and its timeout
code are not modified or delivered by this patch. **No new endpoint, v2 API,
client protocol, or authentication mechanism is added.** Any new runtime or API
design is deferred to separate work.

Generic read availability is deliberately preserved:

- `GET /api/internal/runs/:flowId` still returns the actual stored run, including
  its real running status and state fields.
- `GET /api/internal/runs/:flowId/state` still returns the mirrored state JSON.
- Waiting, blocked and historical/terminal-status list queries retain their
  existing behavior.
- A list without `status` still uses the repository and can return running rows.
  Empty/mixed-status query shapes also retain their previous behavior; this is
  not a blanket filter over generic reads.
- Existing flow-control-disabled shortcuts are unchanged: blocked queries and
  waiting queries with parsed limit greater than five return empty lists;
  approval waiting queries with smaller limits remain available.
- Repository methods, public/dashboard routes, write endpoints, and other old
  APIs are not filtered or disabled by this change.

Consumers must not treat the empty list as evidence that no flows are running.
Use the existing by-ID reads for a known run's actual state.

## Deliberate limitations

This is temporary list-discovery containment, **not Bot authentication, authorization, ownership
verification, execution fencing, or a general timeout-write defense**. Claimed
Bot fields/headers do not establish identity. No direct-SQL defense or cache
invalidation is implemented. Old clients using direct SQL, local timers, generic
lists, or already-known flow IDs are unaffected by this list shortcut; their
remaining write/control endpoints are unchanged.

Cached candidates/responses and in-flight list or timeout/write requests can
still exist. The patch cannot undo local aborts or prior timeout effects. It
therefore does **not** guarantee that every old Bot version can never time out
a run, nor that all legacy timeout behavior has stopped. Deployment and fleet
verification are separate work; this slice performs neither deployment nor
historical run repair.

## Rollout verification and rollback

**Not deployed:** this change has only been implemented and tested locally.
After a separately authorized rollout, verify **every ClawWeb replica** returns
the empty envelope for the root `status=running` list, regardless of workflow,
identity/Bot query fields or claimed headers. Check that known by-ID details and
other list queries still behave normally; one passing replica is not fleet proof.

Observe the affected legacy timeout callbacks for at least **five minutes** after
all replicas are verified, checking for a quiet window from the blocked discovery
path. This observation is not proof that all timers are disabled: cached
candidates and in-flight callbacks may still arrive, and independent local/node
timers remain unchanged. Investigate any continuing callbacks rather than
claiming fleet-wide timeout safety from a quiet window alone.

Rollback restores the legacy running-list discovery and its timeout risk. It
requires an explicit operator decision; do **not** automatically revert merely
because a running backlog remains. Running rows remaining visible in generic or
by-ID reads are expected under this containment.

## Focused regression coverage

`server/routes/internal/__tests__/legacy-running-list-disabled.test.ts` exercises
real Express routing over HTTP in the Vitest Node environment. It checks empty
running-list envelopes with pagination, workflow/identity/Bot query fields,
claimed headers and missing database; absence of repository calls; normalized
scalar values; preserved detail/state responses; other statuses, status-absent
and mixed query forwarding; and the existing flow-control shortcuts.
