# Open API message result polling

`GET /openapi/v1/messages/{message_id}` looks up the BaaS run created by
message delivery. The [polling handler](../../src/secbaas/community/adapters/web/routers/open_api/message_router.py)
checks the API key, bot policy, and stored key prefix before returning run data.
The same router also exposes `POST /openapi/v1/messages/{message_id}/abort`,
which validates ownership and delegates to the transport-neutral
`BotRunAbortService.abort_by_run_id(bot_id, message_id)`; it does **not** import
the BCN protocol or call the engine client directly. It cancels PENDING/RUNNING
runs found by exact run ID, including runs without a queue row. A terminal run
returns HTTP 410 `{"code": "run_terminated", ...}` carrying the stored session;
an unknown run returns HTTP 404.
An absent run still produces HTTP 404; a key-prefix mismatch still produces a
business error with `data: null`.
An idempotent duplicate delivery (`message_id` already stored) returns the
stored session only when it is a nonblank string. A stored `FAILED` run
without a usable session returns the routers' existing `Session not exist`
business error instead of a success with an empty `session_id`.

For standard evaluation runs, retries must keep the original tag and environment
ID (a mismatch is rejected instead of reusing the stored run); see
[standard evaluation environment routing](eval-environment-routing.md).
Polling still uses `message_id`. On `/abort`, the optional
`X-Agentclaw-Default-Tag` and `X-Eval-Env-Id` headers can confirm the stored
target but cannot change it: omitted headers keep the stored target, a
conflicting header returns HTTP 400, a malformed ID returns HTTP 422 after
ownership is checked, and `X-Eval-Id` is observation only. Worker abort
notification is fenced to the stored queue target so a replaced environment is
not cancelled.

When `data` is present, `data.error_code` is always included by the new
polling handler:

| Run status | `data.error_code` |
| --- | --- |
| `FAILED` or `RATE_LIMIT` with a stored code | The original string, without conversion or trimming (for example, `"007"`). |
| `FAILED` or `RATE_LIMIT` without a code (including historical runs) | `"DEFAULT"`. |
| Any other status, including `TIME_OUT` and `ABORTED` | `null`. |

`RATE_LIMIT` is a terminal run status written when upstream admission or an LLM
call is rate-limited; see the [rate-limit boundary](rate-limit.md). The existing
`status` and `error` fields keep their meanings. The field does not change
Gateway polling, POST delivery, SSE, or completion callbacks.

## BaaS persistence and producer boundary

The [run repository](../../src/secbaas/community/core/repository/bot_run/_protocol.py)
can write `FAILED`, `error`, and an optional `error_code` together while the run
is active. Only a trusted producer that has verified the code belongs to the
same attempt may supply it. Blank, malformed or invalid UTF-8 values and values
over 65,535 UTF-8 bytes are not stored in `error_code`. This check does not
rewrite or validate the existing `error` text. `DEFAULT` is a response fallback,
not a database default or backfill.
BaaS consumes the code sent by its existing WebSocket peer; it does not add or
change an engine producer. The [WS reader](../../src/secbaas/community/core/service/bot_run/_bot_websocket_client.py)
correlates the response by request ID. The [code parser](../../src/secbaas/community/core/service/bot_run/_ws_failure.py)
reads `error.code` from a rejected `chat.send` or `chat.inject` response and passes
it as a string through the existing failure path. An execution error event contributes `payload.errorCode` only when the same
socket's successful ACK proves session/run ownership:
- For an OpenClaw-style `status: "started"` ACK, the ACK must identify a
  nonblank `runId` matching the event's `runId`, and the event must match the
  request session key, the OpenClaw `agent:main:` form, or the explicit session
  key from that ACK.
- For a TeClaw-style `accepted: true` ACK (without `status`/`runId`), the event
  must arrive on the same socket, not be an `inject` event, and strictly match
  the request session key (or its `agent:main:` form / explicit ACK session key);
  legacy arbitrary substring matching is still rejected.

This lookup precedes legacy fuzzy routing. Before its ACK, an error follows
the legacy route if that route finds a session; only its code waits for that
session's ACK. An unmatched early error is not replayed. An empty ACK payload,
a fuzzy substring session match, and a cached or replayed ACK cannot establish
run ownership. Without proof of ownership, failures retain their existing status
and text without an attached code.

Ownership must also be unambiguous across live sessions. When a second live
session's settled ACK matches the same error frame, the frame is ambiguous: its
code is withheld from every claim, both at delivery and when a session's
terminal failure is resolved. A frame that reaches delivery after its session's
ACK already settled without proving ownership is withheld permanently; unlike
an early pending frame, its code cannot appear later when another ACK settles.
The ambiguous-claim and settled-unproven branches log a warning beginning
`[ws-error] error_code withheld` with `sessionKey`, `source`, `event_run_id`,
`ack_settled` and `registry_key` to distinguish the cause. A pending early
error still waits for its session's matching ACK before attachment.

BaaS does not infer codes from text, A2A mappings, or disconnects. The stored
code is what the WS peer reported, not a claim that it originated upstream of
that peer. The WS protocol does not expose that distinction.

The [direct dispatcher](../../src/secbaas/community/core/service/bot_run/_task_message_dispatcher.py)
and [queue executor](../../src/secbaas/community/core/service/bot_run/_executor.py)
carry the code into the existing failure write, not a second update. Queued
stream errors use the same write; the existing unqueued streaming status
semantics are unchanged. The code is not added to SSE frames or callbacks.

## Schema rollout and rollback

1. On an existing MySQL/MariaDB database, check `baas_bot_run.error_code` in
   `INFORMATION_SCHEMA.COLUMNS`. Apply the [one-time expansion](../../sqls/migrate_baas_bot_run_error_code.sql)
   if the column is absent, then verify it is nullable `TEXT` with character
   set `utf8mb4` before starting any new BaaS replica. If it exists with the
   expected definition, do not rerun the expansion. Stop and investigate any
   incompatible definition. For new databases, use the [current schema](../../sqls/baas_schema.sql)
   or current ORM auto-creation. If a deployment uses an older external schema
   snapshot (including a simulator storage init with `create_schema: false`),
   run the same check and, if needed, expand **after** schema initialization
   but **before** BaaS starts, even on a fresh database.
2. SQLite with automatic schema management upgrades existing files at startup.
   If schema management is disabled, check `PRAGMA table_info(baas_bot_run)` and
   run `ALTER TABLE baas_bot_run ADD COLUMN error_code TEXT;` once before
   starting the new binary if the column is absent.
3. Consumers must accept an omitted key while old polling replicas are serving
   traffic, including during rollout or binary rollback. Roll back the binary
   without dropping the nullable `baas_bot_run.error_code` column. Drain run
   writers that predate `error_code` column support before enabling the new
   writers: they could reopen a run without clearing a previously stored code.

The [polling tests](../../tests/unit/adapters/web/open_api/test_message_polling_contract.py)
cover the JSON and OpenAPI contracts, authorization, and unchanged Gateway and
POST responses. The [SQLite upgrade test](../../tests/unit/plugins/database/sqlite/test_sqlite_orm.py)
covers persistent old data and repeat startup.

The [WS-to-polling integration tests](../../tests/unit/adapters/web/open_api/test_message_ws_polling.py)
exercise real local WS frames, execution, storage, and the HTTP polling route.
