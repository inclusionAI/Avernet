"""Legacy (/api/*) configuration assembly, convergence, runtime effect and rollback."""

from __future__ import annotations

from copy import deepcopy
import io
import zipfile

from avernet_e2e.golden import message_runtime, unique_marker
from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.bot_support import checked

B = "/api/bots"
R = "/api/resources/files"
S = "/api/skills"
T = "/api/skillsets"


def _wait_bot_ready(
    sim_api, legacy_api, bot_api: str, owner_query: dict[str, str], desc: str
) -> bool:
    def ready():
        status, payload = legacy_api("GET", bot_api + "/status", query=owner_query)
        if status in (502, 503, 504):
            return False, status
        data = checked((status, payload))
        return data.get("is_ready") is True, bool(data.get("is_ready"))

    return sim_api.wait_until(ready, timeout=300, interval=2, desc=desc)


def _delete_workspace_file(client, locator: dict[str, str], rel_path: str) -> None:
    query = {**locator, "path": rel_path}
    existing = client.get(R + "/download", params=query)
    if existing.status_code == 200:
        deleted = client.delete(R, params=query)
        assert deleted.status_code == 200 and deleted.json()["success"] is True
    for suffix in ("/download", "/preview"):
        assert client.get(R + suffix, params=query).status_code == 404


def _upload_workspace_file(
    client,
    locator: dict[str, str],
    filename: str,
    content: bytes,
    registry,
) -> str:
    # Register cleanup before writing so partial uploads are also reclaimed.
    registry.register(
        "legacy workspace file",
        filename,
        lambda path=filename: _delete_workspace_file(client, locator, path),
    )
    response = client.post(
        R + "/upload",
        params={**locator, "path": ""},
        files={"files": (filename, content, "application/octet-stream")},
    )
    assert response.status_code == 200 and response.json()["success"] is True
    return filename


@e2e_case(
    id="BACKEND-LEGACY-CONFIG-GOLDEN-001",
    suite="backend-legacy-config-golden",
    layer="simulator",
    state="ready",
    covers=[
        "GET /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "PUT /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "GET /api/bots/{bot_id}/engine-config",
        "PUT /api/bots/{bot_id}/engine-config",
        "POST /openapi/v1/bots/{bot_id}/engine/restart",
        "GET /api/bots/{bot_id}/status",
        "POST /api/resources/files/upload",
        "GET /api/resources/files/download",
        "GET /api/resources/files/preview",
        "DELETE /api/resources/files",
    ],
    summary=(
        "Apply Legacy persona, engine-config and workspace files to a live Bot, "
        "prove runtime consumption of random markers, then roll back, re-apply and verify baseline restoration"
    ),
)
def test_legacy_config_apply_runtime_and_rollback(
    golden_bot_path,
    api,
    sim_api,
    legacy_api,
    legacy_binary_api,
    resource_registry,
    e2e_recorder,
):
    bot_id = golden_bot_path.rsplit("/", 1)[1]
    bot_api = f"{B}/{bot_id}"
    owner_query = {"owner_id": sim_api.staff_id}
    file_locator = {
        "bot_id": bot_id,
        "owner_id": sim_api.staff_id,
        "engine_type": "openclaw",
    }
    soul_path = f"/api/identity/staff/{sim_api.staff_id}/bot/{bot_id}/SOUL.md"

    # Capture original baseline from the live container before any Legacy mutation.
    soul_status, soul_before = legacy_api("GET", soul_path)
    assert soul_status == 200 and soul_before.get("success") is True
    original_soul = soul_before["content"]
    assert isinstance(original_soul, str)

    original_engine = checked(
        legacy_api("GET", bot_api + "/engine-config", query=owner_query)
    )
    assert isinstance(original_engine, dict)

    def restore_soul():
        status, payload = legacy_api("PUT", soul_path, body={"content": original_soul})
        assert status == 200 and payload.get("success") is True
        read_status, read_payload = legacy_api("GET", soul_path)
        assert read_status == 200 and read_payload["content"] == original_soul

    def restore_engine_config():
        current = checked(
            legacy_api("GET", bot_api + "/engine-config", query=owner_query)
        )
        if current != original_engine:
            checked(
                legacy_api(
                    "PUT",
                    bot_api + "/engine-config",
                    query=owner_query,
                    body=original_engine,
                )
            )
            api("POST", golden_bot_path + "/engine/restart", body={})
            assert _wait_bot_ready(
                sim_api,
                legacy_api,
                bot_api,
                owner_query,
                "legacy engine rollback ready",
            )
        restored = checked(
            legacy_api("GET", bot_api + "/engine-config", query=owner_query)
        )
        assert restored == original_engine

    resource_registry.register("legacy SOUL baseline", soul_path, restore_soul)
    resource_registry.register(
        "legacy engine-config baseline", bot_api, restore_engine_config
    )

    soul_marker = unique_marker()
    file_marker = unique_marker()
    expected_receipt = f"{soul_marker}:{file_marker}"

    preserved_name = f"legacy-preserved-{sim_api.run_id}.txt"
    config_name = f"legacy-cfg-{sim_api.run_id}.txt"
    receipt_name = f"legacy-receipt-{sim_api.run_id}.txt"
    config_bytes = f"LEGACY_CONFIG_MARKER={file_marker}\n".encode()
    soul_content = (
        f"You are a test assistant. Legacy golden receipt code: {soul_marker}"
    )

    # Register receipt cleanup upfront so even a partial runtime turn leaves no residue.
    resource_registry.register(
        "legacy runtime receipt",
        receipt_name,
        lambda: _delete_workspace_file(legacy_binary_api, file_locator, receipt_name),
    )

    _upload_workspace_file(
        legacy_binary_api,
        file_locator,
        preserved_name,
        b"legacy-keep",
        resource_registry,
    )
    _upload_workspace_file(
        legacy_binary_api, file_locator, config_name, config_bytes, resource_registry
    )

    # Write persona + engine config via Legacy /api/* and converge via Legacy restart.
    write_status, write_payload = legacy_api(
        "PUT", soul_path, body={"content": soul_content}
    )
    e2e_recorder.expect(
        "legacy SOUL write accepted",
        (write_status, write_payload.get("success")),
        (200, True),
    )

    updated_engine = deepcopy(original_engine)
    target_timeout = (
        187
        if original_engine.get("agents", {}).get("defaults", {}).get("timeoutSeconds")
        != 187
        else 193
    )
    updated_engine.setdefault("agents", {}).setdefault("defaults", {})[
        "timeoutSeconds"
    ] = target_timeout
    checked(
        legacy_api(
            "PUT", bot_api + "/engine-config", query=owner_query, body=updated_engine
        )
    )
    api("POST", golden_bot_path + "/engine/restart", body={})
    e2e_recorder.expect(
        "legacy apply restart converged",
        _wait_bot_ready(
            sim_api, legacy_api, bot_api, owner_query, "legacy apply restart ready"
        ),
        True,
    )

    # C3 (D3): Read back actual effective bytes and config directly from the live container.
    read_status, read_soul = legacy_api("GET", soul_path)
    e2e_recorder.expect(
        "R4C3 live container SOUL bytes",
        (read_status, read_soul.get("success"), read_soul.get("content")),
        (200, True, soul_content),
    )
    downloaded_cfg = legacy_binary_api.get(
        R + "/download", params={**file_locator, "path": config_name}
    )
    e2e_recorder.expect(
        "R4C3 live container config file bytes",
        (downloaded_cfg.status_code, downloaded_cfg.content.decode("utf-8")),
        (200, config_bytes.decode("utf-8")),
    )
    effective_engine = checked(
        legacy_api("GET", bot_api + "/engine-config", query=owner_query)
    )
    e2e_recorder.expect(
        "R4C3 live engine-config converged after restart",
        effective_engine.get("agents", {}).get("defaults", {}).get("timeoutSeconds"),
        target_timeout,
    )

    # C4 (D3): Execute a real runtime turn consuming both SOUL.md and workspace config file.
    with message_runtime(sim_api, golden_bot_path, resource_registry, e2e_recorder) as (
        send,
        _,
        _,
        _,
    ):
        send(
            f"Read SOUL.md and workspace file {config_name}. "
            f"Extract the Legacy golden receipt code from SOUL.md and the value after LEGACY_CONFIG_MARKER= from {config_name}. "
            f"Write ONLY '<soul_code>:<file_marker>' (no newline, no extra text) to workspace file {receipt_name} using file tools; do not invent values."
        )

    receipt_preview = legacy_binary_api.get(
        R + "/preview", params={**file_locator, "path": receipt_name}
    )
    e2e_recorder.expect(
        "R4C4 runtime consumed Legacy SOUL and workspace config",
        (receipt_preview.status_code, receipt_preview.json()["data"]["content"]),
        (200, expected_receipt),
    )
    receipt_download = legacy_binary_api.get(
        R + "/download", params={**file_locator, "path": receipt_name}
    )
    e2e_recorder.expect(
        "R4C4 runtime receipt exact bytes",
        (receipt_download.status_code, receipt_download.content.decode("utf-8")),
        (200, expected_receipt),
    )

    # C5 (D3): Roll back persona, delete config/receipt files, restore engine-config and re-apply.
    restore_soul()
    _delete_workspace_file(legacy_binary_api, file_locator, config_name)
    _delete_workspace_file(legacy_binary_api, file_locator, receipt_name)
    restore_engine_config()

    # Verify old marker/state is gone and baseline + unmanaged file are intact in the container.
    after_status, after_soul = legacy_api("GET", soul_path)
    e2e_recorder.expect(
        "R4C5 SOUL rolled back to baseline",
        (
            after_status,
            after_soul.get("content") == original_soul,
            soul_marker in after_soul.get("content", ""),
        ),
        (200, True, False),
    )
    after_engine = checked(
        legacy_api("GET", bot_api + "/engine-config", query=owner_query)
    )
    e2e_recorder.expect(
        "R4C5 engine-config restored to baseline", after_engine == original_engine, True
    )
    for removed in (config_name, receipt_name):
        e2e_recorder.expect(
            "R4C5 deleted workspace file absent",
            legacy_binary_api.get(
                R + "/download", params={**file_locator, "path": removed}
            ).status_code,
            404,
        )
    preserved_download = legacy_binary_api.get(
        R + "/download", params={**file_locator, "path": preserved_name}
    )
    e2e_recorder.expect(
        "R4C5 unmanaged workspace data preserved",
        (preserved_download.status_code, preserved_download.content.decode("utf-8")),
        (200, "legacy-keep"),
    )
    _delete_workspace_file(legacy_binary_api, file_locator, preserved_name)


@e2e_case(
    id="BACKEND-LEGACY-CONFIG-GOLDEN-002",
    suite="backend-legacy-config-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /api/skills/upload",
        "DELETE /api/skills/{}",
        "POST /api/skillsets",
        "GET /api/skillsets/{}",
        "DELETE /api/skillsets/{}",
        "POST /api/skillsets/{}/skills",
        "POST /api/skills/skillset/activate",
        "POST /api/skills/skillset/sync",
        "POST /api/skills/skillset/deactivate",
        "POST /api/skillsets/sync-skills",
        "GET /api/resources/files/download",
        "GET /api/resources/files/preview",
        "DELETE /api/resources/files",
    ],
    summary=(
        "Assemble and sync a Legacy local SkillSet to the live container, verify active SKILL.md bytes "
        "and runtime effect, then deactivate/delete, re-sync and verify 404 cleanup"
    ),
)
def test_legacy_skillset_sync_runtime_and_rollback(
    golden_bot_path,
    sim_api,
    legacy_api,
    legacy_binary_api,
    resource_registry,
    e2e_recorder,
):
    bot_id = golden_bot_path.rsplit("/", 1)[1]
    skill_locator = {
        "bot_id": bot_id,
        "entity_id": sim_api.staff_id,
        "user_id": sim_api.staff_id,
        "engine_type": "openclaw",
    }
    file_locator = {
        "bot_id": bot_id,
        "owner_id": sim_api.staff_id,
        "engine_type": "openclaw",
    }

    marker = unique_marker()
    skill_name = "lcfg-" + sim_api.run_id.lower()
    skill_doc = (
        f"---\nname: {skill_name}\ndescription: Legacy config apply golden skill\n---\n"
        f"Legacy skill receipt code: {marker}\n"
    ).encode()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as pkg:
        pkg.writestr("SKILL.md", skill_doc)

    upload_resp = legacy_binary_api.post(
        S + "/upload",
        params=skill_locator,
        files={"files": ("skill.zip", archive.getvalue(), "application/zip")},
    )
    assert upload_resp.status_code == 200 and upload_resp.json()["success"] is True
    skill = upload_resp.json()["data"]
    skill_id = str(skill["id"])
    link_name = skill.get("link_name") or skill_name
    active_doc_path = f"skills/{link_name}/SKILL.md"
    receipt_name = f"legacy-skill-receipt-{sim_api.run_id}.txt"

    def remove_skill():
        status, _ = legacy_api("GET", S + "/" + skill_id, query=skill_locator)
        if status == 200:
            checked(legacy_api("DELETE", S + "/" + skill_id, query=skill_locator))
        check_status, missing = legacy_api(
            "GET", S + "/" + skill_id, query=skill_locator
        )
        assert check_status in (404, 500), (
            f"unexpected deleted skill status {check_status}"
        )
        if check_status == 500:
            assert "does not match any existing skill" in str(missing)

    resource_registry.register("legacy golden skill", skill_id, remove_skill)
    resource_registry.register(
        "legacy skill receipt",
        receipt_name,
        lambda: _delete_workspace_file(legacy_binary_api, file_locator, receipt_name),
    )

    # Before SkillSet activation, the active container workspace must not project the skill.
    e2e_recorder.expect(
        "R4C3 unactivated skill absent from container",
        legacy_binary_api.get(
            R + "/download", params={**file_locator, "path": active_doc_path}
        ).status_code,
        404,
    )

    created_set = checked(
        legacy_api(
            "POST",
            T,
            query=skill_locator,
            body={
                "name": "lcfg-set-" + sim_api.run_id.lower(),
                "bot_id": bot_id,
                "user_id": sim_api.staff_id,
            },
        )
    )
    set_id = str(created_set["id"])
    set_path = T + "/" + set_id
    set_body = {"skill_set_id": set_id, **skill_locator}

    def remove_skillset():
        if legacy_api("GET", set_path, query=skill_locator)[0] == 200:
            legacy_api("POST", S + "/skillset/deactivate", body=set_body)
            checked(legacy_api("DELETE", set_path, query=skill_locator))
        assert legacy_api("GET", set_path, query=skill_locator)[0] == 404
        sync_status, sync_payload = legacy_api(
            "POST", T + "/sync-skills", query=skill_locator
        )
        assert sync_status == 200 and sync_payload.get("success") is True

    resource_registry.register("legacy golden skillset", set_id, remove_skillset)

    # Attach skill, activate SkillSet and trigger Legacy sync convergence.
    checked(
        legacy_api(
            "POST",
            set_path + "/skills",
            query=skill_locator,
            body={"skill_ids": [skill_id], **skill_locator},
        )
    )
    checked(legacy_api("POST", S + "/skillset/activate", body=set_body))
    checked(
        legacy_api("POST", S + "/skillset/sync", query=skill_locator, body=set_body)
    )
    sync_status, sync_payload = legacy_api(
        "POST", T + "/sync-skills", query=skill_locator
    )
    e2e_recorder.expect(
        "legacy sync-skills accepted",
        (sync_status, sync_payload.get("success")),
        (200, True),
    )

    def projected():
        resp = legacy_binary_api.get(
            R + "/download", params={**file_locator, "path": active_doc_path}
        )
        if resp.status_code in (404, 502, 503, 504):
            return False, resp.status_code
        assert resp.status_code == 200, f"skill projection HTTP {resp.status_code}"
        return resp.content == skill_doc, resp.content == skill_doc

    e2e_recorder.expect(
        "R4C3 live container active SKILL.md bytes",
        sim_api.wait_until(
            projected, timeout=120, interval=2, desc="legacy skill projection"
        ),
        True,
    )

    # C4 (D3): Real container runtime reads the synced SKILL.md and writes the receipt.
    with message_runtime(sim_api, golden_bot_path, resource_registry, e2e_recorder) as (
        send,
        _,
        _,
        _,
    ):
        send(
            f"Read workspace file {active_doc_path}. "
            f"Write ONLY its Legacy skill receipt code (without newline) to workspace file {receipt_name} using file tools; do not invent the value."
        )

    receipt_preview = legacy_binary_api.get(
        R + "/preview", params={**file_locator, "path": receipt_name}
    )
    e2e_recorder.expect(
        "R4C4 runtime consumed Legacy synced SKILL.md",
        (receipt_preview.status_code, receipt_preview.json()["data"]["content"]),
        (200, marker),
    )

    # C5 (D3): Deactivate, delete SkillSet, re-sync and verify container projection disappears (404).
    checked(legacy_api("POST", S + "/skillset/deactivate", body=set_body))
    checked(legacy_api("DELETE", set_path, query=skill_locator))
    e2e_recorder.expect(
        "R4C5 deleted skillset returns 404",
        legacy_api("GET", set_path, query=skill_locator)[0],
        404,
    )
    resync_status, resync_payload = legacy_api(
        "POST", T + "/sync-skills", query=skill_locator
    )
    assert resync_status == 200 and resync_payload.get("success") is True

    def projection_absent():
        resp = legacy_binary_api.get(
            R + "/download", params={**file_locator, "path": active_doc_path}
        )
        if resp.status_code in (502, 503, 504):
            return False, resp.status_code
        return resp.status_code == 404, resp.status_code

    e2e_recorder.expect(
        "R4C5 container skill projection removed after rollback sync",
        sim_api.wait_until(
            projection_absent,
            timeout=120,
            interval=2,
            desc="legacy skill projection absent",
        ),
        404,
    )
    _delete_workspace_file(legacy_binary_api, file_locator, receipt_name)
    remove_skill()
