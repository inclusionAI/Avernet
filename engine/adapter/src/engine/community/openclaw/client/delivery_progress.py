"""Idle deadline evidence for a single direct dispatch. Never proves completion."""

import asyncio
import hashlib
import json
from collections import deque
from collections.abc import Callable
from typing import Any


class DeliveryProgress:
    def __init__(self, seconds: float, clock: Callable[[], float]):
        self.seconds = seconds
        self.clock = clock
        self.deadline = clock() + seconds
        self._recent: deque[bytes] = deque(maxlen=128)

    def advance(self) -> None:
        now = self.clock()
        if now < self.deadline:
            self.deadline = now + self.seconds

    async def wait(self) -> None:
        while (remaining := self.deadline - self.clock()) > 0:
            await asyncio.sleep(remaining)

    def observe(self, event: str, payload: dict[str, Any]) -> None:
        """Caller has already verified root or registered live child identity."""
        if self.clock() >= self.deadline:
            return
        data = payload.get("data")
        data = data if isinstance(data, dict) else {}
        stream = payload.get("stream")
        if event == "agent" and stream == "assistant":
            value = data.get("text") or data.get("delta")
            kind = "text"
        elif event == "chat" and payload.get("state") in ("delta", "final"):
            message = payload.get("message")
            value = message.get("content") if isinstance(message, dict) else payload.get("text")
            if isinstance(value, list):
                value = "".join(p["text"] for p in value if isinstance(p, dict)
                                and p.get("type") == "text" and isinstance(p.get("text"), str))
            kind = "text"
        elif event == "agent" and stream == "command_output" and data.get("phase") == "delta":
            if data.get("name") != "exec":
                return
            value = data.get("delta") or data.get("output")
            if not isinstance(value, str) or not value.strip():
                return
            kind = ("exec", "output")
        elif event == "agent" and stream == "tool":
            name, phase = data.get("name"), data.get("phase")
            if not isinstance(name, str) or not name or phase not in ("start", "update", "result"):
                return
            # Process/status probes can have fresh call IDs, timestamps or
            # elapsed times even when the underlying job hasn't advanced.
            if name in ("process", "session_status", "sessions_list", "sessions_history", "subagents"):
                return
            if phase == "start":
                value = data.get("args")
            else:
                result = data.get("partialResult" if phase == "update" else "result")
                # Execution metadata (pid, duration, start time) varies on
                # unchanged polls. Only user-visible output is positive evidence.
                value = result.get("content") if isinstance(result, dict) else result
                if isinstance(value, list):
                    value = "".join(p["text"] for p in value if isinstance(p, dict)
                                    and p.get("type") == "text" and isinstance(p.get("text"), str))
                if not isinstance(value, str) or not value.strip():
                    return
            kind = (name, phase)
        else:
            return
        if not value or (kind == "text" and (not isinstance(value, str) or not value.strip())):
            return
        # Compare semantic content, not event timestamps, sequence or wrapper IDs.
        try:
            digest = hashlib.sha256(json.dumps(
                (payload["runId"], kind, value), sort_keys=True, separators=(",", ":"),
            ).encode()).digest()
        except (TypeError, ValueError, RecursionError):
            return  # Optional evidence must not interrupt stream handling.
        if digest not in self._recent:
            self._recent.append(digest)
            self.advance()
