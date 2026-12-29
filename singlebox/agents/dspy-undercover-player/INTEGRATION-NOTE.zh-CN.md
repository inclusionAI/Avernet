# DSPy 玩家接入笔记

本文对应 [Avernet #2611](https://github.com/inclusionAI/Avernet/issues/2611)。接入命令见 [README](README.md)。本次只实现独立玩家、验证工具和测试。**真实混合牌桌完成 0/3 局**。已有的三组离线样本可以检验节点合约，不能证明三局胜负、真实模型效果或主持人全程无需人工干预。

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

每个群只保留当前局的座位、本人词和阶段位置。相同群切局时，旧任务失去发布权限，旧会话不能在该连接上重新激活。常规发言、预备、投票、PK 发言、PK 预备、PK 投票和回合末任务按轮次推进。落后阶段会被拒绝。不同群可并行。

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
- **Windows 导入**。原版 recovery 模块导入 POSIX 的 `fcntl`。离线测试在 Windows 导入期间临时提供空模块，随即恢复。没有实现或调用文件锁，没有运行原版持久化或恢复流程。渲染、泄词检查和票面解析仍执行仓库原函数。

## 实测证据

本次在 Windows、CPython 3.12.14、DSPy 3.5.1 下执行。测试期间外部模型调用为 0 次。运行方式见 [README](README.md#离线验证)。

| 证据 | 结果 | 能说明什么 |
| --- | --- | --- |
| `python -m pytest -q` | 122 项通过 | 包含真实 HTTP / WebSocket 回环、原版裁判、会话与并发测试，三局驱动使用模拟 BCS |
| `python -m scripts.abort_evidence` | 迟到成功、迟到错误各 1 次，额外事件共 0 条 | 强制模型在收到取消后仍继续，检查 ACK → aborted → 取消应答，重复取消返回空列表 |
| `python -m scripts.replay` | 3 组独立发言与投票节点，4 次纠错 | 原裁判渲染 YAML，真实 DSPy Predict 配合 DummyLM，再把最终正文交给原裁判检查 |
| 真实 BCS + OpenClaw + DSPy | 0/3 局，未运行 | 本机 WSL 未安装发行版，未发现 OpenClaw，默认 BCS 端口连接失败。无真局违规率、胜负或人工介入结论 |

下表每行对应一组独立节点。重试次数统计模型草稿，违规次数统计最终送交裁判的文本。

| 样本 | 发言数 | 超字数 | 泄词 | 有效选人 | 明确弃权 | 无效票 | 发言 / 投票重试 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 常规，注入超长和自投 | 1 | 0 | 0 | 1 | 0 | 0 | 1 / 1 |
| PK，注入连续两字泄词和弃权 | 1 | 0 | 0 | 1 | 0 | 0 | 1 / 1 |
| 无公开描述，允许弃权 | 1 | 0 | 0 | 0 | 1 | 0 | 0 / 0 |
| 离线合计 | 3 | 0 | 0 | 2 | 1 | 0 | 2 / 2 |
| 真实混合桌 | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 |

## 真实验收怎么补

按 [README 第 3 步](README.md) 建专用群并运行 `scripts/mixed_games.py`。只读预检先核对本地身份、群策略、原主持人、四名原版玩家、DSPy 名称及各自在线状态。自动模式由脚本扮演人类席位，主持人与五名 Bot 仍走真实引擎。单局结束后才读取对应的原裁判文件，校验会话 ID、玩家 UUID、终局、揭晓和计票标志，保留脱敏计数与文件摘要。

最终检查三份不同局的记录和汇总。要求每局有发言与投票，`valid_targets + abstentions = ballots`，并记录违规、非标准票、重开阶段和人工介入。PK 的投票者是所有存活玩家，统计不能只计算参与 PK 发言的人。原始状态含各方身份和词牌，勿随报告提交。线下手动汇总仅能证明状态文件的内容，不能独立证明参与进程的引擎类型。
