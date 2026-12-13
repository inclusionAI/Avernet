"""Live provider lifecycle and public readback for a disposable Simulator Bot."""

import os
import shlex
from time import monotonic, sleep
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
import pytest
from avernet_e2e.marker import e2e_case

from .http_contract import expect_json

BOT_ROOT = "/api/v1/bots"
PUBLISH_ROOT = "/api/v1/publishes"
TERMINAL = {"SUCCESS", "FAILED", "REJECTED", "REVOKED"}


@pytest.fixture
def runtime_seed(e2e_recorder):
    tenant = os.environ.get("SIM_BAAS_TENANT", "").strip()
    template = os.environ.get("SIM_BAAS_TEMPLATE_UUID", "").strip()
    if not tenant or not template:
        e2e_recorder.mark_not_run(
            "SIM_BAAS_TENANT and SIM_BAAS_TEMPLATE_UUID are required"
        )
        pytest.skip(
            "configure a disposable Simulator tenant and a live provider template"
        )

    return tenant, template


@e2e_case(
    id="BAAS-RUNTIME-001",
    layer="simulator",
    suite="baas-lifecycle",
    state="draft",
    covers=[
        "GET /api/v1/tenants/{name}",
        "GET /api/v1/device-templates/{template_uuid}",
        "POST /api/v1/paas/devices/{paas_device_id}/commands",
        "POST /api/v1/bots",
        "GET /api/v1/bots/{bot_uuid}",
        "POST /api/v1/bots/{bot_uuid}/update",
        "POST /api/v1/bots/{bot_uuid}/scale",
        "POST /api/v1/bots/{bot_uuid}/stop",
        "POST /api/v1/bots/{bot_uuid}/restart",
        "POST /api/v1/bots/{bot_uuid}/destroy",
        "GET /api/v1/bots/{bot_uuid}/devices",
        "GET /api/v1/bots/{bot_uuid}/device-status",
        "GET /api/v1/devices/{device_uuid}",
        "GET /api/v1/paas/devices/{paas_device_id}/info",
        "GET /api/v1/bots/{bot_uuid}/ws-info",
        "GET /api/v1/bots/{bot_uuid}/http-info",
        "GET /api/v1/paas/devices/{paas_device_id}/ws-info",
        "PUT /api/v1/paas/devices/{paas_device_id}/outbound-rule",
        "GET /api/v1/publishes/{publish_id}",
        "GET /api/v1/publishes/{publish_id}/progress",
        "POST /api/v1/publishes/{publish_id}/approve",
        "POST /api/v1/publishes/{publish_id}/reject",
    ],
    summary="Drive a real publish, verify live devices, scale and restart the Bot, and reconcile provider cleanup",
)
def test_bot_publish_and_runtime(
    simulator_baas, runtime_seed, resource_registry, e2e_recorder
):
    tenant, template = runtime_seed

    # Read real Simulator seed contracts before any mutation; never create an
    # in-process Local template and mistake it for a provider-backed template.
    tenant_row = expect_json(simulator_baas("GET", f"/api/v1/tenants/{tenant}"))["data"]
    template_row = expect_json(
        simulator_baas(
            "GET", f"/api/v1/device-templates/{template}", params={"tenant": tenant}
        )
    )["data"]
    e2e_recorder.expect("seed tenant identity", tenant_row["name"], tenant)
    e2e_recorder.expect(
        "online template belongs to tenant",
        (template_row["tenant"], template_row["template_uuid"], template_row["status"]),
        (tenant, template, "ONLINE"),
    )
    try:
        for via_gateway in (False, True):
            simulator_baas("GET", "/health", gateway=via_gateway).raise_for_status()
    except httpx.HTTPError as exc:
        e2e_recorder.mark_blocked(
            f"Simulator health preflight failed ({type(exc).__name__})"
        )
        raise

    operator = "e2e-" + e2e_recorder.case_run_id

    def call(method, path, status=200, **kwargs):
        return expect_json(
            simulator_baas(method, path, params={"tenant": tenant}, **kwargs), status
        )

    def data(method, path, **kwargs):
        return call(method, path, **kwargs)["data"]

    def operation(path, **body):
        return data(
            "POST", path, json={"operator": operator, "request_id": uuid4().hex, **body}
        )

    def publish_path(publish_id):
        return f"{PUBLISH_ROOT}/{publish_id}"

    def wait_terminal(publish_id, *, approve=False):
        path = publish_path(publish_id)
        deadline = monotonic() + 90
        while monotonic() < deadline:
            detail = data("GET", path)
            status = detail["status"]
            if status in TERMINAL:
                return status
            if approve and status in {"PENDING", "APPROVING"}:
                operation(path + "/approve")
            sleep(1)
        pytest.fail(
            f"publish {publish_id} did not reach a terminal state within 90 seconds"
        )

    bot = operation(BOT_ROOT, name=operator, template_uuid=template, device_count=1)
    bot_uuid = bot["bot_uuid"]
    bot_path = f"{BOT_ROOT}/{bot_uuid}"
    active_publish = bot["publish_id"]
    destroyed = False

    def destroy_bot():
        nonlocal destroyed
        if destroyed:
            return
        path = publish_path(active_publish)
        status = data("GET", path)["status"]
        if status in {"PENDING", "APPROVING"}:
            operation(path + "/reject", reason="E2E teardown")
        elif status not in TERMINAL:
            wait_terminal(active_publish)
        result = operation(bot_path + "/destroy", auto_approve_publish=True)
        assert wait_terminal(result["publish_id"]) == "SUCCESS"
        assert call("GET", bot_path, 404)["detail"]["error_code"] == "BOT_NOT_FOUND"
        destroyed = True

    resource_registry.register("Bot", bot_uuid, destroy_bot)

    devices = set()
    provider_by_device = {}
    providers = set()

    def register_device(device):
        uuid = device["device_uuid"]
        if uuid not in devices:
            devices.add(uuid)
            device_path = f"/api/v1/devices/{uuid}"

            def verify_device_cleanup():
                destroy_bot()  # The public Bot destroy operation owns bound devices.
                assert (
                    call("GET", device_path, 404)["detail"]["error"]
                    == "DEVICE_NOT_FOUND"
                )
                assert uuid in provider_by_device, (
                    "provider identity unavailable for cleanup readback"
                )

            resource_registry.register("Device", uuid, verify_device_cleanup)

        provider_id = device["provider_device_id"]
        if provider_id:
            provider_by_device[uuid] = provider_id
        if provider_id and provider_id not in providers:
            providers.add(provider_id)
            provider_path = f"/api/v1/paas/devices/{quote(provider_id, safe='@')}/info"

            def verify_provider_cleanup():
                destroy_bot()
                deadline = monotonic() + 15
                while monotonic() < deadline:
                    response = simulator_baas("GET", provider_path)
                    if response.status_code == 404:
                        return
                    sleep(1)
                expect_json(response, 404)

            resource_registry.register(
                "Provider device", provider_id, verify_provider_cleanup
            )

    def observe_devices():
        batches = data("GET", bot_path + "/devices")
        rows = [row for batch in batches for row in batch["items"]]
        for row in rows:
            register_device(row)
        return [row for row in rows if row["status"] == "ACTIVE"]

    def verify_online(expected_count):
        rows = observe_devices()
        e2e_recorder.expect("active device count", len(rows), expected_count)
        e2e_recorder.expect(
            "unique active device identities",
            len({row["device_uuid"] for row in rows}),
            expected_count,
        )
        e2e_recorder.expect(
            "unique active provider identities",
            len({row["provider_device_id"] for row in rows}),
            expected_count,
        )
        state = data("GET", bot_path + "/device-status")
        e2e_recorder.expect(
            "aggregate device state",
            (state["bot_uuid"], state["active_count"], state["device_status"]),
            (bot_uuid, expected_count, "ALL_ONLINE"),
        )
        for row in rows:
            detail = data("GET", f"/api/v1/devices/{row['device_uuid']}")
            e2e_recorder.expect(
                "device tenant and status",
                (detail["tenant"], detail["status"]),
                (tenant, "ACTIVE"),
            )
            provider_id = row["provider_device_id"]
            assert provider_id
            e2e_recorder.expect(
                "provider identity matches device detail",
                detail["provider_device_id"],
                provider_id,
            )
            provider = data(
                "GET", f"/api/v1/paas/devices/{quote(provider_id, safe='@')}/info"
            )
            e2e_recorder.expect(
                "provider owns a live sandbox identity",
                bool(provider["sandbox_id"]),
                True,
            )
            receipt = operator + ":" + row["device_uuid"]
            execution = data(
                "POST",
                f"/api/v1/paas/devices/{quote(provider_id, safe='@')}/commands",
                json={"cmd": "printf %s " + shlex.quote(receipt)},
            )
            e2e_recorder.expect(
                "live provider command succeeded", execution["exit_code"], 0
            )
            e2e_recorder.expect(
                "live provider command receipt", execution["stdout"], receipt
            )

        return rows

    try:
        initial = publish_path(active_publish)
        e2e_recorder.expect(
            "initial publication is gated", data("GET", initial)["status"], "PENDING"
        )
        conflict = call(
            "POST",
            bot_path + "/scale",
            409,
            json={
                "operator": operator,
                "request_id": uuid4().hex,
                "target_count": 2,
            },
        )
        e2e_recorder.expect(
            "concurrent publish conflict",
            conflict["detail"]["error_code"],
            "PUBLISH_CONFLICT",
        )
        try:
            create_status = wait_terminal(active_publish, approve=True)
        finally:
            observe_devices()
        e2e_recorder.expect("create completed", create_status, "SUCCESS")
        approved_again = operation(initial + "/approve")
        e2e_recorder.expect(
            "repeated approval keeps the completed publish",
            (approved_again["id"], approved_again["status"]),
            (active_publish, "SUCCESS"),
        )
        progress = data("GET", initial + "/progress")
        e2e_recorder.expect("readable publish progress", progress["status"], "SUCCESS")
        verify_online(1)

        operation(bot_path + "/update", description="updated through the public API")
        e2e_recorder.expect(
            "description readback",
            data("GET", bot_path)["description"],
            "updated through the public API",
        )
        for action, body in (
            ("scale", {"target_count": 2}),
            ("stop", {}),
            ("restart", {}),
        ):
            active_publish = operation(
                bot_path + "/" + action, auto_approve_publish=True, **body
            )["publish_id"]
            try:
                status = wait_terminal(active_publish)
            finally:
                observe_devices()
            e2e_recorder.expect(action + " completed", status, "SUCCESS")
            if action == "stop":
                observe_devices()
                e2e_recorder.expect(
                    "stopped devices",
                    data("GET", bot_path + "/device-status")["active_count"],
                    0,
                )
            else:
                verify_online(2)
        # Use one of the restarted devices for both Bot- and provider-level operations.
        device = verify_online(2)[0]
        provider_id = device["provider_device_id"]
        provider_path = f"/api/v1/paas/devices/{quote(provider_id, safe='@')}"
        connection = {"port": 18789, "path": "/"}
        selection = {**connection, "device_uuid": device["device_uuid"]}
        bot_ws = data("GET", bot_path + "/ws-info", params=selection)
        bot_http = data("GET", bot_path + "/http-info", params=selection)
        provider_ws = data("GET", provider_path + "/ws-info", params=connection)
        e2e_recorder.expect(
            "Bot WS and HTTP resolve the selected provider device",
            (bot_ws["device_id"] == provider_id, bot_http["device_id"] == provider_id),
            (True, True),
        )
        e2e_recorder.expect(
            "direct WS and Bot WS resolve the same target",
            provider_ws["target"] == bot_ws["target"],
            True,
        )
        e2e_recorder.expect(
            "connection URLs match their protocols",
            (
                urlsplit(provider_ws["ws_url"]).scheme in {"ws", "wss"},
                urlsplit(bot_http["http_url"]).scheme in {"http", "https"},
            ),
            (True, True),
        )

        rule = {
            "header_operation_rules": [
                {
                    "domains": ["example.test"],
                    "action": "set",
                    "header_name": "x-e2e-probe",
                    "value": "e2e",
                }
            ]
        }
        updated = data("PUT", provider_path + "/outbound-rule", json=rule)
        e2e_recorder.expect("provider accepts the outbound rule", updated["success"], True)
        command = data(
            "POST", provider_path + "/commands", json={"cmd": "printf e2e-provider"}
        )
        e2e_recorder.expect(
            "the selected device runs a command after the rule update",
            (command["exit_code"], command["stdout"].strip()),
            (0, "e2e-provider"),
        )
    finally:
        try:
            observe_devices()
        finally:
            destroy_bot()
