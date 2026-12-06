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

- [Bot RSI 控制入口](bot-evolution-control.md)：复用系统登录与 Bot 权限、内部授权回执、独立 Evolution 执行和故障边界。
- [新 Bot RSI 手把手验收](bot-rsi-acceptance.zh-CN.md)：Local Skill 上传协作、三种 Binding、会话证据、人工授权与独立 Apply。
