from time import monotonic, sleep
from uuid import uuid4

import pytest
from avernet_e2e.marker import e2e_case

from .http_contract import expect_json


@e2e_case(
    id="BAAS-BOT-001",
    layer="service-api",
    suite="baas-lifecycle",
    state="ready",
    covers=[
        "POST /api/v1/bots",
        "GET /api/v1/bots/{bot_uuid}",
        "GET /api/v1/bots/{bot_uuid}/device-status",
        "GET /api/v1/bots/{bot_uuid}/start-progress",
        "GET /api/v1/publishes/{publish_id}",
        "GET /api/v1/publishes/{publish_id}/progress",
    ],
    summary="Reject invalid Bot creation and distinguish missing Bot, startup and publish state",
)
def test_bot_and_publish_guards(baas_api, resource_registry, e2e_recorder):
    tenant = "e2e-" + e2e_recorder.case_run_id
    bot_uuid = uuid4().hex
    query = {"params": {"tenant": tenant}}
    bots = "/api/v1/bots"
    invalid = expect_json(
        baas_api.post(
            bots,
            **query,
            json={
                "name": tenant,
                "request_id": uuid4().hex,
                "template_uuid": tenant,
                "device_count": 0,
                "operator": tenant,
            },
        ),
        422,
    )
    e2e_recorder.expect(
        "invalid replica field", invalid["detail"][0]["loc"], ["body", "device_count"]
    )
    for suffix in ("", "/device-status", "/start-progress"):
        missing = expect_json(baas_api.get(f"{bots}/{bot_uuid}{suffix}", **query), 404)[
            "detail"
        ]
        e2e_recorder.expect(
            "missing Bot " + suffix,
            missing.get("error_code", missing.get("error")),
            "BOT_NOT_FOUND",
        )
    publish = "/api/v1/publishes/0"
    for suffix in ("", "/progress"):
        missing = expect_json(baas_api.get(publish + suffix, **query), 404)["detail"]
        e2e_recorder.expect(
            "missing publish " + suffix, missing["error_code"], "PUBLISH_NOT_FOUND"
        )


@e2e_case(
    id="BAAS-TRANSPORT-001",
    layer="service-api",
    suite="baas-transport",
    state="ready",
    covers=[
        "POST /api/v1/bots/{tenant}/{bot_uuid}/execute-command",
        "POST /api/v1/bots/{tenant}/{bot_uuid}/open-folder",
        "GET /api/v1/bots/{tenant}/{bot_uuid}/files/transfers/{transfer_id}",
        "GET /api/v1/bots/{bot_uuid}/http-info",
        "GET /api/v1/bots/{bot_uuid}/ws-info",
    ],
    summary="Reject an invalid connection port and resolve the same missing Bot across transport surfaces",
)
def test_missing_bot_transport_guards(baas_api, resource_registry, e2e_recorder):
    tenant = "e2e-" + e2e_recorder.case_run_id
    bot_uuid = uuid4().hex
    scoped = f"/api/v1/bots/{tenant}/{bot_uuid}"
    bot = f"/api/v1/bots/{bot_uuid}"
    params = {"tenant": tenant, "port": 0, "path": "/health"}
    invalid = expect_json(baas_api.get(bot + "/http-info", params=params), 422)
    e2e_recorder.expect("port bound", invalid["detail"][0]["loc"], ["query", "port"])

    responses = (
        baas_api.post(scoped + "/execute-command", json={"cmd": "printf e2e"}),
        baas_api.post(scoped + "/open-folder"),
        baas_api.get(scoped + f"/files/transfers/{uuid4().hex}"),
        baas_api.get(bot + "/http-info", params={**params, "port": 80}),
        baas_api.get(bot + "/ws-info", params={**params, "port": 80}),
    )
    for response in responses:
        detail = expect_json(response, 404)["detail"]
        e2e_recorder.expect(
            response.request.url.path,
            (detail["error"], detail["bot_uuid"]),
            ("BOT_NOT_FOUND", bot_uuid),
        )


@pytest.fixture
def pending_bot(baas_api, resource_registry, e2e_recorder):
    # The shipped SQLite overlay provides a read-only baseline tenant and templates.
    tenants = expect_json(baas_api.get("/api/v1/tenants"))["data"]["items"]
    tenant = next(
        row["name"]
        for row in tenants
        if expect_json(
            baas_api.get(
                "/api/v1/device-templates/online", params={"tenant": row["name"]}
            )
        )["data"]["items"]
    )
    params = {"tenant": tenant}
    template = expect_json(
        baas_api.get("/api/v1/device-templates/online", params=params)
    )["data"]["items"][0]["template_uuid"]
    operator = "e2e-" + e2e_recorder.case_run_id

    def post(path, status=200, **body):
        return expect_json(
            baas_api.post(
                path,
                params=params,
                json={"operator": operator, "request_id": uuid4().hex, **body},
            ),
            status,
        )

    bot = post("/api/v1/bots", name=operator, template_uuid=template)["data"]
    bot_path = f"/api/v1/bots/{bot['bot_uuid']}"
    publish_path = f"/api/v1/publishes/{bot['publish_id']}"

    def reject():
        return post(publish_path + "/reject", reason="E2E test")["data"]

    removed = False

    def remove_bot():
        nonlocal removed
        if removed:
            return
        state = expect_json(baas_api.get(publish_path, params=params))["data"]["status"]
        if state == "PENDING":
            reject()
        post(bot_path + "/destroy", auto_approve_publish=True)
        deadline = monotonic() + 5
        while monotonic() < deadline:
            response = baas_api.get(bot_path, params=params)
            if response.status_code == 404:
                assert response.json()["detail"]["error_code"] == "BOT_NOT_FOUND"
                removed = True
                return
            expect_json(response)
            sleep(0.05)
        pytest.fail("destroyed Bot remained visible")

    resource_registry.register("Bot", bot["bot_uuid"], remove_bot)

    def register_device(device_uuid):
        def remove_device():
            remove_bot()
            detail = expect_json(baas_api.get(f"/api/v1/devices/{device_uuid}"), 404)[
                "detail"
            ]
            assert detail["error"] == "DEVICE_NOT_FOUND"

        resource_registry.register("Device", device_uuid, remove_device)

    device_lists = expect_json(baas_api.get(bot_path + "/devices", params=params))[
        "data"
    ]
    for batch in device_lists:
        for device in batch["items"]:
            register_device(device["device_uuid"])
    return bot, post, reject


@e2e_case(
    id="BAAS-BOT-002",
    layer="service-api",
    suite="baas-lifecycle",
    state="ready",
    covers=[
        "GET /api/v1/tenants",
        "GET /api/v1/device-templates/online",
        "GET /api/v1/bots/{bot_uuid}/devices",
        "GET /api/v1/devices/{device_uuid}",
        "POST /api/v1/bots",
        "GET /api/v1/bots/{bot_uuid}",
        "POST /api/v1/bots/{bot_uuid}/scale",
        "POST /api/v1/bots/{bot_uuid}/destroy",
        "GET /api/v1/publishes/{publish_id}",
        "GET /api/v1/publishes/{publish_id}/progress",
        "POST /api/v1/publishes/{publish_id}/reject",
    ],
    summary="Reject a competing scale while creation awaits approval, then reject the publish and remove the Bot",
)
def test_pending_publish_blocks_scale(
    baas_api, pending_bot, resource_registry, e2e_recorder
):
    bot, post, reject = pending_bot
    params = {"tenant": bot["tenant"]}
    bot_path = f"/api/v1/bots/{bot['bot_uuid']}"
    publish_path = f"/api/v1/publishes/{bot['publish_id']}"
    pending = expect_json(baas_api.get(publish_path, params=params))["data"]
    e2e_recorder.expect("create publish gate", pending["status"], "PENDING")
    conflict = post(bot_path + "/scale", 409, target_count=2)
    e2e_recorder.expect(
        "scale collision", conflict["detail"]["error_code"], "PUBLISH_CONFLICT"
    )
    e2e_recorder.expect("reject response", reject()["status"], "REJECTED")
    progress = expect_json(baas_api.get(publish_path + "/progress", params=params))[
        "data"
    ]
    e2e_recorder.expect(
        "publish progress reflects the rejected operation",
        (progress["publish_id"], progress["status"]),
        (bot["publish_id"], "REJECTED"),
    )
    detail = expect_json(baas_api.get(bot_path, params=params))["data"]
    e2e_recorder.expect(
        "competing scale did not change desired count", detail["replica_desired"], 1
    )


@e2e_case(
    id="BAAS-BOT-003",
    layer="service-api",
    suite="baas-lifecycle",
    state="ready",
    covers=[
        "GET /api/v1/tenants",
        "POST /api/v1/tenants",
        "GET /api/v1/tenants/{name}",
        "DELETE /api/v1/tenants/{name}",
        "GET /api/v1/device-templates/online",
        "GET /api/v1/bots/{bot_uuid}/devices",
        "GET /api/v1/devices/{device_uuid}",
        "GET /api/v1/bots",
        "POST /api/v1/bots",
        "GET /api/v1/bots/{bot_uuid}",
        "GET /api/v1/bots/{bot_id}/detail-by-id",
        "GET /api/v1/bots/{bot_uuid}/publishes",
        "POST /api/v1/bots/{bot_uuid}/destroy",
        "GET /api/v1/publishes/{publish_id}",
        "GET /api/v1/publishes/{publish_id}/progress",
        "POST /api/v1/publishes/{publish_id}/reject",
    ],
    summary="Hide an existing Bot and publish from a second tenant while preserving the owner's readback",
)
def test_bot_and_publish_tenant_isolation(
    baas_api, pending_bot, resource_registry, e2e_recorder
):
    bot, _, _ = pending_bot
    other = "e2e-other-" + e2e_recorder.case_run_id
    tenant_path = f"/api/v1/tenants/{other}"
    expect_json(baas_api.post("/api/v1/tenants", json={"name": other}), 201)

    def remove_tenant():
        expect_json(baas_api.delete(tenant_path))
        assert (
            expect_json(baas_api.get(tenant_path), 404)["detail"]["error_code"]
            == "TENANT_NOT_FOUND"
        )

    resource_registry.register("tenant", other, remove_tenant)
    bot_id = bot["bot_uuid"]
    bot_path = f"/api/v1/bots/{bot_id}"
    history_path = bot_path + "/publishes"
    progress_path = f"/api/v1/publishes/{bot['publish_id']}/progress"
    numeric_detail_path = f"/api/v1/bots/{bot['id']}/detail-by-id"
    owner = {"tenant": bot["tenant"]}
    outsider = {"tenant": other}

    def inventory(params):
        return expect_json(
            baas_api.get("/api/v1/bots", params={**params, "page_size": 100})
        )["data"]["items"]

    e2e_recorder.expect(
        "owner inventory includes Bot",
        any(row["bot_uuid"] == bot_id for row in inventory(owner)),
        True,
    )
    e2e_recorder.expect("second tenant inventory is empty", inventory(outsider), [])
    missing_bot = expect_json(baas_api.get(bot_path, params=outsider), 404)
    e2e_recorder.expect(
        "cross-tenant Bot detail", missing_bot["detail"]["error_code"], "BOT_NOT_FOUND"
    )
    missing_by_id = expect_json(baas_api.get(numeric_detail_path, params=outsider), 404)
    e2e_recorder.expect(
        "cross-tenant numeric Bot detail",
        missing_by_id["detail"]["error_code"],
        "BOT_NOT_FOUND",
    )
    missing_history = expect_json(baas_api.get(history_path, params=outsider), 404)
    e2e_recorder.expect(
        "cross-tenant Bot publish history",
        missing_history["detail"]["error_code"],
        "BOT_NOT_FOUND",
    )
    missing_progress = expect_json(baas_api.get(progress_path, params=outsider), 404)
    e2e_recorder.expect(
        "cross-tenant publish progress",
        missing_progress["detail"]["error_code"],
        "PUBLISH_NOT_FOUND",
    )

    detail = expect_json(baas_api.get(bot_path, params=owner))["data"]
    numeric_detail = expect_json(baas_api.get(numeric_detail_path, params=owner))[
        "data"
    ]
    progress = expect_json(baas_api.get(progress_path, params=owner))["data"]
    history = expect_json(baas_api.get(history_path, params=owner))["data"]
    e2e_recorder.expect(
        "owner publish history matches the workflow progress",
        [(row["id"], row["bot_id"], row["status"]) for row in history],
        [(progress["publish_id"], bot["id"], progress["status"])],
    )
    e2e_recorder.expect(
        "numeric and UUID Bot lookups resolve the same owner resource",
        (numeric_detail["id"], numeric_detail["bot_uuid"], numeric_detail["tenant"]),
        (detail["id"], detail["bot_uuid"], detail["tenant"]),
    )
    e2e_recorder.expect(
        "owner Bot stays visible",
        (detail["bot_uuid"], detail["tenant"]),
        (bot_id, bot["tenant"]),
    )
    e2e_recorder.expect(
        "owner still sees the same pending publish",
        (progress["publish_id"], progress["status"]),
        (bot["publish_id"], "PENDING"),
    )
