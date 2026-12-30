# A2A Gateway

## Entry

- Set `user_config.a2a.public_base_url` to the externally reachable service
  root, for example `https://baas.example.com` (not `.../a2a`).
- Select the transport with `user_config.plugins.a2a`;
  `stub` is the community no-op and `sdk` is the internal enterprise option.
- The community FastAPI app always mounts the router returned by the selected
  plugin through `RouteRegistrar`. The community code owns mounting and the
  Bearer token guard; the plugin owns route names and protocol handling.

## Exposed routes (SDK plugin)

- `POST /a2a/rpc`
- `GET /a2a/.well-known/agent-card.json`

The SDK AgentCard advertises `{public_base_url}/a2a/rpc`.

## Inbound flow

1. A caller sends the SDK JSON-RPC request with an `Authorization: Bearer
   <token>` header and metadata containing `tenant` or `bot_id`; BaaS compares
   the token against the same static secret the BCN downlink guard uses
   (`BCS_BAAS_DOWNLINK_TOKEN`, else the secret store's
   `other_manual_secbaas_bcn_to_provider_token`; an unset secret accepts any
   well-formed Bearer token in local stubs). The check runs unconditionally for
   the mounted A2A routes and the metadata value becomes the routing `bot_id`.
2. `A2aSdkAgentExecutor` decodes the message into `A2aGatewayRequest`.
3. `A2aRunDispatcher` uses the server-assigned task ID or generates a UUID
   if none was assigned. The receipt, `bot_run.run_id`, queue item and
   `A2A_TASK` frame use [the same ID](../adr/0021-a2a-run-identity.md).
   A new task in the same context gets a new ID. An existing task must not
   be dispatched as a new run.
4. `BotRequestWorker` discovers the queue item and passes it to
   `RequestExecutorRouter`.
5. `request_type=a2a_task` selects the A2A executor chain.

## Outbound worker flow

1. `A2aRunExecutor` reloads the queued run and emits `A2A_STATUS=WORKING`.
2. `BotHttpA2aTargetResolver` reuses the bot binding and
   `DefaultBotHttpConnInfoDispatcher` to derive the downstream A2A agent root.
   It resolves lifecycle stage from the task metadata `tags` (the first tag
   among `online`, `verify`, `draft`, otherwise `all`, searched in that order)
   and defaults an empty metadata tenant to `team_claw`. For an `arca`
   binding, the binding `device_id` is the PaaS device ID, so the dispatcher
   resolves the HTTP connection directly from it without a BaaS bot or device
   lookup; `baas` and `teclaw` bindings keep the existing BaaS bot lookup.
   The resolved target metadata carries `device_id`, `engine_type` and
   `token`; the selected remote client consumes these fields to address and
   authenticate the downstream agent.
3. `A2aGatewayService` asks the selected `A2aGatewayPlugin` for an
   `A2aRemoteClient` and iterates `stream()`; the gateway service closes
   client resources when the stream ends.
4. `A2aRunExecutor` persists every text delta as an `A2A_DELTA` frame while the
   downstream task is still running, so `SubscribeToTask` and the gateway's
   own `SendStreamingMessage` can replay and forward incremental output.
5. `A2aRunExecutor` writes the accumulated text to `bot_run` and emits
   `A2A_TERM=COMPLETED`. A failed downstream stream emits
   `A2A_TERM=FAILED` with a generic reason before the error propagates to the
   worker safety net.

## Cancel

`A2aSdkAgentExecutor.cancel()` delegates to `A2aTaskManager`. The community
`A2aTaskEngine` looks up the run directly by task ID, aborts the run,
requests queue abort, and emits an `A2A_TERM=CANCELED` frame. The SDK executor
then emits the protocol cancel update through its task store. Event-sequence
allocation retries after a concurrent `(run_id, seq)` insert loses the unique
claim, and `wait_result` is bounded with exponential polling backoff.

Each event append also publishes a best-effort cache watermark at
`run:{run_id}:seq` (TTL 120 s). The event chunk table remains the source of
truth, so a missing or stale watermark only costs extra database reads; SDK
pollers use the watermark to gate chunk reads and fall back to the table on a
bounded interval.

## Evidence

- Plugin API: `src/secbaas/community/spi/a2a/_protocols.py`
- Route contract: `src/secbaas/community/api/web/_protocols.py`
- Route mounting and A2A auth:
  `src/secbaas/community/adapters/web/routers/a2a/route_registrar.py`
- Domain services: `src/secbaas/community/core/service/a2a/`
- Service assembly: `src/secbaas/community/bootstrap/_core_services.py`
- Target resolution and event storage:
  `src/secbaas/community/core/service/a2a/_http_target_resolver.py`,
  `src/secbaas/community/core/service/a2a/_bot_run_utils.py`,
  `src/secbaas/community/core/service/a2a/_event_store.py`
- Enterprise SDK plugin (OCB): `apps/baas/src/secbaas/enterprise/plugins/a2a/`
- Community tests: `tests/unit/plugins/a2a/`,
  `tests/unit/bootstrap/test_a2a_assembly.py`
- Internal SDK tests (OCB): `apps/baas/tests/unit/plugins/a2a/test_sdk_plugin.py`
