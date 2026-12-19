"""Trusted-network ingress -> native task bridge -> SQL authority/HTTP adapters.

No Gateway, login, credential or signature is installed. External providers are
simulated; this does not verify a deployed ingress's network access controls.
"""

from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.adapters.http.task.context_collab.task_commands import (
    legacy_router,
    router,
)
from agentclaw.community.core.errors import DomainError
from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationTaskBridge,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    current_actor_context,
)
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from agentclaw.community.utils.env_utils import get_current_env
from .host_fixtures import production as production
from .test_production_host import create, active
from .fixtures import inline, options


@pytest.fixture
def internal_client(production):
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.include_router(router)
    app.include_router(legacy_router)
    injector = Injector(auto_bind=False)
    injector.binder.bind(CollaborationTaskBridge, to=production.bridge)
    attach_injector(app, injector)
    with TestClient(app) as client:
        yield client


def identity(collet, dispatch, bot_id="bot-a", request_id="read"):
    return {
        "collet_id": collet.id,
        "bot_id": bot_id,
        "task_id": dispatch["task_id"],
        "attempt_id": dispatch["dispatch_id"],
        "request_id": request_id,
    }


@pytest.mark.asyncio
async def test_no_auth_artifact_report_and_replay(production, internal_client):
    h, client = production, internal_client
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    base = identity(collet, d, request_id="file")
    actor_before = current_actor_context()
    response = client.post(
        "/context/artifacts",
        json={**base, "name": "result", "content": "真实任务结果"},
    )
    assert response.status_code == 200, response.text
    artifact = response.json()["data"]
    # Same attribution, request and content reuse the original immutable artifact.
    assert (
        client.post(
            "/context/artifacts",
            json={**base, "name": "result", "content": "真实任务结果"},
        ).json()
        == response.json()
    )
    payload = {
        **base,
        "request_id": "complete",
        "event": "report_final",
        "payload": {"artifacts": [artifact]},
    }
    response = client.post("/context/commands", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["accepted"]
    count = len(h.providers.sent)
    assert client.post("/context/commands", json=payload).json() == response.json()
    assert len(h.providers.sent) == count
    assert current_actor_context() == actor_before
    await h.dsl.worker.drive(collet.id, h.actor)
    assert h.storage.read(collet.id, h.actor).collet["status"] == "SUCCEEDED"


@pytest.mark.asyncio
async def test_no_auth_task_bridge_accepts_blocked_reports(production, internal_client):
    h, client = production, internal_client
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    payload = {
        **identity(collet, d, request_id="blocked"),
        "event": "report_blocked",
        "payload": {"reason": "需要 Human 确认生产数据授权"},
    }
    response = client.post("/context/commands", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"accepted": True, "status": "RUN_BLOCKED"}
    state = h.storage.read(collet.id, h.actor)
    task = state.tasks[d["task_id"]]
    stage = next(value for value in state.stages if value["id"] == d["stage_id"])
    assert (task["status"], stage["status"]) == ("RUN_BLOCKED", "RUN_BLOCKED")
    assert stage["error_msg"] == "需要 Human 确认生产数据授权"


@pytest.mark.asyncio
async def test_task_context_reverse_lookup_returns_stage_and_rollouts(
    production, internal_client
):
    h, client = production, internal_client
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    body = {
        **identity(collet, d),
        "event": "read_dependencies",
        "payload": {},
    }
    response = client.post(
        "/context/commands", json={k: v for k, v in body.items() if k != "collet_id"}
    )
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    state = h.storage.read(collet.id, h.actor)
    stage = next(value for value in state.stages if value["id"] == d["stage_id"])
    rollout = next(
        value for value in state.rollouts if value["id"] == stage["rollout_id"]
    )
    context = result["task_context"]
    assert context["handoff"] == d["payload"]
    assert context["stage_rollout"] == stage
    assert context["collet_rollout"] == rollout
    assert (
        context["root_collet_rollout"]["id"] == d["payload"]["trace"]["root_rollout_id"]
    )
    assert context["predecessor_stage_rollouts"] == []
    assert result["dependencies"] == d["payload"]["predecessor_tasks"]

    # The explicitly supplied Collet ID remains accepted for existing callers.
    response = client.post("/context/commands", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["task_context"]["handoff"] == d["payload"]


@pytest.mark.asyncio
async def test_dsl_alias_reuses_the_context_command_contract(
    production, internal_client
):
    h, client = production, internal_client
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    payload = {
        **identity(collet, active(h, collet)),
        "event": "read_dependencies",
        "payload": {},
    }
    context_response = client.post("/context/commands", json=payload)
    alias_response = client.post("/dsl/commands", json=payload)
    assert context_response.status_code == 200, context_response.text
    assert alias_response.status_code == 200, alias_response.text
    assert alias_response.json() == context_response.json()


@pytest.mark.asyncio
async def test_internal_ingress_preserves_identity_fences_and_bounds(
    production, internal_client
):
    h, client = production, internal_client
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    payload = {
        **identity(collet, d),
        "event": "read_dependencies",
        "payload": {},
    }
    before = deepcopy(h.storage.read(collet.id, h.actor).tasks)
    # Headers are not credentials or authority for this trusted-network ingress.
    for headers in (
        {},
        {"X-Avernet-Principal": "not-a-signature"},
        {"Authorization": "Bearer ignored", "Cookie": "ignored=value"},
    ):
        response = client.post("/context/commands", json=payload, headers=headers)
        assert response.status_code == 200, response.text
    for field in ("actor", "owner_id", "tenant", "env", "route"):
        assert (
            client.post(
                "/context/commands", json={**payload, field: "not-accepted"}
            ).status_code
            == 422
        )
    assert (
        client.post(
            "/context/commands",
            json={k: v for k, v in payload.items() if k != "bot_id"},
        ).status_code
        == 422
    )
    for bot in ("", " " * 2, "x" * 257):
        assert (
            client.post(
                "/context/commands", json={**payload, "bot_id": bot}
            ).status_code
            == 422
        )
    assert (
        client.post(
            "/context/commands", json={**payload, "bot_id": "bot-b"}
        ).status_code
        == 403
    )
    for field in ("task_id", "attempt_id"):
        assert (
            client.post(
                "/context/commands", json={**payload, field: "unknown"}
            ).status_code
            == 422
        )
    assert (
        client.post(
            "/context/artifacts",
            json={**identity(collet, d, "bot-b"), "name": "bad", "content": "bad"},
        ).status_code
        == 403
    )
    for resource in ("commands", "artifacts"):
        assert (
            client.post("/context/" + resource, content=b"x" * 65537).status_code == 413
        )
    assert h.storage.read(collet.id, h.actor).tasks == before


@pytest.mark.asyncio
async def test_internal_bridge_keeps_server_tenant_and_environment(
    production, internal_client, monkeypatch
):
    h, client = production, internal_client
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    payload = {
        **identity(collet, active(h, collet)),
        "event": "read_dependencies",
        "payload": {},
    }
    with avernet_tenant_scope("foreign"):
        assert client.post("/context/commands", json=payload).status_code == 404
    with monkeypatch.context() as patch:
        patch.setenv("SERVER_ENV", "pre" if get_current_env() != "pre" else "dev")
        assert client.post("/context/commands", json=payload).status_code == 404
    assert client.post("/context/commands", json=payload).status_code == 200


@pytest.mark.asyncio
async def test_no_auth_group_attributes_each_worker_and_fences_coordinator(
    production, internal_client
):
    h, client = production, internal_client
    collet = await create(
        h,
        options(
            "open_discuss",
            {"discussion_mode": "group", "min_participants": 2, "max_participants": 2},
        ),
    )
    d = active(h, collet)
    bots = d["payload"]["execution_context"]["roster"]
    artifacts = []
    for bot in bots:
        response = client.post(
            "/context/artifacts",
            json={
                **identity(collet, d, bot, "artifact"),
                "name": "result",
                "content": bot,
            },
        )
        assert response.status_code == 200, response.text
        artifacts.append(response.json()["data"])
    response = client.post(
        "/context/commands",
        json={
            **identity(collet, d, bots[0]),
            "event": "read_dependencies",
            "payload": {},
        },
    )
    assert response.status_code == 200, response.text
    assert {
        a["creator_bot"] for a in response.json()["data"]["member_artifacts"]
    } == set(bots)
    payload = {
        **identity(collet, d, bots[1], "complete"),
        "event": "report_final",
        "payload": {"artifacts": artifacts},
    }
    assert client.post("/context/commands", json=payload).status_code == 403
    response = client.post("/context/commands", json={**payload, "bot_id": bots[0]})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["accepted"]


@pytest.mark.asyncio
async def test_internal_bridge_rejects_superseded_attempt_artifacts(
    production, internal_client
):
    h, client = production, internal_client
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    base = identity(collet, active(h, collet))
    response = client.post(
        "/context/commands",
        json={
            **base,
            "event": "report_error",
            "payload": {"error_type": "worker_failed"},
        },
    )
    assert response.status_code == 200, response.text
    assert (
        client.post(
            "/context/artifacts", json={**base, "name": "late", "content": "late"}
        ).status_code
        == 409
    )
    response = client.post(
        "/context/commands",
        json={
            **base,
            "request_id": "late",
            "event": "read_dependencies",
            "payload": {},
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"accepted": False, "late": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("max_stages", [1, 2])
async def test_relay_requires_decision_before_final_and_can_retry_safely(
    production, internal_client, max_stages
):
    h, client = production, internal_client
    collet = await create(
        h,
        options("relay_distributed", {"max_rollout_num": 1, "max_stages": max_stages}),
    )
    d = active(h, collet)
    base = identity(collet, d, bot_id=next(iter(d["members"])))
    artifact = client.post(
        "/context/artifacts",
        json={**base, "name": "result", "content": "verified result"},
    ).json()["data"]
    final = {
        **base,
        "request_id": "final",
        "event": "report_final",
        "payload": {"artifacts": [artifact]},
    }
    before = h.storage.read(collet.id, h.actor)
    response = client.post("/context/commands", json=final)
    assert response.status_code == 409
    assert response.json()["data"] == {"reason": "relay_decision_required"}
    after = h.storage.read(collet.id, h.actor)
    assert after.collet == before.collet
    assert after.tasks == before.tasks
    assert after.receipts == before.receipts
    assert after.stages == before.stages
    finish = {
        **base,
        "request_id": "finish",
        "event": "propose_finish",
        "payload": {"evidence_refs": [artifact["artifact_id"]]},
    }
    assert client.post("/context/commands", json=finish).json()["data"] == {
        "accepted": True
    }
    response = client.post("/context/commands", json=final)
    assert response.status_code == 200
    assert response.json()["data"] == {"accepted": True, "status": "SUCCEEDED"}
    await h.dsl.worker.drive(collet.id, h.actor)
    assert h.storage.read(collet.id, h.actor).collet["status"] == "SUCCEEDED"
    assert client.post("/context/commands", json=final).json() == response.json()
    assert client.post("/context/commands", json=finish).json()["data"] == {
        "accepted": True
    }
    finish["request_id"] = "another-finish"
    response = client.post("/context/commands", json=finish)
    assert response.status_code == 409
    assert response.json()["data"] == {"reason": "execution_already_terminal"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refs,reason",
    [
        (["artifact:" + "a" * 32], "invalid_artifact_id"),
        (["result prose must not leak"], "invalid_artifact_id"),
        (["g" * 32], "invalid_artifact_id"),
        (["a" * 32, "a" * 32], "invalid_finish_evidence"),
        (["f" * 32], "artifact_not_found"),
    ],
)
async def test_finish_rejects_invalid_evidence_with_safe_reason(
    production, internal_client, refs, reason
):
    h, client = production, internal_client
    collet = await create(h, options("relay_distributed", {"max_rollout_num": 1}))
    d = active(h, collet)
    before = h.storage.read(collet.id, h.actor)
    response = client.post(
        "/context/commands",
        json={
            **identity(collet, d, bot_id=next(iter(d["members"]))),
            "event": "propose_finish",
            "payload": {"evidence_refs": refs},
        },
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == 422000
    assert body["data"] == {"reason": reason}
    assert "result prose" not in response.text
    after = h.storage.read(collet.id, h.actor)
    assert after.collet == before.collet
    assert after.tasks == before.tasks
    assert after.receipts == before.receipts
