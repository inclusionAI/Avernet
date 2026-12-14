"""Reconcile the same BaaS turn with Backend history, including engine restart."""

from avernet_e2e.golden import message_runtime, unique_marker
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-CONVERSATION-001",
    suite="backend-conversation-golden",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/sessions",
        "GET /openapi/v1/bots/{bot_id}/sessions/{session_id}/messages",
        "GET /openapi/v1/bots/{bot_id}/sessions/{session_id}",
        "DELETE /openapi/v1/bots/{bot_id}/sessions/{session_id}",
        "POST /openapi/v1/bots/{bot_id}/engine/restart",
        "GET /openapi/v1/bots/{bot_id}/engine/status",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
    ],
    summary="Match prompt and exact assistant output across Backend and BaaS, retain file and history after restart, and complete a further turn",
)
def test_conversation_restart(
    golden_bot_path, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    bot_path = golden_bot_path
    sessions = []
    resources = bot_path + "/resources"
    filename = "conversation-" + sim_api.run_id + ".txt"
    marker = unique_marker()

    def track_session(sid):
        if sid in sessions:
            return
        sessions.append(sid)
        path = bot_path + "/sessions/" + sid

        def remove():
            status, _ = sim_api.request(
                "DELETE", path, query={"user_id": sim_api.staff_id}
            )
            assert status in (200, 404)
            api("GET", path, 404)

        resource_registry.register("session", sid, remove)

    def remove_file():
        status, _ = sim_api.request(
            "DELETE", resources, query={"user_id": sim_api.staff_id, "path": filename}
        )
        assert status in (200, 404)
        api("GET", resources + "/stat", 404, path=filename)

    sid = api("POST", bot_path + "/sessions", 201, body={"title": "Golden"})[
        "session_id"
    ]
    track_session(sid)
    response = binary_api.post(
        resources + "/upload",
        params={"path": filename},
        content=marker.encode(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 201
    resource_registry.register("workspace file", filename, remove_file)
    with message_runtime(sim_api, bot_path, resource_registry, e2e_recorder) as (
        send,
        call,
        headers,
        bot_id,
    ):

        def reconcile(prompt, sid=None):
            result = send(prompt, session_id=sid)
            actual_sid = result["session_id"]
            track_session(actual_sid)
            if sid:
                e2e_recorder.expect("requested session retained", actual_sid, sid)
            output = result["result"]["content"]
            path = bot_path + "/sessions/" + actual_sid
            e2e_recorder.expect(
                "Backend session identity",
                api("GET", path)["session_id"],
                actual_sid,
            )

            def visible():
                rows = api("GET", path + "/messages", page_size=100)["items"]
                matched = any(
                    r["role"] == "user" and prompt in r["content"] for r in rows
                )
                matched = matched and any(
                    r["role"] == "assistant" and r["content"] == output for r in rows
                )
                return matched, rows

            rows = sim_api.wait_until(visible, desc="Backend same-turn history")
            e2e_recorder.expect(
                "Backend messages belong to session",
                all(r["session_id"] == actual_sid for r in rows),
                True,
            )
            history = call(
                "GET",
                "/openapi/v1/sessions/" + actual_sid + "/messages",
                headers=headers,
                params={"bot_id": bot_id},
            )
            e2e_recorder.expect(
                "BaaS same turn prompt",
                any(
                    prompt in r["content"]
                    for r in history["messages"]
                    if r.get("content")
                ),
                True,
            )
            e2e_recorder.expect(
                "BaaS same turn output",
                any(r.get("content") == output for r in history["messages"]),
                True,
            )
            return actual_sid, output

        prompt = (
            f"Read workspace file {filename} and reply with only its exact content."
        )
        _, output = reconcile(prompt, sid)
        e2e_recorder.expect("actual file used", output.strip(), marker)
        fresh, _ = reconcile("Reply only NEW-" + sim_api.run_id)
        e2e_recorder.expect(
            "omitting session creates a new session", fresh != sid, True
        )
        restart_status, _ = sim_api.request(
            "POST", bot_path + "/engine/restart",
            query={"user_id": sim_api.staff_id}, body={"force": True}, timeout=180,
        )
        e2e_recorder.expect("forced process restart completed", restart_status, 200)

        def running():
            status, row = sim_api.request(
                "GET",
                bot_path + "/engine/status",
                query={"user_id": sim_api.staff_id},
            )
            if status in (502, 503, 504):
                return False, status
            assert status == 200
            return row["data"]["running"], row["data"]

        sim_api.wait_until(running, timeout=120, desc="restarted engine")
        e2e_recorder.expect(
            "file retained",
            api("GET", resources + "/preview", path=filename)["content"],
            marker,
        )
        rows = api("GET", bot_path + "/sessions/" + sid + "/messages", page_size=100)[
            "items"
        ]
        e2e_recorder.expect(
            "pre-restart reply retained",
            any(r["role"] == "assistant" and r["content"] == output for r in rows),
            True,
        )
        _, recovered = reconcile(
            prompt + " Do not use previous answers; read it again.", sid
        )
        e2e_recorder.expect("business recovered", recovered.strip(), marker)
