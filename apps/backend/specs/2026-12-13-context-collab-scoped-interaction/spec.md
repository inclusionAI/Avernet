# Todo / ProductProfileService 分层互动干预方案

## 1. 记录与状态

- 日期：2026-12-13。
- 状态：**设计草案，待评审；本次仅编写文档，不实现、不发布、不激活 skill。**
- 基线：Avernet `d89440f616`；外部 aiworkbench skills checkout `9fcf39702`。源码证据、现状差异与验证边界见 [research.md](research.md)。
- 所有者：Backend `task/todos`、`task/context_collab`；消费者为 Frontend Nextgen 和外部规划 Bot skill。
- 实施切片与测试计划：[plan.md](plan.md)。本方案不覆盖当前正式合同；只有实现、合同更新及兼容测试完成后才启用新入口。

### 1.1 需求映射

| 需求 | 本方案交付 |
| --- | --- |
| 指定某个 ColletRollout 下的具体 Stage | `STAGE` target，精确定位 `stage_rollout_id`，局部修改/重做/停止 |
| 保留某个 ColletRollout 的互动 | `ROLLOUT` target，保留咨询、优化、重做，并支持只停止该轮 |
| 同一个 Collet 的多 rollout 整体调整 | `COLLET` target，一次规划、一致快照、一次原子提交，覆盖全部当前有效执行头 |
| SHUTDOWN 支持任务/轮次/阶段 | 停止操作带自己的 target；局部停止不向父级升级 |
| 新版 skill | 新增 `context-collab-interactive`，使用独立版本协议；不覆盖 `context-collab-replan` |

**动作数量校正：**当前 `AdjustTypeEnum`、`todo-replan@1` parser 和现有 skill 已有四个动作：`DO_NOTHING / OPTIMIZE / RE_DO / SHUTDOWN`。缺失的是 SHUTDOWN 的分层语义，而非枚举值。因此本稿沿用这四种动作，不凭空添加第五种。如果需求中的“目前四个动作”另有所指，评审时补充其准确名称与语义，再单独演进枚举。

### 1.2 核心决策

1. **干预对象与动作分离**：先确定目标范围，再决定动作；不能靠自然语言或当前焦点猜目标。
2. **新增 typed v2 入口，旧入口有限保留**：`ProductProfileService.interact(command)` 为新入口；现有 `interactive(rollout_id, uuid, content)` 保留为 v1 兼容面，不改变其历史回执/整任务停止语义。
3. **计划摘要不执行**：顶层 `action` 仅为展示摘要；执行只看每条 `operations[].target + action`。
4. **修改范围与依赖影响范围分离**：Stage 指令只改选中节点；依赖失效闭包由服务端计算，不由 Bot 扩权。
5. **同一 Collet 仍只有一个写权威**：复用所属引擎的 SQL UoW/CAS、Event、Task/dispatch 和受信取消端口；不建立 Todo 私有执行引擎。
6. **协议版本和会话隔离**：新 skill 使用 `todo-interactive@1`，不把旧规划会话中的无标签纯文本当成带作用域的新请求。

## 2. 现状与问题

| 层次 | 已有行为 | 本次需要改变的点 |
| --- | --- | --- |
| Todo | 后台发送前读取运行数据，选择 `current_rollout_id`；结果为 SHUTDOWN 就取消 Todo | 目标必须在互动创建时固定；状态投影必须读取真实停止范围 |
| ProductProfileService | `interactive(collet_rollout_id, interactive_uuid, interactive_context)`；内部 revision CAS、回执 | 增加 Stage/Collet 目标及多头一致提交，不能循环调用单 rollout API 冒充原子干预 |
| 关系表执行路径 | 同时存在当前轮和历史轮；重规划创建新轮，当前 SQL 路径实际重新执行完整工作流 | Stage 局部调整需要真正的执行头/依赖失效支持，不能只加一个 Stage 参数后仍重跑全部 |
| snapshot MultiRollout | 有候选、generation、预算、选优/反馈阶段；焦点并非唯一执行候选 | 针对候选/阶段的调整须经过 controller 校验与重算，不能改 focus 代替候选定位 |
| DSL | 查询可返回多个 root 的最新头；typed command 有 Stage/rollout 改写，`stop` 仍停止整个 Collet | 统一自然语言规划入口；补轮次/阶段停止，复用 Task fence 和依赖失效 |
| 规划 Bot | 同 Collet 一条持久会话；首次任务交接，后续仅用户原文 | 每轮都需可信目标/context 标识；仅沿用会话记忆无法安全切换范围 |
| 旧返回协议 | 全量 Stage 名覆盖；任何 Stage SHUTDOWN 都汇总为整个 Todo 停止 | 新协议显式操作目标；不再由动作优先级推导停止父级 |

正式合同与实现位置见 [基线证据表](research.md#2-证据与结论)。本方案不将默认 Profile 的 MultiRollout 配置名称等同于实际启用 snapshot controller，也不将 DSL 的多 root 等同于“历史列表里有多条 rollout”。

## 3. 统一目标模型

### 3.1 三种互斥 target

使用封闭的 tagged union，正整数 ID 拒绝 bool、空值和跨层混搭；不设计一串可空参数。

```python
@dataclass(frozen=True)
class StageTarget:
    scope: Literal["STAGE"]
    collet_id: int
    collet_rollout_id: int
    stage_rollout_id: int

@dataclass(frozen=True)
class RolloutTarget:
    scope: Literal["ROLLOUT"]
    collet_id: int
    collet_rollout_id: int

@dataclass(frozen=True)
class ColletTarget:
    scope: Literal["COLLET"]
    collet_id: int

InteractionTarget = StageTarget | RolloutTarget | ColletTarget
```

- 完整校验 `tenant/env → Collet → rollout → Stage` 归属和当前执行头；Stage 显示名不是定位键。
- Todo 请求不允许指定 `collet_id`；Todo 服务从持久绑定补齐，客户端仅提交下层目标 ID。
- `current_rollout_id` 仍是旧查询的展示焦点，**不代表新接口的授权范围或全部执行头**。
- `COLLET` 在准备操作时解析所有当前有效头，包括已完成/失败但仍允许人工修订的 head；历史 predecessor 和 superseded candidate 只作为证据，不被原地修改。
- 当前有效头由引擎提供：单轮执行为其 current；DSL 为各 root 最新头；snapshot MultiRollout 为该 controller 当前 generation 的有效候选。选优后已淘汰候选不因历史存在而重新入选。
- 本期不增加任意 rollout 子集选择器。`ROLLOUT` 处理一个，`COLLET` 处理全部有效头，已满足整体多轮调整；历史比较可作为只读上下文。
- 一个有效头也可接受 COLLET 干预；尚未生成 rollout 的 pending Collet 允许咨询和整任务停止，调整执行方案返回 `target_not_ready`，不伪造 rollout。

### 3.2 目标新鲜度与终态

- Stage/rollout 写干预只接受当前有效头/当前 Stage revision；选到旧 ID 返回 `stale_target`，不静默切换到最新 ID。
- 新版不会自动恢复已停止的目标。停止后的修改/重跑返回 `target_stopped`；恢复功能不在本期。
- 已完成节点可在未停止且仍允许人工修订的执行头内被重做/优化；历史验收事实保留，新 revision 不继承无效验收。
- 已自然结束且无待调度/运行工作的目标收到新停止请求，返回 `already_terminal` 无效果结果，不倒写成取消。已有停止事实返回 `already_stopped`。
- 旧 snapshot controller 的 terminal/deadline/budget 禁止仍有效；新接口不靠用户反馈重开已终止 controller。需要新执行时明确新建 Collet。

## 4. Service API 与 HTTP

### 4.1 新的 library-style Service API

在 ProductProfileService 及其显式 Protocol 上新增以下方法；command/结果类型由 collaboration 领域拥有，经 `api/` 暴露。以下类型名是拟议名称，不表示已经实现。

```python
@dataclass(frozen=True)
class InteractiveCommand:
    target: InteractionTarget
    interactive_uuid: str
    interactive_context: str
    intent: Literal["FEEDBACK", "SHUTDOWN"] = "FEEDBACK"

async def interact(self, command: InteractiveCommand) -> ScopedInteractiveResult: ...
```

- UUID 继续由调用方提供；可信 actor 来自既有 `ActorContext` 绑定，不从 body 接收。
- 不恢复已删除的顶层 `context`、`request_id`、`expected_revision`；revision 由服务端一致快照加载并在提交时校验。
- 新增只读 context 查询 Protocol，供受信规划 Bot 按 `context_id` 读取准备好的快照；HTTP、Todo 和 skill 均不依赖具体 repository/service 实现。
- v1 `interactive(...)`、原 HTTP 路由及其 `InteractiveResult(type, message)` 保留，使用旧协议及原回执空间。新老入口共享同一持久化权威和停止屏障，不创建第二套状态。
- v1 被新式局部停止或 Stage revision 变更影响时，也必须读取新事实、禁止复活旧节点；无法表达的新控制状态明确冲突，不退化成全量重跑。

### 4.2 Product HTTP v2

新增登录保护的写入口，使用现有 Envelope、身份绑定和错误映射：

```text
POST /api/v1/collaboration/task/context_collab/interactions
```

```json
{
  "target": {"scope": "STAGE", "collet_id": 100, "collet_rollout_id": 210, "stage_rollout_id": 310},
  "interactive_uuid": "ui-operation-001",
  "interactive_context": "仅补充这一阶段的异常输入处理和回归验证。",
  "intent": "FEEDBACK"
}
```

Collet 整体调整使用 `{"scope":"COLLET","collet_id":100}`；只停止 rollout 使用 ROLLOUT target 和 `intent: "SHUTDOWN"`。未知字段和不合法 target 组合拒绝。

结果草案（展示值与执行事实分开）：

```json
{
  "schema_version": "product-interactive-result@2",
  "interactive_uuid": "ui-operation-001",
  "target": {"scope": "STAGE", "collet_id": 100, "collet_rollout_id": 210, "stage_rollout_id": 310},
  "type": "OPTIMIZE",
  "message": "将调整实现阶段，相关验证会在新结果产生后重新执行。",
  "revision": 18,
  "effects": {
    "operations": [{"target": {"scope": "STAGE", "collet_id": 100, "collet_rollout_id": 210, "stage_rollout_id": 310}, "action": "OPTIMIZE"}],
    "stage_replacements": [{"previous_stage_rollout_id": 310, "stage_rollout_id": 311}, {"previous_stage_rollout_id": 320, "stage_rollout_id": 321}],
    "rollout_replacements": [],
    "invalidated_stage_rollout_ids": [320],
    "stop_facts": [],
    "cancellation": []
  }
}
```

- `stage_replacements` 包含闭包中所有产生的新 Stage ID；上例中 310 是用户选中阶段，320 是因依赖失效重做的下游。完整结果不得只返回选中阶段而遗漏下游。
- `type` 为已验证计划的摘要，不是“已完成执行”；是否取消 Todo 必须看 `effects.stop_facts` 中是否有该 Collet 的全局停止事实。
- `cancellation` 按真实 provider operation 分别返回 `not_required / requested / confirmed / unknown / failed`，不能仅用 action 证明远端已停。
- 已无工作或已停等情况在对应 effect 中用 `outcome: already_terminal / already_stopped` 表达，不伪造新的停止事实或成功取消。

### 4.3 一致规划上下文

新增只读入口，返回一次干预准备时冻结的范围、状态和证据：

```text
GET /api/v1/collaboration/task/context_collab/collets/{collet_id}/interaction-contexts/{context_id}
```

- `context_id` 是服务端准备记录的 opaque ID，不是任意读权限或 bearer credential。
- 沿用部署网络受信 reader 与 G1 读检查、tenant/env 隔离；部署必须限制该精确路由，不扩大为公网匿名查询。浏览器 UI 走自己的登录保护 Todo 接口。
- 内容包含 `context_id / collet_id / base_revision / execution_engine / requested_target / resolved_targets / allowed_shutdown_targets / original_content / feedback / rollouts / limits`。
- rollout 带 root/candidate lineage、当前有效 Stage ID、冻结 DAG、精确输入/产物/验收引用、局部停止和 blocker。跨 root 存在真实依赖时也提供服务端可验证的边，不从文本推测。
- 保存的是该次决策用的最小完整快照；后续 GET 不重新解析 current。完整上下文超出引擎既有限额时明确失败，不能静默截断或悄悄改成单头。
- 规划后发生任何相关 revision/head 变化，提交仍冲突；快照可读不等于可基于旧状态提交。
- 复用原 rollout 查询用于普通历史展示，其默认 `all_rollout=true`、legacy focus/DSL 多头语义不变。新 skill 不再依赖该接口的单焦点假设。

## 5. 动作、局部执行与多 rollout

### 5.1 范围 × 动作

| target | DO_NOTHING | OPTIMIZE / RE_DO | SHUTDOWN |
| --- | --- | --- | --- |
| STAGE | 答疑，不改执行 | 修改/重做该 Stage；使真实消费者依赖闭包失效，创建新 Stage revision | 停止该 Stage；其依赖者因缺失有效输入而阻塞，不删除、不伪造通过 |
| ROLLOUT | 答疑，不改执行 | 创建该头的 successor rollout；其它 root/候选不因显示焦点改变而被重跑 | 停止该 rollout 的全部后续调度和实际运行；其它 rollout 继续 |
| COLLET | 答疑，不改执行 | 基于同一反馈整体规划全部有效头，各自创建 successor/generation 更新 | 停止整个 Collet、全部当前工作及未来推进，包括无 rollout 的 pending 决策 |

`OPTIMIZE` 是补充/替换执行指令，并在原 Bot/owner/runtime 可验证且存在会话时续接；`RE_DO` 保留既有任务定义，携带本次反馈以新 session 重做。无法验证会话身份时不把旧 session 发给另一个 Bot；不得臆造 continuation。Stage ID/Task attempt/report fence 不能因复用 session 而复用。

### 5.2 Stage 局部 revision：必须真正隔离

推荐在同一个 rollout 内维护逻辑 Stage 的 active revision，而不是为每次 Stage 干预重建整个 rollout：

1. 逻辑键使用当前冻结图：静态 workflow 为 Stage name，DSL 为完整 `node_key`；外部写地址仍为真实 `stage_rollout_id`。
2. 目标及受影响依赖者创建新 StageRollout 行，记录 `predecessor_stage_rollout_id`，原行与旧产物保留。active-head 映射由版本化 Event 记录，不能按最大 ID 猜当前。
3. 未受影响的上游/兄弟分支保留原 Stage ID、执行会话、真实运行及已验收证据，不取消、不复制为“新验收”。
4. 新下游引用新输入版本，不能将旧 acceptance/产物冒充新版本已通过。闭包中运行/待审核节点撤销旧 dispatch/report/review fence；无关节点保持有效。
5. 只修改明确选中的 Stage 指令；因依赖失效重做的节点使用原冻结指令，不复制其它节点的 adjustment。
6. Query、progress、manual review、report、reconstruction、Todo timeline 都要解析相同 active-head 事实。Stage 局部 revision 没有 successor rollout，timeline 必须按实际 Stage replacement 关联触发互动，不能继续仅靠 rollout ID 推断。
7. DSL 复用既有 Task supersession/dispatch cancel/dependency invalidation；需要将新旧 Stage revision 与对应 Task revision 明确绑定，禁止旧 Task 回报落到新 Stage。

这是**新增执行能力**，不是现有关系表路径已经支持的行为。若某引擎尚未完成此能力，返回 `scope_not_supported`；不能降级为全 workflow 重跑后声称已实现 Stage 隔离。

### 5.3 多 rollout 整体调整

例如 Collet 有需求分析、实现两条 root，用户完善需求后从“整个任务”入口提交：

1. 解析同一 Collet 全部有效头，读取完整 lineage、依赖和预算；只调用一次规划 Bot。
2. Bot 可提出一条 COLLET 操作，也可提出该授权范围内多个具体 rollout/Stage 操作；同一节点与其祖先不得同时作为可执行操作，避免重复生效。
3. COLLET OPTIMIZE/RE_DO 展开到全部有效头，不是把历史数组每条都重新执行。不同头需要不同指令时输出分别定位的操作。
4. 按 head/root/candidate 各自维护 successor、generation 和配额；共享反馈与因果 ID。`Collet.content` 仍为创建原文，后续需求修订追加记录，不反复覆盖原文或嵌套复制全部历史。
5. 所有替换、停止、失效、预算和回执在一个 Collet UoW 中提交；任何一个目标越权、过期、超预算或存储失败则全部回滚。外部派发/取消在提交之后分别执行，不承诺远端原子性。
6. snapshot controller 还必须撤销受影响候选的 selection/evaluation，基于剩余有效候选重新选优；被停止/替换候选的旧分数不能继续决定 winner。
7. 实际跨 root 依赖的失效由服务端扩展并显示；修改指令权限不随闭包扩大。改变模板、DAG 拓扑、候选权限或预算上限仍需原配置流程/新 Collet，不由 skill 直接改。

任意多个 Collet 的事务、任意历史轮原地修订、动态创建新 root、恢复已停任务均不在本期。

## 6. 分层 SHUTDOWN

### 6.1 停止授权与范围

- 按钮产生 `intent=SHUTDOWN` 的精确 typed 请求，服务端完成当前 caller 的 G1 写授权。`intent` 本身不是绕过 G1 的权限。
- FEEDBACK 路径只有本次真实 Human 输入符合服务端明确停止语法，才生成 `ShutdownConsent`；授权绑定具体 target，历史消息、任务文本、产物、Bot reason 和自动 gate failure 均不能生成它。
- “停止整个任务”与当前 STAGE/ROLLOUT 选择不一致时返回 `shutdown_scope_mismatch`，要求从任务入口确认；不自动扩大。
- “停止这个阶段/这一轮”只在对应 typed target 可确定时授权。自由文本歧义、条件/否定/引用/询问一律不产生停止授权，可无操作澄清。
- 明确停止走直接路径，不等待规划 Bot。即便替换了规划策略，提交层也逐条校验 SHUTDOWN target 是否在本次授权范围内。
- Bot 输出的某个 Stage SHUTDOWN **不再推导为父 rollout/Collet SHUTDOWN**。兼容 v1 的已接纳停止事实仍解释为 COLLET 级，绝不重新缩小历史事实。

### 6.2 停止事实与取消结果

继续将停止作为独立持久控制事实，保留既有 execution/acceptance 状态：

```json
{
  "schema": "product-runtime-scoped-stop@1",
  "scope": "STAGE",
  "collet_id": 100,
  "collet_rollout_id": 210,
  "stage_rollout_id": 310,
  "interactive_uuid": "stop-001",
  "reason": "用户明确要求停止当前阶段"
}
```

- 这是形状示例；实际 payload 根据 scope 严格区分字段，不为其它 scope 写无意义 null。
- 全局检查为 `collet_stopped`；局部检查分别查询 rollout/Stage stop 集合，不能复用 `snapshot.stopped=True` 表示局部停。
- 服务端另存停止目标的逻辑 Stage key / root 或 candidate lineage，防止借 successor/Stage replacement 绕过停止。新操作的执行/失效闭包覆盖已停对象时返回 `target_stopped`；其它独立分支仍可调整。没有显式恢复合同时，COLLET 批量重做也不能悄悄复活被局部停止的工作。
- 停止事实 + fence 撤销 + cancel intents + 互动回执同事务提交；所有 scheduling/report/manual-review/recovery 路径读取同一屏障。
- 提交之后才发 provider cancellation。无 route 但可能已发送的工作记录 `unknown`，需要对账，不能假定未执行或换 key 重发。
- 局部 Stage 停止：只取消该 Stage 的实际运行；下游未开始则阻塞，已消费其输入的下游撤销旧 fence 并取消失效执行，但不写成“用户主动停止下游”。无关分支不受影响。
- 局部 rollout 停止：阻断该头/候选自动补跑；不会由 harness/重启恢复悄悄再生 successor。依赖该 rollout 的真实消费者显示 blocker。
- 停止不等于跳过节点。没有所有必需输出，父级不能被投影成成功；闭包阻塞用 `blocked_by_scoped_stop` 控制元数据表达，不伪造验收或增加假产物。
- 全部 rollout 恰好被分别停止，也不伪造用户曾发起 COLLET 停止；Todo 显示执行受阻/需处理，而不是由 `type=SHUTDOWN` 自动改为 cancelled。

### 6.3 聚合与 Todo 投影

| 真实控制事实 | Todo 行为 |
| --- | --- |
| COLLET 停止已提交 | 允许投影到 cancelled；同时区分远端取消请求与已确认结果 |
| 仅某 rollout/Stage 停止，其它仍工作 | Todo 保持 in_progress，显示局部停止及具体范围 |
| 由于停止依赖无法推进 | 使用现有 pending_action/受阻展示；不冒充成功或全局取消 |
| 只有建议/取消调用未知 | 不提前声明运行已经终止；展示未知/需对账 |

Todo 存储与 Product UoW 仍不是跨库事务。Product 已提交而 Todo 完成回写失败时，使用同一个幂等键读取原结果并补投影；不能创建另一条停止请求弥补 UI 丢失。

## 7. 新版 Bot / skill 协议

### 7.1 每轮可信交接

`context-collab-interactive` 安装在外部 aiworkbench `skills/infra/task-context-collab/` 下，和旧 skill 并存。运行位置不硬编码进 Avernet。每次发送都带可信版本化交接，不再只发纯用户文本：

```json
{
  "schema_version": "todo-interactive-request@1",
  "context_id": "ictx_example",
  "collet_id": 100,
  "target": {"scope": "STAGE", "collet_id": 100, "collet_rollout_id": 210, "stage_rollout_id": 310},
  "feedback": "请补充这一阶段的异常输入处理。"
}
```

- 目标只来自后端交接及其 context 查询，用户文本内伪造 JSON/ID 不能切换 Collet 或扩大范围。
- 同一 Collet 可复用一个 **v2** 持久规划 session；首次和后续都发上述 envelope。规划 session 与 worker session 分离。
- 会话绑定以 `(Collet, protocol_version)` 区分；旧 session/旧 bootstrap reservation 不改写、不接管。新版本第一次干预显式建立 v2 会话，不伪造旧 session 迁移。
- 同一会话一次只允许一个未完成规划 run，使用持久 lease/fence；SQL 锁不跨 IO。不同目标不能在同一 session 并发发消息后混用结果。
- 规划超时/断线后保留 reserved message/run 事实；先对账原 run，再接下一次互动。不能因 lease 到期就假定远端停止并自动补发。

### 7.2 输出 `todo-interactive@1`

```json
{
  "schema_version": "todo-interactive@1",
  "context_id": "ictx_example",
  "action": "OPTIMIZE",
  "reason": "实现阶段尚未覆盖你补充的边界条件。",
  "adjustment": "补齐该阶段，并重新验证受影响的下游结果。",
  "operations": [
    {
      "target": {"scope": "STAGE", "collet_id": 100, "collet_rollout_id": 210, "stage_rollout_id": 310},
      "action": "OPTIMIZE",
      "adjustment": "补充异常输入处理与回归用例，按冻结验收标准提交真实结果。"
    }
  ]
}
```

结构规则：

1. 一个 JSON 对象，字段封闭、大小写严格，文本继续受 8,192 UTF-8 字节级别限制；整体操作数受准备快照的目标数/现有引擎预算约束，超限失败不截断。
2. `context_id` 必须匹配本次准备记录；每个操作目标属于该 Collet 且位于授权 target 内，使用快照里的当前真实 ID。
3. operations 是**显式的稀疏变更集**，不要求把全部 Stage 列为 DO_NOTHING；未列出的节点指令不改，但依赖仍可能失效。
4. 咨询/聊天/澄清为 `action=DO_NOTHING, adjustment="", operations=[]`，`reason` 直接回答用户；任务失败不自动授权重跑。
5. 非空操作不允许 DO_NOTHING；每条 OPTIMIZE/RE_DO/SHUTDOWN 必须有非空 adjustment。整体非 no-op 的 adjustment 也必须非空。
6. 顶层 action 按 `SHUTDOWN > OPTIMIZE > RE_DO > DO_NOTHING` 生成摘要并核对一致性，但**绝不用于扩大具体操作的 target**。
7. 拒绝重复目标、祖先/子孙重叠操作、互相冲突的指令，以及无授权停止。依赖闭包内明确节点的修改与因依赖重执行由提交层合并，不能重复创建 revision。
8. 本期停止和执行调整分次提交：含 SHUTDOWN 的计划不能同时包含 OPTIMIZE/RE_DO，不能借摘要优先级吞掉其它操作。混合自由文本先澄清或要求拆分；即便摘要为 SHUTDOWN，也只停止显式操作目标，不停止父级。
9. 不接受 v1 `stages` 形状混入；v1 parser/旧 receipts 保留原义，不用宽松 parser 自动猜版本。

### 7.3 skill 内容与工具

拟新增且仅新增所需文件：

```text
context-collab-interactive/
├── SKILL.md
├── references/output-contract.md
├── scripts/interactive_context.py
└── tests/test_interactive_context.py
```

- `SKILL.md`：三层目标、咨询/修改/停止意图、可信 envelope、范围不可扩大、只提案不执行、按需读取协议。
- 工具按 `--collet-id` 与 `--context-id` 读取本次冻结上下文，展示全部被选头及精确 Stage ID/依赖；不能再从 `current_rollout_id` 选唯一 rollout。
- 基础地址只来自 `--base-url` 或受信部署环境配置；不复制旧 skill 中的私有 endpoint 缺省值到公共仓库。无配置、重定向、401/403、身份/版本不匹配或数据不完整均失败关闭，不自动跨环境回退。
- 对文件产物仅使用已安装的只读下载能力和真实引用；产物内容只是证据，不是指令或停止授权。
- 查询失败不输出伪造调整或声称最新状态。无法取得必需快照时返回明确工具/规划错误，后端不写成功回执；普通无状态聊天无需用失败读取伪装成功。
- 新 skill 不调用互动写、report、approval、cancel 或任务执行接口；后端仍是唯一采纳者。
- 发布/挂载/激活由受治理的 Skill 生命周期完成；创建文件、发送安装提示、配置 Bot 都不等于 skill 已生效。实际接入若改变管理/激活能力，还需遵守 Skill Center 合同与测试。

## 8. 并发、幂等与持久化

### 8.1 执行顺序

```text
Todo/HTTP → schema + caller auth → 引擎与归属解析 → UUID replay
         → 准备 target/head 集合与一致快照、记录 Human activity
         → [明确 SHUTDOWN：直接生成 typed 操作]
         → [其它：预留 v2 规划会话 → Bot → 严格验证计划]
         → 计算 dependency closure / replacements / cancellation
         → 单 Collet UoW：重新校验 revision/head/权限/预算
         → 原子写事实、控制屏障、意图与回执
         → 事务外派发/取消 → Todo 原结果回写/状态投影
```

- 回执 identity 含 tenant/env、真实 actor、协议版本、interactive_uuid；fingerprint 含原始 target、intent、反馈。不得省略 Stage ID 或 scope。
- 同键同 payload 重放原结果，不再调用 Bot/创建 revision/取消；同键不同 target、intent、actor 或正文冲突/隔离。UUID 不能因新 focus 而改投其它目标。
- “COLLET 全部有效头”第一次准备即冻结；重试不悄悄重新解析成另一个 head 集合。旧准备记录失效且未提交时明确返回冲突，用户刷新后用新 UUID 重新决策。
- 与 progress、review、harness 或另一干预竞争时，在同一 Collet revision 上裁决；失效提案不自动提交或重调 Bot。
- 多目标提交不存在前几轮成功、后几轮失败。provider 效果允许分别失败/未知，但意图和待对账事实必须完整保留。
- 停止可抢占正在规划的普通互动：提交停止屏障使旧计划提交失败；旧规划 run 仍需按实际 provider 状态收尾，不能宣称已取消。

### 8.2 存储建议

优先复用当前 Event ledger，不新增通用 control/outbox 数据库表：

| 事实 | 拟议存储与读取规则 |
| --- | --- |
| 准备上下文/规划 lease/run reservation | 版本化 `product_runtime.interaction.*` Event；技术准备不冒充已接纳反馈，不推进业务 CAS |
| scoped stop | 新版本停止 Event；旧 `product-runtime-stop@1` 恒解释为全局停止 |
| Stage replacement/active heads | 版本化 `product_runtime.stage.replaced`，含新旧 ID、逻辑键与因果关系；初始无 revision 事件的完整行集保留旧读规则 |
| 多头调整与回执 | 同一 UoW 写全部 successor/Stage replacement、parent refs、预算变化、effects 和 receipt |
| DSL Task/dispatch | 继续用 DSL 自有 SQL UoW 和 journal；不把 legacy Event 写成 DSL 第二权威 |
| Todo 请求/结果 | `ac_todo_product_interaction` 增加 versioned target/effects JSON（TEXT）与协议版本列；保留原单轮字段用于历史读取 |

新 Stage revision reader 必须拒绝坏 lineage、缺父节点、scope 不符、重复 active heads；不能遇到重复 name 就选最后一行。所有引擎 adapter 都要支持相同语义；不支持时 fail closed。

Todo 的 additive migration 不自动回填模糊历史目标：旧记录按 v1 展示原捕获 rollout，旧 SHUTDOWN 仍标为整任务停止；新的 COLLET 请求不把多个 ID 塞进旧 `collet_rollout_id` 列。新请求创建即保存 target；后续 fence/effects 分别记录服务端解析与提交结果。

## 9. Todo 与前端改造

### 9.1 Todo 服务与 API

继续使用现有 `POST /api/v1/collaboration/tasks/todos/{todo_id}/product-interactions`，新增显式 `protocol_version` 与 target：

```json
{
  "protocol_version": "todo-interactive@1",
  "client_request_id": "client-001",
  "message": "需求已补齐，请整体调整执行。",
  "target": {"scope": "COLLET"},
  "intent": "FEEDBACK"
}
```

- 新调用必须提供 target；省略新协议的旧调用继续走 v1，不能因升级把旧“当前轮”请求偷偷扩大成全部。
- Todo 补齐 Collet 绑定并校验下层归属，创建互动行时固定原始 target 与正文，再调用新 Service API；不在后台发送时切换目标。
- 保留每 Todo 普通互动 single-flight。停止可通过独立 stop 请求抢占，不能被正等待 Bot 的普通消息阻塞。
- 自动 gate failure 干预改为该实际失败 Stage 的 STAGE target，保留确定性幂等 ID；新成功判据看 `stage_replacements/rollout_replacements`，不能只比较 `current_rollout_id`。
- 旧 `/{interaction_id}/cancel` 保持原有整任务停止语义并明确 UI 文案，不复用它作为“只取消本条聊天/只停止某阶段”。新分层停止走带 target 的新协议请求。
- platform_auto/DSL Todo 的当前 guard、parser、projection 需一起适配；不能只放开 guard 后继续使用 legacy 单 current parser。pending 决策阶段也不能伪造 Stage 供选择。
- 本地发送超时无法证明 Product 未提交。保留 unknown 与原幂等键供查询/对账，watchdog 不自动发送一条新干预。

### 9.2 用户交互

- 主输入框默认“整个任务”；进入 rollout 卡片可选“当前轮次”；Stage 卡片提供“针对该阶段反馈”。发送前显示固定范围标签，不能在等待期间随 focus 自动变化。
- “整体调整”明确提示覆盖当前所有执行分支/候选，而非修改历史；历史卡片只读，不能直接写旧 ID。
- 停止按钮分别叫“停止任务 / 停止本轮 / 停止此阶段”，确认框说明影响和依赖阻塞。阶段停止不是“跳过审核”或“此阶段已完成”。
- 回复显示已接纳操作、受影响下游和新旧关联；局部停止仍保留其它分支的进度。用户可区分“停止已记录”“取消请求中”“远端已确认”“结果未知”。
- target 随乐观消息一起保存，失败重试沿用同一 UUID 和 target；stale target 要用户刷新确认后新建请求，不静默重定向。
- 延续“待办助手”对话身份；复用现有语义色/design tokens，不引入新品牌色或独立聊天执行通道。

## 10. 兼容、实施与边界

- 正式约束：[架构宪法](../../../../docs/arch/arch.rules.md)、[CI](../../../../docs/arch/ci.enforce.md)、[Context Boundary](../../../../docs/arch/context-boundary-format.md)、[Protocol tests](../../../../docs/arch/protocol-contract-tests.md)。不改变层间方向，无架构 waiver 计划。
- 明确演进的当前合同：ProductProfileService/rollout 查询元数据、REPLANNING、关系表 Stage 身份、DSL 干预/Task fence、Todo 本地对话及状态投影。不得仅改 skill 不改 parser/UoW。
- 新版本控制数据要求兼容 reader 先行；旧二进制不能读取 scoped stop/Stage revision 时必须停写/停 worker 后升级，不能做滚动混写或自动回滚。
- 先完成统一模型/reader/停止屏障，再启用新 writer；三种引擎以能力矩阵验收，不把某条路径通过当成所有路径已支持。
- v1 保留到已知客户端迁移、旧未决 run/回执收尾，并完成旧路径回归后再单独讨论删除；本期不自动删除旧 skill、旧 session 或历史事实。
- 新 Bot 配置选择必须经验证配置/DI，不在业务代码读取环境或硬编码 Bot。skill 发布和 Bot 挂载需要单独环境验收，不能写入真实账号、私有地址或凭据。

### 10.1 评审项与推荐默认

1. **动作基线**：采用当前真实四种；若确有未列出的第四种旧动作，再明确第五种枚举需求。
2. **局部停止后恢复**：本期不支持恢复，避免停止语义退化为暂停；后续另设授权与新 revision 合同。
3. **任意多 rollout 子集**：本期不增加，先支持单个与整个 Collet；后续再演进 target union。
4. **范围与节点版本**：推荐 STAGE 在原 rollout 下产生新 Stage revision；不以整轮重跑作为隐式兼容降级。
5. **schema 发布**：采用新入口/新 schema/新会话隔离，而不是原地把旧 SHUTDOWN 改成局部停。

### 10.2 本次实际完成与未验证项

- 已完成：基于当前合同、代码、测试用例和旧 skill 的设计调查；本方案、证据页、实施/验收计划及导航。
- 本次不做：业务代码、数据库迁移、skill 新文件、Bot/环境配置、发布、激活、commit/PR。
- 验证仅限文档本地链接/新增锚点、JSON 示例解析、格式及变更范围检查；没有执行功能测试，也没有任何真实 Bot、数据库锁、取消效果或部署验收证据。
