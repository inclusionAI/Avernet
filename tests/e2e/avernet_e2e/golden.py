"""HTTP-only helpers for disposable cross-service Golden Journeys."""

from __future__ import annotations

import os
from contextlib import contextmanager
from uuid import uuid4

import httpx
import pytest

TERMINAL = {"COMPLETED", "FAILED", "TIME_OUT", "ABORTED"}


@contextmanager
def message_runtime(backend, bot_path, registry, recorder):
    """Own one app key and all pending messages; never persist credentials."""
    base = os.environ.get("SIM_BAAS_URL", "").strip().rstrip("/")
    if not base:
        recorder.mark_not_run("SIM_BAAS_URL is required for cross-service execution")
        pytest.skip("SIM_BAAS_URL is required")

    def call(method, path, *, status=200, **kwargs):
        with httpx.Client(base_url=base, timeout=90, trust_env=False) as client:
            response = client.request(method, path, **kwargs)
        assert response.status_code == status, f"BaaS HTTP {response.status_code}"
        envelope = response.json()
        assert envelope["code"] == 0, "BaaS returned a business error"
        return envelope["data"]

    key = call(
        "POST",
        "/api/v1/api-keys/app",
        json={
            "app_id": "e2e-" + recorder.case_run_id,
            "key_name": "golden",
        },
    )
    key_path = "/api/v1/api-keys/" + key["api_key_prefix"]
    headers = {"Authorization": "Bearer " + key["api_key"]}
    revoked = False

    def revoke():
        nonlocal revoked
        if not revoked:
            call("PATCH", key_path + "/status", json={"action": "revoke"})
            assert call("GET", key_path)["status"] == "REVOKED"
            revoked = True

    registry.register("Golden app key", key["api_key_prefix"], revoke)

    def cleanup_message(path):
        if call("GET", path, headers=headers)["status"] not in TERMINAL:
            call("POST", path + "/abort", headers=headers)
            backend.wait_until(
                lambda: terminal(path), timeout=120, desc="message cleanup"
            )

    def terminal(path):
        row = call("GET", path, headers=headers)
        return row["status"] in TERMINAL, row

    bot_id = bot_path.rsplit("/", 1)[1] + ":" + backend.staff_id
    call("POST", key_path + "/allowed-bots/grant", json={"bot_id": bot_id})

    def send(prompt, *, session_id=None):
        metadata = {"session_id": session_id} if session_id else {}
        accepted = call(
            "POST",
            "/openapi/v1/messages",
            headers=headers,
            json={"bot_id": bot_id, "message": prompt, "metadata": metadata},
        )
        path = "/openapi/v1/messages/" + accepted["message_id"]
        registry.register("Golden message", path, lambda: cleanup_message(path))
        result = backend.wait_until(
            lambda: terminal(path),
            timeout=180,
            desc="Golden message completion",
        )
        recorder.expect("execution completed", result["status"], "COMPLETED")
        recorder.expect(
            "message identity", result["message_id"], accepted["message_id"]
        )
        assert result["session_id"] and result["result"]["content"]
        return result

    yield send, call, headers, bot_id


def unique_marker():
    return "golden-" + uuid4().hex
