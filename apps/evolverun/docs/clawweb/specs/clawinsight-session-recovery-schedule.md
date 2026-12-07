# Self-healing scheduling and capacity

Task and Step remain the business and execution history. `insight_session_recovery_schedule` contains one active scheduling record per Task. No columns are added to either shared table.

## Lifecycle

- Creating a Task reserves capacity and creates its scheduling record in the same transaction.
- Waiting for an Owner does not end the business Task. An existing AIS can continue after confirmation. Once it exits, the Task keeps a dormant scheduling record without occupying execution capacity.
- An ended execution flag, canceled Step or expired lease alone does not prove AIS exit. Exit reconciliation checks execution Steps and, when needed, the provider outside the transaction; it compares the Task, schedule generation and Step facts again under the Task lock before releasing capacity. Confirmed provider exits and known pre-dispatch failures are recorded on their own execution Step, so advancing to another execution or provider history expiration cannot lose that evidence.
- A continuation without capacity keeps its business state and feedback. Its next admission attempt is deferred; no execution is dispatched and no automatic-resume attempt is consumed.
- Automatic effect resumption retains its independent concurrency slot, time window and attempt limit. An undispatched reservation is associated with the Task and `effectResumeSlot.firstExecutionNo`; launch attaches the actual execution identity using Task CAS.
- Finished Tasks are removed from the scheduling table after all execution and slot obligations have settled. History is never copied into this table. Late callbacks must not recreate a settled record.

## Reads and consistency

The existing `session_recovery_maintenance` distributed lease still owns periodic business maintenance. Existing observation, retry and effect-resume actions remain in the task service. The shared AIS execution monitor is unchanged.

The due index is `(control_plane_env, next_check_at_ms, task_id)`. Fully migrated maintenance selects at most 100 due records in batches of 20 within a 60-second selection budget, with a fixed cutoff and keyset cursor. It loads Task state only by selected ID. Dormant records have a null due time. Capacity retry delays only start eligibility, never observation or effect-window deadlines.

Capacity is indexed by `(capacity_state, quota_pool, owner_id, bot_id, target_env)`. Bot counts include both pools and both control planes. Legacy pool classification remains explicit; an invalid pool fails admission. Effect concurrency uses `(control_plane_env, effect_slot_held, task_id)`.

Task writes, execution retirement and effect-slot settlement update the schedule in the same transaction, with Task-before-schedule lock order. Heartbeat lease renewal does not rewrite the schedule. Admission for creation and resumption shares the existing process worker; the accepted cross-process soft quota semantics remain. Routing configuration is checked under a shared configuration lock before reservation commits; AIS calls occur outside transactions.

Actual effect-policy changes trigger a bounded, restartable walk of the private scheduling table. The cursor is stored in `ce_app_config` under `session_recovery_schedule_cursor_<control-plane>`. Slot claims changing configuration version alone do not trigger this walk. This refresh does not fill missing records or scan Task history. An unavailable effect policy is distinct from a disabled policy: it prevents new policy decisions but does not block independent exit or slot cleanup. Invalid quota configuration still rejects admission; maintenance skips only its optional capacity prefilter. Failed per-task checks are logged and rescheduled with a 30-second delay guarded by row identity/version, so a bounded scan can reach later tasks without overwriting a concurrent wake-up.

## Rollout

1. Apply the dedicated-table DDL in the managed database. The schema migration also covers local initialization.
2. Deploy the independent writer PR, which keeps existing scheduling and quota reads.
3. After all writers have upgraded, the operator backfills and verifies historical records using separately reviewed SQL. There is no code-side backfill or fallback scan.
4. Deploy the reader PR with routing disabled. Configure `ce_app_config.config_key=session_recovery_schedule`, `enabled=1`, and JSON `{"all":false,"bots":[]}`. Each whitelist entry contains exact `entity_id`, `bot_id` and target `env` values. Increment the configuration version when changing it.
5. Verify the selected Bot's records before adding it to the whitelist. Verify all records before setting `all=true`.

During gray rollout, the old maintenance scan remains for non-migrated Bots. A single SQL snapshot counts the disjoint union of migrated capacity records and non-migrated unfinished Tasks; the presence of a schedule row is never the routing criterion. Gray rollout therefore does not claim to eliminate the old scan globally. The new queue has its own 60-second/100-candidate budget after the legacy pass, so legacy processing cannot consume that budget.

`repositories/repair/session-recovery-schedule-migration.ts` owns the temporary configuration parser, target matching, SQL scope construction, commit-time routing checks and route-aware deferral. Admission, quota and maintenance call that boundary; the schedule repository has no rollout configuration dependency. After validation, delete that module, remove callers’ legacy branches and configuration checks, and retain the permanent new-table queries and capacity deferral. Transactional Task/schedule writes remain. Rolling routing backward restores the old unfinished-Task quota meaning and can miscount active terminal rechecks; it requires draining/reconciling these executions and verifying the old capacity view first, not blindly toggling the flag.

## Validation boundary

Tests cover atomic projection writes, no resurrection after cleanup, mixed quota counts, deferred Owner continuation, effect attempts, stale exit checks, and the generated due query's SQLite plan. Managed OceanBase plans and concurrent configuration-lock behavior require validation after the dedicated table exists. Local SQLite results are not production performance evidence. No production DDL, backfill, routing switch or live Bot operation is part of these PRs.
