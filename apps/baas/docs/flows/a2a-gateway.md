# A2A Gateway

## Entry

- Set `user_config.a2a.enabled=true`.
- Set `user_config.a2a.public_base_url` to the externally reachable service
  root, for example `https://baas.example.com` (not `.../a2a`).
- Select the transport with `user_config.plugins.a2a`;
  `stub` is the community no-op and `sdk` is the internal enterprise option.
- When enabled, the community FastAPI app mounts the router returned by the
  selected plugin. The community code owns mounting; the plugin owns route
  names and protocol handling.

## Exposed routes (SDK plugin)

- `POST /a2a/rpc`
- `GET /a2a/.well-known/agent-card.json`

The SDK AgentCard advertises `{public_base_url}/a2a/rpc`.

## Inbound flow

1. A tenant calls the SDK JSON-RPC endpoint with metadata containing
   `tenant` or `bot_id`; BaaS uses that value as the routing `bot_id`.
2. `A2aSdkAgentExecutor` decodes the message into `A2aGatewayRequest`.
3. `A2aRunDispatcher` inserts a `bot_run`, inserts a queue item, and stores
   an `A2A_TASK` frame in `bot_run_queue_chunk`.
4. `BotRequestWorker` discovers the queue item and passes it to
   `RequestExecutorRouter`.
5. `request_type=a2a_task` selects the A2A executor chain.

## Outbound worker flow

1. `A2aRunExecutor` reloads the queued run and emits `A2A_STATUS=WORKING`.
2. `BotHttpA2aTargetResolver` reuses the bot binding and
   `DefaultBotHttpConnInfoDispatcher` to derive the downstream A2A agent root.
3. `A2aGatewayService` asks the selected `A2aGatewayPlugin` for an
   `A2aRemoteClient`.
4. The selected plugin sends the task and returns a text projection; the
   gateway service closes client resources.
5. `A2aRunExecutor` writes the terminal result to `bot_run` and emits
   `A2A_TERM=COMPLETED` into `bot_run_queue_chunk`.

## Cancel

`A2aSdkAgentExecutor.cancel()` delegates to `A2aTaskManager`. The community
`A2aTaskEngine` aborts the run, requests queue abort, and emits an
`A2A_TERM=CANCELED` frame. The SDK executor then emits the protocol cancel
update through its task store.

## Evidence

- Plugin API: `src/secbaas/community/spi/a2a/_protocols.py`
- Domain services: `src/secbaas/community/core/service/a2a/`
- Service assembly: `src/secbaas/community/bootstrap/_core_services.py`
- Enterprise SDK plugin (OCB): `apps/baas/src/secbaas/enterprise/plugins/a2a/`
- Community tests: `tests/unit/plugins/a2a/`,
  `tests/unit/bootstrap/test_a2a_assembly.py`
- Internal SDK tests (OCB): `apps/baas/tests/unit/plugins/a2a/test_sdk_plugin.py`
