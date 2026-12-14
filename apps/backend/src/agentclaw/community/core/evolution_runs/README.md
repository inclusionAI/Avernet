# Offline candidate-only runs

A scoped SQL row owns a run and its single current stage. Submit freezes the active revision, binding, mutation scope and two immutable releases. Evaluate the parent first (the resulting observation motivates the patch), commit a candidate only, then evaluate that revision with the same case and seed. `improved` is not permission to promote. The optional meeting profile admits one additional digest pair and fixed model; it projects only the existing local meeting SKILL.md, records eight binary observations per revision, and compares their means only after all eight arrive. The Backend dispatcher owns outbound ARCA and optional model-service I/O; only the disposable remote sandbox loads plugins. The run domain has no sandbox client or plugin imports.

The shared Genome read checks Bot-scoped provenance, not receipt size. After reading the blob, these smoke profiles reject meeting trees over 128 KiB or selected SOUL.md / SKILL.md inputs over 16 KiB before dispatch. These limits apply to the smoke job, not to stored Bot content; Backend still holds the fetched bytes in memory.

After completion the current human Bot owner can bind one irreversible approve/reject decision to the exact run, candidate, parent and reason. SQL CAS records it independently of the sandbox deadline. Approval requires improvement and the still-admitted image pair; it reuses the persisted authorization ID on retries. Only Genome starts and settles the Apply. A saved approval alone is not proof of delivery; rejection never starts delivery.

## Context Boundary

```yaml
purpose: "Admit and drive the explicitly approved persona and meeting verification profiles."
provides:
  - EvolutionRunServiceProtocol
  - EvolutionRunModel
  - RunJournal
consumes:
  - "GenomeRegistryProtocol — frozen inputs and candidate-only commits"
  - "GenomePromotionServiceProtocol — explicit human delivery only"
  - "Binding and release repositories — immutable pair lookup"
consumed_by:
  - "Bot-facing RSI handler and Backend lifecycle dispatcher"
internal_dependencies:
  - agentclaw.community.core.base
  - agentclaw.community.core.content_store
  - agentclaw.community.core.bot_genome
  - agentclaw.community.core.evolution_bindings
  - agentclaw.community.core.repository
```

### Change impact

A state transition consumes the current random fence. Hard expiry, cancellation or ambiguous external writes never requeue a dispatched attempt. A crash between registry commit and SQL completion may leave an unreferenced candidate (never an active ref); reconcile by run ID before a new submission. Keep [the deployment and acceptance guide](../../../../../../../docs/specs/2026-12-03-evolution-backend-control/preflight.md) in sync with the wire and persistence contracts.

### Optional simulator delegation

When the deployment explicitly enables ClawEvolve on its admitted test Bot, the
owner can start a manual `clawevolve/bot-evolution@2.0.0` run. Only the fixed
`clawevolve/native-bench@1.0.0` and `clawevolve-native@1` pair is accepted.
The service pins the native executor and a single goal. No plugin image runs in
Backend. The target Bot can change immediately, without a Genome candidate or
promotion. Check for drift before using image strategies on the same Bot.

The dispatcher records intent before creating one full task. After ambiguous
delivery it looks up the original task. The Run summary reports the task ID,
stage, Bench decision and observed effect. Cancellation and expiry fence the
Run immediately. A separate stop acknowledgement in the summary describes
whether the external Runner actually stopped. Keep the transport configured
while disabling new submissions until all in-flight tasks are reconciled.
