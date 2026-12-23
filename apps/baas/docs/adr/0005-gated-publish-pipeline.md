# ADR-0005: Multi-stage gated publish pipeline

## Status

accepted

## Date

2026-10-26

## Applies to

all

## Context

Deploying bot changes to production is the highest-risk operation BaaS
performs; an unreviewed batch push or an unnoticed failed device would be
unacceptable. The platform therefore models deployment as an explicit pipeline
(`PublishType` docstring: "Types of publish operations per D-06") with
per-type stages and approval gates, rather than as a single API call.

## Decision

Run every deployment through a publish pipeline with per-type stages and
stage-gate approvals:

- **Types** (`PublishType`): `CREATE`, `UPDATE`, `RESTART` (gated pipelines),
  `SCALE_UP`, `SCALE_DOWN`, `DESTROY`, `STOP`, `UPDATE_DEVICE` (direct,
  single-batch, zero gates).
- **Stages for gated pipelines**: `PREPUB` (1–2 device validation) →
  `GRAY` (gray environment) → `PROD_FIRST_BATCH` (first production batch,
  pause) → `PROD_OTHER_BATCH`; gates: 3 for CREATE/UPDATE, 1 for RESTART,
  0 for direct types. Auto-compact reduces stages when device count is
  smaller than the stage count.
- **Statuses**: `PENDING → ACTIVE → APPROVING → …` with terminals
  `REJECTED / FAILED / SUCCESS / REVOKED` (ADR-0004); each batch records
  `BatchStatus` incl. `ROLLED_BACK`, and each device attempt records
  `PublishRecordResult` (`PENDING → PROCESSING → SUCCESS | FAILED`).
- **Recovery**, not surgery: retries re-run the full per-device lifecycle
  under an explicit per-request budget (`_publish_retry_orchestrator.py`),
  and a scheduled sweep advances timed-out device attempts
  (`PublishRetrySweepTask`, ADR-0014); `RESTART` can target
  `all` or only `unhealthy` devices (`RestartScope`).
- **Recovery invariants** (a retried `UPDATE` is the hard case):
  - *Recoverable evidence*: a `PENDING` batch is outstanding work, not a
    failure, so `_stage_failures_recovered` accepts it — but at least one
    batch must be `COMPLETED`, and a cleanup record in a `COMPLETED` batch
    blocks recovery because that device never re-ran.
  - *Clone reclaim*: failure cleanup releases the `PENDING` clone to free the
    unique key. A recovered publish reclaims it (`reclaim_pending_clone`)
    before advancing; when a competing generation owns the slot, recovery
    stops instead of transferring relationships onto a tombstone.
  - *Reopen before retry*: a manual retry of a `FAILED` `UPDATE` reopens the
    publish to `ACTIVE`, reclaims its clone, and requeues never-run cleanup
    records and their all-cleanup batches before dispatching, so a retried
    device cannot report success on a publish that stays `FAILED`. A
    competing generation holding the clone slot refuses the retry
    (`UPDATE_RETRY_BLOCKED`).
  - *Success ordering*: an `UPDATE` with a clone completes relationship
    transfer and writes `SUCCESS` in one ORM session/transaction
    (`complete_update_transfer(..., publish_id=publish_id)`): relationships
    move, the old bot is marked `RELEASED` and soft-deleted, the new bot
    becomes `ACTIVE`, and the publish row becomes `SUCCESS` together, so
    either all of it lands or none. An `UPDATE` whose source has no devices
    retires the source without a transfer and still completes `SUCCESS`.
  - *No empty-stage advance*: a stage under evaluation with zero batches is
    not complete; `all()` over an empty set must never advance the pipeline.
- The admin/audit surface (`_admin_service.py`) exposes submit/approve/
  reject/revoke so gates are enforceable through the API.
- **Terminal-eligible devices**: `DESTROY` and `STOP` target every
  non-`RELEASED` device (`terminal_eligible_devices`), not only `ACTIVE`
  ones. A `PENDING`, `FAILED`, `STOPPED`, `OFFLINE`, or `UPDATING` device may
  still hold a sandbox or provider record, so it is a teardown target rather
  than a blocker; residue left by an earlier failed publish must not prevent
  a later `DESTROY`. A `DESTROY` whose devices are all `RELEASED` completes as
  an idempotent no-op; `STOP` does not take that no-op path. `CREATE`,
  `UPDATE`, `UPDATE_DEVICE`, `SCALE_UP`, and `SCALE_DOWN` keep their stricter
  `ACTIVE`-only eligibility.

## Consequences

**Positive:** progressive rollout with human checkpoints; failure scope is
bounded by batch; retry semantics are explicit and budgeted; the audit trail
exists per device attempt.

**Negative:** deployments are slower and need an approver; more moving parts
(records, batches, orchestrator, sweep) to operate.

**Risks:** gate fatigue leading to rubber-stamping; mitigated by making
`PROD_FIRST_BATCH` results (per-device failures) visible in the approve step.

## Evidence

- community: `src/secbaas/community/api/publish_manage/_enums.py` — types, stages, gates, batch/record enums
- community: `src/secbaas/community/core/service/publish_manage/_publish_service.py` — pipeline execution and UPDATE completion
- community: `src/secbaas/community/core/repository/bot/_orm_repository.py` — atomic `complete_update_transfer` (relationships, bot states, publish `SUCCESS`)
- community: `src/secbaas/community/core/service/publish_manage/_publish_retry_orchestrator.py` — retry budgets
- community: `src/secbaas/community/core/service/publish_manage/_admin_service.py` — approval surface
- community: `src/secbaas/community/core/service/scheduler/_tasks/_publish_retry_sweep_task.py` — timed-out attempt sweep
- enterprise: `README.md` — legacy publish tables (history; community enums are the authority)