# BaaS review instructions

These checks add to or tighten the root rules. Apply only the sections
implicated by the diff. Use the target branch's accepted BaaS ADRs and code
as the baseline for tracing the state owner, adapter, and repository. The
examples below are evidence to look for, not a mandatory test matrix for
every PR.

## Bot management and runtime state

- For Bot lifecycle or runtime-status changes, trace the public result back to
  the Bot record and the device/provider observation it depends on. Keep a
  persisted lifecycle state distinct from an observed connection or a running
  Engine. Check what callers see during provisioning, disconnect, and recovery;
  a missing observation must not turn into a successful start or stop.

## Publish gates and lifecycle transitions

- For provisioning, publish, stop, or destroy changes, trace the affected
  operation from its publish type and approval gates through provider attempts
  and callbacks to persisted Bot, device, record, and batch state. Compare the
  success path with a relevant partial failure or late/duplicate callback.
  Check that the callback applies to the current attempt and that retry or
  rollback cannot advance a gate or overwrite a newer or terminal state.
- For accepted device failures, keep publish record `SKIPPED` distinct from
  device `FAILED`: operator acceptance must neither claim the device is healthy
  nor make a provider call. If a batch resumes, check that never-executed work
  can run and completed batches are not replayed. Publish `SUCCESS` alone does
  not prove target capacity was reached.

## Tenant persistence and Bot credentials

- Follow the tenant from the authorized entry point through callbacks,
  recoveries, and scheduled jobs to the repository. Verify tenant ownership
  at the lookup that establishes resource scope. A downstream query by a
  resolved Bot, device, or publish ID need not repeat the tenant predicate if
  it cannot widen that verified scope. Do not treat an ID from an unverified
  request or callback as already scoped. Prefer evidence involving a valid
  resource ID from a different tenant over a missing-ID test.
- When changing API-key or principal mapping, check resource-key scope and Bot
  entitlement together. An explicit wildcard under the same `resource_key_id`
  can authorize a Bot without an exact row (ADR-0017). An empty mapping, no
  matching grant, or a wildcard belonging only to another key must not grant
  access. Check absent claims and normalization separately from mismatched
  targets; do not treat caller-supplied identifiers as verified claims.

## Device bindings, templates, and provider lifecycle

- For device binding queries, follow the personal or service Bot lookup to
  the selected binding and device records. For service Bots, verify that the
  draft, validating, and online paths preserve the requested Bot, owner, and
  environment at the owning lookup. A missing matching binding must not fall
  back to another stage or Bot. For template changes, check that an explicit
  UUID resolves to an online template for the same tenant; use the tenant's
  default only when no explicit template was supplied, not when it was invalid.
- For sandbox or runtime SPI changes, follow configuration and `bootstrap` to
  the affected implementation and caller. Check that bare mode still selects a
  supported provider, and compare semantics across affected implementations:
  what confirms readiness, what timeout leaves behind, and what a repeated
  cleanup does when the resource is already gone. Signature conformance alone
  does not establish behavioral compatibility.
- For desktop/local PaaS changes, trace the authenticated machine connection
  and owning replica through command routing and response correlation. Check
  reconnect and late disconnect handling: stale cleanup must not erase the
  replacement connection or route a command to the wrong owner. A persisted
  device status is not proof its management connection is reachable.

## Run execution, sessions, and result callbacks

- Trace queue claim, execution, terminal result persistence, owner-fenced
  queue completion, and callback in `bot_run` and `callback`. A deadline or
  abort requests cancellation; it does not establish a terminal result. A
  session-busy requeue or failed result write must not notify completion. Check
  the race between a worker and the timeout sweep: a late worker must not
  replace a terminal result, and a run with a fresh owner heartbeat remains
  the owner's responsibility. Queue completion and HTTP delivery are not one
  transaction; review retries without assuming exactly-once notification.
- For admission changes, verify that the historical QPM setting still limits
  concurrent running entries per Bot, and that a queued run's deadline still
  includes time spent waiting. For caller-instance session routing, follow the
  selected binding: the status-only branch may reuse a live instance but must
  not provision one. For polling changes, keep the API-key, Bot policy, and
  stored key-prefix checks on the same run returned to the caller; a live Engine
  observation is not the persisted message result.

## Chat, interactions, and runtime observation

- For WS/A2A changes, follow the selected transport and `AsyncChatClient`
  through reconnect and cleanup instead of repeating the static transport
  boundary gate. Check that replacing the main connection does not discard
  healthy fallback sessions, while full close releases both. For a changed
  terminal-event path, check that cleanup works even without a waiting caller.
  An ACK, waiter timeout, or cancellation is not proof the Engine run ended.
- For BCN/SSE interaction changes, follow the public interaction ID from
  stream output to resolve and poll. Check that internal record IDs do not
  replace it. For abort, trace the authorized Bot and target run separately;
  an interaction ID alone does not establish the scope of cancellation.
- For runtime observation, preserve Bot authorization and session affinity;
  compare event sequences only within a run generation. Missing or stale
  observations are not proof that execution stopped and must not on their own
  trigger a replay.

## Session file sharing

- Trace the session transfer ticket separately from Bot Device File Transfer.
  For complete, cancel, status, share-link, or delete changes, check the scope
  enforced by the calling route and dispatcher. In session-scoped calls, a
  valid transfer ID from a different tenant or session must not expose ticket
  status or yield a link. Only a `DONE` ticket is eligible for sharing.
- For upload changes, check both relevant completion paths: single-part needs
  the staged object; multipart needs uploaded parts and provider completion
  before the ticket reaches `DONE`. Inspect retry and state races: repeated
  completion or deletion must not reopen a terminal ticket, and a concurrent
  cancel must not be overwritten by an unconditional status write. If URL
  projection changes, check that upload and share links still work through the
  configured proxy without exposing internal storage endpoints or credentials.

## Platform configuration, health, and scheduled work

- For system config changes, verify that reads and writes use the intended
  environment and key; a setting in one environment must not silently change
  another. For plugin or job settings, follow the effective value into the
  component selected by bootstrap rather than relying on a config API response.
- For health-check changes, verify the device source for personal versus
  service Bots and the checker for the selected provider. Keep unavailable or
  unsupported observations distinct from healthy/active results; a passing
  service probe does not show that the selected Bot or sandbox is ready.
- For scheduler, retry sweep, TTL, or run recovery changes, follow task
  registration, lock acquisition, and persisted work across replicas and
  restarts. Check the lock scope and expiry, per-attempt budgets, and the
  effect of overlapping executions. A lease does not guarantee exactly-once
  effects; verify that retries or overlaps cannot advance or clean up the
  wrong resource. For run recovery, check that reclaiming stale work does not
  drop pending entries or exceed the per-Bot concurrency limit.
