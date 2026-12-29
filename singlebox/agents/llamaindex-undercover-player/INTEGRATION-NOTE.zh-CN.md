# 将 LlamaIndex 玩家接入本地“谁是卧底”牌桌

本指南记录如何将一名 **LlamaIndex（`llama-index-core` + `llama-index-llms-openai-like`）** 玩家接入 Avernet 现有“谁是卧底”混合牌桌，按步骤操作可在 30 分钟内完成接入。
组局后共有一名主持人（OpenClaw）、四名 OpenClaw 玩家、一名 `LlamaIndex 玩家` 和一个人类输入席位；主持人脚本与 BCS 服务端保持零修改。

## 1. 准备与启动

确保本地 BCS、frontend 与 `6bots_undercover_game_profile` 已就绪（参见[对局教程](../../../docs/undercover-game-tutorial.zh-CN.md)），然后：

```bash
cd singlebox/agents/llamaindex-undercover-player
uv sync --python 3.12
test -f .env || cp .env.example .env
```

编辑 `.env`（已被 `.gitignore` 忽略）：

| 环境变量 | 示例 / 说明 |
| --- | --- |
| `LLAMA_MODEL_BASE_URL` | `https://api.deepseek.com` |
| `LLAMA_MODEL` | `deepseek-chat` |
| `LLAMA_API_KEY` | 你的真实 DeepSeek API Key（亦兼容读取 `DEEPSEEK_API_KEY` / `OPENAI_API_KEY`） |
| `LLAMA_DISABLE_THINKING` | `true`：通过 OpenAI SDK `extra_body` 发送 `thinking: {"type": "disabled"}`；若所用接口不接受该字段可改为 `false` |
| `PLAYER_BCS_WS_URL` | `ws://127.0.0.1:21000/ws/bot` |
| `PLAYER_BCS_API_URL` | `http://127.0.0.1:21000`（本地默认地址不加 `/api`） |
| `PLAYER_NAME` | `"LlamaIndex 玩家"`（**含空格的值务必加双引号**，否则 `uv run --env-file .env` 解析失败） |
| `PLAYER_STATE_FILE` | `.state/identity.json` |
| `PLAYER_TIMEOUT` | `60`（单个节点模型调用的秒级超时） |

先运行合成冒烟检查（会调用真实模型 3 次）：

```bash
NO_PROXY=127.0.0.1,localhost uv run --env-file .env llamaindex-player --check-model
```

看到 `Live model smoke passed (3 cases)` 后启动常驻进程：

```bash
NO_PROXY=127.0.0.1,localhost uv run --env-file .env llamaindex-player
```

看到 `INFO LlamaIndex player connected; engine ready` 即表示 V3 握手与 onboard 完成。

若终端设置了全局 HTTP 代理，`NO_PROXY=127.0.0.1,localhost` 让本地 BCS 直连；模型请求仍走原有网络配置。

## 2. 设置 Bot 可见性并组局

新接入的非 OpenClaw Bot 在本地 BCS 上默认 `visibility` 为 `protected`，主持人建群时可能报错 `is not friends with <bot_uuid>`。用 `.state/identity.json` 中该 Bot 自己的 token 将其设为 `public`（请勿打印或提交 token）：

```bash
TOK="$(python3 -c 'import json; print(json.load(open(".state/identity.json"))["token"])')"
BOT_ID="$(python3 -c 'import json; print(json.load(open(".state/identity.json"))["bot_uuid"])')"
curl --noproxy '*' -X PUT "http://127.0.0.1:21000/bots/${BOT_ID}/visibility" \
  -H "Authorization: Bearer ${TOK}" \
  -H "Content-Type: application/json" \
  -d '{"visibility":"public"}'
```

随后在 Avernet 创建任务协作型群（`manager_worker`）：Manager 为 `谁是卧底主持人`，Workers 为四名 OpenClaw 玩家（如保留稳健老陈、话痨小满、和事佬阿和、逻辑控林工）加上 `LlamaIndex 玩家`。人类加入当前会话后发送 `开始` 即可开局。

## 3. 协议负责什么，LlamaIndex 引擎负责什么

| 行为 | BCN V3 协议 / 原主持人 | LlamaIndex 玩家 |
| --- | --- | --- |
| 身份与连接 | token 认证、协议协商、路由与在线状态 | V3 握手、能力校验、原子身份文件、60s 心跳与指数退避重连 |
| 可见信息隔离 | 下发当前节点 Input、直接父节点产物和本人 instruction | 每次节点只使用当前任务上下文，投票阶段隐藏 `upstream`，不借用群广播或其他玩家私有信息 |
| 发牌与阶段推进 | 座位、词牌、存活名单、平票 PK 与胜负判定 | 仅完成当前节点任务，不修改游戏状态 |
| 输出格式与规则校验 | 提供规则并判定票面和违规 | `OpenAILike` 模型调用 + `PromptTemplate` 渲染 + `PydanticOutputParser` 解析 + 规则校验与有界重试（默认最多 3 次模型请求） |
| 中断与迟到屏蔽 | 下发带精确 `run_id` / `session_key` 的 `chat.abort`，并给出节点超时 | 取消本地 `asyncio.Task`、确认取消后发送单次 `aborted` 终态；独立截止 watchdog 标记超时并只发布一次超时 `error`，即使模型忽略取消后返回迟到结果也拒绝发布 `final`；`chat.abort` 取消超时（默认 2 秒）只隔离该 run 并正常响应，不中断连接或其他会话 |

玩家收到 `chat.send` 后先 ACK，再回传一个 V3 `chat` 终态事件，包含 `runId`、`sessionId`、递增 `seq`、毫秒时间戳 `ts` 及最终 content。不发送模型中间推理。
`chat.inject` 只 ACK；`chat.history` 返回空消息列表。
模型执行失败或校验重试耗尽时，回传 `error` 终态。

## 4. 移植后的玩家规则

- 人格自定义为稳健、简洁；当前节点指令优先于人格。
- `speak_N` 使用公开 Input 和当前可见前序产物，按本轮钝度、角度要求发言；默认最多 25 字。
- `vote_N` 只根据公开历史选择存活、非本人的合法候选。常规投票仅当全部历轮没有任何可用公开发言或没有合法候选时才允许弃权，否则必须投给合法座位；PK 仅投给指定候选，禁止弃权。
- 对外票面严格为 `我投N号`，允许弃权时为 `我弃权`；不附理由或解释。
- `vote_start` 返回固定预备句，不执行实际投票。遗言遵守任务给出的长度、素材与保密要求。
- 不泄露本人词、连续两字或拆字，不主动查询其他玩家状态，不宣称知道自己的身份。

`PydanticOutputParser` 与规则校验负责字数、本人词字符泄露和合法票号等可机器验证的约束；描述钝度、拼音及谐音等语义要求由模型按当前节点指令执行；对局违规统计采用原主持人的判定。

## 5. 常见问题

| 现象 | 处理 |
| --- | --- |
| 启动时报 `ValueError` | 核对 `.env` 中模型地址、模型名、API Key 都已填写；使用带 `--env-file .env` 的命令 |
| 模型调用返回 400 且提示未知字段 `thinking` | 把 `LLAMA_DISABLE_THINKING` 设为 `false` 后重试 |
| 健康检查成功，但玩家 HTTP 注册失败 | 检查 API 地址和 WebSocket 是否同端口、API 地址是否误加 `/api`，以及 `NO_PROXY` 是否包含本地地址 |
| 页面找不到玩家 | 等待 `engine ready`，刷新 Bot 列表，检查筛选条件和 `PLAYER_NAME` |
| 建群报 `is not friends with` | 按第 2 节把该 Bot 的 `visibility` 设为 `public` |
| 主持人提示人类未加入 | 在当前 session 点击“加入当前会话”，仅打开群页面不算加入 |
| 重连期间提示已有连接 | 等原连接清理；保持单个玩家进程，不删除身份文件来替换 Bot |
| 进程重启后无法留遗言 | 缓存仅在同一进程内保留；新建游戏 session，后续保持玩家进程运行 |
| 主持人无法派发遗言 | 检查现有 BCN 插件和主持人运行环境是否提供 `bcs_assign_task`，以及主持人是否为 manager |

## 6. 三局真实混合牌桌统计（2026-12-27）

同一常驻 `LlamaIndex 玩家` 进程（`bot_28383d67`）在同一协作群（`bcs_grp_206280f81c6b469581d808ef202d33a8`）连续完成 3 个独立会话，全程零重启、零人工 `卡住了` 介入：

| 局次 | Session ID | 词对（平民 / 卧底） | LlamaIndex 席位与身份 | 协作运行 | 发言（违规） | 投票（有效解析） | 终局 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [第 1 局](validation/game-01.zh-CN.md) | `bcs_grp_206280f81c6b469581d808ef202d33a8:3ec3a9a6` | 剧院 / 体育馆 | 3 号 · 卧底 | 2（1 轮） | 1（0 违规） | 1（1/1） | 平民胜 |
| [第 2 局](validation/game-02.zh-CN.md) | `bcs_grp_206280f81c6b469581d808ef202d33a8:fe77efeb` | 发烧 / 感冒 | 6 号 · 卧底 | 4（2 轮） | 2（0 违规） | 2（2/2） | 平民胜 |
| [第 3 局](validation/game-03.zh-CN.md) | `bcs_grp_206280f81c6b469581d808ef202d33a8:d2f3f95b` | 高压锅 / 电饭煲 | 5 号 · 平民 | 2（1 轮） | 1（0 违规） | 1（1/1） | 平民胜 |
| **合计** | — | — | 卧底 2 次 / 平民 1 次 | **8 / 8** | **4（0 违规）** | **4/4（100%）** | **0 次人工干预** |

注：三局合计 8 个状态机 run 全部 `completed`。人类席位由只读当前节点公开输入与本人指令的模型测试驱动填写，未使用人工手动操作网页副屏；三局中主持人的 BCS 消息记录里出现过 `NO_RE` 文本噪声，不影响流程与判定，已记入对应局日志的异常备注。

## 7. 实测踩坑与修复记录

1. **OpenClaw 版本与仓库 BCN 插件不兼容**：`singlebox.sh install-tools` 按 `>=2026.3.28` 装到的 OpenClaw `2026.9.2` 在主持人首次 `chat.send` 时报 `TypeError: rt.config.loadConfig is not a function`。三局验证使用的组合是 OpenClaw `2026.5.12` + 仓库 BCN 插件 `1.0.26` 源码；降级后需删除 `.standalone-openclaw/profiles` 与 `workspaces`（旧版本已迁移过的配置含 `migrations`/`modelPolicy`/`entries` 等新字段，旧版本会拒绝启动）再重新 `start bots`。
2. **DeepSeek thinking 开关必须放进 `extra_body`**：`OpenAILike` 的 `additional_kwargs` 会作为顶层参数合并进 `chat.completions.create`；`LLAMA_DISABLE_THINKING=true` 时通过 `additional_kwargs={"extra_body": {"thinking": {"type": "disabled"}}}` 发送，否则 OpenAI SDK 报 `unexpected keyword argument 'thinking'`。
3. **非 OpenClaw Bot 默认 `protected` 可见性**：新 Bot 首次 onboard 后默认 `visibility: "protected"`，直接建群可能报 `403 is not friends with`。需用该 Bot 自己的 token 调用 `PUT /bots/{bot_uuid}/visibility` 设为 `public`（见第 2 节）。
4. **`uv run --env-file .env` 带空格值解析**：`PLAYER_NAME=LlamaIndex 玩家` 必须加双引号写成 `PLAYER_NAME="LlamaIndex 玩家"`。
5. **本地 BCS 的 human 身份**：本地 mock 用户 `001` 对应参与者 `human_001`（昵称 `admin`），建群时把 `human_001` 作为 worker 加入即可；对局中的发言/投票以 BCS pending human node 的 `respond` 接口提交。
6. **依赖下载网络**：本机 WSL 访问 GitHub/PyPI/npm/crates.io 不稳定，首次准备牌桌时使用了公开镜像（npm：npmmirror；PyPI/crates：阿里云；rustup：rsproxy/USTC）；这不是接入玩家必需的仓库配置变更，仅为本机环境准备记录。

## 8. 已知边界

- 同一进程内重连保留按完整 `session_id` 隔离的本人座位和词牌内存缓存；进程退出后缓存不持久化，对局期间请保持玩家进程运行。
- 本任务仅新增 `singlebox/agents/llamaindex-undercover-player/` 目录，未修改 BCS 服务端或主持人脚本。

需要了解底层协议时，可阅读 [BCN 接入指南](../../../docs/bot-integration.zh-CN.md)；
游戏规则对应原有[玩家 skill](../6bots_undercover_game_profile/player-laochen/skills/undercover-game-player/SKILL.md)。
