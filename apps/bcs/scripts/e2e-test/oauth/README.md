# OAuth live-process E2E

Run `bash apps/bcs/scripts/oauth_e2e_coverage.sh` from the repository root.
Prerequisites: Python 3 (standard library only), OpenSSL, Rust, cargo-llvm-cov
and LLVM tools. No provider credentials, public network, database service or
company infrastructure is required.

The canonical `e2e_coverage.sh` runs this companion after the shared-stack and
caller stories. Failures propagate to Singlebox. Runtime profiles join the same
LLVM profile pool, and `oauth_e2e.json` is copied to the canonical BCS reports
and checked by `verify_singlebox_coverage_artifacts.py`. Thresholds are unchanged and no production paths are excluded; the formerly unreachable identity memory
repository is now exercised and is no longer on the skip list.

## Boundary and isolation

The required-features `bcs-oauth-e2e` binary runs the regular config loader and
SQLite server bootstrap. Its `--memory` mode runs the existing in-memory server
constructor. It exposes no extra routes and never seeds tokens or invokes auth
use cases directly. All identities and current sessions are installed by real
browser-bound callbacks. Production libraries and their compiled provider URLs
are unchanged.

A loopback HTTPS CONNECT simulator implements GitHub, Google, WeChat and Alipay
provider HTTP protocols, including one-use authorization codes, callback checks,
userinfo, token/userinfo failures, and signed Alipay responses. It never forwards
traffic. Only an explicit destination allowlist is accepted. Every run creates
an ephemeral CA and leaf certificate using OpenSSL; only child-process
`SSL_CERT_FILE`/`SSL_CERT_DIR` and the test browser trust it. TLS verification
remains enabled. Proxy and root-store environment settings are scoped to the
child, and loopback BCS calls bypass proxies. Keys, cookies and authorization
codes live only in a temporary directory/in memory and are not artifacts.

## Acceptance journeys

- Public Group policy (`public_group_policy.py`): two authenticated users exercise
  Owner-only reads/writes, publication, incremental member admission, and Provider
  re-registration on SQLite and Memory. A separate disposable SQLite process
  tests startup backfill and recovery. Only that fixture removes policy rows
  and injects a transaction-local loss to check rollback; consent changes go
  through the real Owner API, not SQL.

- Session retirement (`session_retirement.py`): on both SQLite and memory, a Human
  retires a Bot that leads a chat and is the initial assignee of a separate workflow.
  Repeated V1 launches and the legacy endpoint return `404 bot_not_found`; listing
  Sessions confirms no rows were added. A nonmember still gets 403. After a memory
  restart on the same data directory, the retired Bot stays missing and the surviving
  registration alone does not authorize retirement.

- SQLite and memory: all four providers log in, project the current user,
  refresh across V1/legacy entries, invalidate old tokens, revoke refreshed
  descendants, and protect new logins from stale logout.
- Browser binding: two jars, rotated challenges, duplicate/sibling callbacks,
  missing codes, wrong state/provider, and failed exchange/userinfo cleanup.
  Counters prove rejected foreign-browser callbacks never call token exchange.
- Credential/Origin boundaries: empty, duplicate, tampered, expired, foreign-env,
  legacy and superseded tokens; protected reads/writes, user-context mismatch,
  untrusted origins and first-success chain precedence.
- Explicit cutover: missing/empty `api` is a startup rejection; gateway-only,
  gateway-first, OAuth-only/disabled provider and independent explicit versus
  legacy origins.
- Default environment: with all environment-selection variables absent, both
  entry families retain `local`, the same internal user ID, and cross-entry
  refresh/revoke behavior over both SQLite and memory.
- Cutover modes: removing `[api.auth]` is rejected before startup; explicit
  gateway-only closes V1 only; disabling legacy OAuth too closes both.
- Friend-connect surface (memory only, `friend_surface.py`): the memory-mode
  companion is the only e2e runtime wiring the edge-permission in-memory
  stores behind the real `DbConnectService`. The scenario registers fresh
  bots via real human logins and drives the friend framework full link
  with assertions: legacy `/friends/*` create -> duplicate-pending echo ->
  pending inbox -> receiver-only accept/reject (wrong caller 403) -> edges on
  `/openapi/v1/collaboration/friend-connections` and legacy friend list -> accepted/
  rejected projections -> already-friends idempotency -> unknown target 404,
  plus the v1 openapi friend-connection surface under
  `/openapi/v1/collaboration/friend-connections[..]` (owner-scoped create and
  sent list, a non-receiver 403 decision that leaves the request pending,
  receiver-side owner accept/reject read back from the decided request row,
  the edge-backed connection list, the owner removal through the new DELETE,
  and a re-request that revives the same connection). This keeps the
  in-memory store implementations, the `EdgeConnectFriendService` facade and
  the v1 friend-connection application/adapter layer covered end to end; run
  it standalone with `python3 friend_surface.py --binary <bcs-oauth-e2e path>`.
  Disabled-provider refresh is rejected without a new cookie, while legacy
  refresh and logout remain governed by their independent contracts.
- Pending-state capacity: fill the public URL endpoint to its documented limit,
  reject excess issuance with 503 without a cookie, then complete an existing
  login to prove saturation neither evicts live batches nor prevents recovery.
- Concurrent V1/legacy refresh: exactly one HTTP request wins the CAS; stale
  logout still revokes its rotated descendant.
- BCS-only candidate discovery: two actual OAuth browser sessions register Bots,
  search as Human/managed Bot, enforce cross-viewer visibility and reject foreign
  perspectives. Pending requests become approved Connect edges only after the
  target manager accepts them. Lists and semantic search agree on `is_friend`,
  including a friend subsequently made private. A loopback BCSFuse stub checks
  real outbound recall scopes and supplies deterministic ordering, empty recalls
  and HTTP failures; a separate provider-disabled process verifies name fallback.
  Registration and relationship state are created through HTTP, never direct SQL
  or Core calls. These processes use the existing OAuth runtime profile pool and
  fail the companion on assertion errors, without changing coverage thresholds.
- Operator startup: malformed source tables/values, unknown/duplicate sources,
  missing fields, invalid URLs/origins/redirects, secret lookup/key failures,
  and JSON/TOML native-value guards must fail before any server is published.

For non-instrumented diagnosis:

```sh
cargo build --manifest-path apps/bcs/Cargo.toml -p bcs --features test-utils --bin bcs-oauth-e2e
python3 apps/bcs/scripts/e2e-test/oauth/story.py \
  --binary apps/bcs/target/debug/bcs-oauth-e2e --report /tmp/oauth-e2e.json
```

These tests do not claim to validate actual provider accounts/consent screens,
MySQL, or deterministic CAS scheduling. The existing provider, store and race
conformance suites remain complementary; their unit-test profiles are never
merged into the E2E pool.
