"""B5C1/B5C2/B5C5: real SSE completion, disconnect and session recovery."""

import json
import os
from time import monotonic

from avernet_e2e.marker import e2e_case

from . import test_openapi_runtime as runtime_support

bound_bot = runtime_support.bound_bot
runtime_key = runtime_support.runtime_key
TERMINAL_STATES = runtime_support.TERMINAL_STATES
wait_for_execution = runtime_support.wait_for_execution


def sse_events(response):
    """Parse complete SSE frames, ignoring comments and retaining multiline data."""
    event, data = "message", []
    for line in response.iter_lines():
        if not line:
            if data:
                yield event, json.loads("\n".join(data))
            event, data = "message", []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))


@e2e_case(
    id="BAAS-GOLDEN-STREAM-001",
    layer="simulator",
    suite="baas-stream-golden",
    state="ready",
    covers=[
        "POST /api/v1/api-keys/app",
        "POST /api/v1/api-keys/{api_key_prefix}/allowed-bots/grant",
        "PATCH /api/v1/api-keys/{api_key_prefix}/status",
        "GET /api/v1/api-keys/{api_key_prefix}",
        "POST /openapi/v1/messages/stream",
        "POST /openapi/v1/messages",
        "GET /openapi/v1/messages/{message_id}",
        "POST /openapi/v1/messages/{message_id}/abort",
        "GET /openapi/v1/sessions/{session_id}/messages",
    ],
    summary="Reconcile SSE delta/final output with persisted history, disconnect an active stream, and complete a new message in the same session",
)
def test_stream_disconnect_and_recovery(
    bound_bot, runtime_key, simulator_transport, resource_registry, e2e_recorder
):
    backend, bot_id = bound_bot
    call, issue = runtime_key
    key_path, headers = issue("app", "stream-" + e2e_recorder.case_run_id)
    call("POST", key_path + "/allowed-bots/grant", json={"bot_id": bot_id})
    stream_url = os.environ["SIM_BAAS_URL"].rstrip("/") + "/openapi/v1/messages/stream"

    def register_message(message_id):
        path = "/openapi/v1/messages/" + message_id

        def cleanup():
            row = call("GET", path, headers=headers)
            if row["status"] not in TERMINAL_STATES:
                call("POST", path + "/abort", headers=headers)

                def settled():
                    row = call("GET", path, headers=headers)
                    return row["status"] in TERMINAL_STATES, row

                backend.wait_until(settled, timeout=120, desc="stream message cleanup")

        # Messages have no public DELETE; terminal settlement precedes key/Bot cleanup.
        resource_registry.register("Golden stream message", message_id, cleanup)
        return path

    def stream(prompt, *, session_id=None, disconnect=False):
        body = {"bot_id": bot_id, "message": prompt, "metadata": {}}
        if session_id:
            body["metadata"]["session_id"] = session_id
        ready = None
        deltas = []
        final = None
        deadline = monotonic() + 120
        with simulator_transport.stream(
            "POST", stream_url, headers=headers, json=body
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].split(";")[0] == "text/event-stream"
            for event, payload in sse_events(response):
                assert monotonic() < deadline, "SSE did not complete within 120 seconds"
                if event == "ready":
                    assert ready is None
                    ready = payload
                    path = register_message(ready["message_id"])
                    assert ready["session_id"]
                elif event == "chat":
                    assert ready is not None, "ready must precede chat frames"
                    assert payload["runId"] == ready["message_id"]
                    assert payload["state"] not in {"error", "aborted", "rate_limit"}
                    if payload["state"] == "delta" and payload.get("deltaText"):
                        deltas.append(payload["deltaText"])
                        if disconnect:
                            current = call("GET", path, headers=headers)
                            e2e_recorder.expect(
                                "disconnect while message is active",
                                current["status"] not in TERMINAL_STATES,
                                True,
                            )
                            break  # Context manager closes the socket mid-stream.
                    if payload["state"] == "final":
                        final = "".join(
                            part["text"]
                            for part in payload["message"]["content"]
                            if part["type"] == "text"
                        )
                        break
                else:
                    assert event != "error", "SSE transport reported an error"
        assert ready is not None and deltas, (
            "must observe ready and real incremental output"
        )
        if disconnect:
            assert final is None
        else:
            assert final and "".join(deltas) == final
        return path, ready["session_id"], final

    prompt = "Reply only STREAM-COMPLETE."
    path, session_id, final = stream(prompt)
    result = wait_for_execution(backend, call, path, headers)
    e2e_recorder.expect(
        "SSE final matches persisted result", result["result"]["content"], final
    )
    e2e_recorder.expect(
        "SSE session matches persisted session", result["session_id"], session_id
    )

    def history_contains(prompt, answer):
        def poll():
            history = call(
                "GET",
                f"/openapi/v1/sessions/{session_id}/messages",
                headers=headers,
                params={"bot_id": bot_id},
            )
            assert history["session_id"] == session_id
            messages = history["messages"]
            user = any(
                row.get("role") == "user" and prompt in (row.get("content") or "")
                for row in messages
            )
            assistant = any(
                row.get("role") == "assistant" and answer in (row.get("content") or "")
                for row in messages
            )
            return user and assistant, user and assistant

        assert backend.wait_until(poll, timeout=30, desc="stream history readback")

    e2e_recorder.expect("positive stream output", final.strip(), "STREAM-COMPLETE")
    history_contains(prompt, final)
    disconnected, resumed_session, _ = stream(
        "Write 200 numbered short lines about counting, one line at a time.",
        session_id=session_id,
        disconnect=True,
    )
    e2e_recorder.expect(
        "disconnected stream reuses session", resumed_session, session_id
    )

    def disconnected_terminal():
        row = call("GET", disconnected, headers=headers)
        return row["status"] in TERMINAL_STATES, row

    settled = backend.wait_until(
        disconnected_terminal, timeout=120, desc="disconnected message terminal"
    )
    e2e_recorder.expect(
        "disconnected message keeps its session", settled["session_id"], session_id
    )
    e2e_recorder.expect(
        "disconnect reaches a legal terminal",
        settled["status"] in TERMINAL_STATES,
        True,
    )
    recovery_prompt = "Reply only STREAM-RECOVERED."
    accepted = call(
        "POST",
        "/openapi/v1/messages",
        headers=headers,
        json={
            "bot_id": bot_id,
            "message": recovery_prompt,
            "metadata": {"session_id": session_id},
        },
    )
    recovery_path = register_message(accepted["message_id"])
    recovered = wait_for_execution(backend, call, recovery_path, headers)
    e2e_recorder.expect("same-session recovery", recovered["session_id"], session_id)
    e2e_recorder.expect(
        "recovery output", recovered["result"]["content"].strip(), "STREAM-RECOVERED"
    )
    history_contains(recovery_prompt, recovered["result"]["content"])
