# Distributed domain model

Crate version: `0.5.0`. This crate depends only on serde and serde_json.

Task snapshot and terminal record schema 2 retain `StatusDetail`. Output
stream encoding 2 adds observations and document updates. The remote task
reference freezes interactive capability across claims. `rejected_input`
records the last explicitly refused attempt separately from confirmations.
Deploy together in a fresh namespace after draining all pending tasks.

## Ownership and navigation

| Module | Owns |
| --- | --- |
| [ids](src/ids.rs) | Scoped business identities, logical output/effect IDs, opaque replay positions, immutable payload references |
| [session](src/session.rs) | Frozen session specification, participant bindings, declared downstream capabilities and limits |
| [input](src/input.rs) | Logical input envelope, Agent events, admission receipt |
| [hop](src/hop.rs) | Frozen enqueue time, optional trace ID and signed clock difference split into queue time and negative skew |
| [task](src/task.rs) | Task state, waiting batch, persisted snapshot, reconstructed view, output events and final archive |
| [output](src/output.rs) | Stable display identity/operations, versioned resolved snapshots, frozen output safety profile and publication progress |
| [dispatch](src/dispatch.rs) | Immutable dispatch specification, separately owned control and execution state |
| [runner](src/runner.rs) | Serializable reducer state and deadlines shared with checkpoint persistence |

Checkpoint, commit receipts, dispatch recheck versions, `ShardOwner` identity
and session-scoped `SessionOwnership` identities live
beside their [repository contracts](../../service-api/bcs-service-api/src/port/repo/distributed/README.md).
Workflow structure reuses `bcs_domain::collaboration::StateMachineDefinition`
at the Service API boundary; this crate stores its immutable reference and digest.

## Identity and serialization rules

- `InputId` identifies a logical submission. A `HumanReply` has its own
  submission key and a separate `waiting_input_id` naming the admitted wait.
  The status message carries the original interaction IDs. Never derive them
  from either key. The same scoped identity with
  changed business content is a conflict. Backend offsets are not input IDs.
- `InputEnvelope`, `DispatchSpec` and `OutputEvent` carry `HopMetadata`.
  Producers freeze UTC epoch milliseconds and the optional trace ID when
  forming each logical message. A trace ID uses 1–128 ASCII letters, digits
  or `._:-`. Invalid IDs are discarded. The [repository contracts](../../service-api/bcs-service-api/src/port/repo/distributed/README.md#hop-timing)
  define replay and measurement boundaries.
- `EventId = (CommitSeq, nonzero index)` is a logical ordered output identity.
  It is allocated before checkpoint commit and retained on replay. It is not
  wall-clock time or a physical queue position.
- `EffectId` includes session, source commit and nonzero action index. Effects
  retain their original source commit after ownership changes.
- `InboxPos` and `TaskCursor` contain backend/generation/scope and opaque tokens.
  They deliberately do not implement ordering. Only the provider interprets
  positions. Old tokens are not portable across a backend migration without an
  explicit translation or restore boundary.
- `TaskSnapshot.snapshot_event_id` is exact persisted coverage;
  `TaskView.covered_through` is the cut after reconstruction. These are distinct
  from the newest event known to exist.
- Artifact identity is `(CorrelationKey, ArtifactId, OutputClass)`. Show and Artifact
  events share explicit Upsert/AppendText and UpsertParts/AppendParts operations.
  DisplayUnit.content_format distinguishes ordinary JSON from ordered part
  objects. AppendParts may promote existing plain text to a text part, but never
  interprets other application JSON as parts. No implicit JSON merge exists.
  Complete DisplaySnapshot format 1 retains first-appearance order. Thinking
  never enters that persisted snapshot. The pure implementation and accounting
  rules live in [bcs-dist-projection](../../services/bcs-dist-projection/README.md).
- `TaskSnapshot.output_limits` freezes the output profile at initial creation;
  checkpoint TaskProgress retains exactly that profile and authoritative usage.
  Published usage is diagnostic for that snapshot cut. Output content has no
  per-unit, cumulative or full-snapshot byte quota.
  No field defaults to the host's current configuration when a record is read.
- Each Deadline has a stable occurrence ID, including the snapshot-flush timer.
  Retries and takeover preserve it instead of manufacturing another timeout.
- Pending dispatch input sequence and holder event sequence are separate
  namespaces. Removing a pending input must not remove its deduplication proof.
- `RequestAccepted`, `ConfirmedCanceled` and `OutcomeUnknown` remain distinct.
  Unknown is not a successful or failed terminal result.
- The `s<digits>.` shard prefix of a Sid — and of the Tid/Did string forms that
  embed it — is parsed only by `shard_of`/`Sid::shard`/`Sid::parts` and
  rendered only by `ShardId::prefix` in [ids](src/ids.rs). They check the
  prefix shape and the u32 range only; tighter digit-count caps and charset
  policy on the rest stay with each admitting boundary.

Serializable top-level records carry schema/format versions; nested enums use
explicit stable tags. Readers must reject unsupported versions and unknown
variants rather than guess. Serde decoding alone does not validate scope, digest,
monotonicity, size limits or a supported version. Those checks belong to the
owning service/provider. Credentials are references, never secret values.

## Compatibility and checks

No existing records are migrated and no old wire API is replaced. This initial
format is not yet frozen for deployment. Subsequent persisted changes require an
explicit version/reader/migration decision before a provider writes them.

[Inbox envelopes](src/input.rs) have a separate version 2. They carry the
original waiting `InputId` on replies and one of five control kinds on agent
callbacks. `Stream` and `ArtifactDelta` use ordered append. `Waiting`, `Terminal`
and `ContextBound` use reliable admission. The typed status stays available
when the body moves to an immutable Blob. Task and TaskFeed remain at version 2.
See [Inbox recovery](../../services/bcs-dist-store/src/inbox/README.md).

SessionSpec and DispatchSpec use schema version 1. Each session freezes its
target, authorized agents, mode configuration, limits and context policy.
`DownstreamAssigned` exposes the routing SID to the caller. The dispatch omits
the first downstream context for each agent. `CallerProvided` freezes the
external context and sends it on each dispatch. The [identity validator](src/session.rs)
requires a nonblank string without control characters and at most 256 bytes as
a JSON string, including quotes and escapes.

The checkpoint retains per-agent bindings and pending cancellation. A reliable
`ContextBound` input carries a remote identity privately to the Worker. These
required fields change the unpublished layout while keeping the `bcn:v1` prefix.
Rebuild producers and consumers together and select a fresh namespace.

`tests/persistence_shape.rs` checks representative persisted identities/tags.
The `InboxPos` compile-fail example prevents accidental business ordering of
backend positions. These checks do not prove provider durability or concurrency.

See [change spec](../../../specs/2026-11-15-distributed-contracts/spec.md) and
[ordered tasks](../../../specs/2026-11-15-distributed-contracts/tasks.md).
