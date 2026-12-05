import pytest

from avernet_e2e.marker import e2e_case


@pytest.fixture
def session(bot_path, api, track):
    collection = bot_path + "/sessions"
    item = api("POST", collection, 201, body={"title": "Initial title"})
    path = collection + "/" + item["session_id"]
    track("session", path)
    return collection, path, item["session_id"]


@e2e_case(
    id="BACKEND-SESSION-001",
    layer="simulator",
    suite="backend-sessions",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/sessions",
        "PATCH /openapi/v1/bots/{bot_id}/sessions/{session_id}",
        "GET /openapi/v1/bots/{bot_id}/sessions/{session_id}",
        "DELETE /openapi/v1/bots/{bot_id}/sessions/{session_id}",
    ],
    summary="Rename a live session and read back its stable identity and title",
)
def test_session_rename(session, api, sim_api, e2e_recorder):
    _, path, session_id = session
    api("PATCH", path, body={"title": "Reviewed"})
    row = api("GET", path)
    e2e_recorder.expect(
        "renamed session", (row["session_id"], row["title"]), (session_id, "Reviewed")
    )


@e2e_case(
    id="BACKEND-SESSION-002",
    layer="simulator",
    suite="backend-sessions",
    state="draft",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/sessions/{session_id}/favorite",
        "GET /openapi/v1/bots/{bot_id}/sessions/favorites",
        "DELETE /openapi/v1/bots/{bot_id}/sessions/{session_id}/favorite",
    ],
    summary="Favorite a session twice and verify removal from the favorites list",
)
def test_session_favorites(session, api, sim_api, e2e_recorder):
    collection, path, session_id = session
    api("PUT", path + "/favorite")
    api("PUT", path + "/favorite")
    rows = api("GET", collection + "/favorites")["items"]
    e2e_recorder.expect(
        "one favorite", [r["session_id"] for r in rows].count(session_id), 1
    )
    api("DELETE", path + "/favorite")
    rows = api("GET", collection + "/favorites")["items"]
    e2e_recorder.expect(
        "favorite removed", session_id in [r["session_id"] for r in rows], False
    )


@e2e_case(
    id="BACKEND-SESSION-003",
    suite="backend-sessions",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/sessions/{bot_id}",
        "POST /openapi/v1/bots/sessions/{bot_id}",
        "GET /openapi/v1/bots/sessions/{bot_id}/{session_id}",
        "PATCH /openapi/v1/bots/sessions/{bot_id}/{session_id}",
        "DELETE /openapi/v1/bots/sessions/{bot_id}/{session_id}",
        "GET /openapi/v1/bots/sessions/{bot_id}/{session_id}/messages",
        "DELETE /openapi/v1/bots/sessions/{bot_id}/{session_id}/messages",
        "GET /openapi/v1/bots/{bot_id}/sessions",
        "GET /openapi/v1/bots/{bot_id}/sessions/{session_id}/messages",
        "DELETE /openapi/v1/bots/{bot_id}/sessions/{session_id}/messages",
    ],
    summary="Create through the compatibility route, rename and clear the isolated session across both route families",
)
def test_legacy_session_roundtrip(bot_path, api, sim_api, track, e2e_recorder):
    modern = bot_path + "/sessions"
    old = "/openapi/v1/bots/sessions/" + bot_path.rsplit("/", 1)[1]
    session_id = api("POST", old, 201, body={"title": "Compatibility"})["session_id"]
    legacy = old + "/" + session_id
    current = modern + "/" + session_id
    track("session", legacy, read_path=current)
    title = "Renamed " + sim_api.run_id
    api("PATCH", legacy, body={"title": title})
    for path in (old, modern):
        items = api("GET", path)["items"]
        e2e_recorder.expect(
            "listed renamed session",
            [r["title"] for r in items if r["session_id"] == session_id],
            [title],
        )
    for path in (legacy, current):
        e2e_recorder.expect(
            "stable session", api("GET", path)["session_id"], session_id
        )
        api("DELETE", path + "/messages")
        e2e_recorder.expect(
            "empty message history", api("GET", path + "/messages")["items"], []
        )


@e2e_case(
    id="BACKEND-ATTACH-001",
    suite="backend-session-files",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/sessions/{session_id}/files/upload-intents",
        "POST /openapi/v1/bots/{bot_id}/sessions/{session_id}/files/upload-complete",
        "GET /openapi/v1/bots/{bot_id}/sessions/{session_id}/files",
        "GET /openapi/v1/bots/{bot_id}/sessions/{session_id}/files/{resource_id}/materialize-status",
        "GET /openapi/v1/bots/{bot_id}/sessions/{session_id}/files/{resource_id}/content",
        "DELETE /openapi/v1/bots/{bot_id}/sessions/{session_id}/files/{resource_id}",
    ],
    summary="Complete a single-part session upload and verify materialized bytes and owner-scoped removal",
)
def test_attachment_materialization(
    session, api, sim_api, track, binary_api, e2e_recorder
):
    import httpx

    base = session[1] + "/files"
    data = ("attachment " + sim_api.run_id).encode()
    name = "notes.txt"
    grant = api(
        "POST",
        base + "/upload-intents",
        201,
        body={"files": [{"filename": name, "size_bytes": len(data)}]},
    )["files"][0]
    rid = grant["resource_id"]
    path = base + "/" + rid
    track("attachment", path, read_path=path + "/materialize-status")
    e2e_recorder.expect("single transfer", grant["upload_type"].upper(), "SINGLE")
    with httpx.Client(timeout=60) as transport:
        upload = transport.request(
            grant["http_method"], grant["upload_url"], content=data
        )
    e2e_recorder.expect("accepted bytes", upload.is_success, True)
    api(
        "POST",
        base + "/upload-complete",
        body={"resource_id": rid, "transfer_id": grant["transfer_id"]},
    )

    def ready():
        row = api("GET", path + "/materialize-status")
        return row["status"].lower() in ("ready", "failed"), row

    row = sim_api.wait_until(ready, desc="attachment materialization")
    e2e_recorder.expect(
        "ready attachment",
        (row["display_name"], row["status"].lower()),
        (name, "ready"),
    )
    e2e_recorder.expect(
        "listed attachment",
        [r["resource_id"] for r in api("GET", base)["files"]],
        [rid],
    )
    result = binary_api.get(path + "/content", follow_redirects=True)
    e2e_recorder.expect(
        "original bytes", (result.status_code, result.content == data), (200, True)
    )


@e2e_case(
    id="BACKEND-TRACE-001",
    suite="backend-trace-discovery",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/logs/groups/{group_id}/traces",
        "GET /openapi/v1/bots/logs/tasks/{biz_scene}/{biz_task_id}/traces",
        "GET /openapi/v1/bots/logs/sessions/{session_key}/traces",
        "GET /openapi/v1/bots/logs/traces",
        "GET /openapi/v1/bots/logs/traces/{trace_id}",
        "GET /openapi/v1/bots/{bot_id}/chats",
        "GET /openapi/v1/bots/{bot_id}/chats/{trace_id}",
    ],
    summary="Resolve the same seeded trace across bot, group, business task and session indexes",
)
def test_trace_indexes(binary_api, baseline, e2e_recorder):
    from urllib.parse import quote

    tid = baseline("SIM_TEST_TRACE_ID")
    app_key = baseline("SIM_TEST_APP_API_KEY")

    def api(method, path, **query):
        response = binary_api.request(
            method, path, params=query, headers={"Authorization": "Bearer " + app_key}
        )
        assert response.status_code == 200, f"{method} {path}: HTTP {response.status_code}"
        return response.json()["data"]

    logs = "/openapi/v1/bots/logs"
    detail = api("GET", logs + "/traces/" + quote(tid, safe=""))
    bot = detail["bot_id"]
    chats = "/openapi/v1/bots/" + quote(bot, safe="") + "/chats"
    item = api("GET", chats + "/" + quote(tid, safe=""))
    e2e_recorder.expect(
        "same turn", (item["id"], item["session_key"]), (tid, detail["session_key"])
    )

    def segment(field):
        e2e_recorder.expect("indexed " + field, bool(detail[field]), True)
        return quote(detail[field], safe="")

    for path, query in (
        (logs + "/sessions/" + segment("session_key") + "/traces", {}),
        (logs + "/groups/" + segment("group_id") + "/traces", {}),
        (
            logs
            + "/tasks/"
            + segment("biz_scene")
            + "/"
            + segment("biz_task_id")
            + "/traces",
            {},
        ),
        (logs + "/traces", {"bot_id": bot}),
        (chats, {}),
    ):
        page = 1
        while True:
            rows = api("GET", path, page=page, limit=100, **query)
            ids = [r["id"] for r in rows["sessions"]]
            if tid in ids or not rows["has_more"]:
                break
            page += 1
        e2e_recorder.expect("index includes turn " + path, tid in ids, True)
