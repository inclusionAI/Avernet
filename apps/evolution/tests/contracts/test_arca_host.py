"""Platform wire, digest gate and fail-closed cleanup (no platform credentials)."""

import base64
import json
import time
from secrets import token_hex

import httpx
import pytest

from avernet_evolution.plugins.arca_agent import COMMAND, INSTANCES, Arca, origin

IMAGE = "registry.test/smoke@sha256:" + "a" * 64
SID = "sandbox-unit"
RID = "b" * 32


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "tag",
        "template-version",
        "mount",
        "exit",
        "wrong-tenant",
        "info-timeout",
        "wrong-run",
        "wrong-stage",
        "wrong-assignment",
        "missing-metadata",
        "cleanup",
        "duplicate-json",
        "deep-output",
        "expired",
        "create-timeout",
    ],
)
def test_provider(fault, monkeypatch):
    platform_key = token_hex(32)
    assignment = []
    calls = []
    monkeypatch.setattr("avernet_evolution.plugins.arca_agent.time.sleep", lambda _: None)

    def platform(req):
        calls.append(req.method)
        assert "authorization" not in req.headers
        assert req.headers["x-agent-sandbox-api-key"] == platform_key
        if req.url.path == INSTANCES:
            body = json.loads(req.content)
            assert body["template_version"] == 7 and body["image"] == IMAGE
            assignment.append(body["metadata"]["rsi_assignment"])
            assert len(assignment[0]) == 32 and assignment[0] != "e" * 32
            assert body["metadata"] == {
                "rsi_run": RID,
                "rsi_stage": "parent",
                "rsi_assignment": assignment[0],
            }
            assert body["ttl_in_minutes"] <= 3 and "envs" not in body
            if fault == "create-timeout":
                raise httpx.ReadTimeout("unconfirmed")
            data = {"sandbox_id": SID}
        else:
            assert req.headers["x-agent-sandbox-id"] == SID
            if req.method == "GET":
                if fault == "info-timeout":
                    raise httpx.ReadTimeout("unconfirmed")
                status = "RUNNING"
                if "DELETE" in calls:
                    status = "TERMINATING" if calls[-2] == "DELETE" or fault == "cleanup" else "DESTROYED"
                data = {
                    "sandbox_id": SID,
                    "tenantIdentity": "wrong" if fault == "wrong-tenant" else "team",
                    "status": status,
                    "metadata": {
                        "rsi_assignment": "other" if fault == "wrong-assignment" else assignment[0],
                        "rsi_run": "other" if fault == "wrong-run" else RID,
                        "rsi_stage": "candidate" if fault == "wrong-stage" else "parent",
                    },
                    "image": "latest" if fault == "tag" else IMAGE,
                    "template_id": "tpl",
                    "template_version": 8 if fault == "template-version" else 7,
                    "mountPoints": [{}] if fault == "mount" else [],
                }
                if fault == "missing-metadata":
                    del data["metadata"]
            elif req.method == "DELETE":
                data = 1
            else:
                assert req.url.path == f"/arca/api/v1/sandbox/{SID}/terminal/exec_command"
                body = json.loads(req.content)
                assert body["command"] == COMMAND and 0 < body["timeout_in_millis"] <= 60000
                assert json.loads(base64.b64decode(body["env_vars"]["RSI_INPUT"])) == {
                    "stage": "parent",
                    "text": "untrusted $(text)",
                }
                text = {
                    "duplicate-json": '{"x":1,"x":2}',
                    "deep-output": "[" * 5000 + "0" + "]" * 5000,
                }.get(fault, '{"score":1}\n')
                data = {
                    "status": "completed",
                    "exit_code": int(fault == "exit"),
                    "outputs": [
                        {
                            "output_type": "stdout",
                            "text": text,
                        }
                    ],
                }
        return httpx.Response(200, json={"success": True, "data": data})

    claim = {
        "run": RID,
        "attempt": "e" * 32,
        "image": IMAGE,
        "deadline": time.time() + (-1 if fault == "expired" else 300),
        "job": {"stage": "parent", "text": "untrusted $(text)"},
    }
    with httpx.Client(
        transport=httpx.MockTransport(platform),
        base_url="https://platform.test",
        headers={"x-agent-sandbox-api-key": platform_key},
    ) as client:
        provider = Arca(client, "team", "tpl", 7)
        if fault:
            with pytest.raises((ValueError, TypeError, httpx.ReadTimeout, RecursionError)):
                provider.execute(claim)
        else:
            assert provider.execute(claim) == {"sandbox": SID, "result": {"score": 1}}
    if fault == "expired":
        assert not calls
    elif fault == "create-timeout":
        assert calls == ["POST"]
    elif fault in {
        "wrong-tenant",
        "info-timeout",
        "wrong-run",
        "wrong-stage",
        "wrong-assignment",
        "missing-metadata",
    }:
        assert calls == ["POST", "GET"]
    else:
        assert calls.count("DELETE") == 1
        assert calls.count("POST") == (1 if fault in {"tag", "template-version", "mount"} else 2)
        assert calls[-1] == "GET"


@pytest.mark.parametrize(
    "value", ["https://portal.test/sandbox?tenant=dev", "http://service.test", "https://key@service.test"]
)
def test_no_console_or_insecure_origin(value):
    with pytest.raises(ValueError):
        origin(value)


def test_backend_and_probe_use_a_scoped_client(monkeypatch):
    from avernet_evolution.plugins.arca_agent import open_arca

    key = token_hex(32)
    for name, value in {
        "ARCA_BASE_URL": "https://platform.test",
        "ARCA_API_KEY": key,
        "ARCA_TENANT_ID": "test",
        "RSI_TEMPLATE_ID": "sandbox-template",
        "RSI_TEMPLATE_VERSION": "7",
    }.items():
        monkeypatch.setenv(name, value)
    for name in (
        "RSI_CA_BUNDLE",
        "RSI_MODEL_ORIGIN",
        "RSI_MODEL_TOKEN",
        "RSI_MODEL_ID",
        "RSI_MODEL_CALL_MAX_USD",
    ):
        monkeypatch.delenv(name, raising=False)
    with open_arca() as host:
        assert host.version == 7 and host.relay is None
        assert host.client.headers["x-agent-sandbox-tenant-id"] == host.tenant == "test"
        assert host.client.headers["x-agent-sandbox-api-key"] == key
        assert not host.client.is_closed
    assert host.client.is_closed
    with pytest.raises(ValueError, match="matching model relay"), open_arca(meeting_model="approved"):
        pytest.fail("missing model must not reach the sandbox")
