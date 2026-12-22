# Todo 使用情况 PV/UV 统计 — 技术方案

> Stage: `2859` (node_2 / plan + implement)
> 需求: 【BBS-产品】增加PV、UV统计
> Dima: [2026122100121898757](https://project-pre.alipay.com/workItem?workItemId=2026122100121898757)
> 仓库: `https://github.com/inclusionAI/Avernet.git`
> 目标分支: `dev`
> 开发分支: `aicoding/bbs-todo-pv-uv-2859`
> 基线: `origin/dev@b1ac509c67ed6a45e20db7d0ae9b9f38b780d6f4`
> `need_manual_review`: `false`

---

## 1. 目标与范围

为 Todo（BBS 待办工作台）补齐“每天真实被谁、以什么方式使用”的量化能力：

- 五类用户主动行为各自按自然日统计 **PV**（发生次数）和 **UV**（去重用户数）：
  `list_view`、`detail_view`、`search`、`create`、`dima_import`。
- 查询结果支持按 **日期 / 行为类型 / 空间 / 待办 / 模块汇总** 维度查看，并支持组合过滤。
- 自动导入、自动调度、Todo 自动运行、后台轮询、失败操作、平台内部行为和纯接口访问不进入统计。

**范围内**：事件采集、持久化、聚合查询 API、前端五类用户意图埋点、单测/接口测试、SQL 迁移。
**不做**：统计 Dashboard 可视化、实时流计算、数据仓库同步、历史数据回溯、OCB gitlink bump（等 Avernet 合并后按发布规范处理）。

---

## 2. 代码调查结论

| 关注点 | 结论 | 代码依据 |
| --- | --- | --- |
| Todo 前端入口 | `Lab / Todos` 列表页 + 独立详情页 | `apps/frontend-nextgen/src/pages/Lab/Todos/index.tsx`、`TodoDetailPage.tsx` |
| Todo 后端入口 | 公开 OpenAPI `…/collaboration/tasks/todos` | `apps/backend/src/agentclaw/community/adapters/http/openapi_v1/task/todos/router.py` |
| 列表/详情接口能否直接计数 | **不能**。刷新、分页、后台轮询都复用同一 GET 接口，服务端无法区分用户主动进入与自动刷新 | `list_todos`、`get_todo` 均为普通读接口 |
| 创建/导入成功路径 | 前端拿到成功响应后才知道成功；失败不会走到成功分支 | `useTodos.create`、`TodoDimaImportModal.submit` |
| 用户身份 | 公开 OpenAPI 已验证 Human principal，`call_user` 强制 `user_id == principal`，且 `refuse_app_only_caller` 拒绝 app-only 调用 | `openapi_v1/principal.py`、todos `router.py` |
| 空间权限 | `SpaceAccessServiceProtocol.require_space_member` 是现成的空间成员校验 | `core/spaces/protocols.py` |
| 存储 | SQLAlchemy + `DatabasePlugin.orm_session`，Todo 域已有按 `env + avernet_tenant` 隔离的 ORM 表 | `core/repository/implementations/task/todos/*` |
| 既有统计 | 无现成通用埋点/统计表可复用 | 全仓检索 `ac_todo` / 统计相关模块 |

**关键判断**：只在后端 GET 接口上计数会把刷新、分页和轮询算进 PV；只在后端 create/import 里计数又会把“纯接口访问”算进去。因此采用
**“前端显式用户意图上报 + 后端权威身份/空间校验 + 只追加事件表 + SQL 聚合查询”** 的旁路方案。

---

## 3. 推荐方案

### 3.1 总体结构

```mermaid
flowchart LR
  U[用户] -->|进入列表/打开详情/搜索/创建/导入| F[frontend-nextgen Todo 页面]
  F -->|成功且用户主动时 POST /usage-events| A[OpenAPI usage-events]
  A -->|verified principal + Space member| S[TodoUsageStatsService]
  S -->|append-only| T[(ac_todo_usage_event)]
  Q[统计查看方] -->|GET /usage-stats 多维过滤| G[usage-stats]
  G -->|COUNT(*) / COUNT(DISTINCT user_id)| T
  P[分页/刷新/轮询] -.->|不调用 usage-events| F
  X[自动导入/调度/自动运行] -.->|不经过该入口| T
```

### 3.2 事件契约

| action | 触发时机 | PV 口径 | 必须字段 | 明确排除 |
| --- | --- | --- | --- | --- |
| `list_view` | 用户真实进入某空间 Todo 列表（SPA 导航或首次打开） | 每次进入 +1 | `space_id` | F5 刷新、分页、后台轮询 |
| `detail_view` | 用户打开某条 Todo 详情 | 每次打开 +1 | `space_id` + `todo_id` | 详情自动刷新/轮询、F5 |
| `search` | 关键词/状态/执行方/负责人等显式提交且列表成功加载 | 一次提交事件 +1（多条件同时改仍 1 次） | `space_id` | 分页、后台刷新、自动 hydration |
| `create` | 手工创建成功返回后 | 成功一条 +1 | `space_id` | 创建失败、platform_auto 不触发前端手工成功率上报 |
| `dima_import` | 一次批量导入结束且至少 1 个工作项成功 | 每批 +1 | `space_id` | 全部失败、自动导入规则 |

幂等：前端为每次用户动作生成 `client_event_id`；后端 `(avernet_tenant, env, client_event_id)` 唯一约束保证重试/双击不重复计 PV。

### 3.3 数据模型

新增表 `ac_todo_usage_event`（迁移：`apps/backend/src/agentclaw/community/core/task/todos/sql/2026_12_21_todo_usage_stats.sql`）：

| 字段 | 说明 |
| --- | --- |
| `event_id` | 服务端事件 ID，`todouse_<uuid>` |
| `client_event_id` | 前端幂等键，可空但唯一 |
| `event_date` | 业务自然日（Asia/Shanghai，UTC+8） |
| `action_type` | 五类行为之一 |
| `space_id` | 空间 |
| `todo_id` | 待办，详情行为必填 |
| `user_id` | 已验证用户，UV 去重键 |
| `env` / `avernet_tenant` | 既有多租户隔离口径 |
| `gmt_create` | 事件落库时间 |

- **PV** = `COUNT(*)`；**UV** = `COUNT(DISTINCT user_id)`。
- 索引覆盖 `(tenant, env, event_date, action_type, space_id, todo_id)` 与 `(tenant, env, event_date, action_type, user_id)`。
- 只追加、不更新；无“系统来源”写入路径，自动行为天然不会落表。

### 3.4 HTTP API

**上报：** `POST /openapi/v1/collaboration/tasks/todos/usage-events?user_id=<verified>`

```json
{
  "action": "detail_view",
  "space_id": 7,
  "todo_id": "todo_1",
  "client_event_id": "todouse_<uuid>"
}
```

- 通过 `call_user` 强制命名用户 == 已验证 principal；app-only 调用在路由层被拒绝。
- `TodoUsageStatsService.record_event` 再调用 `require_space_member`，防止任意用户伪造别的空间数据。
- `detail_view` 缺少 `todo_id` 返回校验错误。

**查询：** `GET /openapi/v1/collaboration/tasks/todos/usage-stats`

| 参数 | 说明 |
| --- | --- |
| `date_from` / `date_to` | 自然日闭区间；默认今天；跨度 ≤366 天 |
| `action` | 五类行为过滤 |
| `space_id` / `todo_id` | 空间 / 待办过滤 |
| `group_by` | `date,action,space,todo` 逗号组合；省略默认 `date,action`；空值表示只返回一个模块汇总桶 |

响应包含：

- `totals.pv` / `totals.uv`：当前过滤条件下的**待办整体模块汇总**。
- `buckets[]`：按 `group_by` 分组的 PV/UV；未分组维度为 `null`。
- `date_from` / `date_to` / `group_by`：实际生效口径回显。

### 3.5 前端埋点

| 位置 | 机制 |
| --- | --- |
| 列表进入 | `useTodoUsageTracking().trackPageEntry('list_view')`，挂载在空间就绪后；文档级 `navigation.type === 'reload'` 的首次进入被吞掉 |
| 详情打开 | `trackPageEntry('detail_view', { todoId })`，仅在 `selectedTodo` 首次出现/切换 todo 时上报；轮询不触发 |
| 搜索/筛选 | `useTodos.markSearchIntent()` + 成功加载后 400ms settle；分页按钮先清空 pending；一次提交只上报一次 |
| 手工创建 | `useTodos.create` 在 `addTodo` 成功后上报 `create` |
| Dima 导入 | `TodoDimaImportModal.submit` 在 `importedCount > 0` 时上报一次 `dima_import` |
| 失败 / 自动行为 | 不进入上述成功分支；轮询与 GET 读路径没有任何上报调用 |

### 3.6 排除保证（AC-8 / AC-10）

1. 上报入口只接受已被验证的 Human principal；`refuse_app_only_caller` 拒绝应用调用。
2. 自动导入使用 `todo_auto_import_service` / 调度器，不调用前端上报；自动运行、自动调度同理。
3. 后台轮询只命中 `list_todos` / `get_todo` 等 GET 接口，不触发 `usage-events`。
4. 创建失败、导入全部失败不会进入前端成功分支。
5. 纯 API 调用列表/详情不会产生任何事件，因为服务端没有在读路径里计数。

---

## 4. 任务 → AC → 验证映射

| 任务 | 主要文件 | 覆盖 AC | 验证 |
| --- | --- | --- | --- |
| T1 事件模型与持久化 | `usage_stats_models.py`、`todo_usage_stats_repository.py`、`models.py`、SQL 迁移 | AC-1/2/3/4/7/8 | 仓储单测：PV/UV、五维分组、过滤、幂等 |
| T2 服务策略 | `todo_usage_stats_service.py` | AC-1/2/3/4/5/6/7/8/10 | 服务单测：业务日、成员校验、详情必填、查询跨度 |
| T3 上报/查询 API | `usage_stats_schemas.py`、`router.py`、授权/准入表 | AC-1/2/9/10 | 路由单测 + 授权清单测试 |
| T4 列表/详情/搜索埋点 | `useTodoUsageTracking.ts`、`useTodos.ts`、列表/详情页 | AC-3/4/5/6 | 前端 guard 单测 + 既有页面测试 |
| T5 手工创建/导入埋点 | `useTodos.ts`、`TodoDimaImportModal.tsx` | AC-6/7 | 前端 controller 单测 + 页面测试 |
| T6 方案与验证记录 | 本 Spec、验证输出 | 全部 | 单测/接口测试真实退出码 |

### 任务→AC 覆盖矩阵（机制层）

| AC | 基线是否已有 | 本方案如何覆盖 | 可接受分支 |
| --- | --- | --- | --- |
| AC-1 PV | 否 | 每次用户动作落一行；聚合 COUNT(*) | 创建/导入失败不落行 |
| AC-2 UV | 否 | `COUNT(DISTINCT user_id)`，按日期/行为独立 | 同日同用户多次只计 1 |
| AC-3 列表 | 否 | `list_view` 页面进入埋点 + reload 抑制 | 换空间重进计数；分页/轮询不计 |
| AC-4 详情 | 否 | `detail_view` 按 todoId 首次出现埋点 | 自动刷新/轮询不计 |
| AC-5 搜索 | 否 | 显式筛选 intent + 成功加载 settle 去抖 | 多条件同次提交计 1；分页不计 |
| AC-6 创建 | 否 | `addTodo` 成功回调后上报 | 失败不报 |
| AC-7 导入 | 否 | 批次结束 `importedCount > 0` 上报一次 | 全部失败不报；部分成功计 1 |
| AC-8 排除 | 否 | 无自动路径写入 + app-only 拒绝 + GET 不计数 | 轮询/自动导入/自动运行无事件 |
| AC-9 多维查询 | 否 | `group_by` + filters + totals | 模块汇总 = 无分组单桶或 totals |
| AC-10 区分用户/系统 | 否 | principal 强校验 + 成员校验 + 只由用户意图触发 | 纯 API 读不产生事件 |

---

## 5. 验证计划与实际结果

### 后端

```text
cd apps/backend
uv run --offline pytest \
  tests/community/repository/task/todos/test_todo_usage_stats_repository.py \
  tests/community/core/task/todos/test_todo_usage_stats_service.py \
  tests/community/adapters/http/openapi_v1/task/todos/test_todo_usage_stats_endpoints.py
# 结果: 10 passed, exit 0
```

```text
uv run --offline pytest tests/community/adapters/http/openapi_v1/test_authorization_inventory.py
# 结果: 31 passed, exit 0

uv run --offline pytest tests/community/architecture/test_module_boundaries.py
# 结果: 6 passed, exit 0

uv run --offline pytest \
  tests/community/endpoints/test_todo_workbench.py \
  tests/community/repository/task/todos
# 结果: 102 passed, exit 0
```

### 前端

```text
cd apps/frontend-nextgen
npx jest test/domain/todos/usageTracking.test.ts \
         test/services/backendApi/todos/todoUsageController.test.ts \
         test/pages/Lab/Todos.test.tsx \
         test/pages/Lab/TodoDetail.test.tsx \
         test/hooks/useTodoDetail.test.tsx \
         test/services/todos/todoService.test.ts \
         test/services/backendApi/todos/todoController.test.ts --runInBand
# 结果: 全部通过（定向 5 个既有套件 102 passed；新增 2 个套件 5 passed）
```

`npx eslint` 对全部改动文件通过。`tsc --noEmit` 全仓存在与本改动无关的既有测试/配置错误；改动文件未新增类型错误。

### 未覆盖 / 待观察

- 未运行整机 simulator：本改动需要真实 DB 迁移与前端交互，当前 Stage 不启动仿真环境；机制层由单测与接口测试覆盖。
- 效果类指标（真实日活规模、留存）需部署后在真实流量下观察，不在仓内可证范围。

---

## 6. 兼容、数据与回滚

- **兼容**：新增表与新增端点，不改任何既有接口签名、不改列表/详情读路径行为；未迁移时旧版本代码不感知新表。
- **数据**：只追加；删除功能时直接停用上报端点即可，历史数据可保留。
- **回滚**：回滚代码后新表可保留；如需彻底回滚，停用 `usage-events` 路由并归档表，不影响 Todo 主流程。
- **时区**：按 Asia/Shanghai 自然日聚合；跨 UTC 日界不会把晚间流量算到前一天。
- **性能**：写路径为单行 insert；查询按日期 + 行为 + 空间索引；单次查询跨度上限 366 天，避免全表扫描。

---

## 7. 关键取舍

1. **前端显式上报 vs 后端读接口自动计数**：前者能准确表达“用户主动”，天然排除分页/刷新/轮询；后者会污染 PV。代价是依赖前端发事件，故用服务端身份与空间校验兜底。
2. **明细事件表 vs 预聚合日表**：明细表能同时支持日期/行为/空间/待办/组合维度与 UV 去重；预聚合日表在“待办 + 行为”组合下会丢 UV 精度。当前量级下单表 + 索引足够。
3. **`client_event_id` 幂等**：避免网络重试与双击放大 PV；未改变任何业务接口语义。
4. **不 bump OCB gitlink**：Avernet PR 未合并前按仓库规范不更新子模块指针；source 块用 `avernetOverride: true` 明示。

---

## 8. 风险与未决项

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 前端身份未就绪时进入列表 | 该次事件可能丢失 | 事件为旁路，不阻塞业务；身份就绪后的后续行为正常 |
| 浏览器强刷新与 SPA 重进的边界 | reload 首次进入不计，符合“刷新不重复计数” | 文档级 navigation type + 一次性消费 |
| simulator schema 未同步新表 | 预览环境若调用上报会报缺表 | 本轮不运行 simulator；后续 OCB schema 同步时补 `ac_todo_usage_event` 迁移 |
| 统计查询为全局模块汇总 | 未按空间过滤时可看到全模块数据 | 端点要求已验证用户；空间过滤时强制成员校验；后续如需运营后台可再加权限门 |

---

## 9. 方案一图流

```mermaid
flowchart TD
  A[用户主动动作] --> B{动作类型}
  B -->|进入列表| C[list_view]
  B -->|打开详情| D[detail_view + todo_id]
  B -->|搜索/筛选成功| E[search]
  B -->|创建成功| F[create]
  B -->|导入≥1成功| G[dima_import]
  C --> H[POST usage-events]
  D --> H
  E --> H
  F --> H
  G --> H
  H --> I[验证 principal + 空间成员 + 幂等]
  I --> J[(ac_todo_usage_event)]
  J --> K[GET usage-stats]
  K --> L[日期/行为/空间/待办/模块汇总 PV+UV]
```

---

## 10. CR 修复记录（stage 2867，node_2 返工）

针对 review-report `task-art-be58396a33884162` 的两项阻断缺陷与端点评测缺口，本轮修复如下：

### 10.1 聚合维度顺序错位

- **根因**：`aggregate()` 按调用方传入的 `dimensions` 顺序构造 SQL 列，而 `_stat_from_row()` 按固定 `date→action→space→todo` 顺序解码；`group_by=action,date` 会把 `action_type` 填进日期字段并抛 500，`group_by=space,date` 会字段互换后触发响应校验 500。
- **修复**：在 `usage_stats_models.py` 新增唯一规范顺序 `USAGE_DIMENSION_ORDER` 与 `canonicalize_usage_dimensions()`；service、repository 与 schema parser 统一先规范化，再按同一顺序构造 SQL 列与解码结果行。HTTP 响应 `group_by` 也回显规范化后的顺序。
- **回归测试**：`test_todo_usage_stats_repository.py::test_aggregate_decodes_out_of_order_dimensions_correctly` 覆盖 `(ACTION, DATE)` 与 `(SPACE, DATE)`，断言日期、行为、空间字段位置全部正确。

### 10.2 非法 group_by 返回 500

- **根因**：`parse_usage_dimensions()` 抛 plain `ValueError`，没有进入域错误映射。
- **修复**：改为抛 `agentclaw.community.core.errors.ValidationError`，由 `@envelope_errors` 的域错误映射稳定返回 400 与明确错误信息（`unknown group_by dimension ...`）。
- **回归测试**：公开 / 内部两套 `usage-stats` 的 error endpoint case 均以 `group_by=user` 断言 HTTP 400。

### 10.3 4 个新端点的 happy + error endpoint case

在 `apps/backend/tests/community/endpoints/test_todo_workbench.py` 补齐：

| 前缀 | 端点 | happy | error |
| --- | --- | --- | --- |
| `/openapi/v1` | `POST …/usage-events` | 201 + 事件回显 | 非法 action → 422 |
| `/openapi/v1` | `GET …/usage-stats` | 200 + `group_by=action,date` 规范化结果 | 非法 group_by → 400 |
| `/api/v1` | `POST …/usage-events` | 201 + 事件回显 | 非法 action → 422 |
| `/api/v1` | `GET …/usage-stats` | 200 + 规范化分组结果 | 非法 group_by → 400 |

### 10.4 本轮验证记录

```text
# 新增仓储/服务/路由单测（含乱序维度回归）
11 passed, exit 0

# openapi_v1 适配层全量
3263 passed, 2 skipped, exit 0

# 端点框架 Todo 相关回归（/api/v1 + /openapi/v1）
518 passed, 2410 deselected, exit 0

# architecture 全量
535 passed, exit 0

# Backend unit tests 的端点覆盖门禁
tests/community/framework/test_coverage_gate.py
17 passed, exit 0

# 代码风格
ruff check <changed backend files>
All checks passed
```

### 10.5 路由抽取后的路径遮蔽缺陷（本轮复验发现并修复）

- **根因**：为满足 `test_no_oversized_modules` 的 1000 行上限，把两个 usage 路由从 `task/todos/router.py` 抽到 `usage_stats_router.py` 后，新 router 在 `build_public_router()` / `internal_router.py` 中被排在主 Todo router **之后**。FastAPI 按注册顺序匹配，`/usage-stats` 命中先注册的 `/todos/{todo_id}`，端点用例表现为 404（`Todo usage-stats not found`）而非预期的 200/400。
- **修复**：在 `openapi_v1/__init__.py` 与 `task/todos/internal_router.py` 中把 `todo_usage_stats_router` 调整到主 `todo_router` **之前** 注册，保持与抽取前同一路由优先级；`test_internal_router.py` 的 `_PUBLIC_ROUTERS` 同步纳入该 router。
- **回归验证**：`tests/community/endpoints -k "usage-stats or usage-events"` 12 passed；抽取后全量 openapi_v1、architecture、endpoints、coverage gate 均以 exit 0 复验（见 10.4）。

CI 的 `Backend unit tests`、`Singlebox coverage` 以 PR 最新 HEAD 的平台结果为准；本记录只陈述本地已取得的退出码，不替代平台门禁。
