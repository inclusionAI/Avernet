# BCN API Contracts

## Public Event Contract

`events/v1/catalog.yaml` is the authoritative inventory for public BCS Event
types and registered family wildcards. `events/v1/event-envelope.schema.json`
defines the versioned envelope plus the discriminated data schema for every
catalog Event. `events/v1/content-projection.schema.json` is the single shared
shape for metadata-only and full projections of externally visible content.

The Rust runtime registry in `bcs-eventing` loads the checked-in Catalog at
compile time; it must not copy the Event list into Rust constants. Internal
Judge/runtime events are intentionally outside this public Contract.

Validate the Catalog, schemas, representative payload modes, and fixtures:

```bash
uv run --with pytest --with pyyaml --with jsonschema \
  pytest src/bcs/tests/event_contract -q
```

## Collaboration HTTP APIs

`collaboration-drafts/v1.yaml` defines the BCS-native `/collaboration/drafts`
adapter, immutable revisions, Bot management and revocable revision read
capabilities. It uses the existing BCS entry/proxy without Gateway principals
or chat membership. Its schema 2 AixUI payload is exactly four fields; historical
schema 1 consumers remain supported.

`v1/internal/collaboration-drafts.yaml` adds only public fixed
revision GET/validate projections with V1 envelopes. It reuses the native source
and validation schemas; it has no management aliases or Gateway identity fallback.

`collaboration-user/v1.yaml` defines the four-operation native Human browser
slice: current user, owned Bots, candidates and Group creation. It reuses V1 DTOs
and application authorization with the existing BCS browser login chain.
`GET /openapi/v1/collaboration/me` exposes the same safe Human projection behind
the normal Gateway boundary. `X-BCS-Expected-User` is an optional equality guard
on V1 requests and mandatory on native browser POST, never an identity credential.
Cross-site native browser requests are rejected. No Bot or Draft credential can
replace Human authentication. Native responses use no-store.

`v1/openapi.yaml` is the source of truth for the versioned public BCN OpenAPI.
`v1/internal.yaml` is the source of truth for the versioned internal BCN
collaboration API. Domain models and resource path items live in separate YAML
fragments so a domain can evolve without creating one monolithic file.

Standard V1 JSON success and error envelopes include a top-level `traceId`
when a service-side trace is available. The selected network tracer owns the
ID when installed. Other deployments with an active OTLP exporter return the
sampled V1 HTTP server span's OpenTelemetry ID (this fallback covers V1 HTTP
spans and responses only and does not enrich `business_key` logs via
`current_log_correlation()`). When no eligible ID exists, the property is
omitted. `request_id` still identifies one HTTP request; `traceId` uses
camelCase to match existing frontend and distributed-tracing troubleshooting
conventions while retaining the established snake_case `request_id` for V1
envelope compatibility. Embedded hosts using `BcsServer::with_v1_tracer` extract
W3C Trace Context without process-wide setup. Hosts using B3 or another
process-wide propagator configure it and call
`BcsServer::with_v1_tracer_and_global_propagator`. This selects the global
propagator exclusively. The host owns the provider's lifetime. Native Human
browser endpoints use the same trace ID selection, including rejections by the
browser boundary. Message delivery query, cancel and resolve operations return
raw success payloads and the standard V1 error envelope on failure.
Delivery POSTs return HTTP 400 with `data.error_code = invalid_request` for
a missing or unsupported JSON Content-Type (previously 415) and for JSON that
fails request deserialization (previously 422). Oversized JSON bodies retain
HTTP 413.

`GET /api/v1/collaboration/providers/by-slug/{slug}` is defined in
`v1/internal/provider-discovery.yaml`. It is a credential-free alias of the
legacy Provider discovery route: success returns only public Provider metadata,
including disabled Providers, and errors retain `{error, status}`. Neither response
uses the collaboration envelope. The contract validator's legacy-error exception
is restricted to this GET operation and its 400/404/500 schemas; other internal
operations continue to require envelopes.

`GET /api/v1/collaboration/bots/me` is an internal Agent identity self lookup,
defined in `v1/internal/bot-self.yaml`. BCS verifies the Bearer token itself;
Gateway identity chains and a registered Bot Principal are not prerequisites.
The response reports `registered` with a safe Bot projection or `unregistered`
with `bot: null`. It never creates a Bot, uses an identity selector, exposes
credentials, or converts verification/storage failures into an absent
registration. Every response carries `Cache-Control: no-store`. See the
[implementation spec](../specs/2026-09-22-bot-self-lookup/spec.md) for isolation,
legacy nullable fields, error handling, and database cost.

Provider-admin directed relationship GET/PUT and POST revoke are defined in
`v1/internal/directed-edges.yaml` under `/api/v1/collaboration/edges/directed`.
They authenticate the Provider directly rather than requiring a Gateway Principal,
accept no body or client env, and return the standard V1 envelope. GET returns
only relationship effectiveness (not final admission), while PUT/revoke describe
the current-direction mutation. Retired Bots may be queried/revoked but not
granted/reactivated. Only the current active default relationship is managed;
valid deleted history is ignored, while broken profile references remain errors.
Bot Provider metadata is mandatory (no binding fallback). Missing and foreign
endpoints share one generic 403 response. Existing runtime admission and A2A gates
are unchanged; this API does not promise callability. These routes inherit the real ingress traceId and propagate it to
service and DAL logs; without a tracing identity, the response omits traceId
and request_id remains available for correlation.
See [directed SDK model and REST mapping](edges/directed/v1/README.md).

The current public OpenAPI contract contains 77 operations: 72
collaboration operations below `/openapi/v1/collaboration/**` and 5 auth
operations below `/openapi/v1/auth/**`. Collaboration operations span Bot,
Group, GroupParticipant, Session, SessionParticipant, Invitation, Invite Code,
Friend Connection, Message Delivery, Event Subscription, Event
Delivery, and session-bound WebSocket resources. These are the exact endpoints
served externally by BCN.

The six legacy V1 friendship operations (`/bots/{bot_uuid}/friendships`,
`/bots/{bot_uuid}/friend-requests`, `/friend-requests/{request_id}/accept` and
`.../reject` plus their list/DELETE variants) were retired in the 2026-12
edge-only friendship cutover. Their replacements are the seven
`/openapi/v1/collaboration/friend-connections[...]` operations; callers manage
request lifecycle, connection listing and owner-initiated removal there.
Friendship authorization is sourced exclusively from approved edge grants;
the removed operations' compatibility facade and its legacy friend tables no
longer exist.

The Human control-plane Bot batch contains exactly eight public operations:
the six ordinary Bot operations plus two dedicated Owner-only policy
sub-resource operations.

Ordinary Bot operations:

- `POST /openapi/v1/collaboration/bots/query`
- `GET /openapi/v1/collaboration/bots/{bot_id}`
- `PATCH /openapi/v1/collaboration/bots/{bot_id}`
- `GET /openapi/v1/collaboration/bots/mine`
- `GET /openapi/v1/collaboration/bots/{bot_id}/candidates`
- `GET /openapi/v1/collaboration/bots/{bot_id}/eligible-candidates`

Dedicated Owner-only public-group policy operations:

- `GET /openapi/v1/collaboration/bots/{bot_id}/policy`
- `PATCH /openapi/v1/collaboration/bots/{bot_id}/policy`

The policy sub-resource is separate from the ordinary Bot request and
response models, which keep their exact snapshots. Both operations require a
Human Principal and authorize the current Owner exactly once per request; a
manager, group manager, Bot, or Provider credential is denied. GET atomically
initializes a missing record exactly once from the stored registration
visibility (`public` → allow, everything else → deny) and never recalculates a
saved value. PATCH explicitly writes the single boolean
`allow_public_workflow_usage` in a strict object body
(`additionalProperties: false`); the projection returns only `bot_id` and that
boolean. Ordinary Bot GET, PATCH, and `mine` never read or initialize the
policy.

Bot candidate search moved to the internal contract:

- `GET /api/v1/collaboration/bots/{bot_id}/candidates/search`

Gateway treats User, App, and Bot Principals as optional inputs for this
internal route. That metadata controls Gateway admission only: BCS still
requires a usable Human identity and verifies that the selected physical Bot
is managed by that Human, or that the Human Actor perspective represents the
same Human. App and Bot identities do not replace the Human requirement.

The candidate read surface has one recommended entry:
`GET /openapi/v1/collaboration/bots/{bot_id}/candidates` is the sole
recommended candidate list entry point for new callers. It accepts either a
physical Bot managed by the current Human or that Human's own
`human_{subject.id}` record (including Human Actor). Discovery visibility is
two-dimensional and applies before pagination: a Human viewer filters target
`user_visibility`, while a Bot viewer filters target `visibility`.
`purpose=collaboration` keeps the existing public-only or approved-friend
branch on that same viewer dimension. `is_friend` is sourced only from
approved Connect edges; the legacy friend store is not authoritative for it.
Both perspectives return physical Bot candidates only.
`GET /openapi/v1/collaboration/bots/{bot_id}/eligible-candidates` is a
deprecated compatibility alias with the same request and response model and
the same approved-connect-edge semantics; it remains callable with no removal
date, and new callers should use `candidates`. The candidate-search operation
is the versioned projection of legacy `/actors/search`: it uses
semantic worker recommendation first, preserves its score/profile/tag
enrichment, then falls back to a Bot-name substring search when no usable
recommendation is available. A semantic call performs at most one provider
recall of up to 20 items; the result is the authorized subset of that recall
in provider order and may contain fewer than 20 items because no top-up query
fills the page. An omitted `q`, `q=`, and a whitespace-only `q`
are equivalent: each returns `items: []` with `search_mode: empty_query` without
invoking downstream search. Semantic and fallback results use
`search_mode: semantic` and `search_mode: name_fallback`; fallback items omit
`score`. Raw BCSFuse recommendation context is never part of the V1 response.
An authenticated Human browser is an explicit read-only consumer of the
internal candidate-search route through the BCS-only OAuth session chain; the
route has no public `/openapi/v1` alias and no anonymous access, and BCS still
requires a usable Human identity plus perspective authorization.
The path `bot_id` replaces legacy `current_bot_uuid`; `purpose` replaces
`cooperatable_only`; Gateway `ctoken` is not part of the BCN contract.

These public bot operations deliberately do not add generic `GET /bots`,
legacy `/actors/**` aliases, runtime discovery, or a separate descriptor patch
route. All public bot operations require a Human Principal. The Bot domain
object is discriminated by `kind=bot|human`; omission of a `kind` query filter
means both kinds rather than a synthetic `all` enum value.

Global collaboration Session resources remain public at
`/openapi/v1/collaboration/sessions/{session_id}/**`. Creating and listing a
Group's Sessions remains nested at
`/openapi/v1/collaboration/groups/{group_id}/sessions`. The shared ownership
prefix separates both resources from Backend and BaaS paths while preserving
their natural names.

Session collection adds two idempotent Human control-plane operations at
`/openapi/v1/collaboration/sessions/{session_id}/collect`. `POST` collects and
`DELETE` uncollects on behalf of the required `participant` Bot. BCN verifies
that the authenticated Human owns that Bot and that the Bot participates in
the Session; collection state remains attributed to the Bot rather than the
Human caller.

Session-bound WebSocket access adds two operations to that HTTP surface:

- `POST /openapi/v1/collaboration/sessions/{session_id}/token` issues the
  short-lived connection credential after normal user authentication and
  session authorization.
- `GET /openapi/v1/collaboration/messages/ws?token=...` describes the WebSocket
  HTTP Upgrade handshake. The OpenAPI contract intentionally covers only the
  connection credential, authentication failures, and `101` upgrade response;
  WebSocket message envelopes remain governed by the existing protocol tests.

The WebSocket operation uses `x-avernet-protocol: websocket` so publication
and Gateway integration can distinguish an Upgrade endpoint from an ordinary
HTTP GET without inventing a JSON response body for status `101`.

Session files moved to the internal contract as nine operations under
`/api/v1/collaboration/sessions/{session_id}/**`: list, prepare, metadata,
delete, proxy upload, complete, protected download, share, and public shared
download. Protected operations declare User, App, and Bot as optional Gateway
identities and use `x-bcn-identity-policy: human_or_owned_bot`; BCN still
requires a valid Human or Bot actor and checks a co-present Bot's signed owner
claim against the User. Shared download declares an empty Gateway requirement
because its share token is the credential. The two download operations use
`x-avernet-raw-response: true` to document `200` byte streams and `302`
redirects instead of JSON success envelopes.

Collaboration templates moved to the internal contract as two read-only
operations under `/api/v1/collaboration/templates` and
`/api/v1/collaboration/templates/{template_id}`. They are the versioned
projection of legacy `GET /collaboration/templates` and
`GET /collaboration/templates/{template_id}`: the list returns the registry
catalog with localized text, the single-template read returns the raw
collaboration-definition YAML as `text/yaml` by default (`format=yaml`) or the
detail wrapped in the standard envelope (`format=json`). Catalog reads are not
scoped to a Bot or Session and declare optional User, App, and Bot Gateway
identities; the `text/yaml` success uses `x-avernet-raw-response: true`.

Validate the contract:

```bash
uv run --with pyyaml python src/bcs/scripts/validate_openapi_contract.py \
  --root src/bcs/api-contracts/v1
```

Build a deterministic, self-contained OpenAPI document for Swagger UI, Redoc,
Gateway aggregation, or client generation:

```bash
uv run --with pyyaml python src/bcs/scripts/bundle_openapi_contract.py \
  --root src/bcs/api-contracts/v1 \
  --output-dir /tmp/bcn-openapi
```

Export the same validated public contract as deterministic JSON for Gateway
`/docs` consumption:

```bash
uv run --with pyyaml python src/bcs/scripts/dump_openapi.py \
  /tmp/bcn.openapi.json
```

Export the internal contract for Gateway `/internal-docs` consumption:

```bash
uv run --with pyyaml python src/bcs/scripts/dump_openapi.py \
  /tmp/bcn.internal.openapi.json \
  --entrypoint internal.yaml \
  --path-prefix /api/v1/collaboration/
```

Pass `--root src/bcs/api-contracts/v1` to export a different checked-out
contract root. The generated JSON is self-contained: source-fragment `$ref`
entries are resolved and discriminator mappings point inside the JSON document.

Run the contract tests without changing the repository-wide Python
dependencies:

```bash
uv run --with pytest --with pyyaml \
  pytest src/bcs/tests/openapi -q
```

Generated bundle outputs are build artifacts and are not committed from BCS.
The Gateway-owned schema snapshots `apps/gateway/configs/schemas/bcn.openapi.json`
and `apps/gateway/configs/schemas/bcn.internal.openapi.json` must be regenerated
from these contracts when Gateway consumers need updated BCN API JSON. The
candidate YAML is reviewed before implementation;
compatibility checks compare later revisions against an approved baseline.

## Directed edge Java SDK model

[`edges/directed/v1/README.md`](edges/directed/v1/README.md) defines the additive
SDK proto and its mapping to the existing bodyless directed REST operations.
The bcnlib facade/client consume that model; no Triple server is published.
