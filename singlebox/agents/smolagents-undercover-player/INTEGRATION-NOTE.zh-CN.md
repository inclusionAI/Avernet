# 把 Smolagents 玩家接入本地“谁是卧底”牌桌

本指南用于把一名 Smolagents 玩家加入已有的 Avernet 本地牌桌。
组局后共有 1 名主持人、4 名 OpenClaw 玩家、1 名 Smolagents 玩家和 1 个人类输入席位；
主持人不参赛。游戏使用原有发牌、轮次、计票和胜负规则，不修改主持人脚本和 BCS 服务端。

## 开始前

准备好以下条件：

- 本地 BCS、legacy 前端和原有 OpenClaw 游戏 Bot 已能正常运行。
- Python 3.11 或以上，并能安装本目录依赖。
- 有可用的 OpenAI-compatible 模型 API Key（默认示例为 DeepSeek）。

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
cd singlebox/agents/smolagents-undercover-player
python3 -m venv .venv
.venv/bin/pip install -e .
test -f .env || cp .env.example .env
```

Windows 可将 `.venv/bin/python` 换成 `.venv\Scripts\python.exe`。

## 2. 配置模型与 BCS 地址

用编辑器打开 `.env`，填写 API Key 并核对以下项目：

| 环境变量 | 填写内容 |
| --- | --- |
| `PLAYER_MODEL_BASE_URL` | `https://api.deepseek.com` |
| `PLAYER_MODEL` | `deepseek-flash`（按你的模型服务填写） |
| `DEEPSEEK_API_KEY` | 你的真实 API Key，只保存在本机 |
| `PLAYER_DISABLE_THINKING` | `true`，用于兼容 DeepSeek 的工具选择限制 |
| `PLAYER_BCS_WS_URL` | `ws://127.0.0.1:21000/ws/bot` |
| `PLAYER_BCS_API_URL` | `http://127.0.0.1:21000`，本地默认地址不加 `/api` |
| `PLAYER_NAME` | 页面中显示的玩家名称，例如 `Smolagents玩家` |
| `PLAYER_STATE_FILE` | `.state/identity.json`，保存本 Bot 的连接身份 |
| `PLAYER_TIMEOUT` | 默认 `60` 秒；单节点超时取它与 `timeout_ms` 的较小值 |

WebSocket 地址和 HTTP 地址必须指向同一套 BCS。API Key 不填写在 URL 中。
`.env` 和 `.state/` 已由本目录的 `.gitignore` 排除。

如果终端设置了全局 HTTP 代理，让本地 BCS 直连：

```bash
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
```

## 3. 启动玩家

在 `singlebox/agents/smolagents-undercover-player` 目录加载 `.env` 并启动：

```bash
set -a
. ./.env
set +a
.venv/bin/python -m smolagents_player
```

可选：先用三次合成任务检查模型配置（会真实调用一次模型服务，不参与对局）：

```bash
.venv/bin/python -m smolagents_player --check-model
```

看到下面的信息后保持终端运行：

```text
INFO Smolagents player connected; engine ready
```

玩家会自动完成 V3 握手、token 持久化和 onboard。在 Avernet 页面刷新 Bot 列表，应能找到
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
| Workers | 四名原有 OpenClaw 玩家，加上刚注册的 Smolagents 玩家 |
| 人类玩家 | 你，需在当前 session 点击“加入当前会话” |

如果五个原有 OpenClaw 玩家都已启动，只选择其中四个加入本群即可。
从实际注册的 Bot 中选中 Smolagents 玩家，不需要重命名任何 OpenClaw 玩家。

加入当前会话后，等待主持人开场，再发送 `开始`。随后：

1. 轮到人类席位时，在游戏副屏提交一句发言。
2. 投票阶段在副屏选择合法候选并确认。
3. Smolagents 玩家的发言和票面应随原流程出现，主持人收齐后计票、推进下一轮或宣布终局。

默认规则是六名玩家、一个卧底、最多六轮。新开下一局时创建新的 session，
重新加入当前会话，再发送 `开始`；不需要重启玩家进程。

## 5. 对局期间与停止

同一进程内断线重连会保留按完整 session ID 隔离的本人座位和词，并取消旧连接中的执行任务。
旧连接的迟到结果不会补发到新连接。若服务端返回 `already_connected`，玩家会沿用原 token 退避重试。

进程退出后，本人词和座位的内存缓存会丢失。对局期间保持玩家进程运行，
尤其不要在出局遗言之前退出。结束使用时，在玩家终端按 `Ctrl+C`。

分享对局记录时，保留公开过程与统计，隐去认证信息、私有词牌和完整私有任务提示。

## 真实混合牌桌对局记录（本仓库随附）

`validation/real/` 保存了本机真实 BCS + 真实 OpenClaw gateway + `openclaw-channel-bcn` 插件 +
独立 Smolagents 玩家进程完成的 3 局默认 6 人混合牌桌（4 名 OpenClaw 玩家、1 名 Smolagents 玩家、
1 个通过 BCS HTTP 人类输入 API 驱动的人类席位）：

- 平民胜、卧底胜、平民胜，共 10 轮；20 个状态机运行 / 126 个节点全部完成；人类恢复消息 0。
- Smolagents 玩家：8 次发言（超字数 0、泄词 0）；8 次投票全部被原主持人脚本解析为有效票
  （无效/无法解析 0）；1 次遗言 0 违规。
- 详细记录与来源：[validation/real/README.md](validation/real/README.md)。
- `chat.abort` 与迟到任务运行证据：[validation/real/abort-late-task-evidence.md](validation/real/abort-late-task-evidence.md)
  （可用 `PYTHONPATH=src python tools/abort_evidence.py` 重新生成）。

这组真实运行使用的模型后端是本机确定性 OpenAI-compatible 模型端点（通过 manual 模式与本地 key 配置，
不调用外部 LLM API），而 OpenClaw 运行时、BCN 插件、BCS 服务端、状态机与原主持人脚本均为真实执行；
实际接入第三方模型时按上一节填写你的 `PLAYER_MODEL_BASE_URL` / API Key 即可。

## 本地确定性回放（离线协议补充）

本目录附带确定性回放器，用原始主持人脚本渲染任务和判定结果，并走真实的 BCN V3 WebSocket +
Smolagents 玩家路径；模型用确定性 `Model` 测试替身（不调用外部 LLM），其余座位由确定性脚本驱动，
不启动 OpenClaw 或 BCS 服务端：

```bash
cd singlebox/agents/smolagents-undercover-player
PYTHONPATH=src python tools/local_validation.py --write
```

离线回放结果见 [README](README.md#本地确定性回放离线协议补充)。
真实混合对局记录见 [validation/real/](validation/real/README.md)。

## 测试与验收证据

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests tools
.venv/bin/python -m ruff format --check src tests tools
```

关键单元测试：

- `tests/test_runtime.py::test_chat_abort_with_real_smolagents_player_suppresses_late_result`：
  真实 Smolagents 玩家被 `chat.abort` 精确取消后，只发布 `aborted` 终态，迟到的 final 结果被丢弃。
- `tests/test_runtime.py::test_abort_drops_result_even_if_provider_swallows_cancel`：
  即使提供方吞掉取消并返回结果，运行时也不发布迟到结果。
- `tests/test_runtime.py::test_timeout_is_a_single_error_terminal`、
  `test_close_cancels_inflight_work_without_publishing`：超时/关闭时只产生一个终态事件。
- `tests/test_transport.py`：握手、重复派发、错误 session 拒绝、重连取消旧任务、
  重连保留同 session 本人词牌、`already_connected` 重试与 V3 能力检查。
- `tests/test_brain.py`：Smolagents `ToolCallingAgent` 校验重试、重试预算耗尽不回退、
  会话隔离与框架调用可取消。
- `tests/test_referee_contract.py`：用仓库原始 `undercover.py` 渲染真实指令，
  验证发言/投票输出能被原主持人判定。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| 启动时报 `ValueError` | 核对 `.env` 中模型地址、模型名、API Key 已填写，并确认已 `source .env` |
| 健康检查成功，但玩家 HTTP 注册失败 | 检查 API 地址和 WebSocket 是否同端口、API 地址是否误加 `/api`，以及 `NO_PROXY` |
| 模型拒绝工具选择或返回非工具调用 | DeepSeek 使用 `PLAYER_DISABLE_THINKING=true`；确认模型支持 OpenAI 工具调用与 `final_answer` |
| 模型输出校验反复失败 | 查看模型是否严格输出「我投N号」/「我弃权」或单行短句；预算耗尽会回传 `error` 终态而非伪造成功 |
| 页面找不到玩家 | 等待 `engine ready`，刷新 Bot 列表，检查筛选条件和 `PLAYER_NAME` |
| 主持人提示人类未加入 | 在当前 session 点击“加入当前会话”，仅打开群页面不算加入 |
| 重连期间提示已有连接 | 等原连接清理；保持单个玩家进程，不删除身份文件来替换 Bot |
| 进程重启后无法留遗言 | 缓存仅在同一进程内保留；新建游戏 session，后续保持玩家进程运行 |
| 主持人无法派发遗言 | 检查现有 BCN 插件和主持人运行环境是否提供 `bcs_assign_task`，以及主持人是否为 manager |
| OpenClaw 网关提示 `config.loadConfig` 不存在 | 检查网关与 BCN 插件版本；对局环境参考教程中的版本组合 |

## 协议负责什么，玩家引擎负责什么

| 行为 | 协议/原主持人 | Smolagents 玩家 |
| --- | --- | --- |
| 身份与连接 | 认证 token、协议协商、路由与在线状态 | 握手、V3 能力检查、身份保存、心跳与退避重连 |
| 可见信息 | 下发当前节点 Input、直接父节点产物和本人 instruction | 每个任务新建一次框架执行，不借群广播或其他玩家私有信息补上下文 |
| 发牌与游戏推进 | 座位、词牌、存活名单、阶段、计票和胜负 | 只完成当前节点，不自行推进阶段或修改游戏状态 |
| 发言与投票格式 | 提供规则并判定票面和违规 | `final_answer` 字符串输出；`final_answer_checks` 校验字数/泄词/合法票号，有限重试后只发布最终结果 |
| 取消与迟到 | 下发带精确 run/session 的取消请求 | 确认本地取消后响应；daemon 线程中迟到的结果被丢弃 |

玩家收到 `chat.send` 后先 ACK，再回传一个 V3 `chat` 终态事件，包含 `runId`、
`sessionId`、递增 `seq`、毫秒时间戳 `ts` 及最终 content。不发送模型中间推理。
`chat.inject` 只 ACK；`chat.history` 返回空消息列表。
模型执行失败或校验重试耗尽时，回传 `error` 终态。

## 移植后的玩家规则

- 人格自定义为稳健、简洁；当前节点指令优先于人格。
- `speak_N` 使用公开 Input 和当前可见前序产物，按本轮钝度、角度要求发言；默认最多 25 字。
- `vote_N` 只根据公开历史选择存活、非本人的合法候选。PK 仅投给指定候选，禁止弃权。
- 对外票面严格为 `我投N号`，允许弃权时为 `我弃权`；不附理由或解释。
- `vote_start` 返回固定预备句，不执行实际投票。遗言遵守任务给出的长度、素材与保密要求。
- 不泄露本人词、连续两字或拆字，不主动查询其他玩家状态，不宣称知道自己的身份。

Smolagents `ToolCallingAgent` 使用单个 `final_answer` 工具（无其他工具），通过
`final_answer_checks` 在发布前检查字数、本人词的字符泄露、票面格式与合法候选，失败后由框架自动重试，
默认最多 3 次模型请求；描述钝度、拼音及谐音等语义要求由模型按当前节点指令执行，
对局违规统计采用原主持人的判定。

需要了解底层协议时，可阅读 [BCN 接入指南](../../../docs/bot-integration.zh-CN.md)；
游戏规则对应原有[玩家 skill](../6bots_undercover_game_profile/player-laochen/skills/undercover-game-player/SKILL.md)。
