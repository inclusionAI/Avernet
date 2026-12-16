# bcs-bot Context

## Provides

- [Chat target resolution](src/core/bot_delivery.rs) checks the current Bot,
  Provider affiliation and downlink. `Legacy` skips Card reads and chooses
  WebSocket or Provider webhook. `Gateway` searches all interfaces for the
  configured JSONRPC 1.0 HTTPS destination. The exact target ID's `:` may be
  literal in generated Cards or encoded as `%3A` in the configured gateway path;
  outbound credentials and frozen routes always use the configured URL. No
  other URL components are normalized. A missing Card or interface
  logs `agent_card_missing` or `bcn_http_interface_missing` with the Run, Bot,
  scene and fallback transport. Store, affiliation and security errors propagate.
  Frozen gateway requests retain the selected interface across Card changes.

- Gateway chat and explicit `resolve_connector_target` may use an active
  Plugin's `bcs_bots` Provider ID and reference when the binding is absent.
  A disabled binding rejects delivery. The Card's Bot, Provider and reference
  must agree with the resolved identity. Frozen routes recheck current ownership.
  This lookup confers no webhook or management privileges.
- For Connector lookups, BotCore passes eligible URLs in Card order to the
  [host selector](../../service-api/bcs-service-api/src/core/registry.rs).
  It keeps the validated binding, tenant and streaming mode for the returned
  index. A missing or out-of-range index stops resolution. Ordinary lookups
  still select the first eligible interface.
- `agent_card` evaluates Card security requirements. `provider_downlink`
  requires an enabled, nonblank `downlink_bcs_to_provider` credential even
  for an anonymous Card. Missing business interfaces and authentication
  failures stop resolution.

- Delivery and abort do not infer WebSocket from a missing local Provider binding.
  A retained affiliation marker needs current, nondeleted Plugin metadata to select
  WebSocket. A missing Gateway route or missing metadata is an explicit error until
  the Provider configuration is restored. Ordinary Bot routing is unchanged; SQL
  has no local marker and pays no extra query for this check.
- Ordinary retirement uses a registration read independent of heartbeat, then the
  existing current-role, TC-origin and Provider guards. Identifying an offline Bot
  does not authorize the historical creator to remove it.


- Optional post-commit catalog change notifications for Bot registration, descriptors, visibility and deletion.

ProviderCore validates optional slugs and returns a credential-free
ProviderBasicInfo projection for public discovery, including disabled Providers.
ProviderManagement consumes this through its core contract. Additive slug-aware
registration/update methods preserve old core callers; writes keep existing
Provider admin and Human owner checks. Corrupt discovery config remains an error.

- `BotCore::find_agent_registration` exposes the repository's authoritative,
  fallible Agent registration projection without runtime hydration or writes.
  The V1 self facade calls it only after trusted Agent identity verification.

- Authenticated provider coordination callbacks share reference claims with stream intake.
- Bot service implementations for BCS, including the independent Bot
  control-plane Core.
- Authorized candidate search (`BotCandidateSearchCore::search_authorized`)
  used by the OpenAPI V1 search entry. It reuses the existing worker
  recommendation and tag enrichment, asks the control plane to validate the
  whole deduplicated recall batch with the viewer dimension plus approved
  `friend_ids`, preserves provider order, then hydrates `RegisteredBot` rows
  with the strict batched `registry.try_get_many`. Provider absence/failure or
  an empty authorized subset falls back to a viewer-scoped name query;
  control-plane and registry failures propagate as errors. Authorization
  uses the control-plane `search_candidate_records` contract, which must not
  hydrate Provider metadata; only final displayed Bot IDs use the hydrated
  control-plane projection. The legacy `search_candidates` policy is unchanged, and the authorized entry fails
  closed until composition wiring injects the control plane. Genuinely missing
  registry ids are skipped even when the entire semantic subset vanishes,
  returning an empty `Semantic` result without triggering name fallback.
- In `/bots/discover`, exclude the requester and candidates outside the requested
  visibility before checking friendship. The SQL store reads at most 100 remaining
  IDs per batch (no query for zero IDs). Friendship-dependent filtering still runs
  on the resulting live edges.
- Bot onboarding, discovery, status, connectivity, and binding metadata behavior.
- Application-facing orchestration around registry reads and writes.
- Admin onboard (`BotOnboarding`) applies an optional `AvatarChange`
  together with the merged capabilities through the single existing-only
  profile write (bot-avatar plan Task 5). BotCore applies the existing Provider
  identity protection before that composite write: an omitted `agent_code`
  retains the persisted parent, and an explicit reparent is rejected before
  either capabilities or avatar can change. If identity validation rejects an
  unavailable Bot, a strict repository read confirms absence before classifying
  it as `Missing`; read failures propagate. A missing or soft-deleted target
  — including one that slips away between the precheck and the write —
  returns the legacy `onboarded=false` shape and persists no row. Independently
  of that application-layer guard, the store implementations treat the runtime
  AgentPass identity (`agent_code`/`agent_token`) as registry-owned: the
  profile write covers profile fields only and preserves the live identity in
  both the durable record and the in-memory publication (PR-3488 review — the
  merged profile snapshot carries no credentials, and publishing it wholesale
  would silently disable the Bot's outbound interceptor chain).

## Consumes

- `bcs-service-api` contract traits and DTOs.
- `plugin-api/*` contracts when persistence or cache support is needed.
- Pure utility crates for IDs, logging, and serialization.

## Allowed dependencies

- `auxiliary/bcs-observability` for log-only operation observations and correlation.

- `service-api/*`
- `plugin-api/*`
- Utility crates such as `uuid`, `serde`, and `tracing`

## Forbidden dependencies

- `bootstrap/bcs`
- `adapters/*`
- Concrete `plugins/*`
- `external-clients/*` crates not listed in `Allowed dependencies` above

## Configuration

- Bootstrap injects `UplinkConfig` into the streaming connection use case.
  After authentication, explicit V3 requests may select allowed built-in MCP
  profiles. This is deployment-wide authorization, not per-Bot provisioning.
  Only the negotiated kind is process-local; reconnect/disconnect clears stale
  selection. Provider-bound coordination resolution remains Provider-owned.

- Bootstrap injects stores, collaborators, and policy knobs explicitly.
- This crate must not choose concrete plugins or inspect env directly.

## Runtime ownership

The crate owns registry business rules, status/connectivity semantics, and Bot
control-plane persistence orchestration such as Provider hydration. It does not
own socket runtime state or transport handling.

Provider event ingestion authenticates the Provider/Bot binding before asking
the message-flow application contract to reconcile a durable managed run. Late
terminal events can survive an expired run cache; this service does not own the
delivery state machine or resume nonterminal streams from durable metadata.

## Tests

- `cargo test --package bcs-bot --manifest-path src/bcs/Cargo.toml`
- `cargo check --package bcs-bot --all-targets --manifest-path src/bcs/Cargo.toml`

BotCore resolves binding webhook overrides before the optional Provider default. Gateway registration validates an effective endpoint before writes; address-only PATCH validates Provider ownership and preserves capabilities. Explicit receiver failures do not select a fallback endpoint.

ProviderRegistrationCore consumes typed owner/self-service policy and BotProviderRepoPort.
It reauthorizes token-scoped registration, validates mode/endpoint before creation,
and reads the injected ProviderCredentialRepoPort
for gateway readiness: the downlink credential must exist, be enabled and have a
nonblank secret. Credential read failures propagate; issuance and upstream never
read or require that credential. Bot creation and gateway projection are atomic in SQL;
Human/owner-edge writes follow and failures propagate, without journal-based resume.
Duplicate Provider/ref returns Conflict; distinct refs may share a valid register token.
New Provider registrations also preflight the active name within the current
Provider/environment, including non-A2A Bots. Legacy Provider-admin registration
uses BotProviderRepoPort before registry writes; trusted atomic registration
performs the same fresh lookup in its store. Existing binding replay retains its
idempotent behavior. The additional lookup returns at most one identifier and does
not provide a cross-process uniqueness guarantee; a DB index is deferred pending
production data repair. Lookup failures propagate rather than allowing registration.
Upstream memberships never create delivery bindings or MOCK credentials through this
flow. Legacy Provider-admin plugin registration retains its MOCK/preserved-token rules.
Both flows derive ordinary AgentPass Bot `agent_code` from `provider_bot_ref`.
Subbot mode parses the last colon in the client-composed `provider_bot_ref`,
validates both parts and preserves the parent in `agent_code` and the full ref
unchanged, in either connection mode, using the loaded Provider config
and existing atomic Bot write. This does not add a repository read or a separate metadata update.
BotCore, ProviderCore and ProviderManagement synchronize gateway webhook/deletion
changes through the injected projection. Delivery switching validates affiliation
before owner-edge writes. Bot control-plane views hydrate upstream affiliation from
Bot metadata without treating it as HTTP delivery or adding gateway-only privileges.

Provider coordination policy also follows Bot-owned affiliation for plugin Bots.
After authentication, the runtime connect use case matches an explicit V3 MCP
client kind against that policy; only unaffiliated Bots use deployment-wide
uplink grants. Deleted ownership, missing/disabled Providers and malformed policy
fail closed. Reconnect reads current policy rather than persisting an entitlement.
Policy resolution is bounded: plugin ownership uses one indexed metadata read and
one Provider lookup (the Provider store's existing cache applies); legacy unbound
or Gateway paths may additionally read the binding projection. There are no scans,
batch fan-outs, new caches or writes. Message flow retains its per-run surface cache.

## AgentPass subbot identity

New Providers may use `agentpass-subbots`. Both registration paths normalize
parent plus Bot slug, create independent Bot credentials and reject occupied
references. Ordinary updates retain the persisted parent. BotCore resolves
parent/token plus optional Actor against current environment-scoped metadata;
subbots require Actor for parent credentials, while Static Tokens identify their
Bot directly. Provider events and runtime connection use cases enforce the same
identity before mutation. See `docs/agentpass-subbots.md` for the full contract.

## Provider collaboration scope

Provider collaboration scope is resolved from live Provider metadata by BotRegistryCoreService.collaboration_owner. Same-owner authorization uses persisted created_by; missing affiliated Providers and malformed policies fail closed. Provider admin commands expose optional scope, and cannot relax same_owner. See specs/2026-10-13-provider-collaboration-scope/spec.md.

Legacy Provider registration preflights affiliation before merging Bot capabilities or credentials, for both plugin and gateway modes. This catches existing public memberships without modifying the Bot; storage independently revalidates under its policy/row locks.

## A2A Card core

`A2aBotCore` implements `A2aBotCoreService` using active Gateway affiliation and
the `A2aBotRepoPort` CAS boundary, including the unchanged-Card projection resync
used by refresh. It does not perform HTTP access, parse SDK
types or authenticate Provider management requests. Those use cases live in
`crates/application/bcs-app-a2a-bot`. Bootstrap injects the collaborators.

The Bot query facade receives the same Core as a read collaborator. Detail,
discovery and search responses expose an optional full `agent_card`, preserving
skills/descriptions and unknown fields without rewriting legacy capabilities.
Existing BCS visibility, ownership, organization and friendship gates run first.
Core batches Card reads; discovery predicates identify nonmatching A2A Bots
without loading their full payload or falling back to legacy capabilities.
Cards are read from persistence, so refresh needs no duplicated query cache.
Query/discovery orchestration is in application/bot_query.rs and bot_cards.rs.
Refresh failure preserves the last validated Card for new sends and cancellation.
New delivery interfaces derive from current egress/gRPC policy, without a saved
route projection; availability uses the same pure selector.
Affiliation, disabled binding/Provider/downlink and credential checks remain
unchanged. Cancellation skips new extension negotiation and the outbound adapter
uses the already-frozen Run endpoint/Task. No new database read or cache is added.
Delivery targets project typed extension declarations with their required flag
and full params. Core does not select an experimental draft/business profile;
that interpretation belongs to the outbound protocol adapter. Invalid stored
declarations fail rather than silently dropping negotiation data.


ProviderRegistrationCore supports explicit validated A2A registration. It requires
current Provider management authority (not self-service alone), Gateway mode,
enabled downlink/credential and matching Card identities. No webhook default is
required; the repository commits Card and existing ownership lifecycle together.


`A2aProviderRegistrationCore` implements the Provider-admin A2A admission Core.
It consumes ProviderCoreService and the existing BotProviderRepoPort atomic
ownership/Card create; no network or SDK code is added to Core. It repeats
management/downlink authorization after application Card fetch, normalizes the
Provider identity, preserves a delegated owner and audits the actual Provider.
Duplicates, tombstones and concurrent collisions fail without credential replay.
The transaction is the existing composite; no migration or second partial Bot
write is introduced. Admission adds bounded per-request reads, no registry scan.

Custom AgentCard bindings use the deployment-installed bcs-a2a-binding-api registry for pure route selection. No transport or plugin implementation is imported by core.


## Provider identity versus authority initialization

Ordinary `ProviderBotCoreService::register_provider_bot_with_bot_uuid` registers
identity/delivery metadata only and requires exactly one owner. Multi-user input
returns `InvalidOperation` before any Bot write instead of silently ignoring
managers. `ProviderManagement` validates/splits the public `owners` snapshot,
passes only the first owner to that Core, then uses the separate
`register_provider_bot_with_initial_managers` Core entry for a nonempty snapshot.
Fresh multi-user admissions commit Bot/binding/authority together through the
existing ownership repository composite. Existing version-0 multi-user
attachments conflict before writes; they need explicit reconciliation. Empty
snapshots retain the legacy identity-plus-Registry initialization path. A2A's separate registration Core continues to consume the
entire snapshot because its store composite commits identity/Card/authority
atomically. Re-registration never synchronizes existing manager/owner authority.

Provider retirement refuses a Bot that still has an active organization membership;
disabling an organization disables its memberships, so a disabled organization does
not block retirement. Re-registering a retired Provider/ref is instead an explicit
reactivation: it retains the original Bot UUID (ignoring any supplied replacement),
replaces the registration snapshot and runtime credential, and initializes only the
new owner/manager snapshot. Both metadata tombstones and legacy binding-only
tombstones are supported. Active-Bot replay semantics, strict create-only methods,
and the separate A2A registration flow are unchanged.

The fresh multi-user path adds one indexed Bot lookup, not a scan. It reuses the
bounded ownership transaction (maximum 100 managers, no network within it).
Provider authentication, endpoint checks and Plugin MOCK/subbot credential rules
remain unchanged. Initialized replays never synchronize managers. The new Core
entry fails closed on unsupported nonempty snapshots; its empty default delegates
the legacy method for source-compatible implementations.

## Effective Bot visibility

Control-plane explicit visibility/strategy patches delegate visibility
normalization to the repository's atomic write boundary. Private stays private;
otherwise only Open strategy plus an empty active organization scope becomes
public. All other visible configurations are protected, including when
restrictions are introduced on a formerly public Bot. A friend_ext-only write
normalizes only on an empty/non-empty active-scope transition; approval
metadata and same-category replacements preserve visibility. The repository
supports legacy public-only requests as all-visible intent by atomically
deriving Open and clearing active agent scope while preserving other extension
fields. Explicit visibility=public together with Open also clears scope;
explicit non-Open strategies preserve it, and supplied friend_ext still wins. Core must not synthesize unconditional
visibility from a pre-read. Catalog notification follows successful writes as before.

## AgentCard catalog notifications

A2aProviderRegistrationCore and A2aBotCore accept an optional CatalogChangePort.
Registration, replace and successful Card CAS writes notify exactly once after
commit. Failed writes do not notify; a subsequent response read failure does not
undo a committed notification. The call site emits an allowlisted
`agent_card.catalog_change_requested` observation (Bot/Provider/ref/revision and
existing request ID). The port and queue still carry only resource identities;
no tracing or transport context is required by Core.

## Generated Card identity on ordinary profile writes

The shared profile identity guard reads Card content through the bounded
`A2aBotRepoPort::cards_for_bots` contract (one ID/one keyed query), not the
native Provider-management `get` record. Generated Cards on unaffiliated Bots
and binding-only legacy Bots therefore remain readable by ordinary onboarding
and capability/profile updates. These writes preserve the stored Card/revision
and nullable affiliation. Card-name and Provider-parent identity protections
remain enforced; malformed Cards and database failures still propagate. Native
Provider Card management admission is unchanged.

## Generated Card registration replays

W-before-P registration distinguishes an existing Bot from an already affiliated
replay: a first attachment uses `attach_provider_bot` before publishing its
replacement profile/Card, retaining its credential and initialized authority.
That port rechecks affiliation policy and membership under its existing
persistence boundary. Attachment errors propagate before Card writes; if the
later profile write fails, affiliation remains committed and the error is
returned. Retrying completes the Card update without reattaching or resetting
authority. Affiliated replays do not rewrite Provider metadata or bindings.

Generated Card replacement adds no display-name uniqueness check. It updates the
requested Bot identity even when another registered Bot has the same display
name; existing name checks in ordinary registration and restoration are unchanged.

First attachment reuses the existing membership read and cached binding lookup
plus the short affiliation transaction (three guard queries and one Bot update;
Plugin mode adds no binding). Affiliated Card replacement adds no name query.
No loop, new cache, retry, or network call is introduced inside that transaction.
