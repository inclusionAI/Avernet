# AgentEvolve web workspace

This app assembles the public AgentEvolve web/server packages. Historical
`clawweb` paths are retained for compatibility. Start with the repository's
[AgentEvolve guide](../../../docs/agent-evolve.md) for setup, configuration,
launching, and product boundaries.

## Source and verification

- `public/modules/workflow`: workflow APIs, persistence, and web UI.
- `public/shared`: shared server/web contracts and infrastructure.
- `public/app` and other `public/modules` packages: app composition and features.
- [CI and local validation](scripts/ci/README.md): public dependency installation,
  package build/check, and test entry points. Package exports normally use `dist`;
  the timeout policy documents a source-only server regression command.

- [Context compression observability and controlled experiments](public/modules/workflow/docs/compression-observability.md): run-level evidence, workflow-level aggregation, the global online dashboard, the standalone offline experiment viewer, the opt-in launch API, and the independent Worker lease/execution contract.

- [Diagnosis scope and recovery configuration](public/modules/clawinsight/docs/bot-diagnosis-recovery-config.md) covers [choosing the hourly worker environment](public/modules/clawinsight/docs/bot-diagnosis-recovery-config.md#hourly-reconciliation-and-per-shard-diagnosis-scope), supported Bot types and the shared production roster API on pre-production and production hosts.
- [Diagnosis actions and automatic recovery](public/modules/clawinsight/docs/monitoring-diagnosis-actions-v4.md): incomplete tasks, fault labels and alert decisions.

## Workflow safety

- [AIStudio training watches](public/modules/workflow/docs/aistudio-train-watch-contract.md): browser diagnostics, due-query caching and write visibility.

- [Instance-linked workflow launches](public/modules/workflow/docs/workflow-access.md#instance-linked-fixed-version-rollout-foundation): version selection, schema prerequisites, cutover and rollback.
- [Signed scheduler API](public/modules/workflow/docs/scheduled-triggers-internal-contract.md): occurrence times and concurrency checks.

- [Discard an unpublished draft](public/modules/workflow/docs/workflow-access.md#discarding-an-unpublished-database-draft): management deletes the database draft and its configuration, retaining the Git Pack and protecting releases and runtime references.

- [Run overview statistics](public/modules/workflow/docs/workflow-access.md#run-overview-statistics): which runs contribute to status counts, trends and node health for a Bot-scoped reader.

- [Verified browser Run actions](public/modules/workflow/docs/run-actions.md): exact-run capabilities, analysis, diagnosis adapter expectations, recovery/approval/delete authority and native CSRF compatibility.

- [HTTP callback subscriptions](public/modules/workflow/docs/http-callback-notifications.md): configure workflow and platform lifecycle subscriptions, including opt-in workflow cancellation, without changing existing defaults.
- [Independent notification nodes](public/modules/workflow/docs/notification-node.md): configurable message content and people/groups, with read-only saved business records in the existing run/DingTalk views and detail route; no approval or human wait.
- [Notification host/schema integration](public/modules/workflow/docs/notification-integration.md): trusted router assembly, additive Web migration170 (separate runtime ledger), managed SQL artifacts, and acceptance gaps.
- [DingTalk notification evidence](public/modules/workflow/docs/dingtalk-notifications.md): run-level and approval-node send/response history, read queries, and confirmed idempotent resends; existing run-log archive remains unchanged; independent business notification tables are covered by the integration guide.

- [Terminal callback compensation](public/modules/workflow/docs/callback-compensation.md): administrator-only notification recovery in the native ClawWeb run overview for terminal runs: time ranges recover missing terminal-event logs, while explicit run IDs allow deliberate resend despite existing logs, reusing existing callback URL/signing configuration and callback logs; progress is page-local, with no new tables.
- [Abnormal workflow runs](public/modules/workflow/docs/abnormal-runs-contract.md): permission-scoped, read-only detection of long-running node attempts and long-running flows with zero active nodes; no schema change or automated action.
- [Workflow run recovery](public/modules/workflow/docs/run-recovery.md): single-run and administrator-only bulk recovery. Opted-in OpenClaw hosts send both full reruns and failed-node retries in new conversations on the original Bot. OpenClaw hosts preview a sample and send the selected range in pages without batch storage; a queue or message receipt is not an execution result, and unavailable hosts can offer read-only previews.
- [Approval result polling](public/modules/workflow/docs/approval-ready-rollout.md): application-maintained index, first rollout, configuration switch and rollback.
- [Approval consumption contract](public/modules/workflow/docs/approval-consumption-contract.md): terminal-run polling exclusion, durable approval acknowledgments, and schema-first rollout.
- [Workflow timeout write policy](docs/workflow-timeout-write-policy.md): the executor decides
  when a run times out; Clawweb fences the database write and notifies the
  terminal observer only on first settlement. First pause/isolate faulty old
  writers, then deploy server/schema, upgrade and validate Mind and legacy
  TaskGuard, and only then restore writes. This version removes the old 4505
  checks: without isolation, do not release it independently. Nginx emergency
  filtering remains off by default; no runtime feature flag is introduced.
- [Node result-save dispatch and failure](public/modules/workflow/docs/node-result-save-block-contract.md): authenticated dispatch registration and atomic exact-node/flow failure for an unconfirmed result save; no node redispatch.
- [Audited manual retry v2](public/modules/workflow/docs/audited-retry-contract.md): the disabled admission, durable audit upload, and fenced target-node write contracts, covered legacy writes, and manual database preflight.
- [Rolling-release safety](docs/rolling-release-safety.md): static asset delivery
  and shutdown behavior; not a timeout authorization policy.
