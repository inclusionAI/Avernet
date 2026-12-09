"""Trusted internal ingress + scoped tenant + real engine/SQL progress."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.core.errors import DomainError
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
    current_actor_context,
)
from agentclaw.community.adapters.http.task.context_collab.events import (
    ProgressReport,
    router,
)
from agentclaw.community.api.task.rollout_progress_service import (
    RolloutProgressServiceProtocol,
)
from agentclaw.community.plugin_api.auth import AuthPlugin
from agentclaw.community.plugins.local.auth import LocalAuth
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
    encode_snapshot,
)
from agentclaw.community.utils.avernet_tenant import (
    DEFAULT_AVERNET_TENANT,
    avernet_tenant_scope,
)

PATH = "/api/v1/collaboration/task/context_collab/events"


@pytest.fixture
def progress_client(runtime):
    injector = Injector(auto_bind=False)
    injector.binder.bind(RolloutProgressServiceProtocol, to=runtime.engine)
    injector.binder.bind(AuthPlugin, to=LocalAuth())
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.include_router(router, prefix="/api/v1/collaboration/task")
    attach_injector(app, injector)

    def headers(user_id="profile-owner"):
        return {"x-user-id": user_id}

    with TestClient(app) as client:
        yield client, headers


async def running_report(h):
    await h.engine.advance(h.collet.id, h.owner)
    await h.engine.advance(h.collet.id, h.owner)
    snapshot = h.repository.get_collet(h.collet.id)
    stage = snapshot.current().stages[0]
    return {
        "request_id": "owner-report",
        "event": {
            "type": "RUN_FAILED",
            "stage_rollout_id": stage.stage_rollout_id,
            "artifacts": [],
            "acceptances": [],
            "error_msg": "execution failed",
        },
    }


@pytest.mark.asyncio
async def test_owner_failure_without_bot_signature_commits_and_replays(
    created, progress_client
):
    h = created
    client, headers = progress_client
    body = await running_report(h)
    ambient = ActorContext(PrincipalRef("human", "unrelated"), "test")
    with actor_context_scope(ambient):
        response = client.post(
            PATH, json=body, headers={**headers(), "X-Avernet-Principal": "not-a-jwt"}
        )
        assert current_actor_context() == ambient
    assert response.status_code == 200, response.text
    assert response.json()["data"]["accepted"] is True
    assert client.post(PATH, json=body, headers=headers()).json() == response.json()
    stored = h.repository.get_collet(h.collet.id)
    assert stored.collet.status.value == "RUN_FAILED"
    assert stored.current().stages[0].error_msg == "execution failed"
    assert not h.evidence.verify.called


@pytest.mark.asyncio
async def test_user_identity_tenant_and_attempt_are_not_body_authority(
    created, progress_client
):
    h = created
    client, headers = progress_client
    body = await running_report(h)
    revision = h.repository.get_collet(h.collet.id).revision
    for request_headers in (
        {},
        {"X-Avernet-Principal": "not-a-user-login"},
    ):
        response = client.post(PATH, json=body, headers=request_headers)
        assert response.status_code == 200, response.text
    revision = h.repository.get_collet(h.collet.id).revision
    with avernet_tenant_scope("other-tenant"):
        response = client.post(PATH, json=body, headers=headers())
        assert response.status_code == 404, response.text
    ambient = ActorContext(PrincipalRef("human", "unrelated"), "test")
    with actor_context_scope(ambient):
        bad = client.post(PATH, json={**body, "attempt": "forged"}, headers=headers())
        assert current_actor_context() == ambient
    assert bad.status_code == 422
    assert h.repository.get_collet(h.collet.id).revision == revision
    assert not h.evidence.verify.called


@pytest.mark.asyncio
async def test_owner_success_still_needs_trusted_evidence_verifier(
    created, progress_client
):
    h = created
    client, headers = progress_client
    body = await running_report(h)
    body["event"].update(
        type="ACCEPTANCE_SUCCEED",
        error_msg="",
        artifacts=[
            {
                "type": "text",
                "name": "design",
                "content": {"text": "reviewed design"},
            }
        ],
        acceptances=[
            {"condition": "design is complete", "passed": True, "reason": "verified"}
        ],
    )
    h.evidence.owner = PrincipalRef("human", "another-verifier")
    denied = client.post(PATH, json=body, headers=headers())
    assert denied.status_code == 403
    h.evidence.owner = h.owner.actor
    response = client.post(PATH, json=body, headers=headers())
    assert response.status_code == 200, response.text
    assert h.evidence.verify.call_args.args[-1].actor == PrincipalRef(
        "human", "profile-owner"
    )
    assert (
        h.repository.get_collet(h.collet.id).current().stages[0].status.value
        == "ACCEPTANCE_SUCCEED"
    )


@pytest.mark.asyncio
async def test_progress_rejects_body_actor_tenant_and_server_owned_execution_fields(
    created, progress_client
):
    h = created
    client, headers = progress_client
    body = await running_report(h)
    revision = h.repository.get_collet(h.collet.id).revision
    for changed in (
        {**body, "actor": {"type": "human", "id": "profile-owner"}},
        {**body, "tenant": DEFAULT_AVERNET_TENANT},
        {**body, "expected_revision": 1},
        {**body, "expected_revision": True},
        {**body, "attempt": "stage-execution:3"},
        {**body, "event": {**body["event"], "actor": "worker-a"}},
    ):
        assert client.post(PATH, json=changed, headers=headers()).status_code == 422
    assert h.repository.get_collet(h.collet.id).revision == revision


def test_progress_bounds_body_before_json_parsing_or_execution(
    progress_client, runtime
):
    from agentclaw.community.adapters.http.task.product_body_limits import (
        MAX_PRODUCT_BODY_BYTES,
    )

    client, headers = progress_client
    response = client.post(
        PATH,
        content=b"x" * (MAX_PRODUCT_BODY_BYTES + 1),
        headers={**headers(), "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert not runtime.evidence.verify.called and not runtime.calls


def test_progress_bounds_streamed_body_without_content_length(progress_client, runtime):
    from agentclaw.community.adapters.http.task.product_body_limits import (
        MAX_PRODUCT_BODY_BYTES,
    )

    client, headers = progress_client
    chunks = (b"x" * (MAX_PRODUCT_BODY_BYTES // 2) for _ in range(3))
    response = client.post(
        PATH, content=chunks, headers={**headers(), "Content-Type": "application/json"}
    )
    assert response.status_code == 413
    assert not runtime.evidence.verify.called and not runtime.calls


def test_progress_schema_has_no_caller_revision_or_attempt(progress_client):
    client, _ = progress_client
    schema = client.get("/openapi.json").json()["components"]["schemas"][
        "ProgressReport"
    ]
    assert set(schema["properties"]) == {"event", "request_id"}
    assert set(schema["required"]) == {"event", "request_id"}
    assert set(ProgressReport.model_fields) == {"event", "request_id"}


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", ["RUN_FINISHED", "ACCEPTANCE_SUCCEED"])
@pytest.mark.parametrize(
    "artifact_type,content",
    [
        ("document", {"text": "report"}),
        ("file", {"text": "not an uploaded file"}),
        ("text", {"link": "https://example.org/report", "desc": "report"}),
    ],
)
async def test_http_rejects_unknown_or_mismatched_artifact_type_without_effects(
    created, progress_client, event_type, artifact_type, content
):
    h = created
    client, headers = progress_client
    body = await running_report(h)
    body["event"].update(
        type=event_type,
        artifacts=[{"type": artifact_type, "name": "report", "content": content}],
        error_msg="",
        acceptances=[]
        if event_type == "RUN_FINISHED"
        else [{"condition": "design is complete", "passed": True, "reason": "checked"}],
    )
    before = encode_snapshot(h.repository.get_collet(h.collet.id))
    sends_before = len(h.calls)
    response = client.post(PATH, json=body, headers=headers())
    assert response.status_code == 422, response.text
    assert response.json()["code"] == 422000
    assert encode_snapshot(h.repository.get_collet(h.collet.id)) == before
    assert len(h.calls) == sends_before
    h.evidence.verify.assert_not_awaited()
