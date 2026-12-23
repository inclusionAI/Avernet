# bcs-group Context

## Provides

- `read_detail_snapshot` forwards the repository's bounded uncached Group/labels
  version-fenced read. Legacy details and label/status/visibility responses use
  that complete persisted version while retaining operation/session-only output
  fields. See [detail consistency](../../../docs/catalog-labels.md#detail-response-consistency)
  for the three-read normal path, nine-read retry bound and isolation limits.

- `mutate_with_snapshot` returns a Group PATCH's version-fenced metadata and
  labels together. SQL captures at most one indexed Card row inside the existing
  transaction (a current locking read on MySQL); Memory captures under its Group
  write guard. Legacy `mutate` keeps its result and SQL read cost unchanged.
  No-op PATCH does not write/increment the version: its strict Card snapshot
  must still match the metadata version, or the operation returns Conflict.
  Neither path constructs a successful response using a post-commit label read.

- Optional post-commit catalog change notifications for Group creation, provisioning, metadata, visibility and deletion.

- `GroupCoreService::read_card_snapshot` delegates the strict, environment-scoped
  Group/template snapshot contract to `GroupRepoPort`; it never substitutes the
  ordinary display cache. The store owns template display projection from the
  current label/context and preserves its other fields. Catalog publication
  consumes this snapshot after successful writes; storage failures remain errors.
  See [Group Card publication](../../../docs/bcsfuse-catalog.md#group-template-ownership).

- Group session service implementation for BCS.
- Group lifecycle, membership, and session coordination rules.
- Application-facing orchestration for group creation, updates, and state changes.
- For `chat`, `manager_worker`, and `state_machine` creation, an
  authenticated Human creating a private normal Group as itself can include
  a non-hidden `protected` or `private` friend Bot (including the lead Bot).
  The same edge store as the friend list checks the requested Bot IDs
  against current default-profile grants, not legacy mirrors. The exception
  requires the Human caller to be the originator and rejects registered Bots
  with Human-shaped IDs. It adds at most one originator registry lookup and
  one bounded friend-grant read per 100 distinct unchecked Bots. It does not
  change DM, Bot-originated creation, membership mutations, public-Group
  visibility, or Provider collaboration scope.
- Adding a member to an existing non-public Group checks reachability from the
  driver: a non-hidden private Bot can join through an active friendship. This
  applies to both V1 and non-V1; the stricter V1 creation/DM visibility rule
  does not apply to member additions. Public admission separately requires
  Owner consent via [`bot_policy`](../../service-api/bcs-service-api/CONTEXT.md):
  check all fixed Bots on publication and only the newly added Bot thereafter.
  Legacy participants may default to Bot even for a personal account. The
  registry distinguishes Humans from missing policies; a Human-shaped ID alone
  never grants admission. SQL verifies the live identity in the same locked
  batch as the original policy bytes. Memory resolves missing facts against
  the shared registration store under the policy write gate.
- `GroupCreateCommand.create_initial_session` controls the initial Session and
  its bootstrap delivery for non-provisional normal Groups, including StateMachine. False
  preserves Group authorization, validation, quota and persistence, with no
  Session call or initialization message. The choice is not persisted.
- `GroupCreateCommand.human_mention_notify_mode` is a required concrete enum
  supplied by callers (HTTP omission resolves to `all`). Normal creation assigns
  it before the first Group upsert, including sessionless and provisional
  creation, without an additional persistence operation. DM creation and reuse
  use the separate, unchanged `DmCreateCommand`.

## Consumes

- `bcs-service-api` contract traits and DTOs.
- `plugin-api/*` contracts when persistence or cache support is needed.
- Pure utility crates for IDs, logging, and serialization.

## Allowed dependencies

- `service-api/*`
- `plugin-api/*`
- Utility crates such as `uuid`, `serde`, and `tracing`

## Forbidden dependencies

- `bootstrap/bcs`
- `adapters/*`
- Concrete `plugins/*`
- `external-clients/*` crates not listed in `Allowed dependencies` above

## Configuration

- Bootstrap injects stores, collaborators, and policy knobs explicitly.
- This crate must not choose concrete plugins or inspect env directly.

## Runtime ownership

The crate owns group session business rules and lifecycle decisions. It does not own HTTP/WS handling or implementation selection.

## Tests

- `python3 apps/bcs/scripts/e2e-test/group_card_story.py --binary apps/bcs/target/debug/bcs`
  launches an isolated real HTTP server. ManagerWorker and StateMachine PATCH
  responses are checked against read-only SQLite metadata/Card rows for label
  replacement, omission, no-op version/timestamp preservation, clear, restore,
  per-key deletion, and rejection without partial mutation. It preserves the
  caller's LLVM profile path and also runs in the Singlebox story inventory.

- `cargo test --package bcs-group --manifest-path src/bcs/Cargo.toml`
- `cargo check --package bcs-group --all-targets --manifest-path src/bcs/Cargo.toml`

## Provider collaboration scope

Group creation, membership, Human invitations and workbench access enforce the live Provider collaboration boundary across current participants. Group mutation validation precedes optimistic version fencing. No owner fence is persisted after the last restricted participant leaves.

GroupCore.upsert also validates the owner boundary, so direct group creation cannot bypass it. Legacy visibility and member writes share the same policy checks. SQL public writes acquire ordered Provider shared locks and verify current policy within the transaction, preserving Group version fencing; no lock spans delivery.

GroupCore.upsert also validates the owner boundary, so proposal creation cannot bypass it. Legacy visibility and member writes share the same policy checks. SQL public writes acquire ordered Provider shared locks and verify current policy within the transaction, preserving Group version fencing; no lock spans delivery.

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

## Configured catalog labels

The [BCS label contract](../../../docs/catalog-labels.md) owns dictionary,
omission, atomic persistence, refresh fencing and complete-publication semantics.
Service API 7.0.0 adds typed metadata and explicit preserve/replace commands;
external Rust consumers rebuild together. Labels are not raw Card or authorization
state. Bootstrap loads the independent policy file once; no environment overlay
or request can extend it. See the change validation record for actual test and
release evidence; local code is not a published or deployed revision.


## Atomic creation and post-commit Card notifications

Legacy normal-Group admission uses `create_with_catalog_labels`: an existing
explicit identity conflicts atomically, never becoming an unauthorized upsert.
Memory checks under its Group write lock; SQL relies on the existing unique key
inside the Group/template/label transaction. Authorized updates remain PATCH;
DM reuse and trusted internal upserts are unchanged. The new Core/repo method
fails closed when an implementation has not supplied atomic create support.
Versioned SQL mutations return the fenced candidate after successful commit,
without a fallible response read that could suppress Core catalog notification.
The cache remains invalidated. Creation adds no query. Versioned mutation moves
the two normal Group/participant reads before commit; the warm Core query count
is unchanged (direct cold repo calls save two reads). SQL response timestamps and
participant projection are preserved; write failures still abort without notifying.
