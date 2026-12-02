"""The public six-method service must write the official five-table schema."""

import json
import logging
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from injector import Injector
from sqlalchemy import MetaData, inspect

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.product_runtime import (
    OwnerProductRuntimeAuthorization,
)
from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    BotSendResult,
    BotSessionRuntimeStatus,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    EventTypeEnum,
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.openapi_rollout_execution import (
    OpenApiRolloutExecution,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_controller import (
    MultiRolloutController,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_worker import (
    RolloutIntentWorker,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_contracts import (
    StrategyDescriptor,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    Adjustment,
    ExecutionIdentity,
    ReportContext,
    RolloutRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_business_repository_adapter import (
    ProductBusinessRepositoryAdapter,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
    ColletRolloutRow,
    EventRow,
    ProductProfileRow,
    StageRolloutRow,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile import (
    ProductProfileStatus,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
    default_composition,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.capabilities import (
    UnavailableRolloutExecution,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.service import (
    ProductProfileService,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
    ContextCollabVersionConflict,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)
from agentclaw.community.plugin_api.database import DatabasePlugin

from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_skills import (
    ProductProfileCandidateSkills,
)
from agentclaw.community.core.task.task_config.repository import TaskConfigRepository
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def candidate_skills(business):
    from agentclaw.community.core.task.task_config.orm import TaskConfigModel

    TaskConfigModel.__table__.create(business.engine, checkfirst=True)
    configs = TaskConfigRepository(business.db)
    business.configs = configs
    business.candidate_skills = ProductProfileCandidateSkills(
        configs, "pre", None, None
    )


class CandidateAuthorization(OwnerProductRuntimeAuthorization):
    def check_candidate(self, candidate, context, snapshot):
        if candidate.agent_type != "bot" or candidate.agent_id != "worker":
            raise Forbidden("candidate lacks actual participation grant")


class Identities:
    def resolve(self, candidate, context):
        return ExecutionIdentity(
            candidate.agent_id, context.actor.principal_id, "online"
        )


class Evidence:
    async def verify(self, *args, **kwargs):
        self.require(args[0])

    def require(self, ref):
        if ref != "trusted-evidence/v1":
            raise ContextCollabValidationError("unsupported evidence capability")


def openapi_execution():
    async def send(**kwargs):
        assert "message_id" not in kwargs
        run_id = str(uuid4())
        return BotSendResult(run_id, f"session-{run_id}")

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
        cancel_run=AsyncMock(return_value=None),
    )
    return OpenApiRolloutExecution(bot, Identities(), Evidence()), bot


def capabilities():
    strategy = SimpleNamespace(
        require=lambda policy, stages, context: StrategyDescriptor(
            policy.strategy.adaptation_ref,
            "frozen acceptance",
            "trusted-evaluator@1",
            0,
            100,
        )
    )
    isolation = SimpleNamespace(require=lambda *args: 1)
    notifications = SimpleNamespace(require=lambda: None)
    return strategy, isolation, notifications


def install(adapter, service):
    strategy, isolation, notifications = capabilities()
    controller = MultiRolloutController(
        adapter,
        strategy,
        isolation,
        notifications,
        OwnerProductRuntimeAuthorization(),
        SimpleNamespace(propose=None),
    )
    service._multi_rollout = controller


async def test_di_create_profile_and_read_use_business_tables_and_task_config(business):
    h = business
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=h.db)
    injector.binder.bind(TaskConfigRepositoryProtocol, to=h.configs)
    repository = injector.get(RolloutRepository)
    assert isinstance(repository, ProductBusinessRepositoryAdapter)
    service = injector.get(ProductProfileServiceProtocol)

    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        stored, owner = repository.get_profile(profile.id)
    outsider = ActorContext(PrincipalRef("human", "outsider"), "api")
    with actor_context_scope(outsider):
        second_profile = await service.create_product_profile("coding", h.stages)
    assert second_profile == profile
    assert stored == profile
    assert stored.composition == default_composition()
    assert owner == h.owner.actor
    with h.db.orm_session() as session:
        assert session.query(ProductProfileRow).count() == 1
        assert session.get(ProductProfileRow, profile.id).status == "ONLINE"
    with pytest.raises(ContextCollabValidationError), actor_context_scope(h.owner):
        await service.create_product_collet(profile.id, "build a feature")
    assert set(inspect(h.engine).get_table_names()) == {"task_config"} | {
        table.name
        for table in (
            ProductProfileRow.__table__,
            ColletRow.__table__,
            ColletRolloutRow.__table__,
            StageRolloutRow.__table__,
            EventRow.__table__,
        )
    }
    with h.db.orm_session() as session:
        assert session.query(ColletRow).count() == 0
    assert MetaData().tables == {}


async def test_online_profile_create_dispatches_the_first_single_bot(business):
    h = business
    execution, bot = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        rollouts = await service.query_collet_rollout(collet.id)

    assert collet.status is StatusEnum.RUNNING
    assert rollouts.revision == 3
    assert rollouts.current_rollout_id == rollouts[0].rollout_id
    assert rollouts[0].stages[0].status is StatusEnum.RUNNING
    assert rollouts[0].stages[0].assignee_type == "bot"
    assert rollouts[0].stages[0].assignee_uuid == "worker"
    assert rollouts[0].stages[0].session_id
    assert rollouts[0].stages[1].status is StatusEnum.CREATE
    bot.send_message.assert_awaited_once_with(
        bot_id="worker:creator",
        message=bot.send_message.await_args.kwargs["message"],
        metadata={
            "sender_options": {"from": "creator"},
            "lifecycle_stage": "online",
            "product_stage_attempt": "stage-execution:1",
        },
    )
    message = bot.send_message.await_args.kwargs["message"]
    assert message.startswith("你的任务描述：\nbuild a feature\n当前节点：z_design\n")
    assert "stage_rollout_id：1\n" in message
    assert "前序节点产物信息：\n无。" in message
    assert "你的产物验收标准：\n1、design accepted" in message
    assert (
        "注意：如果前序节点有文件产物，可以使用 context-collab-report skill 下载文件产物。"
        in message
    )
    assert message.endswith(
        "注意：任务完成之后一定要使用 context-collab-report skill 上报产物信息（包含上传文件产物）。"
    )

    with h.db.orm_session() as session:
        row = session.get(StageRolloutRow, rollouts[0].stages[0].stage_rollout_id)
        assert row.status == "RUNNING"
        assert row.session_id == rollouts[0].stages[0].session_id
        assert row.input == message
        assert session.get(ColletRow, collet.id).status == "RUNNING"
        kinds = {kind for (kind,) in session.query(EventRow.event_kind).distinct()}
        assert {
            "product_runtime.collet.created",
            "product_runtime.stage.dispatched",
            "product_runtime.intent",
        } <= kinds
        event = (
            session.query(EventRow)
            .filter(EventRow.event_kind == "product_runtime.stage.dispatched")
            .one()
        )
        assert event.collet_stage_rollout_id == row.id


async def test_intent_ledger_claims_and_finishes_only_once(business):
    h = business
    execution, _ = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        snapshot = adapter.get_collet(collet.id)
        adapter.save(snapshot, snapshot.revision, intents=({"kind": "advance"},))
        item = max(
            (i for i in adapter.pending_intents() if i["kind"] == "advance"),
            key=lambda i: i["revision"],
        )
        assert item["kind"] == "advance"
        fence = adapter.claim_intent(item["id"])
        assert fence and not adapter.claim_intent(item["id"])
        adapter.finish_intent(item["id"], "done", fence)
    remaining = adapter.pending_intents()
    assert all(item_id["id"] != item["id"] for item_id in remaining)


async def test_worker_does_not_resend_unknown_delivery_with_random_message_ids(
    business,
):
    h = business
    execution, bot = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        stage_id = adapter.get_collet(collet.id).current().stages[0].stage_rollout_id

    with h.db.orm_session() as session:
        stage = session.get(StageRolloutRow, stage_id)
        stage.session_id = ""
        stage.status = StatusEnum.CREATE.value
        reconcile = (
            session.query(EventRow)
            .filter(
                EventRow.event_kind == "product_runtime.intent",
                EventRow.collet_stage_rollout_id == stage_id,
            )
            .order_by(EventRow.id)
            .one()
        )
        payload = json.loads(reconcile.payload)
        payload["eligible_at"] = 0
        reconcile.payload = json.dumps(payload, ensure_ascii=False)

    worker = RolloutIntentWorker(adapter, service._engine, execution)
    pending = adapter.pending_intents()
    assert {item["kind"] for item in pending} == {"reconcile", "advance"}
    with actor_context_scope(h.owner):
        processed = await worker.run_once()

    assert processed == 1  # stale reconcile is retired; advance stays unresolved
    assert bot.send_message.await_count == 1
    assert "message_id" not in bot.send_message.await_args.kwargs
    with h.db.orm_session() as session:
        unresolved = session.get(StageRolloutRow, stage_id)
        assert unresolved.session_id == ""
        assert unresolved.status == StatusEnum.CREATE.value
    with actor_context_scope(h.owner):
        await worker.run_once()
    assert bot.send_message.await_count == 1


class RetryInteraction:
    async def propose(self, snapshot, content, context):
        return Adjustment(AdjustTypeEnum.RE_DO, "retry after feedback", ("z_design",))


async def test_human_redo_creates_and_dispatches_a_bounded_successor(business):
    h = business
    execution, bot = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        RetryInteraction(),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        old_rollout = adapter.get_collet(collet.id).current()
        old_stage_id = old_rollout.stages[0].stage_rollout_id

    with h.db.orm_session() as session:
        stage = session.get(StageRolloutRow, old_stage_id)
        stage.status = StatusEnum.RUN_FAILED.value
        stage.error_msg = "runtime failure"
        old_row = session.get(ColletRolloutRow, old_rollout.rollout_id)
        old_row.status = StatusEnum.RUN_FAILED.value
        root = session.get(ColletRow, collet.id)
        root.status = StatusEnum.RUN_FAILED.value

    with actor_context_scope(h.owner):
        result = await service.interactive(
            old_rollout.rollout_id, "redo-1", "please retry"
        )

    assert result.type is AdjustTypeEnum.RE_DO
    with actor_context_scope(h.owner):
        after = adapter.get_collet(collet.id)
    successor = after.current()
    assert successor.rollout_id != old_rollout.rollout_id
    assert successor.stages[0].status is StatusEnum.RUNNING
    assert successor.stages[1].status is StatusEnum.CREATE
    assert bot.send_message.await_count == 2
    assert all(
        "message_id" not in call.kwargs for call in bot.send_message.await_args_list
    )
    assert successor.stages[0].session_id != old_rollout.stages[0].session_id

    with h.db.orm_session() as session:
        new_row = session.get(ColletRolloutRow, successor.rollout_id)
        assert new_row.ordinal == 2
        assert new_row.predecessor_id == old_rollout.rollout_id
        assert new_row.status == StatusEnum.RUNNING.value
        assert session.get(ColletRolloutRow, old_rollout.rollout_id).status == (
            StatusEnum.RUN_FAILED.value
        )
        assert session.get(ColletRow, collet.id).current_rollout_id == new_row.id
        kinds = {kind for (kind,) in session.query(EventRow.event_kind).distinct()}
        assert "product_runtime.stage.successor_created" in kinds
        receipts = (
            session.query(EventRow)
            .filter(EventRow.event_kind == "product_runtime.receipt")
            .count()
        )
        assert receipts == 1


async def test_worker_confirms_cancellation_from_a_real_terminal_observation(business):
    h = business
    execution, bot = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        snapshot = adapter.get_collet(collet.id)
        stage = snapshot.current().stages[0]
        record = next(
            r for r in snapshot.records if r.stage_id == stage.stage_rollout_id
        )
        adapter.save(
            snapshot,
            snapshot.revision,
            intents=(
                {
                    "kind": "cancel",
                    "stage_id": stage.stage_rollout_id,
                    "route": {
                        "provider": "openapi_bot",
                        "session_id": stage.session_id,
                        "bot_id": stage.assignee_uuid,
                        "owner_id": snapshot.owner.principal_id,
                        "lifecycle_stage": "online",
                        "run_id": record.route.run_id,
                    },
                },
            ),
        )

    worker = RolloutIntentWorker(adapter, service._engine, execution)
    with actor_context_scope(h.owner):
        assert await worker.run_once() == 2

    bot.cancel_run.assert_awaited_once_with(record.route.run_id)
    with h.db.orm_session() as session:
        row = session.get(StageRolloutRow, stage.stage_rollout_id)
        assert row.status == StatusEnum.RUN_FAILED.value
        assert row.error_msg == "run cancelled"
        assert session.get(ColletRow, collet.id).status == StatusEnum.RUN_FAILED.value
        kinds = {kind for (kind,) in session.query(EventRow.event_kind).distinct()}
        assert "product_runtime.stage.cancel_confirmed" in kinds
    assert adapter.pending_intents() == []


async def test_stale_advance_intent_is_superseded_without_redispatch(business):
    h = business
    execution, bot = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        snapshot = adapter.get_collet(collet.id)
        adapter.save(snapshot, snapshot.revision, intents=({"kind": "advance"},))

    with h.db.orm_session() as session:
        root = session.get(ColletRow, collet.id)
        root.context_version = int(root.context_version) + 1

    worker = RolloutIntentWorker(adapter, service._engine, execution)
    with actor_context_scope(h.owner):
        assert await worker.run_once() == 2
    assert bot.send_message.await_count == 1
    assert adapter.pending_intents() == []


async def test_verified_progress_dispatches_the_next_stage(business):
    h = business
    execution, bot = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        await service._engine.advance(collet.id, h.owner)
        saved = adapter.get_collet(collet.id)
        assert saved.current().stages[0].status is StatusEnum.RUN_FINISHED
        first = saved.current().stages[0]
        event = ProgressEvent(
            EventTypeEnum.ACCEPTANCE_SUCCEED,
            first.stage_rollout_id,
            [Artifact("text", "result", ArtifactContentText("design"))],
            [AcceptanceResult("design accepted", True, "verified")],
            "",
        )
        result = await service._engine.report(
            event,
            ReportContext(
                ActorContext(
                    PrincipalRef("bot", "worker"),
                    "product_progress",
                    accountable_principal_ref=PrincipalRef("human", "creator"),
                ),
                "progress-1",
            ),
        )
        after = adapter.get_collet(collet.id)
        replay = await service._engine.report(
            event,
            ReportContext(
                ActorContext(
                    PrincipalRef("bot", "worker"),
                    "product_progress",
                    accountable_principal_ref=PrincipalRef("human", "creator"),
                ),
                "progress-1",
            ),
        )
        assert replay["accepted"] is True
        assert replay["revision"] == result["revision"]
        assert bot.send_message.await_count == 2

    assert result["accepted"] is True
    assert result["advanced_after_progress"] is True
    assert after.current().stages[0].status is StatusEnum.ACCEPTANCE_SUCCEED
    assert after.current().stages[1].status is StatusEnum.RUNNING
    assert after.collet.status is StatusEnum.RUNNING
    assert bot.send_message.await_count == 2
    assert "message_id" not in bot.send_message.await_args_list[1].kwargs
    assert after.records[1].route.run_id != after.records[0].route.run_id


async def test_profile_update_publishes_draft_and_freezes_content_when_online(business):
    h = business
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=h.db)
    injector.binder.bind(TaskConfigRepositoryProtocol, to=h.configs)
    service = injector.get(ProductProfileServiceProtocol)
    outsider = ActorContext(PrincipalRef("human", "outsider"), "api")

    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
    # Simulate a persisted draft created before the ONLINE creation default.
    with h.db.orm_session() as session:
        session.get(
            ProductProfileRow, profile.id
        ).status = ProductProfileStatus.DRAFT.value
    with actor_context_scope(outsider):
        updated = await service.update_product_profile(
            profile.id, description="updated by collaborator"
        )
        assert updated.description == "updated by collaborator"

    with actor_context_scope(h.owner):
        existing = await service.create_product_profile("coding", h.stages)
        assert existing == profile
        other_profile = await service.create_product_profile("taken-name", h.stages)
        with pytest.raises(ContextCollabValidationError):
            await service.update_product_profile(profile.id, name=other_profile.name)

    with actor_context_scope(h.owner):
        record = await service.update_product_profile(
            profile.id,
            name="coding-v2",
            description="ready",
            status=ProductProfileStatus.ONLINE,
        )
        with pytest.raises(ContextCollabValidationError), actor_context_scope(h.owner):
            await service.update_product_profile(profile.id, stages=h.stages)

    assert record.id == profile.id
    assert record.definition.name == "coding-v2"
    assert record.definition.composition == default_composition()
    assert record.description == "ready"
    assert record.status is ProductProfileStatus.ONLINE
    assert record.creator == "human:creator"
    assert record.modifer == "human:creator"
    assert service.update_product_profile.__self__ is service
    with h.db.orm_session() as session:
        assert session.get(ProductProfileRow, profile.id).status == "ONLINE"


async def test_profile_update_diagnostics_are_emitted_without_payload(business, caplog):
    h = business
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        OwnerProductRuntimeAuthorization(),
        UnavailableRolloutExecution(),
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    with actor_context_scope(h.owner):
        created = await service.create_product_profile("coding", h.stages)
        with h.db.orm_session() as session:
            session.get(
                ProductProfileRow, created.id
            ).status = ProductProfileStatus.DRAFT.value
        with caplog.at_level(logging.INFO, logger="start"):
            record = await service.update_product_profile(
                created.id,
                description="private-description-for-log-audit",
                stages=h.stages,
                status=ProductProfileStatus.ONLINE,
            )
    messages = [entry.getMessage() for entry in caplog.records]
    assert record.status is ProductProfileStatus.ONLINE
    assert any("product_profile.update.start" in message for message in messages)
    assert any(
        "product_profile.update.step.complete" in message for message in messages
    )
    assert any("product_profile.update.complete" in message for message in messages)
    assert all(
        "private-description-for-log-audit" not in message for message in messages
    )
    assert all(h.stages not in message for message in messages)


async def test_profile_creation_does_not_require_runtime_capabilities(business):
    h = business
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        OwnerProductRuntimeAuthorization(),
        UnavailableRolloutExecution(),
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        None,
        candidate_skills=h.candidate_skills,
    )
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
    assert profile.id > 0
    assert h.repo.get_profile(profile.id).status is ProductProfileStatus.ONLINE


@pytest.mark.parametrize("status", list(ProductProfileStatus))
async def test_same_name_creation_preserves_existing_lifecycle(business, status):
    h = business
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        OwnerProductRuntimeAuthorization(),
        UnavailableRolloutExecution(),
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        with h.db.orm_session() as session:
            session.get(ProductProfileRow, profile.id).status = status.value
        duplicate = await service.create_product_profile("coding", ":")
    assert duplicate == profile
    assert h.repo.get_profile(profile.id).status is status
    with h.db.orm_session() as session:
        assert session.query(ProductProfileRow).count() == 1


async def test_progress_survives_independent_next_stage_dispatch_failure(business):
    h = business
    execution, bot = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        await service._engine.advance(collet.id, h.owner)
        saved = adapter.get_collet(collet.id)
        first = saved.current().stages[0]
        event = ProgressEvent(
            EventTypeEnum.ACCEPTANCE_SUCCEED,
            first.stage_rollout_id,
            [Artifact("text", "result", ArtifactContentText("design"))],
            [AcceptanceResult("design accepted", True, "verified")],
            "",
        )
        bot.send_message.side_effect = RuntimeError("provider unavailable")
        result = await service._engine.report(
            event,
            ReportContext(
                ActorContext(
                    PrincipalRef("bot", "worker"),
                    "product_progress",
                    accountable_principal_ref=PrincipalRef("human", "creator"),
                ),
                "progress-dispatch-failure",
            ),
        )
    with actor_context_scope(h.owner):
        after = adapter.get_collet(collet.id)
    assert result["accepted"] is True
    assert result["advanced_after_progress"] is False
    assert after.current().stages[0].status is StatusEnum.ACCEPTANCE_SUCCEED
    assert after.current().stages[1].status is StatusEnum.CREATE
    assert after.collet.status is StatusEnum.RUNNING
    with h.db.orm_session() as session:
        second = session.get(
            StageRolloutRow, after.current().stages[1].stage_rollout_id
        )
        assert second.assignee_type == "bot"
        assert second.assignee_uuid == "worker"
        assert second.session_id == ""
        assert second.status == "CREATE"


async def test_provider_generated_run_id_survives_repository_restart(business):
    h = business
    execution, bot = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        before = adapter.get_collet(collet.id)
        route = before.records[0].route
        assert route.run_id != before.records[0].attempt
        with h.db.orm_session() as session:
            fact = (
                session.query(EventRow)
                .filter_by(event_kind="product_runtime.stage.dispatched")
                .one()
            )
            assert json.loads(fact.payload)["run_id"] == route.run_id

        restarted = ProductBusinessRepositoryAdapter(h.repo)
        restored = restarted.get_collet(collet.id)
        assert restored.records[0].route == route
        assert restored.records[0].attempt == before.records[0].attempt
        await RolloutIntentWorker(restarted, service._engine, execution).run_once()
        assert bot.send_message.await_count == 1
        assert (
            restarted.get_collet(collet.id).current().stages[0].status
            is StatusEnum.RUN_FINISHED
        )
        await execution.cancel(restored.records[0].route)
        bot.cancel_run.assert_awaited_once_with(route.run_id)
        corrupted = restarted.get_collet(collet.id)
        corrupted.records[0].route = replace(route, run_id="different-provider-run")
        with pytest.raises(ContextCollabVersionConflict, match="runtime route"):
            restarted.save(corrupted, corrupted.revision)
        assert restarted.get_collet(collet.id).records[0].route == route


async def test_legacy_dispatch_without_run_id_keeps_its_original_identity(business):
    h = business
    execution, bot = openapi_execution()
    bot.send_message.side_effect = None
    bot.send_message.return_value = BotSendResult("stage-execution:1", "legacy-session")
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
    with h.db.orm_session() as session:
        fact = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.dispatched")
            .one()
        )
        payload = json.loads(fact.payload)
        del payload["run_id"]
        del payload["route"]
        payload["schema"] = "product-runtime-stage-audit@1"
        fact.payload = json.dumps(payload)
        legacy_payload = fact.payload
    with actor_context_scope(h.owner):
        restored = ProductBusinessRepositoryAdapter(h.repo).get_collet(collet.id)
    assert restored.records[0].route.run_id == "stage-execution:1"
    assert restored.records[0].route.session_id == "legacy-session"
    with h.db.orm_session() as session:
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.dispatched")
            .one()
            .payload
            == legacy_payload
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"run_id": ""},
        {"run_id": None},
        {"session_id": "wrong-session"},
        {"schema": "unknown-audit"},
        {"stage_rollout_id": True},
        None,
    ],
)
async def test_invalid_dispatch_identity_is_not_replaced_by_the_business_key(
    business, changes
):
    h = business
    execution, _ = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        SimpleNamespace(propose=None),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
    with h.db.orm_session() as session:
        fact = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.dispatched")
            .one()
        )
        payload = json.loads(fact.payload)
        if changes is None:
            session.delete(fact)
        else:
            payload.update(changes)
            fact.payload = json.dumps(payload)
    with actor_context_scope(h.owner), pytest.raises(ContextCollabValidationError):
        adapter.get_collet(collet.id)
