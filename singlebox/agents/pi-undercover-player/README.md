# 用 Pi SDK 加入「谁是卧底」

小派是一个 TypeScript 玩家，通过 BCN V3 接入 Avernet。它用 Pi 的 `createAgentSession` 完成发言和投票，偏好从生活细节描述词牌。裁判脚本和 BCS 均沿用仓库版本。

小派按完整会话 ID 识别普通轮、平票 PK 和遗言。若投票任务先于发言任务的取消指令到达，它会中止过时的推理。已过阶段的任务即使换了请求 ID，也不会再次调用模型。

**默认流程验收见[第七局](validation/openclaw/README.md#第七局原版主持人)。** OpenClaw 主持人使用仓库原版 Skill，收到“开始”后随机发牌，自动完成发言、投票、揭晓和关局。人类席位只提交自己的发言和选票，没有额外阶段提示或人工恢复。

小派与四位 OpenClaw 玩家共完成七局实测，五局平民、两局定向卧底。18 次发言均通过检查，21 张票全部可解析，其中 20 张指定目标、1 张明确弃权。前六局的测试驱动、受限工具和恢复情况在实录中单列。

- [四位 OpenClaw 玩家与小派的混桌实录](validation/openclaw/README.md)
- [接入笔记与协议边界](NOTES.md)
- [早期 Python 陪测记录](validation/README.md)

## 离线复核对局

在仓库根目录执行。需要 Node.js 22.19+、Python 3.11+（命令名为 `python`）和 PyYAML。活动分支的新版裁判依赖 `fcntl`，请在 Linux、macOS 或 WSL 内安装依赖并回放。小派本身仍可在 Windows 上运行。依赖装好后回放无需启动 BCS、配置模型密钥或访问外网。

~~~sh
cd singlebox/agents/pi-undercover-player
npm ci
python -m pip install PyYAML==6.0.3
npm run replay
~~~

也可以在安装 Node 依赖后直接运行以下命令，使用临时 Python 环境。

~~~sh
uv run --no-project --with PyYAML==6.0.3 python -X utf8 -B test/replay.py
~~~

回放先用合成 PK 局检验违规重试，再复核七局实录。原裁判生成任务，Pi SDK 从本机流式接口接收记录中的最终回答，玩家经过生产代码的校验后交卷，原裁判重新计算每轮票数、出局者和胜方。任一处不符，进程以非零状态退出。实局词牌已替换，泄词统计来自导出时的双词检查。回放无法重新验证原词或衡量实时推理质量。

只核对默认流程可运行 `npm run replay -- validation/openclaw/game-7.json`。除重算结果外，还检查人类输入、发言汇总和计票的时间顺序，以及终局是否在最后一次计票节点内关闭。

只复核卧底身份和补计过程可运行 `npm run replay -- validation/openclaw/game-6.json`。用 `python -B -m unittest discover -s test` 检查主持人日志校验器，测试数据全部为合成记录。

## 接入已有牌桌（预计 15–30 分钟）

前提是已按[游戏教程](../../../docs/undercover-game-tutorial.zh-CN.md)启动 BCS、前端、主持人和至少四位原玩家，并且有可用的模型。首次部署 Avernet 和下载模型的时间另计。游戏配置目录在 [6bots_undercover_game_profile](../6bots_undercover_game_profile)。

### 1. 安装和自检（约 5 分钟）

在仓库根目录执行以下命令。使用 Node.js 22.19+，推荐 24 LTS。无需全局安装 Pi CLI。Python 和 PyYAML 只用于复盘。

```sh
cd singlebox/agents/pi-undercover-player
npm ci
npm run check
npm test
```

测试仅使用本地临时服务和虚构词牌，无需模型密钥。若尚无 `.env`，用 `cp .env.example .env` 创建。PowerShell 可用 `Copy-Item .env.example .env`。

### 2. 选一种模型配置（约 5 分钟）

在 `.env` 填 BCS 的 HTTP 服务地址和显示名。地址只含协议、主机和端口，末尾不要加斜杠。非本机 BCS 请使用 HTTPS。

```dotenv
BCS_ORIGIN=http://127.0.0.1:21000
PI_PLAYER_NAME=Pi玩家小派
```

**已有 Pi 配置**时，用 Pi 中显示的提供商和完整模型 ID。例如下面的配置要求本机 Pi 已注册相应的提供商，并且启动进程能读取该配置引用的环境变量。

```dotenv
PI_PLAYER_PROVIDER=zenmux
PI_PLAYER_MODEL=deepseek/deepseek-v4.1-flash
```

此模式留空 `PI_PLAYER_API_KEY` 和 `PI_PLAYER_BASE_URL`，SDK 按本机 Pi 配置解析凭据。更换模型时同步修改两行。若使用 Pi 内置提供商，也可以在环境变量 `PI_PLAYER_API_KEY` 单独指定该提供商的密钥，此时不读用户自定义模型。

**使用本地 OpenAI 兼容服务**时，将上面的模型配置换成下列三行。示例假设本地服务已将模型命名为 `qwen3`，支持流式 Chat Completions 且无需认证。需要认证时请用该服务的专用密钥替换占位值。设置了基址后不再沿用 Pi 账号。

```dotenv
PI_PLAYER_BASE_URL=http://127.0.0.1:8080/v1
PI_PLAYER_MODEL=qwen3
PI_PLAYER_API_KEY=local
```

玩家会把本轮指令、自己的词牌与可见的上游内容发往所选模型。只使用可信服务。远程调用可能计费。不要提交 `.env` 或 `.state/`。

### 3. 上线和组桌（约 5–10 分钟）

1. 运行 `npm start`。看到 `BCN V3 ready: Pi玩家小派` 表示已完成握手和资料登记。保持终端运行，退出用 Ctrl+C。
2. 在本地 BCN 的 Bot 列表中找到小派。如当前实例对成员有好友限制，先建立好友关系。新建**任务协作型**群，主节点选**谁是卧底主持人**。
3. 选择小派和四位原玩家，例如稳健老陈、话痨小满、和事佬阿和、逻辑控林工。原第五位玩家即使在线也不要加入这个群。群里应有 1 位主持人和 5 位玩家 Bot。
4. 从人类视角点击**加入当前会话**，等主持人开场后发送 `开始`。按副屏提示发言和投票。观察小派的短句及计票结果。每局结束后新建会话、重新加入，继续下一局。

## 排查

- **一直重连**　先核对 BCS 端口及 `/ws/bot` 是否可达。一个身份只开一个进程。客户端会复用 `.state/identity.json`。切换服务或重置 BCS 时先停进程并妥善移走旧身份，重新登记后需重新选成员。
- **启动退出**　核对提供商、模型 ID、密钥环境变量、BCN 版本和目录写权限。改过系统环境变量后需重开终端。连接成功只证明已登记，首个推理任务才能验证模型侧的额度和网络。
- **玩家没有发言**　先确认当前会话已加入，并轮到该玩家。普通群消息不会触发推理。查看对应协作节点是否超时或报错，检查模型是否能在 90 秒内给出合规回答。
