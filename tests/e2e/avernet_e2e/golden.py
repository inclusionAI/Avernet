"""HTTP-only helpers for disposable cross-service Golden Journeys."""

from __future__ import annotations

import os
import struct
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
    with httpx.Client(base_url=base, timeout=90, trust_env=False) as client:

        def call(method, path, *, status=200, **kwargs):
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
        pending = set()

        def cleanup():
            for path in list(pending):
                if call("GET", path, headers=headers)["status"] not in TERMINAL:
                    call("POST", path + "/abort", headers=headers)
                    backend.wait_until(
                        lambda: terminal(path), timeout=120, desc="message cleanup"
                    )
                pending.remove(path)
            revoke()

        def terminal(path):
            row = call("GET", path, headers=headers)
            return row["status"] in TERMINAL, row

        registry.register("Golden pending messages", recorder.case_run_id, cleanup)
        try:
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
                pending.add(path)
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
                pending.remove(path)
                return result

            yield send, call, headers, bot_id
        finally:
            cleanup()


def marker_elf(marker):
    """Minimal Linux x86-64 executable: write marker to stdout, then exit(0).

    Uses only Linux syscalls, with no compiler, libc or network dependency.
    """
    payload = (marker + "\n").encode("ascii")
    entry = 0x400000 + 64 + 56
    # mov eax,1; mov edi,1; lea rsi,[rip+16]; mov edx,len; syscall;
    # mov eax,60; xor edi,edi; syscall
    code = bytes.fromhex("b801000000bf01000000488d3510000000ba")
    code += struct.pack("<I", len(payload))
    code += bytes.fromhex("0f05b83c00000031ff0f05")
    size = 120 + len(code) + len(payload)
    header = struct.pack(
        "<16sHHIQQQIHHHHHH",
        b"\x7fELF\x02\x01\x01" + bytes(9),
        2,
        62,
        1,
        entry,
        64,
        0,
        0,
        64,
        56,
        1,
        0,
        0,
        0,
    )
    segment = struct.pack("<IIQQQQQQ", 1, 5, 0, 0x400000, 0x400000, size, size, 4096)
    return header + segment + code + payload


def unique_marker():
    return "golden-" + uuid4().hex
