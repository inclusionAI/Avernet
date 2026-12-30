# BCS change specifications

Record the intent, scope, decisions, implementation plan, verification and actual delivery evidence for a specific change here. Link the owning contracts, ADRs and reusable knowledge from the [app entry](../README.md). Preserve existing spec paths and identify a proposal or historical record by its actual status.

Do not copy complete current contracts or private session records here. A completed task is not proof of integration or deployment. An existing spec explicitly referenced as a contract keeps that authority until a reviewed replacement is adopted.

When a change yields verified reusable knowledge, update its owning documentation and navigation; retain the task-specific evidence in the spec. Follow the [repository knowledge standard](../../../docs/agents/knowledge-standard.md).

## Existing change records

- [2026-12-19 BCN Worker 会话唤醒与后台扫描解耦](2026-12-19-worker-session-wake-decoupling/spec.md) — 按 SID 合并接管，每个 Runtime 最多并发 16 个定向冷唤醒，真实负载及部署待验证。

- [Direct A2A implementation amendment](2026-11-26-distributed-runner-spi/implementation.md) — SPEC #4469 delivery scope for PR #4509; production authorization remains deferred under #4544.

- [Retained membership](2026-11-20-retained-membership-lease/spec.md) — CAS termination, 30-day default retention and the [opt-in daily refresh amendment](2026-11-20-retained-membership-lease/spec.md#daily-refresh-amendment-2026-12-25).

These entries are task-specific records. Inspect their individual status, evidence and target version; their presence does not establish current authority or deployment. Explicitly adopted contracts retain their authority until replaced.

- [BCS code cleanup design](2026-11-23-bcs-code-cleanup/spec.md) and [implementation plan](2026-11-23-bcs-code-cleanup/plan.md) — behavior-preserving refactor; implemented on `codex/bcs-code-cleanup-design`; Manifest cluster deferred.
- [2026-11-15-distributed-contracts](2026-11-15-distributed-contracts/spec.md) — declarations and ordered tasks; no runtime implementation
- [2026-11-17-worker-coordination](2026-11-17-worker-coordination/spec.md) — proposed heartbeat, shard ownership, failover and graceful handoff specification; documentation only
- [2026-11-17-gateway-a2a-inbound](2026-11-17-gateway-a2a-inbound/spec.md) — Gateway inbound A2A server: spec, store mapping, plan, tasks and as-built notes; not wired into a binary
- [2026-11-18-worker-runtime-phase1](2026-11-18-worker-runtime-phase1/spec.md) — proposed generic Worker execution, recovery, output and provider acceptance; documentation only
- [2026-11-26-distributed-runner-spi](2026-11-26-distributed-runner-spi/spec.md) — proposed distributed multi-mode Runner API/SPI and Direct A2A / StateMachine migration specification; documentation only
- [2026-11-17-connector-runtime](2026-11-17-connector-runtime/spec.md) — Connector engine, store providers and A2A adapter implemented; not wired into the binary; see [validation](2026-11-17-connector-runtime/validation.md)
- [2026-12-02-connector-peer-split](2026-12-02-connector-peer-split/spec.md) — role-neutral peer port, shared peer client and a Connector-owned peer HTTP adapter; names and crate locations only, no wire change

- [2026-08-20-bot-task-modes](2026-08-20-bot-task-modes/)
- [2026-09-09-group-context-api](2026-09-09-group-context-api/)
- [2026-09-15-eventing-idle-polling](2026-09-15-eventing-idle-polling/)
- [2026-09-16-create-group-no-session](2026-09-16-create-group-no-session/)
- [2026-09-16-read-only-session-list](2026-09-16-read-only-session-list/)
- [2026-09-16-task-message-queue](2026-09-16-task-message-queue/)
- [2026-09-17-bot-ws-v3-unified-run-events](2026-09-17-bot-ws-v3-unified-run-events/)
- [2026-09-17-sse-message-timestamp](2026-09-17-sse-message-timestamp/)
- [2026-09-20-bot-webhook-endpoints](2026-09-20-bot-webhook-endpoints/)
- [2026-09-20-direct-a2a-message-queue](2026-09-20-direct-a2a-message-queue/)
- [2026-09-20-provider-token-registration](2026-09-20-provider-token-registration/)
- [2026-09-21-nested-fixed-loops](2026-09-21-nested-fixed-loops/)
- [2026-09-21-state-machine-message-history](2026-09-21-state-machine-message-history/)
- [2026-09-22-bot-self-lookup](2026-09-22-bot-self-lookup/)
- [2026-09-22-manager-worker-status-notifications](2026-09-22-manager-worker-status-notifications/)
- [2026-09-23-collaboration-definition-preview](2026-09-23-collaboration-definition-preview/)
- [2026-09-24-collaboration-definition-draft](2026-09-24-collaboration-definition-draft/)
- [2026-10-09-group-driver-metadata](2026-10-09-group-driver-metadata/)
- [2026-10-09-provider-slug](2026-10-09-provider-slug/)
- [2026-10-13-provider-collaboration-scope](2026-10-13-provider-collaboration-scope/)
- [2026-10-14-state-machine-result-queue-admission](2026-10-14-state-machine-result-queue-admission/)
- [2026-10-19-bridge-background-finalization](2026-10-19-bridge-background-finalization/)
- [2026-10-22-collaboration-draft-group-launch](2026-10-22-collaboration-draft-group-launch/)
- [2026-10-27-human-self-friend-auth](2026-10-27-human-self-friend-auth/)
- [2026-10-27-retire-service-session-policies](2026-10-27-retire-service-session-policies/)
- [2026-10-30-caller-relay-orchestration-nodes](2026-10-30-caller-relay-orchestration-nodes/)
- [2026-11-05-split-large-rust-files](2026-11-05-split-large-rust-files/)
- [2026-11-06-provider-initial-managers](2026-11-06-provider-initial-managers/)
- [20260724-mock-model-server-mvp](20260724-mock-model-server-mvp/)

- [2026-11-11-edge-friend-cutover](2026-11-11-edge-friend-cutover/spec.md)
- [2026-11-11-legacy-friend-cutover-fixes](2026-11-11-legacy-friend-cutover-fixes/spec.md)
- [2026-12-07 BCS 旧 Friendship 链路退役](2026-12-07-retire-legacy-friendship/spec.md) 和[实施计划](2026-12-07-retire-legacy-friendship/plan.md) — 移除旧 V1 API、旧好友实现和存储，收敛到边权限；未实施。

- [2026-11-12-bcs-large-file-split](2026-11-12-bcs-large-file-split/)（draft）：[spec](2026-11-12-bcs-large-file-split/spec.md)、[plan](2026-11-12-bcs-large-file-split/plan.md)。
- [2026-11-13 AgentCard Fuse synchronization (proposed)](2026-11-13-agentcard-fuse-sync/spec.md)

- [2026-11-19 Configured Agent/Group catalog labels](2026-11-19-configured-catalog-labels/README.md) — local implementation tested; public publication, native database and deployment acceptance remain gated.
- [Gateway/Worker admission and output integration](2026-11-19-gateway-worker-admission/plan.md): A2A conversion and A03/A04/A05 implementation.
- [2026-11-29 Worker-owned Dispatch pool](2026-11-29-worker-owned-dispatch-pool/spec.md) — Agent authorization no longer carries a pool; the Worker fixes each Dispatch's pool.
- [2026-12-10 AgentCard 自动加入 BCS 自身 A2A 地址](2026-12-10-a2a-bcs-published-interface/spec.md) — 已实施（宿主侧验证待做）；按环境配置的 BCS 接口写入 `agent_card` 并同步 BCSFuse；启用依赖后续的客户端跳过自身地址。
- [2026-12-16 允许 Bot 在公开群中使用，保留好友审批](2026-12-16-public-group-bot-usage/spec.md)、[实施计划](2026-12-16-public-group-bot-usage/plan.md) 和[验收记录](2026-12-16-public-group-bot-usage/verification.md) — 本地实现并通过本地验收（BCS HTTP/SQLite/Memory、Gateway、Frontend）。Owner 通过独立 `/policy` 接口管理 `bot_policy`，不改 `mine`。以 `visibility == "public"` 初始化，后续公开群资格只看 `allow_public_workflow_usage`，不追溯已有群或会话。MySQL 专项门禁、真实 Gateway/Frontend 联调和兼容回退演练未验证；未合并、未部署。
