# Backend flows

## Record

Record complex Backend-local flows and link their owning contracts, tests and cross-app flows.

## Do not record

Do not duplicate domain boundaries or store unverified incidents.

Use the [repository knowledge standard](../../../../docs/agents/knowledge-standard.md) and link existing authoritative sources.

Current entry: [Bot manager synchronization](bot-manager-sync.md). For the
Todo product lifecycle across both persistence sides and the scheduler,
acceptance and interaction rules, see the authoritative
[Todo workbench](../../src/agentclaw/community/core/task/todos/README.md).
For runtime selection across components, see
[Backend runtime targeting](../../../../docs/flows/backend-runtime-targeting.md).

For the wider inventory of existing app documentation and domain context, see the [existing knowledge catalog](../agents/existing-knowledge.md). Check each entry's status and target version.

- [Bot RSI 控制入口](bot-evolution-control.md)：Backend 管理生命周期，ARCA 沙箱执行两类插件。
- [测试 Bot 验收](bot-rsi-acceptance.zh-CN.md)：persona 与 meeting 候选、证据和 active 核对。
