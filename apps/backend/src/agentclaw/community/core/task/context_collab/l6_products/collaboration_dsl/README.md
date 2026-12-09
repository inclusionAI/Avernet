# Collaboration definitions (config@3)

This opt-in L6 definition path is independent of the retained ProductProfile
config@1/@2 codecs. The existing two creation operations accept keyword-only
`collaboration: CollaborationOptions | None = None`; no product routes or methods
are added. Omitting it on a legacy Profile preserves the legacy execution path.

A selection is either an exact `template` (`origin`, `template_id`,
`template_version`, `parameters`, optionally record ID/digest) or inline `dsl`
(`language=context-collab-dsl`, `language_version=1`, `source`). A new Profile also
requires a `product_key` as its definition/template namespace, not an access grant. `bindings` is a complete input document,
not a partial merge. Workflow YAML and `bindings.workflow` cannot both define a
DAG. `stages` remains a required string; an empty string is valid for DSL-only
creation. A Collet inherits a config@3 Profile's frozen definition unless it
supplies a complete selection/explicit bindings override. An override cannot
change the product namespace or mutate its base Profile.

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

Four system definitions are available to the **explicit** atomic installer:
workflow@2, relay_central@2, relay_distributed@2 and open_discuss@1. Definitions
are not an in-memory runtime catalog. Execution selects an ONLINE database row
with exact scope/origin/product/key/version/digest. Product custom templates use
the same compiler and table, scoped by product namespace; operations use the existing
runtime authorization hook, not a configured product ACL or installer whitelist. Existing Profiles
freeze complete template definitions; template OFFLINE does not reinterpret them.
The config@3 digest and compiled IR are checked on reading.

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
purpose: Validate opt-in collaboration selections, expand versioned templates and compile inert DSL into DSL IR.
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
