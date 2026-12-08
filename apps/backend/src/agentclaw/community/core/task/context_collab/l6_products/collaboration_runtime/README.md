# Opt-in collaboration admission and SQL adapter

This is an **internal adapter** behind the existing ProductProfileService, not a
second Service API. L6 selects/authorizes definitions and owns a SQL UoW, while L5
owns execution transitions and L4 owns the frozen
[`TaskHandoffPayload`](../../l4_context_primitives/TASK-HANDOFF.md).

The [definition contract](../collaboration_dsl/README.md) owns config@3 input and
inheritance. [L5](../../l5_methods/collaboration_runtime/README.md) owns dispatch,
recovery, task command and host scheduling semantics. The
[host Protocol](../../../../../plugin_api/task/collaboration.py) is an outbound
capability boundary: public defaults deny admission without an installed host.
No implementation pretends to provide a live planning Agent, recruitment, shared
group session, skill activation, artifact verification or scheduler.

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
member routes; `ac_context_collab_collaboration_template` separates `system`
(owner `""`) and `product_custom` (nonempty owner). Template namespace keys are
non-NULL and scoped. Management is an authorized internal repository operation;
no new template CRUD routes are installed. The explicit system installer is
atomic/idempotent, never overwrites a custom row, never resurrects OFFLINE rows,
and rejects same-version digest conflicts. Custom templates register DRAFT and
require compiler validation plus revision CAS to publish. Changes require a new
exact version; template content has no in-place published edit operation.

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

SQL reads/writes carry tenant/environment, validate engine and complete parent
chains, lock/CAS the Collet, and reject broken/forked/root-mismatched lineage,
orphan tasks/dispatches, inconsistent handoffs and over-budget aggregates. A read
transaction uses a consistent snapshot. Query `all_rollout=False` returns **each
root's** latest head, including running/failed heads; `True` remains the default
and returns all history. `current_rollout_id` is null only in the DSL response
branch. Responses are complete and bounded; oversized output fails instead of
silently truncating. Reads never schedule or repair execution. The existing
config@1/@2 config-only maintenance writer rejects non-legacy engine rows; it
cannot overwrite a DSL Profile with legacy YAML.

A supplied `collaboration.request_id` is scoped by trusted actor/Profile and
retained as a durable creation receipt. Identical replay returns the original
Collet before reloading mutable platform settings or templates; changed content
conflicts. Without it, separate create calls intentionally create separate
Collets. Template/definition/skill/budget snapshots are immutable for the Collet,
including future attempts and successor roots.

## Configuration and deployment boundary

DI lazily reads TaskConfig `context_collab_dsl_runtime`, type `single_string`:
its config value follows the existing repository's JSON-encoded string format,
where that string contains the JSON document below. Legacy invocations do not
require this configuration. Scope comes from the trusted environment, not JSON.

```json
{
  "products": [{"key":"todo","members":[{"principal_type":"human","principal_id":"example"}],"managers":[{"principal_type":"human","principal_id":"example"}]}],
  "system_installers": [{"principal_type":"system","principal_id":"template-installer"}],
  "handoff_skills": {
    "read_dependencies":{"skill_name":"collaboration-context","skill_version":"1","skill_ref":"center://example/context"},
    "report_final":{"skill_name":"collaboration-report","skill_version":"1","skill_ref":"center://example/report"},
    "report_error":{"skill_name":"collaboration-report","skill_version":"1","skill_ref":"center://example/report"},
    "plan_next":{"skill_name":"collaboration-relay","skill_version":"1","skill_ref":"center://example/relay"}
  },
  "timeout_seconds": 3600
}
```

These names/sources are **examples, not published/activated assets**. Three base
operations are mandatory; relay additionally needs plan_next. Names are validated,
exact versions/sources and operation protocol are frozen at admission, and the
host must verify activation/identity again for dynamic recipients. A shared name
must map to the same exact source/version. `limits`, when supplied, is a complete
bounded mapping with the keys/defaults in `settings.py`, including
`stage_max_attempt=3`, `swarm_method_max_attempt=30`. Neither DSL nor request
bindings can override platform limits or actual skill names.

The current explicit installer adds workflow@2, relay_central@2 and
relay_distributed@2 without overwriting their historical @1 rows; open_discuss@1
is unchanged. Existing Profile/Collet snapshots are not migrated. New definitions
must use the current argument names and exact versions from the
[definition contract](../collaboration_dsl/README.md#static-stages-and-candidate-count).

Install schema and authorized templates first, then the host adapter/scheduler and
authenticated skill bridge, and only then enable DSL admissions. Rollback closes
new admissions but preserves config@3 readers, history and reconcile/cancel work.
Do not let unaware legacy workers consume DSL instances or drop UNKNOWN routes.

## Context Boundary

```yaml
purpose: Authorize and freeze collaboration definitions through the existing product facade and persist independent DSL execution UoWs.
provides:
  - DslProductRuntime
  - CollaborationStorage
  - CollaborationSettings
  - TemplateRepository
consumes:
  - DatabasePlugin
  - ProductRuntimeAuthorization
  - CollaborationHost
internal_dependencies:
  - agentclaw.community.core.task.context_collab
  - agentclaw.community.plugin_api.database
  - agentclaw.community.plugin_api.task.collaboration
  - agentclaw.community.utils
```

### Change impact

The product facade and unchanged HTTP URLs branch by persisted **Collet** engine,
not by parent Profile engine; a legacy Profile can have a DSL override instance.
Template grants, platform configuration, host scheduling/skill activation and
SQL schema must be rolled out together. Test doubles prove local contracts only;
operators must separately validate target databases and real provider capabilities.
