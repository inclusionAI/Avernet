# Product Runtime 需求确认事件设计

## 代码背景
HTTP ingress 当前固定解析 `ProgressEvent`，`RolloutEngine.report_internal()` 随后进入普通进度路径并调用验收与 `apply_progress()`。Runtime 已有 append-only `ac_context_collab_event`，Stage 原路由存于 `StageRecord.route`。Todo 由 `TodoProductStateSyncService` 查询 Runtime 后投影。

## Context Findings Gate
- Existing related modules/designs found: progress ingress、RolloutEngine、Runtime event writer/repository、Stage review、Todo state sync、互动时间线。
- Relationship to requested design: extend。
- Existing model/API/table/job/config/test references: `ProgressEvent`、`ContextCollabEventModel`、`StageRecord.route`、`TodoProductStateSyncService`。
- Gaps versus requested capability: 无 clarification DTO、事实 repository、既有执行端口的 Session 恢复操作和 projection query。
- Compatibility risks: 错误扩展 legacy DTO/enum、误入普通 progress、clarification 被普通审核接口处理、结果投递前关闭、Todo 元数据残留。
- Architecture constraints discovered: Runtime 事实归 context-collab；Todo 只做投影；状态写入遵循 repository/CAS。
- Questions raised by code inspection: 无需新增人决策。
- Is it safe to finalize design now: yes，边界已由用户确认且代码证据支持扩展。

## 领域模型理解
| Requested concept | Existing related concept | Evidence | Overlap | Decision | Rationale |
|---|---|---|---|---|---|
| clarification event | Runtime append-only event | `ContextCollabEventModel` | medium | extend | 事实生命周期适合事件表 |
| clarification waiting state | Stage `REVIEWING` | rollout contracts | medium | reuse with discriminator | 复用 Todo 既有状态投影，同时与普通审核隔离 |
| original session route | `StageRecord.route` | rollout contracts | high | reuse | REQUIRED 时冻结，RESULT 不信任 callback route |
| Todo confirmation state | Todo projection metadata | state sync + Todo columns | medium | extend | 保持 Runtime 为真相源 |

## 推荐方案
1. 新建严格 `ClarificationRequiredEvent` / `ClarificationResultEvent` 和 `parse_rollout_event()`；不改 `EventTypeEnum`。
2. `report_internal()` 按 DTO 分发：legacy 原路返回；clarification 进入独立 handler，绝不调用普通 `report()`、acceptance verify 或 `apply_progress()`。
3. 复用 Runtime repository/event writer，在同一事务中写 receipt/required/result/closed facts并查询 active clarification；事件表 JSON payload 独立版本化。
4. REQUIRED 校验 Stage 为 `RUNNING` 且存在 route，生成 `event_ref`，冻结 route，原子写 required fact并将 Stage 切为 `REVIEWING`。同一 request 重放返回同一 ref，同一 Stage 拒绝第二个 open clarification。
5. RESULT 校验引用与 Stage，先幂等写 result fact，再通过既有 `RolloutExecutionPort.resume()` 向冻结 route 发送稳定 message ID并取得同 Session 的新 run route；成功后原子持久化新 route、追加 closed fact并将 Stage 从 `REVIEWING` 恢复为 `RUNNING`，失败保持 open/`REVIEWING`。
6. clarification fact 是 `REVIEWING` 的 discriminator；普通 `approve_stage_review()` 在存在 open clarification 时拒绝处理，普通审核流程不变。
7. Product 查询增加独立 clarification projection，不污染 legacy rollout DTO；Todo sync 继续根据 Stage 状态投影主状态，仅在 open clarification 时补充 `requirement_confirmation` 元数据。
8. 时间线仅在存在 facts 时追加 request/result 项；前端只对 `requirement_confirmation` 使用“需求确认中”。

## 状态与时序
### REQUIRED
```text
HTTP ingress
  → parse_rollout_event
  → RolloutEngine clarification-required handler
  → validate RUNNING Stage + bound route
  → persist required fact + receipt
  → Stage RUNNING → REVIEWING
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
  → RolloutExecutionPort.resume frozen original Session using stable message_id
  → receive and persist the new run route
  → on success: persist closed fact + Stage REVIEWING → RUNNING
  → on failure: keep clarification open and Stage REVIEWING
  → TodoProductStateSyncService projects the resulting Stage state
```

## 接口与数据变更
- HTTP path 不变，请求 event union 扩展。
- 事件 payload schema 独立版本化；event kind 使用 `product_runtime.clarification.required/result/closed`。
- required payload 保存 `event_ref`、request、question/context 和完整 route snapshot。
- result payload 保存 `clarification_ref`、result、conclusion、participants、confirmed_at。
- closed payload保存稳定 message ID；同一事务追加 `product_runtime.stage.resumed` route audit，记录原 Session 的新 provider run。
- 不增加数据库列/迁移。

## 权限与安全
仅 trusted internal ingress；actor 从已持久化 owner 派生。RESULT 忽略外部 Session 信息。unsupported route provider 显式失败，不伪造投递成功。

## 兼容性
legacy `ProgressEvent` dataclass 字段、enum、处理路径及响应精确保持。普通 `REVIEWING` 继续由原审核流程处理。无 clarification facts 时所有新增查询返回空，旧 Todo/时间线/前端不变。

## 性能与稳定性
按 scope + stage/event kind 查询。request receipt 与稳定 message ID 防止重复；投递失败不关闭。新 run route、close 与 Stage 恢复在同一 repository/CAS 保存中完成；后续 observe/cancel 从最新 route audit 恢复新 run。

## 灰度/发布/回滚
无 DDL。回滚代码后新增 event rows 仍是旧 reader 可忽略的 append-only 数据；处于 clarification `REVIEWING` 的 Stage 需在回滚前完成或由运维处理，避免旧版本把它当普通审核。

## 测试策略
parser 精确契约；repository 幂等/配对；engine REQUIRED/RESULT 状态及失败重试；普通审核隔离；Todo projection precedence/clear；timeline/frontend 差异化；旧套件回归。

## 验收点设计覆盖矩阵
| AC ID | Blocking | Design answer | Design ref | Code/data/API impact | Verification plan | Status |
|---|---|---|---|---|---|---|
| AC-001 | yes | 独立 DTO + parser，不改 legacy enum/model | 推荐方案 1 | protocol/http | unit contract | implemented |
| AC-002 | yes | event_ref + route snapshot + receipt + one-open invariant | 推荐方案 3-4 | event repository | repository/engine tests | designed |
| AC-003 | yes | 独立 handler，REQUIRED 原子切换 `RUNNING → REVIEWING` | 推荐方案 2,4 | engine/repository | state + spy tests | designed |
| AC-004 | yes | Stage 主状态投影 + active fact metadata | 推荐方案 7 | sync/repository | service tests | designed |
| AC-005 | yes | 独立 clarification projection/timeline | 推荐方案 7-8 | query/timeline/UI | API/UI tests | designed |
| AC-006 | yes | repository pairing + stored route | 推荐方案 5 | engine/repository | invalid-ref tests | designed |
| AC-007 | yes | result→execution resume→新 route→closed/`RUNNING`，失败保持 `REVIEWING` | 推荐方案 5 | repository/delivery | retry tests | designed |
| AC-008 | yes | open clarification 隔离普通 review approval | 推荐方案 6 | review engine | isolation regression tests | designed |
| AC-009 | yes | legacy 路径原样保留 | 兼容性 | all | regression tests | designed |
| AC-010 | yes | 空 facts 不改变输出 | 兼容性 | sync/timeline/UI | regression tests | designed |
