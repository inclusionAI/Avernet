# Todo 平台代理

Status: implemented in workspace / locally verified (2026-12-08)

Owner: Backend `core/task/todos` 与 `context_collab` L6 / G2，Frontend nextgen。
源码基线：`f88c8ee7f74d6d37e3f7d51f99f3f912402fd7ab`。
依用户明确授权实施；不代表已提交、已合并或已部署。

契约入口：[Todo](../../src/agentclaw/community/core/task/todos/README.md#platform-auto-todo-mode)、
[委托运行时](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md#todo-platform-auto-delegation)、
[G2 harness](../../src/agentclaw/community/core/task/context_collab/g2_keep_reliable_live/harness/README.md#deferred-todo-collaboration-mode-recovery)。
接续 [协作 DSL 设计](../2026-12-07-context-collab-multi-mode-dsl/spec.md) 的已实现可选引擎；
本变更不替换既有 ADR 或旧任务执行契约。

## 范围和契约

实验室待办创建弹窗增加默认关闭的“平台代理”；开启后不能提交/选择执行小队，
仅提交 `mode=platform_auto`、标题、正文及负责人。普通请求默认 `mode=manual`，
保留既有 Bot/BotTeam 选择、权限及调度。`ac_todo.mode` 为非空字符串，默认 manual，
旧库先执行增量迁移；不重写历史任务。

代理待办仍经 TodoScheduler 调用 ProductProfileService.create_product_collet。
该方法的 platform_auto 分支先授权并持久化待决策 Collet，然后安排非阻塞后台任务。
助手从当前 env 的 task_config `context_collab_assistants` (set / JSON 字符串数组) 随机选择，
解析真实 Bot/Owner，通过 L1 delivery 使用 `context_collab_mode_predict` skill。
助手仅提供模式和受限参数，不提供任意 DSL、凭据、Bot 身份或权限。

决策 JSON：`{"schema":"context-collab/mode-prediction@1","template_id":
"relay_central|relay_distributed|open_discuss","parameters":{...}}`。
relay 使用系统默认参数或其合法子集；open_discuss 必须显式提供 discussion_mode、
min_participants、max_participants，quorum 分支必须有 quorum。不接受额外字段、未知
模式或不合法参数。错误/超时/空配置回退 relay_central@2；分布式使用 @2，讨论使用 @1。
从已授权安装的精确 ONLINE 系统模板展开，不自动安装模板或扩大产品授权。

待决策快照和 lease/fence 保存在现有 Collet execution_snapshot，决策及错误类型审计
进入 Event；不新增任务表。同一 Collet 原位完成 DSL 准入，事务内物化根与执行意图。
持久化失败向调用方传播；决策和运行时准入分开，已决定的模式不因宿主失败被重选。
并发/迟到回复不能覆盖新 fence，重复创建使用 todo_id 派生的稳定幂等键。
后台等待有界，不持有 SQL 锁；进程退出取消等待，不伪造完成。

G2 harness 每分钟补偿创建超过 5 分钟的待决策 Collet；已过期 lease 可重新询问助手，
新的 fence 拒绝迟到回复。已决策但准入失败的 Collet 亦可重试准入，不重复询问。
独立 keyset 分页、tenant/env 隔离，错误隔离到单个 Collet；不改变既有四种恢复规则。
激活后触发 DSL worker；生命周期持续泵送执行意图，未知派发沿用引擎 no-resend 契约。

## 验收

- 默认未勾选；切换开启禁用执行方选择，空小队列表也可创建；重新打开重置。
- 普通请求与历史任务语义不变；代理请求混带 executor/bot_id 被拒绝。
- mode 经 HTTP、领域和实际 SQL 往返保存；空间成员校验仍执行。
- 创建不等待慢助手；返回的待决策 Collet 有稳定 ID，重复调用不重复建根。
- 三种模式均进入 DSL 引擎，坏输出回退；缺能力保持可恢复，不能返回假成功。
- >5 分钟严格边界，跨进程恢复、并发 claim、迟到回复和跨 scope 隔离有测试。
- 进度和状态同步识别 DSL 多根与待决策状态，不调用旧快照解析器。

## 实施与验证

四项功能及关键兼容路径已实现；实际命令、通过结果、前端基线依赖阻塞和部署前置
见 [实施记录](implementation.md)。不以单测代替线上 Bot/skill/宿主验证。
