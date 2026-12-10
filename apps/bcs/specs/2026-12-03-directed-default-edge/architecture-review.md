# PR #4987 architecture review — 2026-12-10

## Scope and baseline

Reviewed the PR delta, not just its last logging commit: REST/contracts,
application/Core/repo boundaries, SQL transactions, composition, log routing,
changed tests, endpoint coverage and story extraction. Original head was
`c630e0cdc6249dbb0ba6c69ba9a2cec94c6d5d30`; rebased onto fetched `dev`
`394411b15b1c42de9f0797afd705a0a53676984e`, then refreshed to
`b5c668627b7d0c93df303c1dce140d4665840e3d` (only the agent-doc gate changed
between these bases). Main-checkout WIP is out of scope.

## Findings and corrections

1. **Contract package owned log runtime.** `types::edge_log` implemented a
   Tokio task-local scope in `bcs-service-api`. Move implementation and isolation
   tests into the independent, Tokio-only `bcs-edge-log-context` auxiliary crate.
   No compatibility re-export from Service API; only actual consumers opt in.
2. **Logging widened business commands.** Directed application requests and
   Core/repo commands required `request_id` / `trace_id` solely for logging.
   Remove these fields. HTTP snapshots diagnostics in a future scope; verified
   Provider identity is attached only after application authentication. The
   explicit command `provider_id` remains required authorization input.
3. **Application orchestration lived in services/Core.** Move
   `DirectedEdgeManagement` into `application/v1/bcs-app-directed-edge`. The
   existing Core retains validation and repo delegation; no application or
   logging-context import. Bootstrap constructs/injects both implementations.
4. **Missing central conformance registration.** The three new directed traits
   had focused tests but no reusable Rule-25 harness entries. Add meaningful
   application/Core/repo harnesses and concrete conformance tests, including
   repository-delegation assertions; do not waive or baseline the new contracts.
5. **Rebase integration risk.** New `dev` retired a V1 friendship route family,
   legacy mirrors and old revoke methods, and moved approval edges to atomic
   request-store transactions. Do not resurrect these on conflict resolution.
   Attach diagnostics to successful current transaction/winner results and adapt
   the real HTTP→Connect→SQLite regression tests. No new SQL/identity lookup,
   authorization predicate, transaction ordering or business retry is introduced.

## Reviewed and retained

- Provider-admin credentials stay at the application boundary, with verified
  Provider IDs used explicitly in repo guards; log context cannot authorize.
- Adapters use application contracts, not concrete implementations or DB ports.
  Environment and implementation selection stay in bootstrap, and the memory-only
  assembly still fails closed for the unsupported directed SQL service.
- Directed snapshot/write separation, default-profile atomic creation, bounded
  guards/retries and unknown-commit handling remain unchanged. Logs do not turn
  a failed/uncertain commit into success or trigger a retry.
- Log configuration is in bootstrap. Dedicated output routing follows the
  confirmed existing convention; no telemetry implementation is added to Core,
  no token or raw SQL is added to diagnostics, and no remote collector changes.
- E2E story extraction and endpoint inventory retain existing cases. The new
  story cleans only its own resources and reports cleanup errors. No gate or
  coverage threshold is weakened.

## Propagation and compatibility

The new in-PR Rust request/command shapes change; all workspace literals/tests
move together. No existing HTTP request/response, Plugin API, migration or deployment
configuration changes. Removal of newly introduced, unmerged log-only fields
does not need a breaking release. The new directed business contracts remain
in Service API and correctly bump its minor version from 10.0.0 to 10.1.0; the
original PR had omitted this version/propagation step. Existing `dev` contracts and retired APIs are preserved.

The dependency gate checks the independent leaf, absence of log runtime/fields
in business contracts, and application/Core separation, with negative-control
tests. Runtime validation and limits are recorded in [plan.md](plan.md).
