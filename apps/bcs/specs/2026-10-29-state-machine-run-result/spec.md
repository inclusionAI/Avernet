# StateMachine 异常终态结果

## 问题与范围

Chat 中的协作运行失败后，主持人末节点可能永远不会执行。平台提供唯一、私有的异常结果并记录公开状态事件。主持人根据服务端事实和游戏阶段决定恢复。成功路径、HumanInput 契约、工作流 YAML 和工作流调度规则不变。非 Chat 保留既有会话收尾与 IM 路径。

## 原子边界

失败、明确取消和启动事实缺失收敛共用终态命令。单个存储事务执行 run 状态 CAS、终结时间及内部诊断、未完成派发作废、结果 checkpoint、可投递范围内的 canonical 消息和唯一 Send、公开事件。节点完成 ID 的投影由 CAS 核对；冲突时重新投影，最多尝试三次。任一步写入失败整个事务回滚；CAS 输者读取已存在终态。启动缺失保留原始事实检查与准备宽限。内存实现同样暂存并共同提交。

系统消息的 message ID 和 client_msg_id 均为 `run-result:{run_id}`。只生成目标为原始 `created_by` 的一条 Send，消息 audience 定向该 Bot。唯一性只指业务记录，不保证网络传送、模型执行或外部副作用恰好一次。

### 等待队列容量

- 仅终态事务校验过的新异常结果可以等待。有效 Chat 的创建 Bot 收到失败或用户取消通知。成功结果、人类重跑、内部清理、普通消息和 TaskResult 均沿用原规则。普通准入无法用消息键或正文申请此待遇。
- 按 Bot 跨会话计算 `queued`。队满时在原 Send 上写入 `waiting_capacity`，保留原消息序号。每 Bot 额外等待上限取准入时的 `max_queued`，达到上限或容量为零则写入终态 `rejected_capacity`。历史拒绝永不自动重开。
- 等待不占 queued 或 running 名额，不能直接派发或绑定 Inject。配置了 `queue_ttl_ms` 时，等待项从创建时开始计时，晋升不延长截止时间。未配置时仍受会话有效性限制。直接进入队列的异常结果保留原 TTL 语义。
- 容量恢复后重新核验目标和范围，只有无尝试、无可能发送证据、未过期的原记录能在容量事务内晋升。该事务同时绑定本会话原序号之前仍有效且尚未绑定的上下文。后继准入要为等待项预留名额。派发前重新检查 Chat、群、目标成员及出站策略。
- 同一 Bot 的同一会话按原消息序号晋升。有等待项时，后到的同会话 Send 不得占用其所需槽位，防止降容后后继占位却又被前序阻塞。跨会话每轮只取各自最早的等待项，按下次检查时间和稳定行键排序。未晋升的队首先退避，其他到期会话可以继续前进。
- 到期、获授权的取消、范围明确失效分别进入 `expired`、`cancelled`、`failed`。读取暂时失败时退避。以上操作只推进投递状态，保留 Run 终态、检查点和公开事件。已经开始发送的记录仍按原传输回执规则恢复，禁止因缺少回执再次准入。

相对普通 TaskResult，复用消息序号、容量和 Send 队列，但目标是 run 创建者，无需失败 worker 仍存在。内部范围失效导致的清理中止不投递，事件 `scope_invalid=true`、原因 null。明确的用户取消为 `user_aborted`，不自动恢复。

## 消息与事件

消息固定头 `[State Machine Run Result]`，后接 JSON：`schema_version: 1`、`run_id`、`workflow_name`、`status`、`failed_node_id`、`attempt`、`reason_category`、`completed_node_ids`。节点 attempt 是平台原始编号；没有对应节点时为 null。名称来自原始快照，缺失时为 `definition_id@version`。完成节点仅包含稳定排序的 ID。字段不包含 input、instruction、artifact、投票、玩家词、堆栈或原始错误。节点失败原因与失败事实一起持久化：`node_failed`、`human_timeout`；启动及发布路径分别使用 `startup_failed`、`publication_failed`。

公开 `state_machine.run.failed` / `state_machine.run.aborted` 事件包含同一安全摘要、完成时间、持续时间和范围失效标识；事件不包含私有消息正文或产物。事件 schema 和 catalog 是契约。Bot 使用受认证保护的 `/state-machine-runs/{run_id}/result` 查询最小事实：仅原创建 Bot、仍属有效会话时可访问。响应不返回 input、节点产物和诊断，仅提供受限的 32 位十六进制 client reference 用于确认失联提交。

## 主持人

RUN_RESULT 独立于节点任务、回灌和 worker 消息。主持人先执行 `status --failed-run`，脚本核实服务端终态、会话、创建者和当前阶段；完成发言后等待投票时直接开投，旧轮次或旧阶段结果不重试。按 session、游戏轮次、regular/PK 和 speak/vote 独立持久化重试次数，最多两次；重复通知幂等，第三次停止。人工兜底调用相同验证与限额。

提交前持久化不确定状态和随机 client reference；响应丢失后只有服务端事实匹配该引用才能确认，否则停止。节点写入必须匹配轮次、阶段及尝试，旧结果不能念稿或覆盖。一次激活提交必须是最后一个工具调用。

普通 `status` 也核验本地已记录的当前 run，最多增加一次受认证的结果查询；尚无提交、
已终局或当前 run 已处理时不查询。不通过轮询或猜测运行 ID 寻找后继运行。状态查询只返回
决策，不写重试计数、已处理集合、停止标记或提交确认；即使关联标识匹配，也仅在真正
执行恢复命令时持久化确认。`run_result_action`、顶层 `next_action` 与完整 `command`
由同一决策生成，异常恢复优先于本地阶段提示。查询失败明确报错，不退回“继续等待”。
`open-*` 沿用提交锁重新核验，因此查询与执行间发生阶段变化时不会错误重开。

`open-*` 会在写入不确定提交占位前完成本地阶段校验。输错命令只返回 `WRONG_PHASE`，
不会改变 `recovery.current`，修正命令可以直接继续。显式查询旧 run 仍返回 `stale` 并禁止
重开；普通 `status` 在旧 run 已跨阶段时保留当前阶段的 `next_action`，例如平票进入
`AWAIT_PK_SPEAK_START` 后继续提示 `open-round`。PK 投票在 `tally` 落盘推进到
`AWAIT_NEXT_ROUND` 后若发生非取消类失败，`scope` 同样按本轮是否含 PK 记录匹配
`{round}:pk:vote`，返回 `follow-status` 保留下一轮交接指引，同时拒绝同轮更早的常规投票。

非终局阶段绑定了运行记录时，普通外部交接命令（`open-round`、`open-vote`、`render-ping`）
在推进下一阶段或派发遗言前同样核验前序绑定运行未被用户取消或范围失效，确认中止后
持久化 `recovery.stopped`；若前序运行在等待槽位前仍处于 `pending`/`running`，槽位释放
后会再次复核，避免等待期间被取消的运行继续推进。为保持 `status` 只读以及 `speeches-set`/
`votes-set` 纯本地写入（沿用终局计票与查询的既有边界），仅经 `status --failed-run` 查到
取消而尚未持久化 `recovery.stopped` 时，迟到的 `speeches-set`/`votes-set` 仍可推进本地
阶段，但 `recovery.current` 仍指向原已中止运行：后续普通 `status` 仍返回 `stopped` 并
隐藏 `pending_ping`，且任何外部交接或终局命令都会核验并持久化 `recovery.stopped`，不会
提交新运行、派发遗言或发布揭晓。一旦持久化 `recovery.stopped`，全阶段 `status` 和
`open-*` 直接短路停止且隐藏 `pending_ping`，迟到的 `speeches-set`/`votes-set` 写入与
底层 `render-*` 渲染均在本地拒绝执行，保持状态文件不变。

CLI 入口按职责拆为规则、YAML/副屏渲染和命令处理模块；依赖由原入口注入，所有现有命令、
文件位置和状态版本保持兼容。拆分是满足每个修改源文件不超过 1,000 行的要求。

## 主持人激活失败的后续方案

Send 完成只能证明投递链路完成，不能证明主持人处理了结果或提交了后继 run。按发生窗口
可划分为四类典型故障：

| 失败窗口 | 平台已观测状态 | 主持人本地状态 | 当前边界与风险 |
| --- | --- | --- | --- |
| 1. Send 已完成但激活未执行/半途报错 | `run-result:{run_id}` Send `completed`，无后继 run | 未变更，`current` 仍指向失败 run | 无再次唤醒，需人类「卡住了」触发 `status` 核验后恢复 |
| 2. 已跑 `status` 拿到恢复命令后崩溃 | 同上（`status` 只读不写状态） | 未扣重试次数，仍可安全重放 | 同上，若能有界重唤醒则完全幂等 |
| 3. 写入 `uncertain` 与 `nonce` 后崩溃/失联 | 可能已创建后继 run，也可能未发出 | `current.state=uncertain`、`run_id=null` | 不能盲目重提；需按 `nonce`（`client_reference`）核对服务端是否存在匹配的后继 run |
| 4. 末节点落盘后失败（无 ECHO）且处理 `RUN_RESULT` 失败 | 原 run `failed`（如 `publication_failed`），无后继 run | 已进入 `AWAIT_*`（含 PK `AWAIT_NEXT_ROUND`） | 再次唤醒后 `status` 依据服务端事实返回 `open-vote` 或 `follow-status` 即可接续 |

后续如需在不破坏现有分层边界的前提下自动收敛窗口 1/2/4 并辅助对账窗口 3，可引入独立
的处理回执状态机（而非修改 Send 语义或把游戏重试策略上移到 BCS）：

1. **三态处理回执**：在协作结果检查点之外维护 manager 处理状态，区分 `delivered`（仅投递完成）、
   `handled_stopped`（manager 显式回报因取消/耗尽/人工介入停止）与 `superseded_by_successor`
   （会话内出现了同一 `created_by` 的后继运行，或显式关联了该 `run_id`）。
2. **有界幂等补偿**：后台补偿扫描仅在 `delivered` 超过宽限窗口后触发，且补偿前必须重新核验：
   原 run 仍为非取消类 `failed`、Chat 会话仍 `running` 且群未关闭、创建者仍为会话 Bot、且会话内
   尚无后继 run 与活跃运行槽位占用。满足全部前置条件时，写入持久化补偿记录（按
   `run-result-nudge:{run_id}:{attempt}` 幂等，设置严格上限如 2 次与指数退避），投递一条轻量
   提醒消息唤醒 manager 重新执行 `uc status --failed-run`。
3. **不越权与不确定保护**：平台补偿绝不决定游戏阶段重试次数，也不替 manager 自动提交新 run；
   若 manager 本地已处于 `uncertain`，重唤醒后可通过新增按 `(session_id, created_by, client_reference)`
   受限查询最小 run ID 的只读对账端点完成去重确认，仍无法关联则停机交维护者。该方案涉及新契约
   与新存储记录，本次仅分析不实现。

## 数据访问

异常终态按 run 读取完成节点 ID，不读取产物；SQL CAS 附带完成节点集合一致性条件。投递侧沿用既有每 Bot 容量计数、会话序号、待绑定上下文查询和消息/事件写入；新事务增加 run CAS、派发作废、结果 checkpoint、可选启动 checkpoint 及事件。无数据库事务跨网络。成本随该 run 节点数量和原有待绑定上下文数量变化；尚未完成大规模负载证明。

## WebSocket 断连的快速失败检测

已投递或正在投递的 Bot 节点，其 WebSocket 连接断开时，适配器在释放旧连接占用之前通知运行时。运行时按 Bot 分页查找该断连时刻前开始、仍在运行且尚无结果的节点，核对不可变派发快照中的 WebSocket 目标、Bot、run、node、attempt、请求和启动时间，再以条件更新保存失败事实，进入原有异常终态事务。未发送的派发、HTTP Provider、已有产物、其他 Bot、旧 attempt 和新连接之后启动的工作不由此路径失败。领导权切换导致的服务端关闭不作为 Worker 故障。

连接断开无法区分进程退出与暂时性网络故障；对符合条件的在途任务，这一策略选择立即失败并允许主持人恢复，即便原进程稍后重新连接。迟到回调受到原有 attempt 和终态约束，但不能保证外部副作用恰好一次。数据库失败会传播并记录，既有恢复扫描继续提供兜底；该路径没有实现额外的持久断连事件队列。

数据库开销：每次断连至少执行一次按 `(env, assignee_bot_id, status)` 索引筛选的查询，按 `(run_id, node_id)` 游标每页最多 64 条；每个候选额外读取派发，符合条件者再读取 run、执行节点失败事务和已有终态事务。实际工作量与该 Bot 的并发在途节点数成正比，写事务不跨网络 I/O；对极高并发断连未做负载压测。处理期间旧连接占用不释放，以防新连接与旧断连混淆；长时间数据库故障可能延迟重连。

## 维护者评审入口

按下面四个行为分别评审；代码入口均相对仓库根目录。父 PR #3366 提供实现，
#3389 提供独立增量测试与工具；组合分支实跑的门禁只计一次。

| 行为 | 实现入口 | 关键验证 | 限制与判断 |
| --- | --- | --- | --- |
| 断线时哪些节点失败 | `bcs-collaboration-runtime/src/runtime_disconnect.rs` | `disconnect_recovery` 验证匹配的 WebSocket 在途 attempt、未发送派发和 HTTP Provider | 立即失败适用于匹配的在途派发；未派发玩家可以在轮到自己之前重连。短暂断网也可能终结在途工作。 |
| 首次终态共同提交哪些记录 | `bcs-collaboration-store/src/terminal_result.rs` | `terminal_result_contract` 覆盖 CAS 竞争、重放、失败回滚、节点快照 fencing | run、派发作废、结果、canonical 消息、Send 与事件使用同一事务。真实 MySQL 需要显式执行隔离数据库用例。 |
| 谁能收到结果 | `bcs-message-flow/src/queued_run_result.rs` | 私有 Send、创建者查询权限、会话/群失效、队列开关的 HTTP E2E | 只准入原创建者；容量拒绝和激活失败仍可能使主持人无法处理。Send completed 是投递层状态。 |
| 主持人为何重开、何时停止 | `referee/skills/undercover-game-referee/scripts/recovery.py` | `test_run_recovery.py` 验证服务端事实、旧阶段、nonce、并发重复、两次额度与第三次停止 | status 只给建议，open 命令持锁重验；处理回执与补偿见前文后续方案。 |

上表 Rust 路径分别位于 `apps/bcs/crates/services/`；主持人路径位于
`singlebox/agents/6bots_undercover_game_profile/`。完整文件与测试用例可据文件名定位。
