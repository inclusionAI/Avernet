# Run recovery: rerun and retry

Run recovery sends a new command to the Bot that started a run. It is separate
from terminal callback compensation, which re-delivers a notification and
never starts or resumes execution.

## HTTP service API

The browser client sends JSON, `X-Run-Recovery-CSRF: 1` and an `Origin` from
the host allowlist on every POST. It must be authenticated by the host's
verified principal resolver. A user header or a decoded, unverified IAM cookie
is not a principal. Reads in these endpoints are not cacheable.

Single-run operations allow a verified administrator, or the recorded Bot owner
with execute permission for the workflow and that Bot. The same Bot and
lifecycle stage are used as recorded in the run. The server generates the request
ID and validates the target and launch input; the browser does not supply the
command, Bot, stage, or session.

| Route | Body | Meaning |
| --- | --- | --- |
| `POST /api/runs/:flowId/rerun` | `{}` | Replay the original launch against the original Bot in a fresh session. Never overwrite the original run. |
| `POST /api/runs/:flowId/retry` | `{ "nodeId": "content-analysis", "expectedEpoch": 0 }` | Send a retry for the selected failed node to the original Bot/session, retaining the same run ID. |

`expectedEpoch` is captured from the displayed Run Detail's `retry_epoch` when
opening the retry confirmation. It must be a nonnegative safe integer below
`Number.MAX_SAFE_INTEGER`, so the next generation can also be represented.
Only an omitted `retry_epoch` in a complete legacy Run Detail is interpreted as
`0`; an invalid value (including `null`) does not enable confirmation. If the
displayed run changes before submission, the operator must review it again.
The request never switches silently to a newer generation. If the stored
generation has changed, the API returns `409 not_eligible` without sending a
command. Reload the run before deciding whether to retry the newer failure.

A BaaS receipt confirms **acceptance**, not successful execution. The single
rerun response returns `messageId` as a receipt and `newFlowId: null`; check the
run list for the new execution. A message ID is never a flow ID.
Inputs that cannot be faithfully replayed (or unauthorized/non-launch recorded
commands) fail closed. TaskGuard's facade display text is not replayed as an
invocation; structured launch parameters take precedence when that is the only
accurate record. Missing retry session, a stale node, or a Bot whose recovery
protocol is not enabled also fail closed. The Web service uses the latest node
execution for eligibility; a launch or retry-admission checkpoint may still
show the node as pending. TaskGuard independently validates the failed node in
its native state before reopening a run.
A transport uncertainty is not retried automatically by the adapter.

Batch routes are under `/api/workflows/:workflowId/run-recoveries` and require a
verified administrator. The API returns a machine-readable error `code` and a
safe display `message` for rejected requests.

| Route | Meaning |
| --- | --- |
| `GET /capabilities` | Whether the host and batch database support the operation. |
| `POST /preview` | `{mode, from, to, maxRounds, intervalSeconds}`; UTC ISO-8601 times based on `completed_at`, inclusive, up to 31 days; mode `rerun` or `retry`; 1–3 rounds; interval 60, 300 or 600 seconds. Returns an expiring preview and eligible/skipped items without sending. |
| `POST /batches` | `{previewId}`; confirms the exact preview for its owner within ten minutes, with one active batch per workflow/environment. Repeating the same valid confirmation does not create another batch. If confirmation is uncertain, the UI queries only the original ID and can retry confirmation only with that same ID. |
| `GET /batches/latest` | Most recently activated batch for this workflow/environment, or `null`. |
| `GET /batches/:batchId` | Current round, item status, next round time, linked Run where known. |
| `POST /batches/:batchId/stop` | `{}`; prevent new sends. A dispatch already claimed may finish, and accepted commands are not revoked. |

Windows matching more than 200 runs must be narrowed. Only failed runs are
previewed; child and repair trial runs are skipped. A batch retry requires one
unambiguous failed node; multiple failed nodes must be handled individually in
Run Detail. The worker rechecks the source snapshot (status, generation, launch
inputs and routing) before sending. Confirmation fixes the set of original runs;
workflows that fail after confirmation are not added.

## Bot/BaaS contract and round semantics

The precise retry command is:

```text
/workflow retry --node <nodeId> --flowId <originalFlowId> --recovery-epoch <failedEpoch> --reason cortex-recovery:<requestId>
```

`--flowId` is case-sensitive. The additional `--recovery-epoch` flag selects
the failed generation that the operator saw; do not remove it or downgrade to
manual retry. Older TaskGuard parsers reject the new flag. The Bot must load the
failed run in its original session and verify the failed node and generation
before retry admission. The API writer uses `PUT
/api/internal/runs/:flowId/recovery-retry-resume` (an older API returns 404,
never the legacy admission route). The BaaS `message_id` is the generated
per-attempt request ID. An audit reason alone never authorizes admission. The
batch stores a durable dispatch claim before calling the BaaS adapter.
Unknown delivery (including an interrupted claim) is recorded without resending.

Only newly correlated terminal failures are sent in a subsequent round. Retry
requires the next `retry_epoch` in the original run and a
`node_recovery_retry_admitted` receipt written atomically with that generation,
matched on exact request, node, and run in one read snapshot. Legacy retry
cannot borrow the same generation. Rerun requires one new root run for the
same workflow and Bot in the fresh session acknowledged by BaaS and must also
match the independently recorded launch origin; mutable session columns alone
do not suffice.
Known BaaS planned session forms can correlate to their materialized IDs only
when the UUID is the receipt's exact message ID. Subsequent rounds target the
newly failed run. Ambiguous runs, explicit BaaS rejection, cancellation,
and unconfirmed results do not enter later rounds. Observation stops after four
hours. A stop cancels queued commands and future rounds while continuing to
observe already-accepted commands. Pausing or closing the browser does not stop
the background batch.

The database retains batch metadata, source fingerprints, attempt IDs/receipts,
and prior-round outcomes for audit. Recovery payloads, commands, credentials,
and adapter response bodies are not copied into the batch store or exposed by
batch routes. Expired, unconfirmed previews are purged separately.

## Deployment and validation

The host must supply `createClawWebBootstrap({ runRecovery: { principal,
trustedOrigins, supportsFencedRetry } })`. The verified `callbackCompensation`
host contract can supply authentication and origins for rerun, but retry is
opt-in per Bot and lifecycle stage via `supportsFencedRetry`. Hosts without
verified authentication/origins deny recovery; Bots with unknown protocol
support never receive a recovery retry. Upgrade and verify the ClawWeb engine
API and the exact Bot/stage before enabling retry. Private engine adapters must
implement the same contract before being opted in; do not assume compatibility
from the historical slash command alone. A mixed fleet sharing a direct DB must
not run an old direct writer for a Bot/stage opted in to fenced retry.
Configure exact browser origins, not values derived from `Host` or forwarded
headers. Before enabling batch recovery, provision both managed MySQL migrations:

- `public/shared/scripts/sql/migrate_v165_run_recovery_batch_mysql.sql` stores
  batch and attempt coordination state.
- `public/shared/scripts/sql/migrate_v166_run_recovery_launch_origin_mysql.sql`
  adds a private, write-once snapshot of the original Bot ID, session ID and
  session key from trusted engine registration. It does not copy credentials,
  native checkpoints or workflow inputs. It does not backfill old rows from
  mutable origin columns. A historical run remains recoverable only when its
  existing launch evidence meets the checks for the requested operation.

SQLite applies both through the normal migration runner. Batch availability
checks do not perform DDL. Test with a mocked BaaS adapter
first; check a real Bot/session receipt and TaskGuard association in a controlled
pre-production rollout rather than treating an HTTP 200 as recovery success.

Roll out the recovery-enabled Web assets with the matching server. Legacy shared
`api.runs.rerun` consumers must migrate to the recovery API client (JSON plus the
CSRF header); the server does not accept the older write format or trust user
headers to keep older assets working.
