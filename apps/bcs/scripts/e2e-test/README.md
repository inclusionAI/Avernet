# Live E2E coverage stories

`e2e.sh` runs HTTP/Workbench user journeys against the shared Singlebox stack.
`../caller_e2e_coverage.sh` and `../oauth_e2e_coverage.sh` run isolated companion
processes. All producers — the `e2e.sh` stories plus the four companion
producers listed below — finish before `../e2e_coverage.sh` aggregates their
runtime profiles into a single merged report; the changed-line gate measures
changed production lines against that merged profile. Standalone `cargo test`
runs that are not wired as companion producers stay outside this report. See
[Companion producers and aggregation caliber](#companion-producers-and-aggregation-caliber)
for the boundary between the e2e-reachable and contract-companion calibers.

## Companion producers and aggregation caliber

`e2e_coverage.sh` aggregates four companion producers in addition to the
`e2e.sh` HTTP/Workbench stories: `caller_e2e_coverage.sh`,
`oauth_e2e_coverage.sh`, `cell_e2e_coverage.sh` and
`db_contract_e2e_coverage.sh`. Each is a wired producer (run through
`ci/companion_coverage.py` in the parallel phase, or invoked directly in the
standalone flow) that finishes before aggregation and contributes runtime
coverage of the production code it exercises. They are not standalone
`cargo test` runs; they are emitted through the production API surface.

The aggregate covers production source only. Every companion's own test
source is excluded by the `--ignore-filename-regex` filter in
`e2e_coverage.sh`, so harness code never pads the production totals; only the
production lines those suites execute are counted.

Two calibers compose the merged changed-line coverage:

- The `e2e.sh` stories and the `caller`, `oauth` and `cell` companions reach
  production lines through the shared SQLite e2e stack or isolated public
  surfaces. Their coverage is e2e-reachable.
- The `db_contract` companion covers database error-contract lines the SQLite
  e2e stack can never reach through HTTP: MySQL driver error-header parsing
  (`mysql_async` and mysql CLI shapes, produced only by a real MySQL driver),
  the file-backed busy-BEGIN `LockWaitTimeoutRolledBack` marker, the
  session-insert rollback-confirmed retry arm, the directed busy-lock
  classification, and the bot-store deterministic-rollback branches. These
  lines are structurally unreachable from any e2e story, so the bcs-db-api
  error-tests suite (`--lib`) and the conformance / begin-busy / directed
  integration suites drive them through the production code on purpose. Their
  runtime coverage is intentionally aggregated — the same companion caliber as
  `cell_failover` — so the changed-line gate reports the contract lines' real
  coverage by the contract suites rather than zero.

The contract-companion coverage is reported as part of the merged gate so an
e2e-unreachable contract line that lacks a passing contract suite surfaces as
real uncovered, not as silently padded. The singlebox coverage run records the
merged changed-line percentage in `changed_line_coverage.json`; the contract
suites' own pass/fail is asserted independently by `ci/companion_coverage.py`.
The gate owner may calibrate the e2e-reachable-only percentage by extending
`--changed-skip-regex` to exclude the contract-only production files if a
separate e2e-reachable caliber is desired; until then the merged caliber is
the documented contract between this report and the changed-line gate.

## Bot identity and cleanup

The default run includes `stories`, `edge_permission` and `register`; use
`bash e2e.sh -t register` to isolate registration. All three require the five
resident Bots to be onboarded first. The CLI collaboration trial uses resident
PM/ENG even though its run is one-shot.

If the deployment already has an extra resident Bot (EXT), set
`BCS_E2E_EXT_BOT_UUID` to its `bot_<8 lowercase hex digits>` UUID before
starting `e2e.sh`. This extends both fixture mutation protection and the CLI
trial's before/after identity checks. It does not onboard another Bot or
require EXT in the default five-Bot deployment.

For temporary registration, call `bot_fixture_create` **directly in the case
shell**, not in a pipeline or command substitution. Use `BOT_FIXTURE_UUID` and
a function-local `BOT_FIXTURE_TOKEN`; never log a credential or full response.
The runner drains owned UUIDs after every case and on EXIT, including INT/TERM.
Cleanup requires DELETE and a confirming GET 404. A failed cleanup fails the
suite even if a later retry succeeds. After an untrappable interruption, use the
case and UUID in the registration log to investigate, not a Bot name prefix.

The runner never sweeps existing groups by driver. The group helpers record
only IDs returned by a successful create in this case, then delete those
IDs as the driver and verify GET 404. A driver already at its active-group
limit needs a separate test environment or an explicit operator cleanup.

## Deployment-specific E2E expectations

Singlebox defaults require a missing local secret (404, `not_found`), an
absent Agent verifier (502, `agent_identity_unavailable`), and the mock
model response marker. Set only the options matching the deployment before
launching the suite. They do not change the server or infer success from it.

- `BCS_E2E_SECRET_ORIGIN=remote` requires 403 and `loopback_only`.
- `BCS_E2E_AGENT_VERIFIER=present` requires 401 and `unauthenticated` for
  the sibling Bot token presented to the parent Agent endpoint.
- `BCS_E2E_PRIVATE_BOT_DEFAULT=1` lets the owner set the temporary inline A2A Bot
  to protected before testing discovery on deployments that default to private.
- `BCS_E2E_PEER_IPV4` binds and advertises a private host interface for
  the A2A registration story. The default is 127.0.0.1. Use only an isolated
  test network where the BCS server can reach the ephemeral port.
- `BCS_E2E_CHAT_ENGINE=live` asks the engine to echo a per-run value and
  compares the exact response content. A completed but empty run fails.

### Run the deployment regression tests

Run [test_e2e_deployment.py](../ci/tests/test_e2e_deployment.py) from the
repository root when changing deployment option validation, A2A peer binding
or Agent identity rejection checks.

```bash
python3 -m unittest discover -s apps/bcs/scripts/ci/tests -p 'test_e2e_deployment.py' -v
```

These tests exercise the harness with a temporary loopback HTTP server,
mocked Agent responses, fixture signal/retry checks and offline suite selection. They check the advertised peer
address, reject unsafe listeners, verify exact rejection codes and catch
invalid options before setup. They require Python 3, Bash and a free local
port. No running BCS or Singlebox stack is needed.

Run this command explicitly. The live suite and current CI workflows do
not run this file automatically. Use the live suite separately to verify
cross-network connectivity and real server responses.

## Gateway and Worker runtime

Both the standalone and split BCS coverage flows enable the Gateway–Worker
story in `e2e.sh`. It runs the separate instrumented `bcs-worker-e2e` binary
with a memory Store and SQLite archives. BCS validates the [required scenarios](../ci/validate_worker_e2e.py) before
aggregation and prints the validated report into the existing `bcs/e2e.log`.
The aggregate-only phase uses the resulting Worker profiles without rerunning
the story. See the [Worker companion guide](../../crates/bootstrap/bcs/tests/worker_runtime/README.md)
for the standalone command and test boundaries.

## Plugin chat routing

The [chat gateway story](a2a_chat_gateway_story.py) uses a private, temporary
SQLite database to represent an existing Plugin Bot with a Card and no
webhook binding. Public registration only accepts Gateway mode with a Card.
The story changes the fixture's connection mode, binding and Card locally.
A live Bot WebSocket and loopback HTTPS peer verify the
selected transport before and after allowlist changes. The story also checks
queued delivery, missing Cards, unmatched interfaces and invalid affiliation.
Run `python3 scripts/e2e-test/a2a_bcs_interfaces_story.py --binary target/debug/bcs-caller-e2e`
from the BCS workspace on Linux after building the caller companion.

## Deleted group recipients

The default `stories` inventory runs
[`queued_target_failure_story.py`](queued_target_failure_story.py) against the
shared instrumented BCS and Provider mock. It creates a Group/Session, deletes
one Provider Bot through HTTP, and sends Workbench messages with explicit
mentions. Public delivery queries must retain the deleted recipient as Failed
with `delivery_target_unavailable`, while the real scheduler completes healthy
recipients. The journey covers deleted Send/Inject targets, idempotent replay,
all reply targets failing, and absence of duplicate/failed Provider requests.
Queue policy is paused through its CAS API for deterministic admission checks
and restored during cleanup. No database edits or unit-test profiles supply
coverage. Run it against a local-auth BCS and the existing Provider mock:

```bash
python3 apps/bcs/scripts/e2e-test/queued_target_failure_story.py \
  --base-url "$BCS_API_BASE_URL" --mock-url "$BCS_E2E_MOCK_BASE_URL" --human 001
```

## Provider SSE failure recovery

`caller_identity_story.py` invokes `provider_sse_cases.py` after acquiring a
speaking lease and enabling its managed queue policy. The existing HTTP Provider
mock scripts each reply by its unique `provider_bot_ref`; the story enters BCS
through the public Workbench WebSocket and checks public delivery status/history.
It never posts a synthetic final callback to make an SSE case succeed.

The cases cover normal terminal replies, EOF before terminal, a truncated HTTP
body, and lag/recovery edges.
Every fault is followed by a successful turn to verify the queue lane is released.
The lag case uses producer timestamps rather than sleeping through a backlog.
Inputs remain small because the instrumented debug reader repeatedly scans its
accumulated frame buffer on each socket chunk. The existing
[SSE loop tests](../../crates/adapters/http/bcs-provider-http/src/sse_loop_tests.rs)
cover the 8 MiB terminated/unterminated frame boundary without that socket cost.
Production frame limits and timeouts are unchanged.

The coverage entrypoint exports its existing `BCS_LOG` path. When supplied, the
story also waits for one `sse.closed` summary for the actual outbound Run and
checks its close reason. An error delivery must become `failed`, while a normal
reply becomes `completed` and appears once in assistant history. The resulting
changed-line percentage is established by the CI artifacts, not by these notes.

## A2A delivery boundaries

The [Card story](a2a_story.py) exercises management and verifies that ordinary
Bot and group messages reach the Provider webhook. The [custom binding story](custom_binding_story.py)
checks that an installed Card binding receives no monolithic delivery. The
[Connector tests](../../crates/application/bcs-app-a2a-delivery/tests/dist_agent.rs)
exercise distributed clients. The [gateway story](a2a_chat_gateway_story.py)
covers a matching route, retry, recovery and cancellation with the historical
execution tables unavailable.

## TC friend-auth-sync authorization

The `edge_permission` suite loads
[`tc_friend_auth_sync.sh`](tc_friend_auth_sync.sh) for the Human-to-TC-Bot
work-order callback journey. It provisions a protected Bot owned by `85020`,
then submits a pending request as a different Human (`153998`). In Singlebox's
local auth mode, each call explicitly selects its `X-Mock-User-Id`; the signed
`X-Avernet-Principal` forwarded to work-order/sync ports carries the same Human.
A forwarded principal alone does not select the local authenticated caller.

The applicant's approval must return 403 without a friend-auth-sync call. The
owner's approval must succeed and produce exactly one grant for applicant
`153998`, preserving owner `85020` in the re-addressed principal (`iss=bcs`,
`aud=backend`). Both identities remain explicit during cleanup and listing so
this scenario does not inherit the suite's default mock user. The test uses the
existing Provider/Judge HTTP mock and does not bypass receiver authorization.

## Invitation membership and consent

The default `stories` inventory includes `invitation_story.sh` /
[`invitation_story.py`](invitation_story.py). It follows real V1 Group/Session
share links using independently authenticated Humans and a disposable owned Bot.
BCS itself issues the invitation tokens and persists all resources; the story
never edits the database, calls service internals or manufactures invitation
signatures.

The journey distinguishes Bot control and parent-Group access from direct Human
membership, proves preflight does not join, explicitly accepts before checking
member navigation metadata, preserves Human modes/message scope on retries, and
observes member removal on the next request. It also checks invalid/expired links
(including an already joined Human), deleted targets, forbidden sharing, the
minimal response shape and private/non-cacheable responses. All Group/Session/Bot
fixtures are cleaned up via HTTP, including on story failure. Failure messages
omit token-bearing URLs and response bodies.

For focused validation against a running local-auth/gateway-principal BCS:

```bash
python3 apps/bcs/scripts/e2e-test/invitation_story.py --base-url "$BCS_API_BASE_URL"
```

Running the default coverage flow executes it against the shared instrumented
server before profile aggregation. Unit-test profiles remain outside the E2E
report; a focused story's global line/method percentages are not the complete
Singlebox stack's global coverage result.
