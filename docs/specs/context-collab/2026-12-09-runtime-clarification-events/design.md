# Product Runtime 需求确认事件设计

## 代码背景
HTTP ingress 当前固定解析 `ProgressEvent`，`RolloutEngine.report_internal()` 随后进入普通进度路径并调用验收与 `apply_progress()`。Runtime 已有 append-only `ac_context_collab_event`，Stage 原路由存于 `StageRecord.route`。Todo 由 `TodoProductStateSyncService` 查询 Runtime 后投影。

## Context Findings Gate
- Existing related modules/designs found: progress ingress、RolloutEngine、Runtime event writer/repository、Stage review、Todo state sync、互动时间线。
- Relationship to requested design: extend。
- Existing model/API/table/job/config/test references: `ProgressEvent`、`ContextCollabEventModel`、`StageRecord.route`、`TodoProductStateSyncService`。
- Gaps versus requested capability: 无 clarification DTO、事实 repository、Session 写端口和 projection query。
- Compatibility risks: 错误扩展 legacy DTO/enum、误入普通 progress、clarification 被普通审核接口处理、结果投递前关闭、Todo 元数据残留。
- Architecture constraints discovered: Runtime 事实归 context-collab；Todo 只做投影；状态写入遵循 repository/CAS。
- Questions raised by code inspection: 无需新增人决策。
- Is it safe to finalize design now: yes，边界已由用户确认且代码证据支持扩展。

## 领域模型理解
| Requested concept | Existing related concept | Evidence | Overlap | Decision | Rationale |
|---|---|---|---|---|---|
| clarification event | Runtime append-only event | `ContextCollabEventModel` | medium | extend | 事实生命周期适合事件表 |
| clarification waiting state | Stage `RUNNING` + open clarification fact | rollout contracts | medium | reuse fact projection | Stage 状态不变，由 clarification 事实驱动 Todo 投影 |
| original session route | `StageRecord.route` | rollout contracts | high | reuse | REQUIRED 时冻结，RESULT 不信任 callback route |
| Todo confirmation state | Todo projection metadata | state sync + Todo columns | medium | extend | 保持 Runtime 为真相源 |

## 推荐方案
1. 新建严格 `ClarificationRequiredEvent` / `ClarificationResultEvent` 和 `parse_rollout_event()`；`EventTypeEnum` 仅新增 `CLARIFICATION_REQUIRED` 成员，既有成员、`ProgressEvent` 精确字段和旧事件链路不变。
2. `report_internal()` 按 DTO 分发：legacy 原路返回；clarification 进入独立 handler，绝不调用普通 `report()`、acceptance verify 或 `apply_progress()`。
3. 复用 Runtime repository/event writer，在同一事务中写 receipt/required/result/closed facts并查询 active clarification；事件表 JSON payload 独立版本化。
4. REQUIRED 校验 Stage 为 `RUNNING`、存在 route，并校验 `todo_id` 存在且绑定到当前 Product Collet；通过后生成 `event_ref`，冻结 route，原子写 required fact；Stage 保持 `RUNNING`。同一 request 重放返回同一 ref，同一 Stage 拒绝第二个 open clarification。不存在的 Todo 或跨 Collet 的 Todo 在写入任何事实前被拒绝。
5. RESULT 校验引用与 Stage，先幂等写 result fact，再通过 provider-routed Session delivery 向冻结 route 发送稳定 message ID；成功后原子追加 closed fact，Stage 保持 `RUNNING`，失败保持 open。
6. clarification fact 不进入 Stage 状态机；open clarification 期间新的 `RUN_FINISHED` / `ACCEPTANCE_*` 进度事件返回 409，Stage 保持 `RUNNING`，`RUN_FAILED` 仍可作为执行事实落地。普通 `approve_stage_review()` 行为不受 open clarification 影响，普通审核流程不变。
7. Product 查询增加独立 clarification projection，不污染 legacy rollout DTO；Todo sync 在 `RUNNING`/`REVIEWING` Stage 上查询 open clarification，并将其投影为 `pending_action` + `requirement_confirmation` 元数据。
8. 时间线仅在存在 facts 时追加 request/result 项；前端只对 `requirement_confirmation` 使用“需求确认中”。

## 状态与时序
### REQUIRED
```text
HTTP ingress
  → parse_rollout_event
  → RolloutEngine clarification-required handler
  → validate RUNNING Stage + bound route + Todo bound to this Collet
  → persist required fact + receipt
  → Stage stays RUNNING
  → TodoProductStateSyncService (existing async path)
  → Todo pending_action + requirement_confirmation
```

### RESULT
```text
HTTP ingress
  → parse_rollout_event
  → RolloutEngine clarification-result handler
  → validate clarification_ref + Stage + open state
  → persist result fact
  → deliver to frozen original Session using stable message_id
  → on success: persist closed fact; Stage stays RUNNING
  → on failure: keep clarification open; Stage stays RUNNING
  → TodoProductStateSyncService projects the resulting Stage state
```

## 接口与数据变更
- HTTP path 不变，请求 event union 扩展。
- 事件 payload schema 独立版本化；event kind 使用 `product_runtime.clarification.required/result/closed`。
- required payload 保存 `event_ref`、request、question/context 和完整 route snapshot。
- result payload 保存 `clarification_ref`、result、conclusion、participants、confirmed_at。
- closed payload保存稳定 message ID。
- 不增加数据库列/迁移。

## 权限与安全
仅 trusted internal ingress；actor 从已持久化 owner 派生。RESULT 忽略外部 Session 信息。unsupported route provider 显式失败，不伪造投递成功。

## 兼容性
legacy `ProgressEvent` dataclass 字段、既有 enum 成员、处理路径及响应精确保持（仅新增 `CLARIFICATION_REQUIRED` 成员）。普通 `REVIEWING` 继续由原审核流程处理。无 clarification facts 时所有新增查询返回空，旧 Todo/时间线/前端不变。

## 性能与稳定性
按 scope + stage/event kind 查询。request receipt 与稳定 message ID 防止重复；投递失败不关闭。close 与 Stage 恢复在同一 repository/CAS 保存中完成。

## 灰度/发布/回滚
无 DDL。回滚代码后新增 event rows 仍是旧 reader 可忽略的 append-only 数据；存在 open clarification 的 Stage 仍为 `RUNNING`，旧版本可继续运行，待确认事实由新版本读取。

## 测试策略
parser 精确契约；repository 幂等/配对；engine REQUIRED/RESULT 状态及失败重试；普通审核隔离；Todo projection precedence/clear；timeline/frontend 差异化；旧套件回归。

## 验收点设计覆盖矩阵
| AC ID | Blocking | Design answer | Design ref | Code/data/API impact | Verification plan | Status |
|---|---|---|---|---|---|---|
| AC-001 | yes | 独立 DTO + parser，`EventTypeEnum` 仅新增 `CLARIFICATION_REQUIRED`，legacy 字段不变 | 推荐方案 1 | protocol/http | unit contract | implemented |
| AC-002 | yes | event_ref + route snapshot + receipt + one-open invariant | 推荐方案 3-4 | event repository | repository/engine tests | designed |
| AC-003 | yes | 独立 handler，REQUIRED 保持 Stage `RUNNING` | 推荐方案 2,4 | engine/repository | state + spy tests | designed |
| AC-004 | yes | open clarification 事实投影 + active metadata | 推荐方案 7 | sync/repository | service tests | designed |
| AC-005 | yes | 独立 clarification projection/timeline | 推荐方案 7-8 | query/timeline/UI | API/UI tests | designed |
| AC-006 | yes | repository pairing + stored route | 推荐方案 5 | engine/repository | invalid-ref tests | designed |
| AC-007 | yes | result→delivery→closed，Stage 保持 `RUNNING`，失败保持 open | 推荐方案 5 | repository/delivery | retry tests | designed |
| AC-008 | yes | 普通 review approval 行为不受 open clarification 影响；进度/验收事件由 clarification open 状态隔离 | 推荐方案 6 | review/progress engine | isolation regression tests | designed |
| AC-009 | yes | legacy 路径原样保留 | 兼容性 | all | regression tests | designed |
| AC-010 | yes | 空 facts 不改变输出 | 兼容性 | sync/timeline/UI | regression tests | designed |
