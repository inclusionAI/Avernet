# 统一自动导入与手动 Dima 导入链路

- 日期：2026-12-04
- 状态：Implemented locally（本地测试通过；PR/CI/联调待外部完成）
- 拥有模块：Backend `agentclaw.community.core.task.todos`
- 目标消费者：`POST /openapi/v1/collaboration/tasks/todos/products/dima-imports`、自动导入 Agent 的 `/sources/dima/auto-import-rules/{rule_id}/todos` 与 `/items/process`、导入审计查询
- 上游需求：`【BBS-产品】统一自动导入与手动 Dima 导入链路`（node_1 需求文档）

## 1. 目标

自动导入和手动导入只在**触发方式**上不同；两者必须进入同一个领域入口，共享字段映射、幂等去重、更新规则、事务边界和审计写入。

## 2. 统一入口

唯一导入入口是 `TodoProductCreationService.import_todo`：

- 手动入口：`TodoProductCreationService.import_dima_todos` 逐项调用 `import_todo`，`trigger_type=manual`，`imported_by=当前操作人`。
- 自动入口：`TodoAutoImportService._import_from_rule` 调用 `import_todo`，`trigger_type=auto`，`imported_by=system:auto_import`，并携带 `trigger_rule_id`。

`TodoProductCreationService.create_todo` 仍只负责普通新建；两条 Dima 导入链路不再直接使用它。

## 3. 字段映射

`map_todo_import_snapshot` 是唯一映射函数：

- 标题、内容：同源 trim 后覆盖。
- 来源系统、来源容器、来源待办 ID、来源链接、来源更新时间、来源元数据：统一写入来源绑定。
- 负责人：优先取快照元数据中的 Dima processor 身份（`processor_id`/`processor_name`）；缺失时才回退到触发层传入的负责人。导入人只进入审计，不因触发身份自动成为待办负责人。
- 状态、完成时间、优先级的业务流转规则由后续三个需求定义；本次保证两种触发方式共用同一调用点与同一存储位置，不新增触发方式分支。

## 4. 幂等、并发与更新

- 幂等键沿用来源绑定唯一约束：`(avernet_tenant, env, space_id, source_type, source_item_id)`。
- 首次导入：同一事务写入 `ac_todo`、`ac_todo_source_binding`、`ac_todo_import_audit`。
- 重复导入：按来源身份定位已有待办，在同一事务中加锁刷新标题、内容、负责人快照、来源绑定快照，并追加审计行。
- 并发：先查后建；唯一约束冲突时回滚新建事务并转入更新分支。更新分支对绑定和待办行加锁，最后写入者提交完整的业务字段集合，不产生自动/手动混合的半套字段。
- 重复执行且快照未变化时返回 `unchanged`，不重复初始化，但仍追加一条审计事件。

## 5. 原子性与失败

- 待办主体、来源绑定、导入审计共享同一数据库事务；任一步失败全部回滚。
- 手动导入按 item 返回 `failed` 并记录失败审计；自动导入把失败原因写入原有 checkpoint，允许规则下次扫描重试。
- 失败事务不留下孤立待办或无主体绑定；重试按正常首次/重复导入路径执行。

## 6. 审计

新增追加表 `ac_todo_import_audit`：`trigger_type`、`imported_by`、`trigger_rule_id`、`action`、`source_container_id`、`source_item_id`、`todo_id`、`detail`、租户/环境/时间。

新增查询接口 `GET /openapi/v1/collaboration/tasks/todos/sources/dima/import-audits`，按 `space_id` + `source_item_id` / `trigger_type` / `imported_by` 过滤；服务层先校验 Space 成员身份。

## 7. 验证

- `uv run pytest tests/community/core/task/todos tests/community/repository/task/todos tests/community/adapters/http/openapi_v1/task/todos tests/community/endpoints/test_todo_auto_import_endpoints.py tests/community/di/test_task_todo_bindings.py -q` → **549 passed**（2026-12-06，本地 SQLite；已 rebase 到 GitHub dev `acc37babc`）。
- `uv run pytest tests/community/adapters/http/openapi_v1 tests/community/endpoints/test_todo_auto_import_endpoints.py tests/community/framework/test_coverage_gate.py tests/community/core/task/todos tests/community/repository/task/todos tests/community/di/test_task_todo_bindings.py -q` → **3515 passed, 2 skipped**（2026-12-06），覆盖 operation 计数、schema 文档描述约束与新增 import-audits 端点的 happy/error endpoint coverage。
- 新增覆盖：手动/自动映射一致且仅审计不同、重复导入刷新并审计、重复快照返回 unchanged、审计事务失败回滚主体与绑定、按来源/触发方式/操作人查询审计、审计接口参数映射。

## 8. 边界

- 不定义后续需求负责的负责人/状态/完成时间业务映射细则。
- 不新增前端页面；审计查询先提供后端能力。
- 存量无审计行/无来源绑定的历史待办不强制回填；新导入均走新链路。
