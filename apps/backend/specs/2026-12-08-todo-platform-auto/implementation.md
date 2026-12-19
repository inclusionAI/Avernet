# 平台代理待办：实施与验证记录

## 状态、基线与范围

2026-12-08 用户授权实施。源码基线为
`f88c8ee7f74d6d37e3f7d51f99f3f912402fd7ab`，本轮修改保留在工作区；
本轮未执行 commit/push、PR、数据库迁移或部署。

已实现前端入口、持久化、异步决策与 DSL 激活、五分钟恢复，以及执行进度和状态同步。
助手/宿主使用现有出站端口；本地验证采用真实隔离 SQLite 与 recording host，
不是已连接真实 Bot、已激活 skill 或已完成目标数据库验收的证明。

## 实现与契约

| 边界 | 结果与 owning knowledge |
| --- | --- |
| UI / Todo HTTP | 默认关闭的平台代理复选框，启用禁用执行方选择；提交 `platform_auto` 和负责人，不带 executor/bot_id。后端拒绝混传，API 响应和列表详情保留 mode。见 [前端说明](../../../frontend-nextgen/README.md#todo-platform-auto-creation) |
| Todo 领域/SQL | `TodoMode` 默认 manual，代理无 BotTeam；实际 `ac_todo.mode` 往返保存，原 Space 成员校验保留。现有库使用 [增量迁移](../../src/agentclaw/community/core/task/todos/sql/2026_12_08_platform_auto.sql)，新 ORM schema 包含该列 |
| Product Service API | `create_product_collet(..., mode="platform_auto")` 先提交待决策 Collet 后返回，不等待助手；仅 Todo config@3 支持。既有调用默认 manual。见 [Product 门面](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md) |
| 待决策记录 | 现有 Collet snapshot 保存原创建者的明确代理授权、UTC 创建时刻、选择、240 秒 lease 与 fence；Event 只记合法选择/错误类型。没有新任务表，也不让旧执行器接管 |
| 决策与激活 | 环境级 `context_collab_assistants` set 随机选一个 Bot，解析真实当前 owner，用 L1 请求命名 skill。180 秒有界等待，坏输出/失败/超时回退 central。只允许三种精确 ONLINE 系统模板，同一个 Collet 原位准入，事务中写根和执行意图。见 [delegation 契约](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md#todo-platform-auto-delegation) |
| 幂等/权限 | 发起调用者仍须通过 Todo Space 校验；Profile/Collet 创建继续 persisted creator 的明确委托，并重新核验其当前产品 grant。不同成员/调度器并发启动共享 todo_id receipt，不会各建一个执行实例 |
| G2 恢复 | 严格超过五分钟可恢复，没有旧规则的十二小时上限；独立 keyset 分页、持久化租约/fence、限流后台队列，不等待助手，不阻塞旧四条规则。已决策的准入失败仅重试准入，不重问助手。见 [harness 契约](../../src/agentclaw/community/core/task/context_collab/g2_keep_reliable_live/harness/README.md#deferred-todo-collaboration-mode-recovery) |
| DSL 后续运行 | 创建后立即 drive；后续 harness tick 在后台泵送已提交意图。泵送也按 scope 分页、逐 Collet 隔离失败，早期长期运行的任务不阻塞后续页；UNKNOWN 不自动重发 |
| Todo 展示/同步 | 实际 DSL 多根 head/Task 投影进度及终态通知；空 roots 的待决策状态不冒充完成。旧单 rollout LLM 摘要调度跳过代理任务；不伪造 legacy current_rollout_id。见 [Todo 契约](../../src/agentclaw/community/core/task/todos/README.md#platform-auto-todo-mode) |

三种模式为 `relay_central@2`（中心化接力）、`relay_distributed@2`（分布式接力）、
`open_discuss@1`（公开讨论）。助手必须返回一个 JSON 对象，例如：

```json
{"schema":"context-collab/mode-prediction@1","template_id":"relay_central","parameters":{}}
```

讨论模式必须显式提供 `discussion_mode`、`min_participants`、`max_participants`；
选择 quorum 时还须提供合法 quorum，且不得超过招募上限。不支持任意 DSL、额外键、
`initial_rollout_num` 或 `workflow` 模式。响应规范详见 owning delegation 契约。

## 实际验证

| 验证范围 | 实际结果 |
| --- | --- |
| context_collab / Todo core 与 repository、Todo HTTP、宿主 consumer contract、Product/Todo DI、完整 architecture 与 HTTP fast gate | **3723 passed**，121 warnings，245.73 秒 |
| 上述组合后的最后一处兼容保护（旧摘要调度跳过代理 Todo）及 DSL 代理全链路、原进度摘要回归 | **33 passed**，18 warnings，12.01 秒 |
| 最终源码的完整 architecture、全部 DSL/宿主 consumer contract、原进度摘要回归 | **635 passed**，45 warnings，133.78 秒 |
| 较早组合失败及修正 | 3715 passed / 3 failed：mode 未正确投影至 TodoResponse，以及两个 API 签名集合断言未包含新增 mode；已修复响应和测试契约，最终组合均通过 |
| 代码质量 | 34 个变更 Python 文件 Ruff check；除三处原有未规范化的大型 repository 文件外，31 个文件格式检查通过。43 个修改/新增源码均不超过 1000 行（最多 999 行）；diff whitespace 检查及 19 个变更/新增 Markdown 链接和锚点通过 |

后端组合复现（在 `apps/backend` 下）：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q -n 4 --dist loadfile \
  tests/community/core/task/context_collab tests/community/core/task/todos \
  tests/community/repository/task/todos tests/community/repository/task/context_collab \
  tests/community/contracts/test_collaboration.py \
  tests/community/adapters/http/openapi_v1/task/todos \
  tests/community/di/test_product_bot_delivery.py tests/community/di/test_task_todo_bindings.py \
  tests/community/architecture tests/community/framework/test_coverage_gate.py \
  tests/community/adapters/http/openapi_v1/test_explicit_user_id.py \
  tests/community/adapters/http/openapi_v1/test_schema_docs.py \
  tests/community/core/bot_config_surface/test_no_handler_only_checks.py --disable-warnings
```

未运行全 Backend CI/coverage，不能把上述 targeted suite 或 coverage-gate 测试本身
写成整体覆盖率 gate 已通过。

已验证的关键行为包含：创建不等待慢助手，三模式原位 DSL 激活，坏输出/异常/真实
wait timeout 回退，进程取消/重启恢复，严格五分钟边界，并发 claim/迟到 fence，
tenant/env 作用域，授权撤销，不同调用者启动幂等，G2 tick 不等待慢助手，
DSL 多页公平性/错误隔离，以及实际 Todo SQL → Product → DSL → 进度 → 完成通知。

前端相关命令：

```bash
cd apps/frontend-nextgen
npm run check:open-core
npx eslint src/pages/Lab/Todos/components/TodoCreateModal.tsx \
  src/pages/Lab/Todos/components/TodoBoard.tsx \
  src/pages/Lab/Todos/components/TodoDetailSidebar.tsx src/domain/todos/models.ts \
  src/services/backendApi/todos/todoController.ts src/services/backendApi/todos/todoMapper.ts \
  test/pages/Lab/Todos/components/TodoCreateModal.test.tsx
npm test -- --runInBand test/pages/Lab/Todos test/services/backendApi/todos \
  test/services/todos test/hooks/useTodos.test.ts
npm run typecheck
```

前端 **13 个 suite / 83 项通过**，另一个 `test/pages/Lab/Todos.test.tsx` suite 因
`@dicebear/styles/bottts.json` 缺失未能加载。已用隔离的 `git archive HEAD`、同一
node_modules 复现相同页面测试失败。`typecheck` 有 20 处 Dicebear/Tiptap 既有依赖及
派生类型错误；HEAD 隔离基线与修改后错误输出逐字相同（diff 无差异）。未弱化检查，
未修 unrelated dependency，也不把这些 gate 标为通过。Open Core 和变更范围 ESLint 通过。

## 部署前置与未验证边界

1. 核对目标 schema 后，先单次执行 `ac_todo.mode` 增量迁移；DDL 不在应用启动时自动执行。
   同时满足现有 DSL schema 的迁移前置；不要重复应用历史迁移。
2. 通过现有 TaskConfig set 接口配置环境内助手集合，例如（API 解码后的值）：

   ```json
   {
     "config_name": "context_collab_assistants",
     "config_type": "set",
     "config_value": ["assistant-bot-a", "assistant-bot-b"]
   }
   ```

   repository 中 `config_value` 保存的是 JSON 文本；没有硬编码任何真实 Bot/Owner 或密钥。
3. 配置 Todo 命名空间 grants、handoff skill 精确绑定；受权安装上述精确 ONLINE 系统模板。
   在助手上发布/安装/激活 `context_collab_mode_predict`，使其遵守上述输出契约。
4. 宿主必须绑定真实 `CollaborationHost`、Bot 身份/招募/规划/群会话、可信产物验证及
   经过 Bot 认证的 task-command skill bridge。公共默认宿主依然拒绝不具备能力的执行；
   本次新增的泵送不能替代这些宿主能力。缺能力时保留已选模式待重试，不降级旧引擎。
5. 未执行真实助手/宿主 E2E、MySQL/OceanBase DDL/锁并发、完整 Backend CI/覆盖率 gate、
   前端完整 CI/production build 或浏览器整机验收。既有单 rollout 的自然语言 Product
   交互时间线及手动阶段 review/cancel/resume 未扩展成 DSL 指令，不将其宣称为本轮交付。

实施、提交、集成与部署是不同状态；上述前置未落地前不能宣称线上代理执行已验收。


## 后续提交授权与补充校验（2026-12-08）

初次实施完成后，用户另行明确授权 commit 和 push；本节不改变上文初次实施时未提交的历史记录。
已核对本次功能范围并通过仓库安装脚本启用 hooks；提交和推送使用正常 Git 流程，不跳过 hooks。
最终提交及远端状态以 Git 记录为准，不代表合入、宿主集成或部署。

补跑 `npm run check:open-core && npm run ci`：Open Core 和 `ci:guardrails` 通过；
CI 在 typecheck 以 20 处错误退出，逐条与隔离 HEAD 基线一致，仍为既有 Dicebear/Tiptap
依赖与派生类型问题。此次 CI 没有继续执行后续全量 lint、test 和 build，不将其标记为通过。
此前相关测试及变更范围 lint 的通过证据仍如上文所列。未修改依赖或弱化检查。


## 助手集合配置键更名（2026-12-08）

按用户要求，读取键、校验错误、测试断言和配置示例统一使用
`context_collab_assistants`；配置仍为环境级 `set`，随机选助手、预测契约及失败回退不变。
不保留旧键回退，已配置的运行环境须同步更新 TaskConfig；本次未修改运行环境配置。

本次定向回归：`test_mode_prediction.py` 和 `test_platform_auto.py` 共 **32 passed**，
18 warnings；两个变更 Python 文件 Ruff check / format check 和 `git diff --check` 通过。
未重跑完整 Backend CI 或真实助手 E2E。
