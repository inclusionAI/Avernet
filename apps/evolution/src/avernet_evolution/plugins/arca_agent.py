"""Single-flight host for offline RSI. Platform and control credentials never enter a plugin."""

import base64
import json
import math
import os
import re
import ssl
import sys
import time
from contextlib import ExitStack
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from avernet_evolution.image_identity import pinned_image
from avernet_evolution.smoke_profiles import MEETING

from .model_relay import open_relay
from .model_turn import Turn

INSTANCES = "/arca/openapi/v1/sandbox/instances"
COMMAND = "/opt/venv/bin/python -m avernet_evolution.plugins.offline_step"


def origin(value):
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or url.path not in ("", "/")
    ):
        raise ValueError("HTTPS service origin required, not a console URL")
    return value.rstrip("/")


def tls_verify():
    """Optional deployment-owned CA bundle, never disable peer verification."""
    cafile = os.environ.get("RSI_CA_BUNDLE")
    return ssl.create_default_context(cafile=cafile) if cafile else True


def unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("duplicate output field")
    return result


class SandboxIdentityMismatch(ValueError):
    """The platform returned someone else's instance; do not mutate it."""


class Arca:
    def __init__(self, client, tenant, template, version, relay=None):
        if not tenant.strip() or not template.strip() or version < 1:
            raise ValueError("missing ARCA tenant or pinned template")
        self.relay = relay
        self.client, self.tenant, self.template, self.version = client, tenant, template, version

    def request(self, method, path, *, sid=None, timeout=5, **kwargs):
        headers = {"x-agent-sandbox-id": sid} if sid else {"x-agent-sandbox-template-id": self.template}
        with self.client.stream(method, path, headers=headers, timeout=timeout, **kwargs) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes(chunk_size=8192):
                if len(raw) + len(chunk) > 131072:
                    raise ValueError("oversized platform response")
                raw.extend(chunk)
        envelope = json.loads(raw, object_pairs_hook=unique)
        if envelope.get("success") is not True:
            raise ValueError("platform request not confirmed")
        return envelope["data"]

    def info(self, sid, ownership):
        info = self.request("GET", f"{INSTANCES}/{sid}", sid=sid)
        if (info.get("sandbox_id"), info.get("tenantIdentity")) != (sid, self.tenant):
            raise SandboxIdentityMismatch("wrong sandbox identity")
        metadata = info.get("metadata")
        if not isinstance(metadata, dict) or any(metadata.get(k) != v for k, v in ownership.items()):
            raise SandboxIdentityMismatch("wrong sandbox assignment")
        return info

    def destroy(self, sid, ownership):
        self.request("DELETE", f"{INSTANCES}/{sid}", sid=sid)
        for _ in range(10):
            if self.info(sid, ownership)["status"] == "DESTROYED":
                return
            time.sleep(1)
        raise ValueError("sandbox destruction unconfirmed")

    def terminal(self, sid, raw, deadline):
        seconds = int(min(60, deadline - time.time()))
        if seconds < 1:
            raise ValueError("expired assignment")
        result = self.request(
            "POST",
            f"/arca/api/v1/sandbox/{sid}/terminal/exec_command",
            sid=sid,
            timeout=seconds + 5,
            json={
                "command": COMMAND,
                "env_vars": {"RSI_INPUT": base64.b64encode(raw).decode("ascii")},
                "timeout_in_millis": seconds * 1000,
                "stream": False,
                "output_line_count_limit": 2,
            },
        )
        outputs = result.get("outputs", [])
        if (
            result.get("status") != "completed"
            or type(result.get("exit_code")) is not int
            or result["exit_code"] != 0
            or len(outputs) != 1
            or outputs[0].get("output_type") != "stdout"
            or result.get("output_line_count", 1) != 1
        ):
            raise ValueError("incomplete or invalid plugin output")
        text = outputs[0]["text"]
        if len(text.encode()) > 60000:
            raise ValueError("oversized plugin output")
        record = json.loads(text, object_pairs_hook=unique)
        if not isinstance(record, dict):
            raise TypeError("invalid plugin result")
        return record

    def execute(self, claim):
        remaining = int(claim["deadline"] - time.time())
        if remaining < 3:
            raise ValueError("expired assignment")
        job = claim["job"]
        meeting = job.get("profile") == MEETING
        if meeting:
            if self.relay is None:
                raise ValueError("model relay not enabled")
            self.relay.authorize(claim)
        image = pinned_image(claim["image"])
        raw = json.dumps(job, ensure_ascii=False).encode()
        if len(raw) > 65536 or job["stage"] not in {"parent", "candidate", "strategy"}:
            raise ValueError("invalid assignment")
        ready = min(60, remaining)
        ownership = {"rsi_run": claim["run"], "rsi_stage": job["stage"], "rsi_assignment": uuid4().hex}
        # Create may succeed even if the response is lost. Never log the claim fence or job data.
        print(
            f"RSI allocating run={claim['run']} stage={job['stage']} assignment={ownership['rsi_assignment']}",
            file=sys.stderr,
            flush=True,
        )
        created = self.request(
            "POST",
            INSTANCES,
            timeout=ready + 5,
            json={
                "template_id": self.template,
                "template_version": self.version,
                "image": image,
                "ready_timeout_in_seconds": ready,
                "ttl_in_minutes": math.ceil(min(remaining, 180) / 60),
                "metadata": ownership,
            },
        )
        sid = created.get("sandbox_id")
        if not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", sid):
            raise ValueError("invalid created sandbox id")
        cleanup = False
        try:
            try:
                info = self.info(sid, ownership)
                cleanup = True
            except Exception:
                print(
                    f"RSI ownership unconfirmed run={claim['run']} stage={job['stage']} sandbox={sid}; reconcile by run metadata",
                    file=sys.stderr,
                    flush=True,
                )
                raise
            if (info.get("status"), info.get("template_id"), info.get("image")) != (
                "RUNNING",
                self.template,
                image,
            ):
                raise ValueError("platform did not confirm ready template and digest")
            if any(
                str(info[k]) != str(self.version)
                for k in ("template_version", "templateVersion")
                if k in info
            ):
                raise ValueError("wrong template version")
            if any(info.get(k) for k in ("mountPoints", "volumeMounts", "storage", "storages")) or (
                info.get("outbound_operation_rule") or {}
            ).get("header_operation_rules"):
                raise ValueError("offline profile requires a clean template")
            record = self.terminal(sid, raw, claim["deadline"])
            if set(record) == {"model_request"}:
                if not meeting:
                    raise ValueError("model not admitted")
                reply = self.relay.complete(
                    Turn.model_validate(record["model_request"]),
                    claim["deadline"],
                    seed=None if job["stage"] == "strategy" else job["evaluation"]["seed"],
                )
                raw = json.dumps(job | {"model_reply": reply}, ensure_ascii=False).encode()
                if len(raw) > 65536:
                    raise ValueError("oversized continuation")
                record = self.terminal(sid, raw, claim["deadline"])
                if "model_request" in record:
                    raise ValueError("second model call refused")
            elif meeting and (job["stage"] != "strategy" or record != {"patch": None}):
                raise ValueError("model-backed result required")
        finally:
            try:
                if cleanup:
                    self.destroy(sid, ownership)
            except Exception:
                print(
                    f"RSI cleanup unconfirmed run={claim['run']} stage={job['stage']} sandbox={sid}",
                    file=sys.stderr,
                    flush=True,
                )
                raise
        return {"sandbox": sid, "result": record}


def once(client, provider):
    response = client.post("claim")
    response.raise_for_status()
    if response.status_code == 204:
        return False
    claim = response.json()
    rid, attempt = claim["run"], claim["attempt"]
    if not all(re.fullmatch("[0-9a-f]{32}", v) for v in (rid, attempt)):
        raise ValueError("invalid claim")
    try:
        output = provider.execute(claim)
    except (httpx.HTTPError, ValueError, TypeError, LookupError, AttributeError, RecursionError):
        print(f"RSI execution unconfirmed run={rid}", file=sys.stderr, flush=True)
        output = {"error": "execution_unconfirmed"}
    client.post(f"runs/{rid}/{attempt}/finish", json=output).raise_for_status()
    return True


def main():
    backend = origin(os.environ["RSI_BACKEND_ORIGIN"])
    platform = origin(os.environ["ARCA_BASE_URL"])
    if httpx.URL(backend) == httpx.URL(platform):
        raise ValueError("separate Backend and ARCA origins required")
    tenant = os.environ["ARCA_TENANT_ID"]
    token = os.environ["RSI_WORKER_TOKEN"]
    api_key = os.environ["ARCA_API_KEY"]
    if len(token) < 32 or not api_key.strip() or token == api_key:
        raise ValueError("distinct platform and worker credentials required")
    with (
        ExitStack() as stack,
        httpx.Client(
            base_url=platform,
            verify=tls_verify(),
            trust_env=False,
            follow_redirects=False,
            headers={"x-agent-sandbox-api-key": api_key, "x-agent-sandbox-tenant-id": tenant},
        ) as arca,
        httpx.Client(
            base_url=backend + "/api/internal/evolution-worker/v1/",
            verify=tls_verify(),
            trust_env=False,
            follow_redirects=False,
            timeout=30,
            headers={"Authorization": "Bearer " + token},
        ) as client,
    ):
        relay = open_relay(stack, origin, tls_verify(), (backend, platform), (token, api_key))
        provider = Arca(
            arca, tenant, os.environ["RSI_TEMPLATE_ID"], int(os.environ["RSI_TEMPLATE_VERSION"]), relay
        )
        while True:
            try:
                if once(client, provider):
                    continue
            except (httpx.HTTPError, ValueError):
                print("RSI control exchange unconfirmed", file=sys.stderr, flush=True)
            time.sleep(3)


if __name__ == "__main__":
    main()
