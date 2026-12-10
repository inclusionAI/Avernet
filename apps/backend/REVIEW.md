# Backend review instructions

These checks add to or tighten the root rules. Apply only the sections
implicated by the diff. Use the target branch's accepted Context Boundary
and contracts to find the real callers, persistence, and downstream
consumers. The examples below are evidence to look for, not a mandatory test
matrix for every PR.

## Identity, access, and runtime selection

- Trace the authenticated actor, Bot owner, and target Bot separately from the
  HTTP/WS adapter through access evaluation and `runtime_binding`. An owner or
  target supplied by the caller is not the authenticated actor, and resolving
  a binding is not authorization. Check that an explicit draft/verify/online
  stage or caller-instance target cannot silently select a different runtime.
  For changed selectors, compare an allowed request with a wrong-actor or
  wrong-stage request against the actual access and lookup predicates.
- For Space membership, role, or deletion changes, check the common Space
  policy and the affected Bot, Skill, or workspace consumers, not just the
  membership endpoint. For deletion, check the final dependency checks at the
  write boundary: a Space must not disappear while it still owns a live Bot or
  Skill binding. Verify what happens if a dependent is added concurrently.

## Chat reads, session files, and workspace state

- Review product `bot_chat` and Public Bot Logs as separate query contracts.
  When filters or shared helpers change, check permissions, exact vs. fuzzy
  matching, default time windows, and session normalization against an actual
  affected reader. Follow list, detail, and count paths where they share the
  change. A result that is valid in one surface is not evidence it belongs in
  the other.
- For Session Resources, trace upload admission, BaaS transfer, Engine
  materialization, and the point at which a file becomes ready. Check that a
  retried or late callback keeps the original owner, Bot, and session scope
  and cannot mark another target ready. Ready-file list/read/delete uses the
  resolved runtime manifest; do not make it depend on an upload record, since
  Chat tools can register files directly. For workspace layout changes, follow
  existing paths through the affected Engine, device, and resource consumers.

## Skill versions and Bot capability activation

- Distinguish the mutable Draft, published Skill Version, and Bot capability
  desired state. When publication, version resolution, or materialization
  changes, check that runtime consumers still resolve the authorized published
  version, not a Draft, a different Space's grant, or an unintended newer
  version. Repeated materialization of the same publication should preserve
  its identity under the owning contract.
- For activation and propagation changes, follow the desired-state write,
  durable work, and Engine projection. Check that a retry does not apply a
  stale selection and that an accepted or persisted desired-state update is
  not presented as observed runtime activation. Trace any changed metadata
  parser behavior to the relevant import, validation, and listing consumers.

## Bot publication, downstream sync, and durable work

- Distinguish a Backend metadata write or queue admission from a completed
  publication or a ready runtime. For service Bot publication, check that
  polling and retries keep the intended Bot, publication version, and binding,
  including the affected failure path. For Backend-to-BCS owner/manager sync,
  preserve Backend as the authority: best-effort admission is not delivery,
  replicas can send out of order, and in-memory work can be lost on restart.
- When changing `task_queue` or a durable handler, inspect both the claim and
  completion paths: app/queue scope where required, database-clock lease
  comparisons, and holder-guarded writes. Check that an expired worker cannot
  overwrite a new holder's result, and that active-only deduplication does not
  suppress a legitimate enqueue after terminal completion.

## Task execution and Context Collaboration

- First identify the affected path: the goal-driven TaskGraph or Context
  Collaboration. For Context Collaboration, distinguish legacy Event-backed
  sessions from the durable Product runtime. Trace the command or worker
  report to the component that owns the Task or rollout transition, then to
  the persisted result and read projection. Check that a duplicate or late
  report cannot advance a different execution, bypass acceptance or manual
  review, or make a projection the authority for a write.
- For harness and telemetry changes, distinguish Engine activity, delivery
  evidence, and business progress. A missing runtime observation alone must
  not trigger recovery or failure; event sequence numbers are comparable only
  within the same run. For Product runtime interventions, check that the
  harness revalidates the current rollout and Stage before acting and uses
  the existing transition authority rather than forcing a lifecycle change.

## Bot configuration, Genome, and apply state

- For Manifest or Genome changes, trace the affected compiler's typed desired
  state into the apply plan and materializer. Verify omitted versus explicitly
  empty values for the construct being changed: leaving a construct unmanaged
  is not the same as clearing it. Check that cleanup preserves protected
  workspace entries and does not remove assets owned by another construct.
- For apply or promotion changes, distinguish compiled intent, the persisted
  apply report, and the Bot state read to detect drift. A successful report is
  not proof that the Bot still matches the active revision. Trace terminal
  outcomes to the promotion settler and check that a stale outcome cannot move
  the active ref. When terminal notification is retried, verify that it does
  not reapply an already-terminal run.

## Service APIs and profile wiring

- For a Service API or outbound Protocol change, follow the affected adapter,
  domain implementation, and DI binding under the affected `DEPLOY_PROFILE`.
  The architecture gate checks Protocol-to-suite mapping; review whether the
  suite actually exercises the changed behavior and whether the real adapter
  resolves the right implementation. A mock-only service test does not prove
  the profile binds the right provider.
  For bootstrap changes, check configuration is available before consumers
  load it and that unsupported or incomplete profiles fail as intended.
