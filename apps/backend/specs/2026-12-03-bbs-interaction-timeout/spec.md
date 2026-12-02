# BBS 互动超时优化（Todo Product Interaction 异步化）

- **来源**：Dima REQ `2026120200121146237`，项目 `W26001113566`
- **协作形态**：代办任务协作（context_collab），代码开发 Stage
- **范围**：Avernet `apps/backend` + `apps/frontend-nextgen`，以及 OCB simulator 存储结构同步
- **状态**：本地实现与定向验证完成；真实环境端到端验收未执行（UNVERIFIED）

## 1. 问题与目标

现状 `TodoProductInteractionService.send_interaction()` 在 `POST /product-interactions`
请求内同步等待 `ProductProfileService.interactive()` 完成。该调用包含模型推理、任务调度
与执行流程调整，耗时可能超过 HTTP 超时；前端因此把网络超时误判为互动失败，用户重试会
产生重复互动，页面刷新后也无法可靠恢复状态。

本变更把「提交互动」与「执行互动」拆开：

1. 提交请求只做参数校验、单飞校验与本地记录持久化，立即返回 `interaction_id` 和
   `delivery_state=sending`（页面语义为「处理中」）。
2. 后台任务按 `interaction_id` 领取并执行 `ProductProfileService.interactive()`，将成功、
   失败或超时结果写回同一条记录。
3. 前端按 `interaction_id` / 列表查询持久化状态；页面刷新、退出待办后重新进入都能恢复；
   网络异常不再直接改写为互动失败。
4. 同一个 `interaction_id` 通过数据库 CAS 只允许一次执行；超时是终态，用户重新发起时
   生成新的 `interaction_id`。

## 2. 现状基线与差距

| 现状 | 差距 |
| --- | --- |
| `send_interaction()` 创建 `sending` 记录后直接 `await _deliver()` | HTTP 请求被 Product 调用阻塞 |
| `delivery_unknown` 只表示结果未知 | 没有「超时」终态，行可能长期停留在 `sending`/`delivery_unknown` |
| 后台没有独立的超时扫描器 | 进程重启或后台任务丢失后无法收敛 |
| 前端提交成功后只刷新一次列表 | 没有在途状态轮询；网络异常会把草稿标记为 `failed` |
| 列表接口可恢复历史，但没有单条状态查询 | 页面恢复只能依赖列表，接口能力不完整 |

## 3. 方案设计

### 3.1 提交路径：先落库，立即返回

`TodoProductInteractionService.send_interaction()`：

1. 校验 `todo_id`、`actor_id`、`message` 与运行态绑定；
2. 生成 `interaction_id = tpi_<uuid4hex>`；
3. `create_interaction_single_flight()` 在 Todo 行锁内确认没有其他在途互动，写入
   `delivery_state=sending` 的记录；
4. 直接返回记录，不再调用 Product 协议。

HTTP 路由 `POST /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions`：

1. 调用 `send_interaction()`；
2. 通过 FastAPI `BackgroundTasks.add_task(service.deliver_interaction, ...)` 在响应体发送后
   启动后台交付；
3. 立即返回 `201`，响应体仅包含 `interaction_id`、`delivery_state=sending` 等轻量字段。

> 说明：后台任务通过交互身份（而非请求对象）驱动，因此响应已经返回后仍可独立完成；
> 进程崩溃时由 3.3 的超时扫描器收敛。

### 3.2 执行路径：CAS 单次执行 + 有界超时

新增仓储方法 `claim_interaction(interaction_id)`：

```sql
UPDATE ac_todo_product_interaction
SET delivery_state = 'delivering'
WHERE interaction_id = ? AND delivery_state = 'sending';
```

- `affected_rows = 1`：当前 Worker 获得唯一执行权；
- `affected_rows = 0`：已被其他 Worker 领取或已经终态，直接返回现有记录，不再调用
  `ProductProfileService.interactive()`。

`deliver_interaction()` 在拿到执行权后使用
`asyncio.wait_for(..., timeout=todo.product_interaction.delivery_timeout_secs)`
包住「查询当前 rollout → 保存 revision fence → 调用 interactive → 回写结果」全过程：

| 场景 | 终态 | 失败码 / 展示原因 |
| --- | --- | --- |
| `interactive()` 正常返回 | `succeeded` | 保存 `response_type` / `response_message` / `completed_at` |
| `ContextCollabVersionConflict` | `failed` | `stale_rollout_revision` / 待办版本已更新，请刷新后重试 |
| 连接错误 / 依赖调用超时（结果未知） | `delivery_unknown` | `interaction_delivery_unknown` |
| 其他执行异常 | `failed` | `product_interaction_unavailable` / 互动处理失败，请稍后重试 |
| 本地等待超过阈值 | `timed_out` | `interaction_timeout` / 互动处理超时，请重新发起 |

超时是本地终态：后台不再重试同一个 `interaction_id`，避免重复触发任务调整。若 Product
侧已经接受并创建了 successor rollout，由版本 fence 与新的 interaction 请求隔离。

### 3.3 恢复路径：超时扫描器 + 读路径兜底

新增 `TodoProductInteractionTimeoutScheduler`（`LifecycleBase`，复用 `CachePlugin`
分布式锁）：

- 默认每 30s 扫描一次，批量 50 条；
- 找出 `delivery_state ∈ {sending, delivering, delivery_unknown, cancel_requested}` 且
  `gmt_create < now - delivery_timeout_secs` 的 `human_message` 记录；
- 逐行条件更新为 `timed_out`，写入 `failure_code=interaction_timeout`、
  `failure_reason=互动处理超时，请重新发起。` 与 `completed_at`；
- 条件更新保证与并发成功回写不互相覆盖。

`list_interactions()` 与新增的 `get_interaction()` 在读路径上额外执行一次 best-effort
过期收敛（失败只记 warning，不影响读取）。这样即使调度器关闭或短暂延迟，页面恢复时也
不会永久展示「处理中」。

### 3.4 状态机

```text
sending ──claim──> delivering ──success──> succeeded
   │                    │
   │                    ├──failure──> failed
   │                    ├──unknown──> delivery_unknown ──timeout──> timed_out
   │                    └──timeout──> timed_out
   ├──timeout────────────────────────> timed_out
   └──cancel request──> cancel_requested ──shutdown──> cancelled
```

- `succeeded` / `failed` / `timed_out` / `cancelled` 为终态；
- 终态不可回到 `processing`；重新发起创建新记录并通过 `target_interaction_id` 关联旧记录；
- `timed_out` 不回写 Product 结果，也不能被同一后台任务再次执行。

### 3.5 接口

新增单条状态查询：

```http
GET /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions/{interaction_id}
```

响应示例：

```json
{
  "code": 200000,
  "data": {
    "interaction_id": "tpi_xxx",
    "delivery_state": "timed_out",
    "request_message": "请继续处理当前待办。",
    "failure_code": "interaction_timeout",
    "failure_reason": "互动处理超时，请重新发起。",
    "created_at": "2026-12-03T10:00:00",
    "completed_at": "2026-12-03T10:02:00"
  }
}
```

列表接口保持兼容，新增 `failure_reason`、`completed_at` 字段；`delivery_state` 新增
`delivering`、`timed_out` 两个枚举值。

### 3.6 数据模型

`ac_todo_product_interaction` 新增：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `failure_reason` | `VARCHAR(512) NULL` | 用户可展示的失败原因 |
| `completed_at` | `TIMESTAMP NULL` | 终态完成时间 |

迁移：`apps/backend/src/agentclaw/community/core/task/todos/sql/2026_12_03_todo_product_interaction_timeout.sql`。
OCB simulator 结构同步更新 `simulator/modules/storage/sql/agentclawdb-structure.sql`。

### 3.7 配置

```yaml
todo:
  product_interaction:
    enabled: true
    delivery_timeout_secs: 120
    sweep_interval: 30
    sweep_batch_size: 50
    sweep_lock_ttl: 120
```

默认值写在 `TodoProductInteractionConfig`；配置块不存在时使用默认值。

### 3.8 前端行为

1. **提交**：沿用乐观草稿 `sending`（标签「处理中」）。服务端返回后以持久化记录为准。
2. **轮询**：只要页面中存在 `sending` / `delivering` / `delivery_unknown` /
   `cancel_requested` 的互动，每 2s 静默刷新列表；全部进入终态后停止轮询。轮询失败不覆盖
   最后一次已知状态。
3. **网络异常**：提交请求网络超时 / 5xx / 断网时，不把互动标记为 `failed`，而是保留
   `delivery_unknown`（标签「结果确认中」），提示「网络异常，正在确认互动状态」，并靠轮询
   从后端恢复真实记录；若刷新后找到同消息的服务端记录，则移除本地草稿。
4. **重新发起**：`failed` / `timed_out` 的最新一条互动展示「重新发起」，提交时复用原文并
   以旧 `interaction_id` 作为 `reply_to_interaction_id`；后端生成新的 `interaction_id`。
5. **页面恢复**：页面加载仍通过列表接口获取持久化记录；新增单条查询接口供后续按 ID 恢复。
6. **展示**：`failure_reason` 优先于内部 `failure_code`；技术堆栈不返回前端。

## 4. 验收标准映射

| AC | 结论 | 证据 |
| --- | --- | --- |
| AC-1 提交后立即返回 interaction_id | 机制 PASS | 单测 `test_send_returns_before_product_delivery`；路由返回 `201 + delivery_state=sending` |
| AC-2 用户消息即时可见 | 机制 PASS | 记录在响应前持久化；列表读取包含 `sending` 记录（单测/接口测试） |
| AC-3 后台异步执行互动 | 机制 PASS，效果 UNVERIFIED | `BackgroundTasks` + `deliver_interaction` 单测；未在 simulator/真实环境做 10s 端到端计时 |
| AC-4 同 interaction_id 不重复执行 | 机制 PASS | CAS `claim_interaction` 仓储测试 + `test_same_interaction_is_delivered_only_once`；分布式多实例未实测 |
| AC-5 失败记录失败原因 | 机制 PASS | 失败单测断言 `failed` / `failure_code` / `failure_reason`；API 隐藏内部 detail |
| AC-6 互动超时标记 | 机制 PASS | `test_hard_delivery_timeout_marks_timed_out` + 仓储过期扫描测试；真实 5s/10s 场景 UNVERIFIED |
| AC-7 页面刷新恢复状态 | 机制 PASS | 列表持久化读取 + 前端页面恢复测试；真实浏览器刷新 UNVERIFIED |
| AC-8 失败/超时可重新发起 | 机制 PASS | 前端「重新发起」测试断言新请求携带旧 interaction 作为 `reply_to_interaction_id` |
| AC-9 网络超时 ≠ 互动失败 | 机制 PASS | 前端网络超时测试断言展示「结果确认中」且不出现「失败」 |
| AC-10 前后端状态一致 | 机制 PASS | 状态枚举镜像 + 轮询以服务端列表为准；跨端 E2E UNVERIFIED |

## 5. 验证记录

```text
# Backend focused
uv run pytest tests/community/core/task/todos/test_todo_product_interaction_service.py \
  tests/community/repository/task/todos/test_todo_product_interaction_repository.py \
  tests/community/adapters/http/openapi_v1/task/todos/test_todo_product_interaction_endpoints.py -q
=> 23 passed

# Backend Todo core + repository
uv run pytest tests/community/core/task/todos tests/community/repository/task/todos -q
=> 440 passed

# Endpoint runner (interaction cases)
uv run pytest tests/community/endpoints/test_endpoint_runner.py -q \
  -k "send_interaction or list_interactions or cancel_interaction"
=> 6 passed

# Ruff (touched files)
uv run ruff check <touched files>
=> All checks passed

# Frontend
npx tsc --noEmit
=> pass

npx jest test/pages/Lab --runInBand
=> 12 suites / 95 tests passed

npx jest test/hooks/useTodoDetail.test.tsx \
  test/services/backendApi/todos/todoMapper.test.ts \
  test/pages/Lab/Todos/components/TodoProductInteractionTimeline.test.tsx --runInBand
=> 3 suites / 39 tests passed
```

未执行：simulator 整机验证、真实模型/调度耗时场景、多实例并发抢占、CI 流水线。
以上均按 UNVERIFIED 记录，不据此宣称需求效果已达成。

## 6. 风险、边界与回滚

| 风险 | 处置 |
| --- | --- |
| 进程在 `delivering` 时崩溃 | 超时扫描器在阈值后标记 `timed_out`，不重放已领取记录 |
| 超时但 Product 侧已接受请求 | 版本 fence + 新 interaction 隔离；超时终态不回写成功，避免前端重复轮询 |
| 读路径执行写操作 | 仅条件更新过期在途行，异常吞掉并记 warning；页面读取始终可用 |
| 旧客户端不识别新枚举 | 列表字段向后兼容；旧值不变，新值仅在超时/执行中出现 |
| 回滚 | 回滚代码后新枚举行仍可读；SQL 增列为可空，保留数据即可 |

非目标：合并、部署、调度、业务裁决；真实 Product runtime 行为改造；多实例压测。

## 7. 交付文件

- 后端服务：`apps/backend/src/agentclaw/community/core/task/todos/services/todo_product_interaction_service.py`
- 仓储：`.../repository/implementations/task/todos/product_interaction_repository.py`
- 扫描器：`.../core/task/todos/product_interaction_timeout_scheduler.py`
- 路由/协议：`.../adapters/http/openapi_v1/task/todos/router.py`、`product_interaction_schemas.py`
- 迁移：`.../core/task/todos/sql/2026_12_03_todo_product_interaction_timeout.sql`
- 前端：`apps/frontend-nextgen/src/hooks/useTodoProductRuntime.ts`、`useTodoProductRuntimeActions.ts`、对应 Todo 互动组件
- 测试：上述后端/前端测试文件
- OCB：`simulator/modules/storage/sql/agentclawdb-structure.sql`
