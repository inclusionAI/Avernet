# chat.abort 与迟到任务运行证据

生成时间：2026-12-17T16:38:09+00:00（UTC）。

## 运行条件

- 使用真实 `smolagents_player.transport.Connection` + `SmolagentsPlayer` + `OpenAIServerModel`，经真实 WebSocket 连接本地 BCN V3 mock 端点；
- 本地 HTTP 模型端点故意延迟首个响应，用于模拟取消后到达的迟到结果；
- 无外部网络请求和真实模型 Key。

## 场景

1. 发送 `chat.send`（session `g:abort`，run `run-abort-1`），收到 ACK 后开始慢模型调用；
2. 模型调用未返回时发送 `chat.abort`，确认本地取消并响应；
3. 释放延迟模型响应，确认没有迟到的 `final` 事件被发布；
4. 额外验证跨 session 取消被拒绝、未知 run 被拒绝、已终态 run 重复取消幂等。

## 协议帧记录

| 类型 | 摘要 |
| --- | --- |
| req | "bot.connect" |
| res | id=connect ok=True {"is_new": true, "token": "abort-evidence-token", "bot_uuid": "abort-evidence-bot", "protocol_version": 3, "capabilities": {"unified_run_events": true, "canonical_session_id": true}} |
| res | id=run-abort-1 ok=True {"run_id": "run-abort-1"} |
| event | event=chat state=aborted runId=run-abort-1 seq=1 |
| res | id=abort-1 ok=True {"aborted": true, "aborted_run_ids": ["run-abort-1"]} |
| res | id=abort-wrong-session ok=False {"code": "invalid_request", "message": "Run does not belong to session", "retryable": false} |
| res | id=abort-unknown ok=False {"code": "not_found", "message": "Unknown player run", "retryable": false} |
| res | id=abort-repeat ok=True {"aborted": true, "aborted_run_ids": []} |

## 验收检查

| 检查 | 结果 | 说明 |
| --- | --- | --- |
| model request started before abort | PASS | started=True |
| late final published after abort | PASS | no late frame received within 0.6s after model response |
| wrong-session abort rejected | PASS | {"code": "invalid_request", "message": "Run does not belong to session", "retryable": false} |
| unknown-run abort rejected | PASS | {"code": "not_found", "message": "Unknown player run", "retryable": false} |
| repeat abort of terminal run is idempotent | PASS | {"aborted": true, "aborted_run_ids": []} |
| chat.send ACK precedes terminal event | PASS | {"type": "res", "id": "run-abort-1", "ok": true, "payload": {"run_id": "run-abort-1"}} |
| only aborted terminal event published | PASS | terminal states=['aborted'] |
| abort response confirms local cancellation | PASS | {"type": "res", "id": "abort-1", "ok": true, "payload": {"aborted": true, "aborted_run_ids": ["run-abort-1"]}} |

原始记录：[raw/abort-late-task.json](raw/abort-late-task.json)。
