# 策略 SPI 整体设计计划

状态：功能设计草案，2026-12-04。面向策略开发者，只定义三件事：**策略声明什么、运行时能读什么、可以请求平台做什么**。已有接口沿用源码名称；待建设部分给出推荐的作者侧名称、最小输入输出和建设取舍；名称可用于后续契约评审，不代表 SDK 已可调用，也不预定服务拆分或存储格式。

设计理由、未选方案和阶段验收见[《StrategyContext 设计思路与取舍》](./strategy-context-design-plan.zh-CN.md)。

## 一、已有：策略入口与声明属性

策略只需实现一个执行入口：`async run(ctx: StrategyContext) -> RunSummary`。结果包含非空 `summary` 和可选数值指标 `metrics`。一次运行可以不提候选；返回摘要不表示候选评测通过，更不表示已经晋升。

| 策略注册属性 | 作者声明的含义 |
|---|---|
| `id`、`version` | 哪一个策略、哪一个版本。与 Bot 的 Genome revision 不同。 |
| `runtime` | 运行方式：进程内包，或按摘要固定的 Worker 镜像。 |
| `needs` | 本策略需要的版本化能力及配置；声明需要不等于实际获准。 |
| `params_schema` | 可选的输入参数约束；实际参数由 `ctx.params` 提供。 |
| `mutation_capability` | 策略声明自己可能修改哪些 Genome 目标；本轮实际可提议修改的范围另由绑定和父版本限定。 |

## 二、已有：`StrategyContext` 的属性与功能

“已有”指作者协议已定义，不保证每种宿主或部署都已提供。调用还取决于本轮授权和对应能力是否接入。

| 类型 | 成员 | 作者能读取或请求什么 | 边界 |
|---|---|---|---|
| 属性 | `run_id`、`attempt` | 逻辑运行标识、本次尝试序号 | 同一 Run 的重试不是新的业务任务。 |
| 属性 | `params`、`granted` | 本轮参数、已授予的能力名 | 参数不是凭据；能力名不是对任意资源的授权。 |
| 属性 | `mutation_scope` | 冻结的目标、受保护路径、允许操作及路径判断 | 现有选择器针对已有 Persona 文件或本地 Skill 的更新，不是仓库写权限。 |
| 功能 | `parent` | 父 revision 的 `id/seq/spec/paths`，读文件 `read`、查谱系 `lineage` | 只读 Genome 视图；不能依赖它提供完整历史或 Git 源码。 |
| 功能 | `workspace` | `materialise` 创建 Genome 副本；读取 `id/base`，调用 `read/write/to_patch` | 产出 `GenomePatch`，不是 Git checkout 或仓库 diff。 |
| 功能 | `candidates` | `submit` 提交候选及理由、证据；`verdict` 查看判定 | 策略可提议，不可改判或自行切换 `active`。 |
| 功能 | `experience` | `sessions` 取会话经验，`feedback` 取反馈 | 属于本 Run 的 Bot；会话完整性有限，反馈取决于服务支持。 |
| 功能 | `models`、`agents` | `complete` 请求模型补全；`start` 在指定工作区启动预先定义的 Agent | 后者依赖宿主支持；不是借用线上 Bot 的会话或身份。 |
| 功能 | `evaluation` | `add_train_cases/start_train` 添加训练样例、请求训练评估 | 属于训练侧；不等于独立 benchmark，也不提供隐藏评测集。 |
| 功能 | `operations` | `get/wait/cancel` 查询、等待、取消本 Run 的长任务 | 已定义的任务类型是 Agent 会话和训练评估。 |
| 功能 | `budget`、`cancelled` | `remaining/charge` 查看预算视图、记录费用；`is_set` 检查取消信号 | 不保证所有宿主都提供实时平台账本或即时取消。 |
| 功能 | `log`、`artifacts` | `info/warn` 写运行日志；`put` 写产物并取得引用 | 不是查询生产报错；产物接口未提供通用读取、列举或跨 Run 恢复。 |

## 三、待建设：属性命名与归属

保留 `run(ctx)` 和现有六个注册属性。**策略声明需要哪类能力，绑定选择具体资源，平台在 Run 开始时冻结选择。** 因此不新增 `dima_project_id`、`github_url` 这类业务专属注册字段，也不把会话、代码或凭据塞进 `ctx.params`。下表的 `Ref` 表示可传给相应接口的引用，不等于访问凭据。

| 建议名称（均待建设） | 谁提供、何时读取 | 最小内容与取舍 |
|---|---|---|
| `needs` 下的能力键，例如 `work_items.read@1`、`session_traces.read@1`、`targets.checkout@1`、`targets.freeze@1`、`cli.run@1`、`skills.invoke@1` | 作者声明；平台校验和授予 | 沿用已有版本化能力目录，新增条目而非第二份权限清单。读取与执行、取工作副本与冻结变更可分别授予。必需能力不可用时明确拒绝启动；不为每个字段单设 grant。 |
| `ctx.scope.owner_bot_ref`、`ctx.scope.sources` | 绑定选择；策略从只读 `scope` 获取 | `owner_bot_ref` 指发起 Bot。`sources` 按角色名给出限定类型的 `SourceRef`（工单项目、会话来源 Bot 或日志源）；引用无权枚举全租户。发起 Bot 不自动成为会话查询对象。 |
| `ctx.scope.targets` → `TargetBinding` | 绑定确定目标和范围，基线从父 revision 解析 | 以目标别名取得 `target_ref`、`baseline_ref`、`repos`；各仓具备 `alias`、固定 `base_sha`、`writable_paths`。只读依赖也要固定。`baseline_ref` 标识整组**实际内容**，不只是一组最初的 SHA。无父基线时要求显式初始化，不猜默认分支。 |
| `ctx.scope.verification_profile_ref` | 平台冻结，策略只读 | 标识适用的评测配置及版本；隐藏用例不下发，策略不可降低门槛。继承哪个版本继续用 `ctx.parent.id`，不另建 `revision_id`。 |
| `ToolRef`、`EvidenceRef`、`Verdict.report_ref` | 按需调用返回，不作为启动属性 | `ToolRef` 固定名称、版本及摘要；`EvidenceRef` 固定获准的证据版本/快照；`report_ref` 关联本次独立验证报告（未生成时可空）。三者用途不同，不用裸 URL 混传。 |

窗口大小、样本上限等策略参数先走 `params_schema/params`；本轮受准的环境与时间范围由来源绑定约束。触发信息和跨 Run 水位等到有增量消费者时再加，不重复造 `ctx.config`、`ctx.permissions` 或通用状态字典。

## 四、待建设：推荐功能名、最小契约与成本

下表的方法名均相对于 `ctx`；括号是说明调用意图的草签名。**P0** 是第一次能从真实证据提出、验证并继承候选所需的能力；**P1** 是有明确规模或工具需求时再接入。难度是相对判断，不是工期；“已有接口扩展”只指右栏列出的新增语义。

| 类型 / 优先级 | 推荐接口 | 最小输入 → 输出 | 难度及取舍 |
|---|---|---|---|
| 新增 · P0 | `work_items.get(source, item_ref)` | 已绑定项目与工单引用 → 类型、状态、正文、验收条件、证据引用 | 中：重点是 Dima 权限和版本归属。先支持定向读取；批量发现再加 `work_items.search(source, filters, cursor)`。不开放写回。 |
| 新增 · P0 | `session_traces.list(source, window, cursor)`、`session_traces.get(source, session_ref, cursor)` | 指定来源 Bot → 会话摘要页；按引用取脱敏轮次及可用工具步骤 | 中高：分页、脱敏和跨 Bot 授权缺一不可。返回 `next_cursor` 和 `complete`，明确历史是否完整；不扩张 `experience.sessions`，不续聊。 |
| 新增 · P0 | `targets.checkout(target_ref, baseline_ref)`、`targets.freeze(workset) → BaselineRef` | 固定基线 → 容器中按仓别名取本地目录的 `workset`；修改后的副本 → 可恢复的整组基线引用 | 高：难在多仓一致性、写范围和容器销毁后的恢复。`checkout` 同时用于初次取用及恢复，不再造 `restore`；`freeze` 对越界修改报错，不隐式 push。 |
| 新增 · P0 | `cli.resolve(name)`、`cli.run(tool_ref, action, args, workset, idempotency_key)` | 绑定工具名 → 固定版本及动作说明；在指定工作副本运行动作 → `op_id`，完成后取退出码、输出摘要及产物引用 | 中高：首版预登记一个真实可用的检查工具即可。不做工具市场或任意 shell；使用固定版本，超时、取消、预算都随任务。 |
| 扩展 · P0 | `candidates.submit_baseline(target_ref, base_revision, baseline_ref, rationale, evidence, idempotency_key)` | 相对冻结父版本、替换一个获准目标的基线 → `candidate_id` | 高：复用候选、审计和门禁，仅增加类型化提议；不改变原 `submit(Candidate)` 对 `GenomePatch` 的要求。目标引用必须参与 Genome revision，不能用一条 memory 代替。 |
| 扩展 · P0 | `candidates.verdict(candidate_id)`、`artifacts.get(artifact_ref)` | 按候选查父/子比较的聚合结果、原因及 `report_ref`；凭获准引用取报告 | 高的是平台在干净环境按同一配置做成对验证，不是新增一个查询端点。无须 `ctx.promote` 或让策略运行隐藏用例。跨 Run 读取须校验权限、摘要和保留期。 |
| 扩展 · P0/P1 | `operations.get/wait/cancel(op_id)`；`agents.start(..., workspace=workset, ...)` | P0 让 CLI 长任务可查、可等待、可取消；P1 让已有 Agent 接受仓库副本并返回同类任务引用 | 中：保留一个任务生命周期。P0 策略可直接修改已授权副本，不必先建多 Agent 编排。 |
| 新增 · P1 | `telemetry.errors(source, window, cursor)` | 有界窗口 → 错误指纹、次数、脱敏样本引用和已知发布版本 | 中：若从工单和会话起步，可稍后接；若第一版以线上报错为入口，此项升至 P0。先做有界查询，不做通用日志语言。 |
| 新增 · P1 | `skills.resolve(name)`、`skills.read(skill_ref)`、`skills.invoke(skill_ref, inputs, workset, idempotency_key)` | 固定版本 → 指南或 manifest；仅对声明可执行入口的 Skill 返回 `op_id` | 中/高：读取指南与执行拆开。执行复用 CLI 的隔离与任务控制，但不把提示词型 Skill 当命令，也不安装到活跃 Bot。按实际依赖可先交付只读。 |
| 条件新增 · P1 | `work_queue.claim(key)`、`work_queue.finish(claim_ref, outcome)` | 对来源、指纹和基线组成的键限时认领；按结果完成或释放 | 高：涉及跨 Run 并发和过期重领。只有多个策略实例消费同一问题且上游没有可靠认领时才建；单次 Run 的幂等键不能替代它。 |

**共同约束。** 证据读取须区分 `denied`、`unavailable`、合法空结果及不完整结果；不得用空列表掩盖无权或未接入。提交候选和有副作用的执行在同一逻辑 Run 内以稳定幂等键重试，不因 `attempt` 变化重复执行。跨 Run 的认领是另一件事。可晋升的基线必须保证在其被引用期间可恢复；普通报告和临时 stdout 可按保留期过期，两者不能共用无条件清理规则。

## 五、先验证关键风险，再扩能力

1. **先验证最难且不能绕开的部分：基线能继承。** 用两个固定仓和一个受控检查工具跑通 `checkout → freeze → submit_baseline → verdict`。验证器用同一个 `checkout` 恢复父、子两组内容。销毁原容器并让默认分支前进后，接受且完成晋升时下一轮应得到新基线；拒绝时仍得父基线，回退后能恢复旧内容；并发候选不得覆盖已变化的父版本。没有这个证明，先接更多数据源也只是一次性任务。
2. **补齐首个策略的真实输入与作者体验。** 接一张获准的 Dima、一个非发起 Bot 的轨迹来源。验证同一策略只换绑定便能复用；另一个未授权的 Bot 被拒绝，历史截断有标记。CLI 重试不重复执行，测试失败与环境不可用分开报告。第一、二步合起来才算 P0 完成。
3. **按依赖扩展，而非一次铺满。** 需要从日志主动发现问题再接 `telemetry`；需要现有 Skill 才接对应读取或执行；需要并行消费才建设认领。暂不提供通用 shell、任意 Bot 查询、全局工具目录、Dima 写回、自动 PR/合并或晋升接口。它们不是证明 SPI 可用的前提，也不能从读取授权隐式获得。

已有契约依据：[策略注册属性](../../apps/evolution/src/avernet_evolution/core/evolution_strategy/registration.py)、[执行与上下文协议](../../apps/evolution/src/avernet_evolution/core/evolution_strategy/protocols.py)、[返回与判定类型](../../apps/evolution/src/avernet_evolution/core/evolution_strategy/models.py)、[作者 API 参考](../../apps/evolution/docs/strategy-api-reference.zh-CN.md)。
