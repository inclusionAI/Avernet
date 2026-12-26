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
