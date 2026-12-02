# 交付记录：Todo 多 Rollout Plan Bot

## 变更

- 新增 `plan_bot.py`：task config 解析、Plan Bot 调用、`todo-plan@1` 严格校验、候选 content 规范化。
- `ProductProfileService` 按 task config 选择 `ParallelBestOf` 或默认 adaptive composition；Collet 创建时传入每方案 content。
- `SqlProductRuntimeRepository.create_collet` 支持 `plan_contents`，在既有 MultiRollout 初始化后按方案创建候选。
- Hosted strategy 增加 `plan-bot-fanout/first-accepted@1` require/evaluate；并行批次互动只允许明确停止。
- Todo progress 增加 `rollouts/focus_rollout_id/selected_rollout_id` 和 `rollout_id` 查询参数；前端增加方案切换卡片。

## 验证

- `uv run --frozen pytest tests/community/core/task/context_collab tests/community/core/task/todos tests/community/adapters/http/openapi_v1/task/todos -q`：2165 passed。
- `uv run --frozen pytest tests/community/architecture -q`：503 passed（module boundary 补声明后）。
- `ruff check` 改动文件：passed。
- 前端 `npx jest test/services/backendApi/todos/todoMapper.test.ts test/hooks/useTodoDetail.test.tsx --runInBand`：37 passed。
- 前端 `npx tsc --noEmit` 仍存在仓库既有的 target/lib、`@umijs/max` 类型错误；本次改动文件未新增类型错误（按文件过滤确认）。

## 未覆盖 / 集成边界

- 企业 DI 当前绑定的五表 `ProductBusinessRepositoryAdapter` 尚不读写 MultiRollout 控制元数据；本功能完整路径为 durable v2 runtime repository。五表适配器多 Rollout 迁移需单独集成验证。
- 未在真实 BaaS Plan Bot/生产 MySQL 上执行；外部 Bot 响应、超时和配额仅由 recording doubles 和 SQLite 测试覆盖。
- 未做浏览器端真实交互回归；前端只验证 mapper、hook 与类型边界。

## 独立 Review 与处置

独立审查者（只读）结论：P0 配置解码、P1 生产仓储静默丢弃、adaptive 进度误投影、并行 attempt_count 误累加。已处理：

- P0：`single_string` 由 `TaskConfigService` 二次 `json.dumps`；`parse_stored_plan_config` 先解外层字符串再解内层文档，并保留直接对象兼容；测试覆盖真实双层编码。
- P1：Plan Bot 批次在非 MultiRollout-capable repository 上创建前 fail closed；五表 Adapter 收到 `plan_contents` 也显式报错，不再静默丢弃。默认 adaptive 路径保持既有单 Rollout 行为。
- P1：进度仅对 `strategy=parallel_best_of` 输出方案列表；adaptive 历史迭代不再显示为方案卡片。并行批次 `attempt_count` 只统计当前候选，不跨方案累加。
- 交互：切换 rollout 时不再复用旧的在飞进度请求；非法 `rollout_id` 会向上抛出而非被吞成“运行不可用”骨架。
