# Accepted revision: business_ext checkpoint storage

## Requirement
Replace the unmerged payload-based checkpoint design with nullable JSON-text business_ext on ac_task_queue. payload remains the original business input and must never be changed by rescheduling. Preserve five candidates/five concurrent refreshes, two-second inter-batch rescheduling, fixed round cutoff/start and hourly completion policy.

## Public contract
TaskRecord gains business_ext: dict | None = None. Reschedule and repository reschedule accept business_ext: dict | None; None preserves, {} explicitly clears, a mapping replaces. Remove this PR's payload replacement API entirely. Store business_ext atomically with existing holder-scoped status/run_at transition; serialization/commit/ownership failures cannot partially update either state or input. Retry remains unchanged.

An optional runtime-checkable HandlesTaskRecord Protocol provides handle_task(task: TaskRecord) -> TaskOutcome. Worker dispatches that method for opted-in handlers, otherwise retains handle(payload) exactly. Registry registration and existing handlers are unchanged. Caller lifecycle retains handle(payload) for the existing contract but reads checkpoint exclusively through handle_task/task.business_ext. No reflection, global ContextVars or generic execution context.

## Schema and rollout
Follow existing task queue TEXT JSON storage. Update initial CREATE schema and add dated additive ALTER TABLE SQL for existing deployments. Apply column before new code; do not execute production SQL in this task. Old NULL rows start a fresh scan; no rewriting/copying payload, no runtime schema fallback.

## Validation
Real SQLite cross-worker continuation must prove original nonempty payload is byte-for-byte unchanged while business_ext advances/clears. Cover NULL/None preservation, {}, wrong holder, deadline retirement, serialization failure and rollback. Keep legacy handle(payload), Retry and Reschedule kwargs compatible. Exercise actual five-Caller identity isolation and stop/cancellation behavior. Run narrow tests, independent review, full public/corp coverage and actual remote CI. Existing CI failures require original logs before attributing root cause; no lowered gates or unrelated fixes.

## Delivery
Update the existing public PR to REL20261201 and keep one commit after rebasing onto a fresh release snapshot. Enterprise integration is tracked separately. No merge or deployment.
