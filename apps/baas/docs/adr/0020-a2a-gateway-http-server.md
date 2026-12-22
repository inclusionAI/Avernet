# ADR-0020: A2A gateway transport plugin

## Status

accepted

The task identity decision is superseded by [ADR-0021](0021-a2a-run-identity.md).

## Date

2026-12-15

## Applies to

community

## Context

BaaS needs a generic A2A gateway for the existing bot-run path. The HTTP
route names, AgentCard endpoint, JSON-RPC envelope handling, and outbound
client protocol are owned by the A2A SDK. That SDK is an internal dependency
and cannot be required by the open-source community package.

## Decision

- Keep the generic domain contract in `secbaas.community.api.a2a`.
- Define the transport Plugin API in `secbaas.community.spi.a2a`:
  - `A2aGatewayPlugin.build_router(...)` creates the selected HTTP routes.
  - `A2aGatewayPlugin.create_remote_client(...)` creates the outbound client.
  - `A2aRemoteClient`, `A2aRunDispatcher`, and `A2aTaskManager` are the
    supporting callback contracts.
- Keep `StubA2aGatewayPlugin` and `StubA2aRemoteClient` in the community
  plugin layer; they expose no routes and return an explicit disabled
  projection.
- Register the internal, SDK-backed implementation only through the OCB
  enterprise overlay:
  - selector: `user_config.plugins.a2a`
  - community default: `stub`
  - enterprise option: `sdk`
  - registration seam: `secbaas.enterprise.bootstrap._register`
  - implementation: `secbaas.enterprise.plugins.a2a`
- Mount routes in the community FastAPI app unconditionally through the
  route-registrar contract; the plugin selector still chooses the concrete
  transport. The app passes the common dispatcher and task-manager callbacks
  while the A2A registrar applies the Bearer API-key guard to the mounted
  router; the plugin owns protocol-specific routes:
  - `POST /a2a/rpc`
  - `GET /a2a/.well-known/agent-card.json`
- Add the routes directly from `A2AFastAPIApplication.add_routes_to_app` to
  a prefixed `APIRouter`, so SDK-generated docs routes are not registered.
- Assemble the generic A2A providers directly in `CoreServiceContainer` and route
  queue work through `RequestExecutorRouter`, preserving the existing `bot_run`,
  `bot_run_queue`, and `bot_run_queue_chunk` persistence model.
- Separate identities: BaaS generates `bot_run.run_id`; the transport task ID is
  persisted as a unique `external_task_id` and passed through to the outbound
  request. A protocol task ID can never collide with the run primary key.
- Bound `A2aTaskManager.wait_result` and use exponential polling backoff; when
  no terminal state arrives, mark the run `TIME_OUT` instead of holding an HTTP
  request forever. Sequence-frame writes retry after losing the `(run_id, seq)`
  unique claim to cancellation/executor concurrency.

## Consequences

**Positive:** the community runtime is SDK-free and can test without the
internal dependency; enterprise gains the SDK-defined protocol without a
parallel public route implementation; the same Plugin API covers both server
and outbound client sides.

**Negative:** the plugin owns more transport behavior than a thin HTTP
adapter, including AgentCard construction and client construction. The A2A
SDK task store remains in memory, while BaaS run state is persisted.

**Risks:** inbound `GetTask` can still disagree with the persisted BaaS run
before a persistent SDK task store is introduced. `public_base_url` must be
the externally reachable service root, not an `/a2a`-suffixed URL.

## Evidence

- Plugin API: `src/secbaas/community/spi/a2a/_protocols.py`
- Community stub: `src/secbaas/community/plugins/a2a/stub.py`
- Plugin selector: `src/secbaas/community/bootstrap/plugins/_plugin_core.py`
- Service assembly: `src/secbaas/community/bootstrap/_core_services.py`
- enterprise: `src/secbaas/enterprise/plugins/a2a/`
- enterprise: `src/secbaas/enterprise/bootstrap/_register.py`
- Unit tests: `tests/unit/plugins/a2a/test_stub_plugin.py`,
  `tests/unit/bootstrap/test_a2a_assembly.py`, and
  `tests/unit/spi/a2a/test_protocols.py`
- enterprise: `tests/unit/plugins/a2a/test_sdk_plugin.py`
