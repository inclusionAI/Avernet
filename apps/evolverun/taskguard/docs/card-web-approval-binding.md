# Card-web approval round binding

The controller persists `waitConfig.approvalCardId` in the node state whenever
`waitKind` is `card-web`. A positive safe integer is required; other wait kinds
clear the prior binding. Pending card reuse keeps its ID; terminal card history
is retained, not deleted to avoid replay.

A host delivering a card decision must pass the actual stored card ID as the
fifth `handleBcsCallback` argument: `{ approvalCardId }`. This is trusted delivery
metadata, separate from the workflow result/output contract. A result's own ID
cannot authorize consumption. The persisted binding is checked before side
effects, and the revision CAS claims this exact wait before hooks/events.
A concurrent replacement wait defeats that CAS. Interrupted claims require
reconciliation rather than blind hook replay. Sibling reconciliation never treats
a previous card-web result as consent for a currently waiting card.

Historical A cannot consume new pending B, including after restart with empty
process-local caches or a delayed callback. Missing legacy bindings fail closed
with `APPROVAL_CARD_BINDING_REQUIRED`; mismatches fail with
`APPROVAL_CARD_BINDING_MISMATCH`. There is no automatic backfill or latest-card
inference. Reconcile legacy waits with their original owner and actual card.
Filtering history at a server is an optimization, not the safety boundary.

The community executor/poller remain existing internal-only stubs. This change
adds the equivalent public controller contract for host implementations; it does
not claim that the community distribution now sends or polls enterprise cards.
`tests/approval-card-generation.test.ts` runs real SQLite, full migrations and
the writer/controller with a host executor, covering replay, late callbacks,
CAS races, persistence, legacy fail-closed and ordinary BCS compatibility.
No deployment or live notification is part of these local tests.
