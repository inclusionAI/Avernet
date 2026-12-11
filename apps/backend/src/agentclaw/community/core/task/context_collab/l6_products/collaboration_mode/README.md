# Standard collaboration modes

This package owns the four explicit collaboration-mode domain objects placed in
front of frozen DSL storage. Each mode is a separate concrete class and file:

| Domain object | File | Backing system DSL definition |
| --- | --- | --- |
| `CollabModeWorkflow` | `workflow.py` | `workflow@2` |
| `CollabModeReact` | `react.py` | `relay_central@2` |
| `CollabModeHandOff` | `hand_off.py` | `relay_distributed@2` |
| `CollabModeOpen` | `open_discuss.py` | `open_discuss@1` |

The public wire remains
`{"kind":"standard_mode","mode":"CollabMode*","parameters":{}}`. `standard_mode`
resolves a strict mode name to one of these objects; `mode_selection` produces
that public selection. The backing template identity/version is an internal
`kind:"template"` selection used by the runtime adapter. A mode object never
grants authorization and never executes DSL itself.

## Context Boundary

```yaml
purpose: Own the four explicit standard collaboration-mode domain objects and resolve their names to backing DSL identities.
provides:
  - CollabModeWorkflow
  - CollabModeReact
  - CollabModeHandOff
  - CollabModeOpen
  - standard_mode
  - mode_selection
consumes:
  - "System collaboration template definitions"
internal_dependencies:
  - agentclaw.community.core.task.context_collab
  - agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl
```

### Change impact

ProductProfile creation, inline-selection validation and Todo mode prediction
consume these objects. A mode rename or backing-template change is a public
contract change; historical Profiles and Collets retain their frozen resolved
definitions and do not follow later mode-object changes.

## Mode files

- [`CollabModeWorkflow`](workflow.py) maps the staged workflow mode to
  `workflow@2`.
- [`CollabModeReact`](react.py) maps centralized hand-off to `relay_central@2`.
- [`CollabModeHandOff`](hand_off.py) maps distributed hand-off to
  `relay_distributed@2`.
- [`CollabModeOpen`](open_discuss.py) maps public discussion to
  `open_discuss@1`.
