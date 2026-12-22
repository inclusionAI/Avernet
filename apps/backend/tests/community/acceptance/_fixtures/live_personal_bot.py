"""Helpers for acceptance tests that need a live personal bot.

These helpers intentionally use the public backend API instead of repository
seeding: route-B acceptance should exercise Backend -> BaaS device allocation
before module-specific assertions run.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

import httpx
import pytest


def fresh_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def assert_success(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get("success") is True, payload
    return payload


def wait_bot_ready(
    client: httpx.Client,
    bot_id: str,
    *,
    timeout_sec: int = 180,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        try:
            status_response = client.get(f"/api/bots/{bot_id}/status")
        except httpx.TransportError:
            # Uvicorn and the polling test can race at an HTTP keep-alive
            # boundary. A GET readiness probe is idempotent, so retry once
            # instead of letting a live server hiccup fail the acceptance run.
            status_response = client.get(f"/api/bots/{bot_id}/status")
        payload = assert_success(status_response)
        last = payload.get("data") or {}
        if last.get("is_ready") is True:
            return last
        assert last.get("bot_status") != "FAILED", last
        time.sleep(2)
    pytest.fail(f"bot {bot_id} did not become ready; last={last}")


def create_live_personal_bot(
    client: httpx.Client,
    *,
    user_id: str,
    bot_name_prefix: str,
    engine_type: str = "openclaw",
    bot_desc: str = "singlebox acceptance bot",
) -> dict[str, Any]:
    create_payload = assert_success(
        client.post(
            "/api/bots",
            json={
                "bot_name": fresh_id(bot_name_prefix),
                "bot_desc": bot_desc,
                "entity_id": user_id,
                "entity_type": "staff",
                "engine_type": engine_type,
                "bot_type": "personal",
            },
        )
    )
    bot = create_payload["data"]["bot"]
    ready = wait_bot_ready(client, bot["bot_id"])
    assert ready["device_provider"] == "baas", ready
    return bot
