"""Public HTTP lifecycle helpers for disposable Golden Journey resources."""

import os
from time import monotonic, sleep
from urllib.parse import quote
from uuid import uuid4

import pytest

from .http_contract import expect_json

TERMINAL = {"SUCCESS", "FAILED", "REJECTED", "REVOKED"}


def live_template(simulator_baas, recorder):
    names = ("SIM_BAAS_TENANT", "SIM_BAAS_TEMPLATE_UUID")
    values = [os.environ.get(name, "").strip() for name in names]
    if not all(values):
        recorder.mark_not_run("SIM_BAAS_TENANT and SIM_BAAS_TEMPLATE_UUID are required")
        pytest.skip("configure a disposable tenant and an online provider template")
    tenant, template_uuid = values
    template = expect_json(
        simulator_baas(
            "GET",
            f"/api/v1/device-templates/{template_uuid}",
            params={"tenant": tenant},
        )
    )["data"]
    assert template["status"] == "ONLINE" and template["tenant"] == tenant
    return tenant, template


class DisposableBot:
    """Register destruction before publication can provision any devices."""

    def __init__(self, http, registry, recorder, tenant, template_uuid):
        self.http = http
        self.registry = registry
        self.tenant = tenant
        self.operator = "e2e-" + recorder.case_run_id
        self.destroyed = False
        self.devices = {}
        self.providers = set()
        row = self.operation(
            "/api/v1/bots",
            name=self.operator,
            template_uuid=template_uuid,
            device_count=1,
        )
        self.path = "/api/v1/bots/" + row["bot_uuid"]
        self.publish_id = row["publish_id"]
        registry.register("Golden Bot", row["bot_uuid"], self.destroy)

        def settle_publish(publish_id=self.publish_id):
            path = "/api/v1/publishes/" + publish_id
            status = self.call("GET", path)["status"]
            if status in {"PENDING", "APPROVING"}:
                self.operation(path + "/reject", reason="Golden Journey cleanup")
            assert self.wait_publish(publish_id) in TERMINAL

        # Publish audit records have no public DELETE; settle their lifecycle.
        registry.register("Golden publish", self.publish_id, settle_publish)

    def call(self, method, path, status=200, *, params=None, **kwargs):
        payload = expect_json(
            self.http(
                method, path, params={"tenant": self.tenant, **(params or {})}, **kwargs
            ),
            status,
        )
        if status < 400:
            assert payload["code"] == 0
            return payload["data"]
        return payload

    def operation(self, path, **body):
        return self.call(
            "POST",
            path,
            json={"operator": self.operator, "request_id": uuid4().hex, **body},
        )

    def wait_publish(self, publish_id, *, approve=False):
        path = "/api/v1/publishes/" + publish_id
        deadline = monotonic() + 120
        while monotonic() < deadline:
            status = self.call("GET", path)["status"]
            if status in TERMINAL:
                return status
            if approve and status in {"PENDING", "APPROVING"}:
                self.operation(path + "/approve")
            sleep(1)
        pytest.fail("publish did not settle within 120 seconds")

    def observe_devices(self):
        batches = self.call("GET", self.path + "/devices")
        rows = [row for batch in batches for row in batch["items"]]
        for row in rows:
            device_uuid = row["device_uuid"]
            if device_uuid not in self.devices:
                self.devices[device_uuid] = row

                def cleanup_device(uuid=device_uuid):
                    self.destroy()
                    missing = self.call("GET", "/api/v1/devices/" + uuid, 404)
                    assert missing["detail"]["error"] == "DEVICE_NOT_FOUND"

                self.registry.register("Golden device", device_uuid, cleanup_device)
            provider_id = row["provider_device_id"]
            if provider_id and provider_id not in self.providers:
                self.providers.add(provider_id)
                path = "/api/v1/paas/devices/" + quote(provider_id, safe="@") + "/info"

                def cleanup_provider(route=path):
                    self.destroy()
                    deadline = monotonic() + 30
                    while monotonic() < deadline:
                        response = self.http("GET", route)
                        if response.status_code == 404:
                            assert (
                                response.json()["detail"]["error_code"]
                                == "DEVICE_NOT_FOUND"
                            )
                            return
                        sleep(1)
                    expect_json(response, 404)

                self.registry.register(
                    "Golden provider device", provider_id, cleanup_provider
                )
        return rows

    def publish(self):
        try:
            status = self.wait_publish(self.publish_id, approve=True)
        finally:
            self.observe_devices()
        assert status == "SUCCESS"
        rows = self.observe_devices()
        assert len(rows) == 1 and rows[0]["status"] == "ACTIVE"
        aggregate = self.call("GET", self.path + "/device-status")
        assert aggregate["active_count"] == 1
        assert aggregate["device_status"] == "ALL_ONLINE"
        device = self.call("GET", "/api/v1/devices/" + rows[0]["device_uuid"])
        assert device["status"] == "ACTIVE" and device["tenant"] == self.tenant
        provider = self.call(
            "GET",
            "/api/v1/paas/devices/"
            + quote(device["provider_device_id"], safe="@")
            + "/info",
        )
        assert provider["status"].upper() in {"RUNNING", "ONLINE", "ACTIVE"}
        return device, provider

    def destroy(self):
        if self.destroyed:
            return
        path = "/api/v1/publishes/" + self.publish_id
        status = self.call("GET", path)["status"]
        if status in {"PENDING", "APPROVING"}:
            self.operation(path + "/reject", reason="Golden Journey cleanup")
        elif status not in TERMINAL:
            self.wait_publish(self.publish_id)
        result = self.operation(self.path + "/destroy", auto_approve_publish=True)
        self.publish_id = result["publish_id"]
        assert self.wait_publish(self.publish_id) == "SUCCESS"
        assert (
            self.call("GET", self.path, 404)["detail"]["error_code"] == "BOT_NOT_FOUND"
        )
        self.destroyed = True
