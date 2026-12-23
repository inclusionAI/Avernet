# Relational business storage — implementation boundary

## Scope: retained runtime and optional DSL engine

The five-table/no-persisted-attempt description below is the retained legacy
runtime contract. Explicit `collaboration_dsl_v1` instances instead use the
[DSL UoW and additive schema](../collaboration_runtime/README.md#persistence-and-rollout-reads),
including the existing Task table, new dispatch/template tables and isolated
`collaboration_dsl.*` journal. New nullable columns leave legacy rows unchanged;
legacy readers/scanners reject or exclude DSL engines. No running instance or
Profile is converted automatically.


Owner: Backend context_collab L6. The ProductProfileService creation/read seam is
now wired through [ProductBusinessRepositoryAdapter](product_business_repository_adapter.py)
to these five business tables. Profile/Collet creation, authorized reads, synchronous
Bot dispatch and the first progress→next-stage transition use `ac_context_collab_*`.

The schema still deliberately has no separate runtime control tables or columns.
`StageRecord.attempt`, lease and dispatch-state fields remain in-memory L5 protocol
values only: the business execution key is deterministically derived from the immutable
stage ID and remains correlation metadata, not the provider message ID. OpenAPI
callers omit an explicit `message_id`;
[L1 delivery](../../l1_interoperate_deliver/README.md#send-retries-and-message-identity)
reserves a fresh UUID per send call and reuses it for up to three send retries.
Independent calls use new keys; exhausted unknown sends are not automatically
resent. A new session is the default; authorized OPTIMIZE continuations explicitly target
the validated predecessor session.
The provider route and OpenAPI `sender_options.from` use the actual Bot owner,
not the Collet creator. New dispatched Events retain the complete provider route
(Bot/owner/lifecycle/session/run), independently of business ownership. Repository saves update only
the business columns, their aggregate statuses and append product audit/receipt events.


## Exceptional Profile config maintenance

[SqlProductProfileConfigRepository](product_profile_config_repository.py) is a
separate, narrow write capability, not a scope-override flag on the ordinary
business repository. It rechecks G1 human super-admin authority, validates the
complete config, locks by primary key without env/tenant predicates and replaces
only `config`. Per-statement ORM tenant-guard opt-outs cannot affect subsequent
ordinary reads/writes. Explicit `gmt_modified = gmt_modified` suppresses both
SQLAlchemy and deployed MySQL automatic timestamp changes; all Profile metadata
is preserved. Missing rows are not inserted; errors roll back. There are no DDL,
Event or runtime state writes. The injected DatabasePlugin still determines which
physical database can be reached. See the [maintenance contract](../product_profile_service/README.md#exceptional-config-administration)
for authorization, active-Profile hazards and the internal HTTP surface.

## Planning conversation storage

[`replanning_conversations.py`](replanning_conversations.py) implements the L5
`ReplanningConversationRepository` over the existing Event table. Append-only
`product_runtime.replanning.reserved` and `.bound` facts carry the first message
UUID/request digest and actual Bot/owner/lifecycle/session, scoped to the root
Collet rather than a rollout or Stage. The reservation serializes on the root
row; no SQL transaction spans provider IO. Binding is idempotent and immutable.
An unresolved first send can only retry the original request with its reserved
provider UUID; it cannot silently open another session for different feedback.
Once bound, new feedback uses new provider messages in that same session.

These technical facts do not change Collet/rollout status or CAS revision, and do
not count as an accepted interaction receipt. Provider/persistence failures remain
errors; they do not fabricate an accepted no-op. Existing feedback receipts and
successor UoWs are unchanged. No DDL or historical session migration is needed.
See [planner lifecycle and recovery](../../l5_methods/REPLANNING.md#one-planning-conversation-per-collet)
and [SQL/DI regression evidence](../../../../../../../../tests/community/repository/task/context_collab/product_relational/test_planner_conversations.py).

## Implemented responsibilities

- [Models](product_relational_models.py) define the integer-ID Profile, rollout
  and stage tables and attach the shared Collet/Event indexes. Relationships
  use ID columns and ordinary/unique indexes, with **no physical foreign keys**
  anywhere in this five-table schema, including the Collet/Event ALTERs. Every
  ordinary index introduced by this schema uses the required `idx_` prefix;
  `ac_context_collab_stage_rollout` has **no secondary unique key**. L4 defines
  the four Collet/two Event columns but never imports L6 models. A schema
  installer must load this L6 module before creating the business table group.
- [SQL](../../sql/2026_11_27_product_relational_storage.sql) materializes the
  MySQL/InnoDB additive migration. It requires the existing L4 migrations;
  it is not run automatically. Every column introduced or created by that DDL has
  a meaningful MySQL `COMMENT`. SQLite tests explicitly create `BUSINESS_TABLES`
  only, with SQLite foreign-key checking enabled and no declared foreign keys.
  This is not evidence that a target deployment has applied the migration or
  retired historical `ac_product_*` tables. Current product service DI binds this
  business repository adapter, not the legacy `SqlProductRuntimeRepository`.
- The shared L4 Collet model matches the deployed physical schema exactly. Its
  one non-null JSON `context_spec` column is the versioned envelope for scope,
  audit metadata, resource bindings, creation facts and the root-Task pointer;
  no separate physical columns exist for those values. Product creation writes
  an empty version-2 envelope and never relies on `ac_product_*` storage.
- [SqlProductBusinessRepository](product_relational_repository.py) provides
  independent Profile creation/read, atomic Collet + initial rollout + static
  stages + creation audit, and authorized consistent business-history reads.
- [SqlProductBusinessRepository](product_relational_repository.py) also
  implements the five-table runtime write path: CAS through the existing Collet
  `context_version`, stage assignee/input/status/session/acceptance updates, an
  aggregate rollout/Collet status, deterministic dispatched/late-delivery audit
  events and replayable operation-result receipt events. It appends product runtime
  intents, confirms cancellation and creates bounded human-successor rollouts in
  the same transaction as the business state change. Verified progress additionally
  appends a private `product_runtime.stage.progress` Event with the complete
  event, request ID, server-resolved attempt and server-loaded CAS base revision
  (`product-runtime-progress@1`),
  real rollout/stage references, the verified actor (the human owner for HTTP
  reports) and committed revision.
  This fact, stage/aggregate updates, receipt and intents share one transaction;
  replay does not duplicate the fact, and storage failure rolls back all of them.
  Receipt identity retains the event and persisted attempt, never a caller
  attempt claim, and excludes the server revision; removing the HTTP/library
  attempt field does not invalidate existing revision-free receipts. The audit's
  `revision` remains the CAS base and `context_version_after` the committed version.
  No DDL/data migration is needed; historical revision-bearing receipt digests are not
  rewritten or reinterpreted.
- [ProductBusinessRepositoryAdapter](product_business_repository_adapter.py) is
  the new `ProductProfileRepository`/`RolloutRepository` binding. Profile and
  Collet creation use the business repository; `get_collet`/`locate` reconstruct
  only facts represented by the five tables plus the deterministic business
  execution key. `get_current_collet` is the focused query used by
  `query_collet_rollout(..., all_rollout=False)`: in one transaction it selects
  the persisted current rollout and only its stages, checks G1 read access, then returns the revision,
  stop fact and `CurrentColletView`. It does not reconstruct `RuntimeSnapshot`
  records or ordinary dispatch routes; those integrity paths remain behind
  `get_collet`. Only carry audits for current unbound rows are decoded to keep
  inherited identity projections consistent with the complete read. Dispatch audits store the actual provider
  `run_id` and complete
  `route` alongside the session in `product-runtime-stage-audit@2`. Missing or
  malformed new-format routes fail closed, rather than falling back to the Collet
  owner. The [route reader](runtime_provider_routes.py)
  restores and validates all fields for observation/cancellation, messages and
  OPTIMIZE continuation, without parsing engine session formats or substituting
  the Collet creator for another user's Bot owner. Existing bound routes cannot
  change owner/session/run on save. Historical audits without `route` retain
  their original same-owner interpretation; dispatches without a provider ID
  retain the original stage-derived run identity. A successor rollout that carries
  an `ACCEPTANCE_SUCCEED` DO_NOTHING stage copies the predecessor row's status,
  evidence and input. For a predecessor with a validated provider route, the new
  row leaves assignee/session columns empty and appends a private
  `product_runtime.stage.carried` audit retaining that complete original identity.
  This is not a dispatch: the Bot receives no send, old readers see accepted
  evidence without an unknown/bound run, and current readers project the inherited
  assignee/session from the audit. Ordinary saves keep those stored columns empty
  and never synthesize dispatch Events. Repeated carries and later OPTIMIZE
  continuations resolve the same original route. The successor-created Event
  records carried names under `carried_stages`. Earlier bound-format carry audits
  remain readable but are not silently rewritten; existing experimental rows in
  that format need explicit normalization before pre-carry rollback.
  Requirement-clarification results reuse `RolloutExecutionPort` to resume the
  frozen original Session. The returned same-Session/new-run route is committed
  with the clarification close and Stage `REVIEWING → RUNNING` transition as a
  `product_runtime.stage.resumed` audit. Route reads accept this explicit audit
  only after an initial dispatch, keep provider/Bot/owner/lifecycle/session pinned,
  and use its newest run for later observation and cancellation. Ordinary dispatch
  attachment and OPTIMIZE continuation behavior are unchanged.
  Invalid/conflicting stored identities fail closed and reads do not rewrite audits.
  No DDL migration is needed; new writers require compatible readers, including
  during rollback. It marks itself as the synchronous-dispatch column: successful
  Collet admission dispatches the first ready stage, and a verified successful
  progress report dispatches the next ready stage. Intent claim/finish is implemented
  by the Event ledger. `reconciles_unknown_delivery` is false: a fresh random provider
  ID cannot make an unknown-delivery resend idempotent.

- [ProductProfileRecord](../profile_record.py) carries stored description,
  lifecycle and audit metadata separately from the four-field execution
  definition. Legacy snapshot reads do not invent this metadata.
  `encode_profile_response` is a future delivery encoder, not yet HTTP-wired.
- New Profiles are explicitly written as `ONLINE`; reads reject unknown lifecycle
  values. This creation-path default does not alter the schema-level `DRAFT`
  fallback or existing records, so no SQL/data migration is required.
  `creator` and `modifer` are trusted `principal_type:principal_id` audit strings;
  `creator` is projected as the Profile owner for the service's update
  authorization. `update_profile` locks the Profile row, validates the transition
  and preserves `creator` while writing `modifer`. DRAFT Profiles may edit
  name/description/stages and transition to ONLINE; ONLINE Profiles may only
  transition to OFFLINE. `DRAFT -> OFFLINE` and `OFFLINE -> ONLINE` are rejected,
  and ONLINE/OFFLINE content edits fail closed. Existing drafts still require an
  explicit `DRAFT -> ONLINE` transition; there is no versioned Profile history.
  Only `ONLINE` admits new business Collets, checked under the same Profile-row
  lock order.
- Configuration is closed, bounded [YAML](../product_profile_service/profile_config_yaml.py)
  using `product-profile/config@2`. New writes normalize accepted stages into a
  readable structured YAML list, including an optional nonempty bounded
  `stage_instruction` when configured; existing `config@1` rows, where `stages` is a
  string, remain readable. Profile `config`
  uses `TEXT`; its complete serialized YAML is limited to 65535 UTF-8 bytes on
  writes and reads, with no truncation. The unique scope/name key is
  `uk_cc_profile_scope_name` over `(avernet_tenant, env, name)`. Creation treats
  that scope/name as an application identity: it locks the indexed lookup, and a
  duplicate returns the existing Profile unchanged instead of inserting another
  row or overwriting config. Profile updates also reject renaming one Profile to
  another Profile's existing scope/name. Pure structural
  compilation is separate from external capability validation. Storage creation
  is **not** runtime capability admission; the eventual service must still
  validate installed execution/evidence/strategy/isolation capabilities.
- Business reads use explicit transactions: SQLite `BEGIN`, MySQL
  `REPEATABLE READ`. SQLite writes use `BEGIN IMMEDIATE`, respecting a
  transaction already opened by the DatabasePlugin instead of issuing a nested
  BEGIN. MySQL creation locks Profile before inserting root/children. Other SQL
  dialects fail closed rather than claiming untested locking behavior.
- Stage order is reconstructed from exact YAML names, not row IDs. Missing,
  duplicate, wrong-scope or unknown children fail. Reads do not repair rows.
  Evidence remains strict JSON; acceptances are limited to 8192 serialized
  characters, error text to 65535 UTF-8 bytes. Aggregate reads/creation reject
  more than 12 MiB instead of truncating history.
- Product business saves advance the existing L4 `context_version` as their CAS
  revision. Product audits have no independent L4 Task/version facts.
  L4 row/Task decoders reject product roots, and L4 append reserves the
  `product_runtime.*` namespace. Independent L4 rows retain NULL product columns.

## Event audit timestamps

All Event writers, including receipt, progress, stop, dispatch, intent claim and
finish, use the shared L4 model's Event-only Beijing GMT binding and explicit
UTC+8 defaults. See the [Event audit clock](../../README.md#event-audit-clock).
The SQL type and `occurred_at` are unchanged; no historical rows are rewritten.

## Application integrity boundary

The repository creates Profile/Collet/rollout/stage relationships atomically,
validating the locked Profile and real inserted IDs before commit. Business
reads reject missing parents, invalid current-rollout membership, broken
predecessor chains, duplicate stage names and incomplete/wrong-scope stages.
The creation audit writer checks Collet/current/rollout membership before
adding an Event. Ordinary/unique indexes remain in place, but do not validate
parent existence.

There is no database `RESTRICT` or cascading relationship behavior. Direct SQL
can create orphan records or mismatched Event stage links; it must not bypass
the required application checks. Stage/feedback Event writers and deletion APIs
are **not implemented** by this foundation. They must validate scope and parent
membership transactionally before being enabled; removing foreign keys is not
evidence that those future paths already have equivalent protection.

## Schema compatibility and deployment warning

The old versioned-string Profile model now points at
`ac_context_collab_product_profile_legacy_v1`. Existing installations **must**
stop writers, inspect both names and perform the SQL file's conditional rename
before deploying that model change. Fresh installations skip the rename. Never
use `IF NOT EXISTS` or reader fallback to hide an incompatible same-name table.
The old published definitions, canonical bytes and digests remain unchanged.

For an installation of the earlier five-table schema, changing the bootstrap
SQL does not alter an existing table. Stop writers and check that every
`OCTET_LENGTH(config) <= 65535` before narrowing the column to `TEXT` and renaming
the old scope/name index to `idx_cc_profile_scope_name`. Oversize configurations
require manual review; never truncate them to complete the upgrade.

For an installation that already has the earlier seven foreign keys, changing
the bootstrap SQL does not remove them. Stop writers, inspect the actual schema
and have the reviewed upgrade drop only existing constraints listed in the
[specification](../../../../../../../../specs/2026-11-27-context-collab-relational-product-storage/spec.md#38-已安装旧外键结构的升级边界),
preserving all relationship columns and indexes. A partially applied migration
must be inspected before resuming; do not blindly repeat every ADD COLUMN.

The same bootstrap change does not rename or remove existing database indexes.
An installation with the earlier `ix_cc_*` ordinary indexes or the removed
`uk_cc_stage_name` / `uk_cc_stage_parent_id` Stage unique keys needs a reviewed
upgrade: rename/remove those indexes only after inspecting the actual schema,
and clean or isolate duplicate stage names before dropping the Stage
constraints. Do not delete relationship columns or the retained `idx_cc_*`
indexes during that upgrade.

Neither SQL/data migration nor deployment has been executed. Do not enable a
mixed writer fleet, bulk-import in-flight runtime snapshots, or resume missing
control/route facts merely because the business graph has been inserted.

## Implemented recovery boundary and explicit gaps

1. The public app does not silently start the explicit worker. Product runtime
   intents are durable Event rows; `RolloutIntentWorker.run_once` claims them with
   lease-fenced child Events and completes only from engine/provider facts. An
   unbound CREATE stage with an unknown delivery outcome is not automatically
   resent, even after delayed reconcile eligibility. The host must reconcile any
   possible prior delivery before an explicit resend, which creates a new run.
   This is a product-scoped outbox encoded in the five tables, not a generic
   operation queue.
2. Cancellation is a durable intent. The worker sends the provider cancel request
   and treats it as confirmed only after a real terminal observation; requested
   but still-running cancellation remains retryable and auditable. Confirmed
   cancellation marks the stage/rollout/Collet run-failed and appends a stage audit
   event.
3. Human/planner SHUTDOWN appends a deterministic `product_runtime.stopped`
   Event (`product-runtime-stop@1`) in the same transaction as its receipt and
   cancellation intents. `ProductBusinessHistory.stopped` and the runtime snapshot
   reconstruct it by exact current-rollout identity and tenant/env, not by
   scanning feedback text. Active Collet/current Rollout statuses are projected
   to the existing `RUN_FAILED` enum immediately so status-only readers do not
   show an active task; existing terminal outcomes are preserved. Stage status
   remains unchanged until provider cancellation has a real terminal observation.
   New interaction UUIDs cannot reopen it; receipt replay remains available and
   engine advance skips it. Existing shutdown receipts written before this change
   are not automatically backfilled.
4. Human RE_DO/OPTIMIZE feedback creates a bounded successor rollout with fresh
   business stage IDs, retains the predecessor relationship, points the Collet at
   the successor and dispatches its first ready stage. A new execution key is
   derived from the new stage ID. The profile's `max_rollouts` remains the persisted
   hard bound; full budget/strategy-control reconstruction is still not performed.
   [Hosted replanning](../../l5_methods/REPLANNING.md) also retains structured
   overall/per-Stage intent: every Stage action/description is in the accepted
   receipt and successor content; `RE_DO` does not produce instruction patches.
   Versioned `todo-iteration@1` content preserves the overall action, original
   Collet text and current feedback separately from history. Successor
   `previous_context` copies only the immediate predecessor decision, replacing
   its nested history with the original task text; full history stays in the
   predecessor rows/receipts. This avoids exponential JSON escaping at hundreds
   of rollouts without changing old rows or the envelope shape. For `OPTIMIZE`,
   corresponding predecessor sessions are inherited at Stage creation, except
   explicit per-Stage `RE_DO` and stages without a prior session. An inherited
   route from a carried predecessor remains audit-backed, not a stored binding on
   the undispatched Stage. A CREATE Stage's
   inherited session is a validated pending continuation target, not the new
   run's route. Empty assignee means pending; a reserved assignee means unknown
   delivery. Only route attachment changes it to RUNNING and appends a dispatch
   audit. Reconstruction follows real predecessor Stage identities and verifies
   original worker ownership; retry keeps the frozen text, same inherited session
   and new Stage-derived business correlation key. Explicit resends still get
   new provider run IDs and require prior-delivery reconciliation. `RE_DO` retains
   fresh sessions. Accepted unaffected DO_NOTHING evidence is carried; only the
   other Stages rerun with fresh evidence, without new control columns. See [worker message semantics](../../l5_methods/REPLANNING.md#successor-execution-and-worker-messages).
5. Cross-context feedback UUID arbitration, durable MultiRollout budget/deadline
   control beyond successor count, target MySQL/OceanBase migration and locking
   validation, and live provider integration remain explicit external boundaries.

The [business-history contract](../../l5_methods/product_business_storage.py)
intentionally has no additional control-column dataclass. Runtime projection of
execution key, lease and route values happens only in the L6 adapter from committed
business IDs/facts and dispatch audits; none is persisted as a new table or hidden
business column. No process-local recovery cache or substitute control table replaces a missing durable
operation fact.
