# bot_dormant

Personal managed-cloud Bot dormancy, recycling and reactivation. Teclaw,
desktop and service Bots are outside the managed dormant lifecycle.

## Context Boundary

```yaml
purpose: "Personal Bot dormant scanning, recycle safety and reactivation admission."
provides:
  - BotDormantRecycleOperationProtocol
  - BotDormantRecycleServiceProtocol
  - BotDormantActivateServiceProtocol
  - ActivateBotService
  - DormantBotService
  - RecycleOperations
  - RecycleLifecycle
  - ManagedRecycleRuntime
consumes:
  - PassportPlugin
  - DatabasePlugin
  - HttpClient
  - BotRepository
  - BotRecycleRepositoryProtocol
  - BotRestartLockRepositoryProtocol
  - EngineProvisioningStrategy
  - RecycleServices
  - TaskQueueService
  - BaasRecycleRuntime
internal_dependencies:
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.common_config
  - agentclaw.community.core.service_bot
  - agentclaw.community.core.task_queue
  - agentclaw.community.core.repository.protocols.bot
  - agentclaw.community.kernel.lifecycle
  - agentclaw.community.plugin_api
  - agentclaw.community.log
  - agentclaw.community.utils
```

### Change impact

Confirmed-fastdisk AICoding Bots use durable `bot.recycle` admission, read-only
operation queries and guarded activation, retaining the existing release success criterion. Non-coding
Bots and AICoding Bots without confirmed fastdisk use the original synchronous
recycle path and do not create a queue/journal state.
`recycle_task.py` is the single worker; `recycle_service.py` owns the facade and
pinned release runtime. Neutral journal/contracts live in the existing
`bot_management/engines/restart_contract.py`; no extra table or state machine is added.

Only the backup precondition dispatches an engine strategy. AICoding owns the
existing live-mount probe, helper, failure switch, receipt policy and backup budget;
default engines do none of those operations. Shared dormant code must not import
`engines.aicoding` or interpret its backup configuration. Scheduled scans, real
internal ops, and OpenAPI requests all share `submit()`, which selects synchronous
recycle or durable async admission; dry-run remains a preview without queued work.
Recycle notifications are written only after recycle succeeds (post-`recycle()` for
the sync path, and inside the `RecycleRepository.finish()` completion transaction
for the async path). External governance input (`ac_bot_dormant_external_input`)
processing has been removed; the table itself is untouched.

Blocking backup failure or release failure changes only the operation to FAILED,
not the serving Bot state. On synchronous release failure (`stop_bot` returning
`False`), `RecycleBotService` logs and includes the pre-call `binding_id`/`device_id`
in `RecycleReleaseFailed` without modifying `BotService.stop_bot`. Passport freeze
failures do not revert a completed `RECYCLED` transition; instead they record
`ext["dormant_passport_freeze"]` and a `PASSPORT_FREEZE_FAILED` error audit (no
automatic retry), and activation clears the marker after a successful unfreeze. Activation retries
only `PassportError` on the unfreeze call: up to three attempts with 1s and 2s
backoff, logging a WARNING per failed attempt; other errors fail fast. A
persistent failure re-raises into the existing activation rollback (status
returns to RECYCLED, no additional freeze is attempted, the freeze marker is
not cleared, and `start_bot` is not called).
A successful release call proceeds directly to completion; there is no additional
physical-status polling. In-flight operations veto conflicting lifecycle operations
for every engine. Completion/audit atomicity belongs to the recycle repository, not
HTTP adapters. All three Bot types use the same activation claim/rollback while
preserving existing provisioning; `claim_activation` records
`ext["dormant_reactivation"] = {"claimed_at": ..., "claim_id": ..., "phase": "CLAIMED"}`
and permits reclaim of stale pre-start `REACTIVATING` bots (`binding_id is None`,
`phase != "STARTED"`) after the 15-minute lease expires. Before unfreezing
Passport or calling `start_bot`, the activation worker verifies live claim
ownership (`verify_activation_claim`) and crosses an atomic row-locked fence
(`begin_activation_start`, marking `phase = "STARTED"`), while
`activation_rollback` guards rollback by matching `claim_id` so an expired
worker cannot trigger duplicate allocations or overwrite a newer claim.

### Internal manual recycle

- `POST /api/internal/dormant/recycle-one` keeps the existing JSON inputs:
  required `bot_id`/`owner_id`, `dry_run=true` by default, and optional `reason`.
  There is no caller-selected async parameter. The existing Bearer auth is unchanged.
- With `dry_run=false`, only confirmed-fastdisk AICoding Bots use the shared async
  worker. A new or duplicate unresolved operation returns `202` and `{ok: true, data: ...}` with
  `bot_id`, `owner_id`, current `status`, `changed`, `operation_id`, `phase`,
  `dry_run=false`, and `run_id` as an alias of `operation_id`. This is admission,
  not completion. Already RECYCLED without unresolved work returns `200`,
  `changed=false`, and null operation/run identifiers; it starts no new work.
  Preview retains its existing `200` result, notification preview and audit.
- `GET /api/internal/dormant/bots/{bot_id}/recycle-operations/{operation_id}`
  requires `owner_id` as a query parameter and the same internal authentication.
  Its `{ok: true, data: ...}` uses the shared projection: `bot_id`, `owner_id`,
  `operation_id`, `bot_status`, `phase`, `error_code`, `message`, `warning`.
  `200` means the read succeeded, including `FAILED`; new tasks finish as
  `SUCCEEDED` or `FAILED`. Legacy `NEEDS_CONFIRMATION` records remain readable
  but are not replayed or repaired. The GET never advances
  work. Only the latest handle is retained; missing, replaced or out-of-scope
  Bot/owner/environment/tenant handles return `404`.
- `GET /api/internal/dormant/pending-notifications` returns pending real (`dry_run=0`)
  notifications ordered by `gmt_create ASC`. Before returning rows:
  - Pending `warn` rows older than 24 hours are marked `send_status='cancelled'`
    (`stale`) and omitted.
  - `scan_policy.push_scope` (`"allowlist"` default | `"all"`) and
    `push_allowlist_owners` gate delivery. Under `"allowlist"`, only allowlisted
    owners are returned and an empty list returns `[]`; non-allowlisted rows remain
    `pending` until superseded by a newer warn or expired by the 24h TTL.
  - Pending `recycle` rows created before `policy.gate_effective_from` or older
    than 72h (`RECYCLE_STALE_TTL_HOURS`) are bulk-cancelled before push-scope
    filtering so historical backlog rows cannot resurface on full rollout.
  - Pending `recycle` rows whose matching non-deleted (`is_delete=0`) Bot in
    the current `env` and `avernet_tenant` (latest by `gmt_modified DESC, id DESC`)
    is missing or no longer `RECYCLED` are cancelled.
- `POST /api/internal/dormant/mark-sent` transitions notification delivery status:
  - `pending` + `success=true` → `sent` (`error_msg=None`); `pending` + `success=false` → `failed` (requires `error_msg`).
  - `failed` + `success=true` idempotently promotes the row to `sent` and clears `error_msg` for non-`warn` notifications and for `warn` notifications within the 24-hour `WARN_STALE_TTL_HOURS` window so a subsequent same-day retry that delivers the notification is recognized by the delivered-warn cooldown gate; stale `failed` `warn` rows older than 24 hours and `failed` + `success=false` return `already_resolved` without mutating state.
  - `sent` and `cancelled` are terminal states and always return `already_resolved` without mutating state.
- Recycle cooldown timing uses the earliest delivered warn in `ac_bot_dormant_notify_log`
  (`notify_type='warn'`, `notify_source='internal_scan'`, `dry_run=0`,
  `send_status='sent'`, `gmt_create > last_active`, `gmt_create >= gate_effective_from`)
  on a unified naive UTC clock. `cooldown_days` is computed by
  `datetime_utils.compute_cooldown_days()` with a 10-minute scheduled-scan
  startup jitter tolerance (`COOLDOWN_JITTER_TOLERANCE = timedelta(minutes=10)`)
  so small daily cron timing drift does not truncate elapsed cooldown days,
  while `days_inactive` remains strict `(now - last_active).days`. When
  `gate_effective_from` is missing or invalid, auto-recycle fails safe (enqueues
  warn only). `ac_bot_dormant_check_audit` is audit-only and no longer
  participates in recycle gating.
- `POST /api/internal/dormant/trigger-scan` shares the database-backed
  distributed scan lock in `ac_bot_restart_lock` (`(__system__, dormant_scan)`,
  acquired, renewed via `BotRestartLockRepositoryProtocol.renew`, and reclaimed
  on stale `gmt_modified` via `get_if_stale(..., use_modified=True)`)
  with the 03:00 cron and returns `409` if a scan is already in progress. When
  `dry_run` is omitted, it reads dynamic `scan_policy.dry_run` from `ac_common_config`.
- During a scan run, `/alive` probes execute with a bounded sliding window
  (`alive_probe.probe_candidates_bounded`) controlled by
  `scan_policy.alive_check_concurrency` (default `8`, valid range `1..32`;
  invalid values fall back to `8`, values above `32` clamp to `32`). Only
  `check_alive` network I/O is concurrent; all SQLAlchemy `Session` reads,
  audits, warn enqueues and recycle submissions execute serially on the
  event-loop thread with `assert_scan_lease_held()` checks before each dispatch
  and before each DB write. Lease loss or cancellation immediately cancels and
  drains all remaining in-flight probes and rolls back the session.
- Manual and scheduled-scan async success audits and recycle notifications are
  inserted in the completion transaction, only after the release call succeeds.
  `manual_ops` records `days_inactive=None`, while `dormant_bot_service` carries
  the scan's computed `days_inactive` and upgrades same-day `dry_run=1` rows in-place.
  Duplicate submissions retain the first submission's source/reason; an
  OpenAPI-started operation does not acquire a recycle notification on retry.
- Admission failures are synchronous: missing Bot `404`, incompatible/busy
  lifecycle `409`, unavailable durable acceptance `503`, unsupported Bot `400`.
  After `202`, use the operation's phase/error/warning instead of the HTTP code.
  Backup blocking follows the existing AICoding restart switch; activation
  interfaces, scheduled scans and authentication are not changed here.

See `apps/backend/docs/openapi-v1/README.md` and
`apps/backend/docs/plans/2026-11-07-openapi-recycle-async.md` from repository root for contract,
rollout ordering and limits; no new table is required.
