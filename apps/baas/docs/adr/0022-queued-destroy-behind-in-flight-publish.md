# ADR-0022: Queue a DESTROY behind an in-flight publish instead of refusing it

## Status

accepted

## Date

2026-12-21

## Applies to

community

## Context

[ADR-0005](0005-gated-publish-pipeline.md) allows one non-terminal publish per
Bot and rejects a second one with `PublishConflictError` (`409
PUBLISH_CONFLICT`). That rule is right for mutation-vs-mutation collisions: two
CREATE/UPDATE/SCALE publishes targeting the same Bot must not interleave.

It is wrong for a delete. A caller has no other way to remove a Bot, so
refusing the DESTROY leaves the Bot — and whatever the in-flight publish is
about to start — in place with no owner. On the simulator, a DELETE arriving
during a CREATE was refused, the upstream release path swallowed the refusal,
the Bot was soft-deleted anyway, and the CREATE later finished `SUCCESS` and
left a sandbox pod that no Bot row and no reaper refers to. The same window
exists for UPDATE and SCALE_UP.

Two properties make a queued DESTROY safe to create immediately:

- Plan materialisation happens at request time, not at execution time. CREATE
  materialises device rows in `create_bot`; SCALE_UP materialises them inside
  `create_publish`. So the DESTROY's batches and records can be planned from
  the device set as it is known at creation, and only device *status* moves
  while it waits.
- `destroy_device_by_uuid` treats an already-`RELEASED` or missing device as
  success, so a device the blocker retired before the DESTROY ran is not a
  failure.

The alternative — resolving the blocker on the delete path — would let a
delete cancel a publish that other callers are polling, and the 60s stale
threshold is too coarse to reuse as a delete gate.

## Decision

A DESTROY never conflicts with a running publish. When the classifier meets a
non-terminal publish of a different type, DESTROY is created normally and
recorded as queued at `extra_config["wait_for_publish_id"]`; every other type
mismatch keeps raising `PublishConflictError`.

The queue is a wait edge, not a new status: the queued publish stays `PENDING`
and keeps its planned batches and records.

- `approve_stage` does not execute a queued publish; it re-reads the response
  and returns. `execute_stage` refuses to dispatch device work for one even if
  it somehow reached `ACTIVE` (defense in depth).
- Release is automatic only for a publish carrying `extra_config["auto_approve"]`.
  A queued publish without it stays `PENDING` until an operator approves it, so
  the queue can never approve work nobody approved.
- The terminal write of a blocker (`complete_publish`, stage-failure and
  callback-failure paths, `reject_publish`, `revoke_publish`,
  `_transfer_and_complete`) dispatches the waiters in-process. A failure there
  is logged, never raised: the durable `PublishRetrySweepTask` tick re-derives
  the same set from the database and is the recovery path for a restart in
  between, and it force-`FAILED`s a blocker that outlived
  `DEFAULT_PUBLISH_LEVEL_TIMEOUT_SECONDS` so one stuck publish cannot pin a
  delete forever.
- `destroy_bot` does not stamp `DESTROYING` on a queued DESTROY. The status is
  written when the queue releases, immediately before teardown, so a Bot that
  is still being started or updated does not read as dying. For the same
  reason `complete_publish` leaves `DESTROYING`/`RELEASED` alone instead of
  writing `ACTIVE`.
- A publish that reached a terminal status before its batch dispatched its
  devices fails those undispatched records instead of starting sandboxes
  nobody will finish.

Enumeration of a blocker's waiters uses the `*_including_deleted` lookups: an
UPDATE transfers devices to a new generation and soft-deletes the source Bot
row, so the plain lookups would miss both the blocker's Bot and the
generations a waiter can live on.

## Consequences

**Positive:** The delete path has no conflict outcome, so the leak it caused
is unreachable. Mutation-vs-mutation collisions still get the 409 the API
documents, and no schema change or new status is introduced.

**Negative:** A DESTROY's `PENDING` lifetime now depends on another publish
finishing — up to the publish-level timeout when that publish is stuck. The
queue adds one `extra_config` key that callers can read but must not set.

**Risks:** Releasing relies on a status write reaching the waiter. The sweep
covers a lost in-process wake-up but runs on its own interval, so a queued
delete can be delayed by one tick rather than starting instantly. Reading
`auto_approve` from `extra_config` couples the queue to that flag; a caller
that switches to a manual approval model after queueing keeps manual
semantics (waiter stays `PENDING`), which is the safe direction.

## Evidence

- `src/secbaas/community/core/service/publish_manage/_publish_service.py`
  (`_blocking_publish`, `_hold_queued_publish`, `_refuse_queued_execution`,
  `_publishes_queued_behind`, `_dispatch_publishes_waiting_on`,
  `_resolve_stalled_publish`, `sweep_waiting_publishes`, `_execute_create_batch`,
  `complete_publish`)
- `src/secbaas/community/core/service/bot_manage/_bot_management_service.py`
  (`destroy_bot`, `_mark_destroy_started`)
- `src/secbaas/community/core/service/scheduler/_tasks/_publish_retry_sweep_task.py`
- `src/secbaas/community/core/repository/publish/_orm_repository.py`
  (`list_non_terminal`)
- `tests/unit/core/service/publish_manage/test_publish_service_queue.py`
- `tests/e2e/asgi/baseline/test_publish_queue_destroy.py`
- `tests/e2e/contracts/test_bot_guards.py` (BAAS-BOT-002, the unchanged
  scale-collision contract)
- [`docs/flows/publish-lifecycle.md`](../flows/publish-lifecycle.md)
