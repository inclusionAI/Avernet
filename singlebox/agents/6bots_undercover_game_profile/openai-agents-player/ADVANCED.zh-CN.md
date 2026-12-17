# 分步接入和可选的本机模型配置

已运行原版六席时，通常只需执行[接入说明](README.md#把小满接到自己的牌桌)中的一条命令。下面按用途列出分步命令。独立练习、手动换席、本机主持方案分别使用独立会话，避免在同一席同时运行两个玩家。

- [非交互练习和依赖缓存](#已知群-id-的非交互练习)
- [分步交接小满](#启动)与[练习回执复查](#验证第一句发言和第一张票)
- [检查完整牌局](#核验自己牌桌的终局)与[核对六席原文](#核对主持人实际收到和记下的原文)
- [Ollama 配置](#使用本机-ollama)、[可选主持模型](#可选主持实验的固定版本)、[测试命令](#验证)

## 模型变量与自定义接入

`--table-model` 从小满的 OpenClaw 配置读取模型 ID、服务地址和接口类型，支持原生 Ollama、OpenAI Responses 和 Chat Completions。对于回环地址上的 Chat Completions 服务，入口会在桌上关闭思考时向本机 Ollama 查询模型能力，查询只携带模型名。支持思考的本机模型会沿用桌上的关闭设置，显式设置的 SDK 发言、投票档位优先。入口在子进程中按 Singlebox 的方式载入本机 `singlebox/.env.local`，适用于原版教程的 manual 配置。如果该文件以 `OPENAI_API_KEY` 指代外部凭据，请先在当前终端导出它。已经单独配置 SDK 模型时，可直接运行 `python3 singlebox/agents/6bots_undercover_game_profile/openai-agents-player/practice_join.py --play`。要测量首次换席耗时并取得练习回执，使用单独的练习会话。[30 分钟接入计时](README.md#30-分钟接入计时)

### 已知群 ID 的非交互练习

从自己的六席原版牌桌开始，复制协作群 ID（完整会话 ID 中冒号之前的部分）。下面的命令新建练习会话，请求 BCS 使用 `inject` 投递群上下文。主从群的主持人仍可能收到 `chat.send` 并调用模型。请不要在这个会话里发送「开始」。小满仍会收到真正的发言和投票节点。BCS 从创建练习会话开始计时。[沿用牌桌模型](#从原牌桌载入模型) · [使用本机 Ollama](#使用本机-ollama)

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

终端会打印练习会话的完整 ID。已有独立的空闲练习会话时，用 `--session "$session_id"` 接入。工作台默认创建会话会唤醒主持人，即使练习和正式游戏使用不同会话，同一个原版主持进程也共用一份工作区。需要验收原版整局时，可以在开局前和结束后各运行一次规则核验，核对活动工作区中的裁判程序、说明和规则引用。输出逐文件给出仓库和活动副本的 SHA-256，缺失或有差异时退出码为 1。

```bash
python3 "$example/evidence/check_result.py" --rules
```

`--group` 命令准备虚拟环境和依赖，先在原小满在线时完成真实模型自检，随后只交接小满这一席。SDK 以同一 Bot 身份连入后，由 BCS 派发练习发言和投票。终端正常结束或按 Ctrl-C 时会恢复原版小满。成功后输出运行 ID、票面、发言字数及 BCS 耗时。如果 BCS 已确认两个节点、恢复原席这一步报错，终端会在错误输出中保留已验证的 JSON 回执，并以失败状态退出。把回执里的运行 ID 传给下方只读核验命令的 `--run`，即可复查同一结果。自定义运行目录可用 `--runtime`，自定义 `bcs-cli` 路径可用 `--cli`。下载模型和首次搭建六席所花的时间请单独记录。[核验回执](#只读复查已结束练习)

若希望恢复仓库里的原版规则，先结束这张桌上的活动对局。回到启动原桌时用的模型配置，在仓库根目录执行下面的命令。Singlebox 会重新从原版 profile 安装主持人技能。核验通过后即可另开一局。

```bash
runtime=${STANDALONE_OPENCLAW_ROOT:-.standalone-openclaw}
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
mixed="$runtime/undercover-openai-agents"
python3 "$example/prepare_profile.py" --output "$mixed" --separate-referee
./singlebox/singlebox.sh restart bots --profile-dir "$mixed/referee-only"
python3 "$example/evidence/check_result.py" --rules --runtime "$runtime"
```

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

手动交接的终端退出后，需自行[核对状态并恢复原席](README.md#恢复原版小满)。以下练习和正式牌局使用不同会话。

### 只读复查已结束练习

原席已恢复也可以复查，不需要再换席。保持原 BCS、运行目录和日志可用。在仓库根目录输入原练习的完整会话 ID 和回执里的运行 ID。若 `bcs-cli` 未在 PATH 中，附加 `--cli ./apps/bcs/target/debug/bcs-cli`。省略 `--run` 会重新派发练习。

```bash
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
runtime=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
read -r -p '原练习完整会话 ID ' session_id
read -r -p '原练习运行 ID（sm-…） ' run_id
python3 "$example/evidence/check_join.py" --session "${session_id:?需原练习完整会话 ID}" \
  --run "${run_id:?需原运行 ID}" --runtime "$runtime" --time-from-session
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
example=singlebox/agents/6bots_undercover_game_profile/openai-agents-player
runtime=${STANDALONE_OPENCLAW_ROOT:-.standalone-openclaw}
read -r -p '完整牌局的会话 ID：' game_session
python3 "$example/evidence/check_result.py" --session "$game_session" --runtime "$runtime" \
  --player-log "$runtime/undercover-openai-agents/xiaoman.log"
```

`--player-log` 会核对原小满的身份、每轮应答节点、交付尝试编号、BCS 收到的原文和裁判实际记录。缺少终态、重复交付、跨局串票或引文作者不符时，命令会报错。`player.turns` 列出运行 ID、发言字数、违规标志、票面和引文编号，保留抽签与模型判断的区别。此选项需要同一局的完整玩家日志。只看整桌结算时去掉该选项即可。

默认严格核对原文。若结果附件已通过，但提示 `BCS player artifact differs from the referee record`，先保留这次差异，再用下面的命令检查计票。它在相同的存活名单和 PK 候选范围内，让原裁判分别解析 BCS 原票和主持存档中的票。两者必须产生相同的目标与判定，显示票面、SDK 规范格式和引文归属也必须通过。每张票的 `same_verbatim` 单独表示原文是否相同。发言始终逐字核对。

```bash
python3 "$example/evidence/check_result.py" --session "$game_session" --runtime "$runtime" \
  --player-log "$runtime/undercover-openai-agents/xiaoman.log" --counted-votes
```

退出码 0 表示原裁判已揭晓、BCS 已结算，且同一主持人发布的结果文件与本局相符。输出列出会话后缀、阶段、轮数、胜方和结果文件的 SHA-256，可以留作复验回执。赛后想看谁是卧底、每轮谁投给谁，可在同一命令后加 `--show-summary`。核验通过后会显示原裁判公开的身份和逐轮票型。打到一半也可以查，退出码 1 会显示当前阶段。退出码 2 表示命令读不到所需数据。使用自定义安装路径时可附加 `--cli ./apps/bcs/target/debug/bcs-cli`。要核对每席的原话与票面，另用下方的[原文核验](#核对主持人实际收到和记下的原文)。

如果桌上迟迟没有下一轮，可以在工作台复制那一轮的协作运行 ID，在上述命令末尾加 `--workflow <运行ID>`。回执会同时列出整桌阶段、这次运行已完成的节点数，以及仍在等待或已失败的节点。若 BCS 明确报告超时，也会列出毫秒数。例如一桌停在 PK 前，六席都交了发言，`collect` 在 600,000 毫秒后超时，而同桌随后提交的投票运行已完成 8/8。查询只读取状态，输出保留席位节点编号，词牌、发言和票面均留在牌桌内。[实桌回执](https://github.com/cai-56/Avernet/blob/8049aa9521f28854f88953762fd61040b8aded3e/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/evidence/stock-acceptance.json)

**还没结算也能检查发言。** 如果某轮发言工作流已经完成，同时指定小满日志和那个发言运行 ID，可核对这次 SDK 交付与对应轮次的裁判存档。下面的命令只读，不发送催促消息。

```bash
read -r -p '已完成的发言工作流 ID ' speech_run
python3 "$example/evidence/check_result.py" --session "$game_session" --runtime "$runtime" \
  --workflow "$speech_run" --player-log "$runtime/undercover-openai-agents/xiaoman.log"
```

对局未结束时，退出码仍为 1。若有可核对的本席发言，`workflow.speech` 给出节点、两端字数、是否逐字一致和两边各自的违规标记。对照 `source_violation` 和 `recorded_violation` 可区分 SDK 交付时已违规和存档变化后才违规。没有可比发言时不输出这一项。此处不返回正文、票面或牌词。它不能确定文本变化的原因，也不能替代完整的终局核验。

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

存档中的字符串若恰好等于把该席显示名和原文放入 `player`、`text` 两个字段后生成的对象表示，报告会标记 `matches_history_object`。它只提示相符的形状，认定具体改写步骤还需要当时的工具调用记录。

已计票的节点会用本轮所有原票复算票数，`expected_pk` 列出应该进入 PK 的席位。零票或 PK 再平时该名单为空。若已计票却缺少交接记录，或计票、候选、淘汰回填与复算矛盾，`all_observed_tallies_match` 为 `false`，命令返回 1。尚无已计票阶段时为 `null`。`inconsistent_records` 列出存档原文与目标、判词、违规或展示票面相矛盾的席位。`dropped_outer_bold` 表示入账正文仅少了原文两端的加粗星号。它和其他改写一样计入逐字差异。计票核对不能单独证明整局结算。

实桌上有一局三个 BCS 工作流均显示完成，但原裁判仍在等待 PK 发言。核验命令确认了六席常规发言和六张原始票，并指出两席 PK 发言尚未入账。运行该样本时退出码为 1。[脱敏实桌回执](https://github.com/cai-56/Avernet/blob/b14ebe38ed25d6fca3a3925a201754d9a3d9dfe3/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/evidence/native-input-audit.json)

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

发言首稿和单回合的一两个席位对照使用 512 个输出 token 上限。Responses 将推理计入输出预算。如果服务明确报告发言首稿耗尽 token，且节点剩余时间超过首稿耗时再加一秒，小满用 1536 个 token 的上限再试一次，交付前仍按主持人的 25 字规则校验。多席位或跨回合的引文投票也给到 1536 个。Chat Completions 路线使用 512 个。当 Chat Completions 模型为 `Spark-X2.5-4B`、`Spark-X2.6` 或 `Spark-X2.6-Preview` 时，小满在写发言、改稿和写遗言时使用 `reasoning_effort=none`，把预算留给上桌的句子。其中 Spark-X2.6 的多席或跨轮引文票首稿也使用该参数，单轮一两席排序和其他型号保持原设置。若这些型号在 512 个输出 token 内耗尽预算，SDK 报告截断，小满在原有的改票机会中关闭思考，再按同一组公开引文选票。限时 PK 有可用引文时，首个请求最多使用剩余时间的一半。如果到时模型还没返回，小满取消这次等待，用剩下的时间向模型再要一张有引文依据的票。对限时 PK，若 Spark 模型连续两稿未通过引文校验，或其他模型第二稿仍未正确排列两席引文，且还有一次请求的时间，小满让模型直接从候选各自最新的公开原话中选一个引文编号。此时只接受本次展示的编号，不能借用旧轮次的 JSON 或引文编号。其他支持此参数的模型可设置 `OPENAI_SPEECH_REASONING=none`，要让所有发言也沿用模型设置可选 `provider`。命令行等价参数为 `--speech-reasoning`。投票首稿可用 `--vote-reasoning provider` 沿用服务端设置，`none` 关闭思考，默认 `auto`。可通过 `OPENAI_VOTE_REASONING` 指定同一设置。模型用单个 Markdown 代码块包装私下的引文 JSON 时，会先去掉外层围栏，再核对引文与候选席位，最后只向 BCN 提交票面。

<details>
<summary>可选部署 · 本机 Ollama</summary>

### 使用本机 Ollama

若使用本机运行的 Ollama / Gemma 4，小满可以在 Chat Completions 发言和投票时都关闭思考，让 512 个输出 token 用于同桌能看到的发言和可校验的投票依据。把服务地址设成运行小满的终端能访问的地址，模型名以本机 `ollama list` 为准。这里的占位值用于连接本机 Ollama。

```bash
export OPENAI_BASE_URL=http://127.0.0.1:11434/v1 OPENAI_API_KEY=ollama
export OPENAI_MODEL=gemma4:latest OPENAI_MODEL_API=chat-completions
export OPENAI_SPEECH_REASONING=none OPENAI_VOTE_REASONING=none
```

小满使用上面 Ollama 的 OpenAI 兼容地址。桌上的 OpenClaw 角色接入同一台 Ollama 时，应选择原生 `ollama` 提供方，`baseUrl` 填服务根地址，例如 `http://127.0.0.1:11434`。这样 OpenClaw 用 `/api/chat` 传输流式工具调用。两种引擎可以共用本机已下载的模型。要用同一组参数复跑三桌原版主持直连测试，见验证记录。[三桌直连配置](https://github.com/cai-56/Avernet/blob/b14ebe38ed25d6fca3a3925a201754d9a3d9dfe3/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/VALIDATION.zh-CN.md#复跑原版主持的直连牌桌) · [OpenClaw 的 Ollama 接入说明](https://docs.openclaw.ai/providers/ollama)

</details>

### 可选主持实验的固定版本

当前玩家只替换小满一席，不需要代理服务。曾用于多席共用额度、Ollama 工具调用和本机主持动作的代码、配置、测试与说明保存在 [8049aa95 的可选方案](https://github.com/cai-56/Avernet/blob/8049aa9521f28854f88953762fd61040b8aded3e/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/ADVANCED.zh-CN.md#多席共用模型额度)。需要复现实验时在单独的只读副本中使用整套对应版本，不要混用不同版本的主持模块。本目录提供原版牌桌的换席、BCS 收件核验和九桌逐票复核。复现[历史同场重放和盲题对照](https://github.com/cai-56/Avernet/blob/a8e887acfea4d8bd975547c03fbb11942dccf938/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/ADVANCED.zh-CN.md#验证)时，请使用链接中对应提交的完整目录。

## 接入笔记

- `bot.connect` 协商 V3，再定时发送 `bot.status`。启动时校验恢复的 Bot 身份。出现 `already_connected` 时先确认该玩家的 OpenClaw 进程已停止。详见 [Bot 接入指南](../../../../docs/bot-integration.zh-CN.md)。
- `chat.send` 有效时立即确认 run，随后异步生成产物。优先读取 `session_context.message` 中的原始任务，缺失时读取消息正文。发言素材来自该任务的 `[Input]` 和 `[Upstream Outputs]`，`chat.inject` 只确认。模型调用采用独立上下文。
- 引擎校验发言长度、句数、自己的完整牌词、连续两字和拆散说全的情况。拼音、英文、谐音和轮次钝度由玩家指令约束，裁判继续做全局判定。
- 小满先写一句能直接交给裁判的发言。普通轮首稿明显复述已有发言时，同一模型可以换一个角度，给同桌一条新线索。平票后的 PK 优先接自己的旧话，用其中两到六个字的短语补充一个细节。程序核对出处、字数、泄词和重复，最多为改写等 8 秒，并留出交付时间。改稿未通过或服务超时就交付合规首稿。
- 第一轮普通票有至少三位可投席发言，且所有发言都属于这一轮时，小满把自己的词与可投席的公开原话交给模型。模型按描述找出最不相符的一句和对照句。原始引文号保留空位，自己的发言和不可投席均不能被引用。首稿仍用一次请求。
- 跨轮或 PK 等情况下，小满按席位整理 `[Input].history` 中的公开发言，保留轮次和常规或 PK 阶段。第一条引文的作者决定票面。模型可以比较不同席位，也可以只拿一条发言与自己的词牌比对。用同一席位两个回合的发言主张「前后矛盾」时，程序会忽略大小写和标点，要求两条内容不同，重复则退回重选。是否真有语义冲突仍需读者判断。
- 当材料仅有同一回合的一两个席位时，SDK 模型只收到自己的词和带临时编号的原话，程序保管编号与席位的映射。模型按符合程度排列描述，程序再将最不符合的合法候选引文还原为席位。每份首稿只用一次请求，BCN 上只交形如「我投2号」的票面。
- 常规投票只在没有可用描述或没有合法目标时弃权，记录 `fallback_abstain`。PK 禁止弃权。引文或目标有误时先让模型重交。第二稿仍不合规、合法候选有引文，并且剩余时间大于一秒且超过前两次请求中较长的一次时，普通投票改为只选一个引文编号。Spark 的 PK 复投也能用这种方式。候选表只列每个合法席位最近的一句公开发言，所选编号的作者就是票的目标。本地 `vote_evidence` 记录本次草稿的依据类型与引文编号，按同一 run 的 `final` 和裁判票面核对是否交付。在该工作流的 `run.input.history` 中，按顺序数有席位且含有效文字的公开发言，第一条为 `E1`。每个投票节点重新编号。
- `chat.abort` 按完整会话 ID 和运行 ID 取消，先确定终态再取消模型。模型晚到不会改票。写入阻塞时，任务在取得发送锁之前仍可取消。运行时校验放在发出终态之前。
- 同一进程保留最近 1024 条完成、取消或断线未写的运行记录。终态尚未开始写时，只有服务器明确重投同一会话、同一运行和同一份任务原文，才允许按原时限和新时限的较早者恢复。已有接单记录时记 `resumed`，不会多记一次 `accepted`。未写出的取消通知可在原时限内随精确重投或再次取消补发，无需重新调用模型。已过期的重投返回 `TIMEOUT`。进程退出后缓存失效。
- 终态已开始写且连接异常时记录 `delivery_unknown`，相同运行不再发票。需从 BCS 节点复查实际收件。有序号不同的新尝试时，分别核对每次投递。[实测及限制](https://github.com/cai-56/Avernet/blob/a8e887acfea4d8bd975547c03fbb11942dccf938/singlebox/agents/6bots_undercover_game_profile/openai-agents-player/VALIDATION.zh-CN.md#断线后重投)
- 新任务按 BCN 消息时间戳扣除传输耗时。收件时已过期就回 `TIMEOUT`，不启动模型。缺少时间戳的旧信封从收件时开始计时。存在合法备用票时，给交付预留剩余时间的五分之一，最多一秒。模型超时、重试用尽、模型服务不可用或限流时，如果有公开描述和合法候选，普通票在发过言的合法候选中抽签。只有其他席位发言时，在全部合法候选中抽。按会话、轮次和节点固定签位，记录 `fallback_regular_draw`。抽签不记为有引文的判断，练习会话抽签会使验收失败。
- PK 禁止弃权。只有最新一组本轮 PK 发言覆盖所有合法候选时才能用备用票。仅剩一个可投对象时直接选它，记录 `forced_pk_vote`。多名候选时先请模型选择，确需备用票时在候选间抽签，按会话、轮次和自己的节点固定签位，记录 `fallback_pk_draw`。不跨轮拼接残缺发言。取消和到期仍优先，迟到答复不能改票。
- 每一稿遗言都要点名一个座位，带引号的片段须逐字出现在该座位的公开发言里。不加引号时可引用整句公开发言。有本人座位记录时也排除自引。错误归属、编造引文或只喊冤会触发重试。连续两稿不合规、模型明确报告输出额度用尽，或遇到上述连接及服务故障时，若本会话已收到本人的座位和牌词，小满会尝试从其他座位的发言中取一段，通过同样的引文、字数和牌词校验后回传，并记录 `fallback_eulogy`。
- 日志记录运行 ID、节点、耗时与终态，供对照裁判的逐轮记录。牌词、模型原始输出和凭据留在运行时，不写进诊断日志。

## 验证

在仓库根目录使用换席时创建的虚拟环境。

```bash
runtime=${STANDALONE_OPENCLAW_ROOT:-"$PWD/.standalone-openclaw"}
source "$runtime/undercover-openai-agents/.venv/bin/activate" &&
  cd singlebox/agents/6bots_undercover_game_profile/openai-agents-player &&
  python -B -m unittest -v
```

自动测试覆盖端口保留、发言与投票规则、错误会话取消、超时和观察消息。回环 WebSocket 测试走同一个玩家入口，验证精确取消、迟到结果抑制、重连去重和普通票、PK 票的期限处理。使用 Responses 测试端点运行真实 Agents SDK，验证非法投票和违规遗言的处理。

`check_result.py --player-log` 按当前玩家可见的引文复查。早期小满的首轮对照句可能引用本人，请用生成该日志时的提交复查。随仓库分发的历史桌由 `verify_archive.py` 按各自版本核对。

更新已核验牌局后，在玩家目录运行 `python3 -B -S evidence/verify_archive.py --refresh-spectator`。所有存档校验通过后，脚本只替换 `spectator.html` 内嵌的对局数据。用 `python3 -B -S -m unittest test_spectator` 检查页面与记录能否逐轮对应。
