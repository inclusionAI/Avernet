"""Signed ingress -> native task bridge -> SQL authority and real HTTP adapters."""

import secrets
from datetime import datetime, timedelta, timezone
import jwt
import pytest
from fastapi import FastAPI
from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.core.errors import DomainError
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector
from agentclaw.community.adapters.http.task.context_collab.task_commands import router
from agentclaw.community.adapters.http.task import commission_a2a_auth
from agentclaw.community.core.gateway_principal import PrincipalVerifierConfig
from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationTaskBridge,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from .host_fixtures import production as production
from .test_production_host import create, active
from .fixtures import inline


@pytest.fixture
def signed_client(production, monkeypatch):
    key = secrets.token_hex(32)
    monkeypatch.setattr(
        commission_a2a_auth,
        "get_principal_verifier_config",
        lambda: PrincipalVerifierConfig(key, "backend", "gateway"),
    )
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.include_router(router)
    injector = Injector(auto_bind=False)
    injector.binder.bind(CollaborationTaskBridge, to=production.bridge)
    attach_injector(app, injector)

    def headers(
        *, bot="bot-a", owner="owner-bot-a", tenant=None, expired=False, human=False
    ):
        now = datetime.now(timezone.utc)
        tenant = tenant or get_current_avernet_tenant()
        principals = [
            {
                "type": "bot",
                "tenant": tenant,
                "bot": {
                    "bot_uuid": bot,
                    "owner_id": owner,
                    "app_id": 1,
                    "agent_code": "worker",
                    "tenant": tenant,
                },
            }
        ]
        if human:
            principals = [{"type": "user", "user": {"staff_id": owner}}]
        token = jwt.encode(
            {
                "iss": "gateway",
                "aud": "backend",
                "iat": now - timedelta(minutes=10),
                "exp": now + timedelta(minutes=-1 if expired else 5),
                "principals": principals,
            },
            key,
            algorithm="HS256",
        )
        return {"X-Avernet-Principal": token}

    with TestClient(app) as client:
        yield client, headers


@pytest.mark.asyncio
async def test_signed_artifact_report_and_replay(production, signed_client):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    client, headers = signed_client
    base = {
        "collet_id": collet.id,
        "task_id": d["task_id"],
        "attempt_id": d["dispatch_id"],
        "request_id": "file",
    }
    response = client.post(
        "/dsl/artifacts",
        headers=headers(),
        json={**base, "name": "result", "content": "真实任务结果"},
    )
    assert response.status_code == 200, response.text
    artifact = response.json()["data"]
    payload = {
        **base,
        "request_id": "complete",
        "event": "report_final",
        "payload": {"artifacts": [artifact]},
    }
    response = client.post("/dsl/commands", headers=headers(), json=payload)
    assert response.status_code == 200 and response.json()["data"]["accepted"]
    count = len(h.providers.sent)
    assert (
        client.post("/dsl/commands", headers=headers(), json=payload).json()
        == response.json()
    )
    assert len(h.providers.sent) == count


@pytest.mark.asyncio
async def test_signed_identity_cannot_be_overridden_or_replaced_by_sso(
    production, signed_client
):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    client, headers = signed_client
    payload = {
        "collet_id": collet.id,
        "task_id": d["task_id"],
        "attempt_id": d["dispatch_id"],
        "request_id": "read",
        "event": "read_dependencies",
        "payload": {},
    }
    for bad in (
        {},
        {"X-Avernet-Principal": "forged"},
        headers(expired=True),
        headers(human=True),
    ):
        assert (
            client.post("/dsl/commands", json=payload, headers=bad).status_code == 401
        )
    assert (
        client.post(
            "/dsl/commands", headers=headers(), json={**payload, "actor": "bot-a"}
        ).status_code
        == 422
    )
    # These are correctly signed but NOT admitted. No owner impersonation.
    assert (
        client.post(
            "/dsl/commands",
            headers=headers(bot="bot-b", owner="owner-bot-b"),
            json=payload,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/dsl/commands", headers=headers(owner="wrong-owner"), json=payload
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/dsl/commands", headers=headers(tenant="foreign"), json=payload
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/dsl/commands", headers=headers(), content=b"x" * 65537
        ).status_code
        == 413
    )
