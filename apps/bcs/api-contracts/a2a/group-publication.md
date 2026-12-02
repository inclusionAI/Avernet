# Group A2A Publication (first phase) — delivered contract record

This directory records the **delivered first-phase group A2A publication
contract** (spec: [2026-12-01](../../specs/2026-12-01-group-a2a-publication/spec.md)).
The Group A2A operation plane deliberately stays OUT of the BCN OpenAPI
artifact: it is the A2A 1.0.1 HTTP binding on
`G = /api/v1/collaboration/a2a/groups/{group_id}`, anonymous by design,
while the management surface keeps the existing OpenAPI envelope. The
organizing facts agreed in the shipped contract sources:

## Management plane (in the versioned OpenAPI contract)

- `PATCH /openapi/v1/collaboration/groups/{group_id}` accepts the
  explicit non-null boolean `supportA2A` on the existing Group patch
  (`api-contracts/v1/openapi/groups.yaml`, schema in
  `api-contracts/v1/domain-models.yaml`):
  - Omission preserves the stored switch; `null`/non-boolean is rejected.
  - A private (or DM) group cannot enable: the whole write is refused.
  - A public group enables only when its raw Group ID is ASCII
    `[A-Za-z0-9_-]` and 1..=64 bytes — otherwise management 400
    `group_a2a_id_unsupported` and nothing is published.
  - The standalone body `{"supportA2A": false}` is the withdrawal receipt
    operation: 200 carries exactly
    `{group_id, version, visibility, supportA2A:false}`; a mixed patch
    returns the ordinary detail.
  - Turning to `private` clears the switch in the same transaction and
    notifies the existing catalog sync worker after commit; going public again never auto-enables.
- The switch does not grant execution, does not require a default FSM
  definition (the standalone withdrawal path works on groups whose
  runtime has no definition), and it is never inferred from visibility.

## Public A2A plane (outside the OpenAPI artifact, per §4/§5 of the spec)

- `GET G/agent-card.json` — anonymous; content negotiation
  (`application/json` / `application/a2a+json`); no credentials declared;
  one `HTTP+JSON`/`1.0` interface at the trusted public base + `G`;
  [required caller extension U](../../assets/group-a2a/group-caller.v1.md) and
  [optional progress extension P](../../assets/group-a2a/call-metadata.v1.md) declared by their
  normative-doc URIs with `params.metadataSchema.$ref` pointing at the
  parameter Schema `$id`s.
- `POST G/message:send`, `POST G/message:stream`,
  `POST G/tasks/{id}:cancel` — caller rides request-level `metadata[U]`.
- `GET /tasks`, `GET /tasks/{id}`, `POST /tasks/{id}:subscribe` — caller
  rides the single-valued `BCS-Group-Caller-Params` header. Duplicate
  physical header lines are rejected 400 `INVALID_ARGUMENT` /
  `INVALID_CALL_PARAMETERS` before forwarding (outer Gateway and BCS).
- No executor configured in phase 1: every legal call on an effectively
  published group answers HTTP 503 `UNAVAILABLE` with
  `GROUP_EXECUTION_NOT_CONFIGURED` in `bcs.avernet.com`; a withdrawn or
  not-published group answers 404 `GROUP_NOT_PUBLISHED`; a snapshot read
  fault answers 503 `PUBLICATION_UNAVAILABLE` (distinct reason).
- Effective publication requires the configured entry, a public normal group with the
  switch set, an addressable ID, and active record / active or completed lifecycle.
  `GET G/extendedAgentCard` returns the standard unsupported-operation error.
- Catalog registration is asynchronous and best effort; after a restart there is no
  replay of lost notifications. See [catalog operations](../../docs/bcsfuse-catalog.md).

## Gateway schema snapshot state (honest drift record, 2026-12-02)

Regenerating the Gateway-owned `apps/gateway/configs/schemas/bcn.openapi.json`
from this contract is a wholesale export (the dump tool has no per-route
mode). The committed snapshot currently lags the contract on routes
unrelated to this work (`/collaboration/me`, `/collaboration/invitations/{token}`,
and 27 further changed path items), so a wholesale regeneration would
smuggle that drift. The snapshot is therefore NOT republished by the
first-phase group-publication change; the related group-patch lag
(`supportA2A` absent from the committed snapshot's
`/collaboration/groups/{group_id}` patch) is recorded here and goes
through PR-time coordination before the next snapshot regeneration.
