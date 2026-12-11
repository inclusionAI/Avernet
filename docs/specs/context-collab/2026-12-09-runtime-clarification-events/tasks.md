# Product Runtime 需求确认事件任务

### Slice 1: 严格事件协议
- Goal: 两类严格事件可解析，legacy DTO/enum 精确兼容，未知事件继续拒绝。
- Covers AC IDs: AC-001，以及 AC-009 的协议兼容部分。
- Files: progress event primitives。
- Tests first: parser/model exact-field tests、unknown type、字段边界。
- Implementation: DTO、parser、union type。
- Validation: focused pytest。
- Status: green（86 passed）。
- Dependencies: none。
- Human confirmation needed: no。

### Slice 2: ingress、状态分流、clarification 事实和结果投递
- Goal: REQUIRED/RESULT 走独立处理，可靠持久化、配对、状态切换和原 Session 回传。
- Covers AC IDs: AC-002, AC-003, AC-006, AC-007, AC-008，以及 AC-009 的处理兼容部分。
- Files: HTTP ingress、progress protocol/engine、rollout contracts、event writer/repository adapter、Session delivery port、DI、stage review。
- Tests first: handler routing、Todo 存在/归属校验、Stage 保持 `RUNNING`、不调用 verify/apply_progress、open clarification 下 RUN_FINISHED/ACCEPTANCE_* 409、request replay、one-open、cross-stage/closed、persist-before-send、failed retry、stable IDs、关闭后恢复普通投影、普通审核行为不变。
- Implementation: union ingress、clarification handlers、事件事实查询/保存、routed delivery。
- Validation: repository + engine integration tests + legacy regressions。
- Dependencies: Slice 1。
- Human confirmation needed: no。

### Slice 3: Todo 投影和时间线
- Goal: active clarification 展示确认中，详情显示问题与结果。
- Covers AC IDs: AC-004, AC-005, AC-010。
- Files: product query seam、Todo repository/state sync、interaction timeline/schema。
- Tests first: precedence、close clearing、empty compatibility、timeline pairing/order。
- Implementation: focused projection/query；主状态仍由既有 Stage → Todo 同步逻辑负责。
- Validation: Todo/backend API tests。
- Dependencies: Slice 2。
- Human confirmation needed: no。

### Slice 4: 前端差异化展示与回归
- Goal: 仅 requirement_confirmation 显示“需求确认中”，渲染 clarification timeline。
- Covers AC IDs: AC-005, AC-009, AC-010。
- Files: Todo domain mapper/detail/timeline components。
- Tests first: mapping/rendering tests。
- Implementation: additive rendering。
- Validation: frontend tests/typecheck + backend regression。
- Dependencies: Slice 3。
- Human confirmation needed: no。

## 验收点实现映射
| AC ID | Slice(s) | Planned files | Test/validation command | Manual evidence if needed | Status |
|---|---|---|---|---|---|
| AC-001 | 1 | progress_event.py | focused pytest | none | implemented/green |
| AC-002 | 2 | event repository/engine | focused pytest | none | planned |
| AC-003 | 2 | rollout_engine.py/repository | focused pytest | none | planned |
| AC-004 | 3 | product_state_sync_service.py | focused pytest | none | planned |
| AC-005 | 3,4 | timeline/frontend | pytest + npm test | none | planned |
| AC-006 | 2 | repository/engine | focused pytest | none | planned |
| AC-007 | 2 | delivery/repository | focused pytest | none | planned |
| AC-008 | 2 | progress/review regression（approve 行为不受 open clarification 影响） | focused regression | none | planned |
| AC-009 | 1,2,4 | legacy surfaces | regression suites | none | in progress |
| AC-010 | 3,4 | sync/timeline/UI | regression suites | none | planned |
