"""WS frame provenance and ACK/runId/sessionKey ownership validation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._chat_failure import nonblank_error_code


class WsFrame(dict[str, Any]):
    """A decoded WS mapping; connection identity is never part of its JSON keys."""

    def __init__(
        self,
        fields: dict[str, Any],
        connection: object,
        *,
        awaiting_ack: tuple[str, ...] = (),
    ) -> None:
        super().__init__(fields)
        self.connection = connection
        self.awaiting_ack = awaiting_ack


def ack_error_code(ack: dict[str, Any]) -> str | None:
    if not isinstance(ack, WsFrame) or ack.get("ok") is not False:
        return None
    error = ack.get("error")
    if not isinstance(error, dict):
        return None
    return nonblank_error_code(error.get("code"))


def _session_key_matches_strict(
    event_key: object,
    session_key: str,
    canonical_key: str | None = None,
) -> bool:
    # OpenClaw can emit the agent:main: form even without an ACK alias.
    # Do not reuse the legacy arbitrary substring match for code attribution.
    if not isinstance(event_key, str):
        return False
    if canonical_key is not None and event_key == canonical_key:
        return True
    return event_key.removeprefix("agent:main:") == session_key.removeprefix(
        "agent:main:"
    )


def event_matches_ack(event: WsFrame, ack: WsFrame | None, session_key: str) -> bool:
    """Return True if a WS error event is proven to belong to this attempt's ACK.

    COSEC: a legacy fuzzy substring session match is never proof of ownership.
    Supports both engine ACK contracts on the same WebSocket connection:
    1. OpenClaw ACK (``status == "started"``): requires matching nonblank
       ``runId`` plus strict/canonical ``sessionKey`` match.
    2. TeClaw ACK (``accepted is True`` without ``status``): requires same
       connection, non-inject event, and strict/canonical ``sessionKey`` match.
    """
    if (
        ack is None
        or ack.connection is not event.connection
        or ack.get("ok") is not True
    ):
        return False
    payload = ack.get("payload")
    if not isinstance(payload, dict) or payload.get("cached") is True:
        return False
    event_run_id = event.get("runId", event.get("run_id"))
    if (
        isinstance(event_run_id, str) and event_run_id.startswith("inject-")
    ) or event.get("stopReason") == "inject":
        return False

    canonical_key = nonblank_error_code(payload.get("sessionKey"))
    status = payload.get("status")
    if status == "started":
        run_id = nonblank_error_code(payload.get("runId"))
        if run_id is None or run_id.startswith("inject-") or run_id != event_run_id:
            return False
        return _session_key_matches_strict(
            event.get("sessionKey"), session_key, canonical_key
        )

    if status is None and payload.get("accepted") is True:
        return _session_key_matches_strict(
            event.get("sessionKey"), session_key, canonical_key
        )

    return False


def event_error_code(event: WsFrame) -> str | None:
    return nonblank_error_code(event.get("errorCode"))


def frame_claim_owners(frame: WsFrame, sessions: Mapping[str, Any]) -> tuple[Any, bool]:
    """Return ``(owner_state, ambiguous)`` for a WS error frame.

    ``owner_state`` is the unique session whose settled ACK proves the frame;
    ``ambiguous`` is True when more than one session claims it, in which case
    COSEC forbids attaching the code to any claim.
    """
    owner = None
    for key, state in sessions.items():
        if event_matches_ack(frame, state.ws_ack, key):
            if owner is not None:
                return owner, True
            owner = state
    return owner, False


def event_dict(payload: dict[str, Any], key: str) -> dict[str, Any]:
    """Return payload[key] as a dict; engines may omit or stringify it.

    Agent/chat frames from sandbox engines can arrive without a `data`
    sub-object (lifecycle/tool frames) or with a non-dict `message`; a
    missing or non-dict value behaves like an empty dict so the event
    handler treats the frame as content-free instead of raising
    ``'str' object has no attribute 'get'``.
    """
    value = payload.get(key)
    return value if isinstance(value, dict) else {}
