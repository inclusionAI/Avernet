"""WS-only transport; no A2A probing, routing state or HTTP authentication."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ._async_chat_client_transport import ChatTransportCallbacks, EventHandler
from ._async_chat_transport_base import ChatTransportBase
from ._bot_websocket_client import BotWebSocketClient
from ._ws_failure import WsFrame


def make_ws_client(
    *, uri: str, client_id: str, client_version: str, headers: dict[str, str]
) -> BotWebSocketClient:
    """Construct the stable WS wire client, also used by explicit fallback."""
    return BotWebSocketClient(
        uri=uri, client_id=client_id, client_version=client_version, headers=headers
    )


class WebSocketChatTransport(ChatTransportBase):
    @property
    def transport_name(self) -> str:
        return "v3-ws" if self._client is not None else "unknown"

    async def connect(self) -> dict[str, Any]:
        client = make_ws_client(
            uri=self.uri,
            client_id=self.client_id,
            client_version=self.client_version,
            headers=self.headers,
        )
        return await self._connect_client(client)


class PinnedWebSocketChatTransport(WebSocketChatTransport):
    """One exact WS endpoint: no A2A selection and no HTTP upgrade redirects."""

    def bind_events(self, callbacks: ChatTransportCallbacks) -> None:
        # This dedicated connection has one chat.send. Do not let an event
        # for a neighboring run on the same session close its socket or write
        # its result. The wire invokes the ACK hook before reading more frames.
        accepted: tuple[str, str | None, str] | None = None

        def on_ack(session_key: str, ack: WsFrame) -> None:
            nonlocal accepted
            payload = ack.get("payload")
            if ack.get("ok") is True and isinstance(payload, dict):
                run_id = payload.get("runId")
                canonical_key = payload.get("sessionKey")
                # A positive ACK without a run ID still permits HTTP success,
                # but no terminal can safely end its bounded socket drain.
                if isinstance(run_id, str) and run_id:
                    accepted = (session_key, canonical_key, run_id)
            if callbacks.on_ws_send_ack is not None:
                callbacks.on_ws_send_ack(session_key, ack)

        def pinned(handler: EventHandler) -> EventHandler:
            def handle(event: dict[str, Any]) -> Any:
                if accepted is None or not isinstance(event, dict):
                    return None
                session_key, canonical_key, run_id = accepted
                event_key = event.get("sessionKey")
                event_run_id = event.get("runId") or event.get("run_id")
                if not isinstance(event_key, str) or not event_key:
                    return None
                if event_key not in (session_key, canonical_key):
                    return None
                if event_run_id != run_id:
                    return None
                if event.get("stopReason") == "inject" or (
                    isinstance(event_run_id, str) and event_run_id.startswith("inject-")
                ):
                    return None
                return handler(event)

            return handle

        super().bind_events(
            replace(
                callbacks,
                on_ws_send_ack=on_ack,
                events={
                    name: pinned(handler)
                    if name in {"chat", "agent", "error"}
                    else handler
                    for name, handler in callbacks.events.items()
                },
            )
        )

    async def connect(self) -> dict[str, Any]:
        return await self._connect_client(
            BotWebSocketClient(
                uri=self.uri,
                client_id=self.client_id,
                client_version=self.client_version,
                headers=self.headers,
                follow_redirects=False,
            )
        )
