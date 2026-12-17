# StateMachine 协作失败可靠唤醒 manager

- 日期：2026-12-17
- 状态：实现完成；本地相关 crate 测试通过（Windows 下存在 1 个与本次无关的 SQLite 文件名引号用例失败，见第 8 节）
- 所属模块：BCS / bcs-collaboration-runtime、bcs-collaboration-store、bcs-message-flow、bcs-eventing
- 目标分支：`dev`（对应上游 Issue #2610 的 `oss-camp2026` 交付范围）
- 实施范围：BCS StateMachine 终态结果通知、公开事件、恢复扫描；谁是卧底主持人技能与文档

## 1. 背景与基线复现

Issue #2610 指出：StateMachine run 成功完成时，Chat 会话会经 `ensure_chat_result`
把最终产物发回 `run.created_by`（manager）并产生 `state_machine.run.completed`；
但 run 失败或中止时，`fail_run` 只更新状态、作废未完成派发和写日志，没有面向
manager 的投递，也没有 `state_machine.run.failed` / `state_machine.run.aborted`
公开事件。谁是卧底对局的发言/投票 run 都是 `max_attempts=1`，任一玩家 Bot 断线、
出错或人类节点超时都会使 run 失败，主持人只能等人类发“卡住了”。

基线复现记录见 [reproduction.md](reproduction.md)：失败的 run 进入 Failed 后，
`run.created_by`（主持人）没有任何 Send / chat.send，公开事件流中也只有节点/run
已产生的事件；主持人下一次激活只能由人类消息触发。

## 2. 目标与非目标

目标：

1. run 首次进入 Failed 或 Aborted 时，与状态 CAS 同一事务写入 `run-result:{run_id}`
   结构化结果检查点，向 `run.created_by` 投递一条只给 Bot 的结果消息，走现有 Send
   队列（队列开启时）或 legacy Send 直投（队列关闭时），按稳定消息身份幂等。
2. 补发公开事件 `state_machine.run.failed` / `state_machine.run.aborted`，供前端和副屏。
3. 结果与事件均只包含固定头与白名单元数据，不包含节点产物和原始错误文本。
4. 主持人技能收到结果后查 `uc status`，按 SX 流程自动 `--retry`，同一轮最多两次；
   `user_aborted` 不自动重试；README 将“卡住了”降级为最后兜底。
5. 提供恢复扫描，处理“终态已提交但投递前进程退出”的重放，并保证同一 run 恰好投递一次；
   会话已结束、群已关闭或机器人已不是会话成员时不投递。

非目标：不重写调度器；不修改 HumanInput 契约；不新增 YAML 失败钩子；重试次数与策略
由 manager 决定，平台只负责可靠告知一次；不新增数据库迁移（复用现有
`bcs_collaboration_delivery_checkpoints`）。

## 3. 数据模型与原子写入

### 3.1 结果载荷

`StateMachineRunResultPayload`（`bcs-service-api`，serde deny_unknown_fields）：

| 字段 | 说明 |
| --- | --- |
| `run_id` / `group_id` / `session_id` | 原 Run 与 Chat 会话身份 |
| `recipient_bot_id` | `run.created_by`（结果唯一接收者） |
| `workflow_name` | 原始 Run 快照的定义名；快照缺失时退回 `definition_id` |
| `status` | `failed` / `aborted` |
| `reason` | `node_failed` / `human_timeout` / `startup_failed` / `publication_failed` / `user_aborted` |
| `failed_node_id?` / `failed_attempt?` | Failed 时最近失败的节点与 attempt；Aborted 为空 |
| `completed_node_ids` | 状态为 Completed 的节点 ID 列表（不含 Skipped） |
| `created_at_ms` / `deadline_ms` | 写入时间与首次投递期限（90 秒，不续期） |

结果消息文本由 `StateMachineRunResultPayload::render_bot_message()` 固定渲染：

```text
[State Machine Run Result]
run_id=<run_id>
workflow=<workflow_name>
status=<failed|aborted>
reason=<reason category>
failed_node=<node_id|->
failed_attempt=<n|->
completed_nodes=<id,id|->
```

字段值替换换行、截断到 256 字符。结构本身不含 `artifact_text`、`error` 或任何
自由文本，从类型上杜绝节点产物、玩家词语和未脱敏错误全文进入结果消息与公开事件。

### 3.2 终态事务

`StateMachineEventfulTransition::FailRun` 扩展了现有 eventful transition：

- 输入：`run_id`、终态（Failed/Aborted）、`error`、`completed_at_ms`、可选公开事件、
  可选结果检查点 payload、可选启动失败事实与 grace 标志。
- Memory 与 SQL 存储在同一临界区/事务内：
  1. 仅当 run 仍为 Pending/Running 时更新状态、错误、`updated_at_ms` 与 `completed_at_ms`；
     否则返回 `false`，不写事件、不写检查点。
  2. 写入 `bcs_collaboration_delivery_checkpoints`：
     `operation_key = run-result:{run_id}`、`aggregate_kind = state_machine_run`、
     `aggregate_id = run_id`、`operation_kind = run_result`、`status = pending`，
     `payload_json` 为上述 payload，`deadline_ms = payload.deadline_ms`。
  3. 若有启动失败事实，同时写入既有的 `startup_failure` 检查点（`smrun:{run}:startup-failure`）。
  4. 追加公开事件记录（如有）到同一个事务/事件存储提交中。
- SQL 路径使用带 `affected_rows=0` 停止语义的条件 UPDATE：CAS 失败时后续检查点与事件
  都不执行并返回 `false`，与 Memory 语义对齐。
- 启动失败路径沿用原有 grace 规则：恢复路径要求 `failed_at_ms >= created_at + 90000ms`，
  前台准备错误（`preparation_error` 存在）可立即失败；缺失事实（snapshot/opening）
  仍需仍不存在。

触发入口：

| 入口 | reason |
| --- | --- |
| `resume_failed_node` 节点失败达到 max_attempts | `node_failed`；HumanInput 节点超时错误映射为 `human_timeout` |
| `fail_dispatched_node` 派发失败 | `node_failed` |
| `ensure_chat_result` 发布失败 | `publication_failed` |
| `start` / `rerun` 打开消息准备失败 | `startup_failed` |
| `converge_missing_startup` 缺失原始启动事实 | `startup_failed`（同一事务写入 startup_failure 与结果检查点） |
| `cancel_state_machine_run` | `user_aborted` |

只有 Chat 会话且存在 `run.created_by` 时写入结果检查点；非 Chat 会话（如
ServiceInvocation）继续使用既有 terminal IM / session 完成路径，“第一版只覆盖 Chat 会话”。

### 3.3 投递与“恰好一次”

- 投递端口：`StateMachineResultPublisherPort::publish_state_machine_run_result`
  新增命令 `StateMachineRunResultPublishCommand`，返回 `Accepted` 或 `Skipped`。
- 运行时在 `fail_run` / abort / 启动失败 CAS 成功后立即尝试投递，失败时记录告警并保留
  Pending 检查点，由恢复扫描重试；不把投递失败回滚为 run 状态回退。
- 检查点租约：`claim_run_result` 以 owner/token/lease_until CAS，同一 run 并发只允许
  一个投递者；`finish_run_result` 提交 Delivered/Skipped/Failed；`release_run_result`
  只释放本租约。超过 `deadline_ms` 的 Pending 在 claim 时收敛为 Failed，不再重放。
- 消息身份：`message_id = client_msg_id = run-result:{run_id}`。队列路径调用
  `ManagedMessageDeliveryService::admit`；重复准入命中同一 `sender_id + client_msg_id`，
  返回 duplicate 而不产生第二条消息或第二组投递。legacy 路径先用
  `append_message_with_id` 持久化稳定身份，命中既有消息即视为已接受。
- 新消息形状：`sender_id = "system"`、`SenderType::System`、
  `message_type = "system"`、`content = {"text": <固定文本>}`、
  `owner_bot_id = Some(recipient)`、
  `visibility_domain = StateMachine`、`audience = Directed([recipient])`。
  普通历史按 Domain/Audience 过滤，仅该 Bot 的 Full 视角可见，不会作为人类公开群消息展示。
- 队列策略：复用 Group/System 共用的 `flow_enabled.group`（有效配置要求 group 与 system
  同时开关）与 `bot.mode=enforce`；目标受管时写入队列（`flow_kind=System`、单个
  `DeliveryType::Send` 目标、`QueuedGroupProjection::system`），不受管时 legacy 直投
  `BotDeliveryKind::Send`。队列投递前 `revalidate_queued_access` 仍会复查会话运行中、
  群 Active、目标仍是会话成员。
- 边界检查在运行时投递前与 message-flow 准入/派发时各做一次：
  1. 群存在且 `GroupStatus::Active`（未关闭）；
  2. 会话存在、属于同一群、`SessionStatus::Running`、`SessionKind::Chat`；
  3. 接收 Bot 仍是会话中的 Bot 参与者。
  任一不满足返回 `Skipped`（运行时把检查点收敛为 Skipped，不投递且不再重试）。

### 3.4 恢复扫描

`CollaborationRuntimeService::recover_state_machine_run_results(after_run_id, limit)`
独立分页扫描 Pending 结果检查点并调用同一投递逻辑，已接入
`state_machine_progression_scanner`（与 progression/terminal IM 扫描同循环、各自游标与退避）。
扫描不会改变 run 状态；重复扫描或进程重启后已 Delivered/Skipped 的检查点不会被再次领取。

### 3.5 公开事件

新增事件（Catalog、Event Envelope schema、fixtures、section 16 inventory 已同步）：

- `state_machine.run.failed`：`failed_at`（UTC RFC3339）、`duration_ms`、`reason`、
  `failed_node_id?`、`failed_attempt?`、`completed_node_ids`。
- `state_machine.run.aborted`：`aborted_at`、`duration_ms`、`reason`、`completed_node_ids`。

两者与状态终态转换及结果检查点在同一事务写入，subject 为 `state_machine.run`/
`run_id`，stream 为 `state-machine-run:{run_id}`，不包含 output/error/artifact 字段。
前端与副屏通过公开事件订阅消费，不依赖 Bot-only 结果消息。

### 3.6 迟到节点产物

现有节点完成/失败 CAS 已要求 run 仍为 Running 且节点处于对应 Running attempt；
run 进入 Failed/Aborted 后，迟到 Bot 回调、超时扫描、人类回复和迟到派发都不会改动
节点或推进阶段；新增测试对此做了显式断言。失败结果消息本身只含元数据，不含迟到产物。

## 4. 与 TaskResult 的语义对照

| 维度 | TaskResult（ManagerWorker） | StateMachine Run Result |
| --- | --- | --- |
| 触发 | Worker final/error/aborted 回调，同事务写入结果消息行与投递 | run 首次 Failed/Aborted 的 CAS 事务内写入 `run-result:{run_id}` 检查点 |
| 接收者 | 原 Manager（去重 `task-result:{task_id}`） | `run.created_by`（`run-result:{run_id}`），仅 Chat 会话第一版 |
| 投递通道 | 现有 Send 队列（`flow_kind=Task`）或 legacy 直投 | 现有 Send 队列（`flow_kind=System`，复用 Group/System lane）或 legacy 直投 |
| 幂等 | 稳定 message id/client_msg_id + 队列准入 duplicate；终态 CAS 防双发 | 原子终态 CAS 只写入一次检查点 + 租约 claim + 稳定 message id 双重幂等 |
| 边界检查 | Manager 仍为参与者、session Running、group Active；队列派发再校验 | 复用同一组边界检查，运行时+准入+队列派发三层校验 |
| 内容 | 任务结果正文/错误（按 response_mode 投影） | 固定文本头+白名单元数据，绝不含节点产物/原始错误/玩家词语 |
| 公开事件 | 既有 task 事件投影 | 新增 `state_machine.run.failed` / `aborted` 公开事件 |
| 平台职责 | 可靠告知一次，重试由 Manager 判断 | 可靠告知一次，重试由 manager（主持人技能）判断，最多两次 |
| StateMachine 特有 | — | 已完成/失败节点列表、reason 分类（含 human_timeout/startup_failed/publication_failed）、迟到节点产物隔离、非 Chat 会话不发送该 Bot 结果（由服务会话完成/terminal IM 承担） |

## 5. 主持人技能接入

- `SKILL.md` 新增“运行失败结果唤醒”：识别 `[State Machine Run Result]`，先解析 `reason`；
  `user_aborted` 不重试并告知新建会话；其余先 `uc status --session "$session_id"`，再按
  phase 走 SX：`SPEAK_RUNNING`/`PK_SPEAK_RUNNING` -> `open-round --retry`；
  `VOTE_RUNNING`/`PK_VOTE_RUNNING` -> `open-vote --retry`；
  `AWAIT_VOTE_START`/`AWAIT_PK_VOTE_START` -> `open-vote`；
  `AWAIT_PK_SPEAK_START` -> `open-round`。
- `undercover.py` 在 `prepare_speak_run`/`prepare_vote_run` 的 retry 分支新增上限：
  当前阶段 renders >= 3 时返回 `RETRY_LIMIT`（首次渲染为 1，最多两次重开），
  自动恢复与人工兜底共用。
- `phase-machine.md`、`README.md`、`referee/KNOWLEDGE.md`、`HEARTBEAT.md`、`OKR.md`、
  `RULES.md`、`boards.md` 已同步：失败结果唤醒为主路径，人类“卡住了”为结果消息未送达
  或 manager 激活连续失败时的最后兜底；迟到的节点产物/旧 run 结果不推进阶段。

## 6. 加分项：manager 处理结果消息时自身激活失败

分析：平台把结果消息可靠入队（或 legacy 直投成功）后，若 manager 的这次激活因 Bot
离线、容器启动失败、模型调用失败或上下文写入失败而未执行重试，消息仍留在会话历史/队列
中，不会丢失；主持人的下一次激活查询 `uc status` 仍能看到 phase 停在 RUNNING，可再次
按 SX 恢复。但平台无法感知“manager 已读未处理”与“未激活”。

建议（本期不实现）：

1. Manager 侧持久化“已处理的 run-result run_id / 重试次数”，在每次激活开头先查询待处理
   的终态结果（可由 BCS 提供只读查询或由结果消息稳定 ID 去重），保证再次激活时自动补偿。
2. 平台侧记录结果消息的投递终态（队列 delivery 的 Completed/Failed 与 manager 后续激活
   的确认信号），对“已投递但 manager 激活失败”保留一个可查询的 recovery hint；由主持人
   技能在下一次任何唤醒先走 SX 检查，不新增独立自动重试调度器。
3. 同一轮重试计数同时落在状态文件（renders）与服务端 run 记录，避免 manager 本地状态
   丢失导致超过两次重试。

## 7. 验证与测试

新增/覆盖测试：

- `bcs-collaboration-store/tests/run_result_contract.rs`（Memory + SQLite）：
  FailRun 原子写入状态/结果检查点、重复终态不变、claim/租约/finish/过期、startup_failure
  与结果检查点同事务、grace 规则。
- `bcs-collaboration-runtime/tests/runtime_progression/run_result.rs`：
  - 失败 Chat run 恰好一次投递，结果文本字段齐全且不含节点产物/错误/玩家词，公开事件
    `state_machine.run.failed` 字段正确且已持久化；
  - abort 投递 `status=aborted reason=user_aborted` 与 `state_machine.run.aborted`，重放不重复；
  - 发布者失败保留 Pending，恢复扫描恰好补投一次；
  - 会话已结束或接收 Bot 被移除时 Skip 且不调用发布者；
  - 失败后迟到节点终态、重复 cancel、重复扫描均不再次投递，节点状态不回退。
- `bcs-message-flow/tests/state_machine_run_result.rs`：
  legacy 与队列两条路径、bot-only audience/StateMachine domain、`run-result:{run_id}` 幂等、
  群关闭/会话结束/非成员边界 Skip、队列只产生 manager 单个 Send 投递。
- 事件契约：`catalog.yaml`、`event-envelope.schema.json`、两个 fixture、catalog 单元测试
  事件数 18、设计文档 section 16 表同步。
- 主持人技能：Python 单测（除依赖 POSIX 路径分隔符的 1 项环境性失败及 `python3` 解释器差异外）通过，
  新增 `test_retry_limit.py` 覆盖 `RETRY_LIMIT`；`test_prompt_contracts` 的渲染快照保持不变。

目标分支验证（`oss-camp2026`，Linux 环境经本地 WSL Ubuntu 22.04 + Rust 1.94.0 执行离线构建）：
- `cargo test -p bcs-collaboration-runtime --test runtime_progression`：267 passed；
  另有 4 个 `bootstrap_migrations` 既有测试因仓库经 Windows 挂载目录读取到 CRLF 失败，与本次改动无关
  （Linux 原生 LF checkout 不触发）；
- `cargo test -p bcs-collaboration-store --test run_result_contract memory_run_result_contract`：
  passed；`sqlite_run_result_contract` passed；
- `cargo test -p bcs-message-flow --test state_machine_run_result`：3 passed；
- `cargo test -p bcs-message-flow --lib`：全部通过；
- `cargo test -p bcs --lib state_machine_progression_scanner`：9 passed；
- `cargo test -p bcs-cli --test e2e custom_collaboration_test`：11 passed；
- `cargo test -p bcs-eventing --lib`：7 passed；
- `python -m pytest tests/event_contract/test_event_catalog.py -q`：12 passed；
- 主持人技能 `test_retry_limit` / `test_prompt_contracts`：通过。

## 8. 已知限制与遗留

- 真实 singlebox 多 Bot 图形界面部署仍需在可运行 singlebox 的环境人工演示；本轮连续 10 次故障注入
  与主持人自动恢复由自动化测试覆盖，并附自动化 headless 演示视频
  `demo/issue-2610-fault-recovery-demo.mp4`（77 秒）。
- 事件契约 Python 测试依赖 `pytest/pyyaml/jsonschema`；Linux CI 会运行原始门禁。
- 无 schema 迁移；复用 `bcs_collaboration_delivery_checkpoints`。
