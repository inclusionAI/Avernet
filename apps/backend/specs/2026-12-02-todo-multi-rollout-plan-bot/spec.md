# Todo 多 Rollout：Task 配置驱动 Plan Bot 方案拆解

- 日期：2026-12-02
- 状态：Implemented on the durable MultiRollout v2 runtime path；企业五表适配器切换待集成
- 来源：Dima REQ 2026120200121158734 / W26001113566
- 拥有模块：`context_collab.l5_methods`、`context_collab.l6_products.product_profile_service`、`core.task.todos`

## 1. 目标

Todo 的 Product Runtime 支持一次启动产生多个方案 Rollout：

1. 环境级 task config `to_do_task_plan_bot` 指定 Plan Bot、Rollout 数、并发度和超时。
2. Collet 创建时，Plan Bot 针对 Todo 的需求 content 生成严格 JSON 方案列表；每个方案成为一个真实 `ColletRollout`。
3. 多个 Rollout 使用既有 MultiRollout 并发、隔离、配额、CAS 和验收路径并发执行。
4. Todo 进度接口返回所有 Rollout 的方案标题、状态、焦点/中选和产物摘要；可按 `rollout_id` 展开任一方案的阶段详情。
5. 未配置或 `plan_bot_id` 为空时，完全退化为现有单 Rollout 交互式 AdaptiveUntilAccepted 行为。

## 2. 配置合同

```json
{
  "plan_bot_id": "<bot identity>",
  "multi_rollout": 3,
  "max_concurrency": 3,
  "timeout_seconds": 300
}
```

- 存储：`TaskConfigRepository.get_by_name(env, "to_do_task_plan_bot")`，`config_type=single_string`，`config_value` 为上述 JSON 字符串。
- 必填：`plan_bot_id` 非空；为空即禁用。
- `multi_rollout`：1..8，默认 3；`max_concurrency`：1..`multi_rollout`；`timeout_seconds`：30..900。
- 未知字段、非法类型、越界值、非 JSON 一律 fail closed；配置存在但格式错误不会被静默忽略。

## 3. 运行流程

```text
create_product_profile
  └─ task config 存在 → plan_bot_composition(ParallelBestOf, plan-bot-fanout/first-accepted@1)
  └─ 不存在           → default_composition(AdaptiveUntilAccepted)

create_product_collet(profile, content)
  └─ policy.selection_ref == plan-bot-fanout/first-accepted@1
       ├─ Plan Bot 调用一次，要求恰好 N 个 todo-plan@1 方案
       ├─ 校验 schema/count/唯一性/标题 200B/内容 16KiB
       ├─ repository 为每个方案创建一个 ColletRollout（独立 stage/session/artifact namespace）
       └─ 既有 MultiRollout 并发槽位、预算、outbox、CAS 推进
```

Plan Bot 响应是不可信外部输入：任何一项校验失败都阻止 Collet 持久化，不返回部分方案。

## 4. 选优与交互

- `plan-bot-fanout/first-accepted@1` 只从已通过冻结可信验收的候选中选择；同分按 candidate ordinal 稳定排序，完成顺序不决定结果。
- Plan Bot 批次上的 Human 输入只允许明确停止或信息性 no-op；不允许借互动静默生成新方案或修改冻结 DAG。
- `current_rollout_id` 仍是展示/互动焦点；并行完成顺序不会移动焦点，选优提交后移动到 winner。

## 5. 产品投影

`GET /openapi/v1/collaboration/tasks/todos/{todo_id}/progress` 新增：

- `rollouts[]`：`rollout_id`、`ordinal`、`title`、`status`、`is_focus`、`is_winner`、`selected`、`plan_digest`、`outputs[]`。
- `focus_rollout_id`：运行时焦点。
- `selected_rollout_id`：本次响应展开的阶段所属方案。
- 可选 query `rollout_id`：展开非焦点方案；不改变运行时焦点。

方案标题从候选 content 的 `方案标题：` 行读取并截断 200 字符；产物只保留最多 8 个有界引用。前端用方案卡片切换阶段时间线。

## 6. 兼容与边界

- 旧 Profile、旧 Todo、未配置 task config 的行为不变；没有新增必填 API 字段。
- 运行控制仍由 `MultiRolloutController` 唯一拥有；Plan Bot 不创建 Stage、不写 SQL、不参与验收。
- 本次实现覆盖 durable v2 runtime repository 与 ProductProfileService 完整路径。当前企业 DI 仍绑定五表 `ProductBusinessRepositoryAdapter`，该适配器尚未携带 MultiRollout 控制元数据，属于既有的存储 cutover 缺口；在该适配器完成多 Rollout 控制迁移前，生产流量不会进入本 Plan Bot 批次路径。

## 7. 验收

| 编号 | 条件 | 本地证据 |
| --- | --- | --- |
| AC-1 | 未配置/空 plan_bot_id 退化为单 Rollout | `parse_plan_config` 单测 + 既有 144 条 MultiRollout 测试 |
| AC-2 | 配置 Plan Bot 后按 N 生成不同 content 的 N 个 ColletRollout | `test_collet_creation_uses_distinct_plan_contents` |
| AC-3 | Plan Bot 非法/不足/失败不产生部分 Collet | `test_plan_bot_failure_aborts_before_persisting_candidates` |
| AC-4 | Plan Bot 输出严格校验 schema/count/唯一/边界 | `test_plan_bot_validates_batch_and_builds_candidate_texts` |
| AC-5 | 并发/隔离/选优复用既有 MultiRollout 路径 | 既有 `test_parallel.py` + hosted strategy 单测 |
| AC-6 | 产品返回所有 Rollout 摘要并可按 rollout_id 展开 | `test_service_exposes_all_plan_rollouts_and_expands_selected_one` + 前端 mapper 测试 |
