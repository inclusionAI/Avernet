# Collaboration definitions (config@3)

This opt-in L6 definition path is independent of the retained ProductProfile
config@1/@2 codecs. The existing two creation operations accept keyword-only
`collaboration: CollaborationOptions | None = None`; no product routes or methods
are added. Omitting it on a legacy Profile preserves the legacy execution path.

A public selection is one explicit standard collaboration mode or inline DSL.
The four standard mode domain objects are owned by the sibling [collaboration-mode package](../collaboration_mode/README.md):
`CollabModeWorkflow`, `CollabModeReact`, `CollabModeHandOff` and `CollabModeOpen`. The wire selection
is `{"kind":"standard_mode","mode":"CollabMode*","parameters":{}}`. Inline DSL
remains exactly `{"kind":"dsl","language":"context-collab-dsl",
"language_version":1,"source":"..."}`. Public creation no longer accepts a
`template` selection. Historical persisted `kind:"template"` definitions remain
readable as frozen compatibility data, but cannot be selected through the public
creation contract. A new Profile also
requires a `product_key` as its definition/mode namespace, not an access grant.

| Public standard mode | Backing system DSL definition |
| --- | --- |
| `CollabModeWorkflow` | `workflow@2` |
| `CollabModeReact` | `relay_central@2` |
| `CollabModeHandOff` | `relay_distributed@3` |
| `CollabModeOpen` | `open_discuss@1` |

`bindings` is a complete input document,
not a partial merge. Workflow YAML and `bindings.workflow` cannot both define a
DAG. `stages` remains a required string; an empty string is valid for DSL-only
creation. With a Profile, a Collet inherits its frozen config@3 definition unless it
supplies a complete selection/explicit bindings override. An override cannot
change the product namespace or mutate its base Profile.

An explicit standard mode also permits `create_product_collet(None, content,
collaboration=...)` without creating a Profile. HTTP may omit/null `profile_id`
only when `collaboration.mode` is supplied; inline DSL still requires a Profile.
The Collet freezes config@3 directly, with `product_profile_id=null`, default
namespace `agent_collaboration` and default empty bindings. At **Collet admission**,
explicit Workflow/React/HandOff selections default `max_rollout_num` to 1; supplied
widths win. Open discussion has a single root, not a width parameter. This is an
invocation default, not a change to installed template versions, Profile creation,
inherited frozen definitions or the inline DSL compiler's historical defaults.

Library `mode="platform_auto"` also permits a null Profile without a selected mode.
It first persists a pending Collet, then freezes the predicted standard-mode
config@3 definition in the `todo` namespace on that same Collet. It does not create
a Profile. Its trusted candidate-hook requirement, deferred prediction defaults,
leases and recovery are owned by the [delegation contract](../collaboration_runtime/README.md#todo-platform-auto-delegation).
This is not an additional Product HTTP field or a caller-supplied candidate hook.

The parser never evaluates Python, imports names or interpolates source strings.
The lexer recognizes `-->` as a standalone DSL sequence token outside JSON strings,
not as an HTML comment delimiter. It does not filter HTML: comments are not DSL
syntax, and `--!>` is not an alternative sequence operator. Calls, `-->` (sequence),
JSON literals and `$bindings.*`/template references compile to canonical versioned
DSL IR. `multi_rollout` repeats a candidate body; `parallel` composes branches
within one candidate; `map` applies a body to a bounded list
with `$item` and explicit concurrency. Each is nestable. Static `swarm.stage_body`
can itself be a composite; dynamic planners use validated stage modes instead.
Unknown operators, parameters, unused bindings, cycles and expanded Stage budgets
fail before business writes. Adding an operator requires an explicit compiler
rule and L6 DSL executor registration, not just adding a name to a template.

The four public modes are backed by the existing exact system DSL rows:
workflow@2, relay_central@2, relay_distributed@3 and open_discuss@1. These rows
are internal storage, not an in-memory runtime catalog and not a public
selection concept. Execution still selects an ONLINE database row with exact
scope/origin/product/key/version/digest and uses the existing runtime
authorization hook, not a configured product ACL or installer whitelist. A
standard mode expands its parameters against that row. `relay_distributed@3`
adds the explicit `max_stages` parameter (default 8, range 1..100) for every
hand-off chain; historical `relay_distributed@2` snapshots remain unchanged.
Existing Profiles freeze
their complete resolved definitions; changing or taking a backing row OFFLINE
does not reinterpret them. Inline custom DSL is compiled and then frozen
directly. A public `template` selection is no longer the external contract.

## Static stages and candidate count

Static `swarm` takes `stages`, not `workflow`. The input value remains the same
DAG document (`{"stages": [...]}`); the system template retains the
`bindings.workflow` name, including its existing YAML-to-binding conversion:

```text
multi_rollout(
  swarm(planner="static_dag", stage_mode="single", stages=$bindings.workflow),
  max_rollout_num=$max_rollout_num
)
```

`multi_rollout` has only `max_rollout_num` (default 5; distributed relay's template
default is 1). It materializes exactly that many candidates, both at the product
root and when nested. There is no separate initial width or later automatic
fill-up. The removed `initial_rollout_num` argument is rejected in inline DSL and
system-template parameters; expanded Stage and platform budgets still apply.

New compilation selects `swarm@2` and `multi_rollout@2` IR methods. Published
system templates change exact versions rather than overwriting version-1 rows.
Historical frozen config@3 Profiles and execution snapshots keep their version-1
IR and original behavior (including a smaller initial width); neither their
source nor their digest is rewritten. Recompiling an old definition or selecting
an old template for a new definition requires migrating to the current arguments
and exact template version. This does not change legacy config@1/@2 execution.

## Context Boundary

```yaml
purpose: Validate standard mode or DSL selections, expand backing mode definitions and compile inert DSL into DSL IR.
provides:
  - CollaborationOptions
  - CollaborationTemplate
  - DslProductProfile
  - compile_program
  - encode_definition
  - decode_definition
consumes: []
internal_dependencies:
  - agentclaw.community.core.task.context_collab
```

### Change impact

The existing product API, HTTP codecs, template repository and admission snapshot
consume these definitions. A semantic change requires a new version or an explicit
migration; old runtime definitions and legacy codecs cannot silently reinterpret it.
