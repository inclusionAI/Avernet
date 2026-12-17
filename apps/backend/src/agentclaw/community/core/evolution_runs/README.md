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
  - EvolutionTaskIndexModel
  - EvolutionTaskIndexRepositoryProtocol
  - TaskIndexRecord
  - EvolutionBaselineModel
  - EvolutionBaselineRepositoryProtocol
  - BaselineRecord
  - RepoPRDeliveryProtocol
  - PRDeliveryRequest
  - PRDeliveryReceipt
  - verify_and_apply_repo_patch
  - MountRunCoordinator
  - MountRunDriver
  - MountRunSpec
  - MountRunState
  - MountRunSubmission
  - MountRunLoopService
  - BotExperienceSnapshotSpec
  - ExperienceExporterProtocol
  - DefaultBotExperienceExporter
  - ObjectStoreBridgeProtocol
  - AsyncSandboxRunnerProtocol
  - EvalTargetRuntimeProtocol
  - EvalTargetRequest
  - EvalCase
  - CaseRolloutOutcome
  - UnsupportedEvalTargetError
  - BaasEvalEnvRuntime
  - EvalEnvProvisionerProtocol
  - BotSessionApiClientProtocol
  - RolloutScorerProtocol
  - RevisionSpecLoaderProtocol
  - assert_bot_eval_env_supported
  - StrategySettlement
  - EvaluationSettlement
  - merge_and_validate_params
  - verify_mounted_strategy_output
consumes:
  - "GenomeRegistryProtocol — frozen inputs and candidate-only commits"
  - "GenomePromotionServiceProtocol — explicit human delivery only"
  - "Binding and release repositories — immutable pair lookup"
consumed_by:
  - "Bot-facing RSI handler and Backend lifecycle dispatcher"
internal_dependencies:
  - agentclaw.community.core.apply_engine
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
owner can start a manual `clawevolve/bot-evolution@2.1.1` run. Only the fixed
`clawevolve/native-bench@1.0.0` and `clawevolve-delegate@1` pair is accepted.
The service pins the native executor and a single goal. No plugin image runs in
Backend. The target Bot can change immediately, without a Genome candidate or
promotion. Check for drift before using image strategies on the same Bot.

The simulator launches a disposable strategy container to submit a task with
a deterministic ID. After the container exits, the Run remains running.
ClawWeb waits for Backend to confirm the task ID before starting the Bot.
ClawWeb posts versioned snapshots to the internal external-events route and
retries transient errors. Backend never polls ClawWeb. Only the final snapshot
with Bench evidence can complete a Run. Cancellation fences the Run. ClawWeb
requests a stop on the next synchronization or deadline. This does not prove
that the Bot has stopped or rolled back its files.

### mount_v1 runs

`mount_v1` is the host-driven RSI path. `MountRunLoopService` advances an
`ac_evolution_run` row through `pending` -> `strategy_running` -> `eval_queued`
-> `await_human_pr_approval` / `completed` / `failed` using `RunJournal`;
neither secrets nor outbound credential rules are stored in the row.
`MountRunDriver` stages OSS inputs, starts, polls and destroys the ARCA sandbox
and queues Poolab evaluation, while `MountRunCoordinator` maintains the
incremental task index, applies the three-mode Benchmark gate and rolling
baselines, and settles strategy and evaluation output. Credentials and
repository delivery stay on the host; the sandbox never holds provider keys.

Outputs are fail-closed: every referenced file must match its recorded SHA-256
inside the attempt prefix, and each `RepoPatch` must match the frozen base SHAs
and `RepoMutationScope` (`mount_outputs`). `DefaultBotExperienceExporter` writes
bounded read-only experience and Genome snapshots into the run input directory
before OSS upload, so a sandbox never queries production stores. Repository
delivery implements `RepoPRDeliveryProtocol` on the host; the delivery adapter,
not the sandbox, holds push and pull-request credentials. Covered by
`tests/community/contracts/test_mount_v1_e2e_driver.py`,
`test_evolution_baseline_and_coordinator.py` and
`test_evolution_task_index_and_mount_outputs.py`.
