# bcs-api-http Context

## Provides

- A2A registration and Card management at `/api/v1/collaboration/a2a/**`,
  owned by `v1/a2a`, call the injected `application::v1::a2a::A2aService`.
  Provider administration uses raw Provider-admin Bearer credentials, outside
  Gateway Principal and Human invite-code middleware. The existing management
  application enforces Provider/resource authorization. Responses use the V1
  `code/message/data/request_id` envelope and no-store headers; creation Location
  stays under this prefix. Framework/path/body/method errors are also enveloped.
  AgentCard protocol/authentication errors explain the required method, JSON format,
  size limit or Provider-admin credential. Internal failures return safe support
  guidance with request_id, not raw exception details; shared non-A2A errors are unchanged.
  Card payloads preserve unknown fields. Chat and run controls remain exclusively
  on the legacy `/a2a/...` routes.

- Immutable Draft GET/validate at `/api/v1/collaboration/drafts/**`, outside
  Gateway middleware, using public fixed-revision reads without credentials. The native
  and V1 adapters share one injected Draft service; V1 adds an envelope, not
  management routes, identity fallback or persistence.
- `GET /openapi/v1/collaboration/me` projects the verified Human only. The native
  `/collaboration/user` browser slice reuses V1 me/Bot mine/candidates/Group create
  handlers with a bootstrap-selected Human verifier, no-store responses and a
  cross-site/custom-header write boundary. `X-BCS-Expected-User` compares a
  prepared configuration's user with verified identity before dispatch; it is
  never an authentication source. Ownership and eligibility stay in application.

- [Channel bindings](src/v1/openapi/routes/channel.rs) preserve the 409
  `channel_binding_conflict` envelope. For a duplicate account, the
  [shared lookup](src/v1/common/channel_target.rs) checks the original Bot
  or collaboration Group with the current Human's read permissions. Only a
  matching, readable destination adds `data.details.conflicting_target`
  with `type`, full `id` and nullable `name`. Other failures omit the details.
  A group `bindings/by-target` query for `dingtalk` returns the optional
  `data.callback_url` derived from the deployment's external `bcs_endpoint`.
  See the [V1 contract](../../../../api-contracts/v1/openapi/channel-bindings.yaml).

- `GET /openapi/v1/collaboration/channels/conversations/by-session` reuses the
  Session V1 application facade's Human/owned-Bot read authorization before
  querying Channel mappings. It returns a V1 envelope with all mappings and
  no IM user identity or provider configuration. Historical fallback remains
  owned by ChannelService; app-only callers cannot read the mappings.

- Shared V1 normal-Group responses include `driver_bot_name` on both `/groups`
  and `/public-groups` summaries, and `driver_bot_owner` / `driver_bot_owner_name`
  on detail responses (create/get/update). Missing values serialize as JSON
  null, not omitted keys; old payloads without the additive fields remain
  deserializable. Owner is the driver's Human actor ID, not the requesting
  User. DM response shapes and Gateway/resource authorization are unchanged.

- Internal-only `GET /api/v1/collaboration/bots/me`, outside Gateway Principal
  and invite-code middleware. It passes a parsed Bearer token and optional Actor to
  `BotSelfService`, which verifies Agent identity or a concrete Bot Static Token. Success and error
  responses use V1 envelopes and `Cache-Control: no-store`; DTOs explicitly
  include only verified agent_code and safe persisted Bot metadata.

- State Machine Run/Node/Graph/PendingHuman responses and Session creation retain
  the runtime's saved Loop execution mapping/context. The adapter preserves
  opaque node IDs and static loop routes without reconstructing metadata.
  V1 payloads omit absent additive fields; rerun's flattened envelope retains
  the complete node_execution_metadata map.

- Versioned `/openapi/v1/collaboration/**` and `/api/v1/collaboration/**` HTTP delivery
  boundaries.
- [Message delivery queries, cancellation and resolution](src/v1/openapi/routes/message_deliveries.rs)
  return raw success JSON and traced v1 error envelopes. Bootstrap injects
  `MessageFlowService` and the existing group-chat Bot-token/Human caller resolver.
  These routes share v1 tracing but are not behind the generic Principal/invite-code gate;
  Session and message access checks remain in the application service. The
  [V1 delivery operations](../../../service-api/bcs-service-api/src/application/v1/message_delivery.rs)
  separate the public application error from its log-only reason; the adapter
  serializes only the public error and logs the reason with the request ID.
- Request/response DTO translation and the common response envelope.
- Request-scoped `traceId` on standard V1 JSON envelopes. The host's HTTP
  tracing layer supplies the server ID before authentication. The separately
  mounted session-token and native Human browser routers share the same
  envelope behavior, including early browser-context and authentication errors.
- The ten-operation Event Subscription and Delivery management surface,
  including write-only Webhook credentials, cursor pagination, optimistic
  revisions, synchronous test, DLQ replay, and audited skip adaptation.
- An injectable Gateway Principal verification boundary.
- The focused authenticated
  `POST /openapi/v1/collaboration/sessions/{sid}/token` delivery slice.
- The nine-operation Session File surface, including protected
  `HumanOrOwnedBot` routes and the token-only public shared-content route.
- Streaming upload/download adaptation and configured public URL projection;
  direct storage presigned targets are preserved unchanged.
- A preparatory V1 Gateway wire projection and HS256 token verifier that
  returns a complete, secret-free authenticated caller.
- The caller-agnostic public Group catalog at
  `GET /openapi/v1/collaboration/public-groups`, which lists all
  `visibility=public` Groups without participant scoping. The Gateway
  Principal boundary still requires an authenticated User; the catalog
  emits `membership=none` because no per-caller participation is
  evaluated at list time.

## Consumes

- `bcs-service-api::application::v1` contracts.
- HTTP framework crates such as `axum`.
- JWT, time, and serialization utilities used only by the V1 delivery adapter.

## Allowed dependencies

- `service-api/*`
- HTTP and serialization utility crates
- `bcs-network-tracing` for the resolved HTTP server trace ID extension

## Forbidden dependencies

- `bootstrap/bcs`
- `adapters/http/bcs-http`
- `adapters/ws/*`
- `contracts/bcs-protocol`
- concrete `services/*` and `plugins/*`

## Configuration

- Production bootstrap mounts this Router directly at its contract-owned
  `/openapi/v1/collaboration/**` paths and injects completed V1 application
  services behind the Gateway Principal boundary.
- Bootstrap injects the Session File application facade and a validated public
  collaboration base URL. The adapter does not infer public URLs from request
  headers.
- The focused session-token Router remains a separate delivery slice; production
  bootstrap composes it explicitly with the shared V1 Session facade and the
  same Principal verifier.
- The adapter must not read environment variables, select concrete V1
  implementations, or select a production Principal trust mechanism.

## Runtime ownership

This crate owns HTTP parsing, versioned wire DTOs, Gateway token verification,
request IDs, envelopes, no-store token responses, and HTTP error mapping.
It also owns the public/protected Router split, raw file-body streaming, and
OpenAPI upload/share URL projection. Event Subscription routes only translate
verified callers and wire inputs into the injected application service; they
do not import Event Store or Webhook implementations. Identity-policy selection happens before
dispatch, while resource authorization remains in the application facade.
Bootstrap owns concrete service selection, production trust selection, and
Router mounting; application facades own resource authorization, Actor
selection, and business policy.

## Tests

- `tests/a2a_routes.rs`: V1 routing, envelopes, strict parsing, request IDs,
  Provider-admin credential forwarding, Card views and absent chat/run routes.
- `tests/boundary_contract.rs`: new A2A namespace belongs to this crate and is
  injected from production bootstrap, with no legacy HTTP dependency.

Register endpoints accept additive Provider/mode/ref/webhook queries. GET remains
Human-authenticated and POST remains token-only; responses with credentials use
no-store. The application selects v1/v2 tokens and authorizes scope; this adapter
only parses query DTOs and maps application errors. Legacy response shape and
bot-name/bot_name compatibility are covered by route and facade contract tests.

- `cargo test --package bcs-api-http --manifest-path src/bcs/Cargo.toml`
- `cargo check --package bcs-api-http --all-targets --manifest-path src/bcs/Cargo.toml`

## AgentPass subbot boundaries

The internal `agents/me` route maps parent verification and bounded pagination
through `BotSelfService`; `bots/me` accepts optional Actor and concrete Static
Tokens. Both remain outside Gateway Principal middleware and return no-store
responses. Scoped registration forwards the complete `provider_bot_ref`; the core
derives authentication mode from the Provider configuration and validates the
parent/slug split. No separate request slug or expected auth mode is consumed.
Gateway Principal checks retain the signed Bot UUID and reject a mismatching
Actor; bootstrap additionally injects current persisted-state validation.

Scoped A2A registration also accepts an optional JSON body containing inline
agent_card or agent_card_url. Query/body duplicates and mixed sources are rejected.
An omitted A2A display name is passed to the application for Card.name defaults;
legacy registrations still require names. See minimal-card-registration-v1.md.


## Authentication display data

`VerifiedRequestIdentity` carries an optional avatar alongside the unchanged
business caller and pinned authentication context. It is verified-source
display data only, never authorization input. OAuth bootstrap copies it from
the existing strict-session snapshot, and `/openapi/v1/auth/user` forwards it
without another credential-chain run or database query. Sources constructed
with `pin` keep a null avatar unless they explicitly supply one.

## Current-user selection

`GET /openapi/v1/auth/user` uses the single unified V1 verifier built from the
explicit `[api.auth]` chain, exactly like the protected V1 routes. There is no
separate compatibility verifier and no `ApiState.auth_user_verifier` field.
The legacy native router (`/collaboration/user/**`) keeps its own independent
legacy chain and is never switched to this V1 verifier.

## Invite-code issuance

The internal init route forwards the verified caller in `InitInviteCodes` rather
than discarding it. Application enforces the configured issuer-user allowlist;
being under `/api/v1` or passing the Cookie Origin check is not authorization.
The request body remains count-only, and authorization denial maps to 403 with
no authentication-source fallback.

## A2A business-failure diagnostics

A2A's transport boundary retains a request-local body snapshot under its existing
2 MiB limit. Only failures produce `bcs_business_warning` records, through the
neutral `bcs-observability` auxiliary API. Original field values (including unknown
Card fields) are retained after credential redaction, not reconstructed from
normalized application commands. Invalid JSON is explicitly omitted; successful
requests emit no payload. The existing response envelope and admission behavior
are unchanged. See `docs/observability/request-operation-logging.md` in BCS.


## Provider-admin directed relationship routes

GET/PUT `/api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}` and POST
its `/revoke` action use the injected `DirectedEdgeService`. These bodyless
Provider-admin routes do not require a Gateway Principal or Human invite code;
they authenticate through the application, never through anonymous fallback.
They share the strict Bearer parser with Bot-self routes: scheme matching is
case-insensitive, token bytes are preserved, and ambiguous headers are rejected.
Path extraction failures use the same V1 JSON error envelope as application errors.
Environment is server-owned. GET exposes only effectiveness, PUT/revoke expose
status/outcome, and no response exposes database IDs. The adapter consumes the
existing `HttpServerTraceId` selected by shared ingress; it never generates a
replacement. Without that extension the response omits traceId, while request_id
remains available. A missing service fails closed (500); the SQL
bootstrap mounts the real service, while legacy memory-only assembly does not
pretend to support an atomic SQL relationship store.

Relationship request/trace snapshots are scoped using the independent
`bcs-edge-log-context` crate, not fields in directed application/Core commands.
The existing friend-connections route scopes verified caller attribution after
principal verification. Removed friendship routes are not restored.

## Provider-scoped template backfill

`POST /providers/{provider_id}/bots:backfill` is mounted independently of the
explicit A2A Card-management routes. It accepts only a `bot_ids` list (1–1000
complete BCS UUIDs) and Provider-admin Bearer credentials. Shared transport
helpers preserve JSON validation, request identity and the V1 envelope. The
application authenticates the token and requires its Provider to equal the path
ID before loading any Bot. A mismatch returns HTTP 403. The former
`/api/v1/collaboration/a2a/agents/agent-card:backfill` route is not mounted.
The operation is distinct from URL
refresh and does not accept an explicit Card or labels. Backfill alone permits
legacy empty Bot Provider metadata to resolve through an active, same-environment
Provider binding; this never overrides a nonempty foreign Provider ID.

Results are ordered database outcomes under `data.items`. Partial failures use
safe per-item codes and do not roll back committed items. No response claims
Fuse publication/index completion. The application processes one item at a time
and pauses 500 ms after every ten, including failures and duplicate IDs. See the
[BCSFuse catalog contract](../../../../docs/bcsfuse-catalog.md#provider-scoped-historical-backfill)
for the write boundary, template generation and compatibility rules.
