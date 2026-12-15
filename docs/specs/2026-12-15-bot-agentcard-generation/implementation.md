# Implementation and verification record

Status: implementation submitted as PR #5251; final-head checks and private-host
release integration remain in progress. Evidence below is point-in-time, not a
claim that the current PR is green or deployed.

## Sources and scope

- Spec research baseline: `98cc1a44684a5047c1a2879a0f02f4d2d6f30a5e`.
- Implementation baseline: fetched GitHub `origin/dev`, fast-forwarded the task
  branch to `7fe66c3a9ab774df8484f0b7052b6dbb940c3d97` before implementation.
- Branch: `codex/bot-agentcard-generation-spec`.
- Backend implementation and `switch-bot` changes remain out of scope.
- No real historical backfill or production database/Fuse writes are authorized
  or performed by this implementation activity.

## Parallel work

The parent dispatched the requested model names explicitly through the agent
API: `gpt-6-sol` for Card validation, narrow storage and normal profile updates;
`GLM-5.3` for Fuse v2 and E2E coverage. The tool accepted those model selections.
This records the dispatch configuration, not an independently exposed provider
runtime identity.

- Empty-description validation/projection patch integrated from the isolated
  validator worktree. Agent-reported focused tests and subsequent parent integration
  regressions passed; full-gate results are recorded below.
- Card-only storage patch integrated: exact source snapshot, guarded update,
  SQLite conformance and MySQL test additions. Real MySQL execution is tracked in the public PR verification below.
- Fuse defaults/config validation and projection tests integrated. Parent also removed legacy bootstrap v1 runtime choices rather than relying only
  on a client-constructor rejection.
- Normal create/profile generation and atomic storage integration are implemented.
- Parent added template parsing/building, generation core, sequential backfill
  application, V1 HTTP action and environment-selected configuration.
- Real HTTP/app/store/Fuse backfill tests and live E2E stories are implemented;
  executed results and remaining gates are recorded below.

## Evidence so far

- Parent: `cargo check -p bcs-service-api --lib` passed with Rust 1.94.0.
- Agent: management validation 12/12, projection contract 3/3, prior projection
  unit tests 7/7 and focused Fusion tests 4/4 passed before combined integration.
- Agent: Fuse config tests 5/5 and Fuse client all-target tests 17/17 passed.
- Agent: generated storage SQLite tests 6/6 and prior A2A storage tests 24/24
  passed; MySQL test added/compiled, not yet claimed executed.
- A parent combined check initially stopped on a concurrent-WIP duplicate
  `agent_card` initializer in normal onboarding; assigned implementation agent
  notified. A later successful full check is required before delivery.

## Outstanding delivery gates

- Complete final-head CI and reconcile requirement-by-requirement release evidence.
- Run affected Rust contracts, architecture gates, real database conformance
  and Singlebox/coverage gates; retain exact commands/results.
- Update private host dependency/configuration and validate host assembly.
- Commit/push public and private changes separately; keep credentials and
  corporate endpoints out of the public commit.
- Verify configured internal mirror can fetch the exact public commit before
  pushing an internal gitlink update.
- Obtain reviewer for the internal AntCode PR before creating it.
- Create PR(s), inspect final-head remote checks and repair failures; local
  tests or prior-head checks do not prove final PR completion.

## Integration findings (2026-12-16)

- Real Plugin creation has no Gateway compatibility binding. Backfill now
  follows canonical Bot Provider metadata for Plugin; Gateway still requires
  the live matching binding. Both reads and writes fence connection mode.
- The legacy profile identity guard used the old Card name, rejecting valid
  opt-in renames before the atomic write. A profile carrying a newly validated
  replacement Card now validates that document's name without reading the old
  Card; parent AgentPass identity remains immutable. Ordinary profile updates
  retain the old guard.
- Explicit opt-in admin summaries preserve empty and whitespace strings;
  omitted flags keep legacy summary merging unchanged.
- Confirmed-live generated profile writes must change revision. The SQL guard
  rejects exhausted revisions without modifying profile fields or reporting
  an unchanged-value success.
- Full architecture runner executed: 7 passed, 2 skipped, 6 failed. The failing
  categories were DEP-1~8, LINT-1, LINT-4, TEST-1, WAIVER-1 and R25. These include
  broad pre-existing architecture findings; classification and final rerun
  remain pending. No gate has been relaxed.
- Singlebox coverage was attempted. Instrumented BCS prebuild succeeded, but
  stack startup stopped on the BaaS health-check timeout before acceptance or
  coverage aggregation. This is not a passing coverage result.
- Backfill HTTP/app contracts passed 2 + 6 tests, including actual SQLite
  1000-success (1000 reads + 1000 writes) and 1000-missing (1000 reads, zero
  writes) Card-store counts. Both execute sequentially and account for 50s of
  virtual-clock throttling. Authentication DB work is outside those counts.
- The generated-store SQLite tests passed 8/8. MySQL compilation succeeded;
  no live MySQL test has run because no local instance is available.

- Standalone production BCS process story now passes **41 live HTTP assertions**
  (`/tmp/agentcard-live-story3.log` locally): optional flag, generated empty
  description and rename, explicit inline/URL precedence, Provider-token
  backfill, real allow-listed Plugin without a Gateway binding, and async v2
  publication/status labels. Plugin single-Card management intentionally remains
  Gateway-only; its backfill is checked against committed DB Card and the full
  mock-Fuse payload, with a separate assertion that the old GET stays denied.
- Python story helper tests passed 6/6 and endpoint inventory tests 8/8.
- The integrated Rust run exposed an old test expecting remote v1 fusion when
  Fuse is enabled. V2 has always selected local FusionEngine for that operation;
  the updated test asserts that v2 catalog unavailability does not break local
  fusion. No fallback or production behavior was added to satisfy the test.

- A broad 11-crate all-target run completed: **2,857 passed, 9 failed, 28
  ignored across 284 targets**. Seven failed process-start assertions reported
  SIGKILL before readiness (also intermittent on serial retry); the other two
  were the old v1 fusion expectation and an incompletely wired new regression
  fixture, both corrected for the next run. These counts are not a green
  final-head result.
- Read-only catalog publication now consumes a dedicated `A2aCatalogRepoPort`.
  SQL implements management and catalog contracts; Memory implements only the
  catalog contract, so it no longer pretends to offer unsupported management
  operations. Both use a shared snapshot conformance harness.
- The pre-commit added-line credential scan has zero findings; public changes
  contain neither private A2A endpoint, and `deployment.local.md` stays ignored.
- Architecture source comparison: all 86 reported LINT-1 source matches are
  already present in implementation HEAD `7fe66c3a9a`. Newly introduced
  conformance coverage is handled separately; the full architecture gate is
  still not claimed green.
- A static-only R25 diagnostic (harness presence/entry checks, without Cargo
  discovery) no longer reports the new catalog port, Memory catalog adapter or
  generated/backfill conformance entries. Existing unrelated R25 findings
  remain; this partial diagnostic does not replace the full architecture gate.

## Public PR verification

- Public PR: #5251, target `dev`; initial public commit
  `e624e8bc21838fac66961e338af1edf8996d4f45`. Remote CI started; green checks
  are not yet claimed. Pre-push ran the repository default lint-only mode and
  passed its credential scan; this is not a full CI result.
- Following integration repairs, all targets of the affected 11 crates compile
  successfully. The selected profile/store/backfill/Fuse/HTTP regression suites
  passed, including same-batch duplicates, write/SQL-statement abort failures
  and cancellation after a committed prefix. Environment config tests passed
  2/2, and the production-process story passed again (41 assertions).
- The host's independent fresh-repository mirror probe rejected the initial
  public SHA as `not our ref`. The host checkout can test the public commit
  locally, but its gitlink must not be pushed as an integrated release until
  mirror/ref requirements are met. Private PR reviewer remains required.

## CI and host follow-up (2026-12-16)

- On public HEAD `a73d1d448e0ab7b7d8eeba49f56c997b4e5612dd`, the remote
  instrumented unit-test step passed. The subsequent real MySQL full-chain
  step reached the new generated-Card contract and failed in its test assertion:
  native MySQL JSON `catalog_labels` arrived as `DbValue::Bytes`, not String.
  The production catalog reader already uses `db_get_column_opt`; the test now
  uses that same conversion and compares JSON values, not MySQL's formatting.
  A successful final-head MySQL rerun is still required.
- Local full Singlebox reruns exposed an inherited `LOG_FORMAT=json` override
  incompatible with BCSFuse's Python formatter; removing it only for the test
  process allowed startup to reach the next dependency. Qdrant server was not
  running at local ports 6333/6334, and no Docker daemon/profile was available.
  The local full gate therefore remains unverified. The GitHub workflow supplies
  Qdrant explicitly; no provider substitution or coverage threshold was used.
- Private host architecture checks passed after fetching its missing SDK.
  The new host configuration test passed (1/1), including PRE/PROD endpoint
  configuration and deployment-wide v2/shared-queue selection. The expanded
  host suite reported 78 passed and one failed child-process startup assertion.
  A temporary diagnostic confirmed SIGKILL with empty stdout/stderr; the cause
  is unconfirmed, and that diagnostic edit was reverted. No host full-suite
  success, mirror integration or deployment is claimed.
- The first remote Singlebox run passed 1,115 shared-story assertions (zero
  failures), with 100% endpoint coverage and 75.53% changed-line coverage. Its
  companion launch was blocked by the checked-in default-config fixture still
  containing v1 and lacking the new template field. The fixture is regenerated
  from the built caller binary, not hand-edited. Because companions did not run,
  total line/method coverage remained below the unchanged 60%/56% thresholds;
  the repaired full run must pass before this gate is accepted.
- On `9acff099d01d1758c76d2e5c938181ac74d3ee85`, remote BCS unit/coverage and
  all configured MySQL contract steps passed. Singlebox then passed its line
  (62.54%), method (56.53%), changed-line (65.55%), HTTP endpoint (100%) and CLI
  (100%) thresholds, but the OAuth companion's recommendation stub still spoke
  v1 and caused an unexpected name fallback. The stub now implements v2 search
  and Card acknowledgements, rejects legacy requests, and preserves real
  semantic search, authorization, ordering, friendship and failure-fallback
  assertions. Its helpers pass 3 tests / 6 subtests. The full local OAuth story
  passes 16 scenario groups, 1,885 HTTP checks and 85 startup-rejection checks.
  These results do not substitute for a successful final-head Singlebox rerun.
