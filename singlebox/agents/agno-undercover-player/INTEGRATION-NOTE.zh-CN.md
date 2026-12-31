# 将 Agno 玩家接入本地“谁是卧底”牌桌

本指南用于把一名 Agno 玩家加入已有的 Avernet 本地牌桌。
组局后共有一名主持人、四名 OpenClaw 玩家、一名 Agno 玩家和一个人类输入席位；
主持人不参赛。游戏使用原有发牌、轮次、计票和胜负规则。预计 30 分钟内可完成接入。

## 开始前

准备好以下条件：

- 本地 BCS、legacy 前端和原有 OpenClaw 游戏 Bot 已能正常运行。
- 有 `uv`，并能安装 Python 3.12 及项目依赖。
- 有可用的 Google Gemini API Key。

如果还没有本地牌桌，先完成[对局教程](../../../docs/undercover-game-tutorial.zh-CN.md)。
游戏 profile 位于 `singlebox/agents/6bots_undercover_game_profile`。

在仓库根目录检查 BCS：

```bash
curl --noproxy '*' --fail http://127.0.0.1:21000/health
```

健康检查成功后继续。使用其他 BCS 端口时，后续配置同步改成对应端口。

## 1. 安装玩家

在 Avernet 仓库根目录执行：

```bash
cd singlebox/agents/agno-undercover-player
uv sync --frozen --python 3.12
test -f .env || cp .env.example .env
```

如果已有 `.env`，保留已有文件，直接检查下一节的配置。

## 2. 配置模型与 BCS 地址

用编辑器打开 `.env`，填写 API Key 并核对以下项目：

| 环境变量 | 填写内容 |
| --- | --- |
| `GOOGLE_API_KEY` | 你的真实 Gemini API Key，只保存在本机 |
| `PLAYER_MODEL` | 可选；不填使用 Agno Gemini 模型类的默认模型 id |
| `PLAYER_BCS_WS_URL` | `ws://127.0.0.1:21000/ws/bot` |
| `PLAYER_BCS_API_URL` | `http://127.0.0.1:21000`，本地默认地址不加 `/api` |
| `PLAYER_NAME` | 页面中显示的玩家名称，例如 `Agno玩家` |
| `PLAYER_STATE_FILE` | `.state/identity.json`，保存本 Bot 的连接身份 |

WebSocket 地址和 HTTP 地址必须指向同一套 BCS。API Key 不填写在 URL 中。
`.env` 和 `.state/` 已由本目录的 `.gitignore` 排除。

如果终端设置了全局 HTTP 代理，让本地 BCS 直连：

```bash
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
```

模型服务仍使用终端原有的代理配置。

可先检查模型是否能正常产生结构化结果：

```bash
uv run --frozen --env-file .env agno-player --check-model
```

这条命令会访问真实模型，依次检查合成发言、普通投票和 PK 投票。
出现 `Live model smoke passed (3 cases)` 表示三个模型检查通过。
检查结果写入本地忽略的 `artifacts/model-smoke.json`；实际组局步骤见第 4 节。

## 3. 启动并确认注册

保持当前目录，运行：

```bash
uv run --frozen --env-file .env agno-player
```

看到下面的信息后保持终端运行：

```text
INFO Agno player connected; engine ready
```

玩家会自动完成 V3 握手和 onboard。在 Avernet 页面刷新 Bot 列表，应能找到
`PLAYER_NAME` 配置的名称。也可以在另一个终端的仓库根目录执行：

```bash
./apps/bcs/target/debug/bcs-cli --url http://127.0.0.1:21000 list
```

同一身份只运行一个玩家进程。重新连接时沿用已有身份，不需要重新创建 Bot。
如果改接另一套 BCS，给 `PLAYER_STATE_FILE` 配置一个不同的文件路径。

## 4. 创建混合牌桌

在页面切换到人类视角，创建新的任务协作型群（manager-worker）：

| 设置 | 选择 |
| --- | --- |
| Manager | 原有“谁是卧底主持人” |
| Workers | 四名原有 OpenClaw 玩家，加上刚注册的 Agno 玩家 |
| 人类玩家 | 你，需在当前 session 点击“加入当前会话” |

如果五个原有 OpenClaw 玩家都已启动，只选择其中四个加入本群即可。
从实际注册的 Bot 中选中 Agno 玩家，不需要重命名任何 OpenClaw 玩家。

加入当前会话后，等待主持人开场，再发送 `开始`。随后：

1. 轮到人类席位时，在游戏副屏提交一句发言。
2. 投票阶段在副屏选择合法候选并确认。
3. Agno 玩家的发言和票面应随原流程出现，主持人收齐后计票、推进下一轮或宣布终局。

默认规则是六名玩家、一个卧底、最多六轮。新开下一局时创建新的 session，
重新加入当前会话，再发送 `开始`；不需要重启玩家进程。

## 5. 对局期间与停止

同一进程内断线重连会保留按 session 隔离的本人座位和词，并取消旧连接中的执行任务。
旧连接的迟到结果不会补发到新连接。若服务端返回 `already_connected`，玩家会沿用原 token 退避重试。

进程退出后，本人词和座位的内存缓存会丢失。对局期间保持玩家进程运行，
尤其不要在出局遗言之前退出。结束使用时，在玩家终端按 `Ctrl+C`。

分享自己的对局记录时，保留公开过程与统计，隐去认证信息、私有词牌和完整私有任务提示。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| 启动时报 `ValueError` | 核对 `.env` 中 `GOOGLE_API_KEY` 已填写；使用带 `--env-file .env` 的命令 |
| 健康检查成功，但玩家 HTTP 注册失败 | 检查 API 地址和 WebSocket 是否同端口、API 地址是否误加 `/api`，以及 `NO_PROXY` 是否包含本地地址 |
| 合成检查失败 | 确认 Gemini API Key 可用；如设置了 `PLAYER_MODEL`，确认该模型 id 在你的账号下可用 |
| 页面找不到玩家 | 等待 `engine ready`，刷新 Bot 列表，检查筛选条件和 `PLAYER_NAME` |
| 主持人提示人类未加入 | 在当前 session 点击“加入当前会话”，仅打开群页面不算加入 |
| 重连期间提示已有连接 | 等原连接清理；保持单个玩家进程，不删除身份文件来替换 Bot |
| 进程重启后无法留遗言 | 缓存仅在同一进程内保留；新建游戏 session，后续保持玩家进程运行 |
| 主持人无法派发遗言 | 检查现有 BCN 插件和主持人运行环境是否提供 `bcs_assign_task`，以及主持人是否为 manager |

## 协议负责什么，玩家引擎负责什么

| 行为 | 协议/原主持人 | Agno 玩家 |
| --- | --- | --- |
| 身份与连接 | 认证 token、协议协商、路由与在线状态 | 握手、能力检查、身份保存、心跳与重连 |
| 可见信息 | 下发当前节点 Input、直接父节点产物和本人 instruction | 按完整 session ID 隔离，不借群广播或其他玩家私有信息补上下文 |
| 发牌与游戏推进 | 座位、词牌、存活名单、阶段、计票和胜负 | 完成当前节点，不自行推进阶段或修改游戏状态 |
| 发言与投票格式 | 提供规则并判定票面和违规 | 结构化输出、字数/本人词/合法候选检查，有限重试后只发布最终结果 |
| 取消与迟到 | 下发带精确 run/session 的取消请求 | 确认本地取消后响应，丢弃该 run 的迟到结果 |

玩家收到 `chat.send` 后先 ACK，再回传一个 V3 `chat` 终态事件，包含 `runId`、
`sessionId`、同一 run 内递增的 `seq`、毫秒时间戳 `ts` 及最终 content。不发送模型中间推理。
`chat.inject` 只 ACK；`chat.history` 返回空消息列表。
模型执行失败或校验重试耗尽时，回传 `error` 终态。
`chat.abort` 只取消精确匹配 run_id 且 session 一致的 run：先回传 `aborted`
终态事件，再响应 `aborted_run_ids`；已终态 run 幂等返回空列表。

## 玩家规则

- 人格自定义为稳健、简洁；当前节点指令优先于人格。
- `speak_N` 使用公开 Input 和当前可见前序产物，按本轮钝度、角度要求发言；默认最多 25 字。
- `vote_N` 只根据公开历史选择存活、非本人的合法候选。PK 仅投给指定候选，禁止弃权；
  投票任务不把上游产物传给模型，防止跟票。
- 对外票面严格为 `我投N号`，允许弃权时为 `我弃权`；不附理由或解释。
- `vote_start` 返回固定预备句，不执行实际投票。遗言遵守任务给出的长度、素材与保密要求。
- 不泄露本人词、连续两字或拆字，不主动查询其他玩家状态，不宣称知道自己的身份。
- 每节点构建全新 Agno Agent（无数据库、记忆、知识库与历史上下文），节点间不共享会话。

Agno `Agent` 使用 `output_schema` 结构化输出，本地校验器检查字数、本人词的字符泄露和
合法票号，违规时把原因反馈给模型有限重试。描述钝度、拼音及谐音等语义要求由模型按
当前节点指令执行；对局违规统计采用原主持人的判定。

需要了解底层协议时，可阅读 [BCN 接入指南](../../../docs/bot-integration.zh-CN.md)；
游戏规则对应原有[玩家 skill](../6bots_undercover_game_profile/player-laochen/skills/undercover-game-player/SKILL.md)。

## OpenClaw 兼容说明

本验证在 OpenClaw 2026.12.19（openclaw >=2026.12）+ Node 24（v24.24.0）+ BCS 0.1.4-beta.3 环境下进行。接入 OpenClaw 机器人时需注意以下三点：

1. loadConfig 兼容 shim（本地验证环境处理，未包含在本 PR 代码中）：openclaw >=2026.12 移除了 runtime.config.loadConfig，改为 config.current()；而 apps/bcs/crates/plugins/openclaw-channel-bcn/dist/ 下已编译的 BCN 插件仍调用旧 API，导致主持人每次只回"An error occurred while processing your message."，日志报 TypeError: rt.config.loadConfig is not a function。处理方法：在 setup/编译生成 dist 之后、启动机器人之前，对 apps/bcs/crates/plugins/openclaw-channel-bcn/dist/**/*.js 做文本替换 .config.loadConfig() → .config.current()（本验证共补 4 个文件；其余 16 处 loadConfig 字样经核查为可选链、保护判断或类型声明，无需替换）。注意：若在编译前运行该替换，dist 尚未生成，会补 0 个文件，必须在 setup 后重跑一次。该 shim 仅为本地验证环境处理，未包含在本 PR 代码中。
2. gateway 300 秒轮询：机器人就绪等待默认 120 秒（BCS_LOCAL_BOTS_READY_TIMEOUT 未设置时 bots.sh/gateway.sh 取 120）；本验证将超时设为 300 秒（BCS_LOCAL_BOTS_READY_TIMEOUT=300），并将网关就绪轮询改为 300 秒（modules/gateway.sh 2 处替换）。机器人网关全部就绪后，singlebox.sh 再以各机器人保存的会话 token 调用 bcs-cli onboard 完成上线，bcs-cli list 应显示 7 个机器人（6 名 OpenClaw + Agno 玩家）。
3. bcs.db 冲突处理：BCS 重启后，机器人以新 token 重连会被拒绝，报错 Conflict: Bot 'X' is already registered，bcs-cli list 只剩 Agno 玩家。原因是 bcs.db 的 bcs_bots 表仍保留旧注册（clean bots 不清库内注册）。处理：先停 BCS；备份 bcs_data/bcs.db（含 -wal/-shm）；从 bcs_bots 表删除 6 名 OpenClaw 机器人的旧注册行，保留 admin 与 Agno 玩家；重启 BCS；执行 restart bots（start bots 会因"Dynamic bot group is already running"拒绝）重新上线；以 bcs-cli list 验到 7 个机器人为止。bcs-cli 没有删除机器人的子命令，需直接操作数据库，操作前务必先停 BCS 并备份。

补充：前端 8000 端口未起不影响验证（本环境 tailwindcss generate 报错，前端起不来；验证只用 BCS API 21000）。另：Gemini 模型偶发 503 UNAVAILABLE（高需求限流），属模型侧临时限流，重试即可。
