# Offline candidate-only runs

A scoped SQL row owns a run and its single current stage. Submit freezes the active revision, binding, mutation scope and two immutable releases. Evaluate the parent first (the resulting observation motivates the patch), commit a candidate only, then evaluate that revision with the same case and seed. `improved` is not permission to promote. The optional meeting profile admits one additional digest pair and fixed model; it projects only the existing local meeting SKILL.md, records eight binary observations per revision, and compares their means only after all eight arrive. The Backend dispatcher owns outbound ARCA and optional model-service I/O; only the disposable remote sandbox loads plugins. The run domain has no sandbox client or plugin imports.

Before downloading projection bytes, the registry checks the size on this Bot’s Genome provenance receipt (16 KiB persona / 128 KiB skill tree); the selected member is limited to 16 KiB. Oversized or unreachable inputs fail before dispatch.

## Context Boundary

```yaml
purpose: "Admit and drive the explicitly approved persona and meeting verification profiles."
provides:
  - EvolutionRunServiceProtocol
  - EvolutionRunModel
  - RunJournal
consumes:
  - "GenomeRegistryProtocol — frozen inputs and candidate-only commits"
  - "Binding and release repositories — immutable pair lookup"
consumed_by:
  - "Bot-facing RSI handler and Backend lifecycle dispatcher"
internal_dependencies:
  - agentclaw.community.core.base
  - agentclaw.community.core.bot_genome
  - agentclaw.community.core.repository
```

### Change impact

A state transition consumes the current random fence. Hard expiry, cancellation or ambiguous external writes never requeue a dispatched attempt. A crash between registry commit and SQL completion may leave an unreferenced candidate (never an active ref); reconcile by run ID before a new submission. Keep [the deployment and acceptance guide](../../../../../../../docs/specs/2026-12-03-evolution-backend-control/preflight.md) in sync with the wire and persistence contracts.
