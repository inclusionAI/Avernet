"""R2C5: Legacy Bot restart recovery and complete cross-service exit."""

from __future__ import annotations

import os

import httpx
import pytest
from avernet_e2e.golden import message_runtime, unique_marker
from avernet_e2e.marker import e2e_case
from avernet_e2e.sim_client import BotAuthorizationRequired, ensure_owner_baseline_bot

from tests.e2e.legacy.bot_support import (
    checked,
    rejected,
    track_legacy_bot,
    track_personal_baas,
)

B = "/api/bots"
R = "/api/resources"
D = "/api/v1/devices"


def _discover_baas_handles(
    baas: httpx.Client,
    *,
    bot_id: str,
    bot_name: str,
    run_id: str,
    device_id: str | None = None,
) -> set[str]:
    """Locate BaaS Bot UUID handles owned by this disposable Bot."""
    handles: set[str] = set()
    if device_id:
        direct = baas.get("/api/v1/bots/" + device_id)
        if direct.status_code == 200:
            handles.add(device_id)
    page = 1
    while True:
        response = baas.get("/api/v1/bots", params={"page": page, "page_size": 100})
        assert response.status_code == 200, f"BaaS list HTTP {response.status_code}"
        page_data = response.json()["data"]
        rows = page_data["items"]
        for row in rows:
            name = str(row.get("name") or "")
            if name == bot_id or bot_id in name or bot_name in name or run_id in name:
                handles.add(str(row["bot_uuid"]))
        if not rows or page * 100 >= page_data.get("total", 0):
            break
        page += 1
    return handles


def _active_baas_devices(baas: httpx.Client, handles: set[str]) -> list[str]:
    """Return active BaaS device IDs across the given Bot handles."""
    active: list[str] = []
    for handle in handles:
        detail = baas.get("/api/v1/bots/" + handle)
        if detail.status_code != 200:
            continue
        devices = baas.get("/api/v1/bots/" + handle + "/devices")
        if devices.status_code != 200:
            continue
        for batch in devices.json().get("data") or []:
            for item in batch.get("items") or []:
                if item.get("status") == "ACTIVE":
                    active.append(
                        str(item.get("device_uuid") or item.get("id") or handle)
                    )
    return active


def _active_backend_devices(legacy_api) -> list[dict]:
    """Collect all ACTIVE device bindings reported by Legacy /api/v1/devices."""
    active: list[dict] = []
    page = 1
    while True:
        data = checked(
            legacy_api(
                "GET",
                D,
                query={"status": "ACTIVE", "page": str(page), "page_size": "100"},
            )
        )
        rows = data.get("items") or []
        active.extend(rows)
        if not rows or page * 100 >= data.get("total", 0):
            break
        page += 1
    return active


@e2e_case(
    id="BACKEND-LEGACY-BOT-RECOVERY-001",
    suite="backend-legacy-bot-recovery-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /api/bots",
        "GET /api/bots/{bot_id}",
        "PATCH /api/bots/{bot_id}/ext",
        "GET /api/bots/{bot_id}/status",
        "GET /api/bots/{bot_id}/engine-config",
        "POST /api/bots/{bot_id}/restart",
        "DELETE /api/bots/{bot_id}",
        "GET /api/bots/by-owner",
        "GET /api/bots/by-ids",
        "PUT /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "GET /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "POST /api/resources/files/mkdir",
        "POST /api/resources/files/upload",
        "GET /api/resources/files/preview",
        "GET /api/resources/files/download",
        "GET /api/v1/devices",
    ],
    summary=(
        "Restart a running Bot via Legacy API, verify device re-readiness, persisted "
        "metadata, rebuilt container I/O and live turn recovery, then delete and verify "
        "Backend and BaaS/device exit"
    ),
)
def test_legacy_bot_restart_and_exit_golden(
    sim_api,
    legacy_api,
    legacy_binary_api,
    resource_registry,
    e2e_recorder,
):
    """Verify Legacy Bot restart recovery (D2/D3) and complete Backend+BaaS exit."""
    ensure_owner_baseline_bot(sim_api, e2e_recorder)

    baas_url = os.environ.get("SIM_BAAS_URL", "").strip()
    baas_tenant = os.environ.get("SIM_BAAS_TENANT", "").strip()
    if not baas_url or not baas_tenant:
        reason = (
            "SIM_BAAS_URL and SIM_BAAS_TENANT are required for cross-service "
            "BaaS/device readback and cleanup"
        )
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)

    # Register BaaS cleanup before Bot creation so LIFO teardown always runs last.
    baas_ids = track_personal_baas(sim_api, resource_registry, e2e_recorder)

    owner = sim_api.staff_id
    query = {"owner_id": owner}
    bot_name = "r2c5-" + sim_api.run_id
    status, envelope = legacy_api(
        "POST",
        B,
        body={
            "bot_name": bot_name,
            "bot_desc": "R2C5 legacy recovery " + sim_api.run_id,
            "engine_type": "openclaw",
        },
    )
    data = (envelope.get("data") or {}) if isinstance(envelope, dict) else {}
    bot_obj = data.get("bot") or {}
    bot_id = str(bot_obj.get("bot_id") or data.get("bot_id") or "")
    if bot_id:
        baas_ids.add(bot_id)
        track_legacy_bot(sim_api, resource_registry, bot_id)
    if (
        isinstance(envelope, dict)
        and envelope.get("error_code") == 401
        and data.get("need_authorization")
    ):
        raise BotAuthorizationRequired(
            "Simulator requires interactive Passport consent"
        )

    e2e_recorder.expect(
        "R2C5 legacy create accepted",
        (status, isinstance(envelope, dict) and envelope.get("success") is True),
        (200, True),
    )
    assert bot_id, "legacy POST /api/bots must return a disposable bot_id"

    bot_path = B + "/" + bot_id
    identity_soul = f"/api/identity/staff/{owner}/bot/{bot_id}/SOUL.md"
    file_locator = {"bot_id": bot_id, "owner_id": owner, "engine_type": "openclaw"}
    root_dir = "r2c5-" + sim_api.run_id
    file_path = root_dir + "/receipt.txt"
    marker = unique_marker()
    soul_content = (
        f"You are an R2C5 recovery verification assistant. Receipt code: {marker}\n"
    )
    file_bytes = f"r2c5-persisted-{marker}\n".encode()

    def wait_legacy_ready(desc: str) -> dict:
        def probe():
            code, payload = legacy_api("GET", bot_path + "/status", query=query)
            if code in (502, 503, 504):
                return False, code
            assert code == 200 and payload.get("success") is True, (
                f"GET {bot_path}/status: HTTP {code} error_code={payload.get('error_code')}"
            )
            row = payload["data"]
            assert row.get("bot_status") != "FAILED", (
                f"Bot entered FAILED during {desc}: {row.get('error_message')}"
            )
            ready = (
                row.get("is_ready") is True
                and row.get("bot_status") == "ACTIVE"
                and row.get("binding_status") == "ACTIVE"
                and bool(row.get("device_id"))
            )
            return ready, row

        return sim_api.wait_until(probe, timeout=300, interval=3.0, desc=desc)

    def read_engine_config(desc: str) -> dict:
        def probe():
            code, payload = legacy_api("GET", bot_path + "/engine-config", query=query)
            if code in (502, 503, 504) or (
                code == 200 and payload.get("error_code") == 503
            ):
                return False, payload.get("error_code") if isinstance(
                    payload, dict
                ) else code
            cfg = checked((code, payload))
            return isinstance(cfg, dict), cfg

        return sim_api.wait_until(probe, timeout=120, interval=2.0, desc=desc)

    def read_identity_soul(desc: str) -> str:
        def probe():
            code, payload = legacy_api("GET", identity_soul)
            if code in (502, 503, 504):
                return False, code
            assert code == 200 and payload.get("success") is True, (
                f"GET {identity_soul}: HTTP {code}"
            )
            return True, payload["content"]

        return sim_api.wait_until(probe, timeout=120, interval=2.0, desc=desc)

    def download_workspace_file(target_path: str, desc: str) -> bytes:
        def probe():
            resp = legacy_binary_api.get(
                R + "/files/download",
                params={**file_locator, "path": target_path},
            )
            if resp.status_code in (502, 503, 504):
                return False, resp.status_code
            assert resp.status_code == 200, f"download HTTP {resp.status_code}"
            return True, resp.content

        return sim_api.wait_until(probe, timeout=120, interval=2.0, desc=desc)

    def preview_workspace_file(target_path: str, desc: str) -> str:
        def probe():
            resp = legacy_binary_api.get(
                R + "/files/preview",
                params={**file_locator, "path": target_path},
            )
            if resp.status_code in (502, 503, 504):
                return False, resp.status_code
            assert resp.status_code == 200, f"preview HTTP {resp.status_code}"
            return True, resp.json()["data"]["content"]

        return sim_api.wait_until(probe, timeout=120, interval=2.0, desc=desc)

    with httpx.Client(
        base_url=baas_url,
        params={"tenant": baas_tenant},
        timeout=60,
        trust_env=False,
    ) as baas:
        # 1. Wait for initial READY and verify pre-restart Backend + BaaS state.
        pre_status = wait_legacy_ready("R2C5 initial Bot ready")
        e2e_recorder.expect(
            "R2C5 initial status ready",
            (
                pre_status["is_ready"],
                pre_status["bot_status"],
                pre_status["binding_status"],
            ),
            (True, "ACTIVE", "ACTIVE"),
        )

        handles = _discover_baas_handles(
            baas,
            bot_id=bot_id,
            bot_name=bot_name,
            run_id=sim_api.run_id,
            device_id=pre_status.get("device_id"),
        )
        e2e_recorder.expect("R2C5 pre-restart BaaS handle found", bool(handles), True)
        pre_baas_devices = sim_api.wait_until(
            lambda: (bool(devs := _active_baas_devices(baas, handles)), devs),
            timeout=120,
            interval=2.0,
            desc="R2C5 pre-restart BaaS active device",
        )
        e2e_recorder.expect(
            "R2C5 pre-restart BaaS active device", bool(pre_baas_devices), True
        )

        # 2. Persist metadata, persona SOUL.md and a workspace file via Legacy API.
        checked(
            legacy_api(
                "PATCH", bot_path + "/ext", query=query, body={"r2c5_marker": marker}
            )
        )
        pre_detail = checked(legacy_api("GET", bot_path, query=query))
        e2e_recorder.expect(
            "R2C5 pre-restart ext persisted",
            (pre_detail.get("ext") or {}).get("r2c5_marker"),
            marker,
        )

        pre_config = read_engine_config("R2C5 pre-restart engine config")
        e2e_recorder.expect(
            "R2C5 pre-restart engine config readable",
            isinstance(pre_config, dict),
            True,
        )

        put_code, put_payload = legacy_api(
            "PUT", identity_soul, body={"content": soul_content}
        )
        e2e_recorder.expect(
            "R2C5 pre-restart SOUL written",
            (put_code, put_payload.get("success")),
            (200, True),
        )
        e2e_recorder.expect(
            "R2C5 pre-restart SOUL readback",
            read_identity_soul("R2C5 pre-restart SOUL readback"),
            soul_content,
        )

        mkdir_resp = legacy_binary_api.post(
            R + "/files/mkdir", params=file_locator, data={"path": root_dir}
        )
        assert mkdir_resp.status_code == 200 and mkdir_resp.json()["success"] is True
        upload_resp = legacy_binary_api.post(
            R + "/files/upload",
            params={**file_locator, "path": root_dir},
            files={"files": ("receipt.txt", file_bytes, "application/octet-stream")},
        )
        assert upload_resp.status_code == 200 and upload_resp.json()["success"] is True
        e2e_recorder.expect(
            "R2C5 pre-restart file bytes",
            download_workspace_file(file_path, "R2C5 pre-restart file download")
            == file_bytes,
            True,
        )

        # 3. Trigger restart/recovery via Legacy POST /api/bots/{bot_id}/restart.
        restart_code, restart_env = legacy_api(
            "POST", bot_path + "/restart", query=query, body={}
        )
        e2e_recorder.expect(
            "R2C5 legacy restart accepted",
            restart_code in (200, 202)
            and isinstance(restart_env, dict)
            and restart_env.get("success") is True,
            True,
        )

        post_status = wait_legacy_ready("R2C5 post-restart Bot ready")
        e2e_recorder.expect(
            "R2C5 post-restart status ready",
            (
                post_status["is_ready"],
                post_status["bot_status"],
                post_status["binding_status"],
            ),
            (True, "ACTIVE", "ACTIVE"),
        )

        handles |= _discover_baas_handles(
            baas,
            bot_id=bot_id,
            bot_name=bot_name,
            run_id=sim_api.run_id,
            device_id=post_status.get("device_id"),
        )
        post_baas_devices = sim_api.wait_until(
            lambda: (bool(devs := _active_baas_devices(baas, handles)), devs),
            timeout=180,
            interval=3.0,
            desc="R2C5 post-restart BaaS active device",
        )
        e2e_recorder.expect(
            "R2C5 post-restart BaaS active device", bool(post_baas_devices), True
        )

        # 4. Verify persisted Backend metadata, BaaS/device alignment, and real D3
        # business recovery on the rebuilt container.
        # Simulator architecture boundary: POST /api/bots/{bot_id}/restart destroys
        # the old Pod via BaaS and provisions a fresh container. Simulator explicitly
        # sets ENABLE_OSS_SYNC=false in simulator_bootstrap.py and personal Bot
        # /home/admin has no cross-Pod NAS mount, so container-local SOUL.md and
        # workspace files written before restart do not persist across Pod rebuilds.
        post_detail = checked(legacy_api("GET", bot_path, query=query))
        post_binding_id = post_detail.get("binding_id")
        post_device_id = str(post_status.get("device_id") or "")
        e2e_recorder.expect(
            "R2C5 post-restart device_id aligned",
            (post_detail.get("device_binding") or {}).get("device_id"),
            post_device_id,
        )
        e2e_recorder.expect(
            "R2C5 post-restart ext retained",
            (post_detail.get("ext") or {}).get("r2c5_marker"),
            marker,
        )
        post_config = read_engine_config("R2C5 post-restart engine config")
        e2e_recorder.expect(
            "R2C5 post-restart engine config readable",
            isinstance(post_config, dict),
            True,
        )

        post_marker = unique_marker()
        post_soul_content = f"You are an R2C5 post-restart recovery assistant. Receipt code: {post_marker}\n"
        post_put_code, post_put_payload = legacy_api(
            "PUT", identity_soul, body={"content": post_soul_content}
        )
        e2e_recorder.expect(
            "R2C5 post-restart SOUL written",
            (post_put_code, post_put_payload.get("success")),
            (200, True),
        )
        e2e_recorder.expect(
            "R2C5 post-restart SOUL readback",
            read_identity_soul("R2C5 post-restart SOUL readback"),
            post_soul_content,
        )

        post_root_dir = "r2c5-post-" + sim_api.run_id
        post_seed_path = post_root_dir + "/seed.txt"
        post_receipt_path = post_root_dir + "/receipt.txt"
        post_seed_text = f"r2c5-recovered-{post_marker}"
        post_seed_bytes = post_seed_text.encode("utf-8")

        post_mkdir = legacy_binary_api.post(
            R + "/files/mkdir", params=file_locator, data={"path": post_root_dir}
        )
        assert post_mkdir.status_code == 200 and post_mkdir.json()["success"] is True
        post_upload = legacy_binary_api.post(
            R + "/files/upload",
            params={**file_locator, "path": post_root_dir},
            files={"files": ("seed.txt", post_seed_bytes, "application/octet-stream")},
        )
        assert post_upload.status_code == 200 and post_upload.json()["success"] is True
        e2e_recorder.expect(
            "R2C5 post-restart seed preview",
            preview_workspace_file(post_seed_path, "R2C5 post-restart seed preview"),
            post_seed_text,
        )
        e2e_recorder.expect(
            "R2C5 post-restart seed download bytes",
            download_workspace_file(post_seed_path, "R2C5 post-restart seed download")
            == post_seed_bytes,
            True,
        )

        with message_runtime(
            sim_api, f"/openapi/v1/bots/{bot_id}", resource_registry, e2e_recorder
        ) as (send, _, _, _):
            turn = send(
                f"Read workspace file {post_seed_path}. Write only its exact content to "
                f"workspace file {post_receipt_path}, without a newline, and reply with "
                "only that exact content. Use file tools; do not invent the value."
            )
        e2e_recorder.expect(
            "R2C5 post-restart live turn echoes marker",
            post_marker in turn["result"]["content"],
            True,
        )
        e2e_recorder.expect(
            "R2C5 post-restart receipt preview",
            preview_workspace_file(
                post_receipt_path, "R2C5 post-restart receipt preview"
            ).strip(),
            post_seed_text,
        )
        e2e_recorder.expect(
            "R2C5 post-restart receipt download bytes",
            download_workspace_file(
                post_receipt_path, "R2C5 post-restart receipt download"
            )
            .decode("utf-8")
            .strip(),
            post_seed_text,
        )

        # 5. Delete via Legacy DELETE /api/bots/{bot_id} and verify full cross-service exit.
        checked(legacy_api("DELETE", bot_path, query=query))

        for method, suffix in (("GET", ""), ("GET", "/status"), ("POST", "/restart")):
            code, payload = legacy_api(
                method,
                bot_path + suffix,
                query=query,
                body={} if method == "POST" else None,
            )
            assert code == 200
            rejected(payload, 404)
        e2e_recorder.expect(
            "R2C5 deleted Bot absent from legacy inventory",
            bot_id
            not in [
                row["bot_id"]
                for row in checked(legacy_api("GET", B + "/by-owner"))["items"]
            ],
            True,
        )
        e2e_recorder.expect(
            "R2C5 deleted Bot absent from by-ids",
            checked(legacy_api("GET", B + "/by-ids", query={"bot_ids": bot_id}))[
                "items"
            ],
            [],
        )
        e2e_recorder.expect(
            "R2C5 deleted Bot OpenAPI 404", sim_api.get_bot(bot_id)[0], 404
        )

        soul_after_code, _ = legacy_api("GET", identity_soul)
        e2e_recorder.expect(
            "R2C5 deleted Bot identity detached",
            soul_after_code in (404, 409),
            True,
            note=f"HTTP {soul_after_code}",
        )

        released_device_ids = {
            dev
            for dev in (pre_status.get("device_id"), post_status.get("device_id"))
            if dev
        }
        active_devices = _active_backend_devices(legacy_api)
        e2e_recorder.expect(
            "R2C5 deleted Bot device released in Backend",
            any(
                (post_binding_id is not None and row.get("id") == post_binding_id)
                or row.get("device_id") in released_device_ids
                for row in active_devices
            ),
            False,
        )

        def baas_exited():
            pending = 0
            for handle in handles:
                path = "/api/v1/bots/" + handle
                detail = baas.get(path)
                devices = baas.get(path + "/devices")
                if detail.status_code == devices.status_code == 404:
                    continue
                assert detail.status_code in (200, 404) and devices.status_code in (
                    200,
                    404,
                ), (
                    f"unexpected BaaS status detail={detail.status_code} devices={devices.status_code}"
                )
                pending += 1
            return pending == 0, pending

        e2e_recorder.expect(
            "R2C5 BaaS Bot and devices exited (404)",
            sim_api.wait_until(
                baas_exited,
                timeout=300,
                interval=3.0,
                desc="R2C5 BaaS Bot and devices exited after legacy delete",
            ),
            0,
        )
