# V1 API Authentication Contract

Status: active (V1 API auth plugin chain, 2026-11; explicit `[api.auth]` is
required for server startup). This document pins the
wire-level contract of the configurable `/openapi/v1/auth/*` facade and the
authentication sources behind the V1 protected routes. The YAML surface is
in [openapi/auth.yaml](../openapi/auth.yaml) — the assertions that keep this
document honest live in `scripts/test_api_auth_contract.py`. Implementation
contexts: `crates/application/v1/bcs-app-auth`, `crates/plugins/bcs-auth-oauth`,
the `bcs-api-http` delivery adapter, and the bootstrap composition root.

Three sources of authority, in reading order:

1. The checked-in OpenAPI YAML (machine-validated).
2. This document (human-pinned semantics the YAML schema cannot express).
3. The design spec `docs/superpowers/specs/2026-11-02-v1-api-auth-plugin-chain-design.md`.

## 1. Envelope and error mapping

The V1 JSON envelope has `code`, `message`, `data`, and `request_id`, plus
optional `traceId` for a recorded service trace. Errors carry
`data.error_code`. The HTTP status and error code identify each failure family.

| Status | Envelope `code` | `error_code` | Producing conditions |
| --- | --- | --- | --- |
| 400 | 40000 | `invalid_state` / `invalid_login_state` / `missing_code` | Callback without (or with a broken/duplicated/foreign) browser challenge or pending state, or without an authorization code |
| 401 | 40100 | `unauthenticated` | No source matched, or the presented session is invalid/expired/revoked/superseded — INCLUDING a lost refresh rotation race (never a 500) |
| 403 | 40300 | `forbidden` | A verified identity is rejected by source policy on the protected surface (final — the chain is never re-entered) |
| 403 | 40300 | `forbidden` | Pinned current behavior: an ordinary cookie-authenticated write on any OTHER protected route whose browser Origin fails the per-source CSRF gate also surfaces as plain 403 `forbidden` — only the login-family writes `/auth/refresh` and cookie-bearing `/auth/logout` use the distinct `browser_origin_untrusted` code below |
| 403 | 40300 | `session_forbidden` | Refresh rejected because the verified session provider is not enabled in the explicit V1 OAuth chain, or its environment is not accepted; no rotation and no session cookie |
| 403 | 40300 | `browser_origin_untrusted` | Cookie-authenticated unsafe write (`/auth/refresh`, cookie-bearing `/auth/logout`) with a missing, malformed, or untrusted Origin |
| 404 | 40400 | `auth_not_configured` / `provider_not_found` / `provider_not_enabled` | No OAuth source configured, or the callback path names a provider outside the enabled chain |
| 409 | 40900 | `login_session_conflict` | A concurrent login replaced this identity's session instance between the revision read and the atomic install; the browser restarts the login batch |
| 500 | 50000 | `internal_error` | Internal translation or contract violation (sanitized message) |
| 502 | 50200 | `bot_identity_unavailable` (bot registry path) or `token_exchange_failed` / `userinfo_request_failed` (third-party callback failures) | The pre-existing Bot identity store fault class is UNCHANGED; third-party credential exchange failure is a 502, not 503 |
| 503 | 50300 | `auth_dependency_unavailable` | A strict-auth backing dependency (session identity store, pending login store, verifier store) is unreachable. Never folded into a denial, an Ok(None), or an unconditional write |

Two 5xx classes are deliberately distinct: the strict authentication
dependency outage is **503 / 50300 / `auth_dependency_unavailable`**, while
the long-standing signed-Bot registry outage keeps its **502
`bot_identity_unavailable`** mapping. The YAML response objects are
`shared.yaml#/AuthDependencyUnavailableResponse` and the per-operation
`502` entries.

`logout` attains `200` only after the revoke committed (or there was no
cookie at all — the idempotent boundary). A persistence failure is 503,
never a 200 with a cleared cookie: best-effort logout is prohibited.

## 2. Authentication sources and precedence

Sources are configured under `[api.auth]` (see the [config
contract](#5-configuration-contract)); the legacy `[auth]` section keeps its
own frozen semantics. The chain executes strictly in configured order:

| Source result | Chain behavior |
| --- | --- |
| NotApplicable (no credentials for this source) | try the next source |
| Authenticated | STOP; this source's identity is the caller; lower sources never run and cannot add claims |
| InvalidCredential | 401 immediately — no fallback |
| Forbidden | 403 immediately — no fallback |
| DependencyUnavailable | 503 immediately — no fallback |
| Internal | 500, sanitized |
| All NotApplicable | 401 |

Consequences that are contract, not implementation detail:

- first-success short-circuits; a request may carry credentials for several
  sources, but once one authenticates the rest are ignored — they neither
  strengthen identity nor can trigger a failure;
- a failing enabled source is never rescued by a later source (no
  fallback-on-error), and a credential for a source that is NOT in the chain
  simply does not participate: it neither authenticates nor fails the
  request — a valid cookie for an unlisted provider is only ever seen as
  "no credentials" unless a chained source accepts it;
- source and identity are never merged: OAuth never turns a Bot into a
  Human, and accounts never merge on email or name equality;
- the verification context records which registered source and which
  credential kind actually authenticated the request; CSRF and cookie
  rules read this actual context, never credential presence heuristics.

## 3. Session instance model (sid/revision) and cookie contract

Every OAuth session is one **session instance** of the `(user_id, provider,
env)` scope: a random `session_id`, a monotonically increasing `revision`,
and the SHA-256 hash of the current credential. The browser holds an HS256
JWT whose REQUIRED claims are:

- `sub` — internal BCS user id;
- `src` — the instance name of the OAuth provider that established the login;
- `env` — environment part of the session scope address;
- `session_id` — the session instance id (max 64 chars);
- `revision` — CAS revision the token was signed for;
- `iat`, `exp` — unix seconds; `exp` is enforced inclusively;
- `name` — OPTIONAL display snapshot; verification joins the live identity row.

Both login entries use the configuration loader's environment resolution,
including its `local` fallback when the environment variables are absent or
unrecognized; changing the entry must not create another identity namespace.

Legacy tokens without `env`/`session_id`/`revision` are rejected by the
strict verifier and by the refresh/revoke paths — the 2026-11 security
upgrade invalidates them; users must re-login. External JWT-only verifiers
of `bcs_session` (offline signature+expiry decoding) necessarily lose all
session-instance visibility — revocation, rotation, and revision are
invisible to pure JWT validation, so the server-side strict verify (which
owns the stored hash/revision) is authoritative. Only the SHA-256 of the
JWT is stored (64 hex chars). Storage conformance:

- **MySQL deployments MUST run a strict SQL mode.** The token hash column is
  `VARCHAR(64)` — exactly 64 chars with zero headroom. A non-strict mode
  silently truncates and thereby accepts forged hashes; that deployment is
  unsupported.
- Session ids must stay within `VARCHAR(64)` (128-bit random hex or
  dash-less UUIDs fit).

Lifecycle writes are compare-and-swap and atomic per instance:

- `install_login_session` — new login installs a NEW session instance
  (replaces any prior active instance); a lost race surfaces as 409
  `login_session_conflict`;
- `rotate_session` (refresh) — matches scope + session_id +
  expected revision + expected hash; a lost race is 401
  (`unauthenticated`), never an unconditional rewrite; the same-second
  refresh still yields a DIFFERENT token (revision changes the claims);
- `revoke_session` (logout) — revokes BY session instance, killing the
  rotated descendant too; a stale logout of an already-replaced instance is
  an idempotent success and cannot touch a newer login.

Explicit V1 refresh additionally checks the provider from the strictly verified
session against the configured OAuth allowlist before signing or writing. A
valid session from a disabled provider returns 403 `session_forbidden`, without
`Set-Cookie` or a rotation UPDATE. Verification still costs one session SELECT;
an allowed refresh adds exactly one CAS UPDATE. A Gateway credential cannot
substitute for this policy. The legacy `/auth/*` refresh keeps its own
selection; logout remains available for a disabled provider so its session can
be revoked.

Cookies:

- Session cookie: `bcs_session = <jwt>; HttpOnly; Secure (https transport);
  SameSite=Lax; Path=/`.
- Login challenge: the callback family prefixing every URL discovery with a
  browser proof. `GET /auth/url` sets `__Host-bcs_oauth_login = <nonce>;
  Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=300` on production HTTPS.
  Plain-HTTP local development uses the separate, non-`__Host-` name
  `bcs_oauth_login` — production never downgrades, and EXACTLY ONE name is
  accepted per transport (the OTHER mode's cookie never satisfies the
  binding, so a hostile-subdomain `Domain`-scoped cookie planted over
  production HTTPS cannot be replayed).
- Both entries derive the challenge mode from the configured public base
  URL scheme, independently of the legacy session-only `cookie_secure`
  override. HTTPS challenges always use the secure `__Host-` form, even
  when that session override is false; HTTP challenges keep the local name
  even when the session override is true. Issue, consume and cleanup use
  the same challenge mode.
- The completing `302` carries TWO separate `Set-Cookie` headers — install
  `bcs_session`, clear the challenge (Max-Age=0) — appended, never a merged
  comma form; a matched-but-failed completion still clears the challenge and
  never installs a session cookie.
- The nonce never appears in URLs, JSON, query parameters, or logs; login
  responses (and every auth-flow response) carry `Cache-Control: no-store`.
- The in-memory pending-login store is bounded to 4,096 provider states.
  Each issue/consume reclaims up to 64 expired batches; consumed batches also
  leave the expiry index immediately. A full store rejects issuance with
  503 `auth_dependency_unavailable`, no new challenge cookie and no eviction
  of other live logins.
- One outstanding batch per browser: re-issuing the URL list rotates the
  nonce and invalidates the earlier batch in that browser; a callback from
  another browser is rejected WITHOUT consuming the initiating browser's
  pending state.

`/openapi/v1/auth/user` preserves the verified identity's optional avatar
as display-only data. The delivery verification result carries it from the
same strict session snapshot as the caller; projection does not rerun the
credential chain or add another session SELECT. Header sources without an
avatar keep returning null.

## 4. Shared-writer safety and deployment constraints

- The unconditional `update_token` write path of the pre-2026-11 facade is
  REMOVED. All writers — legacy `/auth/*` and V1 `/openapi/v1/auth/*` — use
  the same strict engine, so the legacy entry cannot bypass browser binding
  or atomic session semantics (legacy keeps its response shapes, not its
  old safety weaknesses).
- Mixed-version rollout of old and new binaries against one shared session
  store is NOT a supported upgrade path: old binaries that still write
  unconditionally can resurrect revoked sessions. Upgrade = drain old
  writers → migrate schema → deploy the fixed writers → re-login.
- Multi-instance deployments: OAuth login requires either an atomically
  shared pending-login state store, or explicit single-instance/sticky
  routing. Without one of them the OAuth source must stay disabled.
- Rollback does NOT mean removing `[api.auth]`: this and later builds reject
  an absent section at startup. Prefer rolling back to a known-good build that
  accepts the SAME explicit config and secrets. If compatibility behavior is
  genuinely required, only an older compat-capable build may be restored, and
  it must receive its own required config and secrets; never re-enable a build
  that writes sessions unconditionally or restores sid-less JWTs. The schema
  (sid/revision columns) and the session JWT contract persist, so pre-upgrade
  sid-less sessions stay invalid in either direction — re-login is the
  recovery. Use explicit gateway-only `[api.auth]` to close V1 login-family
  routes; closing all OAuth also requires disabling legacy OAuth writers and
  blocking/draining both route families (see the migration rollback runbook).
- When explicit V1 OAuth and a legacy OAuth session reader or login writer
  are both configured, `api.auth.session_signing_key_secret` MUST resolve to
  exactly the same signing key as `auth.oauth.jwt_secret`. A mismatch is
  startup-fatal (`session_signing_key_mismatch`), without printing either key.
  They share the `bcs_session` Cookie and session store; independent keys
  cannot define independent sessions. V1-only and gateway-only deployments
  do not impose this cross-entry key requirement.
- The identity model stays: `ensure_identity` per
  `(provider, external_user_id, env)`; deleting a session never deletes the
  identity row or user assets.

## 5. Configuration contract

`[api.auth]` is the V1 chain and is REQUIRED for V1 server startup. A raw
config may omit it for offline parsing (DB-only admin configs), but every
server entry point fails with `InvalidConfig` naming `api.auth` before any
secret/database/infrastructure/port side effect; omitting the section never
enables a compatibility assembly. A direct Rust call to
`select_v1_authentication` is rejected the same way.

`GET /openapi/v1/auth/user` uses the same unified verifier as the protected V1
routes; there is no separate current-user compatibility selection and no
fallback on failure. The legacy `/auth/*` entry keeps its own legacy chain and
response shapes on the shared hardened lifecycle, but it is independent of
`[api.auth]` and never inherited by it.

A present `[api.auth]`
fully defines
the chain: `chain` (required, ordered, unique, non-empty), plus
`public_base_url` and `session_signing_key_secret` (required with any OAuth
source), `session_idle_timeout_minutes` (default 30, positive, expanded once
to seconds), `success_redirect_path` (in-site relative path only, default
`/`), `trusted_browser_origins` (required with any cookie-kind source,
forbidden otherwise: exact `scheme://host[:port]` matches, no wildcards/paths/
userinfo). Callbacks are always `{public_base_url}/callback/{provider}`,
never appended `/auth`, never inferred from Host/Forwarded headers.
Plain HTTP public bases are restricted to loopback hosts (`localhost`,
IPv4 loopback, or IPv6 `::1`, including bracketed IPv6 URL notation).

Per-source tables under `[api.auth.<name>]`:

- `gateway` — `issuers` (default `["gateway", "backend"]`), `audience`
  (default `bcs`), `key_id` (default `bare`), required `signing_key_secret`;
- `alipay` — required `client_id`, `private_key_secret`,
  `alipay_public_key_secret` (RSA material verified at startup);
- `github` / `google` / `wechat` — required `client_id`,
  `client_secret_secret`.

Secret fields are logical references into the secret backend (a key NAME),
never literal material. Two hard rules that operators keep tripping on:

1. **The provider table being present does not enable anything.** A provider
   joins the surface only by appearing in `chain`. A present-but-not-chained
   table is structurally validated (and its secrets are NOT read, no
   client is initialized) and otherwise inert.
2. **The local/mock plugins never join this chain implicitly.** `[api.auth]`
   selects only registered named sources; the legacy `local`/legacy-mock
   choice of `[auth]` is not inherited, and there is no production Mock
   source. Test identities come from injected fakes in tests, not from
   config.

Full samples (gateway-only, OAuth-only, mixed) live in
`configs/bcs-config-example.toml`; the local profile carries its active
gateway-only block in `configs/bcs-config-local.toml`.

### Public Rust API changes (breaking)

This cutover changes exported bootstrap/HTTP types, so downstream crates that
compose BCS must be recompiled against the new API; it is not an internal-only
change:

- `select_v1_authentication` now returns `Result<BuiltApiAuth>` and rejects an
  absent `[api.auth]`; the `ApiAuthSelection` enum and its compat branch are
  removed.
- `ApiState.auth_user_verifier` is removed; V1 current-user uses the single
  unified verifier built from the explicit chain.
- test-utils `BcsServer::new_with_secret_access_for_tests` is the supported
  constructor; paths that relied on an implicit default chain must supply the
  explicit `[api.auth]` block and its matching secret. In-process
  `BcsServerState::default()` and `memory_for_config` now compose through the
  same explicit constructor: they inject the shared gateway test fixture and
  the fixed test key in place of any process-environment secret (test-only
  behavior, still not reachable on production paths).
- Server construction preflights the required section (`InvalidConfig("api.auth
  is required for V1 server startup")`) before secrets, infrastructure, DB,
  migrations or listening.

## 6. Route coverage

The one composite verifier, built from the explicit `[api.auth]` chain, covers
the V1 protected collaboration routes (public OpenAPI and internal API), the
Bot Authority router, the connection-token route, and `/auth/user`. Manifest,
public registration, invitation claim, and public draft reads keep their
existing dedicated trusts. The legacy browser Human chain
(`/collaboration/user/**`) and `/auth/*` stay on their own legacy verifiers and
are NOT switched to this chain.

Route coverage follows the explicit chain, not a config-presence fallback:

- **gateway-only** (`chain = ["gateway"]`): `GET /openapi/v1/auth/user` returns
  200 for a valid Gateway Human, while the V1 login family (URL discovery,
  callback, refresh, logout) answers 404 `auth_not_configured`.
  `POST /openapi/v1/auth/url` is not a registered method/route and returns
  405, not `auth_not_configured`.
- **OAuth-only / mixed**: URL discovery, callback, refresh, logout and `/user`
  are all mounted; a provider outside the explicit chain answers
  `provider_not_found` / `provider_not_enabled`.

## 7. Supersession and version boundaries

The 2026-08-28 OpenAPI Auth Facade design is superseded by this contract for
current behavior. It documented (a) missing-gateway → cookie fallback and (b)
best-effort logout; the 2026-11 security upgrade removed both intents (the
cookie path was never implemented as described, and best-effort persistence
violates the repository-wide rule that failed writes must surface as errors).

The 2026-11 configuration cutover additionally removed the "absent `[api.auth]`
= compatibility assembly" model: an explicit section is now required for server
startup. Sections of the older design, provider notes and migration notes that
presume absent-config compatibility, a compat current-user verifier, or
unconditional `update_token` session writes are version-bound: they describe
pre-upgrade binaries or superseded intent and are retained only as history.
See also
[../gateway-principal/contract.md](../gateway-principal/contract.md) for
the typed gateway principal that remains a first-class explicit production
source.

### Invite-code issuance authorization

Authentication success is not permission to issue invite codes.
`POST /api/v1/collaboration/invite-codes/init` forwards the verified caller to
`InviteCodeService::init_invite_codes`, which requires an exact match of
`caller.user.id` in the deployment's `[invite].issuer_user_ids` allowlist.
The default empty list denies all issuance with HTTP 403 / `forbidden`.
The same policy applies to OAuth and Gateway users; a Bot/App/AccessKey identity
alone is not an issuer. Usernames, provider account IDs, Origin and an existing
invite-code binding do not confer issuance authority. No later authentication
source is retried when application authorization fails.

Operators must explicitly configure the authorized users before using manual
issuance. For OAuth, use the internal `user_id` returned by
`GET /openapi/v1/auth/user`, not a provider ID or the `human_` Actor ID. Config
changes take effect on restart. This intentionally tightens the former behavior
that allowed any authenticated caller to issue codes; existing code/binding
records and anonymous public-claim limits are unchanged. Neither disabling
`invite_code_gate_enabled` nor exhausting `public_claim_max_count` bypasses
issuance authorization. Authorized manual issuance is independent of that
public quota and records `human_<user_id>` as its creator.

This is a source-level Service API change: `InitInviteCodes` now requires the
verified `caller`; HTTP clients still send only `{ "count": N }`. The application
checks the in-memory allowlist before generation or repository access, adding no
DB round trips; successful generation retains the existing per-code insert and
collision retry behavior. The auth chain still performs its normal single
strict-session read for OAuth requests.
