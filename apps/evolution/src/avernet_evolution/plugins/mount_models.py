"""Bounded text completions via the run mount. No model credentials in the job."""

import asyncio
import hashlib
import json
import time
from pathlib import Path
from typing import Any

from avernet_evolution.core.evolution_strategy.models import (
    MODEL_CALL_LIMIT,
    MODEL_REQUEST_BYTES,
    Completion,
    Message,
)


class MountedModels:
    def __init__(self, output: Path, model: str, deadline: float):
        self.directory = output / "model"
        self.model = model
        self.deadline = deadline
        self.index = 0

    async def complete(
        self, *, messages: list[Any], model: str | None = None, max_tokens: int = 4096
    ) -> Completion:
        if not self.model or (model is not None and model != self.model):
            raise PermissionError("strategy model unavailable")
        if self.index >= MODEL_CALL_LIMIT or time.monotonic() >= self.deadline:
            raise RuntimeError("strategy model budget exceeded")
        messages = [
            {"role": item.role, "content": item.content} if isinstance(item, Message) else item
            for item in messages
        ]
        data = json.dumps(
            {"model": self.model, "messages": messages, "max_tokens": max_tokens},
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
        if len(data) > MODEL_REQUEST_BYTES:
            raise ValueError("model request too large")
        digest = hashlib.sha256(data).hexdigest()
        self.directory.mkdir(exist_ok=True)
        slot = self.index
        (self.directory / f"{slot}.request.json").write_bytes(data)
        self.index += 1
        response = self.directory / f"{slot}.response.json"
        misses = 0
        while time.monotonic() < self.deadline:
            try:
                if misses == 5:
                    # Refresh negative directory entries cached by object mounts.
                    misses = 0
                    if response in self.directory.iterdir():
                        response.stat()
                reply = json.loads(response.read_bytes())
            except (FileNotFoundError, json.JSONDecodeError):
                misses += 1
                await asyncio.sleep(1)
                continue
            if reply["digest"] != digest:
                raise ValueError("model request mismatch")
            if reply.get("error"):
                raise RuntimeError("host model unavailable")
            if (
                reply.get("model") != self.model
                or not isinstance(reply.get("text"), str)
                or not reply["text"].strip()
            ):
                raise ValueError("invalid model response")
            return Completion(text=reply["text"], model=self.model, cost_usd=0.0)
        raise TimeoutError("host model deadline exceeded")
