"""R1C4/R1C5: independently authenticated editor standing and warm revocation."""

import os

import yaml

from avernet_e2e.golden import unique_marker
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-AUTH-001",
    suite="backend-auth-golden",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/spaces/create",
        "POST /openapi/v1/bots/spaces/{space_id}/members",
        "GET /openapi/v1/bots/spaces/{space_id}/members",
        "DELETE /openapi/v1/bots/spaces/{space_id}/members/{member_user_id}",
        "DELETE /openapi/v1/bots/spaces/{space_id}",
        "PUT /openapi/v1/bots/{bot_id}/space",
        "POST /openapi/v1/bots/{bot_id}/editors",
        "GET /openapi/v1/bots/{bot_id}/editors",
        "DELETE /openapi/v1/bots/{bot_id}/editors/{editor_id}",
        "PUT /openapi/v1/bots/{bot_id}/config-manifest",
        "GET /openapi/v1/bots/{bot_id}/config-manifest",
        "DELETE /openapi/v1/bots/{bot_id}/config-manifest",
        "GET /openapi/v1/bots/{bot_id}/config-manifest/applies/{apply_id}",
        "GET /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "PUT /openapi/v1/bots/{bot_id}/identity/{file_type}",
    ],
    summary="An editor writes a private persona, outsiders are isolated and revocation immediately blocks the warmed writer",
)
def test_editor_warm_revocation(request, api, sim_api, resource_registry, e2e_recorder):
    editor_id = os.environ.get("SIM_OTHER_STAFF_ID", "002")
    outsider_id = os.environ.get("SIM_OUTSIDER_STAFF_ID", "003")
    assert len({sim_api.staff_id, editor_id, outsider_id}) == 3
    editor = sim_api.clone_as(staff_id=editor_id)
    outsider = sim_api.clone_as(staff_id=outsider_id)
    # Resolve lazily: Space -> member -> Bot -> editor must clean up LIFO.
    space_id, space = request.getfixturevalue("simulator_space")
    members = space + "/members"
    api("POST", members, 201, body={"member_user_id": editor_id})

    def remove_member():
        api("DELETE", members + "/" + editor_id)
        assert editor_id not in [r["user_id"] for r in api("GET", members)["items"]]

    resource_registry.register("Golden Space member", editor_id, remove_member)
    bot_path = request.getfixturevalue("golden_bot_path")
    api("PUT", bot_path + "/space", body={"space_id": str(space_id)})
    identity = bot_path + "/identity/SOUL"
    original = api("GET", identity)["content"]

    def restore_persona():
        api("PUT", identity, body={"content": original})
        assert api("GET", identity)["content"] == original

    resource_registry.register("Golden persona restoration", identity, restore_persona)
    manifest = bot_path + "/config-manifest"

    def clear_manifest():
        api("DELETE", manifest)
        assert api("GET", manifest)["document"] == ""

    resource_registry.register("Golden manifest", manifest, clear_manifest)
    editors = bot_path + "/editors"
    row = api("POST", editors, 201, body={"editor_user_id": editor_id, "role": "admin"})
    relation = f"{editors}/{row['id']}"

    def revoke():
        if any(r["id"] == row["id"] for r in api("GET", editors)["items"]):
            api("DELETE", relation)
        assert row["id"] not in [r["id"] for r in api("GET", editors)["items"]]

    resource_registry.register("Golden editor", str(row["id"]), revoke)

    e2e_recorder.expect(
        "persisted editor role",
        [(r["user_id"], r["role"]) for r in api("GET", editors)["items"]],
        [(editor_id, "admin")],
    )
    query = {"user_id": editor_id, "owner_id": sim_api.staff_id}
    marker = unique_marker()
    document = yaml.safe_dump(
        {
            "schema_version": 1,
            "manifest": {
                "identity": [{"type": "SOUL.md", "content": marker}],
            },
        }
    )
    # Manifest PUT is ADMIN without EDIT_LOCK; public /edit-lock supports only
    # service Bots. Do not use that route on this disposable personal Bot.
    status, result = editor.request(
        "PUT", manifest, query=query, body={"document": document}
    )
    apply = (result.get("data") or {}).get("apply") or {}

    def completed_apply():
        row = api("GET", manifest + "/applies/" + apply["apply_id"])
        return row["result"] != "RUNNING", row

    def settle_apply():
        sim_api.wait_until(completed_apply, timeout=180, desc="editor apply cleanup")

    if apply.get("apply_id"):
        resource_registry.register(
            "Golden editor apply", apply["apply_id"], settle_apply
        )
    e2e_recorder.expect("authorized editor writes", status, 200)
    e2e_recorder.expect("editor apply started", bool(apply.get("apply_id")), True)
    applied = sim_api.wait_until(
        completed_apply, timeout=180, desc="editor manifest delivery"
    )
    e2e_recorder.expect("editor apply succeeded", applied["result"], "SUCCEEDED")
    e2e_recorder.expect(
        "manifest persisted for addressed owner",
        api("GET", manifest)["document"],
        document,
    )
    e2e_recorder.expect(
        "owner sees editor bytes", api("GET", identity)["content"], marker
    )
    # Warm both the read and write authorization paths for the same login.
    status, result = editor.request("GET", identity, query=query)
    e2e_recorder.expect(
        "editor reads its bytes", (status, result["data"]["content"]), (200, marker)
    )
    for method in ("GET", "PUT"):
        status, denied = outsider.request(
            method,
            manifest,
            query={"user_id": outsider_id, "owner_id": sim_api.staff_id},
            body={"document": document} if method == "PUT" else None,
        )
        e2e_recorder.expect("outsider isolated " + method, status in (403, 404), True)
        e2e_recorder.expect("outsider receives no persona", denied.get("data"), None)
    revoke()
    # Space membership still permits MEMBER reads; manifest writes require ADMIN.
    # Do not misrepresent retained Space read access as a revocation failure.
    for attempt in range(2):
        status, denied = editor.request(
            "PUT", manifest, query=query, body={"document": document}
        )
        e2e_recorder.expect(
            f"warm writer revoked {attempt}", status in (403, 404), True
        )
        e2e_recorder.expect("revoked response has no data", denied.get("data"), None)
        e2e_recorder.expect(
            "denied writes preserve bytes", api("GET", identity)["content"], marker
        )
