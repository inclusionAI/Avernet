"""Legacy Bot & device lifecycle golden journeys (R2C2 / R2C3 / R2C4, D2/D3).

Verify end-to-end Bot creation, configuration, restart, cross-service BaaS/device
projection consistency, real runtime execution side effects, and cross-layer
deletion cleanup over Legacy ``/api/*`` routes.
"""

from __future__ import annotations

from copy import deepcopy
import os
from typing import Any

import httpx
import pytest

from avernet_e2e.golden import message_runtime, unique_marker
from avernet_e2e.marker import e2e_case
from avernet_e2e.sim_client import ensure_owner_baseline_bot
from tests.e2e.legacy.bot_support import (
    checked,
    rejected,
    track_legacy_bot,
    track_personal_baas,
)

B = "/api/bots"
R = "/api/resources"
SUITE = "backend-legacy-bot-lifecycle-golden"


def _baas_settings(e2e_recorder) -> tuple[str, str]:
    url = os.environ.get("SIM_BAAS_URL", "").strip().rstrip("/")
    tenant = os.environ.get("SIM_BAAS_TENANT", "").strip()
    if not url or not tenant:
        reason = (
            "SIM_BAAS_URL and SIM_BAAS_TENANT are required for BaaS projection "
            "readback and personal Bot cleanup"
        )
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    return url, tenant


def _create_legacy_bot(
    sim_api,
    legacy_api,
    resource_registry,
    e2e_recorder,
    *,
    name_prefix: str,
    desc: str,
) -> tuple[str, str, dict[str, Any]]:
    """Create a disposable personal Bot via Legacy POST /api/bots with LIFO cleanup."""
    ensure_owner_baseline_bot(sim_api, e2e_recorder)
    baas_ids = track_personal_baas(sim_api, resource_registry, e2e_recorder)
    name = f"{name_prefix}-{sim_api.run_id}"
    status, envelope = legacy_api(
        "POST",
        B,
        body={"bot_name": name, "bot_desc": desc, "engine_type": "openclaw"},
    )
    data = envelope.get("data") if isinstance(envelope, dict) else {}
    data = data if isinstance(data, dict) else {}
    if envelope.get("error_code") == 401 and data.get("need_authorization"):
        reason = (
            "Simulator requires interactive Passport consent for Legacy POST /api/bots"
        )
        e2e_recorder.mark_blocked(reason)
        pytest.skip(reason)

    bot = data.get("bot") if isinstance(data.get("bot"), dict) else {}
    bot_id = str(bot.get("bot_id") or data.get("bot_id") or "")
    if bot_id:
        baas_ids.add(bot_id)
        track_legacy_bot(sim_api, resource_registry, bot_id)

    e2e_recorder.expect(
        "legacy create accepted", (status, envelope.get("success")), (200, True)
    )
    assert bot_id, "Legacy POST /api/bots must return a bot_id"
    passport = data.get("passport") if isinstance(data.get("passport"), dict) else {}
    e2e_recorder.expect("legacy passport issued", passport.get("status"), "ISSUED")
    return bot_id, name, data


def _wait_legacy_bot_ready(
    sim_api,
    legacy_api,
    bot_id: str,
    *,
    timeout: float = 300.0,
    desc: str = "legacy Bot ready",
) -> dict[str, Any]:
    """Poll Legacy GET /api/bots/{bot_id}/status until ACTIVE & ready with device_id."""
    query = {"owner_id": sim_api.staff_id}

    def ready() -> tuple[bool, dict[str, Any]]:
        data = checked(legacy_api("GET", f"{B}/{bot_id}/status", query=query))
        bot_status = data.get("bot_status")
        binding_status = data.get("binding_status")
        assert bot_status != "FAILED", (
            f"Bot entered FAILED: {data.get('error_message')}"
        )
        assert binding_status != "FAILED", (
            f"Device binding entered FAILED: {data.get('error_message')}"
        )
        is_done = (
            data.get("is_ready") is True
            and bot_status == "ACTIVE"
            and binding_status == "ACTIVE"
            and bool(data.get("device_id"))
        )
        return is_done, data

    return sim_api.wait_until(ready, timeout=timeout, interval=3.0, desc=desc)


def _assert_baas_projection(
    baas_url: str,
    baas_tenant: str,
    *,
    bot_id: str,
    bot_name: str,
    device_id: str,
    staff_id: str,
    e2e_recorder,
    label: str,
) -> str:
    """Penetrate into BaaS to verify Bot and active device projection consistency (D2)."""
    with httpx.Client(
        base_url=baas_url,
        params={"tenant": baas_tenant},
        timeout=60,
        trust_env=False,
    ) as baas:
        detail_resp = baas.get(
            f"/api/v1/bots/{device_id}",
            params={"health_check": "true"},
        )
        assert detail_resp.status_code == 200, (
            f"BaaS GET /api/v1/bots/{device_id} HTTP {detail_resp.status_code}"
        )
        baas_bot = detail_resp.json()["data"]
        e2e_recorder.expect(
            f"{label} BaaS bot projection",
            (baas_bot["bot_uuid"], baas_bot["status"], baas_bot["is_deleted"]),
            (device_id, "ACTIVE", 0),
        )
        e2e_recorder.expect(
            f"{label} BaaS bot name matches",
            baas_bot["name"] == bot_name or bot_id in baas_bot["name"],
            True,
        )
        config = baas_bot.get("config") or {}
        deploy_config = config.get("deploy_config") or {}
        baas_owner = (
            config.get("entity_id")
            or deploy_config.get("user_id")
            or baas_bot.get("creator")
        )
        e2e_recorder.expect(f"{label} BaaS owner", baas_owner, staff_id)
        if deploy_config.get("tc_bot_id") is not None:
            e2e_recorder.expect(
                f"{label} BaaS tc_bot_id", deploy_config["tc_bot_id"], bot_id
            )

        devices_resp = baas.get(f"/api/v1/bots/{device_id}/devices")
        assert devices_resp.status_code == 200, (
            f"BaaS GET /api/v1/bots/{device_id}/devices HTTP {devices_resp.status_code}"
        )
        active_devices = [
            row
            for batch in devices_resp.json()["data"]
            for row in batch["items"]
            if row["status"] == "ACTIVE"
        ]
        e2e_recorder.expect(
            f"{label} BaaS active device present", bool(active_devices), True
        )
        device_uuid = str(active_devices[0].get("device_uuid") or "")
        e2e_recorder.expect(
            f"{label} BaaS device_uuid non-empty", bool(device_uuid), True
        )
        return device_uuid


def _delete_and_verify_legacy_bot(
    sim_api, legacy_api, bot_id: str, e2e_recorder
) -> None:
    """Delete via Legacy DELETE /api/bots/{bot_id} and verify cross-surface absence."""
    path = f"{B}/{bot_id}"
    query = {"owner_id": sim_api.staff_id}
    checked(legacy_api("DELETE", path, query=query))
    _, detail_after = legacy_api("GET", path, query=query)
    rejected(detail_after, 404)
    _, status_after = legacy_api("GET", f"{path}/status", query=query)
    rejected(status_after, 404)
    e2e_recorder.expect("deleted Bot OpenAPI 404", sim_api.get_bot(bot_id)[0], 404)
    owned_ids = [
        row["bot_id"] for row in checked(legacy_api("GET", f"{B}/by-owner"))["items"]
    ]
    e2e_recorder.expect("deleted Bot absent from by-owner", bot_id in owned_ids, False)
    by_ids = checked(legacy_api("GET", f"{B}/by-ids", query={"bot_ids": bot_id}))[
        "items"
    ]
    e2e_recorder.expect("deleted Bot absent from by-ids", by_ids, [])


@e2e_case(
    id="BACKEND-LEGACY-BOT-GOLDEN-001",
    suite="backend-legacy-bot-lifecycle-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /api/bots",
        "GET /api/bots/{bot_id}/status",
        "GET /api/bots/{bot_id}",
        "GET /api/bots/by-owner",
        "GET /api/bots/by-ids",
        "PUT /api/bots/{bot_id}",
        "PATCH /api/bots/{bot_id}/ext",
        "GET /api/bots/{bot_id}/work-dir",
        "GET /api/bots/{bot_id}/config-dir",
        "GET /api/bots/{bot_id}/engine-config",
        "PUT /api/bots/{bot_id}/engine-config",
        "PUT /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "GET /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "GET /api/resources/files/preview",
        "GET /api/resources/files/download",
        "DELETE /api/resources/files",
        "DELETE /api/bots/{bot_id}",
    ],
    summary=(
        "Create and configure a Bot via Legacy /api/*, verify BaaS/device projection "
        "consistency (D2), execute a live runtime turn with observable workspace "
        "receipt (D3), and verify cross-layer deletion cleanup"
    ),
)
def test_legacy_bot_lifecycle_baas_readback_and_execution(
    sim_api,
    legacy_api,
    legacy_binary_api,
    resource_registry,
    e2e_recorder,
):
    baas_url, baas_tenant = _baas_settings(e2e_recorder)
    bot_id, bot_name, _ = _create_legacy_bot(
        sim_api,
        legacy_api,
        resource_registry,
        e2e_recorder,
        name_prefix="lg-bot-d3",
        desc="Legacy Bot golden lifecycle initial",
    )
    path = f"{B}/{bot_id}"
    query = {"owner_id": sim_api.staff_id}

    # --- R2C2: Legacy acceptance, readiness, metadata & runtime directory projection ---
    ready = _wait_legacy_bot_ready(
        sim_api, legacy_api, bot_id, desc="legacy golden Bot ready"
    )
    device_id = str(ready["device_id"])
    e2e_recorder.expect(
        "R2C2 legacy status ready",
        (
            ready["bot_status"],
            ready["binding_status"],
            ready["is_ready"],
            ready["device_provider"],
        ),
        ("ACTIVE", "ACTIVE", True, "baas"),
    )

    detail = checked(legacy_api("GET", path, query=query))
    binding = detail.get("device_binding") or {}
    e2e_recorder.expect(
        "R2C2 legacy detail projection",
        (
            detail["bot_id"],
            detail["bot_name"],
            detail["status"],
            detail["active_engine"],
            binding.get("device_id"),
            binding.get("status"),
        ),
        (bot_id, bot_name, "ACTIVE", "openclaw", device_id, "ACTIVE"),
    )

    owned_ids = [
        row["bot_id"] for row in checked(legacy_api("GET", f"{B}/by-owner"))["items"]
    ]
    e2e_recorder.expect("R2C2 listed in by-owner", bot_id in owned_ids, True)
    by_ids = checked(legacy_api("GET", f"{B}/by-ids", query={"bot_ids": bot_id}))[
        "items"
    ]
    e2e_recorder.expect(
        "R2C2 returned by by-ids", [row["bot_id"] for row in by_ids], [bot_id]
    )

    for suffix in ("/work-dir", "/config-dir"):
        resolved = checked(legacy_api("GET", path + suffix, query=query))
        e2e_recorder.expect(
            f"R2C2 {suffix} resolved",
            isinstance(resolved, str) and resolved.startswith("/"),
            True,
        )

    updated_desc = f"Legacy Bot golden updated {sim_api.run_id}"
    checked(legacy_api("PUT", path, query=query, body={"bot_desc": updated_desc}))
    checked(
        legacy_api(
            "PATCH", f"{path}/ext", query=query, body={"golden_run": sim_api.run_id}
        )
    )
    mutated = checked(legacy_api("GET", path, query=query))
    e2e_recorder.expect(
        "R2C2 legacy metadata & ext updated",
        (mutated["bot_desc"], (mutated.get("ext") or {}).get("golden_run")),
        (updated_desc, sim_api.run_id),
    )

    # --- R2C3 (D2): Cross-service BaaS Bot & active device projection + live engine config ---
    _assert_baas_projection(
        baas_url,
        baas_tenant,
        bot_id=bot_id,
        bot_name=bot_name,
        device_id=device_id,
        staff_id=sim_api.staff_id,
        e2e_recorder=e2e_recorder,
        label="R2C3",
    )

    original_config = checked(legacy_api("GET", f"{path}/engine-config", query=query))
    assert isinstance(original_config, dict), "engine-config must return a JSON object"
    config_restored = False

    def restore_engine_config() -> None:
        nonlocal config_restored
        if config_restored or sim_api.get_bot(bot_id)[0] == 404:
            return
        checked(
            legacy_api(
                "PUT", f"{path}/engine-config", query=query, body=original_config
            )
        )
        assert (
            checked(legacy_api("GET", f"{path}/engine-config", query=query))
            == original_config
        )
        config_restored = True

    resource_registry.register("legacy engine-config", path, restore_engine_config)
    probe_config = deepcopy(original_config)
    probe_config.setdefault("agents", {}).setdefault("defaults", {})[
        "timeoutSeconds"
    ] = 179
    checked(legacy_api("PUT", f"{path}/engine-config", query=query, body=probe_config))
    readback_config = checked(legacy_api("GET", f"{path}/engine-config", query=query))
    e2e_recorder.expect(
        "R2C3 device engine-config readback",
        readback_config.get("agents", {}).get("defaults", {}).get("timeoutSeconds"),
        179,
    )
    restore_engine_config()

    # --- R2C4 (D3): Real device usability & observable execution side effect ---
    marker = unique_marker()
    soul_path = f"/api/identity/staff/{sim_api.staff_id}/bot/{bot_id}/SOUL.md"
    soul_content = f"You are a deterministic E2E bot. Legacy Golden Receipt: {marker}"
    write_status, write_payload = legacy_api(
        "PUT", soul_path, body={"content": soul_content}
    )
    e2e_recorder.expect(
        "R2C4 legacy SOUL write",
        (write_status, write_payload.get("success")),
        (200, True),
    )
    read_status, read_payload = legacy_api("GET", soul_path)
    e2e_recorder.expect(
        "R2C4 legacy SOUL readback",
        (read_status, read_payload.get("content")),
        (200, soul_content),
    )

    locator = {
        "bot_id": bot_id,
        "owner_id": sim_api.staff_id,
        "engine_type": "openclaw",
    }
    receipt_file = f"legacy-golden-receipt-{sim_api.run_id}.txt"
    receipt_removed = False

    def remove_receipt() -> None:
        nonlocal receipt_removed
        if receipt_removed or sim_api.get_bot(bot_id)[0] == 404:
            return
        resp = legacy_binary_api.delete(
            f"{R}/files", params={**locator, "path": receipt_file}
        )
        assert resp.status_code in (200, 404)
        receipt_removed = True

    resource_registry.register("legacy receipt file", receipt_file, remove_receipt)
    with message_runtime(
        sim_api, f"/openapi/v1/bots/{bot_id}", resource_registry, e2e_recorder
    ) as (send, _, _, _):
        send(
            "Read SOUL.md. Write only its Legacy Golden Receipt value to workspace file "
            f"{receipt_file}, without a newline. Use file tools; do not invent the value."
        )

    preview = legacy_binary_api.get(
        f"{R}/files/preview", params={**locator, "path": receipt_file}
    )
    e2e_recorder.expect(
        "R2C4 execution receipt preview",
        (preview.status_code, preview.json()["data"]["content"].strip()),
        (200, marker),
    )
    downloaded = legacy_binary_api.get(
        f"{R}/files/download", params={**locator, "path": receipt_file}
    )
    e2e_recorder.expect(
        "R2C4 execution receipt download bytes",
        (downloaded.status_code, downloaded.content.decode("utf-8").strip()),
        (200, marker),
    )
    remove_receipt()

    # --- Cross-layer deletion closure (Backend + BaaS via resource_registry LIFO) ---
    _delete_and_verify_legacy_bot(sim_api, legacy_api, bot_id, e2e_recorder)


@e2e_case(
    id="BACKEND-LEGACY-BOT-GOLDEN-002",
    suite="backend-legacy-bot-lifecycle-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /api/bots",
        "GET /api/bots/{bot_id}/status",
        "GET /api/bots/{bot_id}",
        "PATCH /api/bots/{bot_id}/ext",
        "GET /api/bots/{bot_id}/engine-config",
        "POST /api/bots/{bot_id}/restart",
        "PUT /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "GET /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "POST /api/resources/files/mkdir",
        "POST /api/resources/files/upload",
        "GET /api/resources/files/preview",
        "GET /api/resources/files/download",
        "DELETE /api/resources/files",
        "DELETE /api/bots/{bot_id}",
    ],
    summary=(
        "Restart a Legacy Bot, reconcile post-restart BaaS/device projection and "
        "metadata (D2), verify rebuilt container workspace/SOUL I/O and live "
        "execution after restart (D3), and close with cross-layer deletion cleanup"
    ),
)
def test_legacy_bot_restart_reconciles_device_and_runtime(
    sim_api,
    legacy_api,
    legacy_binary_api,
    resource_registry,
    e2e_recorder,
):
    baas_url, baas_tenant = _baas_settings(e2e_recorder)
    bot_id, bot_name, _ = _create_legacy_bot(
        sim_api,
        legacy_api,
        resource_registry,
        e2e_recorder,
        name_prefix="lg-bot-rst",
        desc="Legacy Bot golden restart lifecycle",
    )
    path = f"{B}/{bot_id}"
    query = {"owner_id": sim_api.staff_id}

    # --- Pre-restart readiness, metadata persistence & BaaS D2 projection ---
    before_ready = _wait_legacy_bot_ready(
        sim_api, legacy_api, bot_id, desc="legacy Bot ready before restart"
    )
    before_device_id = str(before_ready["device_id"])
    e2e_recorder.expect(
        "pre-restart provider is baas", before_ready["device_provider"], "baas"
    )
    _assert_baas_projection(
        baas_url,
        baas_tenant,
        bot_id=bot_id,
        bot_name=bot_name,
        device_id=before_device_id,
        staff_id=sim_api.staff_id,
        e2e_recorder=e2e_recorder,
        label="pre-restart",
    )

    pre_marker = unique_marker()
    checked(
        legacy_api(
            "PATCH", f"{path}/ext", query=query, body={"restart_marker": pre_marker}
        )
    )
    detail_before = checked(legacy_api("GET", path, query=query))
    e2e_recorder.expect(
        "pre-restart ext persisted",
        (detail_before.get("ext") or {}).get("restart_marker"),
        pre_marker,
    )

    # Verify pre-restart workspace file I/O usability via Legacy /api/resources/files.
    locator = {
        "bot_id": bot_id,
        "owner_id": sim_api.staff_id,
        "engine_type": "openclaw",
    }
    root_dir = f"legacy-rst-{sim_api.run_id}"
    seed_name = "seed.txt"
    seed_path = f"{root_dir}/{seed_name}"
    post_receipt = f"{root_dir}/post-restart-receipt.txt"
    dir_removed = False

    def remove_root_dir() -> None:
        nonlocal dir_removed
        if dir_removed or sim_api.get_bot(bot_id)[0] == 404:
            return
        resp = legacy_binary_api.delete(
            f"{R}/files", params={**locator, "path": root_dir}
        )
        assert resp.status_code in (200, 404)
        dir_removed = True

    mkdir_resp = legacy_binary_api.post(
        f"{R}/files/mkdir", params=locator, data={"path": root_dir}
    )
    assert mkdir_resp.status_code == 200 and mkdir_resp.json()["success"] is True
    resource_registry.register(
        "legacy restart workspace dir", root_dir, remove_root_dir
    )

    upload_resp = legacy_binary_api.post(
        f"{R}/files/upload",
        params={**locator, "path": root_dir},
        files={
            "files": (seed_name, pre_marker.encode("utf-8"), "application/octet-stream")
        },
    )
    assert upload_resp.status_code == 200 and upload_resp.json()["success"] is True
    seed_preview = legacy_binary_api.get(
        f"{R}/files/preview", params={**locator, "path": seed_path}
    )
    e2e_recorder.expect(
        "pre-restart workspace seed readable",
        (seed_preview.status_code, seed_preview.json()["data"]["content"]),
        (200, pre_marker),
    )

    # --- Trigger Legacy restart & wait for post-restart readiness ---
    restart_status, restart_envelope = legacy_api(
        "POST", f"{path}/restart", query=query, body={}
    )
    e2e_recorder.expect(
        "R2C2 legacy restart accepted",
        (restart_status in (200, 202), restart_envelope.get("success")),
        (True, True),
    )
    after_ready = _wait_legacy_bot_ready(
        sim_api, legacy_api, bot_id, desc="legacy Bot ready after restart"
    )
    after_device_id = str(after_ready["device_id"])
    detail_after = checked(legacy_api("GET", path, query=query))
    e2e_recorder.expect(
        "R2C3 post-restart binding matches status",
        (
            after_ready["bot_status"],
            after_ready["binding_status"],
            after_ready["is_ready"],
            (detail_after.get("device_binding") or {}).get("device_id"),
        ),
        ("ACTIVE", "ACTIVE", True, after_device_id),
    )
    e2e_recorder.expect(
        "R2C3 post-restart ext retained",
        (detail_after.get("ext") or {}).get("restart_marker"),
        pre_marker,
    )
    post_config = checked(legacy_api("GET", f"{path}/engine-config", query=query))
    e2e_recorder.expect(
        "R2C3 post-restart engine-config readable",
        isinstance(post_config, dict),
        True,
    )

    # --- Post-restart D2: BaaS Bot & active device projection consistency ---
    _assert_baas_projection(
        baas_url,
        baas_tenant,
        bot_id=bot_id,
        bot_name=bot_name,
        device_id=after_device_id,
        staff_id=sim_api.staff_id,
        e2e_recorder=e2e_recorder,
        label="post-restart",
    )

    # --- Post-restart D3: Rebuilt container I/O & real execution recovery ---
    # Simulator architecture boundary: POST /api/bots/{bot_id}/restart destroys
    # the old Pod via BaaS and provisions a fresh container. Simulator explicitly
    # sets ENABLE_OSS_SYNC=false in simulator_bootstrap.py and personal Bot
    # /home/admin has no cross-Pod NAS mount, so container-local SOUL.md and
    # workspace files written before restart do not persist across Pod rebuilds.
    # Verify full D3 recovery by writing fresh post-restart SOUL.md & workspace
    # files into the rebuilt container and driving a real execution turn.
    post_marker = unique_marker()
    soul_path = f"/api/identity/staff/{sim_api.staff_id}/bot/{bot_id}/SOUL.md"
    post_soul = f"You are a deterministic E2E bot. Post-restart receipt: {post_marker}"
    soul_put_code, soul_put_payload = legacy_api(
        "PUT", soul_path, body={"content": post_soul}
    )
    e2e_recorder.expect(
        "R2C4 post-restart SOUL write",
        (soul_put_code, soul_put_payload.get("success")),
        (200, True),
    )
    soul_get_code, soul_get_payload = legacy_api("GET", soul_path)
    e2e_recorder.expect(
        "R2C4 post-restart SOUL readback",
        (soul_get_code, soul_get_payload.get("content")),
        (200, post_soul),
    )

    post_mkdir = legacy_binary_api.post(
        f"{R}/files/mkdir", params=locator, data={"path": root_dir}
    )
    assert post_mkdir.status_code == 200 and post_mkdir.json()["success"] is True
    post_upload = legacy_binary_api.post(
        f"{R}/files/upload",
        params={**locator, "path": root_dir},
        files={
            "files": (
                seed_name,
                post_marker.encode("utf-8"),
                "application/octet-stream",
            )
        },
    )
    assert post_upload.status_code == 200 and post_upload.json()["success"] is True
    post_seed_preview = legacy_binary_api.get(
        f"{R}/files/preview", params={**locator, "path": seed_path}
    )
    e2e_recorder.expect(
        "R2C4 post-restart workspace seed readable",
        (post_seed_preview.status_code, post_seed_preview.json()["data"]["content"]),
        (200, post_marker),
    )

    with message_runtime(
        sim_api, f"/openapi/v1/bots/{bot_id}", resource_registry, e2e_recorder
    ) as (send, _, _, _):
        send(
            f"Read workspace file {seed_path}. Write only its exact content to "
            f"workspace file {post_receipt}, without a newline. Use file tools; "
            "do not invent the value."
        )

    receipt_preview = legacy_binary_api.get(
        f"{R}/files/preview", params={**locator, "path": post_receipt}
    )
    e2e_recorder.expect(
        "R2C4 post-restart execution receipt preview",
        (
            receipt_preview.status_code,
            receipt_preview.json()["data"]["content"].strip(),
        ),
        (200, post_marker),
    )
    downloaded = legacy_binary_api.get(
        f"{R}/files/download", params={**locator, "path": post_receipt}
    )
    e2e_recorder.expect(
        "R2C4 post-restart execution receipt download bytes",
        (downloaded.status_code, downloaded.content.decode("utf-8").strip()),
        (200, post_marker),
    )
    remove_root_dir()

    # --- Cross-layer deletion closure (Backend + BaaS via resource_registry LIFO) ---
    _delete_and_verify_legacy_bot(sim_api, legacy_api, bot_id, e2e_recorder)
    _, restart_after = legacy_api("POST", f"{path}/restart", query=query, body={})
    rejected(restart_after, 404)
