"""User-authenticated HTTP -> real DI/SQL -> progress -> synchronous DAG advance."""

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.adapters.http.middleware import AvernetTenantMiddleware
from agentclaw.community.adapters.http.task.collaboration_registration import (
    mount_collaboration_routers,
)
from agentclaw.community.api.task.product_profile_service import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.errors import DomainError
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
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
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    parse_rollout_event,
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
from agentclaw.community.plugin_api.auth import AuthPlugin
from agentclaw.community.plugins.local.auth import LocalAuth
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

PATH = "/api/v1/collaboration/task/context_collab/events"


class LiveBots:
    def classify_forum_recipient(self, bot_id):
        assert bot_id in {"worker", "todo-planner"}
        return "live", "planner-owner" if bot_id == "todo-planner" else "creator"


@pytest.fixture
def ingress(business, replanning_configs, request):
    h = business
    fixture_mode = getattr(request, "param", False)
    if fixture_mode is True:
        h.stages = h.stages.replace(
            "depends_on: []", "need_manual_review: true\n    depends_on: []"
        )
    elif fixture_mode == "review_required":
        h.stages = h.stages.replace(
            "depends_on: []", "review_required: true\n    depends_on: []"
        )

    runs = {}
    planning_requests = []

    async def send(**kwargs):
        if kwargs["metadata"].get("product_capability") == "stage-improvement-agent@1":
            planning_requests.append(kwargs)
        elif kwargs.get("message_id") is not None:
            assert kwargs["message_id"].startswith("clarification:evt_")
            assert kwargs["metadata"].get("session_id")
        else:
            assert "message_id" not in kwargs
        run_id = str(uuid4())
        session_id = kwargs["metadata"].get("session_id") or f"session-{run_id}"
        runs[session_id] = run_id
        return BotSendResult(run_id, session_id)

    async def observe(session_id, **kwargs):
        return BotSessionRuntimeStatus(
            session_id=session_id,
            found=True,
            run_id=runs[session_id],
            state="final",
            started_at=1,
            last_event_seq=1,
        )

    bot = SimpleNamespace(
        planning_requests=planning_requests,
        runs=runs,
        send_message=AsyncMock(side_effect=send),
        get_session_runtime_status=AsyncMock(side_effect=observe),
        get_session_messages=AsyncMock(
            return_value=[{"role": "assistant", "content": "actual stage output"}]
        ),
        get_run=AsyncMock(
            return_value={
                "status": "COMPLETED",
                "result": {
                    "content": json.dumps(
                        {
                            "schema_version": "todo-replan@1",
                            "action": "OPTIMIZE",
                            "reason": "retry after feedback",
                            "adjustment": "repair the design before proceeding",
                            "stages": [
                                {
                                    "stage": "z_design",
                                    "action": "OPTIMIZE",
                                    "adjustment": "fix the rejected design and check it against feedback",
                                },
                                {
                                    "stage": "a_build",
                                    "action": "DO_NOTHING",
                                    "adjustment": "",
                                },
                            ],
                        }
                    )
                },
            }
        ),
    )
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=h.db)
    injector.binder.bind(AuthPlugin, to=LocalAuth())
    injector.binder.bind(BotRepository, to=LiveBots())
    injector.binder.bind(TaskConfigRepositoryProtocol, to=replanning_configs)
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
    app.add_middleware(AvernetTenantMiddleware)
    mount_collaboration_routers(app)
    attach_injector(app, injector)

    def headers(user_id="creator"):
        return {"x-user-id": user_id}

    body = {
        "request_id": "event-1",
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
            path=PATH,
            service=service,
            headers=headers,
            body=body,
            snapshot=snapshot,
            engine=engine,
            bot=bot,
        )


def _require_clarification(ingress, *, request_id="clarification-required-1"):
    body = {
        "request_id": request_id,
        "event": {
            "type": "CLARIFICATION_REQUIRED",
            "stage_rollout_id": ingress.body["event"]["stage_rollout_id"],
            "todo_id": "todo-clarification-1",
            "question": "请确认需求范围",
            "context": "实现前需要明确是否包含历史数据。",
        },
    }
    return body, ingress.client.post(ingress.path, json=body, headers=ingress.headers())


@pytest.mark.parametrize(
    "event",
    [
        {
            "type": "RUN_FINISHED",
            "artifacts": [
                {
                    "type": "text",
                    "name": "design",
                    "content": {"text": "finished before clarification completed"},
                }
            ],
            "acceptances": [],
            "error_msg": "",
        },
        {
            "type": "RUN_FAILED",
            "artifacts": [],
            "acceptances": [],
            "error_msg": "worker failed after requesting clarification",
        },
        {
            "type": "ACCEPTANCE_SUCCEED",
            "artifacts": [
                {"type": "text", "name": "design", "content": {"text": "design"}}
            ],
            "acceptances": [
                {
                    "condition": "design accepted",
                    "passed": True,
                    "reason": "verified",
                }
            ],
            "error_msg": "",
        },
        {
            "type": "ACCEPTANCE_FAILED",
            "artifacts": [
                {"type": "text", "name": "design", "content": {"text": "draft"}}
            ],
            "acceptances": [
                {
                    "condition": "design accepted",
                    "passed": False,
                    "reason": "needs clarification",
                }
            ],
            "error_msg": "",
        },
    ],
)
def test_open_clarification_rejects_ordinary_lifecycle_events(ingress, event):
    h = ingress
    required_body, required = _require_clarification(h)
    assert required.status_code == 200, required.text
    stage_id = required_body["event"]["stage_rollout_id"]
    with h.business.db.orm_session() as session:
        root = session.get(ColletRow, h.snapshot.collet.id)
        revision = root.context_version
        progress_count = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .count()
        )

    with pytest.raises(
        Conflict, match="stage is waiting for requirement clarification"
    ):
        asyncio.run(
            h.engine.report_internal(
                parse_rollout_event({**event, "stage_rollout_id": stage_id}),
                f"blocked-{event['type'].lower()}",
            )
        )

    with h.business.db.orm_session() as session:
        stage = session.get(StageRolloutRow, stage_id)
        root = session.get(ColletRow, h.snapshot.collet.id)
        assert stage.status == "REVIEWING"
        assert root.status == "REVIEWING"
        assert root.context_version == revision
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .count()
            == progress_count
        )
    with actor_context_scope(h.business.owner):
        clarification = h.engine.repository.get_open_clarification(stage_id)
    assert clarification is not None
    assert clarification.event_ref == required.json()["data"]["event_ref"]


def test_open_clarification_keeps_interaction_available(ingress):
    h = ingress
    required_body, required = _require_clarification(h)
    assert required.status_code == 200, required.text
    stage_id = required_body["event"]["stage_rollout_id"]
    h.bot.get_run.return_value = {
        "status": "COMPLETED",
        "result": {
            "content": json.dumps(
                {
                    "schema_version": "todo-replan@1",
                    "action": "DO_NOTHING",
                    "reason": "补充说明已记录，不修改当前确认流程。",
                    "adjustment": "",
                    "stages": [
                        {
                            "stage": name,
                            "action": "DO_NOTHING",
                            "adjustment": "",
                        }
                        for name in ("z_design", "a_build")
                    ],
                }
            )
        },
    }

    response = h.client.post(
        f"/api/v1/collaboration/task/context_collab/rollouts/{h.snapshot.current_rollout_id}/interactive",
        json={
            "interactive_uuid": "clarification-comment",
            "interactive_context": "补充说明：需要兼容历史数据。",
        },
        headers=h.headers(),
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["type"] == "DO_NOTHING"
    with h.business.db.orm_session() as session:
        assert session.get(StageRolloutRow, stage_id).status == "REVIEWING"
    with actor_context_scope(h.business.owner):
        clarification = h.engine.repository.get_open_clarification(stage_id)
    assert clarification is not None
    assert clarification.event_ref == required.json()["data"]["event_ref"]


def test_clarification_required_is_atomic_replayable_and_skips_progress(ingress):
    h = ingress
    send_count = h.bot.send_message.await_count
    body, response = _require_clarification(h)
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["type"] == "CLARIFICATION_REQUIRED"
    assert result["event_ref"].startswith("evt_")
    h.bot.get_session_runtime_status.assert_not_awaited()
    assert h.bot.send_message.await_count == send_count
    with h.business.db.orm_session() as session:
        stage = session.get(StageRolloutRow, body["event"]["stage_rollout_id"])
        root = session.get(ColletRow, h.snapshot.collet.id)
        assert stage.status == "REVIEWING"
        assert root.status == "REVIEWING"
        fact = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.clarification.required")
            .one()
        )
        payload = json.loads(fact.payload)
        assert payload["event_ref"] == result["event_ref"]
        assert payload["todo_id"] == "todo-clarification-1"
        assert payload["route"]["session_id"] == stage.session_id
        count = session.query(EventRow).count()
    replay = h.client.post(h.path, json=body, headers=h.headers())
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"] == result
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count
    second, rejected = _require_clarification(h, request_id="clarification-required-2")
    assert second["event"] == body["event"]
    assert rejected.status_code == 409, rejected.text


@pytest.mark.parametrize("ingress", ["review_required"], indirect=True)
def test_clarification_reviewing_stage_rejects_product_review_approval(ingress):
    h = ingress
    body, response = _require_clarification(h)
    assert response.status_code == 200, response.text
    with actor_context_scope(h.business.owner):
        with pytest.raises(
            Conflict, match="stage is waiting for requirement clarification"
        ):
            asyncio.run(
                h.service.approve_stage_review(
                    body["event"]["stage_rollout_id"],
                    "clarification-is-not-product-review",
                )
            )


def test_clarification_result_persists_then_returns_to_original_session(ingress):
    h = ingress
    send_count = h.bot.send_message.await_count
    required_body, required = _require_clarification(h)
    assert required.status_code == 200, required.text
    clarification_ref = required.json()["data"]["event_ref"]
    blocked_finish = h.client.post(
        h.path,
        json={
            "request_id": "clarification-finish-must-wait",
            "event": {
                "type": "RUN_FINISHED",
                "stage_rollout_id": required_body["event"]["stage_rollout_id"],
                "artifacts": [],
                "acceptances": [],
                "error_msg": "",
            },
        },
        headers=h.headers(),
    )
    assert blocked_finish.status_code == 409, blocked_finish.text
    with h.business.db.orm_session() as session:
        original_session = session.get(
            StageRolloutRow, required_body["event"]["stage_rollout_id"]
        ).session_id
        original_run = h.bot.runs[original_session]
    body = {
        "request_id": "clarification-result-1",
        "event": {
            "type": "CLARIFICATION_RESULT",
            "stage_rollout_id": required_body["event"]["stage_rollout_id"],
            "clarification_ref": clarification_ref,
            "result": "confirmed",
            "conclusion": "需要包含最近三个月历史数据。",
            "participants": ["creator", "reviewer"],
            "confirmed_at": "2026-12-09T10:00:00+08:00",
        },
    }
    response = h.client.post(h.path, json=body, headers=h.headers("callback-user"))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["type"] == "CLARIFICATION_RESULT"
    sent = h.bot.send_message.await_args.kwargs
    assert sent["message_id"] == f"clarification:{clarification_ref}:result"
    assert sent["metadata"]["session_id"] == original_session
    assert sent["metadata"]["sender_options"] == {"from": "creator"}
    assert "最近三个月历史数据" in sent["message"]
    with h.business.db.orm_session() as session:
        stage = session.get(StageRolloutRow, body["event"]["stage_rollout_id"])
        root = session.get(ColletRow, h.snapshot.collet.id)
        assert stage.status == "RUNNING"
        assert root.status == "RUNNING"
        resumed = (
            session.query(EventRow)
            .filter_by(
                event_kind="product_runtime.stage.resumed",
                collet_stage_rollout_id=stage.id,
            )
            .one()
        )
        resumed_payload = json.loads(resumed.payload)
        assert resumed_payload["session_id"] == original_session
        assert resumed_payload["run_id"] == h.bot.runs[original_session]
        assert resumed_payload["run_id"] != original_run
        kinds = [
            kind
            for (kind,) in session.query(EventRow.event_kind)
            .filter(EventRow.event_kind.like("product_runtime.clarification.%"))
            .order_by(EventRow.id)
        ]
        assert kinds == [
            "product_runtime.clarification.required",
            "product_runtime.clarification.result",
            "product_runtime.clarification.closed",
        ]
        count = session.query(EventRow).count()
    with actor_context_scope(h.business.owner):
        snapshot = h.engine.repository.locate(
            body["event"]["stage_rollout_id"], "stage"
        )
    record = next(
        item
        for item in snapshot.records
        if item.stage_id == body["event"]["stage_rollout_id"]
    )
    assert record.route is not None
    assert record.route.session_id == original_session
    assert record.route.run_id == h.bot.runs[original_session]
    replay = h.client.post(h.path, json=body, headers=h.headers())
    assert replay.status_code == 200, replay.text
    assert h.bot.send_message.await_count == send_count + 1
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count

    closed_retry = {**body, "request_id": "clarification-result-after-close"}
    rejected = h.client.post(h.path, json=closed_retry, headers=h.headers())
    assert rejected.status_code == 409, rejected.text


def test_clarification_result_rejects_a_ref_from_another_stage(ingress):
    h = ingress
    required_body, required = _require_clarification(h)
    clarification_ref = required.json()["data"]["event_ref"]
    with actor_context_scope(h.business.owner):
        snapshot = h.engine.repository.get_collet(h.snapshot.collet.id)
    other_stage = next(
        stage
        for stage in snapshot.current().stages
        if stage.stage_rollout_id != required_body["event"]["stage_rollout_id"]
    )
    response = h.client.post(
        h.path,
        json={
            "request_id": "clarification-result-wrong-stage",
            "event": {
                "type": "CLARIFICATION_RESULT",
                "stage_rollout_id": other_stage.stage_rollout_id,
                "clarification_ref": clarification_ref,
                "result": "confirmed",
                "conclusion": "不应写入另一个阶段。",
                "participants": ["creator"],
                "confirmed_at": "2026-12-09T10:30:00+08:00",
            },
        },
        headers=h.headers(),
    )
    assert response.status_code == 409, response.text
    with h.business.db.orm_session() as session:
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.clarification.result")
            .count()
            == 0
        )


def test_clarification_delivery_failure_keeps_reviewing_and_retry_closes(ingress):
    h = ingress
    required_body, required = _require_clarification(h)
    clarification_ref = required.json()["data"]["event_ref"]
    event = parse_rollout_event(
        {
            "type": "CLARIFICATION_RESULT",
            "stage_rollout_id": required_body["event"]["stage_rollout_id"],
            "clarification_ref": clarification_ref,
            "result": "unclear",
            "conclusion": "需要继续线下确认。",
            "participants": ["creator"],
            "confirmed_at": "2026-12-09T11:00:00+08:00",
        }
    )
    h.bot.send_message.side_effect = RuntimeError("delivery unavailable")
    with pytest.raises(RuntimeError, match="delivery unavailable"):
        asyncio.run(h.engine.report_internal(event, "clarification-result-failed"))
    with h.business.db.orm_session() as session:
        stage = session.get(StageRolloutRow, event.stage_rollout_id)
        assert stage.status == "REVIEWING"
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.clarification.result")
            .count()
            == 1
        )
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.clarification.closed")
            .count()
            == 0
        )

    conflicting = parse_rollout_event(
        {
            **event.to_dict(),
            "result": "rejected",
            "conclusion": "与已持久化结果冲突。",
        }
    )
    with pytest.raises(Conflict, match="already has a different result"):
        asyncio.run(
            h.engine.report_internal(
                conflicting, "clarification-result-conflicting-payload"
            )
        )

    async def delivered(**kwargs):
        return BotSendResult("result-run", kwargs["metadata"]["session_id"])

    h.bot.send_message.side_effect = delivered
    result = asyncio.run(h.engine.report_internal(event, "clarification-result-failed"))
    assert result["accepted"] is True
    with h.business.db.orm_session() as session:
        assert session.get(StageRolloutRow, event.stage_rollout_id).status == "RUNNING"
        resumed = (
            session.query(EventRow)
            .filter_by(
                event_kind="product_runtime.stage.resumed",
                collet_stage_rollout_id=event.stage_rollout_id,
            )
            .one()
        )
        assert json.loads(resumed.payload)["run_id"] == "result-run"
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.clarification.result")
            .count()
            == 1
        )


def test_owner_failure_without_bot_signature_persists_full_event_once(ingress, caplog):
    caplog.set_level(logging.INFO, logger="start")
    h = ingress
    response = h.client.post(
        h.path,
        json=h.body,
        headers={**h.headers(), "X-Avernet-Principal": "not-a-jwt"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["accepted"] is True
    with h.business.db.orm_session() as session:
        fact = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .one()
        )
        assert json.loads(fact.payload)["event"] == h.body["event"]
        assert json.loads(fact.payload)["attempt"] == (
            f"stage-execution:{h.body['event']['stage_rollout_id']}"
        )
        assert json.loads(fact.payload)["revision"] == h.snapshot.revision
        assert json.loads(fact.actor_ref) == PrincipalRef("human", "creator").to_dict()
        assert fact.collet_stage_rollout_id == h.body["event"]["stage_rollout_id"]
        assert fact.collet_rollout_id == h.snapshot.current_rollout_id
        assert fact.context_version_after == h.snapshot.revision + 1
        assert session.get(ColletRow, h.snapshot.collet.id).status == "RUN_FAILED"
        count = session.query(EventRow).count()
    replay = h.client.post(h.path, json=h.body, headers=h.headers())
    assert replay.status_code == 200, replay.text
    identity_changed_replay = h.client.post(
        h.path, json=h.body, headers=h.headers("another-owner")
    )
    # The trusted ingress derives the persisted owner; caller headers do not
    # create a new actor-scoped receipt.
    assert identity_changed_replay.status_code == 200
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count
    # Interactive MultiRollout cannot silently rerun after a runtime failure.
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 1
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
    h.body["event"].update(
        type="ACCEPTANCE_SUCCEED",
        error_msg="",
        artifacts=[{"type": "text", "name": "design", "content": {"text": "design"}}],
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
    assert "expected_revision" not in h.body
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 2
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
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 2


@pytest.mark.parametrize(
    "kind", ["ACCEPTANCE_SUCCEED", "ACCEPTANCE_FAILED", "RUN_FAILED"]
)
def test_internal_report_uses_server_derived_actor_audit_and_replay(ingress, kind):
    h = ingress
    headers = h.headers("collaborator")
    if kind != "RUN_FAILED":
        h.body["event"].update(
            type=kind,
            artifacts=[
                {"type": "text", "name": "design", "content": {"text": "design"}}
            ],
            acceptances=[
                {
                    "condition": "design accepted",
                    "passed": kind == "ACCEPTANCE_SUCCEED",
                    "reason": "reviewed",
                }
            ],
            error_msg="",
        )
    response = h.client.post(h.path, json=h.body, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["accepted"] is True
    h.bot.get_session_runtime_status.assert_not_awaited()
    with h.business.db.orm_session() as session:
        fact = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .one()
        )
        assert json.loads(fact.actor_ref) == PrincipalRef("human", "creator").to_dict()
        assert json.loads(fact.payload)["event"] == h.body["event"]
        stage = session.get(StageRolloutRow, h.body["event"]["stage_rollout_id"])
        assert stage.status == kind
        root = session.get(ColletRow, h.snapshot.collet.id)
        assert json.loads(root.actor_ref) == h.business.owner.actor.to_dict()
        revision, count = root.context_version, session.query(EventRow).count()
    replay = h.client.post(h.path, json=h.body, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["revision"] == result["revision"]
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == (
        2 if kind == "ACCEPTANCE_SUCCEED" else 1
    )
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count
        assert session.get(ColletRow, h.snapshot.collet.id).context_version == revision


def test_nonowner_queries_messages_and_retries_failure_with_real_dispatch(ingress):
    h = ingress
    base = "/api/v1/collaboration/task/context_collab"
    headers = h.headers("collaborator")
    response = h.client.get(
        f"{base}/collets/{h.snapshot.collet.id}/rollouts", headers=headers
    )
    assert response.status_code == 200, response.text
    stage_id = h.body["event"]["stage_rollout_id"]
    response = h.client.get(f"{base}/stages/{stage_id}/messages", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["messages"][0]["content"] == "actual stage output"
    h.body["event"].update(
        type="ACCEPTANCE_FAILED",
        artifacts=[{"type": "text", "name": "design", "content": {"text": "draft"}}],
        acceptances=[
            {
                "condition": "design accepted",
                "passed": False,
                "reason": "needs revision",
            }
        ],
        error_msg="",
    )
    failure = h.client.post(h.path, json=h.body, headers=headers)
    assert failure.status_code == 200, failure.text
    response = h.client.post(
        f"{base}/rollouts/{h.snapshot.current_rollout_id}/interactive",
        json={
            "interactive_uuid": "collaborator-retry",
            "interactive_context": "fix the design",
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["type"] == "OPTIMIZE"
    h.bot.get_run.assert_awaited_once()
    assert h.bot.planning_requests[-1]["bot_id"] == "todo-planner:planner-owner"
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 2
    assert h.bot.send_message.await_args.kwargs["bot_id"] == "worker:creator"
    with h.business.db.orm_session() as session:
        root = session.get(ColletRow, h.snapshot.collet.id)
        assert root.current_rollout_id != h.snapshot.current_rollout_id
        assert json.loads(root.actor_ref) == h.business.owner.actor.to_dict()


@pytest.mark.parametrize(
    "who",
    [
        "unauthenticated",
        "bot-only",
    ],
)
def test_identity_free_status_is_ignored_and_writes_an_event_once(ingress, who):
    h = ingress
    headers = {
        "unauthenticated": {},
        "bot-only": {"X-Avernet-Principal": "not-a-user-login"},
    }[who]
    with h.business.db.orm_session() as session:
        progress_count = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .count()
        )
    response = h.client.post(h.path, json=h.body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["accepted"] is True
    with h.business.db.orm_session() as session:
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .count()
            == progress_count + 1
        )
        assert session.get(ColletRow, h.snapshot.collet.id).status == "RUN_FAILED"


def test_user_report_cannot_select_a_foreign_tenant(ingress):
    h = ingress

    async def create_foreign():
        with (
            avernet_tenant_scope("foreign-tenant"),
            actor_context_scope(h.business.owner),
        ):
            profile = await h.service.create_product_profile(
                "foreign", h.business.stages
            )
            collet = await h.service.create_product_collet(profile.id, "foreign work")
            return h.engine.repository.get_collet(collet.id)

    foreign = asyncio.run(create_foreign())
    stage_id = foreign.current().stages[0].stage_rollout_id
    body = {
        **h.body,
        "event": {**h.body["event"], "stage_rollout_id": stage_id},
    }
    response = h.client.post(
        h.path + "?tenant=foreign-tenant",
        json=body,
        headers={**h.headers(), "X-Avernet-Tenant": "foreign-tenant"},
    )
    assert response.status_code == 404, response.text
    with avernet_tenant_scope("foreign-tenant"), actor_context_scope(h.business.owner):
        assert (
            h.engine.repository.get_collet(foreign.collet.id).revision
            == foreign.revision
        )


def test_removed_product_progress_route_is_not_mounted(ingress):
    h = ingress
    response = h.client.post(
        "/api/v1/collaboration/task/product-progress", json=h.body, headers=h.headers()
    )
    assert response.status_code == 404
    paths = h.client.app.openapi()["paths"]
    assert "/api/v1/collaboration/task/product-progress" not in paths
    assert "x-avernet-security" not in paths[h.path]["post"]
    schema = h.client.app.openapi()["components"]["schemas"]["ProgressReport"]
    assert set(schema["properties"]) == {"event", "request_id"}
    assert set(schema["required"]) == {"event", "request_id"}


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
            == h.snapshot.revision
        )
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 1


@pytest.mark.parametrize(
    "change,status",
    [
        ({"attempt": "forged"}, 422),
        ({"expected_revision": 1}, 422),
        ({"expected_revision": True}, 422),
        ({"actor": "creator"}, 422),
        ({"tenant": "another-tenant"}, 422),
    ],
)
def test_invalid_report_and_server_owned_fields_leave_database_unchanged(
    ingress, change, status
):
    h = ingress
    with h.business.db.orm_session() as session:
        count = session.query(EventRow).count()
    response = h.client.post(h.path, json={**h.body, **change}, headers=h.headers())
    assert response.status_code == status, response.text
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count
        assert (
            session.get(ColletRow, h.snapshot.collet.id).context_version
            == h.snapshot.revision
        )


def test_acceptance_failure_does_not_start_an_automatic_successor(ingress):
    h = ingress
    with actor_context_scope(h.business.owner):
        asyncio.run(h.engine.advance(h.snapshot.collet.id, h.business.owner))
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
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 1


def test_owner_report_has_body_limit_and_rejects_unknown_event_type(ingress):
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
    # Even completion reporting uses the closed event vocabulary.
    response = h.client.post(
        h.path,
        json={**h.body, "event": {**h.body["event"], "type": "RUN_COMPLETED"}},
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
    "action",
    ["read", "read_session", "interactive", "advance", "report", "create", "update"],
)
def test_runtime_operations_do_not_require_recorded_owner(business, action):
    context = ActorContext(PrincipalRef("human", "collaborator"), "api")
    business.repo.authorization.check(action, context, business.owner.actor)


def test_product_interactive_without_login_after_failed_event_dispatches_successor(
    ingress,
):
    from fastapi import HTTPException
    from agentclaw.community.adapters.http.auth.dependencies import get_current_user
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        ColletRolloutRow,
    )

    h = ingress
    failure = h.client.post(h.path, json=h.body, headers=h.headers())
    assert failure.status_code == 200, failure.text
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 1
    h.bot.get_run.assert_not_awaited()
    def unauthenticated():
        raise HTTPException(status_code=401, detail="not authenticated")

    h.client.app.dependency_overrides[get_current_user] = unauthenticated
    response = h.client.post(
        f"/api/v1/collaboration/task/products/rollouts/{h.snapshot.current_rollout_id}/interactive",
        json={
            "interactive_uuid": "trusted-ingress-retry",
            "interactive_context": "Please retry the failed stage",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["type"] == "OPTIMIZE"
    h.bot.get_run.assert_awaited_once()
    assert h.bot.planning_requests[-1]["bot_id"] == "todo-planner:planner-owner"
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 2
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


def test_direct_success_persists_and_dispatches_without_observed_completion(ingress):
    h = ingress
    assert h.snapshot.current().stages[0].status.value == "RUNNING"
    h.bot.get_session_runtime_status.assert_not_awaited()
    h.body["event"].update(
        type="ACCEPTANCE_SUCCEED",
        error_msg="",
        artifacts=[{"type": "text", "name": "design", "content": {"text": "design"}}],
        acceptances=[
            {"condition": "design accepted", "passed": True, "reason": "verified"}
        ],
    )
    response = h.client.post(h.path, json=h.body, headers=h.headers())
    assert response.status_code == 200, response.text
    assert response.json()["data"]["accepted"] is True
    assert response.json()["data"]["advanced_after_progress"] is True
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 2
    h.bot.get_session_runtime_status.assert_not_awaited()
    with h.business.db.orm_session() as session:
        fact = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .one()
        )
        assert json.loads(fact.payload)["event"] == h.body["event"]
        assert fact.context_version_after == h.snapshot.revision + 1
        stages = session.query(StageRolloutRow).order_by(StageRolloutRow.id).all()
        assert [stage.status for stage in stages] == ["ACCEPTANCE_SUCCEED", "RUNNING"]
        assert json.loads(stages[0].artifacts) == h.body["event"]["artifacts"]
        assert json.loads(stages[0].acceptances) == h.body["event"]["acceptances"]
        revision = session.get(ColletRow, h.snapshot.collet.id).context_version
        count = session.query(EventRow).count()

    replay = h.client.post(h.path, json=h.body, headers=h.headers())
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["revision"] == response.json()["data"]["revision"]
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 2
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count
        assert session.get(ColletRow, h.snapshot.collet.id).context_version == revision


def test_dispatch_failure_logs_committed_fact_without_provider_payload(ingress, caplog):
    h = ingress
    with actor_context_scope(h.business.owner):
        asyncio.run(h.engine.advance(h.snapshot.collet.id, h.business.owner))
    h.body["event"].update(
        type="ACCEPTANCE_SUCCEED",
        error_msg="",
        artifacts=[
            {
                "type": "text",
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


def test_concurrent_identical_reports_replay_without_duplicate_dispatch(ingress):
    from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
        ProgressEvent,
    )
    from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
        ReportContext,
    )

    h = ingress
    actor = ActorContext(h.business.owner.actor, "product_progress")
    event = ProgressEvent.from_dict(
        {
            **h.body["event"],
            "type": "ACCEPTANCE_SUCCEED",
            "error_msg": "",
            "artifacts": [
                {"type": "text", "name": "design", "content": {"text": "design"}}
            ],
            "acceptances": [
                {"condition": "design accepted", "passed": True, "reason": "verified"}
            ],
        }
    )
    context = ReportContext(actor, h.body["request_id"])
    original_verify = h.engine.execution.evidence.verify

    async def race():
        with actor_context_scope(actor):
            await h.engine.advance(h.snapshot.collet.id, actor)
            revision = h.engine.repository.get_collet(h.snapshot.collet.id).revision
            entered = [asyncio.Event(), asyncio.Event()]
            release = [asyncio.Event(), asyncio.Event()]
            calls = 0

            async def verify(*args):
                nonlocal calls
                index = calls
                calls += 1
                await original_verify(*args)
                entered[index].set()
                await release[index].wait()

            h.engine.execution.evidence.verify = AsyncMock(side_effect=verify)
            tasks = [asyncio.create_task(h.engine.report(event, context))]
            try:
                await asyncio.wait_for(entered[0].wait(), 10)
                tasks.append(asyncio.create_task(h.engine.report(event, context)))
                await asyncio.wait_for(entered[1].wait(), 10)
                release[0].set()
                committed = await asyncio.wait_for(tasks[0], 10)
                # The winner has also dispatched the next stage, advancing the
                # aggregate again. The loser must replay, not use its old CAS.
                release[1].set()
                replay = await asyncio.wait_for(tasks[1], 10)
                for key in ("accepted", "stage_rollout_id", "type", "revision"):
                    assert replay[key] == committed[key]
                assert committed["revision"] == revision + 1
                assert committed["advanced_after_progress"] is True
                assert calls == 2
            finally:
                for gate in release:
                    gate.set()
                await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(race())
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 2
    with h.business.db.orm_session() as session:
        facts = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .all()
        )
        assert len(facts) == 1
        payload = json.loads(facts[0].payload)
        assert payload["request_id"] == context.request_id
        assert payload["revision"] == facts[0].context_version_after - 1


def test_attempt_free_report_cannot_invent_a_session_binding(ingress):
    h = ingress
    stage_id = h.body["event"]["stage_rollout_id"]
    with h.business.db.transactional_orm_session() as session:
        session.get(StageRolloutRow, stage_id).session_id = ""
    with h.business.db.orm_session() as session:
        count = session.query(EventRow).count()

    response = h.client.post(h.path, json=h.body, headers=h.headers())

    assert response.status_code == 409, response.text
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == count
        assert session.get(StageRolloutRow, stage_id).session_id == ""
        assert (
            session.get(ColletRow, h.snapshot.collet.id).context_version
            == h.snapshot.revision
        )
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 1


@pytest.mark.parametrize("ingress", [True], indirect=True)
@pytest.mark.parametrize("passed", [True, False])
@pytest.mark.parametrize("replace_artifacts", [False, True])
def test_manual_review_reports_completion_without_automatic_dispatch(
    ingress, passed, replace_artifacts
):
    h = ingress
    first_id = h.body["event"]["stage_rollout_id"]
    task_message = h.bot.send_message.await_args.kwargs["message"]
    assert "need_manual_review=true" in task_message
    assert "--need-manual-review true" in task_message
    h.body["event"].update(
        type="RUN_FINISHED",
        error_msg="",
        artifacts=[
            {
                "type": "text",
                "name": "design",
                "content": {"text": "ready for human review"},
            }
        ],
        acceptances=[],
    )
    finished = h.client.post(h.path, json=h.body)
    assert finished.status_code == 200, finished.text
    assert finished.json()["data"]["type"] == "RUN_FINISHED"
    assert "advanced_after_progress" not in finished.json()["data"]
    h.bot.get_session_runtime_status.assert_not_awaited()
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 1
    with h.business.db.orm_session() as session:
        first = session.get(StageRolloutRow, first_id)
        assert first.status == "RUN_FINISHED"
        assert json.loads(first.artifacts) == h.body["event"]["artifacts"]
        assert json.loads(first.acceptances) == []
        assert session.query(StageRolloutRow).filter_by(status="CREATE").count() == 1
        event_count = session.query(EventRow).count()
    replay = h.client.post(h.path, json=h.body)
    assert replay.json() == finished.json()
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 1
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == event_count

    # A queued worker tick cannot re-observe the finished run or bypass review.
    with actor_context_scope(h.business.owner):
        asyncio.run(h.engine.advance(h.snapshot.collet.id, h.business.owner))
    h.bot.get_session_runtime_status.assert_not_awaited()
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == 1

    replacement = {
        "type": "text",
        "name": "reviewed-design",
        "content": {"text": "human amended the output"},
    }
    expected_artifacts = (
        [replacement] if replace_artifacts else h.body["event"]["artifacts"]
    )
    review = {
        "request_id": "human-review",
        "event": {
            **h.body["event"],
            "type": "ACCEPTANCE_SUCCEED" if passed else "ACCEPTANCE_FAILED",
            "artifacts": [replacement] if replace_artifacts else [],
            "acceptances": [
                {
                    "condition": "design accepted",
                    "passed": passed,
                    "reason": "human reviewed",
                }
            ],
        },
    }
    accepted = h.client.post(h.path, json=review)
    assert accepted.status_code == 200, accepted.text
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == (
        2 if passed else 1
    )
    if passed:
        assert accepted.json()["data"]["advanced_after_progress"] is True
        assert (
            "need_manual_review=false"
            in h.bot.send_message.await_args.kwargs["message"]
        )
    with h.business.db.orm_session() as session:
        assert session.get(StageRolloutRow, first_id).status == review["event"]["type"]
        states = [
            s.status
            for s in session.query(StageRolloutRow).order_by(StageRolloutRow.id)
        ]
        assert states == [review["event"]["type"], "RUNNING" if passed else "CREATE"]
        assert (
            json.loads(session.get(StageRolloutRow, first_id).artifacts)
            == expected_artifacts
        )
        progress = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.progress")
            .all()
        )
        assert len(progress) == 2
        assert any(
            json.loads(fact.payload)["event"] == review["event"] for fact in progress
        )
        event_count = session.query(EventRow).count()
        revision = session.get(ColletRow, h.snapshot.collet.id).context_version
    if passed:
        handoff = h.bot.send_message.await_args.kwargs["message"]
        assert f"产物名称：{expected_artifacts[0]['name']}" in handoff
        assert expected_artifacts[0]["content"]["text"] in handoff
    query = h.client.get(
        f"/api/v1/collaboration/task/context_collab/collets/{h.snapshot.collet.id}/rollouts",
        params={"all_rollout": "false"},
    )
    assert query.status_code == 200, query.text
    assert (
        query.json()["data"]["rollouts"][0]["stages"][0]["artifacts"]
        == expected_artifacts
    )
    replay = h.client.post(h.path, json=review)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["revision"] == accepted.json()["data"]["revision"]
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == event_count
        assert session.get(ColletRow, h.snapshot.collet.id).context_version == revision
        assert (
            json.loads(session.get(StageRolloutRow, first_id).artifacts)
            == expected_artifacts
        )
    assert h.bot.send_message.await_count - len(h.bot.planning_requests) == (
        2 if passed else 1
    )
