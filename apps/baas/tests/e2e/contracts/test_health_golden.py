"""B7C3/B7C4: reconcile a targeted ARCA probe/TTL update with persisted state.

The public Bot health resolver depends on Backend binding projections, rather
than accepting a raw BaaS Bot UUID. Use sandbox-device's real BaaS table contract.
Its active scan only includes ARCA devices. No scan-record query/delete API is
published; verify device persistence instead. Do not trigger a global TTL sweep.
Public key creation only issues bot/app keys, so the health-checker key is an
externally provisioned never-delete baseline, supplied through the environment.
"""

import os
from urllib.parse import quote

import pytest
from avernet_e2e.marker import e2e_case

from .golden_support import DisposableBot, live_template
from .http_contract import bearer, expect_json

ROOT = "/api/v1/sandbox-device"


@e2e_case(
    id="BAAS-GOLDEN-HEALTH-001",
    layer="simulator",
    suite="baas-health-golden",
    state="draft",
    covers=[
        "GET /api/v1/device-templates/{template_uuid}",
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
        "GET /api/v1/sandbox-device/active-sandboxes",
        "POST /api/v1/sandbox-device/probe-and-warn",
        "POST /api/v1/sandbox-device/renew-ttl",
    ],
    summary="Probe and renew only a disposable live ARCA device, independently reconcile persisted scan/TTL state and provider identity, then destroy it",
)
def test_health_probe_and_persistence(simulator_baas, resource_registry, e2e_recorder):
    key = os.environ.get("SIM_BAAS_HEALTH_API_KEY", "").strip()
    if not key:
        e2e_recorder.mark_not_run(
            "SIM_BAAS_HEALTH_API_KEY with app_type=health-checker is required"
        )
        pytest.skip("configure an externally provisioned health-checker baseline key")
    tenant, template = live_template(simulator_baas, e2e_recorder)
    if template["type"].upper() != "ARCA":
        e2e_recorder.mark_blocked(
            "Public BaaS active-sandboxes scan only supports ARCA devices"
        )
        pytest.skip("configure an online ARCA template for the real scan contract")
    headers = bearer(key)

    def health(method, suffix, **kwargs):
        envelope = expect_json(
            simulator_baas(method, ROOT + suffix, headers=headers, **kwargs)
        )
        assert envelope["code"] == 0
        return envelope["data"]

    bot = DisposableBot(
        simulator_baas,
        resource_registry,
        e2e_recorder,
        tenant,
        template["template_uuid"],
    )
    device, provider = bot.publish()
    assert provider["platform"] == "arca" and provider["sandbox_id"]
    table_id = device["id"]

    def scan_device():
        page = 1
        while True:
            result = health(
                "GET",
                "/active-sandboxes",
                params={
                    "table_type": "baas",
                    "env": device["env"],
                    "page": page,
                    "page_size": 100,
                },
            )
            assert result["page"] == page
            for row in result["items"]:
                if row["table_id"] == table_id:
                    return row
            if page * result["page_size"] >= result["total"]:
                pytest.fail("temporary device missing from persisted active scan")
            page += 1

    scanned = scan_device()
    e2e_recorder.expect(
        "scan matches real device",
        (scanned["table_type"], scanned["sandbox_id"], scanned["status"]),
        ("baas", provider["sandbox_id"], "ACTIVE"),
    )
    target = {"table_id": table_id, "table_type": "baas"}
    probe = health("POST", "/probe-and-warn", json=target)
    e2e_recorder.expect(
        "online provider probe resets failures",
        (probe["table_id"], probe["action"], probe["refresh_fail_count"]),
        (table_id, "RESET", 0),
    )
    persisted = scan_device()
    e2e_recorder.expect(
        "probe result persisted",
        (persisted["refresh_fail_count"], persisted["status"]),
        (0, "ACTIVE"),
    )
    refreshed_provider = bot.call(
        "GET",
        "/api/v1/paas/devices/"
        + quote(device["provider_device_id"], safe="@")
        + "/info",
    )
    assert refreshed_provider["ttl_timestamp"], "real ARCA TTL observation is required"
    e2e_recorder.expect(
        "probe TTL persisted from provider",
        persisted["ttl_expiration_timestamp"],
        refreshed_provider["ttl_timestamp"],
    )
    renewed = health("POST", "/renew-ttl", json=target)
    e2e_recorder.expect(
        "renewal targets the exact provider",
        renewed["device_id"],
        device["provider_device_id"],
    )
    e2e_recorder.expect("TTL renewal accepted", renewed["success"], True)
    after = scan_device()
    assert after["ttl_expiration_timestamp"] >= persisted["ttl_expiration_timestamp"]
    e2e_recorder.expect(
        "TTL response persisted",
        after["ttl_expiration_time"],
        renewed["new_expiration_time"],
    )
    e2e_recorder.expect(
        "probe/renew leaves device active",
        bot.call("GET", "/api/v1/devices/" + device["device_uuid"])["status"],
        "ACTIVE",
    )
