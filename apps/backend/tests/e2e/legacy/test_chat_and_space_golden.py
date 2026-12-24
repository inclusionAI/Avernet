"""Legacy R6C4 chat execution and R8C2 space/resource projection Golden Journeys."""

from avernet_e2e.golden import message_runtime, unique_marker
from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.bot_support import checked, rejected

E = "/api/v1/expert-chats"
R = "/api/resources"
TASK_SPACES = "/api/v1/collaboration/tasks/spaces"


@e2e_case(
    id="BACKEND-LEGACY-CHAT-GOLDEN-001",
    suite="backend-legacy-chat-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /api/v1/expert-chats",
        "GET /api/v1/expert-chats",
        "DELETE /api/v1/expert-chats/{bot_id}/{owner_id}",
        "POST /api/v1/expert-chats/{bot_id}/{owner_id}/sessions",
        "GET /api/v1/expert-chats/{bot_id}/{owner_id}/sessions",
        "POST /api/v1/expert-chats/{bot_id}/{owner_id}/sessions/connect",
        "DELETE /api/v1/expert-chats/{bot_id}/{owner_id}/sessions",
        "GET /api/resources/files/download",
        "GET /api/resources/files/preview",
        "DELETE /api/resources/files",
    ],
    summary="Create a Legacy session, drive a running Bot to write a marker file, reconcile Legacy session/history and container bytes, and verify 404 cleanup",
)
def test_legacy_chat_file_roundtrip(
    golden_bot_path,
    api,
    legacy_api,
    legacy_binary_api,
    sim_api,
    resource_registry,
    e2e_recorder,
):
    bot_id = golden_bot_path.rsplit("/", 1)[1]
    owner = sim_api.staff_id
    chat_root = f"{E}/{bot_id}/{owner}"
    files_root = R + "/files"
    locator = {"bot_id": bot_id, "owner_id": owner, "engine_type": "openclaw"}
    filename = f"legacy-chat-{sim_api.run_id}.txt"
    marker = unique_marker()

    def call(method, path, **kwargs):
        return checked(legacy_api(method, path, **kwargs))

    def remove_chat():
        items = call("GET", E)["items"]
        if any(row["bot_id"] == bot_id for row in items):
            call("DELETE", chat_root)
        assert bot_id not in [row["bot_id"] for row in call("GET", E)["items"]]
        status, missing = legacy_api("DELETE", chat_root)
        assert status == 200
        assert missing.get("success") is True or missing.get("error_code") == 404
        assert bot_id not in [row["bot_id"] for row in call("GET", E)["items"]]

    resource_registry.register("legacy expert chat", bot_id, remove_chat)
    added = call("POST", E, body={"bot_id": bot_id, "owner_id": owner})
    assert added["bot_id"] == bot_id
    assert bot_id in [row["bot_id"] for row in call("GET", E)["items"]]

    created = call("POST", chat_root + "/sessions")
    session_key = created["session_key"]
    assert created["is_new"] is True and isinstance(session_key, str) and session_key

    session_removed = False

    def remove_session():
        nonlocal session_removed
        if session_removed:
            api("GET", golden_bot_path + "/sessions/" + session_key, 404)
            return
        rows = call("GET", chat_root + "/sessions", query={"session_key": session_key})[
            "items"
        ]
        if any(row["id"] == session_key for row in rows):
            call("DELETE", chat_root + "/sessions", query={"session_key": session_key})
        assert (
            call("GET", chat_root + "/sessions", query={"session_key": session_key})[
                "items"
            ]
            == []
        )
        status, missing = legacy_api(
            "POST", chat_root + "/sessions/connect", body={"session_key": session_key}
        )
        assert status == 200
        rejected(missing, 404)
        api("GET", golden_bot_path + "/sessions/" + session_key, 404)
        session_removed = True

    resource_registry.register("legacy chat session", session_key, remove_session)
    connected = call(
        "POST", chat_root + "/sessions/connect", body={"session_key": session_key}
    )
    e2e_recorder.expect(
        "reused legacy session",
        (connected["session_key"], connected["is_new"]),
        (session_key, False),
    )

    file_query = {**locator, "path": filename}

    def remove_file():
        if (
            legacy_binary_api.get(
                files_root + "/download", params=file_query
            ).status_code
            == 200
        ):
            deleted = legacy_binary_api.delete(files_root, params=file_query)
            assert deleted.status_code == 200 and deleted.json()["success"] is True
        assert (
            legacy_binary_api.get(
                files_root + "/download", params=file_query
            ).status_code
            == 404
        )
        assert (
            legacy_binary_api.get(
                files_root + "/preview", params=file_query
            ).status_code
            == 404
        )

    # Register before execution so even a partial Bot write is cleaned up.
    resource_registry.register("legacy chat workspace file", filename, remove_file)

    prompt = (
        f"Write exact text {marker} to workspace file {filename} "
        f"(creating or overwriting it with only that text), then reply with only {marker}."
    )
    with message_runtime(sim_api, golden_bot_path, resource_registry, e2e_recorder) as (
        send,
        baas_call,
        headers,
        baas_bot_id,
    ):
        result = send(prompt, session_id=session_key)
        actual_sid = result["session_id"]
        e2e_recorder.expect(
            "legacy session retained across turn", actual_sid, session_key
        )
        output = result["result"]["content"]
        e2e_recorder.expect("assistant reply contains marker", marker in output, True)

        def container_file_ready():
            response = legacy_binary_api.get(
                files_root + "/download", params=file_query
            )
            if response.status_code in (404, 502, 503, 504):
                return False, response.status_code
            assert response.status_code == 200, (
                f"legacy download HTTP {response.status_code}"
            )
            return response.content.decode("utf-8").strip() == marker, response.content

        raw_bytes = sim_api.wait_until(
            container_file_ready, timeout=60, desc="legacy container file bytes"
        )
        preview = legacy_binary_api.get(files_root + "/preview", params=file_query)
        assert preview.status_code == 200
        preview_text = preview.json()["data"]["content"]
        e2e_recorder.expect(
            "legacy download and preview bytes match marker",
            (
                raw_bytes.decode("utf-8").strip(),
                preview_text.encode("utf-8") == raw_bytes,
            ),
            (marker, True),
        )

        legacy_rows = call(
            "GET", chat_root + "/sessions", query={"session_key": session_key}
        )["items"]
        e2e_recorder.expect(
            "legacy session projection retained",
            [row["id"] for row in legacy_rows],
            [session_key],
        )

        session_messages_path = (
            golden_bot_path + "/sessions/" + session_key + "/messages"
        )

        def history_visible():
            rows = api("GET", session_messages_path, page_size=100)["items"]
            has_prompt = any(
                row["role"] == "user" and prompt in row["content"] for row in rows
            )
            has_reply = any(
                row["role"] == "assistant" and row["content"] == output for row in rows
            )
            return has_prompt and has_reply, rows

        rows = sim_api.wait_until(
            history_visible, desc="Backend session history for legacy session"
        )
        e2e_recorder.expect(
            "Backend messages belong to legacy session",
            all(row["session_id"] == session_key for row in rows),
            True,
        )
        baas_history = baas_call(
            "GET",
            "/openapi/v1/sessions/" + session_key + "/messages",
            headers=headers,
            params={"bot_id": baas_bot_id},
        )
        e2e_recorder.expect(
            "BaaS same turn prompt",
            any(
                prompt in row["content"]
                for row in baas_history["messages"]
                if row.get("content")
            ),
            True,
        )
        e2e_recorder.expect(
            "BaaS same turn output",
            any(row.get("content") == output for row in baas_history["messages"]),
            True,
        )

    remove_file()
    remove_session()
    remove_chat()


@e2e_case(
    id="BACKEND-LEGACY-SPACE-GOLDEN-001",
    suite="backend-legacy-space-golden",
    layer="simulator",
    state="ready",
    covers=[
        "GET /api/v1/collaboration/tasks/spaces",
        "GET /api/bots/{bot_id}",
        "POST /api/resources/folder",
        "POST /api/resources/file",
        "GET /api/resources",
        "GET /api/resources/{}",
        "GET /api/resources/{}/download",
        "GET /api/resources/{}/preview",
        "DELETE /api/resources/{}",
        "GET /api/resources/files",
        "GET /api/resources/files/download",
        "GET /api/resources/files/preview",
        "GET /api/resources/files/search",
    ],
    summary="Project a team Space through Legacy routes, write Legacy folder/file assets to a Space-bound running Bot, reconcile cross-route runtime bytes, and verify 404 cleanup",
)
def test_legacy_space_resource_projection(
    request,
    api,
    binary_api,
    legacy_api,
    legacy_binary_api,
    sim_api,
    resource_registry,
    e2e_recorder,
):
    # Resolve lazily so LIFO cleanup deletes Bot assets and Bot before the Space.
    space_id, _ = request.getfixturevalue("simulator_space")
    keyword = "E2E-" + sim_api.run_id
    status, space_page = legacy_api(
        "GET",
        TASK_SPACES,
        query={"space_type": "TEAM", "keyword": keyword, "page_size": 50},
    )
    assert status == 200 and space_page["code"] == 200000
    matched_spaces = [
        row
        for row in space_page["data"]["items"]
        if str(row["space_id"]) == str(space_id)
    ]
    e2e_recorder.expect(
        "legacy space projection matches created team space",
        [(str(row["space_id"]), row["space_type"]) for row in matched_spaces],
        [(str(space_id), "TEAM")],
    )

    outsider = sim_api.clone_as(staff_id="outsider-" + sim_api.run_id)
    out_status, out_spaces = outsider.request(
        "GET",
        TASK_SPACES,
        query={
            "user_id": outsider.staff_id,
            "space_type": "TEAM",
            "keyword": keyword,
            "page_size": 50,
        },
    )
    assert out_status == 200 and out_spaces["code"] == 200000
    e2e_recorder.expect(
        "outsider cannot observe private team space",
        any(
            str(row["space_id"]) == str(space_id) for row in out_spaces["data"]["items"]
        ),
        False,
    )

    bot_path = request.getfixturevalue("golden_bot_path")
    bot_id = bot_path.rsplit("/", 1)[1]
    owner = sim_api.staff_id
    assigned = api("PUT", bot_path + "/space", body={"space_id": str(space_id)})
    e2e_recorder.expect(
        "bot bound to team space",
        (assigned["bot_id"], str(assigned["space_id"]), assigned["changed"]),
        (bot_id, str(space_id), True),
    )
    legacy_bot = checked(
        legacy_api("GET", "/api/bots/" + bot_id, query={"owner_id": owner})
    )
    e2e_recorder.expect(
        "legacy bot detail projects space binding",
        str(legacy_bot.get("space_id")),
        str(space_id),
    )

    query = {"bot_id": bot_id, "entity_id": owner, "engine_type": "openclaw"}
    locator = {"bot_id": bot_id, "owner_id": owner, "engine_type": "openclaw"}
    folder_name = "legacy-space-" + sim_api.run_id
    filename = "asset.txt"
    device_path = f"data/{folder_name}/{filename}"
    marker = unique_marker()
    content = f"Legacy R8C2 marker 中文 {marker}\n".encode("utf-8")

    def resource_req(method, path, expected_status=200, **kwargs):
        response = legacy_binary_api.request(
            method, path, params={**query, **kwargs.pop("query", {})}, **kwargs
        )
        assert response.status_code == expected_status, (
            f"{method} {path}: expected {expected_status}, got {response.status_code}"
        )
        return response

    def physically_absent(is_folder):
        if is_folder:
            response = legacy_binary_api.get(
                R + "/files", params={**locator, "path": "data"}
            )
            assert response.status_code == 200
            return folder_name not in {
                entry["name"] for entry in response.json()["items"]
            }, "folder"
        response = legacy_binary_api.get(
            R + "/files/download", params={**locator, "path": device_path}
        )
        assert response.status_code in (200, 404)
        return response.status_code == 404, response.status_code

    def track_resource(item, *, is_folder=False):
        path = R + "/" + item["id"]

        def remove():
            detail = legacy_binary_api.get(path, params=query)
            if (
                detail.status_code == 200
                and detail.json()["data"]["status"] != "deleted"
            ):
                deleted = resource_req("DELETE", path)
                assert deleted.json()["success"] is True
            detail = legacy_binary_api.get(path, params=query)
            assert detail.status_code == 404 or (
                detail.status_code == 200
                and detail.json()["data"]["status"] == "deleted"
            )
            rows = resource_req("GET", R).json()["data"]
            assert item["id"] not in [row["id"] for row in rows]
            sim_api.wait_until(
                lambda: physically_absent(is_folder),
                timeout=30,
                interval=1,
                desc="legacy resource container cleanup",
            )

        resource_registry.register(
            "legacy folder resource" if is_folder else "legacy file resource",
            item["id"],
            remove,
        )
        return path, remove

    folder = resource_req("POST", R + "/folder", data={"path": folder_name}).json()[
        "data"
    ]
    folder_path, remove_folder = track_resource(folder, is_folder=True)

    uploaded = resource_req(
        "POST",
        R + "/file",
        query={"parent_path": folder_name},
        files={"files": (filename, content, "text/plain")},
    ).json()
    assert uploaded["success"] is True and uploaded["total"] == 1
    file_item = uploaded["data"][0]
    file_path, remove_file = track_resource(file_item, is_folder=False)
    assert file_item["path"] == f"{folder_name}/{filename}"

    # Verify Legacy DB metadata, Legacy ID bytes, Legacy container filesystem,
    # and independent OpenAPI runtime readback all reconcile to the exact bytes.
    assert resource_req("GET", file_path).json()["data"]["id"] == file_item["id"]
    assert file_item["id"] in [
        row["id"] for row in resource_req("GET", R).json()["data"]
    ]
    e2e_recorder.expect(
        "legacy ID download bytes",
        resource_req("GET", file_path + "/download").content == content,
        True,
    )
    legacy_preview = resource_req("GET", file_path + "/preview").json()["data"]
    assert legacy_preview["content"].encode("utf-8") == content and legacy_preview[
        "size"
    ] == len(content)

    device_download = legacy_binary_api.get(
        R + "/files/download", params={**locator, "path": device_path}
    )
    assert device_download.status_code == 200 and device_download.content == content
    device_preview = legacy_binary_api.get(
        R + "/files/preview", params={**locator, "path": device_path}
    )
    assert (
        device_preview.status_code == 200
        and device_preview.json()["data"]["content"].encode("utf-8") == content
    )
    device_dir = legacy_binary_api.get(
        R + "/files", params={**locator, "path": "data/" + folder_name}
    )
    assert device_dir.status_code == 200
    assert filename in [row["name"] for row in device_dir.json()["items"]]
    device_search = legacy_binary_api.get(
        R + "/files/search",
        params={**locator, "path": "data/" + folder_name, "keyword": "asset"},
    )
    assert device_search.status_code == 200 and device_path in str(device_search.json())

    # Cross-route runtime readback through OpenAPI v1 resources against the same container.
    e2e_recorder.expect(
        "cross-route runtime stat size",
        api("GET", bot_path + "/resources/stat", path=device_path)["size"],
        len(content),
    )
    openapi_download = binary_api.get(
        bot_path + "/resources/download", params={"path": device_path}
    )
    e2e_recorder.expect(
        "cross-route runtime bytes match legacy write",
        (openapi_download.status_code, openapi_download.content == content),
        (200, True),
    )

    out_detail, _ = outsider.request(
        "GET", file_path, query={**query, "user_id": outsider.staff_id}
    )
    assert out_detail in (403, 404)
    out_preview, _ = outsider.request(
        "GET", R + "/files/preview", query={**locator, "path": device_path}
    )
    e2e_recorder.expect("outsider denied container file preview", out_preview, 403)

    # Explicit cleanup and 404 verification across both Legacy and OpenAPI routes.
    remove_file()
    for suffix in ("", "/download", "/preview"):
        resource_req("GET", file_path + suffix, 404)
    assert (
        legacy_binary_api.get(
            R + "/files/download", params={**locator, "path": device_path}
        ).status_code
        == 404
    )
    api("GET", bot_path + "/resources/stat", 404, path=device_path)
    remove_folder()
    assert folder_path.rsplit("/", 1)[1] not in [
        row["id"] for row in resource_req("GET", R).json()["data"]
    ]
