# Opt-in collaboration admission and SQL adapter

This is an **internal adapter** behind the existing ProductProfileService, not a
second Service API. L6 selects definitions under the existing runtime authority, owns the SQL UoW and all DSL
execution transitions and L4 owns the frozen
[`TaskHandoffPayload`](../../l4_context_primitives/TASK-HANDOFF.md).

The [definition contract](../collaboration_dsl/README.md) owns config@3 input and
inheritance. [The L6 execution engine](EXECUTION.md) owns dispatch,
recovery, task command and host scheduling semantics. The
[host Protocol](../../collaboration.py) is an outbound
capability boundary: public defaults deny admission without an installed host.
The Host and candidate-hook contracts belong to
`core/task/context_collab/collaboration.py`; they do not add or extend a
platform-wide `plugin_api` module. Business hooks and host adapters import
this collaboration-owned contract, and DI binds those same Protocol identities.
No compatibility re-export remains in `plugin_api`.
The [production Host](../collaboration_host/README.md) now bridges real L1/BCS
execution, independent planning/review and trusted-network task commands. DI installs it
only with actual required ports; missing configuration, schema, reachable bridge
or running scheduler still denies new work. It never
pretends to activate skills or grant provider access.

## Persistence and rollout reads

Apply the [additive MySQL/OceanBase migration](../../sql/2026_12_08_collaboration_dsl.sql)
**once**, after the existing L4 Task and product-relational baselines. Inspect
actual schema first. DDL may auto-commit: stop and inspect a partial application,
never blindly retry. Fresh installs load the owning ORM models (including
`collaboration_models`) before schema creation. There is no startup migration,
seeding or conversion of running legacy rows. SQLite fresh/upgrade tests do not
prove target-database DDL or locking.

`ac_context_collab_task` is extended, not recreated. New
`ac_context_collab_task_dispatch` rows retain immutable handoffs/instructions and
member routes. `ac_context_collab_collaboration_template` remains the internal
storage table behind the four standard modes (`workflow`, `relay_central`,
`relay_distributed`, `open_discuss`) and separates `system` (owner `""`) from
`product_custom` (nonempty owner). The table name is persistence detail, not a
public selection concept. Standard runtime operations use the existing runtime
authorization hook; ordinary callers cannot select a template row. The explicit
`install_system` operation is atomic/idempotent, never overwrites a custom row,
never resurrects OFFLINE rows, and rejects same-version digest conflicts.
The internal template record can be created and repaired through
`CollaborationTemplateAdminProtocol` with SQL revision CAS and no caller
authorization. The maintenance create operation accepts only a complete
`product_custom` definition, validates its schema and representative DSL
expansion before SQL, and inserts it as `DRAFT`; exact definition replay is
idempotent while a same-version digest mismatch conflicts. Publication of a new
custom definition still uses the existing register/publish operations and compiler
validation. Frozen Profiles and Collets retain their resolved DSL and are not
rewritten by a row edit or maintenance create replay.

The dispatch table is named `ac_context_collab_task_dispatch`; columns, index
names and Task/attempt identities are unchanged by this rename. Fresh installs
use the updated additive migration. If an environment already installed the
previous table name, stop DSL admissions and workers and inspect both names.
Only when the old table exists and the new one does not, explicitly run:

```sql
RENAME TABLE ac_context_collab_collet_dispatch TO ac_context_collab_task_dispatch;
```

Then deploy readers/workers using the new name. Do not rerun the baseline
migration or create a second empty dispatch table. No request/startup path
performs this rename; target-database execution must be verified separately.

`ac_context_collab_stage_rollout` persists the actual execution facts as they
become known. `assignee_type`/`assignee_uuid` record the frozen task coordinator
(the first Bot of a group roster and the selected Bot of a single Stage); a group
Stage records its already-created shared session in `session_id`, while a direct
single-Bot Stage records the returned provider route session. `input` records the
active Task objective as soon as that Task exists. A final report records the
verified immutable artifact references in `artifacts`; `acceptances` records
deterministic `AcceptanceResult` values only after the Stage is accepted—after a
no-manual final report, or after a manual review approval. An awaiting-review
Stage therefore retains empty acceptance results even though its submitted
artifact references are visible. Empty means the fact is not yet known—the engine
never invents a session, assignee, or acceptance result. Complete member/delivery
routes remain in the dispatch table.

SQL reads/writes carry tenant/environment, validate engine and complete parent
chains, lock/CAS the Collet, and reject broken/forked/root-mismatched lineage,
orphan tasks/dispatches, inconsistent handoffs and over-budget aggregates. A read
transaction uses a consistent snapshot. Query `all_rollout=False` returns **each
root's** latest head, including running/failed heads; `True` remains the default
and returns all history. The adapter maps those persisted facts to Product's
`ColletRollout`/`StageRollout` objects, not a parallel DSL rollout view. DSL results
carry the first root's latest head as the presentation `current_rollout_id` and the
`collaboration_dsl_v1` list metadata, while HTTP can stamp that transport engine onto
wire rollouts. This pointer selects a display/interaction focus for multi-root lists
and does not name a sole winner. A pending platform_auto Collet has no rollout yet and
retains a null pointer. Responses are complete and
bounded; oversized output fails instead of silently truncating. Reads never schedule
or repair execution. The existing
config@1/@2 config-only maintenance writer rejects non-legacy engine rows; it
cannot overwrite a DSL Profile with legacy YAML.

Explicit standard modes can be admitted with no Profile (`profile_id=None`),
without creating an internal Profile row. Their config@3 definition and resolved
mode/skill/budget snapshots live on the Collet. Snapshot base-Profile fields and
`product_profile_id` are null; `selection_source` is `collet`. Existing nullable
storage columns already support this shape; no DDL or startup migration is added.
Namespace defaults to `agent_collaboration`, bindings to `{}`. Explicit standard
modes with multi-rollout default to one root at admission; supplied widths win.
Inherited Profiles, inline DSL and deferred prediction/fallback keep their prior
semantics.

A supplied `collaboration.request_id` is scoped by trusted actor/Profile and
retained as a durable creation receipt. For profile-free creation the Profile
axis is null, so changing mode, namespace, bindings, budget or content with the
same actor/request ID conflicts rather than selecting a different Profile. The
scoped deterministic context key and transactional receipt deduplicate concurrent
profile-free calls; unexpected integrity failures propagate. Identical replay
returns the original Collet before reloading mutable platform settings or templates;
changed content conflicts. Without it, separate create calls intentionally create separate
Collets. Template/definition/skill/budget snapshots are immutable for the Collet,
including future attempts and successor roots.

## Configuration and deployment boundary

DI lazily reads TaskConfig `context_collab_dsl_runtime`, type `single_string`:
its config value follows the existing repository's JSON-encoded string format,
where that string contains the JSON document below. Legacy invocations do not
require this configuration. Scope comes from the trusted environment, not JSON.

```json
{
  "handoff_skills": {
    "read_dependencies":{"skill_name":"context-collab-task-context"},
    "report_final":{"skill_name":"context-collab-task-report"},
    "report_error":{"skill_name":"context-collab-task-report"},
    "plan_next":{"skill_name":"context-collab-relay-next"}
  },
  "timeout_seconds": 3600,
  "host": {
    "planner_bots":["planner-bot"],
    "group_sender_bot":"platform-sender"
  }
}
```

`timeout_seconds` is an integer from 1 through 604800 seconds (7 days); the
example uses the 3600-second default.

These names are examples, not proof of installed/active assets. Three base
operations are mandatory; relay additionally needs `plan_next`. The configured
`report_error` operation also carries the additive `report_blocked` command used to
report `RUN_BLOCKED` with a bounded reason. Each config slot
accepts exactly `skill_name`: versions and sources are not platform configuration.
Names and the fixed operation protocol are frozen at admission. Except for the
[restricted task worker lookup](../collaboration_host/README.md#execution-and-authority)
frozen by new task admissions for standard name-only bindings, the Host requires
one unambiguous active installation with that name and verifies the Bot's runtime
mappings again for dynamic recipients. New handoffs omit source/version fields;
historical exact bindings remain readable and enforced without rewriting snapshots.
Update the three task skill CLIs to accept name-only handoffs before enabling new
admissions. Skill publication, activation and mounting remain externally managed.

There is no `products` membership/manager ACL or `system_installers` whitelist in
this document or runtime. Remove those keys and old `skill_version`/`skill_ref`
config values when coordinating the Backend/config rollout; unknown fields are
rejected. Old Backend versions must not consume new name-only snapshots. The
existing `ProductRuntimeAuthorization` hook, trusted actors, tenant/environment
isolation, assigned-member task/attempt checks and business candidate-scope hook remain.
`product_key` is still a definition/mode namespace, never a permission grant.
`install_system` remains an explicit internal operation, not automatic seeding.

`limits`, when supplied, is a complete bounded mapping with the keys/defaults in
`settings.py`, including `stage_max_attempt=3`, `swarm_method_max_attempt=30`.
Neither DSL nor request bindings can override platform limits or skill names.
Host TaskConfig contains no command URL: operation skills use deployment-provided
task-command/artifact capabilities whose routing is owned outside the Worker prompt.

The current explicit installer adds workflow@2, relay_central@2 and
relay_distributed@3 without overwriting historical rows; open_discuss@1 is
unchanged. Distributed relay@3 exposes `max_stages` (default 8, 1..100):
`relay_grant` carries `relay_stage`/`max_relay_stages`, the final hop rejects
`propose_next`, and the final hop must submit evidence-backed `propose_finish`.
Historical @2 instances retain their frozen 100-hop compiler limit and do not
gain the new grant fields. Existing Profile/Collet snapshots are not migrated. New definitions
must use the current argument names and exact versions from the
[definition contract](../collaboration_dsl/README.md#static-stages-and-candidate-count).

Install schema and system templates first, then the host adapter/scheduler and
deployment-network trusted skill bridge, and only then enable DSL admissions. Rollback closes
new admissions but preserves config@3 readers, history and reconcile/cancel work.
Do not let unaware legacy workers consume DSL instances or drop UNKNOWN routes.

## Context Boundary

```yaml
purpose: Authorize and freeze collaboration definitions through the existing product facade and persist independent DSL execution UoWs.
provides:
  - DslProductRuntime
  - Program
  - CollaborationWorker
  - MethodExecutorRegistry
  - RuntimeState
  - CollaborationStorage
  - CollaborationSettings
  - TemplateRepository
  - CollaborationTemplateAdminProtocol
  - CollaborationTemplateAdmin
  - CollaborationTemplateCreate
  - CollaborationTemplateCreateResult
  - CollaborationTemplatePatch
  - CollaborationTemplateUpdateResult
consumes:
  - DatabasePlugin
  - ProductRuntimeAuthorization
  - CollaborationHost
  - CollaborationCandidateScopeHook
internal_dependencies:
  - agentclaw.community.core.task.context_collab
  - agentclaw.community.core.errors
  - agentclaw.community.plugin_api.database
  - agentclaw.community.utils
  - agentclaw.community.core.task.task_config.repository_protocol
  - agentclaw.community.kernel.lifecycle
  - agentclaw.community.log
```

### Change impact

The product facade and unchanged HTTP URLs branch by persisted **Collet** engine,
not by parent Profile engine; a legacy Profile can have a DSL override instance.
Runtime authorization, platform configuration, host scheduling/skill activation and
SQL schema must be rolled out together. Test doubles prove local contracts only;
operators must separately validate target databases and real provider capabilities.

## Todo platform-auto delegation

With **no explicit standard mode**,
`ProductProfileService.create_product_collet(None, content, mode="platform_auto", candidate_scope_binding=...)`
creates a delegated Collet directly, without preparing a Profile. It commits a
`collaboration_pending_v1` Collet with `product_profile_id=null` before scheduling
Bot I/O; it returns `PENDING_MODE`, not proof of execution. The caller may supply only a stable
`CollaborationOptions(request_id=...)`, not a selected mode, DSL or bindings.
An explicit standard mode takes precedence and bypasses this pending/prediction
service entirely, including when `mode="platform_auto"`; its trusted candidate
hook is still required and revalidated at admission. It may omit the Profile and
does not require an installed predictor. An empty rollout query in the deferred
path means the decision/admission is still pending. The Todo facade likewise
creates only the Collet, using the original creator and the Todo ID as its stable
request identity. Prediction freezes the chosen config@3 definition in the `todo`
namespace directly on that same Collet; no Profile is inserted at either phase.
A supplied historical Profile remains valid if it is ONLINE config@3 in the `todo`
namespace. Existing Profile-backed pending Collets remain recoverable without
rewriting their Profile association. New profile-free request identities are scoped
by actor, tenant/environment and a null Profile axis; concurrent identical calls
share the scoped context key, while changed content or candidate binding conflicts.
Write failures without a matching committed invocation propagate. During rollout,
reconcile any unknown legacy create/bind outcomes before switching writers: changing
from a Profile-backed request identity to a null Profile axis is not a replay of
that historical request.

The environment-scoped `task_config` row `context_collab_assistants` must have type `set`
and contain Bot identifiers (optionally `bot_id:owner_id`) as a JSON array.
Existing deployments must update the assistant configuration key to
`context_collab_assistants`; the previous key is no longer read.
Each attempt samples one distinct entry and resolves its current live owner via
the existing identity port. There are no hardcoded assistant IDs or credentials.
The L1 request instructs it to use `context_collab_mode_predict`; that skill
must already be installed/activated on the assistant. Sending the instruction
is not evidence of skill activation. Assistant waiting is bounded to 180 seconds;
the returned output is logged in the platform_auto diagnostic chain.

The exact JSON response is:

```json
{"schema":"context-collab/mode-prediction@2","mode":"CollabModeReact","parameters":{}}
```

Only the standard mode objects `CollabModeReact`, `CollabModeHandOff` and
`CollabModeOpen` are accepted. Parameters use the backing mode-definition
schema; public discussion requires explicit mode and participant bounds. Unknown
keys, arbitrary DSL and malformed parameters are rejected. Pending historical
`mode-prediction@1` replies with `template_id` remain readable and normalize to
these modes. Invalid/failed/timed-out replies or absent/invalid assistant
configuration select `CollabModeReact` with default parameters. Only error
**types**, the validated selection, claim fences and recovery trigger are
persisted. The proxy-mode diagnostic logger emits the actual assistant reply as
bounded `mode_decision.assistant_result` content (at most 16 KiB) with the
resolved Bot ID; provider exception text is still neither persisted nor logged.

Mode selection and execution admission are separate. A selected mode is retained
when its ONLINE backing mode definition, authorization, platform skills or the
host are unavailable; no legacy execution fallback or implicit installation occurs.
Once available, the **same** Collet is admitted and its roots/intents are atomically
materialized by the DSL runtime. Exact resolved definition snapshots and budgets
then follow the normal immutable DSL contract.

The Todo facade checks the initiating caller's Space access, then uses the
persisted creator's explicit `platform_auto` delegation for Collet creation.
Scheduler/manual calls by different members therefore share one creation receipt; ordinary runtime authorization and the Todo candidate hook
still validate the delegated actor and business access. Pending snapshots retain the original trusted actor as an explicit continuation
of the user's platform delegation (not request-supplied actor data). Background
and harness recovery bind source `todo_platform_auto`, revalidate the existing
runtime authorization and business candidate scope and audit each recovery claim. SQL retains tenant/env throughout.
A 240-second lease and random fence protect concurrent replicas/late replies;
only the current fence can commit a decision/admission. Process cancellation
leaves the pending state available for the next harness retry. The G2 harness
schedules pending Collets strictly older than five minutes, independently of
the seven-day harness eligibility window, with keyset pagination. Already-decided admission
failures retry without asking again. The same lifecycle tick pumps committed DSL
intents in the background with a separate scoped keyset cursor and per-Collet
error isolation, so long-running earlier rows cannot starve later pages. It never
waits for assistant replies before running
legacy supervision. Unknown dispatches keep the existing no-resend rule.


## Candidate scope hooks

Candidate eligibility is an outbound extension point, separate from collaboration
mode selection. The [collaboration-owned hook contract](../../collaboration.py)
provides `CandidateScopeBinding(hook, reference)`, `CandidateScope` and
`CollaborationCandidateScopeHook.resolve(reference, *, initiator_type, initiator_id)`. The reference is
opaque to context_collab; a business hook validates it against its own persistence
and authorizations. The initiator fields identify the trusted original Collet initiator,
including when the current caller is a worker system principal or an assigned Bot.
The deployment-trusted Collet route uses `InitiatorBotSpaceCandidateScopeHook`
with a Bot UUID reference: a live Space-owned initiator returns all live
Bot-degree candidates in that Space, and a live initiator with no Space returns
the public pool. Unknown/inactive initiators and incomplete listings fail closed.

The existing library method accepts the keyword-only
`candidate_scope_binding=None`; HTTP schemas and DSL/template parameters do not
expose it. Ordinary DSL calls use the explicit public policy. Platform-auto
creation requires a binding, persists it in pending JSON before scheduling any
business-hook/assistant IO, and carries that same binding into the execution
snapshot. Retries, successor rollouts and restart use that persisted binding;
changing it under the same creation receipt conflicts. There is no new SQL column
or schema migration. Hook installation/selection belongs to composition, not to
Product definitions, prompts or assistant replies. Product-only installations
without Todo infrastructure retain the public policy and no Todo hook; a Todo
binding then fails closed. Errors resolving explicitly installed providers
propagate rather than being treated as an absent hook.

For ordinary Product Collets, `ProductProfileService.create_product_collet`
also accepts one trusted direct
`CandidateScope("allowlist", ...)` when the server-side caller has selected
participants. A create with that input never widens to public discovery. The
runtime persists the exact allowlist in `explicit_candidate_scope`, binds it to
the product-owned `product_collet_candidates` hook, and resolves that snapshot
after restart. The hook rechecks the row owner, snapshot digest and hook
ownership; it never rewrites the allowlist. Empty lists are invalid for this
create path and remain deny-all for historical snapshots. The public default is
delegated through the task-module catalog search adapter and therefore returns
the bounded externally dispatchable public Bot pool without applying a second,
over-restrictive visibility read.

A hook returns exactly one of:

```python
CandidateScope("public")                      # all publicly recruitable Bots
CandidateScope("allowlist", ("bot-a", "bot-b")) # this eligible set, including private Bots when authorized
CandidateScope("allowlist", ())               # deny all; NEVER public fallback
```

G1 resolves the live scope outside execution SQL locks at admission, before
planning/selection/recruitment/group creation and before every final dispatch.
The Host receives `require(..., candidate_scope=scope)` and new-work payload
`candidate_scope: {kind, bot_ids}`. It must enforce that scope *inside* discovery
and recruitment and still verify identity, active skills and runtime readiness.
Core independently checks explicit candidates/participants, planner/search/
recruitment/group results, distributed next-worker proposals and reconciled
operation results. Final group dispatch checks the complete roster again. The
binding is frozen; the returned candidate list is **not** frozen, so a revoked
candidate cannot gain a new delivery from an old selection. TaskHandoff remains a
frozen task/attempt contract, not a business-scope or candidate authorization.

Absent hooks, invalid responses, query errors and empty allowlists fail closed.
Only old, non-delegated snapshots without a binding retain public discovery;
historical platform-auto snapshots without a binding must be inspected/repaired
or recreated, never inferred as public. There is no automatic migration.
Already-recorded routes can still be cancelled, reconciled, verified and read
after eligibility changes, without re-running a candidate query or granting new
work (`candidate_scope=None` is reserved for such read/cleanup preflight).

The Todo business layer owns `todo_available_bots` and binds a persisted Todo ID.
It reads the real Todo and Space itself; no `space_id` enters the DSL engine,
Host contract or handoff. Its current eligibility rules are documented in the
[Todo boundary](../../../todos/README.md#platform-auto-todo-mode). This hook does
not constrain the platform's `context_collab_assistants` mode-decision pool.
The production Host enforces this contract inside discovery and dispatch.
Its local simulated-provider tests do not prove external deployment; follow the
[Host rollout prerequisites](../collaboration_host/README.md#configuration-and-rollout).


## Execution diagnostics

Admission, deferred mode decisions, worker phases and reconciliation share the
[collaboration runtime logger](../../runtime_logging.py). The
[Host diagnostic markers and safe reasons](../collaboration_host/README.md#execution-chain-logs)
separate empty candidate scopes, rejected Bots/skills, preparation failures and
uncertain provider effects. `dsl.pump_failed` preserves per-Collet isolation and
WARNING severity while adding the root cause class/site; prediction fallback is
explicitly logged before the persisted mode selection. The auto chain uses
`CONTEXT_COLLAB_NEW， ` / `CONTEXT_COLLAB_NEW_ERROR, ` prefixes, including
background recovery of a platform_auto snapshot; ordinary collaboration keeps
the legacy `CONTEXT_COLLAB` prefixes. Logs never serialize DSL/task content,
planner replies, artifacts or credentials; the bounded assistant result above is
the explicit exception. INFO return markers are not task completion evidence, and
observability does not change the worker's claim release, UNKNOWN no-resend or
cancellation semantics.
