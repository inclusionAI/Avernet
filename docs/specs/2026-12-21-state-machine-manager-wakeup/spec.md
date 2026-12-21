# StateMachine 失败与取消后唤醒创建者 Bot

提案 · 2026-12-21 · [Avernet #2610](https://github.com/inclusionAI/Avernet/issues/2610) · 目标分支 `oss-camp2026`

**提案**　首次进入失败或取消终态时，BCS 原子保存结果投递意图和公开事件。提交后由现有 Send 队列接管私有通知。主持人核实当前游戏状态后决定是否重开。本文覆盖 BCS 与 Singlebox 主持人技能，实施前的证据见[基线复现](research.md)。

## 1. 缺口与保证

目前 [Chat 成功路径](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_publication.rs) 通过 `ensure_chat_result` 回传产物。失败和取消分别由 [`fail_run` 和 `cancel_state_machine_run`](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime.rs) 收尾。Chat 会话仍在运行，主持人却没有下一次激活。另有一条[启动失败路径](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_recovery_gap.rs)直接提交失败事实，仅改 `fail_run` 会漏报。

| 边界 | 拟验证的保证 |
| --- | --- |
| 终态事务 | 同一 Run 只有一次终态 CAS 获胜。开启事件发布时只有一个对应的终态事件。有效 Chat 目标有一条持久化投递意图。 |
| 受管 Send | 正常可投的目标只有一个逻辑结果、一条 Send。进程重启或回执丢失仍沿用原身份。已关闭、已退群或已失去资格的目标不发送。 |
| 游戏恢复 | 一次失败最多产生一次有效重开。沿用 SX 的同一轮上限，常规与 PK 阶段共用两次重开预算，自动与人工合并计数。排队、Bot 接收和重开成功分别记录。 |

数据库事务只能约束持久化状态，无法保证外部模型恰好执行一次。特别是接收后推理失败、下行结果未知时，平台不凭超时再次执行游戏动作。保留正常完成路径、非 Chat 的服务会话收尾与 terminal IM。保持 HumanInput 契约，不新增 YAML 钩子，不重写调度器。

## 2. 终态先落盘

扩展 [`StateMachineEventfulTransition`](../../../apps/bcs/crates/service-api/bcs-service-api/src/port/repo/collaboration.rs) 的终态写入能力，Memory、SQLite、MySQL 共享以下条件。调用点传入类型化原因，禁止从错误文案推断。

| 原因 | 事实来源 |
| --- | --- |
| `node_failed` | 已耗尽节点尝试的派发失败、执行错误、Bot 超时或确认的在途断线 |
| `human_timeout` | 超时扫描命中运行中的 HumanInput，且本次节点失败 CAS 成功。该节点的其他错误不归入超时 |
| `startup_failed` | 原始快照或 opening 缺失、准备失败。保留 `fail_missing_startup` 对缺失事实、宽限期和创建时间的限制 |
| `publication_failed` | 已有 Chat 成功结果发布检查点明确失败并导致 Run 失败。存储错误继续向上传播 |
| `user_aborted` | 经现有权限校验的显式取消。会话或群关闭引发的系统收尾另记内部来源，跳过通知 |

1. 节点失败与 Run 失败之间可能重启。把需要跨重启保留的原因随节点失败 CAS 一起持久化，例如用现有检查点表保存按 `run_id/node_id/attempt` 唯一的小型失败事实。只有最终导致 Run 失败的 attempt 进入通知，仍可重试的节点沿用原策略。
2. 提交前按 Run 预读已完成节点 ID，稳定排序后构造摘要。在同一本地事务中，仅允许 `pending/running → failed/aborted`。受影响行数为 0 时停止后续写入。对启动缺失沿用[启动事实事务](../../../apps/bcs/crates/services/bcs-collaboration-store/src/recovery_gap.rs)，复用相同的终态追加步骤，不再做第二次 Run CAS。
3. SQL 使用预先构造的事务步骤。节点完成与终态提交先按相同顺序锁定 Run，节点写入再校验 Run 可推进及 attempt 相符。终态事务内以条件写校验预读的已完成集合未变，变化则回滚并刷新摘要，区分另一终态已获胜的情况。Memory 在同一写锁内校验并提交。对有 Bot 创建者且未进入系统关闭流程的 Chat 写入 `operation_kind=run_result`，`operation_key=run-result:{run_id}`，并使用现有事件写入机制追加对应公开事件。写入失败整体回滚。缺快照时仅取原 Run 可证明的字段，不加载最新版工作流补值。
4. 事务外继续作废未完成派发并由现有清理扫描补偿。派发、回调、超时与恢复均先检查 Run 状态，清理晚到不能让终态 Run 复活。对非 Chat 只补失败或取消公开事件，保持原有会话处理。关闭来源不伪装成用户取消。

## 3. 私有结果与公开事件

仅由服务端生成 `run_result`。正文用固定首行和一行 JSON，示例中的 `attempt` 沿用 BCS 节点序号，和主持人重开次数无关。

```text
[State Machine Run Result]
{"run_id":"sm-example","workflow":"谁是卧底 第1轮 发言","status":"failed","node_id":"speak_2","attempt":0,"reason":"human_timeout","completed_nodes":["speak_1"]}
```

- 工作流名来自原快照，节点使用结构 ID。失败节点不存在时 `node_id` 和 `attempt` 为空。已完成节点按稳定顺序列出。建议正文上限 4 KiB，列表超长时仅保留能完整放入的 ID 并标明截断。名称、ID 均限长并过滤控制字符，缺失名称用占位符。主持人生成器只用固定阶段名和座位编号命名，不向 BCS 暴露词表。通用工作流作者也须避免在元数据中写入秘密。
- [事件目录](../../../apps/bcs/api-contracts/events/v1/catalog.yaml) 新增 `state_machine.run.failed` 与 `state_machine.run.aborted`。沿用 Run 的 subject、scope、stream 和系统 actor，以 Run 与终态构造稳定 producer key。公开 data 限定终态、时间、原因类别和必要的安全节点定位，系统关闭只标明关闭来源。不公开工作流自由文本。同步更新 [envelope schema](../../../apps/bcs/api-contracts/events/v1/event-envelope.schema.json)、fixtures 和[订阅说明](../../../apps/bcs/docs/event-webhook-integration-guide.md)。
- 两种输出均由白名单字段构造，禁止输入、节点产物、原始错误、人工取消理由和玩家词。私有正文不产生公开消息事件，不进入人类历史、旁观 Bot 上下文、投递预览、工作台或失败广播。覆盖内存与 SQL 的历史读取及按 ID 查询，不能只靠 `Directed` 过滤。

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
| 终态已提交、尚未入队 | 回收过期租约，重查资格，按原键提交。若群、会话或成员失效则跳过 |
| 队列已提交、检查点回写丢失 | 优先按原键核对消息、正文、收件人及唯一 Send。必要时重入同一受管准入事务。相同记录沿用原 delivery，禁止因开关变化绕到直投 |
| 消息存在但投递为空、目标不同或正文冲突 | 标记异常并告警，禁止当作成功，也不另造一个键。查询失败与确认不存在必须区分 |
| 短暂满载 | [已有实现](../../../apps/bcs/crates/services/bcs-message-store/src/delivery/admission.rs) 会持久化 `RejectedCapacity`。建议仅对新 `run_result` 在容量锁内、查重之后、写入之前返回“暂缓”，不消耗消息身份。释放锁后退避，容量恢复再入队 |
| 已有拒绝或投递进入终态失败 | 保留失败事实并记录原因。已落库的拒绝不会因原键重放获得新名额，不重建 Send。队列只按现有规则重试明确未发出的请求 |
| 直投过程中进程退出或响应未知 | 发送前持久化发送中标记。无法证明未发送时记为不确定，禁止自动重发。可确认未发送才允许有界重试 |

**成本与活性**　采用[既有表和索引](../../../apps/bcs/migrations/sqlite/029_fixed_loop_runtime.sql)，不改历史迁移。每个异常 Run 最多新增一个结果检查点和一个公开事件。节点原因事实仅在需要跨重启时写入。摘要只读取当前 Run 的已完成 ID，按 200 条分批，按正文上限提前停止。对截断列表只需冻结有序前缀和截断标记。禁止逐节点读取产物。

沿用 leader 每秒扫描，独立游标按 `(env, operation_kind, status, aggregate_id)` 分页。建议每次最多 32 条、并发 4、单次租约 10 秒。受管在途保留可扫描状态，用 `lease_owner/token/until` 拒绝过期写回。直投发送中单独分页核对超时。空闲最多两次索引页查询，空页回绕游标，扫描错误沿用 RecoveryBackoff。每个领取项预计一次条件更新、一次点查和一至两次进度写，另计资格查询与队列原有的容量、查重、序号和提交开销。跳过退避项时推进游标，禁止持锁等待网络。建议按 1、2、4、8 秒封顶退避，90 秒后停止新尝试并记录超时。已提交但未确认的请求先核对原记录。实现时测空页、满页和持续故障下的实际 SQL 次数。

### 4.2 主持人自身激活失败

验收分别观察终态、入队、下行确认、主持人动作和后继 Run。即使 Send 完成，主持人也可能遇到限流、模型异常或工具调用失败。按 Run 关联现有投递状态与主持人处理记录，记录脱敏的失败分类和各段延迟。指标标签只用有界枚举。

后续可由主持人按 `run_id` 记录“忽略、已重开、已达上限”等处理回执。超时未见回执时先核对执行状态、阶段和后继 Run。只有确认动作尚未执行且预算允许时，才由主持人恢复未完成的处理。其余情况提示人工诊断。此扩展不在首版实现范围，平台不额外投递第二条结果。

## 5. 从玩家断线到主持人重开

### 5.1 只处理已派发的当前尝试

[主持人脚本](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/undercover.py) 默认玩家超时 420 秒，节点最多尝试一次。仅等待节点超时无法满足从杀进程开始计算的 60 秒目标。

- [WS 连接清理](../../../apps/bcs/crates/adapters/ws/bcs-ws/src/bot/handler.rs) 负责上报断开的连接身份，判定是否失败由运行时负责。通过应用服务将该连接实际接受的在途请求交给运行时，避免把同一 Bot 的待派发节点一并判为失败。派发时利用 [连接身份接口](../../../apps/bcs/crates/service-api/bcs-service-api/src/port/delivery.rs) 的 `connection_identity` 和 `deliver_on_connection` 固定连接代次。
- [派发流程](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_dispatch.rs) 在发送前已设置 Running 和请求关联。断线处理还需核对 [dispatch 检查点](../../../apps/bcs/crates/services/bcs-collaboration-store/src/dispatch.rs) 已送出、Run 与节点仍在运行、Bot、请求、连接、attempt 一致且无产物。若断线先于派发确认落盘，保留该请求的断线事实，在派发确认后复核。[WS 写队列](../../../apps/bcs/crates/adapters/ws/bcs-ws/src/bot/connection_registry.rs) 接受帧无法证明玩家已处理。建议给旧请求 2 秒回调宽限，再复核原请求是否仍待结果。新连接在线不能证明旧请求已恢复。
- 宽限后原尝试仍待结果且旧连接已断开，按该次派发失败处理。瞬断时仍有提前判失败的风险，旧请求的迟到回调须被拒绝。执行原有节点失败 CAS 和 `resume_failed_node`，保留工作流配置的重试策略。并发产物先提交则断线处理失效。未派发、重复断线、旧连接清理均不得影响新尝试。HTTP Provider 继续使用原有回调与超时机制。

### 5.2 主持人按当前事实决策

按[阶段机 SX](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/references/phase-machine.md) 接入。通知只触发核验。`uc status` 对照已确认的 `session、round、regular/PK、speak/vote、游戏 attempt、run_id`，重开命令在本局锁内再次校验。处理过的旧 Run 不占新预算。普通聊天即使包含同样的文本头也不能触发恢复。

含 HumanInput 的 Run 详情受人类身份保护。建议通过现有协作应用服务新增仅供原创建者 Bot 使用的**终态摘要查询**，由 CLI 供 `uc status` 调用。按当前身份、群、Chat 会话、成员资格和 Run 归属查验，仅读原检查点白名单字段。没有可信事实时停止自动动作。实施时同步提交请求与响应契约、鉴权拒绝用例及 CLI 测试，不放宽完整查询权限。

| 当前事实 | 主持人动作 |
| --- | --- |
| 当前发言或 PK 发言失败，尚未汇总 | `uc open-round --retry` |
| 当前投票或 PK 投票失败，尚未计票 | `uc open-vote --retry` |
| 已进入等待投票、等待 PK 发言等下一阶段 | 忽略旧通知。普通 `status` 仍显示当前入口，例如 `AWAIT_PK_SPEAK_START` 使用 `open-round`，不带 `--retry` |
| 主动取消、阶段已有结果、run_id 不符、预算耗尽 | 不自动重开。人工提示仅作最后诊断入口 |

提交前先校验本地阶段和槽位，使用临时文件准备参数，确定未发起的错误保持原状态。临发前持久化提交意图，释放文件锁后调用 CLI。以意图编号校验回写，成功后按 `run.run_id` 绑定新运行、递增预算并标记旧结果已处理。并发重放看到未决意图时不再提交。响应丢失、返回 ID 缺失或进程在提交后退出时先查证，只有能够唯一匹配本次提交才能补记成功。当前提交接口没有服务端意图编号。首版不能仅凭存在一个活跃 Run 就把它认作刚才提交的 Run，也不能凭槽位空闲判定失败。缺少可核实的匹配回执时保留未决并交人工诊断。迟到的 `speeches-set` 与 `votes-set` 也须比对游戏 attempt。

## 6. 实施与验收

1. **BCS**　补齐上述存储事务、队列入口、断线处理和事件契约。在 Memory、SQLite 与真实 MySQL 上验证回调和取消竞争、重放、启动缺失、事务回滚、提交后进程退出、租约过期与旧写回。开启和关闭队列分别测试，启用指标装饰器，检查真实 `chat.send`。覆盖准入前关闭、排队中关闭、成员移除、短暂满载、空投递、策略翻转和未知回执。
2. **主持人**　更新技能、[游戏 README](../../../singlebox/agents/6bots_undercover_game_profile/README.md) 和阶段机。覆盖正常路径、重复通知、伪造文本、用户取消、连续三次失败、旧产物、错误命令后正常开局、平票后旧投票失败及新票成功。用不同哨兵值验证两类输出、历史与失败提示均不包含词语、产物或错误原文。
3. **Singlebox 实测**　开启 Group Send 队列，在多个可独立重开的阶段连续注入 10 次，发言和投票各 5 次。随机选择已实际收到本次派发的玩家，排除预备节点和主持人。计数时和 kill 前均核对 PID 所属工作区、Bot、Run、节点、attempt、请求、派发检查点及接收证据。另做未派发断线后原 Run 可正常完成的对照。
4. **时间线**　使用单调时钟，依次保留 kill、首次终态、队列接管、主持人开始处理、首次同会话同轮同常规或 PK 子阶段的新 Run。后继 Run 时间只记录一次。玩家重连和新 Run 完成另记。恢复期禁止发人类消息或由脚本代开。每次从 kill 到首次同阶段重开 ≤60 秒，卡死 0 次。缺证据、超时、重复或错误重开均记失败并保留样本。
5. **回归和交付**　执行 [基线测试命令](research.md) 及存储、事件、授权、队列故障测试。提交逐次脱敏时间线、两分钟内的自动恢复视频和 AI 使用说明。正式验收与本文的基线复现分开记录。

评审回归依据为[主持人状态与 PK](https://github.com/inclusionAI/Avernet/pull/3366#issuecomment-7762795181)和[候选玩家与首次重开计时](https://github.com/inclusionAI/Avernet/pull/3389#issuecomment-7762768189)。

## 7. 发布与回退

先部署可识别私有消息的读写端及事件契约，再启用生产者和主持人。混合版本须保证旧消费者不会把私有结果暴露给人类。回退时先停新生产者，核对待处理检查点和队列记录，排空或隔离后再回退读写端。保留已处理身份，不批量重放历史失败。

**请维护者确认**　建议短暂满载仅对 `run_result` 暂缓准入，其他流量保持现有拒绝行为。建议原创建者只能查询最小终态摘要。两处均需在实现 PR 附独立契约测试。
