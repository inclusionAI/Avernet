# DSPy 玩家接入笔记

本文对应 [Avernet #2611](https://github.com/inclusionAI/Avernet/issues/2611)。接入命令见 [README](README.md)。本次只实现独立玩家、验证工具和测试，未改动 BCS、原主持人或原玩家。**真实混合牌桌已完成 3/3 局**（真实本地 singlebox BCS + 5 个 OpenClaw 进程 + 1 个独立 DSPy 进程，人类席位由 `scripts/mixed_games.py` 以 `participant` 视野代填），离线回放与回环测试额外覆盖了 PK、弃权、遗言与 `chat.abort` 迟到返回路径。

## 数据从哪里来

参考 [BCN 接入协议](../../../docs/bot-integration.zh-CN.md)、[游戏教程](../../../docs/undercover-game-tutorial.zh-CN.md)、[原版玩家规则](../6bots_undercover_game_profile/player-hehe/skills/undercover-game-player/SKILL.md)、[Google ADK](../google-adk-undercover-player/) 和 [Smolagents](../smolagents-undercover-player/) 的接入方式。一个群可以有多局，每个完整的 canonical session ID 对应一局。

1. [transport.py](src/dspy_player/transport.py) 连接 BCN，完成身份协商、注册、心跳和重连。[cli.py](src/dspy_player/cli.py) 从环境配置组合连接与引擎。
2. [runtime.py](src/dspy_player/runtime.py) 分派 V3 请求，确认交付 ID、会话与阶段。它只依赖 [Player 接口](src/dspy_player/domain.py)，不直接调用模型。
3. [tasks.py](src/dspy_player/tasks.py) 按 [BCS 节点构造器](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime.rs) 和[裁判渲染器](../6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/run_rendering.py) 解析文本。先处理群上下文和发送者前缀，按 JSON 边界解开 Input，再从末尾取 Instruction。其他玩家引用的标题不能替换本节点的裁判指令。
4. [engine.py](src/dspy_player/engine.py) 为本次任务新建一个 `dspy.Predict`，只将校验通过的 `answer` 交回运行时。没有工具、子进程或读取其他玩家状态的接口。三局驱动是单独运行的测试程序。

## BCN 约定与玩家责任

| 环节 | BCN 协议或上游提供 | 本实现负责 |
| --- | --- | --- |
| 连接 | 首帧 `bot.connect` 返回协议版本、能力、身份 | 显式请求 V3，`client_kind=dspy-undercover`，核对响应 ID 和两项布尔能力 `unified_run_events`、`canonical_session_id`。不申请 MCP，不导入服务端下发的环境变量 |
| 注册 | `POST /bots/onboard` 接受 Bot 令牌和名称 | 以同一源地址注册，检查 `onboarded`。以临时文件、同步和原子替换保存端点、UUID 和令牌，持久化失败即停止。旧 UUID、令牌或端点不一致时拒绝静默换号 |
| 保活 | `bot.status` 请求及应答 | 每 60 秒一次，校验应答 ID。下一次心跳仍无应答时重连。连接故障、`already_connected` 等从 1 秒起退避，上限 30 秒。重新上线后清零退避 |
| 交付 | `chat.send` 携带 `session_key`、`bcs_session_id` 和具体节点 | 两个 ID 必须相同且非空。解析后先写完 ACK，再创建决策任务。优先用交付幂等键作 run ID，缺省用请求 ID。同一 ID 和相同正文只补 ACK，会话或正文冲突即拒绝 |
| 终态 | `chat` 事件使用 camelCase 和 run 内递增序号 | 不流式发送草稿。一次终态写入，`seq=1` 内外一致，带 `runId`、`sessionId` 和毫秒 `ts`。写入失败结束连接，不再补发第二个 error |
| 观察与查询 | `chat.inject` 静默投递，`chat.history` 查询指定会话 | 观察只 ACK，不积累广播。玩家不保留聊天记录，历史返回空数组，避免把私牌和未公布的票通过历史接口暴露出去 |
| 取消 | `chat.abort` 指明原始会话及 run | 对两者精确匹配，取消本地执行任务并确认后发唯一 aborted 终态和 ACK。已终态返回空列表。未知 run 或会话错配返回错误，不影响其他 run |

每个 canonical session（`group:session`）独立保留本局的座位、本人词和阶段位置（LRU 上限 256 个会话）。同群并行多个会话时互不驱逐、互不串牌；同一会话进入后续阶段时，旧任务失去发布权限且落后阶段会被拒绝。常规发言、预备、投票、PK 发言、PK 预备、PK 投票和回合末任务按轮次推进。不同群与同群不同会话均可并行。

断线后清理运行时、座位和词，仅在内存中保留最近 2048 个已封存交付的 ID、会话和摘要用于去重。重连需要从新的带牌任务恢复本人信息。无法确认上一局上下文时不猜遗言。无法跨进程重启保证去重，断线时也无法保证对端已收到最后一次写入。

## 两份声明式合约

| 节点 | 可见信息 | 输出门槛 |
| --- | --- | --- |
| `speak_N` / PK 发言 | 当前裁判指令、历轮公开发言、直接上游原话。仅 PK 发言额外传入已公布票面 | `UndercoverSpeechSignature` 生成一行，最多取节点限制与 25 中的较小值。拒绝整词、连续两字、拆字说全、超长、控制字符和常见解释前缀 |
| `vote_N` / PK 投票 | `UndercoverVoteSignature` 仅收到本人座位、本人词、公开发言的轮次/阶段/席位/正文、合法选项和纠错提示 | 取裁判候选与存活名单的交集，再去掉自己。答案必须与选项完全相等。PK 禁止弃权。普通局仅在裁判允许且没有可用描述或没有目标时提供「我弃权」 |
| `vote_start` / 轮末预备 | 节点类型 | 固定回执，不推理。投票开场白与裁判要求逐字相同 |
| 遗言 | 本次直接任务给出的公开原话，同局底牌只用于本地校验 | 使用发言签名，遵循裁判遗言上限 35 字，提示引用原话，拒绝本人泄词 |

投票时不转发整段原始 Input、Instruction、Upstream Outputs、票面或群历史。每个节点通过 `dspy.context` 隔离 LM 设置，关闭历史、trace、响应缓存、原生工具和 ChatAdapter 到 JSONAdapter 的自动回退。供应方仍会收到本节点允许的输入，需要选择可信的模型端点。

`dspy.LM` 显式指定 `model_type="chat"` 和 OpenAI 路由。每次请求超时参数为 25 秒，关闭 SDK 自带重试。输出解析失败或违规最多纠错两次，保留本节点输入，只追加规则提示，不回灌错误草稿。三次均失败时只返回脱敏 error，不提交非法票或编造发言。运行时使用 80 秒与上游正超时值中的较小值。取消能阻止继续提交或纠错，供应商已接收的请求是否停止计费取决于供应商。

## 实现中需要特别核对的细节

- **直派任务的空值**。[BCS 的任务构造器](../../../apps/bcs/crates/services/bcs-message-flow/src/task_flow/support.rs) 会把 `timeout_ms` 和 `idempotency_key` 显式写成 null。把它们当作非法字段会让遗言失败。回归用例覆盖省略、空值与非法数值三种路径。
- **取消与迟到返回**。单靠超时上下文无法防住忽略取消的模型。运行时将模型调用与可发布结果的本地任务分开，让取消和终态写入共用一把锁。超时后即使模型返回正文或抛错，也没有可用的发送路径。
- **投票隔离**。原版裁判的 Input 可同时包含 `history` 和 `voteHistory`。仅删掉上游文本仍会把票面带入投票。回环 HTTP 测试直接检查了发给兼容模型的请求体。
- **裁判的能力边界**。原版 [check_text 和 parse_vote](../6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/game_rules.py) 会检查对家完整词，玩家只知道自己的词。钝度、谐音、线索真实性和是否撞到对家词仍需实战复核。裁判也能解析部分宽松票面，本玩家将输出限制为严格格式。
- **Windows 导入与 Linux 复跑**。原版 recovery 模块导入 POSIX 的 `fcntl`。Windows 离线测试在导入期间临时提供空模块并随即恢复；WSL2 Linux（Ubuntu 22.04、CPython 3.12.16）下已使用原生 `fcntl` 完整复跑全部 133 项测试与离线脚本。
- **同群并行会话隔离**。实机验证中发现在同一协作群并发开启多个会话（例如自动跑局与浏览器手动新会话交错）时，若按 `group` 维度追踪牌桌并永久拉黑旧会话，会导致旧会话重试时被 `invalid_request` 拒收并在 BCS 侧等待整段节点超时。运行时已改为严格按 canonical `session_key`（`group:session`）分桶管理（LRU 上限 256），同群多会话互不驱逐、互不串牌，同时保留单会话内的底牌不可变与阶段单调校验。
- **中文 `bot_uuid` 兼容性**。本地 singlebox 启动 `6bots_undercover_game_profile` 时，原版 OpenClaw Bot 以中文名称作为 `bot_uuid`（如 `谁是卧底主持人`）。三局驱动 `scripts/mixed_games.py` 的预检校验允许合法的非 ASCII 可打印标识符，并对 `GET /bots/{id}` 做 `urllib.parse.quote` 路径编码，同时拒绝空白及路径/查询保留字符（`/`、`\`、`?`、`#`、`%`、`.`、`..`）。

## 实测证据

以下结果分别在 Windows（CPython 3.12.14、DSPy 3.5.1）与 WSL2 Linux（Ubuntu 22.04、CPython 3.12.16、DSPy 3.5.1、OpenClaw 2026.5.12、本地 BCS `0.1.4-beta.3`）实测。离线测试与协议握手验证未调用外部模型；真实 3 局混合对局通过当前进程临时环境变量接入 OpenAI 兼容端点（全栈未将密钥写入仓库或磁盘配置）。运行方式见 [README](README.md#离线验证)。

| 证据 | 结果 | 能说明什么 |
| --- | --- | --- |
| `python -m pytest -q` | 133 项通过（Windows 与 Linux 原生 `fcntl` 均通过） | 包含真实 HTTP / WebSocket 回环、原版裁判、同群并发会话隔离、中文与非法 `bot_uuid` 预检测试 |
| `python -m scripts.abort_evidence` | 迟到成功、迟到错误各 1 次，顺序均为 `ack -> aborted -> abort_ack`，额外事件共 0 条 | 强制模型在收到取消后仍继续，验证取消后不再发迟到正文或二次终态，重复取消返回空列表 |
| `python -m scripts.replay` | 3 组独立发言与投票节点，4 次纠错，最终违规 0 | 原裁判渲染 YAML，真实 DSPy Predict 配合 DummyLM，再把最终正文交给原裁判检查 |
| 真实 BCS BCN V3 握手与重连 | 首连 `bot.connect` (V3) + `/bots/onboard` 成功，停止后复用持久身份重连无重复注册 | 无需调用外部模型即可确认 BCN V3 能力协商、身份原子落盘（0600）与断线重连 |
| 真实 BCS + 5 OpenClaw + DSPy | **3/3 局完成**（3 场独立会话，耗时约 9 分钟，人工「卡住了」介入 0 次，阶段重开 0 次） | 真实混合牌桌全流程自动收尾，1 名原主持人 + 4 名原 OpenClaw 玩家 + 1 名 DSPy 玩家 + 1 名人类席位 |

### 真实 3 局混合对局脱敏记录

三局在专用 `manager_worker` 群中连续自动运行，群成员为 `谁是卧底主持人`（Manager）、4 名原版 OpenClaw 玩家（`玩家稳健老陈`、`玩家话痨小满`、`玩家和事佬阿和`、`玩家逻辑控林工`）与 `玩家推理小笛`（Worker），第 5 名原版玩家保持群外。每局由原版裁判随机抽词并分配座位，终局全部 `phase=FINISHED` 且已揭晓，以下统计由 `scripts/mixed_games.py` 脱敏导出并与原裁判文件 SHA-256 逐一核对一致：

| 局次 | 会话后缀 | DSPy 座位 / 身份 | 胜方 | 轮数 | 发言数（字数） | 有效选人票 | 弃权 / 无效 / 非标准票 | 超长 / 泄词 / 多行 / 发言违规 | 阶段重开 / 人工「卡住了」 | 原裁判文件 SHA-256（前 12 位） |
| --- | --- | --- | --- | ---: | --- | ---: | --- | --- | --- | --- |
| 第 1 局 | `bcf98c2f` | 2 号 / 平民 | 平民胜 | 1 | 1（19 字） | 1 | 0 / 0 / 0 | 0 / 0 / 0 / 0 | 0 / 0 | `10e61a99a46b` |
| 第 2 局 | `82c3616d` | 6 号 / 平民 | 平民胜 | 1 | 1（14 字） | 1 | 0 / 0 / 0 | 0 / 0 / 0 / 0 | 0 / 0 | `f91e6f97df4e` |
| 第 3 局 | `80d96baa` | 5 号 / 平民 | 平民胜 | 2 | 2（17、16 字） | 2 | 0 / 0 / 0 | 0 / 0 / 0 / 0 | 0 / 0 | `a5fd2947fda4` |
| **真局合计** | 3 场独立会话 | 座位 2 / 6 / 5 | 3 局平民胜 | 4 轮 | **4** | **4** | **0 / 0 / 0** | **0 / 0 / 0 / 0** | **0 / 0** | 3 份均已核验 |

### 离线节点与真实混合桌违规率对照

重试次数统计模型草稿纠错次数（离线脚本可观测），违规次数统计最终送交原裁判的文本。

| 样本 | 发言数 | 超字数 | 泄词 | 有效选人 | 明确弃权 | 无效票 | 非标准票 | 发言 / 投票重试 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 常规，注入超长和自投 | 1 | 0 | 0 | 1 | 0 | 0 | 0 | 1 / 1 |
| PK，注入连续两字泄词和弃权 | 1 | 0 | 0 | 1 | 0 | 0 | 0 | 1 / 1 |
| 无公开描述，允许弃权 | 1 | 0 | 0 | 0 | 1 | 0 | 0 | 0 / 0 |
| 离线合计 | 3 | 0 | 0 | 2 | 1 | 0 | 0 | 2 / 2 |
| **真实混合桌（3 局合计）** | **4** | **0** | **0** | **4** | **0** | **0** | **0** | 运行时静默，终态 0 违规 |

**样本边界说明**：本次 3 局真实对局中，随机分牌下 DSPy 均拿到平民牌，且 3 局均在 1–2 轮内正常投出卧底结束，未触发平票 PK 或 DSPy 出局遗言分支；PK 发言/投票、遗言与 `chat.abort` 迟到丢弃行为目前由 `scripts/replay.py`、`scripts/abort_evidence.py` 和 133 项单元测试覆盖。真实对局中的人类席位由 `scripts/mixed_games.py` 以固定台词代填，主持人与 5 名 Bot 均运行真实引擎与真实模型。

## 如何复现真实验收

按 [README 第 3 步](README.md) 建专用群并运行 `scripts/mixed_games.py`。只读预检先核对本地身份、群策略、原主持人、四名原版玩家、DSPy 名称及各自在线状态。自动模式由脚本扮演人类席位，主持人与五名 Bot 仍走真实引擎。单局结束后才读取对应的原裁判文件，校验会话 ID、玩家 UUID、终局、揭晓和计票标志，保留脱敏计数与文件摘要。

最终检查三份不同局的记录和汇总。要求每局有发言与投票，`valid_targets + abstentions = ballots`，并记录违规、非标准票、重开阶段和人工介入。PK 的投票者是所有存活玩家，统计不能只计算参与 PK 发言的人。原始状态含各方身份和词牌，勿随报告提交。线下手动汇总仅能证明状态文件的内容，不能独立证明参与进程的引擎类型。
