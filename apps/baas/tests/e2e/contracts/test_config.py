from uuid import uuid4

from avernet_e2e.marker import e2e_case

from .http_contract import expect_json

TENANTS = "/api/v1/tenants"
TEMPLATES = "/api/v1/device-templates"


@e2e_case(
    id="BAAS-CONFIG-001",
    layer="service-api",
    suite="baas-configuration",
    state="ready",
    covers=[
        "POST /api/v1/tenants",
        "GET /api/v1/tenants/{name}",
        "PUT /api/v1/tenants/{name}",
        "GET /api/v1/tenants/{name}/config",
        "DELETE /api/v1/tenants/{name}",
        "POST /api/v1/device-templates",
        "GET /api/v1/device-templates/{template_uuid}",
        "GET /api/v1/device-templates/by-template-id/{template_id}",
        "PUT /api/v1/device-templates/{template_uuid}",
        "POST /api/v1/device-templates/{template_uuid}/status-transitions",
        "POST /api/v1/device-templates/{template_uuid}/delete",
    ],
    summary="Publish and revise a tenant's device template and verify another tenant cannot resolve it",
)
def test_tenant_template_isolation(baas_api, resource_registry, e2e_recorder):
    tenant = "e2e-" + e2e_recorder.case_run_id
    other_tenant = tenant + "-other"
    for name in (tenant, other_tenant):
        detail_path = f"{TENANTS}/{name}"

        def remove_tenant(path=detail_path):
            expect_json(baas_api.delete(path))
            assert (
                expect_json(baas_api.get(path), 404)["detail"]["error_code"]
                == "TENANT_NOT_FOUND"
            )

        expect_json(
            baas_api.post(TENANTS, json={"name": name, "description": name}), 201
        )
        resource_registry.register("tenant", name, remove_tenant)

    template = expect_json(
        baas_api.post(
            TEMPLATES,
            params={"tenant": tenant},
            json={
                "template_id": int(uuid4().hex[:7], 16),
                "type": "Local",
                "name": "e2e-local",
                "config": {"type": "LOCAL"},
                "operator": tenant,
            },
        ),
        201,
    )["data"]
    template_id = template["template_uuid"]
    template_path = f"{TEMPLATES}/{template_id}"
    by_business_id = f"{TEMPLATES}/by-template-id/{template['template_id']}"
    owner = {"tenant": tenant}
    body_operator = {"operator": tenant}
    state = template["status"]

    def remove_template():
        # Cleanup follows the last accepted transition, even if a later check fails.
        if state == "ONLINE":
            transition("OFFLINE")
        expect_json(
            baas_api.post(
                template_path + "/delete",
                params={**owner, "status": state},
                json=body_operator,
            )
        )
        assert (
            expect_json(baas_api.get(by_business_id), 404)["detail"]["error_code"]
            == "TEMPLATE_NOT_FOUND"
        )

    resource_registry.register("device template", template_id, remove_template)

    def transition(next_state):
        nonlocal state
        result = expect_json(
            baas_api.post(
                template_path + "/status-transitions",
                params=owner,
                json={
                    **body_operator,
                    "current_status": state,
                    "new_status": next_state,
                },
            )
        )["data"]
        state = next_state
        assert result["status"] == next_state

    e2e_recorder.expect("new template status", state, "CREATED")
    e2e_recorder.expect(
        "lookup by business ID sees the created revision",
        expect_json(baas_api.get(by_business_id))["data"]["template_uuid"],
        template_id,
    )
    expect_json(
        baas_api.put(
            template_path,
            params={**owner, "status": state},
            json={**body_operator, "description": "revised"},
        )
    )
    transition("AUDITED")
    transition("ONLINE")
    detail = expect_json(baas_api.get(template_path, params=owner))["data"]
    e2e_recorder.expect(
        "online owner projection",
        (detail["tenant"], detail["template_uuid"], detail["description"]),
        (tenant, template_id, "revised"),
    )
    expect_json(baas_api.get(template_path, params={"tenant": other_tenant}), 404)

    tenant_path = f"{TENANTS}/{tenant}"
    expect_json(
        baas_api.put(
            tenant_path,
            json={
                "description": "revised tenant",
                "extra_config": {"default_template_uuid": template_id},
            },
        )
    )
    e2e_recorder.expect(
        "tenant description",
        expect_json(baas_api.get(tenant_path))["data"]["description"],
        "revised tenant",
    )
    e2e_recorder.expect(
        "tenant template selection",
        expect_json(baas_api.get(tenant_path + "/config"))["data"][
            "default_template_uuid"
        ],
        template_id,
    )
    e2e_recorder.expect(
        "second tenant preserved",
        expect_json(baas_api.get(f"{TENANTS}/{other_tenant}"))["data"]["description"],
        other_tenant,
    )


@e2e_case(
    id="BAAS-CONFIG-002",
    layer="service-api",
    suite="baas-configuration",
    state="ready",
    covers=[
        "POST /api/v1/system-configs",
        "GET /api/v1/system-configs/{conf_key}",
        "PUT /api/v1/system-configs/{conf_key}",
        "DELETE /api/v1/system-configs/{conf_key}",
        "POST /api/v1/bot-qpm",
        "GET /api/v1/bot-qpm/{bot_id}",
        "PUT /api/v1/bot-qpm/{bot_id}",
        "DELETE /api/v1/bot-qpm/{bot_id}",
    ],
    summary="Read back updated system configuration and Bot QPM independently after rejecting an invalid limit",
)
def test_system_config_and_qpm(baas_api, resource_registry, e2e_recorder):
    run_id = e2e_recorder.case_run_id
    conf_key = f"e2e.{run_id}"
    bot_id = f"e2e-{run_id}"
    config_root = "/api/v1/system-configs"
    qpm_root = "/api/v1/bot-qpm"
    config_path = f"{config_root}/{conf_key}"
    qpm_path = f"{qpm_root}/{bot_id}"

    def register(kind, identifier, path, error_code):
        def cleanup():
            expect_json(baas_api.delete(path))
            assert (
                expect_json(baas_api.get(path), 404)["detail"]["error_code"]
                == error_code
            )

        resource_registry.register(kind, identifier, cleanup)

    created = expect_json(
        baas_api.post(
            config_root,
            json={"conf_key": conf_key, "name": "E2E setting", "conf_value": "first"},
        ),
        201,
    )["data"]
    register("system config", conf_key, config_path, "CONFIG_NOT_FOUND")
    expect_json(baas_api.post(qpm_root, json={"bot_id": bot_id, "qpm": 10}), 201)
    register("Bot QPM", bot_id, qpm_path, "QPM_CONFIG_NOT_FOUND")

    expect_json(baas_api.put(config_path, json={"conf_value": "second"}))
    expect_json(baas_api.put(qpm_path, json={"qpm": 20}))
    invalid = expect_json(baas_api.put(qpm_path, json={"qpm": 0}), 422)
    e2e_recorder.expect(
        "QPM bound points to request field",
        invalid["detail"][0]["loc"],
        ["body", "qpm"],
    )
    qpm = expect_json(baas_api.get(qpm_path))["data"]
    e2e_recorder.expect("QPM preserved", (qpm["bot_id"], qpm["qpm"]), (bot_id, 20))
    config = expect_json(baas_api.get(config_path))["data"]
    e2e_recorder.expect(
        "config identity and value",
        (config["id"], config["conf_value"]),
        (created["id"], "second"),
    )
