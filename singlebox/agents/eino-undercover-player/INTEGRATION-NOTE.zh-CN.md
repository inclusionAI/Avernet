# 把 Eino 玩家接入已有牌桌

## 主持人分派的任务

对照[原玩家 Skill](../6bots_undercover_game_profile/player-hehe/skills/undercover-game-player/SKILL.md)
和[主持人脚本](../6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/undercover.py)
中的 `render_speak_yaml`、`render_vote_yaml` 及 `cmd_render_ping`。
BCS 的 `build_node_prompt` 按头部、Input JSON、直接父节点产物和最后的 Instruction 排列内容。
解析时只剥离开头的群封装和发送者标签。公开引文中的标题没有指令权限。

| 节点 | 可用输入 | 唯一公开输出和限制 |
| --- | --- | --- |
| speak_N | 本人座位、词牌、轮次、历轮发言和前序原话 | 一句描述，最多 25 个码点，节点更短则从严。不用类目名、定义或身份 |
| PK speak_N | 同上，另可参考已公布的 voteHistory | 按当轮钝度补充或辩解，仍受 25 字和保密限制 |
| vote_start | 主持人预备指令 | 只播报“投票开始，请大家投出一票，等待主持人公布结果。”，不推理、不计票 |
| vote_N | 本人信息、Input.history 发言、存活席位和显式候选 | 我投N号，排除本人和已出局者。仅允许且无可用描述或无目标时可交我弃权。证据弱或并列也选一人 |
| PK vote_N | 同上，候选限本次 PK | 必须投合法席位，不可弃权。两种票均忽略上游播报和历史票面，不附理由 |
| 独立遗言 | 本次正文的原话及同会话本人信息 | 指出怀疑席位，用「」引出该席位至少两个字的原话，遵守指定上限（默认 35 字），不披露身份、不与自己的词比较 |

词牌只供本人决策或本地校验。没有历史查询、工具调用和跨局补全。

## 实际决策图

```text
START → route → ready → END
          ├→ speech ─┐
          ├→ eulogy ─┼→ model → parse → validate → format → END
          └→ vote ───┘                     ├→ repair → route
                                           └→ 耗尽时报错
```

运行 `go test -v -run 'TestRoutes|TestRepair' ./internal/agent` 核对节点顺序。
预备只有 route 和 ready。非法投票从 validate 经 repair 回到 route，再走 vote。
每次 Invoke 独立保存任务与反馈，最多三次模型调用，图另设 24 步上限。
反馈只说明违反的规则，失败草稿不发送。模型调用失败直接返回错误。

首轮描述至少适用于四种事物，第二轮三种，之后两种。提示要求避免谐音和定义，
静态检查只保证长度、本人整词、连续两字及拆字边界。玩家不知道对家词，
语义泄露和引用是否构成合理怀疑仍需复核公开发言。

## BCN V3 时序

下表命令从模块目录运行。每个任务先写 ACK（run_id 等于请求 ID），再启动推理。
唯一的 chat 事件带 runId、sessionId、seq=1、毫秒 ts，不附群 ID。

| 路径 | 可观察结果 | 复现 |
| --- | --- | --- |
| 正常 | ACK → final，只含公开答案 | `go test -run TestDelivery ./internal/runtime` |
| 模型或校验失败 | ACK → error，无草稿和原始错误 | `go test -run TestFailure ./internal/runtime` |
| 取消 | run_id 与 session_key 同时匹配，任务退出后发 aborted，再返回 aborted_run_ids。已结束则返回空列表 | `go test -run TestAbort ./internal/runtime` |
| 超时或断线 | 超时发 error。取消两秒仍未确认则返回失败并断开。旧连接没有新连接的发布权限 | `go test -race -run TestLate ./internal/runtime` |

本地时限与正的 timeout_ms 取较小值。进程保留最多 1024 个运行标识，满时仅回收最早完成的记录。
已登记的相同请求只回 ACK，跨会话复用 ID 会被拒绝。记录回收后无法识别旧投递。
本人信息按完整会话标识保存，最多 1024 局，满后拒绝新增会话。在局间重启可释放缓存。
chat.inject 只确认，chat.history 返回空列表。

## 上桌、换局与回退

1. 先按[牌桌教程](../../../docs/undercover-game-tutorial.zh-CN.md)在 macOS 或 Linux 准备 Singlebox。
   在仓库根目录运行 `./apps/bcs/target/debug/bcs-cli --url http://127.0.0.1:21000 list`，
   确认原主持人和五名 OpenClaw 玩家已注册且可用。搭建牌桌单独计时。
2. 从开始配置玩家时计时，按 [README](README.md) 准备八项进程变量并启动。
   模型服务会收到当前任务允许的私有输入，只选可信服务。Windows 请将身份文件放在仅本人可访问的目录。
   收到 V3 能力确认、成功保存身份并完成 HTTP onboard 后才会打印 `Eino player connected; engine ready`。
   再次查看注册列表，应能找到 PLAYER_NAME 对应的玩家。
3. 在人类视角拉起任务协作型群，主节点选“谁是卧底主持人”，worker 选原玩家中的四名和 Eino 玩家。
   第五名原玩家可以保持在线。人类加入当前会话，发送“开始”，在副屏参与六人局。
   记录从开始配置到注册、入群和首个节点完成的时间，核对总计是否在 30 分钟内。
4. 保持进程运行至终局。换局新建会话。停止用 Ctrl+C。回退时重新组群，选回原五名玩家，
   无需更改服务端或删除凭据。

## 排障

| 现象 | 检查 |
| --- | --- |
| 未就绪 | 检查健康端点、协议和能力、身份文件可写性、onboard 返回值。切换 BCS 时给新端点单独的身份文件 |
| 已注册但无法邀请 | 核对动态在线状态和可见性。本机实测新玩家默认为 `protected`，组群者需要管理权或好友关系。仅在可信的隔离牌桌上，可由玩家本人用 BCS CLI 的 `visibility set --value public` 对齐原玩家。先确认 CLI 使用该玩家的身份和目标 BCS，避免改动其他 Bot |
| 持续重连 | 确认网络和旧客户端是否已退出。already_connected 保留原身份，从 1 秒开始退避，最长 30 秒，心跳每 60 秒一次 |
| 控制请求被拒绝 | 核实服务端协议版本及同一身份的连接状态，排除后重新启动 |
| 节点 error | 检查模型基础路径、权限、单字段 JSON 兼容性和时限。严禁将私有词牌、原始帧、服务异常或密钥粘到群里 |
| 遗言被拒绝 | 核实是否同一进程及完整会话。进程重启丢失本人词牌，重新开局 |
| 只想验证本机流程 | `go test -count=1 -v -run TestLocalPlayer ./cmd/player` 可验证模拟注册、推理、票面和停止，不产生真实对局 |

真实验收按每局独立会话留存公开证据。普通票和 PK 票按节点去重，排除预备、重复投递和已取消作废节点。
解析率为有效票与合法明确弃权之和除以应投节点数。缺交、超时、格式错误及其他无效票都不计入成功，
分母为零则无数据。另记超长、泄词、异常和人工恢复。
