# 使用 OpenAI Agents SDK 接入「话痨小满」

本示例使用 Bot WebSocket V3 接入原版《谁是卧底》。启动阵容包括原版主持人、四个 OpenClaw 玩家、一个 Python 玩家和一个真人席位。Python 玩家使用既有的「话痨小满」Bot 身份，在原协作群中可直接接收分配给这个身份的节点。

小满会从已公开的发言中选取投票依据，BCN 上只回传票号。赛后可以核对目标席位、轮次和引文。在三局历史牌桌的六个平民投票节点上，用同一个 gpt-6-luna 模型各重放三遍。旧版合计 13/18 票投中卧底，新版 16/18。六个局面重复使用，结果只描述这组牌局。[逐票对照](evidence/ballot-replay.json)

## 把小满接到自己的牌桌

先按原版教程启动 BCS 并注册六个 Bot。在仓库根目录用一个终端运行下面的命令。它会沿用原小满的模型，在原席在线时检查发言和 PK 投票，再换成同一 Bot 身份的 SDK 玩家。[原版对局教程](../../../../docs/undercover-game-tutorial.zh-CN.md)

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
bash "$example/join_table.sh" --play
```

看到 `Xiaoman is online for games` 后，在工作台按原版教程开局。保持终端打开，小满可以连续打多局。按 Ctrl-C 会恢复原版小满。自定义运行目录加 `--runtime 路径`。

想实际玩到揭晓和结算，可以选用免费的本机 Qwen3 8B 主持配置。模型从当前阶段允许的动作中选择下一步，OpenClaw 执行，原版裁判计票并判胜。12 月 11 日按此配置实玩一桌，模拟真人完成 8 次回合输入，4 分 48 秒后收到原裁判的结果附件，小满投出一张有效票。此前两次独立安装各连续打完三局。[本次实桌回执](evidence/stock-dec11.json) · [模型选动作的开桌命令](#用本地模型选择主持动作) · [六局逐票记录](evidence/model-referee.json)

`--table-model` 从小满的 OpenClaw 配置读取模型 ID、服务地址和接口类型，支持原生 Ollama、OpenAI Responses 和 Chat Completions。对于回环地址上的 Chat Completions 服务，入口会在桌上关闭思考时向本机 Ollama 查询模型能力，查询只携带模型名。支持思考的本机模型会沿用桌上的关闭设置，显式设置的 SDK 发言、投票档位优先。入口在子进程中按 Singlebox 的方式载入本机 `singlebox/.env.local`，适用于原版教程的 manual 配置。如果该文件以 `OPENAI_API_KEY` 指代外部凭据，请先在当前终端导出它。已经单独配置 SDK 模型时，可直接运行 `python3 "$example/practice_join.py" --play`。要测量首次换席耗时并取得练习回执，使用下方的专用会话。[30 分钟接入计时](#30-分钟接入计时)

历史发布版 `0ee1e97f` 在七张原版桌中打完三局，共 69 个完成节点，小满 5 张票均有效、4 次发言零违规。12 月 7 日另一组打完 1/3 桌。随后按发布版预登记连续三桌，检验能否在一次开始、零救场的条件下结算。固定 `e1480f7d` 的 Qwen3.5 9B 温度 0 组为 0/3（含一桌观测中断），调整采样并启用重复检测后为 0/3。固定 `122dc62e`，原主持改用本机 gpt-oss 20B 后为 0/3。[历史七桌](evidence/grounded-games.json) · [预登记逐桌回执](evidence/stock-followup.json) · [各桌停止位置](VALIDATION.zh-CN.md#同一发布版的原版主持复验)

```bash
python3 singlebox/agents/6bots_undercover_game_profile/openai-agents-player/evidence/verify_free_table.py --stock-referee
```

## 先在观众席投一票

在本地浏览器打开观众席，就能试玩三桌已经结束的真实对局。在 GitHub 文件页点右上角的 **Download raw file**，保存为 `spectator.html` 后双击打开。页面离线运行，首次体验无需安装依赖或配置模型。[打开观众席](spectator.html)

先读本轮发言，选中怀疑的席位，锁票后对照原桌票数和当时小满的选择。平票时可以读到 PK 玩家的辩解，也能翻回之前的原话。你的判断单独记分，原局沿当时的票型推进，到终局揭晓卧底。每张桌子的进度在本次打开页面期间保留。[原始三局记录](evidence/mixed-games.json)

## 30 分钟接入计时

从自己的六席原版牌桌开始，复制协作群 ID（完整会话 ID 中冒号之前的部分）。下面的命令新建练习会话，以 BCS 的 `inject` 模式把初始群上下文静默交给主持人。小满仍会收到真正的发言和投票节点。BCS 从创建练习会话开始计时。[沿用牌桌模型](#从原牌桌载入模型) · [使用本机 Ollama](#使用本机-ollama)

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
read -r -p '牌桌协作群 ID：' group_id
bash "$example/join_table.sh" --group "$group_id"
```

如果开桌时为 npm 指定了缓存或镜像，把开桌命令中实际使用的 `npm_config_cache`、`npm_config_offline` 或 `USE_CN_MIRROR` 保存在本机的 `singlebox/.env.local`。换席终端会读取同一份配置，恢复原版小满时也能找到已安装的包。

PyPI 连接不稳定时，可以用运行牌桌的同一 Python 版本和平台提前下载依赖。下面的命令收齐已锁定版本的 wheel。下载成功后，在本机 `singlebox/.env.local` 设置 `PIP_FIND_LINKS="$HOME/.cache/avernet-xiaoman-wheels"` 与 `PIP_NO_INDEX=1`，再运行换席命令。

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
python3 -m pip download --only-binary=:all: --dest "$HOME/.cache/avernet-xiaoman-wheels" \
  -r "$example/requirements.txt" -c "$example/constraints.txt"
```

终端会打印练习会话的完整 ID。已有静默创建的练习会话时，用 `--session "$session_id"` 接入。工作台默认创建会话会唤醒主持人，即使练习和正式游戏使用不同会话，同一个原版主持进程也共用一份工作区。需要验收原版整局时，可以在开局前和结束后各运行一次规则核验，核对活动工作区中的裁判程序、说明和规则引用。输出逐文件给出仓库和活动副本的 SHA-256，缺失或有差异时退出码为 1。

```bash
python3 "$example/evidence/check_result.py" --rules
```

若希望恢复仓库里的原版规则，先结束这张桌上的活动对局。回到启动原桌时用的模型配置，在仓库根目录执行下面的命令。Singlebox 会重新从原版 profile 安装主持人技能；核验通过后即可另开一局。

```bash
runtime=${STANDALONE_OPENCLAW_ROOT:-.standalone-openclaw}
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
mixed="$runtime/undercover-openai-agents"
python3 "$example/prepare_profile.py" --output "$mixed" --separate-referee
./singlebox/singlebox.sh restart bots --profile-dir "$mixed/referee-only"
python3 "$example/evidence/check_result.py" --rules --runtime "$runtime"
```

命令准备虚拟环境和依赖，先在原小满在线时完成真实模型自检，随后只交接小满这一席。SDK 以同一 Bot 身份连入后，由 BCS 派发练习发言和投票。终端正常结束或按 Ctrl-C 时会恢复原版小满。成功后输出运行 ID、票面、发言字数及 BCS 耗时。如果 BCS 已确认两个节点、恢复原席这一步报错，终端会在错误输出中保留已验证的 JSON 回执，并以失败状态退出。把回执里的运行 ID 传给下方核验命令的 `--run`，即可复查同一结果。自定义运行目录可用 `--runtime`，自定义 `bcs-cli` 路径可用 `--cli`。下载模型和首次搭建六席所花的时间请单独记录。[核验回执](#验证第一句发言和第一张票)

一名首次阅读本说明的独立模拟操作者自己建桌，从六席和协作群就绪到首张可见回执为 **9 分 3.800 秒**，包含搭桌和排障的总耗时为 **41 分 15.496 秒**。首次需要手动恢复原席。按上述方法保存缓存配置后，从新终端启动、新建虚拟环境到自动恢复及复查为 **32.576 秒**。[首次与复验记录](VALIDATION.zh-CN.md#第二位操作者自己搭建六席)

独立试用时，记录从开始读教程到拿到首张回执的总耗时、其中首次搭桌和下载依赖各用多久、在哪一步需要帮助。保留本地完整会话 ID 供复查，对外分享时只需写明模型、上述耗时、回执里的运行 ID、发言字数、票面和是否恢复六席。

正式游戏使用开头的 `--play`。需要手动停止、启动或单独排查某一步时，可用下方的分步命令。[分步启动](#启动)

12 月 11 日，一名此前未参与项目的 Codex 子代理模拟新同学，首次阅读公开说明后，在另一张六席桌运行了上面的默认命令。小满发言 20 字，原裁判判定合规，票面为「我投2号」。BCS 计时 **41.133 秒**。从执行命令到恢复原席、取得回执用时 **47.326 秒**，到另开终端复查相同回执并确认六席在线用时 **80.995 秒**。桌主另行核对，其他五席的进程号相同。桌上的免费本机模型和依赖缓存已就绪，示例虚拟环境从零创建。[首次操作记录](evidence/cold-onboarding.json) · [两个终端的原始回执行](evidence/cold-onboarding-receipts.jsonl)

此前另一位 Codex 评审在手动配置的牌桌上首次自检失败两次。修正模型识别后，同一评审在新桌取得回执，BCS 用时 33.977 秒。[此前两次的操作记录](evidence/stock-dec11.json)

开发侧用发布的单终端命令，在另一张已就绪的六席牌桌新建虚拟环境。BCS 在 **160.507 秒**后收到了 20 字合规发言和“我投2号”。从运行命令到恢复原小满共 169.146 秒，另五席保持原进程。同一运行 ID 复查得到相同回执。另一次换席时向命令发送中断信号，六席也恢复在线。[练习与中断回执](evidence/stock-acceptance.json)

## 启动

从一张已运行的本地牌桌开始。需要 Python 3.10 或更新版本、能访问的模型服务，以及小满原有的 BCN 身份。首次搭桌按原版教程启动 BCS、工作台并注册六个 Bot。下面在仓库根目录操作，用同一身份替换小满。主持人和其他四席可以一直在线。[原版对局教程](../../../../docs/undercover-game-tutorial.zh-CN.md)

先准备依赖。若牌桌已有自定义运行目录，请在同一终端沿用 `STANDALONE_OPENCLAW_ROOT`。单席 profile 沿用原始小满的端口、工作区和身份。

```bash
profile=singlebox/agents/6bots_undercover_game_profile
example="$profile/openai-agents-player"
runtime=${STANDALONE_OPENCLAW_ROOT:-.standalone-openclaw}
mixed="$runtime/undercover-openai-agents"
session_file="$runtime/profiles/undercover-player-xiaoman/.bcs/session.json"
python3 "$example/prepare_profile.py" --output "$mixed" --xiaoman-only
python3 -m venv "$mixed/.venv"
py="$mixed/.venv/bin/python"
"$py" -m pip install -r "$example/requirements.txt" -c "$example/constraints.txt"
```

### 沿用牌桌模型

如果当前终端已经为小满设置好 `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`OPENAI_MODEL` 和对应的接口类型，直接做模型自检。SDK 默认使用 Responses，Chat Completions 服务需要 `OPENAI_MODEL_API=chat-completions`。只有原版 Singlebox 配置或本机 Ollama 地址的同学，可按相应命令载入，再回到这里交接。[从原牌桌载入模型](#从原牌桌载入模型) · [使用本机 Ollama](#使用本机-ollama)

### 自检并接管小满

先在原小满仍在线时，使用刚配置的真实模型试发言和 PK 投票。两项各有 120 秒上限，远程服务按其规则计费。看到 `model_check_passed` 后才交接席位。Python 玩家连接 BCN 后会核对原 Bot ID 和 V3 能力，看到 `connected` 和 `protocol_version: 3` 即可开局。

```bash
set -o pipefail
"$py" "$example/main.py" --check-model --session-file "$session_file" &&
  ./singlebox/singlebox.sh stop bots --profile-dir "$mixed/xiaoman-only" &&
  "$py" "$example/main.py" --session-file "$session_file" 2>&1 | tee -a "$mixed/xiaoman.log"
```

### 验证第一句发言和第一张票

接入计时使用开始准备依赖前创建的专用练习会话。单独练习也可以新建会话。复制带后缀的完整会话 ID。保持 Python 小满在线，在第二个终端进入同一仓库。如果第一个终端用了自定义的 `STANDALONE_OPENCLAW_ROOT` 或 `BCS_API_BASE_URL`，先在第二个终端设为相同的值。核验命令通过原版 `bcs-cli` 派发两个串联的练习节点，用本机 Python 玩家日志对照 BCS 完成回执，再用原裁判检查发言和票面。

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
runtime=${STANDALONE_OPENCLAW_ROOT:-.standalone-openclaw}
export BCS_API_BASE_URL="${BCS_API_BASE_URL:-http://127.0.0.1:21000}"
read -r -p '测试会话完整 ID：' session_id
python3 "$example/evidence/check_join.py" --session "$session_id" --runtime "$runtime" --time-from-session
```

默认从该运行目录的 `undercover-openai-agents/xiaoman.log` 读取小满日志，另存日志时加 `--worker-log 路径`。若可执行文件未加入 `PATH`，附上 `--cli ./apps/bcs/target/debug/bcs-cli`。结果 JSON 列出运行 ID、两次 SDK 交付、发言字数及违规数和实际票面。`--time-from-session` 额外列出同一 BCS 的会话创建、工作流提交和完成时间，以及是否在 30 分钟内完成。重查时耗时取自原始记录。若中断，保留启动时打印的 `sm-…`，用相同命令附加 `--run sm-…` 即可重查原回执。提交回执超时时，先在这个测试会话里查看已生成的运行 ID，再用 `--run` 重查。首次接入可保留这行 JSON，并注明操作者、开始时已准备的环境、是否使用缓存及途中接受的帮助。体验完整牌局时另建会话，真人加入后发送「开始」。

### 核验自己牌桌的终局

完整牌局结束后，在第二个终端输入这桌的会话 ID。下面的命令读取原裁判存档，向 BCS 核对本桌主持身份和会话状态，下载主持人发布的终局文件，并用原版裁判从存档重新生成公开结果逐项比较。

```bash
read -r -p '完整牌局的会话 ID：' game_session
python3 "$example/evidence/check_result.py" --session "$game_session" --runtime "$runtime"
```

退出码 0 表示原裁判已揭晓、BCS 已结算，且同一主持人发布的结果文件与本局相符。输出列出会话后缀、阶段、轮数、胜方和结果文件的 SHA-256，可以留作复验回执。赛后想看谁是卧底、每轮谁投给谁，可在同一命令后加 `--show-summary`。核验通过后会显示原裁判公开的身份和逐轮票型。打到一半也可以查，退出码 1 会显示当前阶段。退出码 2 表示命令读不到所需数据。使用自定义安装路径时可附加 `--cli ./apps/bcs/target/debug/bcs-cli`。要核对每席的原话与票面，另用下方的[原文核验](#核对主持人实际收到和记下的原文)。

如果桌上迟迟没有下一轮，可以在工作台复制那一轮的协作运行 ID，在上述命令末尾加 `--workflow <运行ID>`。回执会同时列出整桌阶段、这次运行已完成的节点数，以及仍在等待或已失败的节点。若 BCS 明确报告超时，也会列出毫秒数。例如一桌停在 PK 前，六席都交了发言，`collect` 在 600,000 毫秒后超时，而同桌随后提交的投票运行已完成 8/8。查询只读取状态，输出保留席位节点编号，词牌、发言和票面均留在牌桌内。[实桌回执](evidence/stock-acceptance.json)

### 恢复原版小满

关闭练习前，在运行 Python 小满的第一个终端按 Ctrl+C，等进程退出，再启动原 OpenClaw 小满并查看六席状态。

```bash
./singlebox/singlebox.sh start bots --profile-dir "$mixed/xiaoman-only"
./singlebox/singlebox.sh status bots --profile-dir "$profile"
```

原小满已经离线时，可用 `main.py --check --session-file "$session_file"` 一次检查 BCN 登录、发言和 PK 投票。若提示 `already_connected`，检查原进程是否已退出。若提示 `model_not_found`，核对模型 ID、服务地址和账号。使用旧版 BCN 插件的桌子若无法给主持人提供正式 Bot ID，请先按原版流程升级插件并重启原桌，再交接小满。默认 `BCN_PLUGIN_SOURCE=source` 使用本次检出的插件源码，旧 `apps/bcs/crates/plugins/openclaw-channel-bcn/dist` 可在停桌后备份到插件目录外。

如果实桌停住，在小满日志中找到当前节点的 `run_id` 和 `final`，再到工作台查看同轮其余玩家以及汇总发言的 `collect`、计票的 `tally`。小满已经交票时，主持人仍可能在等另一席或处理模型网关错误。例如，开票稿已宣布平票而副屏一直没有出现 PK 发言节点，连续五分钟没有进展时，可在群内按原版教程发一次「卡住了」，由主持人查询本局阶段并恢复。记录比赛结果时，把这类恢复消息和真人席正常发言、投票分别计数。[原版对局教程](../../../../docs/undercover-game-tutorial.zh-CN.md)

会话文件记录 Bot 的身份和登录凭据，实际位置以本机 OpenClaw 配置为准。启动日志出现 `connected` 和 `protocol_version: 3` 后，在工作台按原版教程创建或进入协作群。把主持人设为 manager，五个玩家设为 worker，真人加入当前会话后按教程开局。

### 从原牌桌载入模型

Python 进程从 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 和 `OPENAI_MODEL` 读取模型配置。若原牌桌使用 Singlebox 手动模式，且模型支持 Responses，请在仓库根目录运行下面的命令。按原版教程把配置保存在本机 `singlebox/.env.local` 的同学，可以先开启 `set -a`，执行 `. ./singlebox/.env.local` 后再执行 `set +a`，让 Python 子进程读到这些变量。服务地址、模型 ID 和密钥应来自同一路服务。使用其他配置模式时，直接给 Python 进程设置这三个变量即可。省略模型时默认使用 `gpt-6-luna`，命令行也支持 `--model`。

```bash
export OPENAI_BASE_URL="${OPENCLAW_OPENAI_BASE_URL:?请先载入原牌桌的服务地址}"
export OPENAI_MODEL="${OPENCLAW_OPENAI_MODEL_ID:?请先载入原牌桌的模型 ID}"
if [ "${OPENCLAW_OPENAI_API_KEY:-}" = OPENAI_API_KEY ]; then
  export OPENAI_API_KEY="${OPENAI_API_KEY:?原牌桌引用了 OPENAI_API_KEY，请先载入该变量}"
else
  export OPENAI_API_KEY="${OPENCLAW_OPENAI_API_KEY:?请先载入原牌桌的模型凭据}"
fi
```

默认使用 Responses。接入服务商提供的 Chat Completions 模型时，设置该服务的模型 ID 和对应的接口类型。两种接口均由 OpenAI Agents SDK 执行，也可以在命令行用 `--model-api` 为一次运行选择接口。

```bash
export OPENAI_MODEL_API=chat-completions
export OPENAI_MODEL="${OPENCLAW_OPENAI_MODEL_ID:?请载入当前网关的 Chat Completions 模型 ID}"
```

发言首稿和单回合的一两个席位对照使用 512 个输出 token 上限。Responses 将推理计入输出预算。如果服务明确报告发言首稿耗尽 token，且节点剩余时间超过首稿耗时再加一秒，小满用 1536 个 token 的上限再试一次，交付前仍按主持人的 25 字规则校验。多席位或跨回合的引文投票也给到 1536 个。Chat Completions 路线使用 512 个。当 Chat Completions 模型为 `Spark-X2.5-4B` 时，小满在写发言、改稿和写遗言时使用 `reasoning_effort=none`，把预算留给上桌的句子。投票首稿保留模型自身的思考。若该型号在 512 个输出 token 内耗尽预算，SDK 报告截断，小满在原有的改票机会中关闭思考，再按同一组公开引文选票。限时 PK 有可用引文时，首个请求最多使用剩余时间的一半。如果到时模型还没返回，小满取消这次等待，用剩下的时间向模型再要一张有引文依据的票。对限时 PK，若模型连续两稿都把两席的引文排序写成无法解析的格式，且还有一次请求的时间，小满让模型直接从这两席的公开原话中选一个引文编号，再核验对应席位。其他支持此参数的模型可设置 `OPENAI_SPEECH_REASONING=none`，要让所有发言也沿用模型设置可选 `provider`。命令行等价参数为 `--speech-reasoning`。投票可独立选择 `--vote-reasoning none`，默认沿用已有策略。模型用单个 Markdown 代码块包装私下的引文 JSON 时，会先去掉外层围栏，再核对引文与候选席位，最后只向 BCN 提交票面。

### 使用本机 Ollama

若使用本机运行的 Ollama / Gemma 4，小满可以在 Chat Completions 发言和投票时都关闭思考，让 512 个输出 token 用于同桌能看到的发言和可校验的投票依据。把服务地址设成运行小满的终端能访问的地址，模型名以本机 `ollama list` 为准。这里的占位值用于连接本机 Ollama。

```bash
export OPENAI_BASE_URL=http://127.0.0.1:11434/v1 OPENAI_API_KEY=ollama
export OPENAI_MODEL=gemma4:latest OPENAI_MODEL_API=chat-completions
export OPENAI_SPEECH_REASONING=none OPENAI_VOTE_REASONING=none
```

小满使用上面 Ollama 的 OpenAI 兼容地址。桌上的 OpenClaw 角色接入同一台 Ollama 时，应选择原生 `ollama` 提供方，`baseUrl` 填服务根地址，例如 `http://127.0.0.1:11434`。这样 OpenClaw 用 `/api/chat` 传输流式工具调用。两种引擎可以共用本机已下载的模型。要用同一组参数复跑三桌原版主持直连测试，见验证记录。[三桌直连配置](VALIDATION.zh-CN.md#复跑原版主持的直连牌桌) · [OpenClaw 的 Ollama 接入说明](https://docs.openclaw.ai/providers/ollama)

### 多席共用模型额度

开投时多个独立的 Bot 会同时请求同一个模型服务。遇到并发限额时，可在同一台主机运行示例自带的转发器。它使用 Python 标准库，只监听本机回环地址。先在终端一载入原牌桌的真实服务地址，再保持以下命令运行。

```bash
profile=singlebox/agents/6bots_undercover_game_profile
python3 "$profile/openai-agents-player/table_gateway.py" \
  --upstream "${OPENCLAW_OPENAI_BASE_URL:?请先载入原牌桌的服务地址}"
```

在终端二设置下列变量，再按上面的「启动」步骤启动五个 OpenClaw 角色和 Python 小满。各角色沿用自己的凭据和模型 ID。如果 `singlebox/.env.local` 里直接给 `OPENCLAW_OPENAI_BASE_URL` 赋值，请把该行写成 `OPENCLAW_OPENAI_BASE_URL="${TABLE_MODEL_BASE_URL:-原服务地址}"`，其中“原服务地址”保留文件里的原值。这样 Singlebox 重新读取该文件时会采用本次的转发地址。

```bash
export TABLE_MODEL_BASE_URL=http://127.0.0.1:18761/v1
export OPENCLAW_OPENAI_BASE_URL="$TABLE_MODEL_BASE_URL"
```

默认整桌共享两个在途请求，可用 `--max-in-flight` 对齐服务商额度。有席位排队时记录 `model_queued`，入场时的 `model_slot.wait_ms` 给出等待时长。慢模型占用名额期间，已连接的客户端可继续排队，取消的请求会在转发前退出。每个客户端请求遇到 429、502、503 或 504，转发器最多补试一次，并遵守最多 15 秒的服务端等待提示。等待更久时直接返回原响应。已接受的流立即转发，鉴权失败、模型不可用和带服务端工具的请求均保留原结果。普通转发日志记录请求序号、路由、状态和时长。结束本次试玩后停止转发进程，恢复原服务地址并重启 Bot 即可直连。

### 用本地模型选择主持动作

如果希望在本机用免费模型主持，可以让 Qwen3 8B 每次读一条当前回执，自己选择查状态、发牌、开讨论、开投、揭晓或等待。OpenClaw 执行它选中的工具，原裁判负责座位、票数和胜负。主持专用端点只把来源、阶段、上一步工具等信息交给模型。真人手牌、命令参数和公开播报在本机根据匹配的原始回执填入。各个玩家自己生成发言和选票。模型选择等待时本次回复结束，选择越权动作时由模型再选一次，两次都失败时网关返回 422。

终端一从能访问 Ollama 的仓库根目录运行。下例使用同一环境的 11434 端口。实测牌桌在 WSL、模型在 Windows，网关通过本机回环转发访问 Ollama。以下配置固定了复验使用的模型参数。若本机已有 `qwen3:8b`，创建别名时可以复用本地权重。裁判、四名原版玩家和 SDK 玩家共用这个模型。

```bash
model_file=$(mktemp)
cat > "$model_file" <<'MODEL'
FROM qwen3:8b
PARAMETER temperature 0.15
PARAMETER seed 371
PARAMETER num_ctx 32768
MODEL
ollama create avernet-2611-qwen3:referee1 -f "$model_file" && rm "$model_file"
profile=singlebox/agents/6bots_undercover_game_profile
python3 "$profile/openai-agents-player/table_gateway.py" \
  --upstream http://127.0.0.1:11434/v1 --local-no-auth
```

终端二在仓库根目录设置下列变量，再执行「免费小模型主持时自动衔接阶段」中的整桌启动命令。若 `singlebox/.env.local` 直接赋值，可以把模型一行改为 `OPENCLAW_OPENAI_MODEL_ID="${UNDERCOVER_TABLE_MODEL:-原模型ID}"`，服务地址一行按「多席共用模型额度」读取 `TABLE_MODEL_BASE_URL`，两处默认值沿用本机原值。四名原版玩家的工作区要求每个节点只交一条文本，这里给它们使用只接收文本回答的端点。Python 小满沿用普通兼容接口。主持的每次成功选择都记录为 `referee_model_decision`。[逐局验证](VALIDATION.zh-CN.md#本地模型选择主持动作)

```bash
export UNDERCOVER_TABLE_MODEL=avernet-2611-qwen3:referee1
export UNDERCOVER_REFEREE_URL=http://127.0.0.1:18761/referee-model/v1
export UNDERCOVER_PLAYER_URL=http://127.0.0.1:18761/text-player/v1
export OPENAI_API_KEY=ollama-local OPENCLAW_OPENAI_API_KEY=ollama-local
export OPENAI_SPEECH_REASONING=none OPENAI_VOTE_REASONING=none
```

### 核对主持人实际收到和记下的原文

主持进程的 OpenClaw 轨迹记录每次汇总或计票收到的直接父节点。原裁判的本局存档记录各席实际入账的原话。两份文件在主持机器上即可核对。下面从仓库根目录运行，把会话 ID 换成本局的值。

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
runtime=${STANDALONE_OPENCLAW_ROOT:-.standalone-openclaw}
sid='bcs_grp_你的群ID:会话后缀'
state="$runtime/profiles/undercover-referee/undercover-game/${sid//:/_}.json"
python3 "$example/audit_referee.py" "$state"
```

输出按轮次、常规或 PK、派发次数列出结果，只显示席位号和计数。`matched` 表示各席原文均与裁判存档相符，比较时沿用原裁判去除首尾空白的规则。结构化真人票也逐字比较。`mismatch` 列出有差异的席位。发言若被改写，会列出原句与入账句的字数及各自的违规判定。对齐了完整投票名单时，`vote_outcomes` 会按当轮存活席和 PK 名单用原裁判复算，分别列出计票结果改变的席位和原始无效票。票面多了空格也会记为原文差异，实际投向可另行核对。`unrecorded` 表示已看到该节点投递，读取存档时还没有入账。`missing_trace` 表示指定轨迹中尚未找到该次投递。`precheck_observed` 表示 OpenClaw 对该次投递报告过上下文预检错误。工作流运行中可稍后复查。迁移过轨迹的安装可用 `--sessions <目录>` 指定原主持人的 `*.trajectory.jsonl`。整局终局仍需同时核对原裁判胜负、群里的终局播报和 BCS 会话状态。

实桌上有一局三个 BCS 工作流均显示完成，但原裁判仍在等待 PK 发言。核验命令确认了六席常规发言和六张原始票，并指出两席 PK 发言尚未入账。运行该样本时退出码为 1。[脱敏实桌回执](evidence/native-input-audit.json)

### 用 Ollama 原生工具调用主持

这个实验配置让本地 Qwen3 8B 自己写主持命令、参数和播报。原版主持人通过 `/referee-native` 使用 OpenClaw 的原生工具。想从接入一直玩到结算，可使用上一节两次安装、各连续完成三局的模型选动作配置。[六局记录](VALIDATION.zh-CN.md#本地模型选择主持动作) · [原生工具实测](VALIDATION.zh-CN.md#原生主持人的发言和计票)

网关在以下交接点核对模型产物。

- **发牌。** 真人应邀回复「开始」时，若邀请紧接原裁判的本局名单回执，网关会核对发送者、主持人和会话，并要求模型调用该名单对应的建局命令。需要重写时，模型可以引用这份名单。原裁判会再次查询在线成员并检查本局是否已经建立。模型须在同一条回复中写出真人的座位、词牌，并调用首轮派发命令。重写时只看本次请求和真实发牌回执。
- **发言汇总与计票。** 首稿保留 OpenClaw 原有的系统指令、工具、当前节点和直接父产物。网关逐项核对会话、轮次、阶段、尝试次数和各席原文。需要重写时，同一模型分别给出工具名、12 个命令行参数及逐席原文。网关负责序列化、转义和核验，原版 OpenClaw 执行命令。
- **播报后的下一步。** 主持人收到自己在本局的群播报时，先查询原裁判状态。可以开投或开始下一轮时，模型据此调用对应命令，包括 PK。若裁判正在等遗言，模型先查询当前待派任务。首稿需要重写时，模型可以指定当前群投递或状态回执作为会话参数的来源。
- **遗言。** 原裁判确认有遗言待派时，模型先查询本局的原任务，再按原目标和正文派发。首稿改写长任务时，同一模型可选择工具、目标和本次回执的正文字段，网关据此转发原文。获得匹配的 BCS 派发回执后，本次激活只接受模型给出的静默确认。出局玩家回传后，用已派发的任务核对发送者，再查当前轮次，将收到的整句原话交给原裁判遮蔽。主持人在同一回复中先公布遮蔽稿，再开下一轮。必要时模型可以引用本次回传或遮蔽回执。
- **结算。** 当本次计票的轮次、阶段、尝试、逐席原票和获胜回执均匹配时，网关开始核验终局交接。原裁判成功揭晓后，主持人公布胜方、票数和全员身份，再关闭本局。重写时，模型选择本局的关闭命令和当前揭晓回执作为播报来源，网关用原裁判数据生成完整终局稿。

长任务、遮蔽稿和下一步命令需要引用回执时，重写提示会给出当前允许的来源、动作或参数。模型返回工具与来源后，网关从已核对的回执取值。每个受核查的动作最多请同一模型重写一次。首稿通过时原样交付。第二稿仍有差异时返回 HTTP 422。

先按上面的本地 Qwen 配置创建 `referee1` 并启动网关。在运行 Ollama 的机器上，从仓库根目录创建原生主持别名。

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
ollama create avernet-2611-qwen3:native-roster-start -f "$example/native-host/Qwen3.Modelfile"
```

在终端二保留上面的本地模型变量，执行 `export UNDERCOVER_NATIVE_REFEREE=1`，再运行下一节整段启动命令。命令会给原版主持人加载本地 18761 端口的 Ollama 配置，并写入本次运行的上下文预算。后续新开桌时可以用 `unset UNDERCOVER_NATIVE_REFEREE` 恢复上面的模型选动作配置。

原生配置按该模型的实际长度分配 40,960 个上下文 token，并为回复预留 4,096 个。Singlebox 导入模型配置时会复制提供方和模型参数，示例会在启动前把压缩预算写进主持配置和本地 Ollama 主持专用的 agent 目录，并在启动后核对。该目录中的嵌入式设置同时指定保留最近 4,096 个 token。两个 Qwen 别名复用本地权重，主持别名额外带有虚构会话的开局示例。四个原版玩家仍用 `/text-player/v1`，Python 小满用普通 `/v1`。网关日志的 `native_referee_context` 记录投递类型，`native_call_verified` 和 `native_call_rejected` 记录核对结果与尝试次数。通过记录的 `encoding` 区分原生响应（`native`）、参数重写（`model-argv`）、回执引用（`model-reference`）和静默确认重写（`model-text`）。验收逐席原文时可以使用上一节的核验命令。

### 免费小模型主持时自动衔接阶段

在免费 Spark-X2.5-4B 牌桌上，主持人有时会在发牌后结束回复，真人一直等不到首轮发言节点。可选的本地阶段衔接会读取原版工具的回执，确认当前会话、轮次和阶段，再让 OpenClaw 主持人派发下一步。发牌、开投、平票后的 PK、遗言和结算都按原版裁判的结果推进。玩家各自发言和投票，主持人把当轮原话和原票交给裁判，只播报裁判检查后的内容。

网关以 `referee_continuation` 记录本地触发的主持动作。两次独立安装各连续完成三局，模拟真人每局只发一次「开始」，六局均未发送恢复消息。从「开始」到裁判与 BCS 均确认结束，用时 38 至 331 秒。评审可以在本地用原裁判逐张重查这六局的 23 张票，复核时无需模型凭据。[逐局验收](VALIDATION.zh-CN.md#免费模型主持衔接实测) · [离线复核命令](VALIDATION.zh-CN.md#离线复核六局票面)

使用 Spark 阶段衔接时，终端一按「多席共用模型额度」启动转发器，上游使用原牌桌的讯飞服务地址。终端二在仓库根目录，按「启动」一节载入同一账号的凭据 `OPENAI_API_KEY` 和原牌桌的 Singlebox 凭据。如果使用 `singlebox/.env.local`，确认其中的模型是 `Spark-X2.5-4B`、接口为 `openai-completions`，并按上一节让服务地址接受 `TABLE_MODEL_BASE_URL`。使用本地 Qwen 时，沿用上一节两个终端的配置。从六个已在线的原版 Bot 开始，依次执行以下命令。

```bash
profile=singlebox/agents/6bots_undercover_game_profile
runtime=${STANDALONE_OPENCLAW_ROOT:-.standalone-openclaw}
mixed="$runtime/undercover-openai-agents"
example="$profile/openai-agents-player"

./singlebox/singlebox.sh stop bots --profile-dir "$profile"
python3 "$example/prepare_profile.py" --output "$mixed" --separate-referee
export SINGLEBOX_MODEL_CONFIG_MODE=manual
export OPENCLAW_OPENAI_MODEL_ID="${UNDERCOVER_TABLE_MODEL:-Spark-X2.5-4B}"
export OPENCLAW_OPENAI_MODEL_API=openai-completions
referee_url=${UNDERCOVER_REFEREE_URL:-http://127.0.0.1:18761/referee/v1}
player_url=${UNDERCOVER_PLAYER_URL:-http://127.0.0.1:18761/players/v1}
export TABLE_MODEL_BASE_URL=http://127.0.0.1:18761/v1
export OPENCLAW_OPENAI_BASE_URL="$TABLE_MODEL_BASE_URL"
if [[ ${UNDERCOVER_NATIVE_REFEREE:-0} == 1 ]]; then
  host_profile="$runtime/profiles/undercover-referee"
  python3 "$example/configure_native_host.py" "$host_profile" &&
  SINGLEBOX_MODEL_CONFIG_MODE=home SINGLEBOX_MODEL_CONFIG_HOME_CONFIRMED=1 \
  OPENCLAW_MODEL_CONFIG_SOURCE="$(realpath "$example/native-host/openclaw.json")" \
  OPENCLAW_OPENAI_MODEL_ID=avernet-2611-qwen3:native-roster-start OLLAMA_API_KEY=ollama-local \
    ./singlebox/singlebox.sh start bots --profile-dir "$mixed/referee-only" &&
  python3 "$example/configure_native_host.py" "$host_profile" --check
else
  TABLE_MODEL_BASE_URL="$referee_url" \
  OPENCLAW_OPENAI_BASE_URL="$referee_url" \
    ./singlebox/singlebox.sh start bots --profile-dir "$mixed/referee-only"
fi
for side in before-xiaoman after-xiaoman; do
  TABLE_MODEL_BASE_URL="$player_url" \
  OPENCLAW_OPENAI_BASE_URL="$player_url" \
    ./singlebox/singlebox.sh start bots --profile-dir "$mixed/$side"
done

python3 -m venv "$mixed/.venv"
py="$mixed/.venv/bin/python"
"$py" -m pip install -r "$example/requirements.txt" -c "$example/constraints.txt"
export OPENAI_MODEL="$OPENCLAW_OPENAI_MODEL_ID" OPENAI_MODEL_API=chat-completions
export OPENAI_BASE_URL="$TABLE_MODEL_BASE_URL"
session_file="$runtime/profiles/undercover-player-xiaoman/.bcs/session.json"
"$py" "$example/main.py" --check --session-file "$session_file" && \
  "$py" "$example/main.py" --session-file "$session_file" 2>&1 | tee -a "$mixed/xiaoman.log"
```

Spark 配置的四名原版玩家走 `/players/v1`，已有思考设置的请求按原设置执行，其余请求补上 `reasoning_effort=none`。Python 小满走普通 `/v1`，自行选择各回合的推理设置。自检通过且小满显示 `connected` 后即可在工作台开局。停桌时退出 Python 进程，对 `referee-only`、`before-xiaoman`、`after-xiaoman` 分别执行 `stop bots`。切回原版主持人自主选工具时，先停止这三组 Bot 和 Python 玩家，再按原牌桌的服务配置重新启动六席，最后按「启动」交接小满。

## 接入笔记

- `bot.connect` 协商 V3，再定时发送 `bot.status`。启动时校验恢复的 Bot 身份。出现 `already_connected` 时先确认该玩家的 OpenClaw 进程已停止。详见 [Bot 接入指南](../../../../docs/bot-integration.zh-CN.md)。
- `chat.send` 有效时立即确认 run，随后异步生成产物。优先读取 `session_context.message` 中的原始任务，缺失时读取消息正文。发言素材来自该任务的 `[Input]` 和 `[Upstream Outputs]`，`chat.inject` 只确认。模型调用采用独立上下文。
- 引擎校验发言长度、句数、自己的完整牌词、连续两字和拆散说全的情况。拼音、英文、谐音和轮次钝度由玩家指令约束，裁判继续做全局判定。
- 小满先写一句能直接交给裁判的发言。普通轮首稿明显复述已有发言时，同一模型可以换一个角度，给同桌一条新线索。平票后的 PK 优先接自己的旧话，用其中两到六个字的短语补充一个细节。程序核对出处、字数、泄词和重复，最多为改写等 8 秒，并留出交付时间。改稿未通过或服务超时就交付合规首稿。
- 投票时，小满把节点 `[Input].history` 中的公开发言按席位排列，保留每句话的轮次和常规或 PK 阶段。模型选出可疑引文，也可以给出一条对照引文。程序从第一条引文的作者得出票面。对照引文来自同一席位的另一个回合时，记录为前后矛盾；来自其他席位时，记录为席间比较。模型也可以用一条发言与自己的词牌比对。程序能核实出处，语义是否真的矛盾可以由读者对照两句原话复核。
- 当材料仅有同一回合的一两个席位时，SDK 模型只收到自己的词和带临时编号的原话，程序保管编号与席位的映射。模型按符合程度排列描述，程序再将最不符合的合法候选引文还原为席位。两种方式每份初稿各用一次请求，BCN 上只交形如「我投2号」的票面。
- 普通投票在全部历轮没有可用发言时直接弃权。PK 必须选合法候选。引文或目标有误会触发重试。PK 第二稿仍不合规时，余下时间须超过前两稿较慢的一次才会再请求。Spark-X2.5-4B 在这最后一稿可直接选一个引文编号。候选表只列每个合法席位最近的一句公开发言，所选编号的作者就是票的目标。本地 `vote_evidence` 记录本次草稿的依据类型与引文编号，按同一 run 的 `final` 和裁判票面核对是否交付。在该工作流的 `run.input.history` 中，按顺序数有席位且含有效文字的公开发言，第一条为 `E1`。每个投票节点重新编号。
- `chat.abort` 按完整会话 ID 和 run ID 取消，先锁定终态再取消模型任务。随后即使模型返回旧结果，也只记 `late_result_discarded`。同一次运行最多发出一个 final、error 或 aborted。此进程在 WebSocket 重连后保留最近 1024 个已结束 run 的会话关联。收到已记录的同会话任务时只确认原 run ID。
- 新任务根据 BCN 消息时间戳扣除传输耗时。收件时已过期就返回 `TIMEOUT`，不启动模型。缺少时间戳的旧信封从收件时开始计时。普通投票从剩余时间里预留五分之一、最多一秒交付。模型超出前段预算、连续两稿违规或遭遇连接、限流、服务端故障时，小满明确回传「我弃权」，并以 `fallback_abstain` 记录原因。PK 禁止弃权。如果模型服务中断，且本轮所有合法候选的 PK 发言都已公开，小满在合法候选间抽签，按会话、轮次和自己的节点固定签位，重投得到同一结果。日志以 `fallback_pk_draw` 标明抽签，语义引文票另记。缺少本轮候选发言时保留错误，到期或取消继续按 BCN 的终态处理。
- 每一稿遗言都要点名一个座位，带引号的片段须逐字出现在该座位的公开发言里。不加引号时可引用整句公开发言。有本人座位记录时也排除自引。错误归属、编造引文或只喊冤会触发重试。连续两稿不合规、模型明确报告输出额度用尽，或遇到上述连接及服务故障时，若本会话已收到本人的座位和牌词，小满会尝试从其他座位的发言中取一段，通过同样的引文、字数和牌词校验后回传，并记录 `fallback_eulogy`。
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

历史提交 `391a16b` 在 13 次开局中有 2 局使用 gpt-6-luna 打到终局，小满的 4/4 张票均有效。第三份完整实战日志来自前一提交的 DeepSeek 会话 `1e323633`。另一次早期 Spark-X2.5-4B 实验中，四组配置的 8 次开局均未走到终局，其中一次停在发牌后。启用本地阶段衔接后的六桌均已结算。PK 断线时的合法票面另通过真实 BCN 测试节点和原版裁判核对。[历史三局验收](VALIDATION.zh-CN.md#提交验收) · [本轮实桌和接入复验](VALIDATION.zh-CN.md#牌桌稳定性复验)

### 30 分钟接入复现

从已就绪的六席牌桌模拟接入，本地 Gemma 4 两次用 16.7 秒、16.5 秒完成练习发言和投票，Qwen3 8B 用了 22.1 秒。三次均新建虚拟环境并使用本地依赖缓存。原裁判复核了票面，另外五个 Bot 的进程号在交接前后相同。[接入计时与运行条件](VALIDATION.zh-CN.md#本地免费模型与在线牌桌换席)

本地 Qwen3 8B 可以逐次选择主持动作。在下面的专用端点配置下，两次安装各连续打完三局，真人只需发一次「开始」并应答自己的回合，19 张小满选票均可在本地用原裁判复核。免费 Spark-X2.5-4B 可以使用自动阶段衔接。多个角色共用限流额度时，可以单独使用并发转发器。[本地模型主持配置](#用本地模型选择主持动作) · [免费模型阶段衔接](#免费小模型主持时自动衔接阶段) · [多席共用模型额度](#多席共用模型额度)

模拟新同学从六个已注册、已在线的原版 Bot 开始，使用原牌桌的模型配置、本地依赖缓存和新建的虚拟环境。从停原 Bot 到原版裁判接受 14 字发言和「我投2号」用时 **75.4 秒**。发言、投票经真实 BCN 的合成节点交付。计时从牌桌就绪后开始，首次搭建耗时另计。[本次接入回执](evidence/submission-games.json)

2026-11-27 在 WSL 2 中按上面的 Singlebox 命令，从已运行的本地牌桌开始计时。采用新的运行目录、两份新生成的 profile 和新建的 Python 虚拟环境，沿用 BCS 中原已注册的身份。从停原版 Bot 到原版裁判函数接受新玩家的两份产物，累计 15 分 57 秒，包含首次 PyPI 下载超时和重试。独立联调使用模拟游戏输入，发言和投票通过真实 BCN 节点交付。裁判确认发言 17 字且无违规，票面「我投2号」有效。
