# Collaboration definitions (config@3)

This opt-in L6 definition path is independent of the retained ProductProfile
config@1/@2 codecs. The existing two creation operations accept keyword-only
`collaboration: CollaborationOptions | None = None`; no product routes or methods
are added. Omitting it on a legacy Profile preserves the legacy execution path.

A selection is either an exact `template` (`origin`, `template_id`,
`template_version`, `parameters`, optionally record ID/digest) or inline `dsl`
(`language=context-collab-dsl`, `language_version=1`, `source`). A new Profile also
requires an authorized `product_key`. `bindings` is a complete input document,
not a partial merge. Workflow YAML and `bindings.workflow` cannot both define a
DAG. `stages` remains a required string; an empty string is valid for DSL-only
creation. A Collet inherits a config@3 Profile's frozen definition unless it
supplies a complete selection/explicit bindings override. An override cannot
change the product namespace or mutate its base Profile.

The parser never evaluates Python, imports names or interpolates source strings.
Calls, `-->` (sequence), JSON literals and `$bindings.*`/template references compile
to canonical versioned L5 IR. `multi_rollout` repeats a candidate body; `parallel`
composes branches within one candidate; `map` applies a body to a bounded list
with `$item` and explicit concurrency. Each is nestable. Static `swarm.stage_body`
can itself be a composite; dynamic planners use validated stage modes instead.
Unknown operators, parameters, unused bindings, cycles and expanded Stage budgets
fail before business writes. Adding an operator requires an explicit compiler
rule and L5 executor registration, not just adding a name to a template.

Four version-1 system definitions are available to the **explicit** atomic
installer: workflow, relay_central, relay_distributed, open_discuss. Definitions
are not an in-memory runtime catalog. Execution selects an ONLINE database row
with exact scope/origin/product/key/version/digest. Product custom templates use
the same compiler and table, with separate management grants. Existing Profiles
freeze complete template definitions; template OFFLINE does not reinterpret them.
The config@3 digest and compiled IR are checked on reading.

## Context Boundary

```yaml
purpose: Validate opt-in collaboration selections, expand versioned templates and compile inert DSL into L5 IR.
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
