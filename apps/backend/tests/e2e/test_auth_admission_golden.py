"""R1C1: admission and authorization boundaries verified against real container state."""

from __future__ import annotations

import io
import os
import zipfile
from urllib.parse import urlsplit

import httpx
from avernet_e2e.golden import unique_marker
from avernet_e2e.marker import e2e_case


def _binary_client_as(sim_api, registry, *, staff_id: str) -> httpx.Client:
    """Create an isolated httpx client authenticated as another Simulator user."""
    client = httpx.Client(
        base_url=sim_api.gateway_url,
        headers={"Origin": sim_api.referer_url, "Referer": sim_api.referer_url},
        timeout=60,
    )

    def close() -> None:
        client.close()
        assert client.is_closed

    registry.register(f"binary HTTP transport ({staff_id})", sim_api.gateway_url, close)
    login = client.get(
        sim_api.referer_url + "/_dev/login",
        params={
            "next": str(urlsplit(sim_api.referer_url).port or 12009),
            "staff_id": staff_id,
            "nick_name": f"sim_{staff_id}",
        },
        follow_redirects=True,
    )
    login.raise_for_status()
    return client


def _wait_engine_running(sim_api, bot_path: str) -> str:
    """Poll until the Bot's downstream engine container reports running."""

    def _running() -> tuple[bool, object]:
        status, envelope = sim_api.request(
            "GET",
            bot_path + "/engine/status",
            query={"user_id": sim_api.staff_id},
        )
        if status in (502, 503, 504):
            return False, status
        assert status == 200, f"engine status HTTP {status}"
        data = envelope["data"]
        return bool(data["running"]), data["engine"]

    return str(sim_api.wait_until(_running, desc="admission target engine running"))


def _upload_inactive_skill(
    bot_path: str,
    skill_name: str,
    *,
    run_id: str,
    api,
    binary_api,
    sim_api,
    resource_registry,
) -> tuple[str, str]:
    """Upload a disposable inactive Local Skill and register LIFO cleanup."""
    document = (
        f"---\nname: {skill_name}\ndescription: Admission guard probe\n---\n"
        f"Admission probe receipt: {run_id}\n"
    ).encode()
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("SKILL.md", document)
    uploaded = binary_api.post(
        bot_path + "/skills",
        content=package.getvalue(),
        headers={"Content-Type": "application/zip"},
    )
    assert uploaded.status_code == 201, f"Skill upload HTTP {uploaded.status_code}"
    skill_id = uploaded.json()["data"]["skill"]["skill_id"]
    skill_path = f"{bot_path}/skills/{skill_id}"

    def remove_skill() -> None:
        status, envelope = sim_api.request(
            "GET", skill_path, query={"user_id": sim_api.staff_id}
        )
        if status == 404:
            return
        assert status == 200, f"skill cleanup readback HTTP {status}"
        if envelope["data"]["active"]:
            api("POST", skill_path + "/deactivate")
        api("DELETE", skill_path)
        api("GET", skill_path, 404)

    resource_registry.register("admission local Skill", skill_id, remove_skill)
    return skill_id, skill_path


def _register_file_cleanup(
    resources: str,
    file_path: str,
    *,
    api,
    binary_api,
    resource_registry,
) -> None:
    """Register idempotent workspace file deletion with 404 stat/download readback."""

    def remove_file() -> None:
        response = binary_api.delete(resources, params={"path": file_path})
        assert response.status_code in (200, 404), (
            f"file cleanup HTTP {response.status_code}"
        )
        api("GET", resources + "/stat", 404, path=file_path)
        assert (
            binary_api.get(
                resources + "/download", params={"path": file_path}
            ).status_code
            == 404
        )

    resource_registry.register("admission workspace file", file_path, remove_file)


@e2e_case(
    id="BACKEND-GOLDEN-AUTH-ADMISSION-001",
    suite="backend-auth-admission-golden",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/engine/status",
        "POST /openapi/v1/bots/{bot_id}/resources/mkdir",
        "POST /openapi/v1/bots/{bot_id}/resources/upload",
        "GET /openapi/v1/bots/{bot_id}/resources/stat",
        "GET /openapi/v1/bots/{bot_id}/resources/download",
        "DELETE /openapi/v1/bots/{bot_id}/resources",
        "GET /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "PUT /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "POST /openapi/v1/bots/{bot_id}/skills",
        "GET /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "POST /openapi/v1/bots/{bot_id}/skills/{skill_id}/activate",
        "DELETE /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets",
        "GET /openapi/v1/bots/{bot_id}/skill-sets",
        "POST /openapi/v1/bots/{bot_id}/sessions",
        "GET /openapi/v1/bots/{bot_id}/sessions",
    ],
    summary="Reject spoofed user_id (403) and unrelated outsider (masked 404) writes against a running Bot, then prove zero container mutations and intact owner state",
)
def test_spoofed_and_outsider_write_admission(
    golden_bot_path, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    outsider_id = os.environ.get("SIM_OUTSIDER_STAFF_ID", "003")
    assert outsider_id != sim_api.staff_id
    outsider = sim_api.clone_as(staff_id=outsider_id)
    outsider_binary = _binary_client_as(
        sim_api, resource_registry, staff_id=outsider_id
    )

    bot_path = golden_bot_path
    e2e_recorder.expect(
        "target Bot engine running",
        _wait_engine_running(sim_api, bot_path),
        "openclaw",
    )

    # Establish owner baseline state directly on the running container.
    resources = bot_path + "/resources"
    baseline_file = f"admission-base-{sim_api.run_id}.txt"
    baseline_bytes = unique_marker().encode()
    _register_file_cleanup(
        resources,
        baseline_file,
        api=api,
        binary_api=binary_api,
        resource_registry=resource_registry,
    )
    uploaded = binary_api.post(
        resources + "/upload",
        params={"path": baseline_file},
        content=baseline_bytes,
        headers={"Content-Type": "application/octet-stream"},
    )
    e2e_recorder.expect("owner baseline upload", uploaded.status_code, 201)
    e2e_recorder.expect(
        "owner baseline bytes on container",
        binary_api.get(resources + "/download", params={"path": baseline_file}).content
        == baseline_bytes,
        True,
    )

    identity = bot_path + "/identity/SOUL"
    original_soul = api("GET", identity)["content"]

    def restore_soul() -> None:
        api("PUT", identity, body={"content": original_soul})
        assert api("GET", identity)["content"] == original_soul

    resource_registry.register("admission persona restore", identity, restore_soul)
    baseline_soul = unique_marker()
    api("PUT", identity, body={"content": baseline_soul})
    e2e_recorder.expect(
        "owner baseline persona persisted",
        api("GET", identity)["content"],
        baseline_soul,
    )

    skill_name = "adm-" + sim_api.run_id.lower()
    skill_id, skill_path = _upload_inactive_skill(
        bot_path,
        skill_name,
        run_id=sim_api.run_id,
        api=api,
        binary_api=binary_api,
        sim_api=sim_api,
        resource_registry=resource_registry,
    )
    active_skill_file = f"skills/{skill_name}/SKILL.md"
    e2e_recorder.expect(
        "baseline skill inactive before admission probes",
        (
            api("GET", skill_path)["active"],
            binary_api.get(
                resources + "/download", params={"path": active_skill_file}
            ).status_code,
        ),
        (False, 404),
    )

    sessions_before = {
        row["session_id"] for row in api("GET", bot_path + "/sessions")["items"]
    }
    sets_before = {row["name"] for row in api("GET", bot_path + "/skill-sets")}

    # Vector A: Authenticated outsider spoofing user_id=<owner> -> 403 UserIdMismatchError.
    spoof_query = {"user_id": sim_api.staff_id}
    spoof_dir = f"spoof-dir-{sim_api.run_id}"
    spoof_file = f"spoof-file-{sim_api.run_id}.txt"
    spoof_set = f"spoof-set-{sim_api.run_id}"
    spoof_session = f"spoof-session-{sim_api.run_id}"

    for label, method, route, query, body in (
        (
            "spoof mkdir",
            "POST",
            resources + "/mkdir",
            {**spoof_query, "path": spoof_dir},
            None,
        ),
        (
            "spoof delete baseline",
            "DELETE",
            resources,
            {**spoof_query, "path": baseline_file},
            None,
        ),
        (
            "spoof persona write",
            "PUT",
            identity,
            spoof_query,
            {"content": "spoof-" + sim_api.run_id},
        ),
        ("spoof skill activate", "POST", skill_path + "/activate", spoof_query, None),
        (
            "spoof skill-set create",
            "POST",
            bot_path + "/skill-sets",
            spoof_query,
            {"name": spoof_set},
        ),
        (
            "spoof session create",
            "POST",
            bot_path + "/sessions",
            spoof_query,
            {"title": spoof_session},
        ),
    ):
        status, envelope = outsider.request(method, route, query=query, body=body)
        e2e_recorder.expect(
            label + " rejected 403",
            (status, envelope.get("code"), envelope.get("data")),
            (403, 403000, None),
        )

    spoof_upload = outsider_binary.post(
        resources + "/upload",
        params={**spoof_query, "path": spoof_file},
        content=b"spoofed payload",
        headers={"Content-Type": "application/octet-stream"},
    )
    spoof_upload_body = spoof_upload.json()
    e2e_recorder.expect(
        "spoof upload rejected 403",
        (
            spoof_upload.status_code,
            spoof_upload_body.get("code"),
            spoof_upload_body.get("data"),
        ),
        (403, 403000, None),
    )

    # Vector B: Unrelated outsider addressing owner's Bot -> masked 404 BotAccessRefusedError.
    outsider_query = {"user_id": outsider_id, "owner_id": sim_api.staff_id}
    outsider_dir = f"outsider-dir-{sim_api.run_id}"
    outsider_file = f"outsider-file-{sim_api.run_id}.txt"
    outsider_set = f"outsider-set-{sim_api.run_id}"
    outsider_session = f"outsider-session-{sim_api.run_id}"

    for label, method, route, query, body in (
        (
            "outsider mkdir",
            "POST",
            resources + "/mkdir",
            {**outsider_query, "path": outsider_dir},
            None,
        ),
        (
            "outsider delete baseline",
            "DELETE",
            resources,
            {**outsider_query, "path": baseline_file},
            None,
        ),
        (
            "outsider persona write",
            "PUT",
            identity,
            outsider_query,
            {"content": "outsider-" + sim_api.run_id},
        ),
        (
            "outsider skill activate",
            "POST",
            skill_path + "/activate",
            outsider_query,
            None,
        ),
        (
            "outsider skill-set create",
            "POST",
            bot_path + "/skill-sets",
            outsider_query,
            {"name": outsider_set},
        ),
        (
            "outsider session create",
            "POST",
            bot_path + "/sessions",
            outsider_query,
            {"title": outsider_session},
        ),
    ):
        status, envelope = outsider.request(method, route, query=query, body=body)
        e2e_recorder.expect(
            label + " masked 404",
            (status, envelope.get("code"), envelope.get("data")),
            (404, 404000, None),
        )

    outsider_upload = outsider_binary.post(
        resources + "/upload",
        params={**outsider_query, "path": outsider_file},
        content=b"outsider payload",
        headers={"Content-Type": "application/octet-stream"},
    )
    outsider_upload_body = outsider_upload.json()
    e2e_recorder.expect(
        "outsider upload masked 404",
        (
            outsider_upload.status_code,
            outsider_upload_body.get("code"),
            outsider_upload_body.get("data"),
        ),
        (404, 404000, None),
    )

    # D2/D3 penetration readback: verify zero dirty container artifacts & intact owner state.
    for rejected_path in (spoof_dir, spoof_file, outsider_dir, outsider_file):
        api("GET", resources + "/stat", 404, path=rejected_path)
    for rejected_file in (spoof_file, outsider_file):
        e2e_recorder.expect(
            f"container absent {rejected_file}",
            binary_api.get(
                resources + "/download", params={"path": rejected_file}
            ).status_code,
            404,
        )

    e2e_recorder.expect(
        "owner baseline file size intact",
        api("GET", resources + "/stat", path=baseline_file)["size"],
        len(baseline_bytes),
    )
    e2e_recorder.expect(
        "owner baseline file bytes intact on container",
        binary_api.get(resources + "/download", params={"path": baseline_file}).content
        == baseline_bytes,
        True,
    )
    e2e_recorder.expect(
        "owner persona intact", api("GET", identity)["content"], baseline_soul
    )
    e2e_recorder.expect(
        "inactive skill never activated or projected onto container",
        (
            api("GET", skill_path)["active"],
            binary_api.get(
                resources + "/download", params={"path": active_skill_file}
            ).status_code,
        ),
        (False, 404),
    )
    sets_after = {row["name"] for row in api("GET", bot_path + "/skill-sets")}
    e2e_recorder.expect(
        "no rogue skill-sets created",
        (
            spoof_set in sets_after,
            outsider_set in sets_after,
            sets_before <= sets_after,
        ),
        (False, False, True),
    )
    sessions_after = api("GET", bot_path + "/sessions")["items"]
    e2e_recorder.expect(
        "no rogue sessions created",
        (
            any(
                row.get("title") in {spoof_session, outsider_session}
                for row in sessions_after
            ),
            {row["session_id"] for row in sessions_after} == sessions_before,
        ),
        (False, True),
    )
    e2e_recorder.expect(
        "engine still running after denied writes",
        _wait_engine_running(sim_api, bot_path),
        "openclaw",
    )


@e2e_case(
    id="BACKEND-GOLDEN-AUTH-ADMISSION-002",
    suite="backend-auth-admission-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/spaces/create",
        "POST /openapi/v1/bots/spaces/{space_id}/members",
        "GET /openapi/v1/bots/spaces/{space_id}/members",
        "DELETE /openapi/v1/bots/spaces/{space_id}/members/{member_user_id}",
        "DELETE /openapi/v1/bots/spaces/{space_id}",
        "PUT /openapi/v1/bots/{bot_id}/space",
        "GET /openapi/v1/bots/{bot_id}",
        "GET /openapi/v1/bots/{bot_id}/engine/status",
        "POST /openapi/v1/bots/{bot_id}/resources/mkdir",
        "POST /openapi/v1/bots/{bot_id}/resources/upload",
        "GET /openapi/v1/bots/{bot_id}/resources/stat",
        "GET /openapi/v1/bots/{bot_id}/resources/download",
        "DELETE /openapi/v1/bots/{bot_id}/resources",
        "GET /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "PUT /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "POST /openapi/v1/bots/{bot_id}/skills",
        "GET /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "POST /openapi/v1/bots/{bot_id}/skills/{skill_id}/activate",
        "DELETE /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/deactivate",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills",
        "PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
    ],
    summary="A Space member with inherited read standing is refused on ADMIN and explicit Skill writes (masked 404) and conflicting owner locators (422), leaving real container state intact",
)
def test_space_member_write_admission_and_locator_conflict(
    request, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    member_id = os.environ.get("SIM_OTHER_STAFF_ID", "002")
    assert member_id != sim_api.staff_id
    member = sim_api.clone_as(staff_id=member_id)
    member_binary = _binary_client_as(sim_api, resource_registry, staff_id=member_id)

    # Resolve lazily so LIFO cleanup deletes workspace/skill -> Bot -> member -> Space.
    space_id, space = request.getfixturevalue("simulator_space")
    members = space + "/members"
    api("POST", members, 201, body={"member_user_id": member_id})

    def remove_member() -> None:
        api("DELETE", members + "/" + member_id)
        assert member_id not in [r["user_id"] for r in api("GET", members)["items"]]

    resource_registry.register("admission Space member", member_id, remove_member)

    bot_path = request.getfixturevalue("golden_bot_path")
    bot_id = bot_path.rsplit("/", 1)[1]
    e2e_recorder.expect(
        "space Bot engine running",
        _wait_engine_running(sim_api, bot_path),
        "openclaw",
    )
    api("PUT", bot_path + "/space", body={"space_id": str(space_id)})

    # Establish owner baseline container file, persona, inactive Skill, and empty SkillSet.
    resources = bot_path + "/resources"
    baseline_file = f"member-base-{sim_api.run_id}.txt"
    baseline_bytes = unique_marker().encode()
    _register_file_cleanup(
        resources,
        baseline_file,
        api=api,
        binary_api=binary_api,
        resource_registry=resource_registry,
    )
    uploaded = binary_api.post(
        resources + "/upload",
        params={"path": baseline_file},
        content=baseline_bytes,
        headers={"Content-Type": "application/octet-stream"},
    )
    e2e_recorder.expect("owner baseline upload", uploaded.status_code, 201)

    identity = bot_path + "/identity/SOUL"
    original_soul = api("GET", identity)["content"]

    def restore_soul() -> None:
        api("PUT", identity, body={"content": original_soul})
        assert api("GET", identity)["content"] == original_soul

    resource_registry.register("admission persona restore", identity, restore_soul)
    baseline_soul = unique_marker()
    api("PUT", identity, body={"content": baseline_soul})

    skill_name = "mem-" + sim_api.run_id.lower()
    skill_id, skill_path = _upload_inactive_skill(
        bot_path,
        skill_name,
        run_id=sim_api.run_id,
        api=api,
        binary_api=binary_api,
        sim_api=sim_api,
        resource_registry=resource_registry,
    )
    active_skill_file = f"skills/{skill_name}/SKILL.md"

    created_set = api("POST", bot_path + "/skill-sets", 201, body={"name": skill_name})
    set_path = f"{bot_path}/skill-sets/{created_set['id']}"
    binding_path = f"{set_path}/skills/{skill_id}"

    def remove_set() -> None:
        status, _ = sim_api.request(
            "GET", set_path, query={"user_id": sim_api.staff_id}
        )
        if status == 404:
            return
        for row in api("GET", set_path + "/skills"):
            api("DELETE", f"{set_path}/skills/{row['skill_id']}")
        if api("GET", set_path)["is_active"]:
            api("POST", set_path + "/deactivate")
        api("DELETE", set_path)
        api("GET", set_path, 404)

    resource_registry.register("admission SkillSet", created_set["id"], remove_set)

    # Positive read admission: Space membership grants inherited MEMBER reads.
    member_query = {"user_id": member_id, "owner_id": sim_api.staff_id}
    bot_status, bot_envelope = member.request("GET", bot_path, query=member_query)
    e2e_recorder.expect(
        "space member reads shared Bot",
        (bot_status, (bot_envelope.get("data") or {}).get("bot_id")),
        (200, bot_id),
    )
    stat_status, stat_envelope = member.request(
        "GET",
        resources + "/stat",
        query={**member_query, "path": baseline_file},
    )
    e2e_recorder.expect(
        "space member reads baseline file metadata",
        (stat_status, (stat_envelope.get("data") or {}).get("size")),
        (200, len(baseline_bytes)),
    )

    # Negative write admission: ADMIN and explicit=True operations reject inherited MEMBER (masked 404).
    member_dir = f"member-dir-{sim_api.run_id}"
    member_file = f"member-file-{sim_api.run_id}.txt"
    for label, method, route, query, body in (
        (
            "member mkdir",
            "POST",
            resources + "/mkdir",
            {**member_query, "path": member_dir},
            None,
        ),
        (
            "member delete baseline",
            "DELETE",
            resources,
            {**member_query, "path": baseline_file},
            None,
        ),
        (
            "member persona write",
            "PUT",
            identity,
            member_query,
            {"content": "member-" + sim_api.run_id},
        ),
        (
            "member explicit skill activate",
            "POST",
            skill_path + "/activate",
            member_query,
            None,
        ),
        ("member explicit skill-set bind", "PUT", binding_path, member_query, None),
    ):
        status, envelope = member.request(method, route, query=query, body=body)
        e2e_recorder.expect(
            label + " masked 404",
            (status, envelope.get("code"), envelope.get("data")),
            (404, 404000, None),
        )

    member_upload = member_binary.post(
        resources + "/upload",
        params={**member_query, "path": member_file},
        content=b"member unauthorized payload",
        headers={"Content-Type": "application/octet-stream"},
    )
    member_upload_body = member_upload.json()
    e2e_recorder.expect(
        "member upload masked 404",
        (
            member_upload.status_code,
            member_upload_body.get("code"),
            member_upload_body.get("data"),
        ),
        (404, 404000, None),
    )

    # Conflicting owner locators (entity_id != owner_id) must fail validation (422) before any write.
    conflict_dir = f"conflict-dir-{sim_api.run_id}"
    conflict_status, conflict_body = member.request(
        "POST",
        resources + "/mkdir",
        query={
            "user_id": member_id,
            "entity_id": member_id,
            "owner_id": sim_api.staff_id,
            "path": conflict_dir,
        },
    )
    e2e_recorder.expect(
        "conflicting entity_id and owner_id rejected 422",
        (conflict_status, conflict_body.get("data")),
        (422, None),
    )

    # D2/D3 penetration readback on the real container: zero dirty writes & owner state intact.
    for rejected_path in (member_dir, member_file, conflict_dir):
        api("GET", resources + "/stat", 404, path=rejected_path)
    e2e_recorder.expect(
        "container absent member upload",
        binary_api.get(
            resources + "/download", params={"path": member_file}
        ).status_code,
        404,
    )
    e2e_recorder.expect(
        "owner baseline file bytes intact on container",
        binary_api.get(resources + "/download", params={"path": baseline_file}).content
        == baseline_bytes,
        True,
    )
    e2e_recorder.expect(
        "owner persona intact", api("GET", identity)["content"], baseline_soul
    )
    e2e_recorder.expect(
        "skill remained inactive, unbound, and unprojected on container",
        (
            api("GET", skill_path)["active"],
            api("GET", set_path + "/skills"),
            binary_api.get(
                resources + "/download", params={"path": active_skill_file}
            ).status_code,
        ),
        (False, [], 404),
    )
