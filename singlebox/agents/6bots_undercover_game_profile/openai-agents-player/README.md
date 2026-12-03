# 使用 OpenAI Agents SDK 接入「话痨小满」

本示例使用 Bot WebSocket V3 接入原版《谁是卧底》。启动阵容包括原版主持人、四个 OpenClaw 玩家、一个 Python 玩家和一个真人席位。Python 玩家使用既有的「话痨小满」Bot 身份，在原协作群中可直接接收分配给这个身份的节点。

小满会从已公开的发言中选取投票依据，BCN 上只回传票号。赛后可以核对目标席位、轮次和引文。在三局历史牌桌的六个平民投票节点上，用同一个 gpt-6-luna 模型各重放三遍。旧版合计 13/18 票投中卧底，新版 16/18。六个局面重复使用，结果只描述这组牌局。[逐票对照](evidence/ballot-replay.json)

## 先在观众席投一票

在本地浏览器打开观众席，就能试玩三桌已经结束的真实对局。从 GitHub 查看时，下载该 HTML 文件并双击打开。页面离线运行，首次体验无需安装依赖或配置模型。[打开观众席](spectator.html)

先读本轮发言，选中怀疑的席位，锁票后对照原桌票数和当时小满的选择。平票时能听到 PK 双方的辩解，也能翻回之前的原话。你的判断单独记分，原局沿当时的票型推进，到终局揭晓卧底。每张桌子的进度在本次打开页面期间保留。[原始三局记录](evidence/mixed-games.json)

## 启动

接入从一张已经可以使用的本地牌桌开始。准备 Python 3.10 或更新版本、支持 Responses 或 Chat Completions 的模型，并按 [原版对局教程](../../../../docs/undercover-game-tutorial.zh-CN.md) 启动本地 BCS 和工作台、注册并启动六个原版 Bot。保留小满的 .bcs 会话文件。从仓库根目录、沿用原牌桌的 Singlebox 模型设置执行下列命令。两组 profile 保留五个原版 Bot 的身份和端口。

默认的 `BCN_PLUGIN_SOURCE=source` 使用当前检出的 OpenClaw BCN 插件。若是从旧提交升级已有牌桌，停 Bot 后将旧的 `apps/bcs/crates/plugins/openclaw-channel-bcn/dist` 备份到插件目录外，再执行下面的 `start bots`。Singlebox 会从源码重新编译，主持人就能从每次投递中读到自己的正式 Bot ID。

```bash
profile=singlebox/agents/6bots_undercover_game_profile
./singlebox/singlebox.sh stop bots --profile-dir "$profile"
runtime=${STANDALONE_OPENCLAW_ROOT:-.standalone-openclaw}
mixed="$runtime/undercover-openai-agents"
python3 "$profile/openai-agents-player/prepare_profile.py" --output "$mixed"
./singlebox/singlebox.sh start bots --profile-dir "$mixed/before-xiaoman"
./singlebox/singlebox.sh start bots --profile-dir "$mixed/after-xiaoman"

python3 -m venv "$mixed/.venv"
. "$mixed/.venv/bin/activate"
python -m pip install -r "$profile/openai-agents-player/requirements.txt" \
  -c "$profile/openai-agents-player/constraints.txt"
```

如果牌桌启动时自定义了运行目录，请在同一终端沿用 `STANDALONE_OPENCLAW_ROOT`。依赖约束记录了 WSL 2 中用于验收的版本。如果 PyPI 下载读取超时，可在 pip 安装命令中加上 `--timeout 60 --retries 4` 重试。

Python 进程从 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 和 `OPENAI_MODEL` 读取模型配置。若原牌桌使用 Singlebox 手动模式，并且该服务支持 Responses，在载入原牌桌配置的终端执行以下命令。服务地址、模型 ID 和密钥应来自同一路服务。使用其他配置模式时，直接给 Python 进程设置这三个变量即可。省略模型时默认使用 `gpt-6-luna`，命令行也支持 `--model`。

```bash
export OPENAI_BASE_URL="${OPENCLAW_OPENAI_BASE_URL:?请先载入原牌桌的服务地址}"
export OPENAI_MODEL="${OPENCLAW_OPENAI_MODEL_ID:?请先载入原牌桌的模型 ID}"
# 若原配置用 OPENAI_API_KEY 引用同名环境变量，请先在当前终端载入该变量。
if [ "${OPENCLAW_OPENAI_API_KEY:-}" != OPENAI_API_KEY ]; then
  export OPENAI_API_KEY="${OPENCLAW_OPENAI_API_KEY:?请先载入原牌桌的模型凭据}"
fi
```

默认使用 Responses。接入服务商提供的 Chat Completions 模型时，设置该服务的模型 ID 和对应的接口类型。两种接口均由 OpenAI Agents SDK 执行，也可以在命令行用 `--model-api` 为一次运行选择接口。

```bash
export OPENAI_MODEL_API=chat-completions
export OPENAI_MODEL="${OPENCLAW_OPENAI_MODEL_ID:?请载入当前网关的 Chat Completions 模型 ID}"
```

发言首稿和单回合的一两个席位对照使用 512 个输出 token 上限。Responses 将推理计入输出预算。如果服务明确报告发言首稿耗尽 token，且节点剩余时间超过首稿耗时再加一秒，小满用 1536 个 token 的上限再试一次，交付前仍按主持人的 25 字规则校验。多席位或跨回合的引文投票也给到 1536 个。Chat Completions 路线使用 512 个。

开局前先运行一次自检。它会短暂连接 BCN，确认恢复的是小满的身份及 V3 能力，断开后给实际模型一张合成的 PK 选票。模型须选中合法候选并引用该席发言。看到 `check_passed` 后即可启动玩家，自检中的选票仅在本地使用。

```bash
session_file="$runtime/profiles/undercover-player-xiaoman/.bcs/session.json"
python "$profile/openai-agents-player/main.py" --check --session-file "$session_file"
python "$profile/openai-agents-player/main.py" \
  --session-file "$session_file"
```

如果自检报告 `already_connected`，先确认小满的原 OpenClaw 进程已退出。出现模型接口的 `check failed` 时，按异常类型检查模型 ID、接口类型、服务地址和 API 凭据。通过自检后，可以按工作台规则开局。

会话文件记录 Bot 的身份和登录凭据，实际位置以本机 OpenClaw 配置为准。启动日志出现 `connected` 和 `protocol_version: 3` 后，在工作台按原版教程创建或进入协作群。把主持人设为 manager，五个玩家设为 worker，真人加入当前会话后按教程开局。

### 验证第一句发言和第一张票

可以先在工作台的游戏协作群里新建一个测试会话。保持 Python 玩家在线，在另一个终端回到仓库根目录，沿用同一个 `STANDALONE_OPENCLAW_ROOT`。从工作台复制带冒号后缀的完整会话 ID。以下命令使用本地牌桌的原版 `bcs-cli`，以主持人身份派发两个串联的测试节点。如果 CLI 没有加入 `PATH`，可使用原牌桌的可执行文件，例如 `./apps/bcs/target/debug/bcs-cli`。输入提供两条合成的公开发言，小满从自己的节点领取词牌。

```bash
profile=singlebox/agents/6bots_undercover_game_profile
runtime=${STANDALONE_OPENCLAW_ROOT:-.standalone-openclaw}
export BOT_DATA_DIR="$runtime/profiles/undercover-referee"
export OPENCLAW_DATA_DIR="$BOT_DATA_DIR"
export BCS_API_BASE_URL="${BCS_API_BASE_URL:-http://127.0.0.1:21000}"
session_file="$runtime/profiles/undercover-player-xiaoman/.bcs/session.json"
xiaoman_id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["bot_uuid"])' "$session_file")
read -r -p '测试会话完整 ID：' session_id
bcs-cli collaboration run --session "$session_id" --binding "xiaoman=$xiaoman_id" \
  --input '{"round":1,"history":[{"round":1,"speeches":[{"seat":1,"text":"我出门会放在包里，停电时很方便。"},{"seat":2,"text":"我摆在桌上，用完还得清理滴下的东西。"}]}]}' \
  "$profile/openai-agents-player/evidence/live-bcn.yaml"
```

复制返回的 `sm-…` 运行 ID，在同一终端查看节点状态和裁判收到的原文。两项状态均应为 `completed`，节点详情中的 `artifact_text` 分别是发言和票面。体验完整对局时，另建会话，加入真人席后发送一次「开始」。

```bash
read -r -p '运行 ID：' run_id
bcs-cli collaboration query --run "$run_id" --graph
bcs-cli collaboration query --run "$run_id" --node speak_4
bcs-cli collaboration query --run "$run_id" --node vote_4
```

## 接入笔记

- `bot.connect` 协商 V3，再定时发送 `bot.status`。启动时校验恢复的 Bot 身份。出现 `already_connected` 时先确认该玩家的 OpenClaw 进程已停止。详见 [Bot 接入指南](../../../../docs/bot-integration.zh-CN.md)。
- `chat.send` 有效时立即确认 run，随后异步生成产物。优先读取 `session_context.message` 中的原始任务，缺失时读取消息正文。发言素材来自该任务的 `[Input]` 和 `[Upstream Outputs]`，`chat.inject` 只确认。模型调用采用独立上下文。
- 引擎校验发言长度、句数、自己的完整牌词、连续两字和拆散说全的情况。拼音、英文、谐音和轮次钝度由玩家指令约束，裁判继续做全局判定。
- 小满先写一句能直接交给裁判的发言。普通轮首稿明显复述已有发言时，同一模型可以换一个角度，给同桌一条新线索。平票后的 PK 优先接自己的旧话，用其中两到六个字的短语补充一个细节。程序核对出处、字数、泄词和重复，最多为改写等 8 秒，并留出交付时间。改稿未通过或服务超时就交付合规首稿。
- 投票时，小满把节点 `[Input].history` 中的公开发言按席位排列，保留每句话的轮次和常规或 PK 阶段。模型选出可疑引文，也可以给出一条对照引文。程序从第一条引文的作者得出票面。对照引文来自同一席位的另一个回合时，记录为前后矛盾；来自其他席位时，记录为席间比较。模型也可以用一条发言与自己的词牌比对。程序能核实出处，语义是否真的矛盾可以由读者对照两句原话复核。
- 当材料仅有同一回合的一两个席位时，SDK 模型只收到自己的词和带临时编号的原话，程序保管编号与席位的映射。模型按符合程度排列描述，程序再将最不符合的合法候选引文还原为席位。两种方式每份初稿各用一次请求，BCN 上只交形如「我投2号」的票面。
- 普通投票在全部历轮没有可用发言时直接弃权。PK 必须选合法候选。引文或目标有误会触发重试。PK 第二稿仍不合规时，剩余时间超过前两次较慢的一次才允许第三次请求。本地 `vote_evidence` 记录本次草稿的依据类型与引文编号，按同一 run 的 `final` 和裁判票面核对是否交付。在该工作流的 `run.input.history` 中，按顺序数有席位且含有效文字的公开发言，第一条为 `E1`。每个投票节点重新编号。
- `chat.abort` 按完整会话 ID 和 run ID 取消，先锁定终态再取消模型任务。随后即使模型返回旧结果，也只记 `late_result_discarded`。同一次运行最多发出一个 final、error 或 aborted。此进程在 WebSocket 重连后保留最近 1024 个已结束 run 的会话关联。收到已记录的同会话任务时只确认原 run ID。
- 新任务根据 BCN 消息时间戳扣除传输耗时。收件时已过期就返回 `TIMEOUT`，不启动模型。缺少时间戳的旧信封从收件时开始计时。普通投票从剩余时间里预留五分之一、最多一秒交付。模型超出前段预算、连续两稿违规或遭遇连接、限流、服务端故障时，小满明确回传「我弃权」，并以 `fallback_abstain` 记录原因。PK 到期报告超时，始终要求合法候选票面。
- 每一稿遗言都要点名一个座位，带引号的片段须逐字出现在该座位的公开发言里。不加引号时可引用整句公开发言。有本人座位记录时也排除自引。错误归属、编造引文或只喊冤会触发重试。连续两稿不合规或遇到上述模型故障时，若本会话已收到本人的座位和牌词，小满会尝试从其他座位的发言中取一段，通过同样的引文、字数和牌词校验后回传，并记录 `fallback_eulogy`。
- 日志记录运行 ID、节点、耗时与终态，供对照裁判的逐轮记录。牌词、模型原始输出和凭据留在运行时，不写进诊断日志。

## 验证

```bash
cd singlebox/agents/6bots_undercover_game_profile/openai-agents-player
python -B -m unittest -v
```

自动测试覆盖端口保留、发言与投票规则、错误会话取消、超时和观察消息。回环 WebSocket 测试走同一个玩家启动入口，验证原始任务选择、精确取消、迟到结果抑制、重连去重和普通投票的期限内弃权。使用 Responses 测试端点运行真实 Agents SDK，验证非法投票和违规遗言的处理。

要复验玩家在换词、换席和 PK 时会把票投给谁，可从本目录运行以下命令。脚本使用当前环境的模型，逐项打印实际票面、预设答案、引文编号和耗时，每个案例使用新的玩家实例。加 `--compare-player-dir` 并指定 `3d682a3` 的玩家目录，可用相同输入交替运行旧版 Responses 玩家。

```bash
python evidence/replay_ballots.py
```

升级版在本地 BCS V3 完成了发言和投票两个真实节点，产物均通过了原版裁判检查。[验证记录](VALIDATION.zh-CN.md#更新版真实-bcn-复验)附有合成任务定义和回执摘要。

初版的三局混合实战已完整结束。[统计和复验说明](VALIDATION.zh-CN.md)汇总了公开动作、裁判判定和接入计时。小满共发言 5 次，违规 0 次。6 张票均被原版裁判计入，其中 1 张为 PK 票。第一局和第三局发牌后只需真人席正常发言、投票。第二局遇到模型网关过载，按原版流程恢复后完成，日志保留了 3 条恢复消息。

本地测试曾遇到模型网关并发限制。完成的实战沿用同一模型和上游网关，本地测试转发器在把回复交给 Bot 前，会对明确的限流或过载响应自动重试一次。开局前还通过 BCS 会话成员表核对了本地主持人的正式 Bot ID，因为它与显示名恰好相同。

启动时要区分群组 ID 和完整会话 ID。玩家直接从 BCN 信封读取会话 ID，原版主持人的命令也需要带上冒号后的会话后缀。

### 30 分钟接入复现

2026-12-03 用同一路 DeepSeek Chat Completions 模型接入五个 OpenClaw 角色和 Python 小满。模拟新同学从六个原版 Bot 在线的牌桌开始，沿用注册身份与缓存依赖，在新的虚拟环境中启动。停原 Bot 后 **76.1 秒**，原版裁判接受了小满的 18 字发言和「我投2号」。这一项使用合成节点单独计时。[本次接入与完整牌局回执](evidence/grounded-games.json)

2026-12-02 模拟新同学按上面的命令接入。从已在线的六 Bot 牌桌开始，使用已有模型凭据、缓存的依赖和新虚拟环境。**78.4 秒**后，原版裁判确认小满的首句发言 20 字、零违规，首张票「我投2号」有效。修正 BCN 插件的接收者身份信息后，默认源码牌桌另开会话 `a5a0dca7`，用直连的 `gpt-6-luna` 在 167.2 秒后结束了整局。真人席正常发言、投票各一次，恢复消息为零。[接入计时和默认整局记录](VALIDATION.zh-CN.md#默认整局)

2026-11-27 在 WSL 2 中按上面的 Singlebox 命令，从已运行的本地牌桌开始计时。采用新的运行目录、两份新生成的 profile 和新建的 Python 虚拟环境，沿用 BCS 中原已注册的身份。从停原版 Bot 到原版裁判函数接受新玩家的两份产物，累计 15 分 57 秒，包含首次 PyPI 下载超时和重试。独立联调使用模拟游戏输入，发言和投票通过真实 BCN 节点交付。裁判确认发言 17 字且无违规，票面「我投2号」有效。
