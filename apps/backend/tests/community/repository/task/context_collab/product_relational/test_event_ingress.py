"""Signed HTTP -> real DI/SQL -> verified progress -> synchronous DAG advance."""

import asyncio
import json
import logging
import secrets
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.adapters.http.task import commission_a2a_auth
from agentclaw.community.adapters.http.task.collaboration_registration import (
    mount_collaboration_routers,
)
from agentclaw.community.api.task.product_profile_service import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.errors import DomainError
from agentclaw.community.core.gateway_principal import PrincipalVerifierConfig
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    BotSendResult,
    BotSessionRuntimeStatus,
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_engine import (
    RolloutEngine,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
    EventRow,
    StageRolloutRow,
)
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import DEFAULT_AVERNET_TENANT

PATHS = [
    "/api/v1/collaboration/task/context_collab/events",
    "/api/v1/collaboration/task/product-progress",
]


class LiveBots:
    def classify_forum_recipient(self, bot_id):
        assert bot_id == "worker"
        return "live", "creator"


@pytest.fixture(params=PATHS)
def ingress(business, monkeypatch, request):
    h = business
    key = secrets.token_hex(32)
    monkeypatch.setattr(
        commission_a2a_auth,
        "get_principal_verifier_config",
        lambda: PrincipalVerifierConfig(key, "backend", "gateway"),
    )

    async def send(**kwargs):
        return BotSendResult(kwargs["message_id"], f"session-{kwargs['message_id']}")

    async def observe(session_id, **kwargs):
        return BotSessionRuntimeStatus(
            session_id=session_id,
            found=True,
            run_id=session_id.removeprefix("session-"),
            state="final",
            started_at=1,
            last_event_seq=1,
        )

    bot = SimpleNamespace(
        send_message=AsyncMock(side_effect=send),
        get_session_runtime_status=AsyncMock(side_effect=observe),
        send_and_wait_async=AsyncMock(
            return_value={
                "result": {
                    "content": json.dumps(
                        {
                            "action": "RE_DO",
                            "message": "retry after feedback",
                            "rerun": ["z_design"],
                            "patches": [],
                            "request_feedback": False,
                        }
                    )
                }
            }
        ),
    )
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=h.db)
    injector.binder.bind(BotRepository, to=LiveBots())
    injector.binder.bind(OpenApiBotDeliveryPort, to=bot)
    injector.binder.bind(
        NotifyMessagesProvider, to=SimpleNamespace(channels={"markdown"})
    )
    service = injector.get(ProductProfileServiceProtocol)
    engine = injector.get(RolloutEngine)

    async def create():
        with actor_context_scope(h.owner):
            profile = await service.create_product_profile("coding", h.stages)
            collet = await service.create_product_collet(profile.id, "implement")
            snapshot = engine.repository.get_collet(collet.id)
        return snapshot

    snapshot = asyncio.run(create())
    stage = snapshot.current().stages[0]
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    mount_collaboration_routers(app)
    attach_injector(app, injector)

    def headers(bot_id="worker", owner="creator", tenant=DEFAULT_AVERNET_TENANT):
        now = int(time())
        claims = {
            "iss": "gateway",
            "aud": "backend",
            "iat": now,
            "exp": now + 300,
            "principals": [
                {
                    "type": "bot",
                    "tenant": tenant,
                    "bot": {
                        "bot_uuid": bot_id,
                        "owner_id": owner,
                        "tenant": tenant,
                        "app_id": 1,
                        "agent_code": "executor",
                    },
                }
            ],
        }
        return {"X-Avernet-Principal": jwt.encode(claims, key, algorithm="HS256")}

    body = {
        "request_id": "event-1",
        "attempt": f"stage-execution:{stage.stage_rollout_id}",
        "expected_revision": snapshot.revision,
        "event": {
            "type": "RUN_FAILED",
            "stage_rollout_id": stage.stage_rollout_id,
            "artifacts": [],
            "acceptances": [],
            "error_msg": "execution failed",
        },
    }
    with TestClient(app) as client:
        yield SimpleNamespace(
            business=h,
            client=client,
            path=request.param,
            headers=headers,
            body=body,
            snapshot=snapshot,
            engine=engine,
            bot=bot,
        )


def test_failure_persists_full_event_and_bot_provenance_once(ingress, caplog):
    caplog.set_level(logging.INFO, logger="start")
    h = ingress
    response = h.client.post(h.path, json=h.body, headers=h.headers())
    assert response.status_code == 200, response.text
    assert response.json()["data"]["accepted"] is True
    with h.business.db.orm_session() as session:
        fact = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .one()
        )
        assert json.loads(fact.payload)["event"] == h.body["event"]
        assert json.loads(fact.payload)["attempt"] == h.body["attempt"]
        assert json.loads(fact.actor_ref) == PrincipalRef("bot", "worker").to_dict()
        assert fact.collet_stage_rollout_id == h.body["event"]["stage_rollout_id"]
        assert fact.collet_rollout_id == h.snapshot.current_rollout_id
        assert fact.context_version_after == h.body["expected_revision"] + 1
        assert session.get(ColletRow, h.snapshot.collet.id).status == "RUN_FAILED"
        count = session.query(EventRow).count()
    other_path = next(path for path in PATHS if path != h.path)
    replay = h.client.post(other_path, json=h.body, headers=h.headers())
    assert replay.status_code == 200, replay.text
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count
    # Interactive MultiRollout cannot silently rerun after a runtime failure.
    assert h.bot.send_message.await_count == 1
    messages = [entry.getMessage() for entry in caplog.records]
    assert any(
        "CONTEXT_COLLAB， http.progress.entered" in message for message in messages
    )
    assert any(
        "CONTEXT_COLLAB， rollout.report.committed" in message for message in messages
    )
    assert any(
        "CONTEXT_COLLAB， rollout.report.replayed" in message for message in messages
    )
    assert all(h.body["event"]["error_msg"] not in message for message in messages)


def test_verified_pass_persists_evidence_and_dispatches_next_stage(ingress, caplog):
    caplog.set_level(logging.INFO, logger="start")
    h = ingress
    with actor_context_scope(h.business.owner):
        asyncio.run(h.engine.advance(h.snapshot.collet.id, h.business.owner))
        snapshot = h.engine.repository.get_collet(h.snapshot.collet.id)
    h.body["expected_revision"] = snapshot.revision
    h.body["event"].update(
        type="ACCEPTANCE_SUCCEED",
        error_msg="",
        artifacts=[
            {"type": "document", "name": "design", "content": {"text": "design"}}
        ],
        acceptances=[
            {"condition": "design accepted", "passed": True, "reason": "verified"}
        ],
    )
    ambient = ActorContext(PrincipalRef("human", "unrelated"), "test")
    with actor_context_scope(ambient):
        response = h.client.post(h.path, json=h.body, headers=h.headers())
        assert current_actor_context() == ambient
    assert response.status_code == 200, response.text
    assert response.json()["data"]["advanced_after_progress"] is True
    assert h.bot.send_message.await_count == 2
    with h.business.db.orm_session() as session:
        fact = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .one()
        )
        assert json.loads(fact.payload)["event"] == h.body["event"]
        stages = session.query(StageRolloutRow).order_by(StageRolloutRow.id).all()
        assert [stage.status for stage in stages] == ["ACCEPTANCE_SUCCEED", "RUNNING"]
    messages = [entry.getMessage() for entry in caplog.records]
    for point in (
        "http.progress.entered",
        "rollout.report.committed",
        "rollout.stage.ready",
        "rollout.stage.dispatch_reserved",
        "rollout.stage.dispatch_committed",
        "rollout.report.advance_returned",
        "http.progress.returned",
    ):
        assert any(
            message.startswith("CONTEXT_COLLAB， " + point) for message in messages
        ), point
    assert all('"text": "design"' not in message for message in messages)
    replay = h.client.post(h.path, json=h.body, headers=h.headers())
    assert replay.status_code == 200
    assert h.bot.send_message.await_count == 2


@pytest.mark.parametrize(
    "who,status",
    [
        ("unsigned", 401),
        ("wrong-bot", 403),
        ("wrong-owner", 403),
        ("wrong-tenant", 404),
    ],
)
def test_rejected_identity_never_writes_an_event(ingress, who, status):
    h = ingress
    headers = {
        "unsigned": {"x-user-id": "creator"},
        "wrong-bot": h.headers(bot_id="another-bot"),
        "wrong-owner": h.headers(owner="another-owner"),
        "wrong-tenant": h.headers(tenant="another-tenant"),
    }[who]
    with h.business.db.orm_session() as session:
        count = session.query(EventRow).count()
    response = h.client.post(h.path, json=h.body, headers=headers)
    assert response.status_code == status, response.text
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count
        assert (
            session.get(ColletRow, h.snapshot.collet.id).context_version
            == h.body["expected_revision"]
        )


def test_persistence_failure_rolls_back_event_state_and_receipt(ingress):
    from sqlalchemy import event

    h = ingress

    def reject_progress(mapper, connection, target):
        if target.event_kind == "product_runtime.stage.progress":
            raise DomainError("event storage unavailable")

    with h.business.db.orm_session() as session:
        count = session.query(EventRow).count()
    event.listen(EventRow, "before_insert", reject_progress)
    try:
        response = h.client.post(h.path, json=h.body, headers=h.headers())
        assert response.status_code >= 400
    finally:
        event.remove(EventRow, "before_insert", reject_progress)
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count
        assert (
            session.get(ColletRow, h.snapshot.collet.id).context_version
            == h.body["expected_revision"]
        )
    assert h.bot.send_message.await_count == 1


@pytest.mark.parametrize(
    "change,status",
    [
        ({"attempt": "forged"}, 409),
        ({"expected_revision": 1}, 409),
        ({"expected_revision": True}, 422),
        ({"actor": "creator"}, 422),
        ({"tenant": "another-tenant"}, 422),
    ],
)
def test_invalid_or_stale_report_leaves_database_unchanged(ingress, change, status):
    h = ingress
    with h.business.db.orm_session() as session:
        count = session.query(EventRow).count()
    response = h.client.post(h.path, json={**h.body, **change}, headers=h.headers())
    assert response.status_code == status, response.text
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count
        assert (
            session.get(ColletRow, h.snapshot.collet.id).context_version
            == h.body["expected_revision"]
        )


def test_acceptance_failure_does_not_start_an_automatic_successor(ingress):
    h = ingress
    with actor_context_scope(h.business.owner):
        asyncio.run(h.engine.advance(h.snapshot.collet.id, h.business.owner))
        snapshot = h.engine.repository.get_collet(h.snapshot.collet.id)
    h.body["expected_revision"] = snapshot.revision
    h.body["event"].update(
        type="ACCEPTANCE_FAILED",
        error_msg="",
        acceptances=[
            {
                "condition": "design accepted",
                "passed": False,
                "reason": "needs revision",
            }
        ],
    )
    response = h.client.post(h.path, json=h.body, headers=h.headers())
    assert response.status_code == 200, response.text
    with h.business.db.orm_session() as session:
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .count()
            == 1
        )
        assert (
            session.get(ColletRow, h.snapshot.collet.id).status == "ACCEPTANCE_FAILED"
        )
    assert h.bot.send_message.await_count == 1


def test_signed_report_has_body_limit_and_no_fake_runtime_completion(ingress):
    from agentclaw.community.adapters.http.task.product_body_limits import (
        MAX_PRODUCT_BODY_BYTES,
    )

    h = ingress
    response = h.client.post(
        h.path,
        content=b"x" * (MAX_PRODUCT_BODY_BYTES + 1),
        headers={**h.headers(), "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    # The executor cannot manufacture RUN_FINISHED with an arbitrary event kind.
    response = h.client.post(
        h.path,
        json={**h.body, "event": {**h.body["event"], "type": "RUN_FINISHED"}},
        headers=h.headers(),
    )
    assert response.status_code == 422
    with h.business.db.orm_session() as session:
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .count()
            == 0
        )


@pytest.mark.parametrize(
    "source,actor,owner,action",
    [
        (
            "api",
            PrincipalRef("bot", "worker"),
            PrincipalRef("human", "creator"),
            "read",
        ),
        (
            "product_progress",
            PrincipalRef("human", "other"),
            PrincipalRef("human", "creator"),
            "read",
        ),
        (
            "product_progress",
            PrincipalRef("bot", "worker"),
            PrincipalRef("human", "other"),
            "read",
        ),
        (
            "product_progress",
            PrincipalRef("bot", "worker"),
            PrincipalRef("human", "creator"),
            "advance",
        ),
    ],
)
def test_progress_load_exception_does_not_grant_general_owner_access(
    business, source, actor, owner, action
):
    from agentclaw.community.core.errors import Forbidden

    context = ActorContext(actor, source, accountable_principal_ref=owner)
    with pytest.raises(Forbidden):
        business.repo.authorization.check(action, context, business.owner.actor)


def test_human_feedback_after_failed_event_dispatches_a_successor(ingress):
    from agentclaw.community.adapters.http.auth.dependencies import get_current_user
    from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        ColletRolloutRow,
    )

    h = ingress
    failure = h.client.post(h.path, json=h.body, headers=h.headers())
    assert failure.status_code == 200, failure.text
    assert h.bot.send_message.await_count == 1
    h.bot.send_and_wait_async.assert_not_awaited()
    h.client.app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        "provider-id", "creator", "test"
    )
    response = h.client.post(
        f"/api/v1/collaboration/task/products/rollouts/{h.snapshot.current_rollout_id}/interactive",
        json={
            "interactive_uuid": "human-retry",
            "interactive_context": "Please retry the failed stage",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["type"] == "RE_DO"
    h.bot.send_and_wait_async.assert_awaited_once()
    assert h.bot.send_message.await_count == 2
    with h.business.db.orm_session() as session:
        root = session.get(ColletRow, h.snapshot.collet.id)
        assert root.current_rollout_id != h.snapshot.current_rollout_id
        assert session.query(ColletRolloutRow).count() == 2
        assert root.status == "RUNNING"
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .count()
            == 1
        )


def test_acceptance_cannot_substitute_for_runtime_completion(ingress):
    h = ingress
    h.body["event"].update(
        type="ACCEPTANCE_SUCCEED",
        error_msg="",
        artifacts=[
            {"type": "document", "name": "design", "content": {"text": "design"}}
        ],
        acceptances=[
            {"condition": "design accepted", "passed": True, "reason": "verified"}
        ],
    )
    response = h.client.post(h.path, json=h.body, headers=h.headers())
    assert response.status_code == 409, response.text
    assert h.bot.send_message.await_count == 1
    with h.business.db.orm_session() as session:
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .count()
            == 0
        )
        assert (
            session.get(ColletRow, h.snapshot.collet.id).context_version
            == h.body["expected_revision"]
        )


def test_dispatch_failure_logs_committed_fact_without_provider_payload(ingress, caplog):
    h = ingress
    with actor_context_scope(h.business.owner):
        asyncio.run(h.engine.advance(h.snapshot.collet.id, h.business.owner))
        snapshot = h.engine.repository.get_collet(h.snapshot.collet.id)
    h.body["expected_revision"] = snapshot.revision
    h.body["event"].update(
        type="ACCEPTANCE_SUCCEED",
        error_msg="",
        artifacts=[
            {
                "type": "document",
                "name": "design",
                "content": {"text": "private artifact content"},
            }
        ],
        acceptances=[
            {
                "condition": "design accepted",
                "passed": True,
                "reason": "private evidence reason",
            }
        ],
    )
    h.bot.send_message.side_effect = RuntimeError("private provider credentials")
    caplog.set_level(logging.INFO, logger="start")
    response = h.client.post(h.path, json=h.body, headers=h.headers())
    assert response.status_code == 200, response.text
    assert response.json()["data"]["advanced_after_progress"] is False
    with h.business.db.orm_session() as session:
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .count()
            == 1
        )
        stages = session.query(StageRolloutRow).order_by(StageRolloutRow.id).all()
        assert stages[0].status == "ACCEPTANCE_SUCCEED" and stages[1].session_id == ""
    messages = [entry.getMessage() for entry in caplog.records]
    assert any(
        "rollout.report.advance_failed" in message
        and "progress_committed=true" in message
        for message in messages
    )
    assert any(
        "RolloutEngine.advance state=failed" in message
        and "error_type=RuntimeError" in message
        for message in messages
    )
    assert all("private " not in message for message in messages)
