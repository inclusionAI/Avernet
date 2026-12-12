# Durable short-batch queue checkpoints

## Coding spec
Persist mutable business progress in nullable JSON-text `business_ext` on `ac_task_queue`. Keep original `payload` unchanged. TaskRecord exposes business_ext=None by default. Reschedule and repository reschedule accept only business_ext for checkpoints: None preserves, {} clears, mappings replace atomically in the existing holder/deadline-guarded PENDING/run_at/claim-release UPDATE. Deadline retirement, failed ownership, serialization and transaction rollback must not advance progress.

Add optional runtime-checkable HandlesTaskRecord.handle_task(TaskRecord), dispatched by Worker for opted-in handlers. Registry registration remains TaskHandler; legacy handle(payload), Reschedule and Retry retain their prior call shape. No reflection, ContextVar, claim/lease/lock policy or candidate-default changes. Keep repository under1000 lines.

## Schema and rollout
Add nullable TEXT business_ext to ORM and fresh CREATE SQL; provide dated additive ALTER SQL for existing deployments. Apply column before new code. Old NULL rows begin fresh; do not copy checkpoint from payload. Do not execute migration against a deployed database in this task.

## Review and verification
Real SQLite/Worker tests verify cross-worker progress/clearing with byte-for-byte unchanged nonempty input, NULL/None preservation, stale-holder rejection, deadline retirement, serialization failure, transaction rollback, legacy dispatch and safe diagnostics. Run queue/repository, architecture, Ruff and diff checks; full suite and coverage after review. Existing prior payload-based review/test reports are historical evidence and do not validate this revision.

## Integration
Enterprise refresh explicitly processes five instances concurrently and persists progress via business_ext after each batch. Public queue remains domain-neutral; Teclaw exclusions stay in its existing enterprise adapter. Root owns fresh release rebase, single-commit squash and updates to the existing PRs; no merge or deployment.
