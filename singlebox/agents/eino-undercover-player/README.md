# Eino 谁是卧底玩家

这个独立 Go 模块通过 BCN V3 接入[已有的牌桌](../../../docs/undercover-game-tutorial.zh-CN.md)，
在协作群中替换一名 OpenClaw 玩家。主持人和 BCS 沿用原有部署。

## 快速启动

先按[牌桌教程](../../../docs/undercover-game-tutorial.zh-CN.md)启动 BCS、前端、原主持人和五名
OpenClaw 玩家，确认注册成功。另备 Go 1.27.4 和可用的 OpenAI 兼容模型。
以下 Git Bash 命令从仓库根目录开始。按实际部署调整本机地址。

```bash
curl --noproxy '*' --fail http://127.0.0.1:21000/health
cd singlebox/agents/eino-undercover-player
go mod download
test -f .env || cp .env.example .env
```

编辑自己的 `.env`，填好模型服务地址、模型标识和密钥。含特殊字符的值应按 Shell 规则引用。
只加载你自己检查过的文件。程序不自动读取 Singlebox 或 OpenClaw 的配置。

```bash
set -a && source .env && set +a
go run ./cmd/player
```

看到 `Eino player connected; engine ready` 后，按[接入笔记](INTEGRATION-NOTE.zh-CN.md)组群。
选择原主持人、四名 OpenClaw 玩家和一名 Eino 玩家。人类进入当前会话发送“开始”，
在副屏发言和投票。每局新建会话，局间可用 Ctrl+C 停止。

## 配置

玩家从进程环境读取下列八项必填配置。只检查 `PLAYER_` 前缀的变量，
遇到未知配置名、缺项、空值或纯空白值时停止启动。所有相对路径均从启动目录解析。

| 环境变量 | 用途与要求 |
| --- | --- |
| `PLAYER_NAME` | 组群时用于辨认玩家的显示名，例如 `Eino玩家` |
| `PLAYER_BCS_WS_URL` | BCS 的 WebSocket 地址，协议为 `ws` 或 `wss`，路径为 `/ws/bot` |
| `PLAYER_BCS_API_URL` | 同一 BCS 的 HTTP 根地址，使用 `http` 或 `https`，无需追加 `/bots/onboard` |
| `PLAYER_STATE_FILE` | 保存玩家身份与令牌的文件，建议使用 `.state/identity.json`，不同服务端分别保存 |
| `PLAYER_MODEL` | 模型服务提供的模型标识 |
| `PLAYER_MODEL_BASE_URL` | OpenAI 兼容服务的 HTTP(S) 基础地址，按服务要求保留版本路径，例如 `/v1` |
| `PLAYER_MODEL_API_KEY` | 模型服务密钥，仅在本地填写 |
| `PLAYER_TIMEOUT` | 单个任务含修正的总时限，使用正数 Go 时长，例如 `60s`。服务端给出更短的有效时限时取较短值 |

两个 BCS 地址的主机与有效端口必须相同，协议按 `ws/http` 或 `wss/https` 配对。
三个地址都必须包含主机，且不能包含用户信息、查询参数或片段。
不要提交本地 `.env`、身份文件或原始日志。排查配置问题时只分享变量名和错误类别。

## 离线验证

从本目录运行 `go test ./...`。测试只在本机回环地址建立模拟服务。
原裁判契约测试另需 `python` 指向 Python 3.10+ 且可导入 PyYAML，保留仓库内相邻的原牌桌目录。

```bash
go test -count=1 -tags referee -run TestReferee ./internal/agent
```

测试用原脚本渲染普通和 PK 节点，让 Go 解析并执行 Eino 图，再由原脚本检查发言和票面。模型节点使用合成答案。

若上游裁判依赖 Unix 的 `fcntl`，请在 Linux、WSL 或 macOS 下运行原裁判测试。

## 真实模型预检

确认 BCS 和原 Bot 已就绪，并按上文载入自己的模型配置。以下命令会产生模型请求和可能的费用。
测试仅使用合成数据，分别检查发言、普通投票和 PK 投票，不发布消息，不计入三局统计。

```bash
go test -count=1 -v -tags live -run '^TestLivePlayer$' ./cmd/player
```

## 混合对局验收

三局均使用原主持人、四名 OpenClaw 玩家和一名 Eino 玩家。模型测试程序代填人类席位，
只响应已激活的发言与投票节点。三局各用一个独立会话，全部正常结束，人工恢复 0 次。

| 对局记录 | Eino 座位 | 普通票 | PK 票 | 裁判接受 |
| --- | ---: | ---: | ---: | ---: |
| [第一局](validation/game-01.zh-CN.md) | 5 | 3 | 1 | 4/4 |
| [第二局](validation/game-02.zh-CN.md) | 1 | 2 | 1 | 3/3 |
| [第三局](validation/game-03.zh-CN.md) | 3 | 1 | 0 | 1/1 |

[统计汇总](validation/summary.json)按实际应投节点计算，排除三次预备播报和
[真实模型预检](validation/preflight.zh-CN.md)。Eino 的 8 张票均被裁判解析为有效票。
解析率衡量票面是否符合规则，不衡量是否投中卧底。三局均未触发 Eino 独立遗言，
该路径由[遗言校验测试](internal/domain/task_test.go)和[会话测试](internal/runtime/session_test.go)覆盖。
