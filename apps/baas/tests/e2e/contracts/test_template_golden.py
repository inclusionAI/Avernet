"""B1C2/B1C3/B1C4: persist a template, supply a device, and verify isolation."""

from uuid import uuid4

import pytest
from avernet_e2e.marker import e2e_case

from .golden_support import DisposableBot, live_template
from .http_contract import expect_json

ROOT = "/api/v1/device-templates"


@e2e_case(
    id="BAAS-GOLDEN-TEMPLATE-001",
    layer="simulator",
    suite="baas-template-golden",
    state="draft",
    covers=[
        "POST /api/v1/tenants",
        "GET /api/v1/tenants/{name}",
        "DELETE /api/v1/tenants/{name}",
        "POST /api/v1/device-templates",
        "GET /api/v1/device-templates/{template_uuid}",
        "GET /api/v1/device-templates/by-template-id/{template_id}",
        "POST /api/v1/device-templates/{template_uuid}/status-transitions",
        "POST /api/v1/device-templates/{template_uuid}/delete",
        "POST /api/v1/bots",
        "GET /api/v1/bots/{bot_uuid}",
        "GET /api/v1/bots/{bot_uuid}/devices",
        "GET /api/v1/bots/{bot_uuid}/device-status",
        "GET /api/v1/devices/{device_uuid}",
        "GET /api/v1/paas/devices/{paas_device_id}/info",
        "GET /api/v1/publishes/{publish_id}",
        "POST /api/v1/publishes/{publish_id}/approve",
        "POST /api/v1/publishes/{publish_id}/reject",
        "POST /api/v1/bots/{bot_uuid}/destroy",
    ],
    summary="Publish an independent live template through CREATED/AUDITED/ONLINE, supply a Bot, verify tenant isolation and delete resources",
)
def test_template_supply_and_isolation(simulator_baas, resource_registry, e2e_recorder):
    tenant, source = live_template(simulator_baas, e2e_recorder)
    # Poolab re-encrypts stored tokens on create; a read-copy-write is not safe.
    if source["type"].upper() == "POOLAB":
        e2e_recorder.mark_blocked(
            "Poolab encrypted configuration cannot be safely cloned through the public API"
        )
        pytest.skip("use a provider with a public read-copy-write template contract")
    operator = "e2e-" + e2e_recorder.case_run_id
    owner = {"tenant": tenant}
    other_tenant = operator + "-other"
    other_path = "/api/v1/tenants/" + other_tenant
    expect_json(
        simulator_baas(
            "POST",
            "/api/v1/tenants",
            json={"name": other_tenant, "description": "Golden isolation tenant"},
        ),
        201,
    )

    def cleanup_tenant():
        expect_json(simulator_baas("DELETE", other_path))
        missing = expect_json(simulator_baas("GET", other_path), 404)
        assert missing["detail"]["error_code"] == "TENANT_NOT_FOUND"

    resource_registry.register("Golden isolation tenant", other_tenant, cleanup_tenant)
    assert (
        expect_json(simulator_baas("GET", other_path))["data"]["name"] == other_tenant
    )

    def call(method, path, status=200, **kwargs):
        return expect_json(simulator_baas(method, path, params=owner, **kwargs), status)

    created = call(
        "POST",
        ROOT,
        201,
        json={
            "template_id": int(uuid4().hex[:7], 16),
            "name": operator,
            "type": source["type"],
            "config": source["config"],
            "operator": operator,
        },
    )["data"]
    path = ROOT + "/" + created["template_uuid"]
    lookup = ROOT + "/by-template-id/" + str(created["template_id"])

    def persisted():
        return call("GET", lookup)["data"]

    def transition(current, target):
        call(
            "POST",
            path + "/status-transitions",
            json={"current_status": current, "new_status": target},
        )

    def cleanup_template():
        state = persisted()["status"]
        if state == "ONLINE":
            transition(state, "OFFLINE")
            state = "OFFLINE"
        expect_json(
            simulator_baas(
                "POST",
                path + "/delete",
                params={**owner, "status": state},
                json={"operator": operator},
            )
        )
        assert call("GET", lookup, 404)["detail"]["error_code"] == "TEMPLATE_NOT_FOUND"
        assert call("GET", path, 404)["detail"]["error_code"] == "TEMPLATE_NOT_FOUND"

    resource_registry.register(
        "Golden template", created["template_uuid"], cleanup_template
    )
    for state, next_state in (("CREATED", "AUDITED"), ("AUDITED", "ONLINE")):
        row = persisted()
        e2e_recorder.expect("persisted template status", row["status"], state)
        e2e_recorder.expect(
            "independent template identity",
            row["template_uuid"],
            created["template_uuid"],
        )
        # Do not serialize configuration or credentials into assertion evidence.
        e2e_recorder.expect(
            "persisted provider configuration", row["config"] == created["config"], True
        )
        transition(state, next_state)
    online = call("GET", path)["data"]
    e2e_recorder.expect(
        "online template revision",
        (online["status"], online["template_uuid"]),
        ("ONLINE", created["template_uuid"]),
    )
    bot = DisposableBot(
        simulator_baas,
        resource_registry,
        e2e_recorder,
        tenant,
        created["template_uuid"],
    )
    device, provider = bot.publish()
    e2e_recorder.expect(
        "Bot uses new template",
        bot.call("GET", bot.path)["template_uuid"],
        created["template_uuid"],
    )
    e2e_recorder.expect(
        "device provider matches template",
        device["provider_type"].upper(),
        source["type"].upper(),
    )
    if provider["platform"] == "arca":
        config = online["config"]
        env = device["env"]
        expected = (
            config.get("arca_template_id_" + env) if env in {"pre", "prod"} else None
        )
        expected = (
            expected or config.get("arca_template_id") or config.get("template_id")
        )
        assert expected, "online ARCA template must resolve a provider template"
        e2e_recorder.expect(
            "provider supplied configured image",
            provider["template_id"] == expected,
            True,
        )
    other = {"tenant": other_tenant}
    for route, code in ((path, "TEMPLATE_NOT_FOUND"), (bot.path, "BOT_NOT_FOUND")):
        denied = expect_json(simulator_baas("GET", route, params=other), 404)
        e2e_recorder.expect(
            "cross-tenant resource is hidden", denied["detail"]["error_code"], code
        )
    preserved = call("GET", ROOT + "/" + source["template_uuid"])["data"]
    e2e_recorder.expect(
        "baseline template remains online", preserved["status"], "ONLINE"
    )
    e2e_recorder.expect(
        "baseline configuration preserved",
        preserved["config"] == source["config"],
        True,
    )
