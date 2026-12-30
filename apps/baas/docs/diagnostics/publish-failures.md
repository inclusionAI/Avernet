# Publish or lifecycle investigation

## Scope and evidence

For an incomplete publish, collect the operation, target Bot and device, environment, requested publish type, revision and same-attempt timestamps. Distinguish submission, approval, batch execution and per-device result. Avoid copying credentials or production payloads into repository documentation.

| Observation | Distinguishing evidence | Next place to inspect |
| --- | --- | --- |
| Waiting or rejected | Current publish status, stage and approval action | [Pipeline ADR](../adr/0005-gated-publish-pipeline.md) and [publish flow](../flows/publish-lifecycle.md). |
| One device fails | Per-device result, selected provider and error for the same attempt | [Sandbox provider contract](../adr/0006-paas-provider-abstraction.md), provider implementation and matching tests. |
| State appears inconsistent | Entity type, prior and observed states, operation and timing | [Lifecycle ADR](../adr/0004-lifecycle-state-machines.md) and the enum/service in the target revision. |
| Manual device retry is refused | Response detail error code: `PUBLISH_NOT_FOUND`/`DEVICE_NOT_IN_PUBLISH` (404); `PUBLISH_TERMINAL`/`RECORD_NOT_FAILED`/`PROVIDER_RETRY_UNSUPPORTED`/`MANUAL_RETRY_EXHAUSTED` (409). A message starting `UPDATE_RETRY_BLOCKED` (HTTP 400 `INVALID_REQUEST` at this revision) means a competing generation owns the `UPDATE` clone | [Publish flow](../flows/publish-lifecycle.md) and the [publish router](../../src/secbaas/community/adapters/web/routers/bot_service/publish_router.py). |
| A retried device is provisioned twice or its old sandbox survives | Whether the device still had `provider_device_id` and what the destroy step returned; a retry destroys the existing sandbox first and abandons the attempt when it cannot verify or destroy it | [Retry orchestrator](../../src/secbaas/community/core/service/publish_manage/_publish_retry_orchestrator.py) and [publish flow](../flows/publish-lifecycle.md). |
| Publish stays `FAILED` after a reported device success | The record's latest result compared with the failed stage; a success can trigger stage reconcile | [Retry orchestrator](../../src/secbaas/community/core/service/publish_manage/_publish_retry_orchestrator.py) and publish service. |
| A `FAILED` record looks like a device failure but never ran | `extra_config.cleanup_reason` or the standard cleanup message; the record inherited its stage's failure | [Publish flow](../flows/publish-lifecycle.md) cleanup-record note. |
| A device cannot be retried and the publish must finish without it | Whether retry is unsupported or budget-exhausted; skip accepts a genuine executed `FAILED` record, not a cleanup record | [Publish flow](../flows/publish-lifecycle.md) skip path and [ADR-0019](../adr/0019-accepted-device-failure-skip.md). |
| Skip or bulk skip is refused | Response detail error code: `PUBLISH_NOT_FOUND`/`DEVICE_NOT_IN_PUBLISH` (404); `PUBLISH_TERMINAL`/`RECORD_NOT_FAILED` (409). A cleanup record reports `RECORD_NOT_FAILED` because it never executed | [Publish flow](../flows/publish-lifecycle.md) and the [publish router](../../src/secbaas/community/adapters/web/routers/bot_service/publish_router.py). |
| Publish is `SUCCESS` with fewer devices than desired | `skipped_devices` and `replica_shortfall` on the progress response; skipped records stay `SKIPPED` and their device rows stay `FAILED` | [ADR-0019](../adr/0019-accepted-device-failure-skip.md) and [publish flow](../flows/publish-lifecycle.md). |
| `UPDATE` finishes `SUCCESS` but relationships are split or the source bot is still `ACTIVE` | Old/new bot status and `is_deleted`, relationship rows, and publish status in the same revision; transfer and `SUCCESS` are one transaction. An empty-source `UPDATE` retires the source without a transfer and still succeeds | [Publish flow](../flows/publish-lifecycle.md) and [pipeline ADR](../adr/0005-gated-publish-pipeline.md) (`complete_update_transfer`). |
| Publish finished but ChangeFlow has no record or verdict | No record is expected unless `extra_config["publish_stage"] == "online"` and the type is `CREATE`/`UPDATE`/`RESTART`. A recovery publish with `extra_config["trigger_source"] == "bot_self_heal"` intentionally skips registration; check `changeflow_skipped`. For other eligible rows check `user_config.plugins.changeflow`, registration logs and `extra_config["cf"]["change_id"]`. The no-op observer returns no ID and later hooks skip rows without one. | [Publish flow](../flows/publish-lifecycle.md) ChangeFlow section and [SPI protocols](../../src/secbaas/community/spi/changeflow/_protocols.py). |
| A `DELETE` stays `PENDING` instead of starting, or returns `409 PUBLISH_CONFLICT` | Check `extra_config["wait_for_publish_id"]` on the accepted delete and the ID/status of the blocking publish; the Bot stays in its current status until the queue releases and only then becomes `DESTROYING`. A queued delete releases automatically only with `extra_config["auto_approve"]`; otherwise approval is still required. Older revisions refuse the delete with `409 PUBLISH_CONFLICT`. | [ADR-0022](../adr/0022-queued-destroy-behind-in-flight-publish.md) and [publish flow](../flows/publish-lifecycle.md#concurrent-publishes). |

A retry request or current ACTIVE state does not prove the earlier attempt succeeded. Determine retry safety and authorization from the actual operation; record unknown outcomes rather than assuming success or a root cause.

Each device record has two independent retry counters: `publish_retry_count` (automatic, bounded by `publish_max_retry_times`, default `0` = disabled) and `publish_manual_retry_count` (operator-authorized, default budget `3`). Neither is bounded by publish age: an old publish that still holds budget retries, so a stale record is not evidence that retry expired. An accepted manual retry means the attempt was claimed, not completed; re-read the record and publish state. The bulk endpoint reports accepted and skipped devices separately, so one refusal does not mean the others were refused.

Skip is not retry: it records an accepted failure and never provisions the device. It is idempotent for an already-skipped record and can resume a `FAILED` publish by rolling back never-executed cleanup records and re-opening failed batches. Do not treat a skipped record or a `SUCCESS` publish as proof of full capacity.

## Outbound-rule failure

Use the response detail and the provider operation from the same attempt to
distinguish a device connection failure from an update that failed after
connecting. The current PaaS HTTP adapter returns 502 for
`DEVICE_CONNECTION_FAILED`, `DEVICE_UNAVAILABLE` and `PLATFORM_UNAVAILABLE`.
A confirmed ARCA connection failure for the requested sandbox produces
`DEVICE_CONNECTION_FAILED` before any rule write. A confirmed missing target
returns `404 DEVICE_NOT_FOUND`.

Older versions mapped `DEVICE_UNAVAILABLE` and `PLATFORM_UNAVAILABLE` to 503.
When comparing 502 and 503 across releases, verify the running revision and
join the attempt to the application log before assigning it to a proxy.
An upstream address in an access log does not identify the component that
generated the status. A generic SDK exception without corroborating provider
evidence does not establish the sandbox's state.
