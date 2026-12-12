"""Public HTTP release and LIFO cleanup; no local Kubernetes dependency."""

import os

import httpx
import pytest


P = "/api/service-bot/publish"


class HttpPublication:
    def __init__(self, sim, api, legacy, baas, registry):
        self.sim, self.api, self.legacy, self.baas = sim, api, legacy, baas
        self.registry = registry
        self.bot = ""
        self.name = "legacy-publish-" + sim.run_id
        self.handles = set()
        # Register before create, covering retained retry handles and partial errors.
        registry.register("BaaS publication runtimes", self.name, self.cleanup_baas)
        registry.register("service Bot lifecycle", self.name, self.cleanup_backend)

    @property
    def bot_id(self):
        return self.bot.rsplit("/", 1)[-1]

    @property
    def lifecycle(self):
        return self.bot + "/lifecycle"

    def call(self, method, suffix, *, body=None, query=None):
        status, result = self.legacy(method, P + suffix, body=body, query=query)
        assert status == 200, f"legacy publication HTTP {status}"
        assert result["success"] is True, f"publication error {result.get('error_code')}"
        return result["data"]

    def wait(self, probe, desc):
        return self.sim.wait_until(probe, timeout=420, interval=3, desc=desc)

    def create(self):
        status, response = self.sim.request(
            "POST", "/openapi/v1/bots", query={"user_id": self.sim.staff_id},
            body={"bot_name": self.name, "bot_desc": "Legacy release contract",
                  "engine": "openclaw", "bot_type": "service",
                  "cluster_name": os.environ.get("SIM_CLUSTER_NAME", "ACRA")},
        )
        data = response.get("data") or {}
        if data.get("bot_id"):
            self.bot = "/openapi/v1/bots/" + data["bot_id"]
        assert status == 201, f"service create HTTP {status}"
        (card,) = self.cards()
        assert card["status"] == "draft" and card["live_version"] is None
        handle = self.binding("draft")["device_id"]

        def healthy():
            response = self.baas.get("/api/v1/bots/" + handle + "/publishes")
            assert response.status_code == 200
            workflows = response.json()["data"]
            if not workflows:
                return False, "no create workflow"
            current = max(workflows, key=lambda row: row["id"])
            progress = self.baas.get(f"/api/v1/publishes/{current['id']}/progress")
            assert progress.status_code == 200
            state = progress.json()["data"]["status"]
            assert state not in {"FAILED", "REJECTED", "REVOKED"}, "draft runtime failed"
            devices = self.baas.get("/api/v1/bots/" + handle + "/devices")
            assert devices.status_code == 200
            active = [row for batch in devices.json()["data"] for row in batch["items"] if row["status"] == "ACTIVE"]
            return state == "SUCCESS" and bool(active), state

        self.wait(healthy, "healthy draft workflow and active device")

        self.wait_ready()
        return card

    def wait_ready(self):
        def ready():
            status, result = self.legacy("GET", f"/api/bots/{self.bot_id}/status", query={"owner_id": self.sim.staff_id})
            assert status == 200 and result["success"] is True
            data = result["data"]
            assert data["bot_status"] != "FAILED", "draft Bot initialization failed"
            return data["is_ready"] and data["binding_status"] == "ACTIVE", {
                key: data[key] for key in ("bot_status", "binding_status", "is_ready")
            }

        self.wait(ready, "Backend draft Bot and binding ready")

    def cards(self):
        return self.api("GET", self.lifecycle)["items"]

    def record(self, card):
        return self.call("GET", f"/{card['publication_id']}")

    def binding(self, stage):
        result = self.call("GET", f"/{self.bot_id}/binding", query={"owner_id": self.sim.staff_id, "stage": stage})
        assert result["bot_id"] == self.bot_id
        assert result["device_provider"] == "baas"
        self.handles.add(result["device_id"])
        return result

    def wait_card(self, card, status):
        def probe():
            row = next(row for row in self.cards() if row["publication_id"] == card["publication_id"])
            assert (row.get("deployment") or {}).get("status") != "failed", "publication deployment failed"
            return row["status"] == status, row
        return self.wait(probe, "publication " + status)

    def advance(self, card, target):
        result = self.call("POST", "/process", body={"publish_id": card["publication_id"], "device_count": 1})
        assert result["publish_id"] == card["publication_id"]

        def probe():
            self.call("POST", f"/{card['publication_id']}/sync")
            record = self.record(card)
            assert record["status"] != "failed", "legacy process failed"
            return record["status"] == target, record["status"]
        self.wait(probe, "legacy status " + target)
        return self.record(card)

    def release(self, card):
        self.advance(card, "validating")
        self.binding("verify")
        self.advance(card, "success")
        self.binding("online")
        return self.wait_card(card, "running")

    def healthy(self, count):
        def probe():
            result = self.api("GET", self.bot + "/containers")
            summary = result["summary"]
            return (summary["total"], summary["healthy"]) == (count, count), result
        snapshot = self.wait(probe, "healthy instance count")
        assert len({row["id"] for row in snapshot["instances"]}) == count
        return snapshot["instances"]

    def workflow(self, workflow_id):
        def probe():
            response = self.baas.get(f"/api/v1/publishes/{workflow_id}/progress")
            assert response.status_code == 200
            data = response.json()["data"]
            assert data["status"] not in {"FAILED", "REJECTED", "REVOKED"}
            return data["status"] == "SUCCESS", data
        return self.wait(probe, "BaaS workflow success")

    def cleanup_backend(self):
        if not self.bot:
            return

        def remove():
            status, envelope = self.sim.get_bot(self.bot_id)
            if status == 404:
                return True, "absent"
            assert status == 200
            if envelope["data"]["bot_type"] == "personal":
                self.api("DELETE", self.bot)
                return False, "deleting personal Bot"
            cards = self.cards()
            for card in cards:
                if card["status"] == "running":
                    self.api("POST", self.lifecycle + "/offline", 202)
                    return False, "offlining"
                if card["status"] == "prestable":
                    self.api("POST", self.lifecycle + "/cancel-staging", 202)
                    return False, "canceling staging"
                if (card.get("deployment") or {}).get("status") == "failed":
                    self.api("POST", self.lifecycle + "/reset-to-draft", body={"version": card["version"]}, entity_id=self.sim.staff_id)
                    return False, "resetting failed publication"
            if not any(card["status"] == "deploying" for card in cards):
                self.api("DELETE", self.lifecycle)
            return False, "deleting"
        self.wait(remove, "service Bot HTTP 404")

    def cleanup_baas(self):
        try:
            # Backend deletion need not destroy every historical BaaS identity.
            page = 1
            while True:
                response = self.baas.get("/api/v1/bots", params={"page": page, "page_size": 100})
                assert response.status_code == 200
                data = response.json()["data"]
                self.handles.update(row["bot_uuid"] for row in data["items"] if self.name in row["name"] or (self.bot and self.bot_id in row["name"]))
                if page * 100 >= data["total"]:
                    break
                page += 1

            def remove():
                pending = 0
                for handle in self.handles:
                    path = "/api/v1/bots/" + handle
                    detail, devices = self.baas.get(path), self.baas.get(path + "/devices")
                    if detail.status_code == devices.status_code == 404:
                        continue
                    assert detail.status_code in (200, 404) and devices.status_code in (200, 404)
                    pending += 1
                    if detail.status_code == 200 and detail.json()["data"]["status"] != "DESTROYING":
                        response = self.baas.post(path + "/destroy", json={
                            "operator": self.sim.staff_id, "request_id": self.name + handle,
                            "auto_approve_publish": True,
                        })
                        assert response.status_code in (200, 202, 400, 404, 409)
                return pending == 0, pending
            self.wait(remove, "BaaS Bot and device HTTP 404")
        finally:
            self.baas.close()


@pytest.fixture
def http_publication(sim_api, api, legacy_api, resource_registry, e2e_recorder):
    url, tenant = os.environ.get("SIM_BAAS_URL"), os.environ.get("SIM_BAAS_TENANT")
    if not url or not tenant:
        reason = "SIM_BAAS_URL and SIM_BAAS_TENANT are required for runtime readback and cleanup"
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    baas = httpx.Client(base_url=url, params={"tenant": tenant}, timeout=60, trust_env=False)
    return HttpPublication(sim_api, api, legacy_api, baas, resource_registry)
