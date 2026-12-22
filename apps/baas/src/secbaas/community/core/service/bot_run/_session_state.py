"""_SessionState - Per-sessionKey 状态数据类。

从 _async_chat_client 中抽取，避免与 _session_key_matcher 产生循环导入。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from ._chat_failure import ChatFailure
from ._ws_failure import WsFrame


@dataclass
class SessionState:
    """Per-sessionKey 状态，用于多路复用场景下隔离不同会话的消息。"""

    content: str = ""
    state: str = ""
    agent_payloads: list[dict[str, Any]] = field(default_factory=list)
    last_stream_is_assistant: bool = False
    chat_complete: asyncio.Event = field(default_factory=asyncio.Event)
    agent_complete: asyncio.Event = field(default_factory=asyncio.Event)
    # 请求注册时的 trace context，用于回调中恢复 trace 关联。
    # 类型由 TracerPlugin 实现决定（OTel Context / OpenTracing span 等）。
    trace_context: Any = None
    # 流式模式专用：_on_chat/_on_agent push StreamChunk 到此 queue，
    # send_message_stream 从中消费。仅流式请求时创建，非流式为 None。
    stream_queue: asyncio.Queue[Any] | None = None
    # 已向当前流暴露、正在等待 Engine 终态事件的 mode-switch interaction。
    pending_mode_transition_ids: set[str] = field(default_factory=set)
    # 统一终态失败模型（error / rate_limit / aborted / disconnect）
    terminal_failure: ChatFailure | None = None
    ws_ack: WsFrame | None = field(default=None, repr=False)
    # ACK 到达前先收到的 WS 错误帧；待 ACK 到达后经 event_matches_ack 校验归属再决定是否附加 error_code
    pending_failure_frame: WsFrame | None = field(default=None, repr=False)

    def reset_turn(self, trace_context: Any) -> None:
        self.content = ""
        self.state = ""
        self.agent_payloads = []
        self.last_stream_is_assistant = False
        self.chat_complete.clear()
        self.agent_complete.clear()
        self.terminal_failure = None
        self.ws_ack = None
        self.pending_failure_frame = None
        self.trace_context = trace_context
