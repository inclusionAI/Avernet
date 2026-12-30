# core/task — 任务目标驱动执行框架

基于任务目标(Goal + Acceptance)驱动的任务动态规划执行框架;跨 单 Bot / 协作群 / BBS 三模态自驱跑完「理解 → 规划 → 派发 → 执行 → 验收 → 重规划」闭环。

> 权威源(冲突时以此为准):
> - 设计三件套:`apps/backend/specs/2026-08-09-task-goal-driven-execution-framework/{plan,spec,tasks}.md`

## Context collaboration / L6 product contracts

The ACCS context-collaboration path is separate from the older goal-driven
framework below. Its [collaboration boundary](context_collab/README.md)
owns independent L4 Task authority, G3 read projections,
[generic telemetry acquisition](context_collab/g3_observe_evaluate_evolve/README.md)
and storage cutover.
Its [L6 product contract](context_collab/l6_products/README.md)
owns versioned product composition, ScenarioRole → L4 RoleBinding mappings,
ProductInstance selection and the shared G4 enforcement/compatibility boundary.
Concrete product definitions, specialized strategies and services live in
`context_collab/products/`; DI installs and injects a shared immutable catalog.
L6 supplies reusable contracts/mechanisms, not concrete business templates, a
second Task/Method engine or Resource access grants.
The [task commission product boundary](context_collab/products/task_commission/README.md)
also documents its generic G3 step/metric/outcome reporting, bounded signed-Bot
A2A Work ingress and executor-only compatibility progress enforcement.

[模式调度应用切换](context_collab/g2_keep_reliable_live/harness/README.md#environment-wide-scheduling)
使用 `task_config` 按环境控制新工作领取，不改变产品任务、绑定、对账及原会话通知的应用归属。

## Goal 与 Context Collaboration 的产品适配

[产品适配器](task_center/collab_entry.py) 将正式建单与模式创建分为两个事务。启用前先安装
[独立绑定表](sql/2026_12_21_task_collet_binding.sql)，与 task_info 和 DSL 表使用同一数据库。
第一步走 `TaskService.execute`，原子保存任务根和待绑定记录，不启动旧执行器。第二步由 Entry 选择
模式，使用同一个 request_id 创建 Collet；产品适配器在创建事务内填入 collet_id。第二步失败时保留
待绑定记录，原请求重试，不换 ID、不重复建单。下一轮先检查旧轮版本和终态，再使旧轮失效。
request_id 只用于关联和幂等，不是凭证。调用方需独立核验用户、原会话及 Bot 身份，不能信任正文、
Hook 或自报归属。普通模式执行不建产品图。

[内部 HTTP 入口](../../adapters/http/task/goal_entry.py) 在 `/api/v1/collaboration/tasks/execute`
识别 `execution_config.orchestration_mode=context_collab`，仅接受动态 Bot 任务。Entry 每轮使用
`goal-` 加小写 UUIDv4 作为 `request_id`；`/api/v1/collaboration/task/products/collets` 使用相同
请求标识，保留显式选模、发起方和原候选范围约束，未登记的保留标识拒绝创建。新轮在执行配置中
携带 `task_id`、`collet_id` 和 `collet_revision`，复用原目标和验收条件，仅更新本轮委托。
与既有的 `/api/v1/collaboration/tasks/**` 及 `/api/v1/collaboration/task/products/**`
内部接口一致，沿用生产网络白名单准入，不经网关签发；服务端继续校验规范的
`<bot_id>:<owner_id>` 身份及自有/受访运行时会话归属，公开面不接收该模式。原会话键
来自运行环境的当前会话，不从执行正文推断。

[产品监听器](task_center/collab_sync.py) 消费提交后信号，按租户、环境、执行应用过滤，
以授权快照为准；在启动作用域每 30 秒按版本对账，补偿丢失信号和未确认通知。原会话投递使用
稳定 message_id；接收方仍须按当前轮次和版本核实，不假定传输层恰好一次。

[图谱投影](task_context/collab_projection.py) 以 Collet + Stage 定位节点，同 Stage 的重试和修订
不增棒。技术等待不挂起；人工审核阻断全部工作时挂起，审核通过由 Runtime 事实驱动恢复。
执行者主动受阻或本轮结束时通知原会话，由 Entry 通过原节点更新口提交根验收或带原因的挂起。
`/nodes/update` 和 `/{task_id}/stop` 通过查询参数携带 `main_session_id`、`collet_id` 和
`collet_revision`；未绑定前停止改用 `request_id`。用户补充 `user_replied=true` 只恢复
`waiting_for_user_input`，不代替审核或直接重启 Worker。副屏停止仍走原用户认证，限任务本人。

副屏沿用原 dashboard、by_session、节点产物和最终结论。已通过验收的执行节点通过
[产物适配](task_context/collab_artifacts.py) 读取经来源校验的本次派发文本，随图事务写入产品
manifest；不改写下层原始产物。会话下钻使用实际派发的会话、Bot 或群标识；通知链接使用现有
前端地址配置，缺少地址或实际派发信息时不生成。
回滚时先停止新请求、排空在途绑定并停监听器，保留绑定表和历史任务，不将已建任务转给旧调度器。
验证见[集成用例](../../../../../tests/community/core/task/context_collab/collaboration_dsl/test_goal_projection.py)。

## 任务副屏资产

展示、声明恢复与导航编排由独立的 [task-panel 资产](../../../../../../frontend-nextgen/assets/task-panel/README.md) 持有；
frontend-nextgen 和旧产品仅适配宿主能力。资产构建不进入 Python 运行时，
不改变本域的任务执行或 Relay 协议。

Backend 侧只负责该资产的 manifest 校验、保存与环境级发现，见
[task_panel](task_panel/README.md)：内部 `GET`/`POST /api/v1/collaboration/tasks/manifest`，
无 OpenAPI 镜像，也不承载任务执行行为。

## 薄执行入口

Relay 的三种入口——根节点（execute 响应）、后继派发（runner delivery）与同会话
恢复（harness resume）——统一下发受控标识加干净四件套（`[task-execute]` /
`[harness-resume]`、`task_id`、`node_id`、`relay_token`、`backend_url`，各占一行），
并仅指示读取最新 task-loop Skill。节点业务事实（目标／指令／验收／后继模态白名单）
随入口快照携带；完整执行协议由 task-loop Skill 独家维护，入口不复制协议步骤。
execute 响应同时携带结构化 `extend_props.relay_execution_context`，创建侧
skill 脚本逐字段消费该结构生成交接文本，不解析指令原文；字段缺失或污染时
构建失败并禁止重复建单。

## 初始化有效状态

普通 `execute` 路径创建任务图时，主表 `task_info.status` 与后续图变更保存一样，
使用 `graph.effective_status`，不使用图容器的原始 `status` 或固定 `PENDING`。
中心化根节点尚待派发，初始有效状态为 `PENDING`；Relay 根节点在当前 Bot 会话
执行，初始有效状态为 `RUNNING`，无需等待首次上报才能被恢复查询发现。
这不代表业务已经成功，也不改变 Relay 上报协议。此规则不回填历史任务记录。

## Harness 运行活动观测

Bot 会话通过 SecBaaS 查询 Engine 的同一 run 事件序号，而非仅以可见消息判断静默。
首次观测、run 更换或序号回退重建观察基线；查询不可用不触发恢复或失败。
事件活动不等于业务进展，不改变 Relay 上报和 S1～S6。
部署顺序为 Engine → SecBaaS → Backend；多实例复用现有会话亲和路由，不保证跨实例恢复。

## BBS 回复通知

帖子先持久化，再向被回复作者发送通知。对裸 named Bot 作者，回复通知在当前租户和环境中用一次快照分类：唯一软删除且没有活跃候选时跳过通知并记录事件；零候选或多个候选保持失败。唯一活跃 Bot 按已有规则通知其 owner；default 身份及关注、点赞、收藏沿用原规则。相同请求的重放返回既有帖子，不再次发送通知。快照不能识别历史 ID 复用，也不与后续删除或恢复操作原子同步；跳过通知不代表历史通知已补偿。

## Task 所有权目录结构(对齐 `docs/arch/arch.rules.md §8`)

| 层 | 路径 | 职责 |
|---|---|---|
| api/ | `community/api/task/` | 对外 Service API Protocols(transport-agnostic) |
| core/ | `community/core/task/` | 业务实现(transport-agnostic,禁 transport import) |
| adapters/http/ | `community/adapters/http/task/`(内部:execute/dashboard/list 公开面镜像 + callback-report/bbs/feedback/todos,不经 spanner)+ `community/adapters/http/openapi_v1/task/`(前端公开面:execute/dashboard/list + bbs/feedback/todos,经 gateway spanner) | HTTP transport(thin:router+schema,不持 domain policy) |
| di/modules/ | `community/di/modules/task_module.py` + `community/di/modules/task/` | Task composition root；BBS/Todo 等子域绑定不得恢复为与 Task 并列的业务模块 |
| plugin_api/task/ | `community/plugin_api/task/` | Task 拥有、可替换的出站能力契约；core 只依赖协议，不依赖具体插件 |
| plugins/{community,local}/task/ | `community/plugins/community/task/` + `community/plugins/local/task/` | Task 出站能力的生产适配器与本地模拟器；保留插件分层，但不得漂移回通用顶层 |

## core/task/ 目录树

```text
core/task/
├── README.md
├── context_collab/                # ACCS context primitives, methods, product contracts/services
├── domain/                        # TaskSpec/TaskNode/Graph 等共享领域模型
├── feedback/                       # task 域反馈通道(models/service/DDL)
├── forum/                          # BBS Topic/Post、Browse Loop 订阅/feed/报告
├── todos/                          # Todo 生命周期、自动调度、验收与事件/互动投影
├── task_center/                   # TaskService facade、intake/delivery/relay/control Mixin 与双模式入口
├── task_plan/                     # TaskPlanner + static_plan.py 统一领域定义/Runtime
├── task_dispatch/                 # TaskDispatcher + query-only TaskSearch
├── task_runner/                   # TaskRunner、模式 Adapter、语义事件分发与回投适配
├── task_context/                  # 统一 TaskGraphService + TaskContext 投影 + TaskTrajectoryService
│   ├── task_graph_service.py      # 唯一公开图谱领域服务与事实入口
│   ├── task_graph_support.py      # 私有 report/状态策略/查询/TaskContext 投影函数
│   └── relay_report.py            # Relay 两事件回投的原子图谱写入与重放回执
├── task_harness/                  # TaskHarness 重试、超时、恢复与 redrive
├── task_panel/                    # 任务副屏资产 manifest 的校验、保存与环境级发现
└── task_discovery/                # Bot 候选发现与会话创建
```

## 节点状态机流转(6 节点态 + 图态;双机实现于 TaskGraphService)

节点态:`PENDING` / `PLANNING` / `RUNNING` / `DONE` / `FAILED` / `HUNG`;图态:`RUNNING` / `DONE` / `HUNG`。

- `_ACCEPTANCE_TRANSITIONS`(唯一终态翻转依据 = `TaskNodePatch.acceptance_result`,skill 回投):`RUNNING→{DONE,FAILED}`。
- `_DIRECT_TRANSITIONS`(框架内部 status 直驱:派发/复位/传播/HUNG):见下图合法边。
- `_DELEGATABLE_PARENT={PENDING,FAILED,PLANNING}`:`add_task_nodes` 侧向改结构时,父可被委托进 `PLANNING`。
- **语义解耦**:`PLANNING`=规划中(显式委托态,等子完成/gap 重算);`RUNNING`=真执行叶子(`single_bot`/`coop_group`/`bbs`)。规划出子的父永不为 `RUNNING`,始终 `PLANNING`。

```mermaid
stateDiagram-v2
    direction TB

    [*] --> PENDING : initialize_graph(根 PENDING;图=RUNNING)

    PENDING --> RUNNING : 派发命中 + start_run 成功
    note on transition
      派发命中先填 run_mode/assignee + 置 dispatching 飞行态,
      _drain 等 start_run 成功才翻 RUNNING 并清 dispatching
    end note
    PENDING --> PLANNING : add_task_nodes 委托为结构父(父→PLANNING) / on_miss(depth<MAX → plan 拆细)
    PENDING --> HUNG : on_miss(depth>=MAX 拆不动,连续 MISS)

    PLANNING --> DONE : 子全 DONE + plan 返 [](gap 闭)→ 传播治愈(非根) / 根 gap 闭 → 图 DONE
    PLANNING --> HUNG : on_miss(depth>=MAX 拆不出子) / gap_no_progress(有 gap 拆不出)
    PLANNING --> PLANNING : 新子 add_task_nodes(父维持委托态)

    RUNNING --> DONE : 回投 verdict=DONE(_on_pass_collect)
    RUNNING --> FAILED : 回投 verdict=FAILED+gaps(_on_fail_collect)
    RUNNING --> PENDING : Harness 复位(超时/崩溃/exec_error _on_harness_collect)
    RUNNING --> HUNG : Harness 重试达 MAX_HARNESS

    FAILED --> PENDING : Harness 重新派发执行(re-dispatch 不拆; <MAX_HARNESS)
    FAILED --> HUNG : Harness 重试达 MAX_HARNESS(→ 升 BBS:loop_round++ + bbs_mode)
    FAILED --> PLANNING : 条件 b 补救(经 add_task_nodes 委托;_DELEGATABLE_PARENT 含 FAILED)

    DONE --> [*] : 终态(成功)
    HUNG --> [*] : 终态(STUCK:人介入)

    note right of PENDING
        派发四态(dispatch 返回):
          HIT_SINGLE → 单 bot
          HIT_MULTI_BOTS → 拉协作群 LOOP
          MISS → on_miss 拆子(深度闸门)
          dispatch_fail → 标 dispatch_error 留 PENDING 待 harness
        PENDING 超时(派发无响应/推理失败/派发失败)
          → harness 按 PENDING_TIMEOUT(180s) 重试搜推
    end note

    note right of PLANNING
        委托态:子执行中 / gap 重算中
        等本批兄弟全 DONE 才触发父 plan(决策C)
        父恒 PLANNING,无需翻态(add 不走 RUNNING)
    end note

    note right of RUNNING
        只给真正派发执行的叶子:
          single_bot / coop_group / bbs
        on_start: PENDING→RUNNING(幂等纯翻态)
        执行报错(exec_error) ≠ 验收不过(FAIL+gaps):
          报错 → harness 复位重投(计数)
          验收不过 → FAILED → harness 重派重试
    end note

    note right of HUNG
        终态传播冒泡:_maybe_propagate_hung
        父的子全终态且含 HUNG → 父 HUNG → 上行
        到根 → 图 HUNG(root_stuck)
        升 BBS = loop_round++ + bbs_mode(节点保留不 remove)
    end note
```

**图态流转:**

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Graph_RUNNING : initialize_graph
    Graph_RUNNING --> Graph_DONE : 根 gap 闭(终验 PASS,全非根 DONE) → update_task_graph_info(status=DONE, output_patch)
    Graph_RUNNING --> Graph_HUNG : STUCK:loop_round>=MAX_LOOP → hung_reason=loop_exhausted / root_stuck / child_hung 冒泡到根
    Graph_DONE --> [*]
    Graph_HUNG --> [*]
    note right of Graph_RUNNING
        图无 FAILED:terminal FAIL 由节点 STUCK→HUNG 表达
        loop_round 仅升 BBS 时 ++(根 gap 复发盘口子 A / HUNG 升 BBS)
    end note
```

**驱动源 → 状态推进映射:**

| 驱动源 | 入口 | 触发条件 | 状态推进 |
|---|---|---|---|
| `TaskService.execute` | `PLAN_REQUESTED` → `CentralizedExecutionAdapter` | 条件 a:根 PENDING | Graph 持久化计划事件→Planner→产生 `DISPATCH_REQUESTED`→兼容派发执行 |
| skill 回投 PASS | `on_report`(→`_on_pass_collect`) | 子 DONE | 父 plan:有子→add+dispatch;gap 闭→传播 DONE 上行/根→图 DONE |
| skill 回投 FAIL+gaps | `on_report`(→`_on_fail_collect`) | 叶验收不过 | 叶→FAILED,等 harness 重派重试(不立即拆) |
| skill 回投 exec_error | `on_report`(→`_on_harness_collect`) | bot 没跑通 | RUNNING/FAILED→PENDING 复位重投;达 MAX_HARNESS→HUNG 升 BBS |
| dispatcher MISS | `on_miss` | 搜推未匹配执行者 | depth<MAX→plan 拆子;depth>=MAX→HUNG 升 BBS |
| `on_start` 回调 | `on_start` | 投递开始 | PENDING→RUNNING(幂等纯翻态,不触发传播) |
| TaskHarness 巡检 | `on_harness` | 超时/崩溃/FAILED | 复位重投;达 MAX_HARNESS→HUNG 升 BBS;PENDING 派发卡 180s→重搜推 |

## 协程化约束(任务执行是耗时任务;对齐 backend lifecycle async 模式)

任务执行(投递单 bot workflow / BCS 拉群 / BBS 广场)是网络 IO 耗时操作,编排核全链路 **`async def`**,耗时 IO 不阻塞事件循环、不阻塞编排核。

### 全链路 async 签名

| 方法 | 所在类 | 签名 |
|---|---|---|
| `on_execute` / `on_report` / `on_miss` / `on_harness` | `CentralizedExecutionAdapter` | `async def` |
| `start_run` / `form_coop_group` | `TaskRunner` | `async def` |
| `deliver` | `DeliveryPort`(Protocol) | `async def deliver(node) -> bool` |
| `report_result` / `start_run` | `TaskLoopCallback` | `async def` |
| `execute` | `TaskService` facade | `async def`(内部 `await engine.on_execute`) |
| `plan` | `TaskPlanner` | `async def`(内部 `await strategy.matches/apply`) |
| `dispatch` | `TaskDispatcher` | `async def`(内部 `await strategy.matches/apply`) |
| `matches` / `apply` | `PlanningStrategy` / `DispatchStrategy` Protocol | `async def`(corp 为 LLM/catalog 耗时 IO) |

> `plan`/`dispatch`/策略 `apply` 在 corp 是 LLM 规划 / bot catalog 搜推(耗时 IO),亦 `async`,在锁内 `await`。

### 锁内 await 边界(collect / drain 模式)

- per-task `threading.RLock` 保护锁内编排写:`TaskGraphService` 内存同步快操作(graph patch、add_task_nodes)+ `await plan/dispatch`(同 task 串行推进的耗时 IO,设计意图)。
- **锁内不 `await` 的是高并发外部投递 IO**(`start_run`/BCS 拉群 `form_coop_group`/`deliver`)——这些 `await` 在锁外。
- **collect / drain 模式**:`on_*` 锁内 `async collect`(`await plan/dispatch` + 同步 add/patch,产 side-effects list)→ 锁外 `_drain` 统一 `await` 执行 run/group/miss/finish(投递 IO),保证投递 IO 全锁外。
- 跨 task 并行;同 task_id 编排串行(锁内);投递/拉群 IO 不受锁约束(锁外 await,可并发)。
- **锁选型**:`threading.RLock` 适用本仓一次性事件循环 / 跨线程回调模型(跨线程正确串行)。若 corp 采用单持久 event loop 并发处理同 task 多回投(如 FastAPI async 端点),同 loop 协程重入会穿透 RLock,需切 `asyncio.Lock`(ocb 仓接入时定)。

### 投递并发下沉 runner

- 多节点投递并发:`asyncio.gather` + `asyncio.Semaphore(_DELIVER_CONCURRENCY=8)` **下沉 `TaskRunner.start_run` 内部**(投递是 runner 职责;engine 批量调 `start_run`,不持锁内拆单节点)。
- 对齐 backend `desktop_bot/lifecycle.py` 的 `_check_one_bot` Semaphore 限流模式,防多节点投递雪崩。

### Todo ContextCollab 执行边界

Todo 产品生命周期、Space/Bot 资格、自动调度、事件优先验收与事件/互动投影的权威说明见
[todos/README.md](todos/README.md)。本域只承载执行边界，不复述 Todo 状态机。

Todo ContextCollab 不注册独立 Plugin。`core/task/context_collab/executor.py`
直接复用 Task 已有的 `BcsClientPort`、`BcsCreateGroupRequest`、
`BcsBotTokenProvider` 及其 DI adapter/binding，复制 Todo 所需的群创建、恢复和
状态查询编排；本轮不修改 `TaskExecutor`，也不抽取 Task/Todo 公共执行层。

### Todo Space 选择边界

- `GET /api/v1/collaboration/tasks/spaces` 是 Todo 页面读取 Space 的 Engine 内部面，必须排在通用 `/{task_id}` 读路由之前。
- HTTP 层只从 `get_current_user` 获取认证主体，并以 `user.staffId` 调用 `SpaceServiceProtocol.list_spaces`；客户端 `user_id` 不参与身份选择。
- 该入口只允许 `scope=accessible`，复用 Space 域的个人空间和有效团队成员关系判定，不复制 Repository 查询。
- 返回分页 Envelope，单项仅暴露 Todo 选择器需要的 `space_id`、`space_name`、`space_type`。

### BCS Bot 身份边界

- 任务领域只保存产品 Bot ID:`SearchResult.bot_id`/`GroupFormation.bot_ids`/单 Bot `assignee` 不保存 BCS UUID。
- 动态拉群在 `TaskExecutor.form_coop_group` 的 BCS integration 边界,经内部 `BcsBotIdentityResolver` 查询 BotService 权威 `owner_id`,转换为 ``{product_bot_id}:{owner_id}``。
- BCS 请求的 `driver_bot`/`originator`/`participants[].bot_uuid`/manager-worker/`participant_bindings[*].bot_ids` 使用 BCS UUID。
- state-machine `participant_bindings` 的 key 是 workflow YAML 逻辑 binding 名;不得以 Bot ID 作为 binding key。workflow binding 与 BCS ParticipantRole 分离,`participants[].role` 只使用 BCS 合法角色。

### 执行结果与 SLA 契约

- worker 最终结果严格为 `{"success":bool,"data":Any,"gaps":list[str]}`:PASS 的 `gaps=[]`;FAIL 的 `gaps` 必须非空。旧 `fail_detail` 仅作过渡兼容并归一成单 gap。
- 空内容、非法 JSON、缺 `success`、`success` 非 bool、FAIL 无 gaps 均转 `exec_error=terminal_result_invalid`,进入 Harness;不得默认 PASS。
- `TaskExecutorResultPoller` 是 worker fire-and-poll 业务 SLA 的唯一所有者。SLA 超时/连续轮询失败属于执行异常(`exec_error`),不是验收 FAIL。
- Poller 超时后 best-effort `cancel_run`;Singlebox 真实取消后台 WebSocket collector。Singlebox Adapter 仅保留连接/握手/send ACK 等传输超时,不再用更短业务超时提前截断 Bot。
- `OpenApiBotPort.send_message` 的已知 transport/protocol/business 投递失败统一使用 transport-neutral 的 `OpenApiBotError`；具体 Adapter 可以提供子类，但上层消费者不得依赖具体 HTTP 实现异常。未声明的编程错误不应被宽泛包装。

### graph 与 harness

- `TaskGraphService` **保持同步**(内存快;`to_thread` 隔离语义留 corp DB 适配,本轮不动)。
- `TaskHarness` 后台 `threading` 巡检线程无事件循环:调 async `on_harness` 时经 `asyncio.iscoroutine` 判定起短命 `asyncio.run`(兼容同步 stub,低频旁路)。

### 测试规约

- 单测经 `asyncio.new_event_loop().run_until_complete(coro)` 驱动 async 编排方法 helper,**不用 `@pytest.mark.asyncio`**(对齐本仓现有测试约定)。
- 真实投递/seam 经 `run_until_complete` 驱动;sync stub runner 仍可被 `await`(返非 coroutine 协程兼容由 `iscoroutine` 兜底,harness 用)。

## 2026-09-10 双编排边界

当前任务模块同时支持中心化规划执行和分布式 Relay 接力，目标契约以
`src/backend/specs/2026-09-10-task-module-boundary-and-strategy-extensibility/`
为准。

共同边界：

- `TaskGraphService` 是唯一图谱领域服务；中心化与 Relay 不再通过 Mixin、monkey patch 或模式专用 Graph 类扩展它。
- `task_graph_support.py` 仅承载私有 report、状态策略、查询和 TaskContext 投影函数，不构成第二套领域对象。
- `TaskSpec` 只保存 `context + goal`；`task_id` 属于任务/节点实体，执行指令由业务事实按需投影。
- `TaskGraphService.report(...)` 仍是 Planner、Dispatcher、Runner、Harness、BBS 以及 Relay
  节点事实（`NODE_PATCH` 等）的统一入口；Relay 的 `EXECUTION_RESULT` / `PLAN_RESULT`
  两事件回投另经 `TaskServiceRelayMixin.report` → `TaskGraphService.apply_relay_report`
  原子写入图谱与回执（`_relay_report_event_ids` / `_relay_report_receipts`）。同一
  `event_id` 重放返回既有结果，指纹冲突报错。事件指纹不含未持久化的图引用，终态产物仅在
  携带时纳入以兼容旧报文。
- `task_service_control.py` 承载 TaskService 的控制面 Mixin（手动停止、节点更新），不拥有
  intake、执行或投递恢复；公开签名与执行适配路由保持不变。人工停止经
  `POST /api/v1/collaboration/tasks/{task_id}/stop` → `stop_task`：只把非终态节点收敛为
  `CANCELLED` 并结算 Relay 投递意图，不重跑候选、不把节点复位为 `PENDING`；已终态任务报冲突。
- `GET /api/v1/collaboration/tasks/{task_id}/nodes/{node_id}/context` 返回当前棒的只读
  `TaskContext`；`all_done_output` 只包含已接纳的前序节点事实。
- Relay Skill 在本地完成 GAP 推理、下一棒规划和执行者决策；`/search` 只检索候选
  （请求携带 `relay_token`，用于校验当前节点执行代次）。后继 `PLAN_RESULT` 的单 Bot
  assignee 或协作群成员必须来自该次候选响应；单 Bot 使用外部权威身份形态，由 Backend
  落图时拆分为产品 `bot_id` 与 `assignee_owner_id`；
  `PLAN_RESULT` 原子地持久化唯一后继节点，`/dispatch` 执行实际投递。
- Relay 同实例 Harness resume 仅发送短续跑触发；Skill 的
  `relay_ledger_runtime.py` 统一入口真实读取 S1、读取当前节点本地账本并输出精简决策。后端已接纳状态优先；
  本地账本负责方法止损、在途等待/对账及细粒度阶段续跑，不上传完整账本，
  不从节点扩展属性消费第二份恢复投影，不保证跨容器恢复。
  `TaskRuntimeLivenessProbe` 优先通过 Bot OpenAPI 的 session runtime status 读取事件序号；
  同一 `run_id + started_at` 下 `last_event_seq` 增长才算 Runtime 活动，`found=true` 的终态不再回退。
  status 请求/协议失败或 `found=false` 时，使用原有 session messages 检测，来源标记为
  `openapi_bot.session_fallback`；两条读取路径均失败才返回 `probe_unavailable`，不将探测失败视为 Bot 无进展。
  Runtime 与消息检测切换时重建基线，不把 cursor 类型变化算作活动。旧消息接口仍无法观测没有消息变化的工具活动。
  status 日志记录 HTTP status、业务 code 和 Runtime 摘要；fallback 日志记录原因、异常类型和最终来源，不新增完整报文或凭据日志。
  `relay_runtime_monitor.py` 区分 Runtime 失败、终态未上报、active 无可观测活动；
  active 停滞按最后可观测活动的单调时间计算，默认 5×120 秒（10 分钟）后请求同会话恢复，
  不因探针临时不可用而清零；活动只证明 Runtime/消息变化，不证明业务验收进展。
  Bot Runtime 的 `terminal_failed` 同样等待正常停滞窗口（默认 10 分钟），从首次观测失败开始计时，
  不因任务此前已执行很久而立即恢复；恢复请求发送后重新观察并等待完整窗口，才再次恢复或判断次数耗尽。
  观测到非失败状态时取消该失败计时；不新增独立阈值，不改变 BCS delivery 的失败确认策略。
  run/session 的版本与更新时间变化不单独算活动；当前进程同节点恢复互斥，发送后
  留一个探针观察窗口避免重复介入；active 静默即使耗尽续跑次数也不直接判 HUNG。无后端分布式恢复锁，不保证多进程全局去重。
  OpenAPI Bot 会话在 active 静默达到预算后，会先对当前旧 run 做 best-effort abort，再向同一 session 发送 resume；该 abort 只释放旧 run，不改写图谱状态，也不算业务 terminal_failed。
- `manager_worker` 协作群以当前协调 Bot 的 `send` delivery 为执行状态依据，不以群的
  `active` 生命周期或错误文本代替执行状态。沿用现有参与者 Bearer 查询消息和 delivery；
  同一节点代次、run、delivery 连续两个检测间隔确认失败且无新执行/消息活动，才恢复原会话。
  新输入尚不可观测、排队/派发中、状态不确定或读取失败时不抢占；worker 失败不代表协调 Bot 失败。
  消息按 BCS `timestamp` 排序，首次定位源消息最多回溯 8 页，随后保存源消息关联；无法定位时不猜测。
  `queue_admission` 明确接纳协调 Bot 即视为恢复已受理，即使 `delivered=false`；保存源消息和 run
  继续观察，避免反复恢复旧失败。受理不等于业务成功，不直接完成任务；保持原有重试预算和进程内互斥。
- Relay 报告仅有 `EXECUTION_RESULT` 与 `PLAN_RESULT`。`event_id` 用于同一请求重试的幂等回放；
  `relay_token` 是当前节点执行代次的服务端围栏，不写入任务轨迹。
  通用接口长期保留可选 `trace` 的结构校验、步骤轨迹写入和内容指纹能力；分布式接力
  Runtime 不要求构造或上报 trace，无 trace 不影响业务校验，也不新增 Bot 步骤轨迹。
  后继执行者由服务端根据当前代次搜索回执及图谱已用 Bot 身份校验，排除当前/历史执行者，
  包括持久化组群方案的成员；群 ID 不作为 Bot 身份。
- `TaskRuntimeProfile` 在建图时冻结策略名和允许的执行模态。

模式差异：

- 中心化模式已由 Graph 语义事件启动：`PLAN_REQUESTED → DISPATCH_REQUESTED`。规划、派发、投递、结果收敛、恢复和轨迹分别归属 `TaskPlanner`、`TaskDispatcher`、`TaskRunner`、`TaskGraphService`、`TaskHarness` 与 `TaskTrajectoryService`；`static_plan.py` 只保留 Static Plan 定义和纯 Runtime，Static Plan 的编排动作归还上述现有模块；`CentralizedExecutionAdapter` 仅保留模式路由、端口装配和兼容事件入口。
- Relay 模式由当前 Bot 的 task-loop Skill 计算能力范围和 GAP；每次 `PLAN_RESULT` 最多创建一个下一棒，Graph 生成节点 ID，后续节点不回写前序节点运行事实。
- Relay 根节点复用用户确认任务的当前 Bot 会话：`TaskService.execute()` 返回 Backend 生成的 `root_execution_instruction`，Frontend 只负责原样转发；根节点不登记 delivery intent，也不调用 Dispatcher/Runner。只有后继节点通过 delivery intent、`TaskDispatcher` 和 `TaskRunner` 跨会话交接。
- Relay Runner 指令只注入 `S1 读取节点上下文 → S2/S3 本地推理 → EXECUTION_RESULT → S5 本地规划和选人 → PLAN_RESULT → S6 /dispatch` 协议；Relay 任务拒绝中心化 `status/output/acceptance_result` 节点终态回投，避免错误协议把节点推成一次性终态。
- Relay BBS 是目标节点级认领；认领 Bot 执行同一 Relay 闭环，不进入中心化根节点收敛。

## 中心化语义事件驱动迁移

当前动态中心化任务的首轮入口为：

```text
TaskService.execute
  → TaskGraphService.emit_semantic_event(PLAN_REQUESTED)
  → TaskSemanticEventDispatcher
  → CentralizedExecutionAdapter.handle_plan_requested
  → Graph.emit_semantic_event(DISPATCH_REQUESTED)
  → CentralizedExecutionAdapter.handle_dispatch_requested
  → 现有 TaskRunner.start_run/form_coop_group
```

语义事件记录持久化在 Graph 的 `_semantic_outbox` 中，并支持 pending/acked 状态。
`handle_dispatch_requested` 通过 `TaskDispatcher._prepare_into` 与 `TaskRunner._drain` 完成派发准备和锁外投递；不再引入 `Centralized*Handler`，也不再使用多继承拼装中心化执行链路。

## 上下文自主协作(context_collab)

`context_collab/` 实现基于上下文的自主协作协议 v2 的最小持久化闭环,北向只有三个 API:创建协作上下文、追加事件、查询最新状态。内部入口为 `/api/v1/collaboration/task/context_collab`,公开面为 `/openapi/v1/collaboration/task/context_collab`;两者都把已验证调用者绑定为 L2 责任主体,公开面还显式拒绝 app-only caller。`ContextCollabServiceProtocol` 由 `task_module.py` 绑定;写路径经 G1 结构授权与 G4 状态机守卫,读路径按 visibility 过滤后由 G3 投影并统计进度。创建与追加均不设幂等键,重复提交即重复事件。权威设计见 `apps/backend/specs/2026-11-09-bbs-context-collaboration-protocol/spec.md`。

## Owner handoff and BCS identity

`BotServiceBcsBotIdentityResolver` resolves bare product IDs through authoritative
Bot rows, then uses the shared `bcn_identity.bcn_bot_reference` rule from BCN
registration: preserve a converted service's stored Provider reference, otherwise
use entity for service Bots and the existing Owner-qualified reference for
personal/default/desktop Bots. The narrow BotService contract includes `bot_type`,
`entity_id`, current `owner_id` and `ext`. Missing required coordinates, corrupt
stored references and ambiguous bare IDs (including default) fail closed. Already
qualified IDs remain opaque, validated and unchanged. This is the established
TeamClaw composite addressing contract, not an assumption that arbitrary external
Providers' `bot_uuid` and `provider_bot_ref` are interchangeable. This resolver
does not rewrite remote identities or grant permissions.

## Owned-Bot secbaas grant reconciliation

Task exposes a best-effort compensation endpoint for converging secbaas
`allowed-bots` grants after authentication or Bot creation. A Human login
schedules a sequential scan of that verified principal's live Bots; successful
Bot creation may narrow the same operation to the new product Bot ID. Personal
and service Bots share the established `bcn_bot_reference` identity rule.

The verified `Principal.user_id` is the only Owner authority. A caller cannot
select another Owner, and a single-Bot request is resolved through
`get_by_id_and_owner` before any grant call. Browser Cookie and Referer are used
only by the short-lived in-process compensation and are neither persisted nor
logged.

Reconciliation is deliberately best effort: it returns `202 Accepted`, runs in
the process background, visits Bots in order, bounds each secbaas request, and
isolates lookup, identity and grant failures as warnings. There is no new table,
durable queue or login/Bot-creation failure coupling; a later login retries and
converges idempotently. BBS periodic-task creation keeps its existing synchronous
grant safety gate unchanged.
