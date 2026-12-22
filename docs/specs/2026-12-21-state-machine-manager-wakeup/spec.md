# StateMachine 失败与取消后唤醒创建者 Bot

实现与验收记录 · 2026-12-22 · [Avernet #2610](https://github.com/inclusionAI/Avernet/issues/2610) · 目标分支 `oss-camp2026`

**职责与结果**　BCS 在 Run 首次失败或取消时，按事件配置、创建者资格及成功结果的投递状态，将公开事件、私有结果投递意图与终态一起提交。提交后按策略交给 Send 队列或直投。[Singlebox 主持人技能](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/SKILL.md)核实终态、阶段、结算和预算后，决定重开、继续或忽略。

功能提交 `3899f554e8` 的[真实模型验收](acceptance-3899f554e8.md)中，连续 10 次随机终止已接单玩家，主持人均在 60 秒内自行重开当前阶段，中位数 9.079 秒，最慢 10.337 秒。另见[基线复现](research.md)、[历史对局与补修](phase5.md)、[集成回归](regression.md)和 [AI 使用记录](ai-usage.md)。

## 1. 缺口与保证

[基线](research.md)中，只有 [Chat 成功路径](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_publication.rs) 通过 `ensure_chat_result` 回传产物。如今[节点失败](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_failure.rs)、显式取消、发布失败与[启动缺失](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_recovery_gap.rs)统一经 [terminate_run](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_termination.rs) 提交终态。Chat 保持运行，允许创建者处理通知。正向验收入口为 [run_result_story.py](../../../apps/bcs/scripts/e2e-test/run_result_story.py)。

| 边界 | 保证 |
| --- | --- |
| 终态事务 | 同一 Run 只有一次终态 CAS 获胜。开启事件发布时只有一个对应的终态事件。符合资格的 Chat 创建者有一条持久化投递意图。系统关闭或创建者可能已收到成功结果时跳过私有通知。 |
| 受管 Send | 正常可投的目标只有一个逻辑结果、一条 Send。进程重启或回执丢失仍沿用原身份。已关闭、已退群或已失去资格的目标不发送。 |
| 游戏恢复 | 一次失败最多产生一次有效重开。沿用 SX 的同一轮上限，常规与 PK 阶段共用两次重开预算，自动与人工合并计数。排队、Bot 接收和重开成功分别记录。 |

数据库事务只能约束持久化状态，无法保证外部模型恰好执行一次。特别是接收后推理失败、下行结果未知时，平台不凭超时再次执行游戏动作。保留正常完成路径、非 Chat 的服务会话收尾与 terminal IM。保持 HumanInput 契约，不新增 YAML 钩子，不重写调度器。

## 2. 终态先落盘

扩展 [`StateMachineEventfulTransition`](../../../apps/bcs/crates/service-api/bcs-service-api/src/port/repo/collaboration.rs) 的终态写入能力，Memory、SQLite、MySQL 共享以下条件。调用点传入类型化原因，禁止从错误文案推断。

| 原因 | 事实来源 |
| --- | --- |
| `node_failed` | 已耗尽节点尝试的派发失败、执行错误、Bot 超时或经第 5 节核实的在途断线 |
| `human_timeout` | 超时扫描命中运行中的 HumanInput，且本次节点失败 CAS 成功。该节点的其他错误不归入超时 |
| `startup_failed` | 原始快照或 opening 缺失、准备失败。保留 `fail_missing_startup` 对缺失事实、宽限期和创建时间的限制 |
| `publication_failed` | Chat 成功结果发布检查点失败并导致 Run 失败。仅在能够排除创建者已获投递时写入私有通知。存储错误继续向上传播 |
| `user_aborted` | 经现有权限校验的显式取消。会话或群关闭引发的系统收尾记为 `session_closed`，只发公开事件 |

1. 节点失败与 Run 失败之间可能重启。把需要跨重启保留的原因随节点失败 CAS 一起持久化，SQL 复用节点的 `runtime_phase=human_timeout`，Memory 保留等价事实。开启新尝试时清除。只有最终导致 Run 失败的 attempt 进入通知，仍可重试的节点沿用原策略。
2. 提交前按 Run 预读已完成节点 ID，稳定排序后构造摘要。在同一本地事务中，仅允许 `pending/running → failed/aborted`。受影响行数为 0 时停止后续写入。对启动缺失沿用[启动事实事务](../../../apps/bcs/crates/services/bcs-collaboration-store/src/recovery_gap.rs)，复用相同的终态追加步骤，不再做第二次 Run CAS。
3. SQL 使用预先构造的事务步骤。节点完成与终态提交先按相同顺序锁定 Run，节点写入再校验 Run 可推进及 attempt 相符。终态事务内以条件写校验预读的已完成集合未变，变化则回滚并刷新摘要，区分另一终态已获胜的情况。Memory 在同一写锁内校验并提交。按第 1 节的条件写入 `operation_kind=run_result`，`operation_key=run-result:{run_id}`，并使用现有事件写入机制追加对应公开事件。写入失败整体回滚。缺快照时仅取原 Run 可证明的字段，不加载最新版工作流补值。
4. 事务外继续作废未完成派发并由现有清理扫描补偿。派发、回调、超时与恢复均先检查 Run 状态，清理晚到不能让终态 Run 复活。对非 Chat 只补失败或取消公开事件，保持原有会话处理。关闭来源不伪装成用户取消。

**资格读取失败**　[会话服务](../../../apps/bcs/crates/services/bcs-session/src/application/sessionmanagementserviceimpl_2.rs)用 `try_get` 区分查无会话和存储故障。查无会话时不唤醒创建者。查询报错则向调用方返回错误，避免误判为无资格而丢失通知。[会话服务契约测试](../../../apps/bcs/crates/services/bcs-session/tests/conformance_session_services.rs)单独验证两条路径。

## 3. 私有结果与公开事件

仅由服务端生成 `run_result`。正文用固定首行和一行 JSON，示例中的 `attempt` 为从 0 开始的节点尝试号，和主持人重开次数无关。

```text
[State Machine Run Result]
{"run_id":"sm-example","workflow":"谁是卧底 第1轮 发言","status":"failed","node_id":"speak_2","attempt":0,"reason":"human_timeout","completed_nodes":["speak_1"]}
```

- 工作流名来自原快照，节点使用结构 ID。失败节点不存在时 `node_id` 和 `attempt` 为空。已完成节点按稳定顺序列出。正文上限 4 KiB，最多列出 200 项，超限时仅保留完整 ID 并设置 `truncated: true`。名称、ID 均限长并过滤控制字符，缺失快照用 `unknown`。主持人生成器只用固定阶段名和座位编号命名，不向 BCS 暴露词表。通用工作流作者也须避免在元数据中写入秘密。
- [事件目录](../../../apps/bcs/api-contracts/events/v1/catalog.yaml) 新增 `state_machine.run.failed` 与 `state_machine.run.aborted`。沿用 Run 的 subject、scope、stream 和系统 actor，以 Run 与终态构造稳定 producer key。公开 data 限定终态、时间、原因类别和必要的安全节点定位，系统关闭只标明关闭来源。不公开工作流自由文本。同步更新 [envelope schema](../../../apps/bcs/api-contracts/events/v1/event-envelope.schema.json)、fixtures 和[订阅说明](../../../apps/bcs/docs/event-webhook-integration-guide.md)。
- 两种输出均由白名单字段构造，禁止输入、节点产物、原始错误、人工取消理由和玩家词。私有正文不产生公开消息事件，不进入人类历史、旁观 Bot 上下文、投递预览、工作台或失败广播。覆盖内存与 SQL 的历史读取及按 ID 查询，不能只靠 `Directed` 过滤。
- 受管队列首次准入、前序投递取消后重新绑定均跳过私有结果。WebSocket 与 HTTP 的消息正文只有固定首行和一行 JSON。旧队列已有错误绑定时，重建正文跳过历史和附件，首次发送时在同一事务中将它们释放或转给下一条普通 Send。
- 旧会话和群历史若整页因私有通知被过滤，沿用同一 Bot 和会话参数向前补查，最多两次，每次不超过 1000 条，共用原请求的超时预算。仅可见消息产生公开游标。若连续私有页超过补查上限、同一毫秒的消息超过窗口容量或 Provider 忽略游标，仍可能无法读全。
- 处理超时节点时，群读取报错会保留运行和节点，供下次扫描重试。只有确认群已不存在才按群关闭处理。

## 4. Send 接管与崩溃恢复

参考[任务队列](../../../apps/bcs/specs/2026-09-16-task-message-queue/spec.md)、[TaskResult](../../../apps/bcs/specs/2026-09-22-manager-worker-status-notifications/spec.md) 和[一次性结果写入权](../../../apps/bcs/specs/2026-10-14-state-machine-result-queue-admission/spec.md)。

| 关注点 | 复用的语义 | StateMachine 特有处理 |
| --- | --- | --- |
| 接收者 | 结果通过 Send 主动唤醒，有效成员、运行中会话、未关闭群 | 只选原始 `run.created_by`，确认仍为 Chat Bot。准入和实际派发前都重查，不改投现任群主 |
| 生产者身份 | 稳定的消息 ID 与 `client_msg_id`，重复请求核验原记录 | `task-result:{task_id}` 对应 `run-result:{run_id}`。队列自己的 delivery、请求和后续 Bot 激活 ID 独立生成 |
| 交接 | 由消息存储一次写入消息和投递 | 终态事务属于协作存储，只写检查点。复用 Group/Send 单目标，不产生 Inject，不预写 `bcs_messages` |
| 晚到结果 | 已关闭的尝试不能重新生效 | 旧 Run 产物不得写历史、引发汇总或推进发言、投票和 PK。非 Chat 不新增 manager Send |

### 4.1 两次提交之间的处理

通过 [`StateMachineResultPublisherPort`](../../../apps/bcs/crates/service-api/bcs-service-api/src/port/state_machine_result.rs) 增加带明确结果类型的失败通知入口，由 bootstrap 连接 MessageFlowService 及其指标装饰器。复用 [MessageFlow](../../../apps/bcs/crates/services/bcs-message-flow/CONTEXT.md) 的策略、容量和调度。受管消息使用 `StateMachine` 可见域、`Directed([creator])`、独立 `run_result` 类型和带 `text` 的对象。存储准入和队列重建必须共同支持这一个受限形态，禁止客户端伪造。

Run 提交后立即尝试领取检查点，也允许 [progression scanner](../../../apps/bcs/crates/bootstrap/bcs/src/state_machine_progression_scanner.rs) 恢复。先按现有策略选定受管或直投路径，在任何外部操作前以租约令牌固定选择。检查点进度记录交接路径、下一次允许尝试时间和已知 delivery ID。成功交接后恢复责任转给队列。

| 故障窗口 | 恢复动作与断言 |
| --- | --- |
| 终态事务内失败 | 回滚 Run、事件和通知，保留可恢复的失败事实。回调与取消竞争只承认 CAS 获胜者 |
| 终态已提交、受管通知尚未入队 | 回收过期租约，按原键查重，确认缺失且资格有效才重新准入。停机超过 90 秒仍处理待交接的受管通知 |
| 队列已提交、检查点回写丢失 | 优先按原键核对消息、正文、收件人及唯一 Send。必要时重入同一受管准入事务。相同记录沿用原 delivery，禁止因开关变化绕到直投 |
| 私有 Send 已入队，创建者在首次发送前离线 | 从 Send 入队起保留 15 秒重连窗口，等待期间维持原投递、零次尝试。重连后重新核验再发送。队列 TTL 和取消仍有效 |
| 首次发送私有结果时主持人更换连接 | 仅在复查原连接已失效或 WS 明确未入写通道时，允许同一受管投递退避后重试一次。重新核对私有投影、创建者资格与连接。截止时间取入队后 15 秒、原队列 TTL 和首个 Run 截止时间的最早值。直投固定可用的连接身份，明确未入队才走原检查点的延后重试。通道已接受、超时或结果未知均不据此重发 |
| 消息存在但投递为空、目标不同或正文冲突 | 标记异常并告警，禁止当作成功，也不另造一个键。查询失败与确认不存在必须区分 |
| 短暂满载 | [容量锁](../../../apps/bcs/crates/services/bcs-message-store/src/delivery/admission.rs)继续对原有消息持久化 `RejectedCapacity`。仅对新 `run_result` 在锁内查重之后、写入之前返回“暂缓”，不消耗消息身份。释放锁后退避，容量恢复再入队 |
| 已有拒绝或投递进入终态失败 | 保留失败事实并记录原因。已落库的拒绝不会因原键重放获得新名额，不重建 Send。队列只按现有规则重试明确未发出的请求 |
| 直投过程中进程退出或响应未知 | 发送前持久化发送中标记。无法证明未发送时记为不确定，禁止自动重发。可确认未发送才允许有界重试 |

**成功发布与取消竞争**　成功结果开始投递后，显式取消无法再赢得终态 CAS。Run 仍在推进时，取消接口返回既有的 409。成功发送后丢回执、直投结果未知，或创建者的 Send 已入队而其他目标失败，都会在发布失败记录上保留 `delivery_unknown`。Run 仍会失败并产生公开事件，但不会再向创建者发送第二个结果。明确未送达时才允许发送 `publication_failed` 私有通知。没有接入细分回执的旧发布器遇到一般错误时按未知处理。

**明确拒绝准入**　准备准入失败或确认本次未提交时，按原生产者键在主库核对该创建者的既有成功结果及可能残留的 Send。单个事务内执行一条查询，最多返回一个标记。确认不存在才返回 `Failed`，由终态事务为符合条件的创建者记录一次 `publication_failed`。已有结果、查询失败或提交回执不明时保留不确定性，正常准入不增加查询。

**成本与活性**　使用 [SQLite](../../../apps/bcs/migrations/sqlite/029_fixed_loop_runtime.sql) 和 [MySQL](../../../apps/bcs/migrations/mysql/028_fixed_loop_runtime.sql) 的既有表和索引，不改迁移。每个异常 Run 最多新增一个结果检查点和一条公开事件。摘要按二进制顺序读取当前 Run 的前 201 个已完成节点 ID，最后一个只用于检测截断。事务校验同一前缀，遇到并发完成最多尝试四次。不逐节点读取产物。

[通知扫描](../../../apps/bcs/crates/bootstrap/bcs/src/state_machine_progression_scanner.rs)与其他恢复流程独立轮询，共用 Leader 生命周期。正常每秒按 `(env, operation_kind, status, aggregate_id)` 取最多 32 个 pending 检查点的 ID 和最早可领取时间，四项并行。退避中或持有租约的行只推进游标。页面或单项处理报错会触发[扫描器退避](../../../apps/bcs/crates/bootstrap/bcs/src/recovery_backoff.rs)，上限 30 秒。

[单条交接](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_run_result.rs)用 10 秒租约和令牌校验写回，网络投递不占用数据库事务。重试间隔按 1、2、4、8 秒增长，之后维持 8 秒。检查点创建 90 秒后停止发起直投。受管路径仍按原键核对持久记录，确认缺失后复查群、会话和创建者资格，再尝试准入。仅恢复 pending 检查点。直投发送中标记到期后转为未知，即使崩溃发生在写标记后、网络调用前，也不会自动重发。

[SQLite 计数测试](../../../apps/bcs/crates/services/bcs-collaboration-store/tests/support/terminal_contract.rs)只统计协作存储。一次有私有意图的终态提交先查询一次摘要，再执行一个事务。启用事件时事务内 11 条语句，禁用时 2 条。MySQL 额外锁定 Run，启动缺失另需校验并写入缺失事实。空页或整页退避只查询一次。32 项均到期时，分页加每项领取、读取、固定路径、回写各一次，共 129 次数据库操作，连续五轮暂缓计数相同。

[消息存储](../../../apps/bcs/crates/services/bcs-message-store/CONTEXT.md)另在一个主库事务内用两条查询核验消息与 Send，各最多返回两条。按客户端键查重时，数据库可能扫描同会话中该发送者更早的消息。只有未命中才走资格复查和原有队列准入。会话、成员、策略、容量和派发开销另计。断线索引在正常派发时不增加数据库访问，无关联请求的断线无需查库。每个确认断开的在途请求先做一次带条件的节点更新，MySQL 同一事务内先锁定 Run，只有更新成功才加载 Run、快照和群继续推进。

### 4.2 主持人自身激活失败

主持人执行末节点时断线，可能同时成为失败通知的离线收件人。受管队列以投递的
`created_at_ms` 为起点，独立于 Run 终态时间和调度器的 10 秒启动宽限期。两段宽限均结束后，
可调度的队首若仍离线，按原规则失败。等待原因变化和重启均不会重置入队时间。
同一 Bot 每次最多读取 8 个离线队首，按投递 ID 一次批量查询，等待原因未变时不重复写入。
[断线重连回归](../../../apps/bcs/scripts/e2e-test/undercover_recovery_story.py)
验证启动宽限结束后断线、同一投递恢复、主持人只重开一次。

验收分别观察终态、入队、下行确认、主持人动作和后继 Run。即使 Send 完成，主持人也可能遇到限流、模型异常或工具调用失败。按 Run 关联现有投递状态与主持人处理记录，记录脱敏的失败分类和各段延迟。指标标签只用有界枚举。

后续可由主持人按 `run_id` 记录“忽略、已重开、已达上限”等处理回执。超时未见回执时先核对执行状态、阶段和后继 Run。只有确认动作尚未执行且预算允许时，才由主持人恢复未完成的处理。其余情况提示人工诊断。此扩展不在首版实现范围，平台不额外投递第二条结果。

## 5. 从玩家断线到主持人重开

### 5.1 待派发的重连等待与已派发的断线处理

[主持人脚本](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/undercover.py) 默认玩家超时 420 秒，节点最多尝试一次。仅等待节点超时无法满足从杀进程开始计算的 60 秒目标。

- [发言和投票图](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/uc_graph.py)在 `runtime.state_machine.extensions` 中指定 `bcs_ws_worker_wait_ms: 15000`。只有具备连接绑定能力的运行时、显式指定该正整数的工作流、有创建者的一次性 Chat 和单次尝试的 WebSocket 节点同时满足时，才启用下述处理。其他请求沿用普通 `deliver`、原回调期限及重试策略。旧 BCS 忽略该扩展。
- 从节点开始派发计时。15 秒内玩家可以重连，扫描不为离线节点写租约。届满后扫描器领取仍为 `Pending` 的 WebSocket 派发，再查一次连接。已恢复则固定该连接发送原请求，仍离线则在租约保护下记录拒绝，按 `node_failed` 处理。重启后沿用原起点。此路径不缩短已发出请求的执行期限，也不根据断线事件提前失败尚未轮到的玩家。
- [WS 连接清理](../../../apps/bcs/crates/adapters/ws/bcs-ws/src/bot/handler.rs) 负责上报断开的连接身份，判定是否失败由运行时负责。通过应用服务将该连接实际接受的在途请求交给运行时，避免把同一 Bot 的待派发节点一并判为失败。派发时利用 [连接身份接口](../../../apps/bcs/crates/service-api/bcs-service-api/src/port/delivery.rs) 的 `connection_identity` 和 `deliver_on_connection` 固定连接代次。
- [派发流程](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_dispatch.rs) 在投递前向[进程内索引](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_disconnect.rs)登记 Bot、连接代次、Run、节点、attempt、请求和领取令牌。主持人自己的待派发任务仍等到原截止时间。派发确认后，玩家和主持人的节点都按接单连接处理断线。已确认没有发送的可重试连接错误可以回到待派发状态。发送结果不明时保留防重屏障。
- 断线时一次取走该连接的记录，释放连接资源，留出 2 秒让原请求回调。断线早于派发确认落盘时等到确认或领取期限，已确认的其他请求可单独继续。最多四个并发处理任务，取得执行许可后再检查原 Leader 任期。进程重启、任期失效、确认超时均沿用原超时恢复机制。已经开始的存储事务仍由 CAS 仲裁。
- [WS 写队列](../../../apps/bcs/crates/adapters/ws/bcs-ws/src/bot/connection_registry.rs) 接受帧无法证明玩家已处理。在存储内同时检查派发检查点已送出、Run 可推进、节点处于 `waiting_provider`、Bot、请求、令牌和 attempt 一致、尚无产物。节点 Running 或同一 Bot 有新连接都不足以决定原请求结果。
- 断线条件写入遇到存储错误时，在原处理任务中保留同一请求、尝试编号和派发令牌，依次退避 100、250、500 毫秒，最多再写三次。等待期间释放并发许可，每次重新取得许可后复查原 Leader 任期。重试只针对条件写入，不重新派发玩家任务，不消耗游戏重开预算。若条件已失效则立即结束。已提交但丢失回执的失败由推进扫描恢复。持续写入失败会返回错误，尚在运行的节点仍按原截止时间处理，此时无法保证 60 秒内重开。
- 宽限后原尝试仍待结果且旧连接已断开，按该次派发失败处理。瞬断时仍有提前判失败的风险，旧请求的迟到回调须被拒绝。执行原有节点失败 CAS 和 `resume_failed_node`，保留工作流配置的重试策略。并发产物先提交则断线处理失效。未派发、重复断线、旧连接清理均不得影响新尝试。HTTP Provider 继续使用原有回调与超时机制。

### 5.2 主持人按当前事实决策

按[阶段机 SX](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/references/phase-machine.md) 接入。通知只触发核验。`uc status` 对照已确认的 `session、round、regular/PK、speak/vote、游戏 attempt、run_id`，重开命令在本局锁内再次校验。处理过的旧 Run 不占新预算。普通聊天即使包含同样的文本头也不能触发恢复。

含 HumanInput 的完整详情仍受人类身份保护。新增[原生创建者查询契约 v1](../../../apps/bcs/api-contracts/collaboration-creator/v1.yaml)。两条查询都要求认证 Bot 为原创建者，重新检查环境、活动群、运行中的 Chat 及两处自动成员资格。更换群主不会转移权限。

- `bcs-cli --json collaborate query --run RUN --result` 读取终态检查点，返回身份范围和冻结摘要。无检查点、字段损坏或身份不匹配时停止自动动作。
- `bcs-cli --json collaborate query --run RUN --submission-id UUID` 核对原始提交的 `input.submission_id`，返回 Run、群、会话和创建者。仅当原运行已成功完成时附带 `completed: true`。复制原输入的 rerun 不可认领该回执。这两个接口均不返回原始输入、产物、错误原文或取消理由。

真实投递使用 `session_context.from_bot_id` 和 `recipient`，正文只提供候选 Run ID。纯文本激活没有会话 ID 时，先通过创建者摘要核实接收者与会话。主持人不根据最近一局推断会话，不把摘要中的节点 attempt 计入游戏预算。

主持人重连后可能同时看到上次未答复的节点和本次私有通知。以最新投递确定本次动作。
收到可信私有通知时，先核验结果，跳过旧节点。误交旧产物返回 `STALE_ATTEMPT` 时，
本次通知仍需核验。过期错误本身不授权重开，只有核验返回 `retry` 或 `continue` 才执行对应命令。

对已绑定的 Run，`speeches-set` 和 `votes-set` 在本局锁内、落盘前调用 `collaborate permission`，核对会话、群、主持人和 `active_run_id`。即使刚补记了提交回执，也要执行此检查。节点可能已失败而 Run 仍在运行，因此还要求 `active_creator_node` 对应正在等待输出的 `collect` 或 `tally`。本游戏每个节点只执行一次，BCS 节点的 `attempt` 固定为 0。游戏重开创建新 Run，单独计算第 1 至 3 次尝试。

仅当当前群主也是原创建者且仍有访问资格时，BCS 才在同一存储快照中核验 Run 和分配给该 Bot 的唯一待输出节点。查询失败、字段缺失、节点不符或尝试编号不符时，主持人拒绝写入产物、推进阶段或淘汰玩家。先升级 BCS，再启用新版技能。旧服务无法提供该字段。该查询只能确认核验时的 BCS 状态，无法与本地文件写入组成跨进程原子事务。

只有槽位被占用且调用方通过原有群主检查时才追加读取。SQL 路径重新读取 Run、会话、群和群成员各一次，Bot 注册缓存未命中时再查一次。最后用一条按环境和 Run 限定的联表查询，只取节点 ID 和尝试编号，最多返回两行以排除歧义。合计增加至多六次读取，无额外写入或轮询。群成员行数随群规模增长，节点检查范围限于该 Run。

本地结算与 BCS 末节点回执有先后之分。结算时一并保存来源 Run、原轮次、常规或 PK、发言或投票、游戏尝试及结算后的阶段。若同一 Run 随后发生 `node_failed` 且失败节点为对应的 `collect` 或 `tally`，或发生 `publication_failed` 且已完成列表含该末节点，核验通过的首次通知可补一次缺失的唤醒。正常回灌沿用原流程。

| 当前事实 | 主持人动作 |
| --- | --- |
| 当前发言或 PK 发言失败，尚未汇总 | `uc open-round --retry` |
| 当前投票或 PK 投票失败，尚未计票 | `uc open-vote --retry` |
| 已结算，核实末节点或结果发布失败，后续动作尚未开始 | `status` 返回 `recovery=continue`。发言后用 `open-vote`，平票进入 PK 或直接开始下一轮用 `open-round`。有 Bot 出局且游戏继续时用 `render-ping` 派一次遗言。刚判胜且尚未开始揭晓时用 `reveal`，成功后公布终局稿并 `finish` |
| 已发出继续命令、后继运行已启动、已发起遗言或揭晓、Run 不匹配 | 忽略旧通知。已发生的终局发布或关闭故障仍按原人工恢复流程处理 |
| 主动取消或重开预算耗尽 | 主动取消不继续、不重开。预算耗尽时禁止重开 |

`retry` 和 `continue` 都只执行脚本返回的完整 `next_action` 一次，保留 `--session`、`--sender`、`--recipient`、`--run-id`。`continue` 不带 `--retry`，不消耗重开次数，不重复结算或播报旧稿。执行时在锁内复核来源与阶段，迟到命令不得影响后继运行。

[提交与查证](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/uc_runs.py)在本局锁内先校验阶段和 BCS 槽位，按状态副本渲染。临发前持久化 UUIDv4、预期阶段、游戏尝试及先前 Run ID，释放文件锁后调用 CLI。收到与意图匹配的 `run.run_id` 后重新加锁，同时提交阶段、绑定新 Run、标记旧 Run 已处理。每轮常规与 PK、发言与投票、人工与自动共用两次重开预算。第三次失败保留诊断并停止重开。迟到的 `speeches-set` 与 `votes-set` 必须核对会话、轮次、阶段和游戏尝试。汇总与计票节点命令绑定生成它们的会话 ID，产物提交和重开都必须保留该参数。

UUID 只用于关联。服务端没有新增幂等提交保证。响应丢失、缺 ID 或进程退出时，从当前活动 Run 或可信通知取得候选，用提交核验接口逐个查证。恰好一个匹配才可补记。槽位空闲、其他活动 Run、无匹配或多匹配都保留未决意图，禁止重新提交。并发通知复用已有决定。

本地已结算时，取消可能先于私有通知到达 BCS。普通唤醒在开投、开下一阶段或生成遗言前，按原 Run 和提交 UUID 查询一次完成回执，核对会话、群和创建者。若未确认完成，再查私有终态。确认 `user_aborted` 后在局锁内记录取消并停止，无法核实时也不推进。已核准的失败续办沿用上述 `continue` 决定。每次操作最多增加两次只读请求，无轮询。

仅当本地无法启动 CLI，或原生会话启动接口在 4xx 响应中返回与本次 UUID 完全一致的 `rejected_submission_id` 时，脚本才在锁内核对并释放同一笔意图。运行时在创建前拒绝或明确未抢到空闲槽位才出具该证明。创建写入报错、快照失败、派发失败、旧版无证明的响应均按未决处理。明确拒绝后返回 `SUBMISSION_REJECTED`，保留原阶段、原运行和预算，当前激活不重发。

已绑定的决胜票在生成公开结果前、上传前和返回底牌前都要核验。允许原主持人仍在执行同一计票节点、核验成功完成的原提交，或已由 `status` 授权且复查通过的末节点失败续办。缺少终态摘要不足以证明成功。主动取消生效后，即使未消费通知也会阻断揭晓。保留本次结算绑定直到确认揭晓，补发文件也受检查。BCS 核验、上传和本地回写不能组成同一事务，不能撤回最后一次核验后已发出的内容。

## 6. 验收与已知限制

### 6.1 验收范围

[可复跑的进程中断测试](../../../apps/bcs/scripts/e2e-test/undercover_disconnects.py)使用真实 BCS、CLI、WebSocket 和主持人脚本。它随机选择五名玩家中的一名，在接单后终止该玩家的独立进程，按私有通知驱动恢复，连续检查十次。脚本测试与下面的真实模型对局分别统计，复跑方式见[回归记录](regression.md)。

[早期验收](phase5.md)基于 `5c40602d0f` 加当时本地实现，从已接单的节点中抽取玩家，含 PK 发言和 PK 投票，最慢 14.666 秒。后续分三批修复了结算与通知时序、私有正文与玩家派发前离线、受管投递与重启恢复。专项对局另外发现两次需要人工提醒的主持人断线，随后补充了主持人重连等待和通知处理指令。详见[专项对局与人工介入](phase5.md#专项对局与人工介入)。

[真实模型验收](acceptance-3899f554e8.md)针对功能提交 `3899f554e8`，证据提交为 `0e03443f1c`。Singlebox 启动脚本沿用本地改动，未包含在该功能提交中。使用单机 SQLite、真实 WebSocket 和六个运行 `qwen4-max` 的 OpenClaw Bot。Group Send 和 system 均为 `enforce`，全程未暂停派发。开局前从五名玩家中等概率、有放回地预抽 10 次，五局常规发言和投票各 5 次，无 PK。每次等待指定玩家接单且尚无产物，两次核对进程、身份、连接、请求、派发及接收证据后终止进程。全程未换人、跳样或重置计数。

下表仅汇总[最新 10 次注入](acceptance-3899f554e8.json)的 `samples[].elapsed_ms`。从调用 SIGKILL 前的单调时钟 T0 起算，单位为秒。60 秒门槛考核 T4，即首次观测到同会话、同群、同创建者、同轮、同子阶段且 ID 不同的新 Run。玩家重连和后继 Run 完成单独计时。

| 观察点 | 最快 | 中位数 | 最慢 |
| --- | ---: | ---: | ---: |
| T1 原 Run 失败 | 2.031 | 2.055 | 2.065 |
| T2 队列接管 Send | 2.032 | 2.058 | 2.109 |
| ACK 下行确认 | 2.057 | 2.113 | 2.160 |
| T3 观察到主持人调用 `status` 核验 | 4.692 | 5.290 | 6.232 |
| **T4 首次同阶段重开** | **7.896** | **9.079** | **10.337** |
| 后继 Run 完成 | 32.413 | 65.036 | 117.760 |

10 个旧 Run 各有一个失败事件、一个标为 `delivered` 的检查点和一条只发给主持人的 Send。主持人各核验一次、重开一次、扣一次预算。10 个后继 Run 全部完成，5 局均揭晓并关闭会话。95 条迟到节点事件被忽略，旧 Run 终态后新增产物为 0。卡死、人工干预、重复重开和错阶段重开均为 0。[离线脚本](verify_acceptance.py)可核对脱敏证据中的抽签、计时、Run 映射与计数。存储契约、脚本驱动的 HTTP 和 WebSocket 场景、架构检查及未通过或未执行的项目另见[回归记录](regression.md)。

### 6.2 已知限制

- 已派发请求的断线快速恢复依赖本机连接索引。重启、Leader 切换或发送结果未知时仍按原节点期限处理。
- 玩家待派发的 15 秒从节点启动算起。专项对局曾在接单前断线后第 19.734 秒轮到该玩家，第 43.086 秒重开。若轮到玩家前等待更久，断线到重开仍可能超过 60 秒。多实例切主、生产负载与模型限流缺少实测。
- 主持人的 15 秒重连窗口从私有 Send 入队算起，仅覆盖尚未尝试发送的投递。窗口结束后仍离线、发送中换连接或模型收到通知后未完成核验，均可能无法自动重开。入队和下行确认都不能替代后继 Run 证据。
- 直投在检查点创建 90 秒后停止新尝试。受管路径只恢复待处理的检查点，已失败的历史投递不会自动重建。成功结果可能已发给创建者时，BCS 抑制第二条通知。未决提交无法唯一核实时保留现场，按[主持人命令说明](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/references/commands.md)诊断。
- 受管 Send 进入 [`Unknown` 或 `CancelUnknown`](../../../apps/bcs/crates/services/bcs-message-flow/src/managed_delivery.rs) 后继续占用 Bot 执行槽和会话通道。确认下游已停止后，当前能管理目标 Bot 且有对应会话权限的人可按[私有 Run 结果处置说明](../../../apps/bcs/docs/message-delivery-service-api.md#私有-run-结果)查询脱敏状态并提交 `confirmed_stopped`、版本和理由。无法确认时不得另建 Send。未配置 `queue_ttl_ms` 且未获终态回调或人工确认时，占用可长期持续。
- 最新五局各有一条普通计票稿 `chat` 在会话关闭后才入队，派发前失败。该问题仍存在，单列在[最新证据](acceptance-3899f554e8.json)的 `games[].other_unfinished_sends` 中，未计入私有通知。

评审回归依据为[主持人状态与 PK](https://github.com/inclusionAI/Avernet/pull/3366#issuecomment-7762795181)和[候选玩家与首次重开计时](https://github.com/inclusionAI/Avernet/pull/3389#issuecomment-7762768189)。

## 7. 发布与回退

本次扩展 [BCS Service API](../../../apps/bcs/crates/service-api/bcs-service-api/CONTEXT.md)、原生 Bot 只读接口、CLI 与事件目录。Rust 的失败命令新增必填 `guard`，失败事实新增 `human_timeout`，穷举匹配需处理新增枚举分支。因此 `bcs-service-api` 从 1.0.0 升至 2.0.0，运行时、存储、消息流、适配器、装配层和测试替身须一起构建。原生只读接口及事件契约沿用 v1。数据库结构、Plugin API、WS 帧格式和 HumanInput 权限保持不变。以下为发布顺序，尚未在生产环境演练。

### 7.1 升级

1. **停止新开局及新 Run，排空旧版工作。** 按环境核对所有 `pending/running` Run 和未决 `chat_result`，包括检查点已标为 `failed` 但 Run 仍在推进的情况。旧版失败记录缺少 `delivery_unknown`，无法据此排除创建者已收到成功结果。由旧版本处理到终态，无法核实的工作连同对应数据隔离，禁止交给新版扫描器补发。
2. **先准备事件消费者和私有消息读写端。** 更新事件校验器及订阅方，使其识别两种新终态事件。确认历史、按 ID 查询、旁观上下文、投递预览与失败提示均排除私有正文。BCS 读写端与生产者在同一二进制内，没有独立的通知开关。停止流量后关闭旧实例及其扫描器，再整体切换新版。采用蓝绿部署时，切换前隔离新旧数据访问，避免两个版本同时读写同一环境。关闭队列可能转为直投，无法停掉生产者。
3. **启用新版 BCS 和主持人。** 先在隔离环境验证失败与取消各生成一条合格的创建者 Send，其他成员不可见，取消不会重开。配套升级 `bcs-cli` 和[主持人 Profile](../../../singlebox/agents/6bots_undercover_game_profile/README.md)，确认运行目录已刷新、原创建者能核验摘要和提交 ID，再开放新会话。旧局缺少已确认的 Run 绑定时，不按最近会话补绑。

### 7.2 回退

1. **先停生产者。** 停止新 Run 和主持人重开，等在途 Run 收尾后确认不再产生新结果。无法排空时停止对应 BCS 实例并隔离未决工作，禁止让旧版扫描器接手。
2. **核对并排空或隔离。** 按环境和 `run-result:{run_id}` 检查 `bcs_collaboration_delivery_checkpoints`。受管路径的 `delivered` 只表示队列接管，还须依 `progress_json.delivery_id` 核对 Send 终态。由新版完成未决交接和队列派发。隔离无法核实的直投、Send 和主持人 `pending_submission`，禁止重置租约、盲目重发或重提。
3. **最后切回兼容版本。** 保留检查点、消息与投递身份、事件去重键，以及主持人已处理映射和预算。即使队列已空，历史中仍有私有记录。保留新版过滤逻辑，或将相关数据与旧读端隔离。无法保证隔离时维持兼容读端。核实消息不可见、无重复派发后，再恢复旧版 CLI、主持人和新会话。已发布的终态事件仍需兼容消费。

**请维护者确认**　队列满载时仅对新 `run_result` 暂缓准入，其他流量保留原拒绝行为。请一并评审原创建者两条只读接口和未知投递人工处置的授权边界。
