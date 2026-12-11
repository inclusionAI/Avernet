# Product Runtime 需求确认事件

## 背景
需求澄清阶段可能需要外部人工确认。Runtime 需要记录“正在确认什么”，以 clarification 事实驱动 Todo 投影为待处理状态；外部确认完成后，再将结果可靠地投递回原执行 Session。Stage 始终保持 `RUNNING`。

## 问题定义
现有 Product Runtime ingress 只接受四类 `ProgressEvent`，所有事件均进入普通进度处理，无法表达“需求确认中”事实和“确认结果回传”，也无法将该场景与普通人工验收区分。

## 目标
- 新增 `CLARIFICATION_REQUIRED` 与 `CLARIFICATION_RESULT` 两类严格事件。
- REQUIRED 保存确认问题和原 Session 路由，Stage 保持 `RUNNING`。
- Todo 继续只通过既有状态同步任务，从 Context Collab 投影为 `pending_action`；clarification 场景补充“需求确认中”语义。
- RESULT 只投递到 REQUIRED 时冻结的原 Session；投递成功后关闭确认项，Stage 保持 `RUNNING`。
- clarification 不进入人工验收状态机，与普通 `REVIEWING` 审核隔离。
- 旧事件、旧状态流转和旧展示完全兼容。

## 用户/角色
- Product Runtime 客户端：上报需要确认的问题及外部确认结果。
- Todo 使用者：看到“需求确认中”、确认问题和结果，平台互动能力保持可用。
- 原执行 Bot Session：收到确认后的结果并继续工作。

## 范围
- 新事件 DTO、解析和可信 ingress 分发。
- append-only clarification facts、幂等和配对查询。
- clarification 专用处理与普通审核隔离，不改变 Stage 状态。
- 原 Session 结果投递端口。
- Todo 状态语义投影、互动时间线及前端差异化展示。

## 非范围
- 不由本系统调用外部拉群/确认系统；外部流程自行完成后上报 RESULT。
- 不新增 Todo 事实表或新的 Runtime 生命周期枚举。
- 不改变四类既有 `ProgressEvent` 字段和枚举。
- 不由 Runtime handler 直接更新 Todo。
- 不改变无 clarification 事实时的旧接口响应与展示。

## Open Questions
无阻塞问题。

## AI Assumptions
`StageRecord.route` 是原 Session 路由的唯一可信来源；`clarification_ref` 必须引用 REQUIRED 生成的 `event_ref`。

## Decision Log
- 复用 `ac_context_collab_event` 存储事实，不新增业务表。
- Todo 仅由既有同步任务投影，不由事件 handler 直接更新。
- REQUIRED/RESULT 均保持 Stage `RUNNING`；Todo 由 open clarification 事实投影。
- 结果先落库，再投递，投递成功后追加 closed fact。
- 本系统不触发外部确认流程。

## 变更记录
- 2026-12-09：根据已确认需求建立实现基线。
- 2026-12-09：对齐最终状态流转和边界，移除外部确认 dispatch 设计。
