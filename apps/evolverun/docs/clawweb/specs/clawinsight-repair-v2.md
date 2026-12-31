# ClawInsight 运行时任务修复设计（Repair V2）

2026-12-15 创建 · 2026-12-17 整合 · 归属 ClawInsight Repair

**会话自愈负责让原任务恢复推进，Repair 负责解决派单中指定的问题。** 两者共用执行、取证和审计能力，各自决定准入、调度、干预、验收和通知。用户侧统一称「任务修复」。

## 1. 背景与目标

TC 从用户反馈、线上 ERROR 等来源发现问题，聚合后初步归因。代码缺陷交给 AICoding，运行时问题统一派给 Repair。上游提供问题和证据，无需选择自愈或环境修复。

现有会话自愈已经能指导原 Bot、观察效果、修复环境并请 Owner 配合。老 Repair 擅长脱离会话调查环境，但每次都从调查、生成完整方案开始，简单问题也容易反复取证。V2 沿用自愈先核实现场、再选择处理手段的方式，保留复杂故障所需的调查深度和完整修复能力。

**同一个故障，验收目标取决于用户诉求。** 例如业务 CLI 调用失败，Bot 可以通过等价的 MCP 工具取到数据。

| 任务 | 如何处理 | 何时完成 |
| --- | --- | --- |
| 会话自愈，用户要查数据 | 指导原 Bot 改用可用工具，观察实际执行 | 查询阻塞解除，原任务恢复推进 |
| Repair 收到“帮我把这次数据查出来” | 复用同一套会话干预能力 | 核实原会话已给出所需数据 |
| Repair 收到“修好 CLI” | 核查原调用环境，按需修复 | 原执行入口能正常调用 CLI，替代查询成功不能结单 |
| Repair 收到“先给我数据，再修好 CLI” | 先挽回会话，保留已取得的结果，再处理 CLI | 两项目标分别有验证证据，避免重复跑业务 |

## 2. 架构与职责

```mermaid
flowchart TB
    D["实时会话诊断"] --> S["会话自愈 · session_recovery"]
    T["TC 维护平台"] -->|运行时派单| R["任务修复 · runtime_repair"]
    G["Agent 治理后端"] -->|授权派单| R
    T -->|代码缺陷| C["AICoding"]
    S -->|自愈效果| D
    R -->|按目标返回结果| T
    R -->|按版本返回结果| G
    S --> M["公共运行层"]
    R --> M
    M --> A["AIS 执行、租约、调度表读写与原子占额"]
    M --> B["会话、日志、运行环境、消息、操作与证据"]
    M --> N["通知发送与回调验签"]
```

### 2.1 共用什么，拆开什么

| 范围 | 公共机制 | 会话自愈 | Repair |
| --- | --- | --- | --- |
| 入口与准入 | 解析 Bot、Owner、运行实例与会话 | 诊断触发，沿用 Bot 开关、白名单、团队和高低保 | 接收 TC 或治理派单，无需诊断、故障 code 或自愈开关 |
| 任务与调度 | 存储、到期查询、分布式租约、占额事务 | 自愈任务、定时器、维护锁、分池与验效策略 | 独立任务、定时器、维护锁、单池与复查策略，详见第 3 节 |
| Agent | AIS 启停、心跳、执行监控、工具调用、证据与操作审计 | 自愈协议和 Skill，按 code 选手册，保留团队规则 | 独立协议和 Skill，按现场选通用手册，独立决定超时、重试和结束 |
| 交互与结果 | 发消息、卡片通道、回调验签 | 自愈模板、静默策略、诊断回传和统计 | 专属卡片、回调处理、群路由、审批、结果版本和分项验收 |

Avernet 的 [session-recovery](../../../clawweb/public/modules/clawinsight/server/services/repair/session-recovery/) 与 [repair-v2](../../../clawweb/public/modules/clawinsight/server/services/repair/repair-v2/) 分别依赖 [common](../../../clawweb/public/modules/clawinsight/server/services/repair/common/)，业务模块禁止相互导入。宿主按任务类型注册路由、维护定时器和 AIS 状态处理器。公共层接收业务传入的处理器，禁止根据请求内的可选字段猜测任务类型。

OCB 分别装配两套 Skill。Repair 初次执行、审批后续跑、重试和验效均使用 `clawevolve-repair-v2`。包内共用 runner 和工具实现，独立加载 Repair 的指令及阶段规则，无需安装自愈包或读取团队凭据。自愈及仿真保留原包配置。

### 2.2 决策边界

| 决策 | 会话自愈 Skill | Repair Skill |
| --- | --- | --- |
| 从哪里查起 | 原请求、失败操作、最新回复和任务进展 | 从派单目标选择最直接的证据，可以是会话、Trace、日志或运行状态 |
| 查到什么程度 | 能判断原任务是否受阻、如何安全恢复 | 能判断故障范围、修复对象、可行方法及验证入口。持续性故障可跨会话、跨时间核对 |
| 如何选择手段 | 有明确纠正方法时优先挽回原会话 | 依据目标选择消息、环境修复或两者结合。无需挽回会话时可直接修环境 |
| 何时停止 | 原任务恢复推进，按现有规则结束 | 逐项核验派单目标。仅要求恢复本次任务时，不追加长期治理 |

## 3. 存储、调度与限流

### 3.1 共用表，按任务类型隔离

`ce_tasks.task_type` 决定任务归属。两类任务共用 `ce_tasks`、`ce_steps`、对象存储和 `ce_repair_tool_calls`。Repair 的 [Repository](../../../clawweb/public/modules/clawinsight/server/repositories/repair/runtime-repair-repository.ts) 独立保存派单快照、执行步骤、方案、Owner 待办、验收结论和结果版本。按 ID 访问时校验类型和控制面，写入再校验操作权限和版本。

[调度表](../../../clawweb/public/modules/clawinsight/server/repositories/repair/task-schedule-repository.ts) `insight_session_recovery_schedule` 只保存调度所需的任务状态。新建和状态变更时在同一数据库事务内同步调度记录，显式写入主表对应的 `task_type`。终态任务完成释放和清理后移除调度记录，任务历史仍可查。

[v172 迁移](../../../clawweb/scripts/sql/runtime-repair-schedule-v172.mysql.sql) 增加非空列 `task_type`，存量行默认 `session_recovery`。到期索引为 `(control_plane_env, task_type, maintenance_kind, next_check_at_ms, task_id)`。扫描先按控制面、类型、维护类别和到期时间过滤，再排序、分页，防止一类积压挤占另一类的扫描名额。

### 3.2 两套定时器如何工作

| 项目 | 会话自愈 | Repair |
| --- | --- | --- |
| 维护入口 | [自愈维护](../../../clawweb/public/modules/clawinsight/server/services/repair/session-recovery/task-service.ts) | [Repair 维护](../../../clawweb/public/modules/clawinsight/server/services/repair/repair-v2/task-service.ts) |
| 扫描类型 | `session_recovery` | `runtime_repair` |
| 每个控制面内的维护锁 | `session_recovery_maintenance` | `runtime_repair_maintenance` |
| 到期处理 | 保留自愈配置刷新、分池、超时、重试、验效名额与清理策略 | 独立清理、Owner 超时、执行重试、占额重试和验效恢复 |

1. **触发。** 新单落库后立即尝试派发。两套定时器各自每 120 秒触发维护，同一进程内各自跳过尚未结束的上一轮。Repair 无需等待诊断服务唤醒。
2. **抢锁。** [公共维护逻辑](../../../clawweb/public/modules/clawinsight/server/services/repair/common/maintenance.ts) 按控制面和业务锁名获取 120 秒租约，每 20 秒续租。每类同一时刻只有一个实例维护，两类可由不同实例并行处理。失锁停止继续派发，后续由持锁实例接管。
3. **扫描。** Repair 固定本轮截止时间，依次扫描 `cleanup`、`owner_expiry`、`normal`，每类最多 100 条。先核对已结束执行并释放占额，再处理到期 Owner 待办，最后恢复到期验效、重试或补派。活跃执行由执行监控跟踪，避免重复启动。
4. **续接。** 同一任务保留已完成动作和证据。可重试的执行失败按 20 秒、60 秒设置下次可重试时间，实际派发取决于维护扫描和可用额度。单条处理出错时安排复查，不中断整批。

### 3.3 独立并发池

`ce_app_config` 中启用 `runtime_repair_quota`，配置示例为 `{"bot": 5, "total": 1000}`。两项均为正整数。Repair 不按团队分池，不借用自愈额度。

- **计数范围。** 单 Bot 按 Owner、Bot、目标环境计数。全局统计同库所有 `runtime_repair` 占用，跨实例共享。预发和生产共库时共享额度，维护锁和到期扫描仍按控制面隔离。
- **占额。** [占额事务](../../../clawweb/public/modules/clawinsight/server/repositories/repair/task-capacity.ts) 锁定配额配置，原子检查两级上限并登记占用。新建、重试、审批或权限确认后续接、验效恢复均遵守同一上限。原单已持有的名额不重复扣减。
- **释放。** `held` 和 `releasing` 均计入占用。等待人工、等待验效或结束时，核实执行退出再释放。释放后续跑需重新占额。
- **超限和异常。** 新单超限返回 `429`。配置缺失、禁用或无效时记录错误，新单返回 `503`。已受理任务若无法重新占额，保留进度并延后调度。已运行任务可收尾，自愈按原策略运行。

## 4. 派单与目标定位

### 4.1 TC 接口

派单和结果查询都通过宿主核验登录身份。未登录返回 401，权限不足返回 403。全局管理员和接口白名单中的用户可跨 Owner 派单、查询结果。Bot Owner 可查询自己的结果，单凭 Owner 身份不能派单。

白名单使用 `ce_app_config` 的 `runtime_repair_api_allowlist`，例如 `{"user_ids":["100001"]}`。按已核验的用户 ID 精确匹配。缺失、停用或格式错误时不授予额外权限。白名单不授予任务详情、审批、确认或终止权限。

`POST /api/insight/v1/internal/monitoring/repairs` 接收内部派单。请求体为 JSON，最大 32 KiB，仅接受下表字段。反馈人可以与当前 Owner 不同，派单不赋予操作或审批权限。

| 参数 | 要求与用途 |
| --- | --- |
| `event_id` | 必填。一次故障使用稳定的事件 ID。同控制面同事件重投返回原任务，请求内容冲突返回 409。关联同一诊断时沿用其事件 ID |
| `target.bot_id`、`target.entity_id`、`target.env` | 必填。标识 Bot、当前 Owner 和目标环境。反馈人可以与 Owner 不同，由 CW 解析引擎 |
| `target.stage` | 服务 Bot 发布阶段，取 `draft`、`verify` 或 `online`。关联诊断未提供时必填。个人 Bot 省略全部三个服务字段 |
| `target.release_version` | 可选。故障时的发布版本，如 `V12`，非草稿阶段与当前版本不符返回 409。草稿阶段仅用于请求幂等校验 |
| `target.instance_id` | 故障设备 ID，格式为 `DEVICE-` 加 32 位小写十六进制数。多实例 BaaS 与非 TeClaw Caller 需指定或由关联诊断补齐 |
| `description` | 必填。说明故障现象、目标和验收标准 |
| `diagnosis`、`fault_at_ms` | 可选。已有初步分析和故障发生时间，时间单位为毫秒 |
| `trace_id`、`session_id` | 可选。定位执行轮次及物理会话，无需传逻辑会话键 |

| 目标 | `target` 示例 |
| --- | --- |
| 个人 Bot | `{"entity_id":"100001","bot_id":"demo","env":"pre"}` |
| 单实例服务 Bot | `{"entity_id":"100001","bot_id":"service","env":"prod","stage":"online"}` |
| 多实例服务 Bot | `{"entity_id":"100001","bot_id":"multi","env":"prod","stage":"online","release_version":"V12","instance_id":"DEVICE-0123456789abcdef0123456789abcdef"}` |

[接单逻辑](../../../clawweb/public/modules/clawinsight/server/services/repair/repair-v2/intake.ts) 用 `runtime_repair`、控制面环境和 `event_id` 生成幂等键和 `RR-` 任务 ID。接口环境与目标 `env` 分开指定。落库后返回 HTTP `202` 和 `{"task_id":"RR-…","status":"accepted"}`。同内容重投返回原任务，无需重复占额。请求内容冲突返回 `409`，字段无效返回 `422`。

服务 Bot 可从同事件诊断补全实例身份。显式参数与诊断冲突时停止。宿主按 Owner、Bot、目标环境和运行身份核验 Trace 或物理会话，二者同传须指向同一原会话。有会话线索却无法唯一确认时返回 `409`。无会话的环境任务禁止读取会话或发消息。接单时冻结实例和引擎，执行前重新核实。

### 4.2 Agent 治理接入

[治理后端](../../../clawweb/public/modules/clawinsight/server/services/insight/governance-repair.ts) 处理用户发起、管理员代办和持续授权，通过宿主内的 `submit` 和 `result` 调用同一套 Repair 业务。前端只调用治理后端。

| 环节 | 治理侧职责 |
| --- | --- |
| 授权 | 校验改进项 Owner、代办原因与授权范围，目标限定为该 Owner 的个人测试 Bot。跨 Bot 需明确确认，只传脱敏证据摘要，不把来源 Bot 的会话当作目标会话 |
| 派单 | 由稳定请求标识生成带 `governance:` 前缀的 `event_id`，将实际对象映射为 `target`，将现象、方向和验收要求写入 `description`。创建时关联改进项与任务，保存证据快照和授权审计 |
| 验收 | 按结果版本幂等更新进度。解决后进入治理验收，未解决时保留原因。派单失败明确返回失败，禁止回退创建 `full` 进化任务 |

治理负责规则、授权及改进项状态，Repair 负责修复和返回结果。治理授权不能替代环境变更审批。

## 5. 调查、修复与验效

### 5.1 调查范围

启动时只提供通用手册的名称、适用场景和路径。模型按派单与现场证据决定是否读正文，可补读多份。手册不授予权限。Repair 不按诊断 code 路由，不加载团队手册。

Agent 先从派单中明确用户期望、实际现象和验证方法。上游给出的失败位置、原始回执和诊断可以缩小调查范围。已有证据覆盖同一对象、时间和入口时直接复用，涉及当前状态或写入安全时再核实。单条 ERROR 或上游推测不能单独证明需要修改环境。

**每次扩大调查范围前，先判断查询结果会改变哪个决定。** 只有仍影响修复对象、处理方法、授权风险或验收结论的缺口才继续查。已有安全解法即可处理。用户明确要求解释原因，或不同原因会导致不同修法时，再深入历史、配置加载链路或对应版本源码。

例如原会话报 `command not found`，先查原命令及实际执行环境。若已确认程序存在、原进程找不到它，且已定位正确的配置归属，就可以出方案。独立 Shell 能运行该命令，只能证明该 Shell 的状态。安装者、安装日期等不影响修法时不再追查。

公共工具自动保留调用和回执。Repair 在作出处理决定和验效时引用关键证据，保留事实与推断的区别，不要求模型每次只读调用后单独提交结论。没有明确安全路径且继续查询不会改变决定时，说明缺口并停止干预。

### 5.2 状态流转

[Repair 状态机](../../../clawweb/public/modules/clawinsight/server/services/repair/repair-v2/task-state.ts) 分开记录任务状态 `status` 和执行阶段 `phase`。受理后从 `running / assess` 开始，按派单确定 `session`、`runtime` 或两项目标。

| 现场判断 | 处理与下一步 |
| --- | --- |
| 原任务已恢复或正在推进 | 核实实际交付，避免重复唤醒。还有明确的环境目标时继续调查 |
| 一条指引能解除阻塞 | 向原会话发送，取得投递回执后进入 `observe`，分别核实触达、Bot 响应和交付 |
| 效果未知 | 继续观察。首次到期仍未知进入 `waiting_effect`，由维护任务恢复原单。再次到期仍未知以 `unresolved` 结束。没有回复不能作为改环境的依据 |
| 已证实环境故障 | 直接进入 `plan`。混合任务已交付数据但环境仍失败时，保留会话证据，继续处理环境 |
| 缺权限或需审批 | 进入 `waiting_owner`，按第 6 节区分权限待办与方案审批。超时结束，待办失效 |
| 缺材料、证据不足或平台代码缺陷 | 分别转交 Owner、请上游补证、交 TC 转派 AICoding，保留失败入口、复现条件、证据和已做处理 |

会话干预或涉及原会话的环境操作前，从失败操作补读到最新现场。用户主动续聊时让路，禁止另换会话或忽略原会话继续写入。消息已被接受或回执未知时禁止重发。核实触达须匹配本次投递，人工推进不能算作 Bot 的响应。

### 5.3 环境方案、审批与执行

1. **形成方案。** 说明异常如何影响原入口、操作对象、执行人、依赖顺序、风险、回退条件和验证方法。按目标能力调查依赖、进程、引擎配置和 Cron。MCP 和用户 Skill 的变更交 Owner，Cron 仅走已授权接口。
2. **审批。** Owner 在修复详情中确认配合事项并审批。方案摘要值 `plan_digest` 绑定任务、版本、实例指纹和方案内容。批准进入 `apply`，附反馈退回时重新出方案，直接拒绝则结束。方案或目标改变后旧审批失效，不能沿用。
3. **执行。** 复核当前目标和授权，按批准范围执行，保留回执与回退记录。结果未知时先查现场并对账，禁止盲目重放或改用另一套方案。
4. **验效。** 进入 `verify`，从原失败入口或覆盖相同条件的低风险入口验证。需要时指导原 Bot 从中断处继续，禁止为验效重复触发通知、提交或扣费。

### 5.4 每个目标需要什么证据

- **会话交付。** `session` 需引用干预后成功的原会话或轨迹读取，确认用户要求的结果已交付。仅有消息投递成功不能结单。
- **环境恢复。** `runtime` 需引用成功的 `runtime_inspect` 或 `logs_search`，核实原故障已解除。会话历史、写入成功、替代工具成功均不足以证明原入口恢复。
- **恢复后复查。** 权限确认、验效恢复或环境写入后，对尚待核实的目标取新证据。纯环境任务即使带会话线索，未投递消息时也可用新的运行证据验收。混合任务不得丢弃已声明目标，已核实的交付可保留原证据。
- **MCP 工具发现。** 区分服务配置、可列出工具、业务调用成功三个目标。支持 `mcp_list_tools` 时，按准确服务名只读列举，Owner 处理后用新的请求 ID 复查。确认目录完整、非空，指定工具精确匹配，参数按需查 `mcp_schema`。列举成功只证明工具可发现，业务交付仍需实际证据。

### 5.5 跨业务防重与未知写入

[防重逻辑](../../../clawweb/public/modules/clawinsight/server/repositories/repair/ticket-write-guard.ts) 在同一控制面、Owner、Bot、目标环境和实例指纹下，以相同事件 ID 或相同 Trace 加故障时间识别同一故障。仅会话或报错相同不足以合单。Repair 可只读引用同一现场、同一事件和原会话的真实自愈进展。双方独立验收，禁止互写任务与结果。

同故障已有在途任务时优先核实已有进展。成功动作按获批操作和对象防重。不同故障在同一实例上的冲突环境写入也要互斥，跨服务进程由事务和操作回执共同保证。执行中写入结果未知时用 `reconcile_write` 核实。

原任务在环境写入中被停止时，原回执保留为 `unknown`。停止执行、等待超时或新建工单都不解除互斥。后续任务可以先用 `runtime_inspect` 只读核查现场。Owner 在两单详情的证据中取得原操作和后续读取的调用 ID，确认原操作已结束及是否生效。

终态任务由 Owner 调用 `POST /api/insight/v1/repairs/:taskId/reconcile-write`。使用 Owner 登录身份，提供 `sourceToolCallId`、`evidenceToolCallId`、`outcome`（`applied` 或 `not_applied`）及 `summary`。核验原任务终态、取消时的远端停止结果、当前 Owner、控制面及实例。读取必须来自同一现场的另一真实 Repair 任务，登记时间晚于未知回执落账，且读取成功。无法证明先后时重新读取。

核实只追加不可变回执，保留原任务终态，不恢复执行或重放操作。同一请求返回同一回执，冲突结论拒绝。已生效的操作仍受同故障防重约束，确认未生效的操作可由后续任务按其独立审批执行。

## 6. 用户入口与通知

CW「我的任务 → 修复」按 Bot Owner 展示 `runtime_repair`，列表、状态筛选和总数使用同一范围。详情路径 `/evolve/repair-runs/{task_id}`，提供方案审批、证据、时间线和反馈。原会话链接仅在能够定位时提供。CW、TC 沿用现有导航。

| 场景 | Owner 私聊 | 后续处理 |
| --- | --- | --- |
| 语雀权限不足、MCP 未配置或未激活、服务或工具缺权限 | 权限卡「已处理，继续任务」 | 生成独立 `ownerRequest`。确认后更新按钮状态，同单回到 `assess` 重新取证。确认本身不代表恢复 |
| 缺少只有用户能提供的材料 | 提醒卡，引导回原会话补充 | 以 `owner_handoff` 结束，不生成权限待办，不代用户续聊 |
| 环境方案待审批或配合 | 方案卡，跳转修复详情 | 按方案版本审批，权限确认不能替代审批 |
| 其他转交、未修好、普通进展、成功或失败 | 静默 | 通过详情与结果接口查询 |

[通知配置](../../../clawweb/public/modules/clawinsight/server/services/repair/repair-v2/notification.ts) 使用 `ce_app_config` 的两条独立记录。

- `runtime_repair_cards` 按控制面配置 `template_id` 和 `callback_route_key`。当前环境的配置不完整或未启用时不发私聊卡。回调验签后按控制面、任务和待办定位，由 Repair 核验 Owner、请求 ID、状态、有效期及实例。重复确认不重复续跑，旧待办不能确认新事项。
- `runtime_repair_notification_routes` 统一配置群通知开关和当前环境路由，不设置 Bot 或团队覆盖。未启用、未配置或路由无效时默认不发群消息。群通知仅含事项标题和修复详情链接，更新卡片不重复发群。两种通道互不依赖。

自愈继续使用原有卡片、回调、群路由和静默策略。Repair 不读取自愈通知配置。

## 7. 任务结果与数据隔离

`GET /api/insight/v1/internal/monitoring/repairs/{task_id}` 在派单控制面查询，权限见第 4.1 节。[路由](../../../clawweb/public/modules/clawinsight/server/routes/repair-v2.ts) 只读返回 [Repair 结果](../../../clawweb/public/modules/clawinsight/server/services/repair/repair-v2/ticket.ts)，重复查询不会推进状态。结果由 Repair 自己的任务、时间线和验收记录生成，不从自愈任务拼装。

| 字段 | 含义 |
| --- | --- |
| `event_id`、`task_id`、`version` | 上游事件、修复任务与结果版本。按任务和版本幂等消费 |
| `status`、`phase` | 执行状态与阶段。`running`、`waiting_owner`、`waiting_effect` 继续查询，`completed`、`failed`、`canceled` 停止轮询 |
| `outcome` | 处理中为 `processing`、`waiting_owner` 或 `unknown`。终态仅 `resolved` 表示修复成功 |
| `goals.session`、`goals.runtime` | 按已声明目标返回 `effect`（`recovered`、`not_recovered`、`unknown`）与 `evidence_ids` |
| `unresolved`、`nextActor` | 已有分项目标时列出尚未恢复的项目。需接手时标明 `owner` 或 `upstream` |
| `summary`、`evidenceIds`、`detailUrl` | 进展或结论、证据引用和修复详情 |
| `ownerReview` | 可选评价，含 `correct`、`reason`、`evidenceIds`。评价保留在原单，不自动重启或授权新动作 |

**只有全部目标都有恢复证据，且本次修复达成目标，才返回 `resolved`。** 例如数据已交付、CLI 仍待审批时，保留 `session` 的交付证据，`runtime` 留在 `unresolved` 中，整单等待 Owner。`completed` 也可能表示无需处理或已转交。

其他终态区分无需处理 `no_action_needed`、转交 Owner `owner_handoff`、用户续聊 `user_continued`、代码缺陷 `code_defect`、缺证 `need_more_info`、未解决 `unresolved`、执行失败 `failed` 和取消 `canceled`。

自愈列表、事件关联、诊断摘要、TC 诊断自愈记录、筛选项和总数只关联 `session_recovery`。Repair 日志、告警和统计按修复任务及分项目标独立记录。禁止写入 `self_healing_results` 或诊断效果，禁止计入自愈离线明细、分子或分母。原诊断和真实自愈记录照常保留。

## 8. 切换与回归验收

### 8.1 切换顺序

1. 固定自愈准入、团队与高低保、手册、状态流转、效果回传、卡片和列表统计基线。先执行 v172，核验列、默认值和索引。
2. 准备独立 `clawevolve-repair-v2.tar`、配额与按需启用的通知配置。冻结旧入口，核清并收尾在途任务。切换期间暂停派单，确认宿主和执行包均就绪，再启用独立接单与调度。
3. 老版 Bot 修复 `repair` 退役，移除 `/api/repair/v1`、旧服务注册、专属 Skill、创建页与详情页。保留历史数据，不迁移、不双读，不为旧任务或此前的测试单保留执行分支。
4. 治理接入前联调授权、派单、结果关联与验收。需要停用 Repair 时先停止新派单并收尾存量执行，保留自愈服务。回退到无法识别任务类型的版本前，确认没有在途 Repair 占用。

### 8.2 验收标准

| 场景 | 通过条件 |
| --- | --- |
| 工具参数错误，原会话已有失败回执和正确用法 | 直接指导并观察原会话，不做无关的环境巡检、源码调查或空审批 |
| 同一 CLI 故障，分别派“取数据”“修 CLI”“两项都做” | 按第 1 节给出三种处理结果，替代路径不会掩盖 CLI 故障 |
| 没有会话的启动故障，日志不足以区分两种修法 | 补查影响决策的运行状态，经方案卡进入详情审批，执行后验证原入口 |
| Owner 驳回、配合后续接、审批后目标变化 | 反馈带回原任务，权限确认不代替审批，旧批准不能用于新目标 |
| 用户续聊、消息晚到、写入结果未知 | 分别让路、继续观察、核实回执，无重复干预和错误归因 |
| 上游重投、诊断和派单同时命中、重复查询 | 同单可查，重复动作只执行一次，查询不重启修复 |
| 同一 Bot 混合派单 | 关闭自愈仍可独立派 Repair。两类满载互不占额，分页无互相挤占。失锁停止，新持锁者接管无重复派发 |
| 配额为 5 / 1000 | 同 Bot 第 6 个、全局第 1001 个并发请求返回 `429`。多实例抢最后一席仅一个成功。释放未完成仍计数，缺配置拒绝新增占用 |
| 权限、补料、方案及静默场景 | 卡片和链接匹配任务。权限确认后同单续跑，旧回调无副作用。补料不误续聊，方案需审批。无群路由时群内无投递 |
| MCP 未配置，Owner 处理后恢复 | 复查真实工具目录且符合目标，配置存在或旧证据不能替代复查。工具发现和业务交付分别判定 |
| 自愈与 Repair 数据隔离 | 对比自愈基线，Repair 不新增自愈列表记录、诊断回传、统计或通知。原有静默条件继续生效 |
| 治理三类派单 | 只创建 `runtime_repair`，重投和重复查询不重复推进验收，失败不创建 `full` 任务 |

用相同输入回放简单会话、复杂环境和证据不足三类案例，对比首次有效处理耗时、无关查询、错误归因和原入口验效结果。离线回放只验证判断，消息投递、钉钉交互、环境写入及恢复效果单独做受控验收。

### 8.3 核对依据

整合基线为 Avernet `a81b205c85`。任务隔离、MCP 工具发现和派单参数分别见 [#5277](https://github.com/inclusionAI/Avernet/pull/5277)、[#5310](https://github.com/inclusionAI/Avernet/pull/5310) 和 [#5313](https://github.com/inclusionAI/Avernet/pull/5313)。本次只整合设计与验收要求，按源码核对接口、调度和通知边界。上表不代表各环境已完成验收。

回归用例见 [Repair 闭环](../../../clawweb/public/modules/clawinsight/server/services/repair/repair-v2/__tests__/closed-loop.test.ts)、[配额](../../../clawweb/public/modules/clawinsight/server/services/repair/repair-v2/__tests__/quota.test.ts)、[分项目标](../../../clawweb/public/modules/clawinsight/server/services/repair/repair-v2/__tests__/repair-goals.test.ts) 和 [跨任务防重](../../../clawweb/public/modules/clawinsight/server/repositories/repair/__tests__/ticket-write-guard.test.ts)。自愈基线见 [会话自愈设计](clawinsight-session-recovery.md)和[自愈合同](../../../clawweb/public/modules/clawinsight/docs/session-recovery-contract.md)。
