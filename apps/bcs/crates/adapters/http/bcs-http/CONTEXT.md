# bcs-http Context

## Direct chat empty-input rejection (v1)

`POST /bots/{id}/chat-async` retains caller
credential authentication before application admission. The real direct-chat
service rejects message="" with InvalidOperation; the existing HTTP mapping is
400 and the chat digest records success=false/status_code=400, not acceptance.
The response contains `{error,status}`. No Run is returned or admitted.
The text-only DTO has no attachment field. Nonempty text is passed unchanged,
including whitespace-only text. Other attachment-capable routes are unchanged.

## Provides

`POST /providers/{provider_id}/bots` accepts optional `agent_card_url` and
dispatches that branch to A2aBotManagementService. Missing/null preserves the
legacy Provider management path. Provider/Bot registration handlers live under
routes/providers/registration.rs; HTTP does not fetch Cards or write stores.
The request/atomicity/duplicate contract is documented in
docs/specs/a2a/provider-admin-registration-v1.md at the repository root.

`GET /api/v1/collaboration/providers/by-slug/{slug}` is unauthenticated and exposes only Provider
identity, name, auth mode, enabled status, protocol version and audit timestamps.
The legacy `/providers/by-slug/{slug}` remains an alias with identical responses
and errors. The new frontend uses the collaboration prefix through the existing
gateway passthrough; BCS must be deployed before that path is available. No new
persistence calls or authorization rules are introduced. It consumes the
application service's credential-free projection. Existing
registration/PATCH accepts optional slug with unchanged authentication; admin
info responses add nullable slug and effective protocol_version. Core validates
slugs, stores enforce uniqueness, and the adapter maps absence to 404.

GET/PUT /admin/message-delivery/policy allow authenticated Human identities from the configured auth boundary to manage environment-wide policy. Explicit Bot/Provider/service credentials never fall back to local mock Human identity. The old version-prefixed route has no alias; ServiceKey permissions for other APIs are unchanged.

- HTTP delivery adapter for BCS.
- Legacy session history and the V1 Session facade use the same pure domain
  StateMachine merge: durable identity wins, results are newest first, and
  workflow Run IDs remain in metadata instead of chat-round grouping fields.
- State Machine start/get/rerun, node, graph and pending-Human routes preserve
  the runtime's saved Loop metadata/context. Responses keep the legacy shape
  with optional additive fields; node path IDs remain opaque execution IDs.
- Single resource-oriented router and route modules under `src/routes/`.
- Request/response parsing, HTTP auth extraction, and HTTP error mapping.
- Delivery query, cancel, and manual resolution routes share the
  `/openapi/v1/collaboration` prefix. Success returns the service projection.
  Request, identity and service errors use the V1 error envelope from
  `bcs-api-http`, including the HTTP request ID and optional server trace ID.
- Authenticated Bot endpoints for querying current-session state-machine
  permission and submitting one-shot YAML, transient role bindings, and input.
- Legacy `GET /register/token` and anonymous `POST /register` retain v1 behavior
  and bare HTTP 200 responses, while accepting Provider-scoped v2 tokens through
  the shared injected `RegisterService`. Scoped parameters are parsed only for
  v2 redemption; the facade owns authorization, scope and persistence. Successful
  issuance/redemption responses use `Cache-Control: no-store`.

## Consumes

- `bcs-service-api` traits and DTOs.
- `application::v1::RegisterService` for scoped issuance and registration;
  adapter construction without it retains v1 and fails scoped calls closed.
- `bcs-http-auth` extractors.
- `bcs-protocol` wire DTOs when an HTTP endpoint exposes protocol-shaped payloads.

## Allowed dependencies

- `auxiliary/bcs-observability` for log-only operation observations and correlation.

- `service-api/*`
- `adapters/auth/bcs-http-auth`
- `adapters/http/bcs-api-http` owns the [v1 message delivery routes](../bcs-api-http/src/v1/openapi/routes/message_deliveries.rs); this adapter supplies the [group-chat caller resolver](src/routes/message_delivery_caller.rs) so Bot-token and Human credentials retain their existing precedence.
- HTTP framework crates such as `axum`

## Forbidden dependencies

- `bootstrap/bcs`
- `adapters/ws/bcs-ws`
- Legacy DingTalk runtime modules
- Auxiliary Ding logger crate
- `services/*` concrete crates except temporary compile shims recorded in this document

## Configuration

- Bootstrap injects `state_machine_history.persistence_enabled` and
  `message_history.state_machine_cutoff_timestamp` into both history entry points.
  Enabled Sessions with original `created_at >= cutoff` read frozen content from
  MessageRepo only; the StateMachine facade keeps its runtime source for older
  Sessions or disabled persistence. The cutoff defaults to 0; selected message
  reads never fall back or backfill. In Chat/ManagerWorker, ordinary history keeps
  its own cutoff and owner filters. Full/Bot views never gain a runtime merge:
  an already-selected ordinary MessageRepo path remains unchanged. Participant
  views use the StateMachine facade for their existing scoped snapshot merge.
  If ordinary history uses native fallback, the StateMachine cutoff controls
  replacing its workflow entries with durable rows. Authorization is unchanged.
  Configuration changes require restart; the removed `read_source` is rejected.

- Route registration, auth adapter wiring, and service handles are injected by bootstrap.
- Handlers in this crate must not read env or choose concrete service implementations.
- `GET`/`PATCH /providers/{provider_id}/bots/{bot_uuid}/attributes` require the
  Provider Admin Bearer token, a Provider ID listed in
  `allowed_switch_provider_ids`, and an active binding between that Provider and
  Bot. The PATCH body is a strict partial update of `user_visibility`,
  `friend_ext`, and `friend_check_in_strategy`.

## Channel binding conflicts

For a duplicate account, legacy `POST /channels/bindings` preserves the 409
`conflict` response and `params.reason`. The [adapter](src/routes/channel.rs)
uses the existing target from the Channel service's environment-scoped lookup.
It reads that one Bot or collaboration Group through the authenticated Human's
detail service after the create lock is released. Only a matching, readable
destination adds `params.conflicting_target` with `type`, full `id` and nullable
`name`. Denied, missing or slow reads keep the generic conflict. No binding
configuration or roster is returned. The [V1 collaboration endpoint](../bcs-api-http/CONTEXT.md#provides)
shares this visibility check and places the result in `data.details.conflicting_target`.

## Runtime ownership

The adapter owns HTTP routing and extraction. It does not own request-time
business rules. Handlers call service-api traits. Physical directories do not
encode caller identity; route policy declares allowed principals explicitly.

## Tests

- `cargo test --package bcs-http --manifest-path src/bcs/Cargo.toml`
- `cargo check --workspace --all-targets --manifest-path src/bcs/Cargo.toml`

Provider Bot registration and list responses expose the saved optional webhook_url. PATCH maps omitted/null/string to the application endpoint change contract; the application rejects mixing URL and capability writes. URL inheritance is decided in BotCore, not the HTTP adapter.

## Bot avatar wire mapping (bot-avatar plan)

`mapping/bot_profile.rs` translates the protocol presence-aware
`AvatarField` into the service-api `AvatarChange` transitions: omitted →
Keep, `""` → Clear, string → Set; wire rejection of `null`/non-strings
happens at deserialization, in the adapter's DTOs, not in the
application. Legacy surface freeze (design §5.1): no legacy route
serializes participant avatars — the PATCH `/groups/{id}` response maps
the shared V1 `GroupDetail` through an explicit legacy participant DTO
(`routes/groups/projections.rs`), so the avatar column and any future V1
participant field cannot leak into legacy JSON; list/detail keep their
pre-avatar projections. V1 surfaces under `/openapi/v1/collaboration`
are served by `bcs-api-http` and do carry `avatar_url`.

## Legacy group session visibility

[`GET /groups/{id}/sessions`](src/routes/sessions/queries.rs) requires a Bot
or Human identity. The ordinary list rejects anonymous requests with 401
before reading group or session data. Formal members, including Humans who
control a group Bot, can list all sessions in the group. Other callers see
only sessions they participate in directly or through a controlled Bot.
For these callers, selecting another actor with `participant` requires
control of that Bot. Unauthorized selections return 403.

The [collection rules](src/routes/sessions/collections.rs) still apply to
`collected=true` even for formal members. See the
[session route tests](tests/cases/session_handler_edges/lifecycle.rs).

## Service Session policy retirement

Service Sessions retain creation, authorization, completion, completion events,
activation fencing and reactivation. The Group `service_spec` policy, Service
Session timeout scanner, external completion callbacks and callback recovery are
retired. Reactivation requires a Completed Service Session; it has no callback
status prerequisite. State Machine Node deadlines, progression/IM recovery,
Provider callbacks and Event subscriptions retain their existing contracts.
Legacy Group creation accepts and discards `service_spec` for Backend compatibility, and the legacy settings
endpoint returns 410. Service invocation needs no Group policy marker. Existing
Group policy and Session callback columns, indexes and values remain unchanged;
runtime stores no longer read or write those fields. This retirement adds no
schema migration. Stop old binaries to prevent legacy scanners and callbacks
from continuing to run. See `apps/bcs/specs/2026-10-27-retire-service-session-policies/spec.md`.

## A2A Card administration

`PUT /providers/{provider_id}/bots/{bot_uuid}/a2a` accepts exactly one of source Card URL or
inline JSON Card plus the expected configuration revision. `POST .../a2a/card:refresh` re-fetches only the
saved source. Both extract a Provider-admin Bearer and call
`A2aBotManagementService`; core affiliation/authorization rules remain in the
service. Memory-only test servers may omit this durable capability and return
503 explicitly. Neither route submits a probe task or exposes credential values.

Versioned A2A registration and Card management are owned by `bcs-api-http` at
`/api/v1/collaboration/a2a/` and is not mounted in this adapter. Legacy root
`/a2a/...` paths retain their bare success objects and v0.1 error shape.
Bot-ID chat and run controls remain on the legacy root routes.
Both management adapters reuse the same application capabilities and Provider-admin credentials;
V1 wraps results in its standard envelope through a dedicated application facade.
Remote AgentCard interface URLs and persistence are unchanged.

Public AgentCard management uses POST `/a2a/agents`, GET/PUT
`/a2a/agents/{bot_id}/agent-card` and POST `.../agent-card:refresh`. Location
uses the ID resource. PUT accepts complete Card source and/or visibility, without
a body identity; refresh accepts empty body or {}. GET `/a2a/agents` requires
provider_bot_ref and returns items (zero or one), scoped by Provider credentials.
Public registration requires provider_bot_ref, returns it alongside bot_id, and permits
duplicate Card display names. Owners remain required. Old source_agent_id is rejected.
Old name-management URLs are not aliased; no versions or PATCH endpoint exists.
Provider-name registration also requires/returns provider_bot_ref. To start an ordinary
Bot chat, use `POST /bots/{id}/chat-async` with the registered Bot ID and caller Bot
credentials. Organization administrators cannot submit or look up chat runs through
the organization management API.

`GET /bots/{id}/agent-card` calls the same authorized Bot detail use case and
returns the registered source Card, or 404 for a legacy Bot. It does not advertise
BCS as an A2A server. Detail, discovery, search and batched query views carry the
full optional `agent_card` alongside existing fields; legacy responses omit it.
Legacy Bot JSON projections are isolated in routes/bot_views.rs.


## OAuth challenge transport

Legacy login challenge issuance, callback extraction and cleanup derive their
mode from the configured OAuth public base URL scheme. The legacy
`cookie_secure` override controls session cookies only; it cannot downgrade
an HTTPS challenge or turn an HTTP challenge into a Secure `__Host-` cookie.
Application cookie instructions and response shapes are unchanged.

## Provider attribute visibility propagation

Successful Provider attributes PATCH requests containing `visibility`,
`friend_check_in_strategy` or `friend_ext` dispatch the existing visibility sync
using the application's returned `attributes.visibility`, not the request value.
The application/store owns normalization; HTTP never reads pending approval
sub-blocks to derive permissions. A whole-object friend_ext replacement can change
active scope even when submitted as approval metadata, so it also triggers sync.
User-visibility-only writes, rejected requests and failed application writes do
not dispatch it.

Each newly covered successful request adds one existing Bot detail lookup (which
may use registry cache; it is not necessarily a DB query) and one asynchronous
sync dispatch. Unchanged visibility can produce an extra idempotent sync. BCSFuse
V1 keeps its existing bounded availability-update retry and missing-worker fallback;
V2 keeps the existing committed catalog-change publication instead. No new scan,
policy pre-read, local persistence write, retry mechanism or bootstrap wiring is added.

Regression coverage lives in `suite_providers` / Provider attributes tests, with
service-controlled normalized results that differ from the requested visibility,
strategy/scope-only restrictions, pending metadata, and failed writes. The existing
OpenAPI v1 owner/manager PATCH path lacks the independent BCSFuse V1 visibility
sync; that separate propagation gap is recorded here but intentionally not changed
by this Provider-only fix.

## Friend connections

The unversioned `/collaboration/friend-connections` family is not mounted.
Use the [OpenAPI v1 routes](../bcs-api-http/src/v1/openapi/routes/friend_connection.rs)
under `/openapi/v1/collaboration`. The separate `/friends/*` compatibility
facade remains available to existing clients. Its [request DTOs](../../../contracts/bcs-protocol/src/http/friends.rs)
still validate the optional string fields `from_actor`, `actor_kind`, `message`
and the unsigned `page`/`page_size` query parameters; these fields do not
select the legacy caller or enable pagination.

## Chat A2A gray policy

`GET /admin/chat-a2a-gray/{scene}/policy` returns the selected scene’s static
`mode`, active `bot_uuids`, and `source`. A cached override also includes
`updated_by` and `updated_at_ms`. The scene is `direct_a2a` or `group`.
Authenticated Humans can inspect either policy. `PUT` and `DELETE` on
`/admin/chat-a2a-gray/{scene}/bots` require the authenticated staff number
in `[chat_a2a_gray].operator_staff_nos`. An empty or omitted list makes both
policies read-only. These routes authenticate the Human login independently of any accompanying machine credentials.

Each scene has an independent `disable`, `gray`, or `all` mode in static
configuration. Configure `[chat_a2a_gray.direct_a2a]` and
`[chat_a2a_gray.group]` with `mode` and a fallback `bot_uuids` array.
If the `direct_a2a` table is present it supplies both fields. Otherwise the
flat `mode` and `bot_uuids` in `[chat_a2a_gray]` continue to govern direct
chat. An omitted `group` table defaults to `disable` and an empty list.

With `[chat_a2a_gateway]` configured, `POST /bots/{id}/chat-async` applies
`direct_a2a` regardless of `X-BCS-Client`. Group operators can manage their list
independently while ordinary group deliveries remain on the legacy transport.
See [routing and queue recovery](../../../services/bcs-message-flow/CONTEXT.md#chat-gateway-routing).

`PUT` accepts `{"bot_uuids":["target-bot"]}` and replaces only the selected
scene’s override. `DELETE` restores its static fallback. Group uses a separate
cache key. During a rolling upgrade the scene-specific paths are served only by
updated instances. Upgrade config readers before distributing new scene tables
to instances sharing a config.
