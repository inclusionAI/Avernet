# 统一 Dima 导入任务清单

- [x] T1 新增统一导入契约 `todo_import_models`（触发上下文、动作、快照、审计、映射函数）。
- [x] T2 新增 `TodoProductCreationService.import_todo`，手动 `import_dima_todos` 与自动 `_import_from_rule` 全部接入。
- [x] T3 来源绑定冲突后转入更新分支；更新时锁定待办与绑定，刷新标题/内容/负责人快照/来源快照。
- [x] T4 新建待办、来源绑定、审计在同一事务写入；增加审计失败回滚测试。
- [x] T5 新增 `ac_todo_import_audit` ORM 表与 MySQL DDL。
- [x] T6 新增按来源 ID、触发方式、操作人查询审计的服务与 HTTP 接口。
- [x] T7 覆盖手动/自动一致性、幂等、更新、回滚、审计查询测试。
