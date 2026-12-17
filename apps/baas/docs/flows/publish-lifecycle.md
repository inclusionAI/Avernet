# Publish lifecycle

## Scope and participants

BaaS owns the publish state machine and per-device execution; the selected sandbox provider owns its implementation of sandbox operations. An accepted API request, a completed batch, and a terminal publish are separate observations. The target revision's enum transitions and service implementation are authoritative.

## Path and state

1. A publish type selects a gated or direct pipeline. CREATE and UPDATE use staged approval; RESTART has its own gate, while the direct types use a single batch.
2. The service advances publish and batch states and records each device attempt in `baas_publish_record`. The per-device record, not the publish status alone, carries the attempt outcome and retry counters.
3. Confirm terminal status and per-device results before concluding the operation succeeded. Failed or rejected transitions have their own semantics; compare the relevant enum and service before retrying.
4. A publish can finish `SUCCESS` with fewer working devices than requested. `SUCCESS` means the publish finished, not that `replica_desired` was reached; read `skipped_devices` and `replica_shortfall` together with the per-device rows (ADR-0019).

## Retry and recovery paths

The four recovery paths are distinct and are not interchangeable:

- **Publish retry** (`POST /api/v1/publishes/{publish_id}/retry`) applies only to a `FAILED` publish and creates a new publish with the same bot, type and config in `PENDING`. Other terminal states require a new publish.
- **Automatic device retry** is bounded by `publish_max_retry_times` on the record (default `0`, disabled) and by each attempt's window (`callback_timeout_seconds`); there is no publish-wide time limit, so a publish of any age still retries while budget remains. The sweep claims timed-out attempts by attempt state alone; the attempt must still be `PROCESSING` to be claimed.
- **Manual device retry** (`POST /api/v1/publishes/{publish_id}/devices/{device_uuid}/retry`, or the bulk `POST /api/v1/publishes/{publish_id}/devices/retry-failed`) is operator-authorized and re-provisions only the named device through the same per-device orchestrator instead of rebuilding the publish. Its default budget is `DEFAULT_MAX_MANUAL_RETRIES = 3`, counted in `publish_manual_retry_count`. That budget alone decides when an operator retry stops: `publish_max_retry_times` never refuses, shortens, or finalises a router-driven attempt, so a publish with automatic retry disabled (`0`) still gets its full manual budget. A retry of a `FAILED` `UPDATE` first reopens the publish to `ACTIVE`: it reclaims the clone that failure cleanup released, requeues cleanup records that never ran, and reopens batches whose records are all requeued, so stages that never dispatched still run. When a competing generation owns the clone slot, the retry is refused instead of transferring relationships onto a tombstone. Re-provisioning also destroys the existing provider sandbox first; if that sandbox cannot be verified or destroyed, the attempt is abandoned rather than provisioned twice.
- **Accepted device failure / skip** (`POST /api/v1/publishes/{publish_id}/devices/{device_uuid}/skip`, or the bulk `POST /api/v1/publishes/{publish_id}/devices/skip-failed`) records an operator decision to let the publish finish without that device. It does not repair anything: the publish record becomes `SKIPPED`, the device row stays `FAILED`, and no PaaS call is made. `operator` and a non-empty `reason` are mandatory.

Manual retry requires a non-terminal publish (not `SUCCESS`, `REVOKED` or `REJECTED`), a `FAILED` device record, a retry-capable provider, an unexhausted manual budget, and a won atomic claim. A successful attempt re-checks the failed stage and can reconcile the publish back from `FAILED`. The bulk endpoint reports accepted and skipped devices individually, never aborts the remaining devices on one refusal, and stops only when the publish becomes terminal. HTTP error mapping: not found → 404; `PUBLISH_TERMINAL`, `RECORD_NOT_FAILED`, `PROVIDER_RETRY_UNSUPPORTED`, `MANUAL_RETRY_EXHAUSTED` → 409. A clone held by a competing generation produces an `UPDATE_RETRY_BLOCKED` `ValueError`; this revision does not list that code in the router's retry table, so it reaches the global `ValueError` handler as HTTP 400 with `error_code` `INVALID_REQUEST` instead of the 409 retry family. A device with an `after_create_cmd_hook` stays `HOOK_PENDING` until its start-hook callback arrives; the update call returning does not complete it.

Skip requires a non-terminal publish and a genuine executed `FAILED` record; a cleanup record that never ran is refused because it would silently drop a device the publish still owes. Skipping is not a retry and is idempotent for an already-skipped record. A skip also repairs the stage-failure cleanup: never-executed cleanup records return to `PENDING`, failed batches reopen, and the publish moves `FAILED → ACTIVE` by compare-and-set before the normal completion path re-drives it — without this, later batches would execute zero devices while reporting success. Skip error mapping: `PUBLISH_NOT_FOUND`, `DEVICE_NOT_IN_PUBLISH` → 404; `PUBLISH_TERMINAL`, `RECORD_NOT_FAILED` → 409.

A record flipped to `FAILED` only because its stage had already failed is a cleanup record (`extra_config.cleanup_reason`, or the standard cleanup message). It never ran, is not a real device failure, and must not block stage reconcile or be counted as a retry target.

## ChangeFlow observation (observe-only)

Online `CREATE`, `UPDATE` and `RESTART` publishes can be reported to ChangeFlow through the `secbaas.community.spi.changeflow.ChangeFlowObserver` seam. It is observe-only: no hook changes the publish state machine, and any failure (unreachable, 4xx/5xx, risk verdict) is logged while the publish proceeds unchanged.

Registration is gated by the publish row's `extra_config["publish_stage"] == "online"`. The caller forwards `publish_stage` on `BotConfig` for CREATE/UPDATE and on `RestartBotRequest` for RESTART; verify/draft publishes carry no stage and are not observed.

The public service passes raw BaaS facts on the contexts: `PublishCtx.batches` is `[{batch_index (0-based), stage (raw PublishStage key), targets}]`, `BatchCtx` carries the raw `BatchStatus` and per-device `PublishRecordResult`, and `TerminalCtx` carries the raw `PublishStatus`. The selected observer owns any wire-protocol mapping (stage names, 1-based indexes, environment and outcome enums, version identifiers); the community no-op ignores the contexts.

- `on_register` fires at online publish creation, after batches and records are persisted. A returned `change_id` is stored at `extra_config["cf"]["change_id"]`; if registration returns nothing, later hooks skip themselves for that publish.
- `on_pre_check` fires before a batch runs as a detached, advisory task; its verdict never gates the batch.
- `on_batch_result` fires when a batch reaches a terminal status.
- `on_publish_terminal` fires when the publish reaches a terminal state.

Community defaults to the no-op observer; the enterprise overlay selects the real HTTP observer. Selection is `user_config.plugins.changeflow` (`stub` by default, `real` to enable), and the `changeflow` section (`base_url`, `secret_name`, `max_retries`, `timeout_seconds`, `retry_backoff_seconds`) is consulted only for `real`. A missing ChangeFlow record is an audit gap, not evidence that the publish failed.

## Evidence and boundaries

- [Publish pipeline ADR](../adr/0005-gated-publish-pipeline.md), [lifecycle ADR](../adr/0004-lifecycle-state-machines.md), [provider abstraction ADR](../adr/0006-paas-provider-abstraction.md), and [accepted device failure ADR](../adr/0019-accepted-device-failure-skip.md).
- [Publish enums](../../src/secbaas/community/api/publish_manage/_enums.py) and [publish service](../../src/secbaas/community/core/service/publish_manage/_publish_service.py) (`retry_publish`, `retry_device`, `retry_failed_devices`, `skip_device`, `skip_failed_devices`, `_resume_after_skip`).
- [Retry orchestrator](../../src/secbaas/community/core/service/publish_manage/_publish_retry_orchestrator.py), [publish-record protocol](../../src/secbaas/community/core/repository/publish_record/_protocol.py), and the [publish router](../../src/secbaas/community/adapters/web/routers/bot_service/publish_router.py).
- ChangeFlow seam: [SPI protocols](../../src/secbaas/community/spi/changeflow/_protocols.py), [no-op observer](../../src/secbaas/community/plugins/changeflow/noop/_noop_observer.py), [config schema](../../src/secbaas/community/bootstrap/_configs.py), and the publish-service hooks.
- [Tests](../../tests/README.md); the retry paths are covered by `tests/unit/core/service/publish_manage/test_manual_device_retry.py`, `test_retry_reclaims_update_clone.py`, `test_retry_failed_devices.py`, `test_retry_device_preconditions.py`, and `tests/unit/adapters/web/test_publish_retry_*_router.py`. Skip and resume are covered by `test_skip_failed_device.py` and `test_publish_skip_device_router.py`; ChangeFlow hooks and the online/CREATE/UPDATE/RESTART trigger by `test_changeflow_hooks.py`, with `publish_stage` merge/forwarding in `test_bot_management_service.py` and `test_bot_management_router.py`. Deployment-specific provider configuration and runtime observations must be checked separately; this source-level path does not prove a historical publish completed.
