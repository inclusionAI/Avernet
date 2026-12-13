# 基线调查：互动目标、停止语义与 skill

## 1. 范围与证据等级

- 调查日期：2026-12-13；Avernet HEAD `d89440f616`，分支 `REL20261210_jj_05`，开始时工作树干净。
- 外部 aiworkbench checkout HEAD `9fcf39702`；已有无关的 untracked skill 目录，不修改它们。只读用户指定的 `skills/infra/task-context-collab/context-collab-replan/`。
- 本页记录源码/合同/测试阅读，不等于已经运行测试，更不等于线上已部署。
- 本次是方案工作，不创建外部 skill、不访问真实 Bot、不查询生产数据、不写 Dima。

## 2. 证据与结论

以下相对链接指向此 checkout 的实际文件；外部 skill 用仓库内相对路径标识，不将机器路径、私有 endpoint 或凭据写入公共文档。

| 编号 | 已读来源 | 核对结论 |
| --- | --- | --- |
| E1 | [ProductProfileService Protocol](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/contracts.py)；[service](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/service.py) | 公开干预签名是 `interactive(collet_rollout_id, interactive_uuid, interactive_context)`；受信 actor 另行绑定，未开放 Stage/Collet 目标 |
| E2 | [枚举](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l4_context_primitives/product_status.py)；[parser](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l5_methods/stage_replanning.py)；[现行重规划合同](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l5_methods/REPLANNING.md) | 当前四种动作已包含 SHUTDOWN；全量 Stage coverage 与最高优先级汇总会把某 Stage SHUTDOWN 变成整任务停止 |
| E3 | [ProductProfileService guide](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md)；[存储合同](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md) | 回执、CAS、取消意图和 successor 属于 Product 权威；停止是独立 Event，不以新状态枚举覆盖 execution/acceptance 结果 |
| E4 | [关系表模型](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l6_products/persistence/product_relational_models.py)；[rollout lifecycle](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l5_methods/rollout_lifecycle.py) | StageRow 没有第二个 unique key；当前 decoder/合同要求按冻结图重建完整阶段。L5 虽有 affected closure/reused record 表达，不能因此声称当前 SQL 路径已实现局部 Stage revision |
| E5 | [规划 Bot capability](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l5_methods/hosted_rollout_capabilities.py)；[conversation Protocol](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l5_methods/replanning_conversation.py)；[SQL binding](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l6_products/persistence/replanning_conversations.py) | 配置键为 `to_do_task_re_plan_bot`；同 Collet 持久 planning session，首次带任务交接，后续只发送原反馈。没有每次显式 target，不能原封不动满足新范围切换 |
| E6 | [停止 recognizer](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l5_methods/feedback_shutdown.py)；[重规划合同](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l5_methods/REPLANNING.md#explicit-shutdown-consent) | 只有本次明确 Human 停止语法授权；历史、产物与 Bot 输出不授权，明确停止绕过规划 Bot |
| E7 | [Todo interaction service](../../../apps/backend/src/agentclaw/community/core/task/todos/services/todo_product_interaction_service.py)；[models](../../../apps/backend/src/agentclaw/community/core/task/todos/product_interaction_models.py)；[Protocol](../../../apps/backend/src/agentclaw/community/core/task/todos/product_interaction_protocol.py) | 创建本地互动后异步发送，发送时选择 current；SHUTDOWN 直接 `_cancel_todo`；gate failure 成功依赖 rollout ID 发生变化；都是本次必须迁移的假设 |
| E8 | [Todo 文档](../../../apps/backend/src/agentclaw/community/core/task/todos/README.md)；[原始互动 DDL](../../../apps/backend/src/agentclaw/community/core/task/todos/sql/2026_11_28_todo_product_interactions.sql) | Todo 拥有本地对话事实和 single-flight；已有单 rollout/revision 列，不能借用来编码多目标或把 Todo/Runtime 说成单事务 |
| E9 | [Todo HTTP schemas](../../../apps/backend/src/agentclaw/community/adapters/http/openapi_v1/task/todos/product_interaction_schemas.py)；[router](../../../apps/backend/src/agentclaw/community/adapters/http/openapi_v1/task/todos/router.py) | 现 POST 接收正文、client_request_id、reply 关联，无结构化 scope；现 cancel 是针对 in-flight interaction 发确定性整任务停止 |
| E10 | [Todo frontend client](../../../apps/frontend-nextgen/src/services/backendApi/todos/todoController.ts)；[composer](../../../apps/frontend-nextgen/src/pages/Lab/Todos/components/TodoProductInteractionComposer.tsx)；[frontend guide](../../../apps/frontend-nextgen/README.md#todo-detail-product-interaction) | 当前发送仅传正文/关联 ID；已有乐观发送/失败重试和“待办助手”时间线，可在其上加范围，不需另建聊天通道 |
| E11 | [MultiRollout contract](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l5_methods/MULTI-ROLLOUT.md)；[controller](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l5_methods/multi_rollout_controller.py) | focus 不是候选集合；controller 有 phase/预算/deadline、terminal 禁止和选优权威。直接改 focus 或循环单轮调用不等于多候选整体调整 |
| E12 | [DSL runtime boundary](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md)；[service](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/service.py)；[commands](../../../apps/backend/src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/commands.py) | DSL `all_rollout=False` 返回各 root 最新头，focus 只是首 root 展示；干预当前要求 JSON typed command，Stage 分支已有依赖失效，但 `stop` 取消整个 Collet |
| E13 | [context-collab HTTP guide](../../../apps/backend/src/agentclaw/community/adapters/http/task/context_collab/README.md#collet-rollout-queries-and-interactive-feedback)；[reader binding](../../../apps/backend/src/agentclaw/community/adapters/http/task/context_collab/products.py) | context-collab rollout GET 是部署网络受信读，不是公网匿名 API；写入口仍登录保护。新增 context 读入口须维持同一隔离/G1/入口限制 |
| E14 | 外部 `context-collab-replan/SKILL.md`、`references/output-contract.md`、`scripts/replan_context.py` | skill 输出 `todo-replan@1`，已有 SHUTDOWN；工具明确只取 `all_rollout=false` 的 `current_rollout_id` 单焦点。新版不能只改名字/动作表 |
| E15 | [G2 harness](../../../apps/backend/src/agentclaw/community/core/task/context_collab/g2_keep_reliable_live/harness/README.md) | idle recovery 是系统干预，不应绕过手动停止或重开局部停止对象；新增屏障要覆盖 harness/reconstruction，不止按钮路径 |

## 3. 现有测试与回归落点

已读取 `test_stage_replanning.py` 的 fixture、动作构造和部分用例作为 parser 基线；以下其它测试已核对文件存在，仅列为实施时需读取/执行的回归落点，不声称已完成逐个用例审查。全部均未执行：

- [parser / dedicated Bot](../../../apps/backend/tests/community/core/task/context_collab/test_stage_replanning.py)：现有四种动作、全 Stage 列表、停止授权与最小 handoff。
- [显式停止](../../../apps/backend/tests/community/core/task/context_collab/test_feedback_shutdown.py)。
- [现有 UUID 幂等](../../../apps/backend/tests/community/core/task/context_collab/product_profile_service/test_interactive_idempotency.py)。
- [持久规划会话](../../../apps/backend/tests/community/repository/task/context_collab/product_relational/test_planner_conversations.py)。
- [执行会话续接](../../../apps/backend/tests/community/repository/task/context_collab/product_relational/test_replanning_sessions.py)。
- [Todo 服务](../../../apps/backend/tests/community/core/task/todos/test_todo_product_interaction_service.py)。
- [Todo repository](../../../apps/backend/tests/community/repository/task/todos/test_todo_product_interaction_repository.py)。
- [Todo HTTP](../../../apps/backend/tests/community/adapters/http/openapi_v1/task/todos/test_todo_product_interaction_endpoints.py)。
- [前端互动](../../../apps/frontend-nextgen/test/pages/Lab/TodoProductInteraction.test.tsx)。
- 外部 skill `tests/test_replan_context.py` 是新版 context 工具的隔离测试参照，旧测试不能证明多头/作用域支持。

## 4. 被排除的简化方案

| 方案 | 排除原因 |
| --- | --- |
| 给旧接口增加可空 stage_id/collet_id/rollout_ids | 非法组合多、目标可被遗漏；旧 SHUTDOWN 语义会被悄悄改写 |
| 从反馈文本提取目标，或让 Bot 自选父级 scope | 提示注入、同名 Stage、焦点漂移导致误停/越权 |
| 对多个 rollout 逐一调用旧 interactive | 不是一致快照，可能部分成功；多次 Bot 调用可给互相矛盾的方案 |
| 当前 GET 的数组全部视为运行中候选 | 混淆历史轮、root head、candidate；会修改旧证据或漏掉 DSL 非焦点 root |
| Stage SHUTDOWN 继续按最高 action 停止父级 | 与精确局部停止的需求直接冲突；Todo 还会被错误取消 |
| 只在 UI 标注阶段，底层仍完整重跑 | 不提供真实隔离；会取消/重跑无关节点 |
| 原地替换旧 skill/parser/会话 | 旧 bootstrap、纯文本 follow-up 与回执无法无歧义解释新目标 |

## 5. 未知与后续验证

- 实际部署使用哪种 execution_engine、是否仍有 snapshot controller 活跃实例，需要实施/上线前检查；本次没有运行态证据。
- 新 active Stage revision 的 reader、聚合和回报隔离是新增能力；现有 helper 不能替代真实 SQLite、目标 MySQL/OceanBase 与重启测试。
- 真实 provider cancellation 是否支持查询/幂等对账，须按宿主 capability 验证；不假设收到 SHUTDOWN 就物理终止。
- 新 skill 的发布、规划 Bot 配置、运行期精确激活以及网络读入口限制需要单独验收。
- 用户所说的“已有四动作再加 SHUTDOWN”与基线不同；方案显式保留此差异，不假设存在未见到的第五种动作。
