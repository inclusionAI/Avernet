# Product Runtime 需求确认事件

## 概述
在保持现有进度协议严格兼容的前提下，为运行中的 Stage 增加可配对、可重试的需求确认事实，并通过既有 Context Collab → Todo 投影链路展示“需求确认中”。

## 需求列表
### REQ-1: 严格的新事件协议
- AC-001: 新事件有独立严格 DTO 和统一 parser；旧 `ProgressEvent` 精确字段及既有枚举不变，未知类型仍拒绝。
- 场景: 当旧客户端上报既有事件时，行为和响应不变；当上报未知 type 时，校验失败。

### REQ-2: 发起需求确认
- AC-002: REQUIRED 校验当前 Todo、Stage 和已绑定 Session，按 `request_id` 幂等生成并持久化 `evt_<uuid>`、问题、上下文和不可变原 Session route；同一 Stage 同时只允许一个 open clarification。
- AC-003: REQUIRED 不执行 acceptance verify / `apply_progress()`，而是通过 clarification 专用处理将 Stage 从 `RUNNING` 切换为 `REVIEWING`。
- 场景: 同一请求重放返回同一 event_ref，不产生重复事实；Todo 后续由既有同步任务投影为 `pending_action`。

### REQ-3: 投影确认中状态
- AC-004: clarification 导致的 `REVIEWING` 由 Todo 同步投影为 `pending_action`，并补充 `pending_action_kind=requirement_confirmation`、`state_reason=需求确认中`；关闭并恢复 `RUNNING` 后恢复普通投影。
- AC-008: clarification `REVIEWING` 必须与普通人工验收 `REVIEWING` 可区分，`approve_stage_review()` 不得审批或关闭 open clarification。
- 场景: 平台明确展示需求确认正在进行，平台互动仍可用；普通人工验收行为保持不变。

### REQ-4: 接收并回传确认结果
- AC-005: 问题和结果按 `clarification_ref` 配对并进入详情/时间线。
- AC-006: RESULT 拒绝不存在、跨 Stage 或已关闭引用，且忽略 callback Session，使用 REQUIRED 冻结 route。
- AC-007: RESULT 先幂等持久化结果，再通过既有 `RolloutExecutionPort` 以稳定 `message_id=clarification:<ref>:result` 恢复冻结的原 Session；必须取得并持久化同 Session 的新 provider run route，之后才关闭 clarification 并将 Stage 从 `REVIEWING` 恢复为 `RUNNING`。投递失败则保持 open/`REVIEWING` 以便重试。
- 场景: 首次投递失败后重试时结果事实不重复，成功后 Todo 由同步任务恢复为 `in_progress`。

### REQ-5: 向后兼容
- AC-009: 所有旧事件处理、生命周期、校验和响应不受影响；clarification 不进入普通验收和 `apply_progress()` 流程。
- AC-010: 没有 clarification facts 时，Todo 投影、时间线和前端展示不变。

## 约束
- 可信内部 ingress；不接受 body 中的 actor/tenant 身份声明。
- 事实存入 `ac_context_collab_event`；不新增 Todo 真相源。
- Runtime handler 不直接修改 Todo。
- 本系统不调用外部拉群/确认系统，只接收 REQUIRED/RESULT。
- 旧响应不添加仅为 null 的字段。

## 需求就绪度
10/10：事件语义、状态流转、幂等、配对、投递顺序、审核隔离和兼容边界均已明确。

## 验收对齐检查
AC-001..AC-010 均与已确认需求一致。

## 变更记录
- 2026-12-09：初版。
- 2026-12-09：修正为 REQUIRED `RUNNING → REVIEWING`、RESULT 成功 `REVIEWING → RUNNING`，并移除外部确认 dispatch。
