# ADR-0020: Pin exclusive Bot updates to one active device

## Status

accepted

## Date

2026-12-02

## Applies to

all

## Context

A Bot UUID can select one of several historical Bot rows. Its regular update
workflow snapshots every eligible device of the selected row. An automated
caller that has diagnosed one physical sandbox needs a way to prove what the
update will affect. A read followed by an ordinary update permits another
publish to change the device scope between those calls.

## Decision

Extend the existing devices read with the optional `require_exclusive=true`
query. A response carries `X-BaaS-Exclusive-Device-Inventory: 1` only when
the current update target has one active ARCA device, one live owning
relation, and one physical route across the environment. The proof response
returns only the caller's inventory. Any alias vetoes the proof. An exclusive
active replacement also carries `X-BaaS-Exclusive-Update-Publish-Id` when its
stored guarded publish and sandbox match the current physical route. Provider
properties remain masked in the response body.

`POST /api/v1/bots/{bot_uuid}/update-exclusive-device` runs the existing UPDATE
workflow and requires `expected_recovery_target` with the device UUID and
provider sandbox route. BaaS rechecks the scope under its Bot publish lock,
pins the device in the UPDATE records, and checks the pin again before the
batch changes the device. The drain only reads session counts. The transition
to UPDATING and its config write are conditional on the old sandbox, and the
worker checks that exact sandbox again before provider calls after the drain.
Result writes use the same physical identity, switching to the newly created
sandbox once the replacement is persisted. A delayed start-hook callback
carries that new physical route so an operator's later rebind cannot receive
its status. This guarded workflow disables automatic device attempt retries and stores its request correlation in existing workflow
metadata. The current publish-detail endpoint returns the recorded request
ID for read-only reconciliation. The separate route lets mixed releases
fail closed when an old server receives the guarded request.

## Consequences

- **Positive:** The guarded caller can distinguish an accepted operation and
  verify a single device from a later worker. The regular UPDATE route still
  accepts its existing request and runs its existing workflow.
- **Negative:** An ambiguous or shared provider inventory cannot use the
  automatic path. The caller must observe or route it to manual handling.
- **Risks:** Normal BaaS publishes are serialized by the Bot publish lock. An
  operator with direct database or provider access must respect the active
  workflow while it prepares its device update.

## Evidence

- community: `src/secbaas/community/adapters/web/routers/bot_service/management_router.py`
- community: `src/secbaas/community/core/repository/device/_orm_repository.py`
- community: `src/secbaas/community/core/service/publish_manage/_publish_service.py`
