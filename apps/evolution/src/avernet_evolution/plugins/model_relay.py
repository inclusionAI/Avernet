"""Trusted host only. One bounded completion against a deployment-owned, quota-limited gateway."""

import json
import math
import os
import time
from decimal import Decimal

import httpx

from avernet_evolution.smoke_profiles import MODEL_CALLS

from .model_turn import Turn


class ModelRelay:
    def __init__(self, client, model, call_ceiling):
        if not model or not math.isfinite(call_ceiling) or call_ceiling <= 0:
            raise ValueError("a fixed model and positive per-request cost ceiling are required")
        self.client, self.model, self.call_ceiling = client, model, call_ceiling

    def authorize(self, claim):
        if claim["model"] != self.model or Decimal(str(self.call_ceiling)) * MODEL_CALLS > Decimal(
            str(claim["max_usd"])
        ):
            raise ValueError("model or run budget not admitted")

    def complete(self, turn: Turn, deadline: float, *, seed: int | None = None):
        timeout = min(30, deadline - time.time())
        if timeout <= 0:
            raise ValueError("model deadline exceeded")
        params = turn.model_dump() | {"model": self.model, "temperature": 0, "stream": False, "n": 1}
        if seed is not None:
            params["seed"] = seed
        with self.client.stream("POST", "/v1/chat/completions", json=params, timeout=timeout) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes(chunk_size=4096):
                if time.time() >= deadline or len(raw) + len(chunk) > 32768:
                    raise ValueError("invalid model response")
                raw.extend(chunk)
        data = json.loads(raw)
        [choice] = data["choices"]
        message = choice["message"]
        text = message["content"]
        if (
            data["model"] != self.model
            or choice["finish_reason"] != "stop"
            or message.get("tool_calls")
            or message.get("refusal")
            or message.get("role") != "assistant"
            or not isinstance(text, str)
            or not text.strip()
            or len(text.encode()) > 8192
        ):
            raise ValueError("incomplete model turn")
        return {
            "request": turn.digest(),
            "text": text,
            "model": self.model,
            "cost_ceiling": self.call_ceiling,
        }


def open_relay(stack, origin, verify, forbidden_origins, other_secrets):
    names = ("RSI_MODEL_ORIGIN", "RSI_MODEL_TOKEN", "RSI_MODEL_ID", "RSI_MODEL_CALL_MAX_USD")
    if not any(os.environ.get(n) for n in names):
        return None
    if not all(os.environ.get(n) for n in names):
        raise ValueError("incomplete RSI model relay configuration")
    url, token, model, ceiling = (os.environ[n] for n in names)
    url = origin(url)
    if (
        httpx.URL(url) in {httpx.URL(o) for o in forbidden_origins}
        or not token.strip()
        or token in other_secrets
    ):
        raise ValueError("model service requires a separate origin and credential")
    client = stack.enter_context(
        httpx.Client(
            base_url=url,
            verify=verify,
            trust_env=False,
            follow_redirects=False,
            headers={"Authorization": "Bearer " + token},
        )
    )
    return ModelRelay(client, model, float(ceiling))
