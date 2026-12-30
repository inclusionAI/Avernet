# Offline candidate-only runs

A scoped SQL row owns a run and its single current stage. Submit freezes the active revision, binding, mutation scope and two immutable releases. Evaluate the parent first (the resulting observation motivates the patch), commit a candidate only, then evaluate that revision with the same case and seed. `improved` is not permission to promote. The optional meeting profile admits one additional digest pair and fixed model; it projects only the existing local meeting SKILL.md, records eight binary observations per revision, and compares their means only after all eight arrive. The Backend dispatcher owns outbound ARCA and optional model-service I/O; only the disposable remote sandbox loads plugins. The run domain has no sandbox client or plugin imports.

The shared Genome read checks Bot-scoped provenance, not receipt size. After reading the blob, these smoke profiles reject meeting trees over 128 KiB or selected SOUL.md / SKILL.md inputs over 16 KiB before dispatch. These limits apply to the smoke job, not to stored Bot content; Backend still holds the fetched bytes in memory.

After completion the current human Bot owner can bind one irreversible approve/reject decision to the exact run, candidate, parent and reason. SQL CAS records it independently of the sandbox deadline. Approval requires improvement and the still-admitted image pair; it reuses the persisted authorization ID on retries. Only Genome starts and settles the Apply. A saved approval alone is not proof of delivery; rejection never starts delivery.

## Mounted task index

Strategy snapshots carry the full task history. The SQL repository locks and
merges only the current run's attempts, retaining the last successful evidence
on a failed retry. Judge artifact paths are relative to the run's
`output/artifacts/` directory. Replaying an older snapshot must not prepend a
new run prefix to another run's evidence.

The [mounted control plane](control/README.md) owns strategy execution,
profile approval, evaluation feedback, round scheduling and service draft
delivery. It uses the injected publication upgrade port to request drafts and
the shared AgentSwarm provider to score conversations.

## Mounted Bot evaluation

For mounted submissions with host-held `bot_eval_cases`, the driver skips
repository freezing and hands the verified Genome patch digest to the host
at `eval_queued`. Cases stay out of the strategy job. The host supplies the
paired comparison through the usual evaluation output directory.
[`evaluate_isolated_pair`](baas_eval_env_runtime.py) provisions two environments
in sequence with different tags, binding IDs and sandbox IDs. Both revisions
are prepared before concurrent rollouts. Turns in a case continue the same session. Distinct cases and revisions never share one. Cleanup
runs in reverse order on success, failure and cancellation.
[Registered Bot evaluations](control/README.md#registered-bot-evaluations)
pin a benchmark and scoring rule for the entire pair.

The [mounted Bot runner](control/bot_evaluation.py) journals the comparison, `bot_eval_pair` and evidence digests before
writing the completion marker. The [loop](mount_loop.py) checks them against
the run, revisions and cases. PASS stops at `await_human_approval` with a
recommendation. Other verdicts mark the round `evaluation_blocked` and obey
configured retry limits. Review records a decision without applying a Genome
or delivering a PR. Follow-up Bot runs only receive feedback from their own lineage.

## Mounted RSI API

The [mounted control service](control/README.md) uses the run journal and
the same frozen submission format as the mounted loop. The operator-scoped
surface supports repository targets, reusable inputs and evaluation of an
existing candidate. The Bot-addressed image catalog retains its own immutable
version and membership rules.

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
  - agentclaw.community.core.agentswarm.domain.models
  - agentclaw.community.core.agentswarm.runtime.security
  - agentclaw.community.core.bot_collaborator.models
  - agentclaw.community.core.bot_collaborator.protocols
  - agentclaw.community.core.bot_management.addressing
  - agentclaw.community.core.bot_management.errors
  - agentclaw.community.core.bot_management.owner_handoff.contracts
  - agentclaw.community.core.bot_management.owner_handoff.guard
  - agentclaw.community.core.service_bot.errors
  - agentclaw.community.core.service_bot.repository.models
  - agentclaw.community.core.workspace.skill_sync
  - agentclaw.community.plugin_api.agentswarm.llm
  - agentclaw.community.core.bot_chat.log_database
  - agentclaw.community.core.bot_management.manifest_seam
  - agentclaw.community.core.task_queue.types
  - agentclaw.community.core.workspace.protected_entries
  - agentclaw.community.kernel.lifecycle
  - agentclaw.community.log
  - agentclaw.community.plugin_api.agentswarm.bot
  - agentclaw.community.plugin_api.object_storage
  - agentclaw.community.core.apply_engine
  - agentclaw.community.core.base
  - agentclaw.community.core.content_store
  - agentclaw.community.core.bot_genome
  - agentclaw.community.core.evolution_bindings
  - agentclaw.community.core.repository
  - agentclaw.community.utils.avernet_tenant
```

### Change impact

A state transition consumes the current random fence. Hard expiry, cancellation or ambiguous external writes never requeue a dispatched attempt. A crash between registry commit and SQL completion may leave an unreferenced candidate (never an active ref); reconcile by run ID before a new submission. Keep [the deployment and acceptance guide](../../../../../../../docs/specs/2026-12-03-evolution-backend-control/preflight.md) in sync with the wire and persistence contracts.

### Optional simulator delegation

A single Bot uses `smoke_entity` and `smoke_bot`. In pre/dev, deployments with
`allow_all_bots_in_smoke_env` may instead set `smoke_bots` to a list of those
address pairs. Ordinary and delegated runs share the configured dispatch scopes.
Delegation requires the current owner and an exact address match.
The registered release supplies the image digest. Submit freezes the Bot's
business space and dispatch checks it again together with the owner and digest.
A missing business space prevents delegation. Ordinary profiles retain their
existing image admission checks.
Backend checks the configured pair, profile, engine, image and registered
parameter schema before freezing the assignment. A deployment can change the
permitted strategy without editing the run service. No plugin image runs in
Backend. The target Bot can change immediately, without a Genome candidate or
promotion. Check for drift before using image strategies on the same Bot.

The simulator launches a disposable strategy container to submit a task with
a deterministic ID. The trusted dispatcher derives that ID from the frozen
assignment before launch. The service checks the receipt against that ID and
persists the association once. Early callbacks must wait and cannot bind a task.
After the container exits, the Run remains running.
ClawWeb waits for Backend to confirm the task ID before starting the Bot.
ClawWeb signs the Run ID, newline and exact JSON bytes with HMAC-SHA256
using a callback key derived from the service grant key (HMAC-SHA256 with
the UTF-8 label `rsi-callback-v1`). Only the hex signature is sent in
`X-RSI-Callback`. Both peers must use the same protocol.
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

Run state scans are narrow: `RunJournal.list_states(scope, states, size=20)`
expires overdue rows and filters by state in SQL, newest first (served by the
existing `idx_evolution_run_ready(scope, state, created)` when no count is
needed). Driver `reap_failed` reads failed/expired/cancelled, `cancel_pending`
reads running; mount-loop step probes read running then queued, and re-read the
recent any-state window only when claiming. The `/runs` HTTP page contract is
unchanged.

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

Host-routed strategy agents use `output/agent/N.request.json` and
`N.response.json` with optional attachments staged under fixed slot paths and
described only by file name, size and SHA-256; no storage key, workspace access
or repository write crosses into the request. The [RSI execution SDK](../../../../../../evolution/README.md)
defines the protocol, the default 32-call budget (1-64), the 96,000-byte
request/reply limit and attachment packing (at most 1,024 UTF-8 sources and
96 MiB total; over five files keep the four largest plus `evidence-index.txt`).
For host-held `bot_eval_cases`, the driver skips repository freezing at
`eval_queued` and hands the verified Genome patch digest to the host; see
[Mounted Bot evaluation](#mounted-bot-evaluation).
