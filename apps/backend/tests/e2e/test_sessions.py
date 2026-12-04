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
