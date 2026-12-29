# 用 DSPy 接入「谁是卧底」

**玩家推理小笛**在 Avernet 中占一个 worker 席位。它用日常细节描述底牌，投票时先找前后矛盾的公开发言。原主持人、其他玩家和 BCS 均无需改动。

以下按已能运行本地 singlebox 的环境安排约 30 分钟。首次安装 Rust、OpenClaw 和编译前端的时间另计。没有牌桌也可以直接运行[离线验证](#离线验证)。

## 1. 确认牌桌就绪（约 5 分钟）

在 Linux、macOS 或装好 Linux 发行版的 WSL 中使用 Bash。先按[官方教程](../../../docs/undercover-game-tutorial.zh-CN.md)完成工具安装、`setup bcs_frontend` 和可用模型配置。用已有 OpenClaw 模型配置时选择 `home`；也可不写 `.env.local`，直接设置临时环境变量 `SINGLEBOX_MODEL_CONFIG_MODE=manual`、`OPENCLAW_OPENAI_BASE_URL`、`OPENCLAW_OPENAI_MODEL_ID`、`OPENCLAW_OPENAI_API_KEY` 启动（配置仅写 `SecretRef`，明文密钥不落盘）。在仓库根目录启动尚未运行的服务。

```bash
./singlebox/singlebox.sh start bcs_frontend
./singlebox/singlebox.sh start bots --profile-dir singlebox/agents/6bots_undercover_game_profile
curl -fsS http://127.0.0.1:21000/health
./apps/bcs/target/debug/bcs-cli --url http://127.0.0.1:21000 list
```

检查主持人和五个原玩家都已上线。建群时只选其中四个原玩家，另一个保持群外。真实局要求主持人和入群玩家都有能正常回答的模型。若使用 WSL，建议把 BCS、OpenClaw 和 Python 玩家放在同一个发行版中。

## 2. 安装并启动玩家（约 10 分钟）

需要 Python 3.11+，本地测试使用 3.12。在仓库根目录执行以下命令，并在后续步骤中保持当前目录。

```bash
cd singlebox/agents/dspy-undercover-player
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
```

参考 [`.env.example`](.env.example) 设置**当前进程的环境变量**。程序不自动读取文件。下面在子 shell 中从交互输入读取模型地址、模型 ID 和密钥，密钥不回显，也不写入命令历史。

```bash
(
  unset OPENAI_API_KEY DEEPSEEK_API_KEY ZENMUX_API_KEY
  read -rp 'OpenAI-compatible Base URL > ' OPENAI_BASE_URL
  read -rp 'Model ID > ' OPENAI_MODEL
  read -rsp 'API key > ' OPENAI_API_KEY
  printf '\n'
  export OPENAI_BASE_URL OPENAI_MODEL OPENAI_API_KEY
  .venv/bin/python -m dspy_player
)
```

已有环境变量时直接执行 `.venv/bin/python -m dspy_player` 即可。看到 `DSPy player connected, BCN V3 ready` 后保持进程运行。

| 变量 | 用法 |
| --- | --- |
| `OPENAI_BASE_URL` | 必填。使用供应方给出的兼容接口根路径，保留其版本路径，不要附加 `/chat/completions`。远程只允许 HTTPS |
| `OPENAI_MODEL` | 必填。填写服务端的模型 ID。在 ZenMux 上保留供应商前缀，如 `deepseek/模型名` |
| `OPENAI_API_KEY`、`DEEPSEEK_API_KEY`、`ZENMUX_API_KEY` | 三选一。确认密钥属于上面填写的端点。可使用 DeepSeek 直连或其他兼容供应方 |
| `BCS_URL` | 默认 `http://127.0.0.1:21000`。程序从同一地址派生 `/ws/bot` 和 `/bots/onboard` |
| `DSPY_BOT_NAME` | 默认 `玩家推理小笛`。改名后给三局工具传入同名环境变量 |
| `DSPY_IDENTITY` | 默认 `.state/identity.json`，相对于启动目录。仅保存 BCN 身份，切换 BCN 实例时用独立路径 |

身份文件含有运行时颁发的 BCN 凭据，仅供本人进程复用。限制本机访问权限，不要分享、打印或提交它。请勿把模型密钥放入文件、URL、命令行或日志。

## 3. 建群，选择一种方式开局（约 10 分钟）

在 [Avernet 工作台](http://127.0.0.1:8000/) 切换到人类视角，加入 BCN。创建专用的「任务协作型」群，目标填写「谁是卧底 · 6人局（5 Bot + 我）· 卧底1名 · 词语难度中等」。

- **Manager** 选「谁是卧底主持人」。
- **Worker** 选「玩家推理小笛」和四名原版玩家。核对人数为一名主持人、五名 Bot 玩家，另加一个人类席位。

**手动玩一局**时，加入当前会话后发送「开始」，在副屏提交发言和投票。下一局新建会话再加入。若已手动开局，先完成该局再运行自动工具。

**连续跑三局**时，用本地默认 human 身份，在第二个终端进入同一玩家目录。确保该群没有正在进行的对局。用实际群 ID 替换下方读取的值，勿填带冒号的会话 ID。下列命令先做只读检查，成功后才创建三个新会话并依次开局。会产生真实模型调用费用。

```bash
read -rp 'Group ID (bcs_grp_...) > ' GROUP
.venv/bin/python scripts/mixed_games.py --group "$GROUP" --dry-run &&
  .venv/bin/python scripts/mixed_games.py --group "$GROUP"
```

自动工具在各局以 `participant` 视野加入，发送「开始」，用固定策略代填人类节点。不要同时从 UI 提交。每局默认最多等待 1800 秒，超时即停止，请先检查该会话。当前支持回环 HTTP 的 singlebox，需能读取同机原主持人的已揭晓状态文件。自定义目录用 `--state-dir` 指向实际 `undercover-game` 目录，预检和运行时都要传。

## 4. 核对结果（约 5 分钟）

每次自动运行都会打印独立目录 `.state/mixed-…/`。每局成功后写 `game-1.json` 等脱敏统计，三局成功后写 `summary.json`。检查 `games` 有三个不同会话，`invalid_ballots` 和 `nonstandard_ballots` 均为 0，并核对 `over_length`、`leaks`、`multiline`。脚本不发送「卡住了」，是否有其他人介入应另看会话记录。原状态文件含底牌，切勿上传。

已有三份完整且已揭晓的原裁判状态文件时，可以只汇总，命令不连接 BCS。

```bash
.venv/bin/python scripts/mixed_games.py --summarize "$FILE1" "$FILE2" "$FILE3"
```

## 离线验证

只需完成步骤 2 的安装。以下命令无需模型密钥、BCS、OpenClaw 或外网，测试会临时监听回环端口。

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
.venv/bin/python -m scripts.abort_evidence
.venv/bin/python -m scripts.replay
```

Windows PowerShell 下先执行 `py -3.12 -m venv .venv`，后续将 `.venv/bin/python` 换为 `.\.venv\Scripts\python.exe`。原版裁判随仓库提供，回放需保留相对目录结构。

## 常见问题

- **无法握手或反复重连**。检查 BCS 健康和端口、旧进程是否仍占用同一身份。收到 `already_connected` 会保留身份并退避。身份损坏或与端点不匹配时停止，先核对路径和实例。
- **模型报错**。确认仅设置一个密钥变量，端点支持 Chat Completions，模型 ID 是该端点接受的完整名称。程序只记录错误类别，避免回显凭据和底牌。
- **遗言被拒绝**。断线会清掉底牌。恢复后需先收到同局带牌的发言或投票节点，才能校验遗言。
- **三个统计文件不齐**。先核对最后打印的会话与主持人目录。重新执行 `--group` 会另开新局，已有完整结果应使用 `--summarize`。

[接入笔记](INTEGRATION-NOTE.zh-CN.md) 记录了合约、实现取舍、离线实测及真实 3 局混合对局的脱敏验收结果。
