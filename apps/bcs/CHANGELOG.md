# BCS Changelog

All notable BCS changes are documented here. Items follow
[Keep a Changelog](https://keepachangelog.com/) and use
[Semantic Versioning](https://semver.org/) semantics for the public API.

## [Unreleased]

### Added

- **Request-level A2A metadata through the distributed Connector.** A gateway
  host can store the caller's `SendMessageRequest.metadata` in the inline
  payload under the top-level key `requestMetadata`. `A2aDistAgentClient`
  sends a nonempty object unchanged as the outgoing request's `metadata` on
  starts, replies and resends, for streaming and unary sends. A missing or
  empty value leaves the request as before. A value that is not an object
  rejects the send as `request_invalid`. Key names are not checked: every key,
  including `bcn` and `bcn_*`, is caller-supplied business data and carries no
  trusted identity or permission. Message metadata is unchanged: `tags` forwarding stays opt-in.

- **Caller context through the distributed Connector.** A gateway host can
  store the caller context in the inline payload under the top-level key
  `caller`, a JSON object such as `{"userId": "...", "agentId": "..."}`.
  `A2aDistAgentClient` writes a nonempty object unchanged to the outgoing
  request's `metadata.bcn_caller`, next to the stored request-level metadata
  fields, on starts, replies and resends, for streaming and unary sends. The
  top-level `caller` replaces a `bcn_caller` key among those fields. A missing
  or empty `caller` leaves the request as it is with those fields alone, and
  a value that is not an object rejects the send as `request_invalid`. The
  caller context is supplied by the client and passed on as received: BCS does
  not verify it, so an agent must not use `bcn_caller` for permission
  decisions. No code in this repository writes `caller` yet.

- **Shared Gateway Cell dispatch.** `bcs-cell-runtime` now provides
  `CellDispatcher`, the protocol-neutral Cell routing of a distributed Gateway:
  Cell choice from A2A identities, the per-`(cell, CellGrant)` service cache,
  drain gating through `CellLease`, revocation, and the remote decision with
  loop prevention. Non-HTTP inbound adapters can share one dispatcher with the
  HTTP router. `bcs-dist-gateway-http` exports `CellForwarder::forward_a2a` for
  a single peer hop of a unary or SSE A2A call, with parsed `SseEvent`s.

- Normal Group creation through `POST /groups` and
  `POST /openapi/v1/collaboration/groups` accepts `human_mention_notify_mode`:
  `all`, `driver_bot_only`, or `none`. Omission defaults to `all`; null and
  unknown values are rejected. The policy is persisted with the initial Group
  write, including inline event-subscription provisioning and creation without
  an initial Session. DM creation and reuse policy are unchanged: the legacy
  shared request DTO validates this field but DM ignores valid values, while
  the V1 DM request rejects the field entirely. Legacy DM requests that used
  to carry an ignored invalid value now fail request validation.

- **Bot WebSocket V3 canonical uplink events.** V3 Bot connections now use
  the Provider Run Event envelope for `agent` and `chat` events, with required
  `runId`, `sessionId`, `seq`, and `ts`. BCS validates the event against its
  server-owned run context and rejects unknown runs, bot/session mismatches,
  terminal or expired runs, and duplicate or regressed sequence numbers.
  `bot.connect` returns explicit capability flags. Only V3 connections with
  `client_kind=native_mcp` may turn an exactly mapped, start/result-paired MCP
  tool result into task intent; V1/V2 events cannot opt into that path. The
  bundled OpenClaw and DeepSeek Harness clients now negotiate V3 and emit the
  canonical `agent`, `chat`, thinking, final, and session identity fields. The
  OpenClaw channel package version is bumped to `1.0.24` for this upgrade.

- `bcs-cli create-group --no-session` creates a Chat or ManagerWorker group
  without an initial Session, GroupContext delivery, or bootstrap run.
  `bcs-cli collaboration create --no-session` also supports StateMachine groups,
  preserving YAML and participant bindings without starting an initial run.
  `POST /groups` accepts `create_initial_session` (default `true`); `false`
  returns null initial Session/run IDs and leaves later explicit Session
  creation available. DM and non-empty inline event-subscription requests
  reject this option before provisioning. Upgrade the server before using it;
  the CLI reports a contradictory Session ID without deleting created resources.
  `start_initial_run` applies only when an initial Session is created.

### Breaking

- `bcs_dist_gateway_http::cell_router` now takes
  `(CellGatewayConfig { http, home_resolver }, Arc<CellDispatcher>, CellForwarder)`
  and returns a `Router`. The Cell factory moves to `CellDispatcher::spawn` and
  returns the Cell's `Arc<dyn DistGatewayService>` instead of a `Router`; zones
  and remote origins move to `CellDispatcherConfig`, the peer credential to
  `CellForwarder::new`. `validate_forward_origins` moves to `bcs-cell-runtime`
  and is re-exported. The Cell router no longer exposes
  `GET /a2a/agents/{target}/.well-known/agent-card.json`. Clients with a known
  target can still use `POST /a2a/agents/{target}`. The non-Cell router's
  direct and group card routes are unchanged.

- Rename `collaboration.experimental_fixed_loop_execution` to
  `collaboration.loop_execution_enabled`. Update existing configuration files;
  the old key is rejected rather than accepted as an alias. The default remains
  `false`, and the switch controls both Loop execution and Loop recovery.

- Remove `collaboration.experimental_progression_recovery`; delete this key
  from existing configuration files. Workflow recovery now starts with the
  service and retains leader election and bounded scanning. Ordinary workflow
  recovery runs without an opt-in; Loop recovery requires `loop_execution_enabled`.

- **Session listing no longer creates a legacy session for an empty group.**
  `GET /groups/{id}/sessions` (including `bcs session list`) now returns
  `200 OK` with `items: []` for sessionless groups without creating a
  `{group_id}:00000000` session or delivering initial GroupContext messages.
  Callers that need a session must explicitly create one. Existing legacy
  sessions and the initial session created during group creation are unchanged.

- **Removed `POST /bot/events/coordination` HTTP Provider coordination
  callback.** The `ProviderCoordinationEventRequest` /
  `ProviderCoordinationEventKindDto` / `ProviderCoordinationIntentDto`
  wire DTOs, the `submit_coordination` service trait method, and the
  associated `ProviderBotCoordinationCommand` / `Outcome` /
  `ProviderCoordinationEventKind` / `ProviderCoordinationIntent`
  application types have been deleted. The route now returns `404 Not
  Found`.
  - **Migration:** External Providers must surface coordination results
    as a BCS coordination echo inside the run stream (`agent` /
    `tool_call_end` SSE event) instead of posting to
    `/bot/events/coordination`. The canonical WS echo path
    (`maybe_handle_coordination_echo` → `CoordinationCall::from_stdout`
    → `task.*`) is unchanged and is the single source of truth for
    coordination intake.
  - **Shared symbols preserved:** `CoordinationMode`,
    `ProviderCoordinationConfig`, `ProviderCoordinationConfigDto`,
    `ProviderCoordinationModeDto`, `CoordinationCall`, and
    `CoordinationCall::from_stdout` are unchanged; the sibling
    `POST /bot/events` route and `credential_from_headers` shared
    helper are also unchanged.
  - **Telemetry:** the `gateway_trace` `Span::none()` suppression for
    `/bot/events/coordination` was removed together with the route (the
    route no longer exists, so the special-case span suppression is no
    longer reachable).
  - **Operational follow-up:** monitor `404` counts for
    `/bot/events/coordination` after rollout; revert the feature branch
    (`git revert`) if an external Provider still relies on it.

### Removed

- `post_coordination_event` route handler and `coordination_kind_from_wire`
  helper in `bcs-http/src/routes/bot_events.rs`.
- `submit_coordination` impl and the coordination-only helpers
  (`coordination_call_from_command`, `coordination_intent_to_call`,
  `dispatch_coordination_call`, `coordination_argument_str`,
  `authenticate_coordination`) inside `bcs-bot` `ProviderBotEvents`.
- Six coordination HTTP contract tests in
  `bcs-http/tests/bot_events_contract.rs`; the dual-intake
  (`reference_coordination` module) contract test in
  `bcs-message-flow/tests/contract_bot_event.rs`.
- `submit_coordination` noop in `bcs-test-support`.
