"""Live service-Bot release journeys and their Simulator-owned resources.

In addition to the standard Simulator login settings, supply the Simulator's
BaaS URL and tenant (SIM_BAAS_URL, SIM_BAAS_TENANT) and the local Kubernetes
context and namespace (SIM_KUBE_CONTEXT, SIM_KUBE_NAMESPACE). The Kubernetes
context is used to verify pod cleanup and stop the isolated restart target.
SIM_RELEASE_LEGACY_URL must point to a loopback-only HTTP Simulator listener
that serves /api/service-bot/publish (for example http://127.0.0.1:12009).
All legacy publication reads and writes use this listener; the public Gateway
serves only the OpenAPI calls. Missing configuration marks the journey not run.
"""

import json
import os
import subprocess
from urllib.error import URLError

import httpx
import pytest


BOTS = "/openapi/v1/bots"
PUBLISH = "/api/service-bot/publish"
BAAS_BOTS = "/api/v1/bots"
WAIT = 420


class ReleaseJourney:
    def __init__(
        self, api, sim, owner_client, baas, kube, recorder, *, legacy_url=None
    ):
        self.write_api = api
        self.sim = sim
        self.owner_client = owner_client
        self.legacy_url = legacy_url
        self.baas = baas
        self.kube = kube
        self.expect = recorder.expect
        self.name = f"release-{sim.run_id}"
        self.bot_id = None
        self.baas_ids = set()
        self.owned_apps = set()

    @property
    def bot(self):
        assert self.bot_id, "service Bot creation did not return its ID"
        return f"{BOTS}/{self.bot_id}"

    @property
    def lifecycle(self):
        return f"{self.bot}/lifecycle"

    @property
    def containers(self):
        return f"{self.bot}/containers"

    def owner(self, method, suffix, **kwargs):
        assert self.legacy_url, (
            "Set SIM_RELEASE_LEGACY_URL to the loopback HTTP Simulator listener "
            "serving /api/service-bot/publish (for example http://127.0.0.1:12009)"
        )
        path = PUBLISH + suffix
        cookies = {
            key: value
            for key in ("staff_id", "nick_name", "IAM_TOKEN")
            if (value := self.owner_client.cookies.get(key))
        }
        assert cookies.get("staff_id") == self.sim.staff_id, (
            "Simulator owner login is missing"
        )
        with httpx.Client(
            base_url=self.legacy_url,
            cookies=cookies,
            trust_env=False,
            follow_redirects=False,
            timeout=60,
        ) as local_client:
            response = local_client.request(method, path, **kwargs)
        assert response.status_code == 200, (
            f"publication action: HTTP {response.status_code}"
        )
        envelope = response.json()
        assert envelope["success"] is True, (
            f"publication action rejected: code={envelope.get('error_code')}"
        )
        return envelope["data"]

    def wait(self, probe, desc):
        return self.sim.wait_until(probe, timeout=WAIT, interval=3, desc=desc)

    def cards(self):
        return self.api("GET", self.lifecycle)["items"]

    def create(self):
        status, result = self.sim.request(
            "POST",
            BOTS,
            query={"user_id": self.sim.staff_id},
            body={
                "bot_name": self.name,
                "bot_desc": "Service Bot release E2E",
                "engine": "openclaw",
                "bot_type": "service",
                "cluster_name": os.environ.get("SIM_CLUSTER_NAME", "ACRA"),
            },
        )
        self.bot_id = (result.get("data") or {}).get("bot_id")
        self.expect("create service Bot", status, 201)
        (draft,) = self.cards()
        self.expect(
            "initial card", (draft["status"], draft["live_version"]), ("draft", None)
        )
        handle = self.binding("draft", None)
        self.wait(lambda: self.draft_health(handle), "draft BaaS runtime health")
        return draft

    def draft_health(self, handle):
        response = self.baas_read(f"{BAAS_BOTS}/{handle}")
        assert response.status_code == 200, (
            f"draft BaaS readback: HTTP {response.status_code}"
        )
        state = response.json()["data"]["status"]
        assert state != "FAILED", "draft BaaS runtime initialization failed"
        return state == "ACTIVE", state

    def draft_workflows(self, handle):
        response = self.baas_read(f"{BAAS_BOTS}/{handle}/publishes")
        assert response.status_code == 200, (
            f"draft BaaS workflows: HTTP {response.status_code}"
        )
        return response.json()["data"]

    def wait_for_upgraded_draft(self, previous_workflows):
        handle = self.binding("draft", None)

        def probe():
            created = [
                row
                for row in self.draft_workflows(handle)
                if row["id"] not in previous_workflows
            ]
            if not created:
                return False, "upgrade workflow absent"
            status = created[0]["status"]
            assert status not in {"FAILED", "REJECTED", "REVOKED"}, (
                f"draft upgrade workflow {status}"
            )
            return status == "SUCCESS", status

        status = self.wait(probe, "upgraded draft BaaS workflow completion")
        self.expect("upgraded draft runtime workflow settled", status, "SUCCESS")
        self.wait(
            lambda: self.draft_health(handle), "upgraded draft BaaS runtime health"
        )

    def wait_for_card(self, publication, target):
        def probe():
            current = next(
                (
                    card
                    for card in self.cards()
                    if card["publication_id"] == publication["publication_id"]
                ),
                None,
            )
            if current is None:
                return False, "card absent"
            assert (current["deployment"] or {}).get("status") != "failed", (
                f"deployment failed while waiting for {target}"
            )
            return current["status"] == target, current["status"]

        self.wait(probe, f"publication {target}")
        return next(
            card
            for card in self.cards()
            if card["publication_id"] == publication["publication_id"]
        )

    def api(self, method, route, expected_status=200, *, body=None, **query):
        if method != "GET":
            return self.write_api(method, route, expected_status, body=body, **query)
        status, envelope = self.read_backend(route, **query)
        assert status == expected_status, (
            f"GET {route}: expected {expected_status}, got {status}"
        )
        return envelope.get("data")

    def read_backend(self, route, **query):
        def probe():
            try:
                result = self.raw("GET", route, query=query, timeout=20)
            except (TimeoutError, ConnectionError, URLError) as error:
                return False, type(error).__name__
            status, _ = result
            return (False, status) if status in (502, 503, 504) else (True, result)

        return self.sim.wait_until(
            probe, timeout=100, interval=3, desc="Backend readback"
        )

    def baas_read(self, route, **kwargs):
        def probe():
            try:
                response = self.baas.get(route, **kwargs)
            except httpx.TransportError as error:
                return False, type(error).__name__
            if response.status_code in (502, 503, 504):
                return False, response.status_code
            return True, response

        return self.sim.wait_until(probe, timeout=100, interval=3, desc="BaaS readback")

    def raw(self, method, route, **kwargs):
        return self.sim.request(
            method,
            route,
            query={"user_id": self.sim.staff_id, **kwargs.pop("query", {})},
            **kwargs,
        )

    def binding(self, stage, card):
        binding = self.owner(
            "GET",
            f"/{self.bot_id}/binding",
            params={"owner_id": self.sim.staff_id, "stage": stage},
        )
        self.expect(
            f"{stage} publication binding",
            binding["publish_id"],
            card["publication_id"] if card else None,
        )
        self.expect(f"{stage} BaaS provider", binding["device_provider"], "baas")
        self.baas_ids.add(binding["device_id"])
        self.remember_deployments()
        return binding["device_id"]

    def release(self, draft, *, live_before=None):
        publication = draft["publication_id"]
        workflows = []
        for stage, target, action in (
            ("prestable", "prestable", "publish_staging"),
            ("online", "running", "publish_online"),
        ):
            ack = self.api(
                "POST", self.lifecycle + "/advance", 202, body={"stage": stage}
            )
            self.expect(
                f"{stage} accepted without waiting for approval",
                (
                    ack["publication_id"],
                    ack["action"],
                    ack["accepted"],
                    ack["operation_status"],
                ),
                (publication, action, True, "pending"),
            )
            self.expect(
                f"{stage} approval not required",
                (ack["approval"] or {}).get("required", False),
                False,
            )
            card = self.wait_for_card(draft, target)
            self.expect(
                f"{stage} publication version and live version",
                (card["version"], card["live_version"]),
                (
                    draft["version"],
                    live_before if stage == "prestable" else draft["version"],
                ),
            )
            self.expect(f"{stage} has no approval record", card["approval"], None)
            progress = self.api("GET", f"{self.lifecycle}/{publication}/progress")
            self.expect(
                f"{stage} BaaS workflow settled",
                (progress["status"], progress["replica_shortfall"]),
                ("SUCCESS", 0),
            )
            workflows.append(progress["publish_id"])
            self.binding("verify" if stage == "prestable" else "online", card)
        assert workflows[0] != workflows[1], (
            "prestable and online must use distinct workflows"
        )
        return card

    def healthy(self, count, publication):
        def probe():
            summary = self.api("GET", self.containers)["summary"]
            return (summary["total"], summary["healthy"]) == (count, count), summary

        self.wait(probe, f"{count} healthy online instances")
        snapshot = self.api("GET", self.containers)
        rows = snapshot["instances"]
        self.expect(
            "online instance health",
            [row["status"] for row in rows],
            ["healthy"] * count,
        )
        assert len({row["id"] for row in rows}) == count
        assert (
            len(
                {
                    row["provider_instance_id"]
                    for row in rows
                    if row["provider_instance_id"]
                }
            )
            == count
        )
        handle = self.binding("online", publication)
        view = self.baas_read(f"{BAAS_BOTS}/{handle}/devices")
        assert view.status_code == 200, f"online BaaS devices: HTTP {view.status_code}"
        active = {
            row["device_uuid"]
            for batch in view.json()["data"]
            for row in batch["items"]
            if row["status"] == "ACTIVE"
        }
        self.expect(
            "Backend and BaaS online device identities",
            sorted(active),
            sorted(row["id"] for row in rows),
        )
        return rows

    def set_count(self, count):
        config = self.owner(
            "POST",
            "/update-service-bot-config",
            json={
                "bot_id": self.bot_id,
                "owner_id": self.sim.staff_id,
                "config_update": {"device_count": count},
            },
        )
        self.expect(
            "replica configuration updated",
            config["service_bot_config"]["device_count"],
            count,
        )

    def scale(self, publication, count):
        publication_id = publication["publication_id"]
        ack = self.owner("POST", f"/{publication_id}/scale")
        self.expect(
            "scale applied to this live publication",
            (ack["publish_id"], ack["target_count"]),
            (publication_id, count),
        )
        self.expect(
            "scaling used the live Bot",
            ack["bot_uuid"],
            self.binding("online", publication),
        )
        progress = self.wait_baas_workflow(ack["baas_publish_id"], "scale completion")
        self.expect(
            "scale reached requested capacity", progress["replica_shortfall"], 0
        )

    def offline(self, publication):
        handle = self.binding("online", publication)
        ack = self.api("POST", self.lifecycle + "/offline", 202)
        self.expect(
            "owner offline accepted",
            (ack["publication_id"], ack["accepted"], ack["operation_status"]),
            (publication["publication_id"], True, "pending"),
        )
        card = self.wait_for_card(publication, "offline")
        self.expect("no live version after offline", card["live_version"], None)
        self.expect(
            "no online instances after offline",
            self.api("GET", self.containers, allow_unpublished="true")["instances"],
            [],
        )
        assert any(card["status"] == "draft" for card in self.cards())
        self.wait(
            lambda: self.online_devices_stopped(handle), "online BaaS devices stopped"
        )

    def online_devices_stopped(self, handle):
        response = self.baas_read(f"{BAAS_BOTS}/{handle}/devices")
        if response.status_code == 404:
            return True, "absent"
        assert response.status_code == 200, (
            f"offline BaaS devices: HTTP {response.status_code}"
        )
        active = sum(
            row["status"] not in {"FAILED", "RELEASED", "STOPPED"}
            for batch in response.json()["data"]
            for row in batch["items"]
        )
        return active == 0, active

    def wait_baas_workflow(self, publish_id, desc):
        def probe():
            response = self.baas_read(
                f"/api/v1/publishes/{publish_id}/progress",
                params={"include_devices": "true"},
            )
            assert response.status_code == 200, (
                f"BaaS progress: HTTP {response.status_code}"
            )
            progress = response.json()["data"]
            status = progress["status"]
            assert status not in {"FAILED", "REJECTED", "REVOKED"}, (
                f"BaaS workflow {status}"
            )
            return (True, progress) if status == "SUCCESS" else (False, status)

        return self.wait(probe, desc)

    def restart_workflow(self, publish_id, target_id):
        progress = self.wait_baas_workflow(
            publish_id, "single-device restart completion"
        )
        devices = {
            (device["device_uuid"], device["result_status"])
            for batch in progress["device_details"]
            for device in batch["devices"]
            if device["event_type"] == "UPDATE_DEVICE"
        }
        self.expect(
            "BaaS restarted exactly the selected device",
            sorted(devices),
            [(target_id, "SUCCESS")],
        )

    def kube_json(self, resource, selector):
        result = subprocess.run(
            [*self.kube, "get", resource, "-l", selector, "-o", "json"],
            check=True,
            capture_output=True,
            text=True,
            timeout=25,
        )
        return json.loads(result.stdout)["items"]

    def owns_name(self, name):
        return name == self.name or (self.bot_id is not None and name == self.bot_id)

    def owned_deployments(self):
        return [
            row
            for row in self.kube_json("deploy", "managed-by=secbaas-local-k8s")
            if any(
                self.owns_name(entry.get("value"))
                for container in row["spec"]["template"]["spec"]["containers"]
                for entry in container.get("env", [])
                if entry["name"] == "TEAMCLAW_BOT_NAME"
            )
        ]

    def remember_deployments(self):
        self.owned_apps.update(
            row["metadata"]["name"] for row in self.owned_deployments()
        )

    def instance_pod(self, row):
        # BaaS appends the template ID to the provider handle. The
        # Kubernetes selector uses the underlying sandbox name.
        sandbox, _, _ = row["provider_instance_id"].partition("@")
        (deployment,) = [
            item
            for item in self.owned_deployments()
            if item["metadata"]["labels"].get("sandbox-id") == sandbox
        ]
        pods = self.kube_json("pods", f"app={deployment['metadata']['name']}")
        (pod,) = [
            item for item in pods if not item["metadata"].get("deletionTimestamp")
        ]
        return pod["metadata"]

    def stop_instance_engine(self, pod_name):
        # Keep the sandbox reachable so BaaS can still destroy and recreate it.
        subprocess.run(
            [
                *self.kube,
                "exec",
                pod_name,
                "-c",
                "bot-runtime",
                "--",
                "/opt/conda/bin/supervisorctl",
                "-c",
                "/etc/supervisor/supervisord.conf",
                "stop",
                "openclaw",
            ],
            check=True,
            capture_output=True,
            timeout=25,
        )

    def discover_baas(self):
        page = 1
        found = set()
        while True:
            response = self.baas_read(
                BAAS_BOTS, params={"page": page, "page_size": 100}
            )
            assert response.status_code == 200, (
                f"BaaS Bot inventory: HTTP {response.status_code}"
            )
            batch = response.json()["data"]
            found.update(
                row["bot_uuid"] for row in batch["items"] if self.owns_name(row["name"])
            )
            if page * 100 >= batch["total"]:
                return found
            page += 1

    def register_resources(self, resource_registry):
        resource_registry.register(
            "BaaS Bot and runtime pods", self.name, self.cleanup_baas
        )
        resource_registry.register(
            "Backend service Bot", self.name, self.cleanup_backend
        )
        return self

    def cleanup_backend(self):
        self.remember_deployments()
        if not self.bot_id:
            rows = self.api("GET", BOTS, keyword=self.name)["items"]
            matches = [row["bot_id"] for row in rows if row["bot_name"] == self.name]
            if not matches:
                return
            (self.bot_id,) = matches

        def delete():
            status, _ = self.read_backend(self.bot)
            if status == 404:
                return True, status
            assert status == 200, f"cleanup Backend Bot readback: HTTP {status}"
            cards = self.cards()
            for card in cards:
                if card["status"] == "running":
                    self.api("POST", self.lifecycle + "/offline", 202)
                    return False, "offline submitted"
                if card["status"] == "prestable":
                    self.api("POST", self.lifecycle + "/cancel-staging", 202)
                    return False, "cancel staging submitted"
                if (card["deployment"] or {}).get("status") == "failed":
                    self.api(
                        "POST",
                        self.lifecycle + "/reset-to-draft",
                        body={"version": card["version"]},
                        entity_id=self.sim.staff_id,
                    )
                    return False, "failed publication reset"
            statuses = [card["status"] for card in cards]
            if "draft" in statuses and "deploying" not in statuses:
                self.api("DELETE", self.lifecycle)
            return False, statuses

        self.wait(delete, "Backend Bot deleted with 404 readback")

    def cleanup_baas(self):
        try:
            self.destroy_baas_resources()
        finally:
            self.baas.close()

    def destroy_baas_resources(self):

        def destroy():
            self.baas_ids.update(self.discover_baas())
            remaining = 0
            for handle in sorted(self.baas_ids):
                path = f"{BAAS_BOTS}/{handle}"
                detail = self.baas_read(path)
                devices = self.baas_read(path + "/devices")
                if (detail.status_code, devices.status_code) == (404, 404):
                    continue
                assert detail.status_code in (200, 404) and devices.status_code in (
                    200,
                    404,
                )
                remaining += 1
                if detail.status_code == 200:
                    bot = detail.json()["data"]
                    assert self.owns_name(bot["name"]), "BaaS Bot ownership changed"
                    if bot["status"] == "DESTROYING":
                        continue
                    response = self.baas.post(
                        path + "/destroy",
                        json={
                            "operator": self.sim.staff_id,
                            "request_id": f"{self.name}-{handle}",
                            "auto_approve_publish": True,
                        },
                    )
                    if response.status_code == 400:
                        # The Backend teardown can submit destroy between the
                        # read above and our request. Verify the race explicitly.
                        now = self.baas_read(path)
                        if now.status_code == 404 or (
                            now.status_code == 200
                            and now.json()["data"]["status"] == "DESTROYING"
                        ):
                            continue
                    assert response.status_code in (200, 202, 404, 409), (
                        f"BaaS destroy: HTTP {response.status_code}"
                    )
            self.remember_deployments()
            owned_objects = [
                resource
                for app in sorted(self.owned_apps)
                for resource in (
                    f"deployment/{app}",
                    f"service/{app}-svc",
                    f"configmap/envoy-header-rules-{app}",
                )
            ]
            leftovers = []
            if owned_objects:
                result = subprocess.run(
                    [
                        *self.kube,
                        "get",
                        *owned_objects,
                        "--ignore-not-found",
                        "-o",
                        "name",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=25,
                )
                leftovers = result.stdout.splitlines()
            if remaining == 0 and leftovers:
                # The provider may time out before recording its sandbox.
                # BaaS is absent, so sweep only objects belonging to this run.
                subprocess.run(
                    [
                        *self.kube,
                        "delete",
                        *leftovers,
                        "--ignore-not-found",
                        "--wait=false",
                    ],
                    check=True,
                    capture_output=True,
                    timeout=25,
                )
            pods = sum(
                len(self.kube_json("pods", f"app={app}")) for app in self.owned_apps
            )
            settled = remaining == 0 and not leftovers and pods == 0
            return settled, (remaining, len(leftovers), pods)

        self.wait(
            destroy, "BaaS Bot and device reads return 404 and zero owned runtime pods"
        )


@pytest.fixture
def release_journey(api, sim_api, binary_api, e2e_recorder):
    names = (
        "SIM_RELEASE_LEGACY_URL",
        "SIM_BAAS_URL",
        "SIM_BAAS_TENANT",
        "SIM_KUBE_CONTEXT",
        "SIM_KUBE_NAMESPACE",
    )
    settings = {name: os.environ.get(name) for name in names}
    missing = [name for name, value in settings.items() if not value]
    if missing:
        e2e_recorder.mark_not_run(
            "Live release configuration missing: " + ", ".join(missing)
        )
        pytest.skip("Live release configuration missing: " + ", ".join(missing))
    kube = [
        "kubectl",
        "--context",
        settings["SIM_KUBE_CONTEXT"],
        "-n",
        settings["SIM_KUBE_NAMESPACE"],
    ]
    legacy_url = settings["SIM_RELEASE_LEGACY_URL"].rstrip("/")
    url = httpx.URL(legacy_url)
    assert (
        url.scheme == "http"
        and url.host in {"127.0.0.1", "::1", "localhost"}
        and not url.userinfo
        and url.path == "/"
        and not url.query
        and not url.fragment
    ), "SIM_RELEASE_LEGACY_URL must be a loopback HTTP origin without credentials"
    baas = httpx.Client(
        base_url=settings["SIM_BAAS_URL"],
        params={"tenant": settings["SIM_BAAS_TENANT"]},
        timeout=15,
        trust_env=False,
    )
    return ReleaseJourney(
        api, sim_api, binary_api, baas, kube, e2e_recorder, legacy_url=legacy_url
    )
