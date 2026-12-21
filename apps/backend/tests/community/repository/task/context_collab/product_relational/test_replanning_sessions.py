"""Public DI + real SQLite: continuing sessions is not reusing an old run."""

from datetime import datetime, timedelta
from dataclasses import replace
from uuid import UUID

import pytest
import pytest_asyncio
from injector import Injector
from sqlalchemy import text

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
    EventTypeEnum as E,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ReportContext,
    RolloutRepository,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_engine import (
    RolloutEngine,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
    ColletRolloutRow,
    StageRolloutRow,
    EventRow,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
    load,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)

from tests.community.repository.task.context_collab.product_runtime_fakes import (
    FakeBot,
    LiveBots,
    FakeSender,
)


def assemble(h, configs):
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    for contract, instance in (
        (BotRepository, LiveBots()),
        (TaskConfigRepositoryProtocol, configs),
        (OpenApiBotDeliveryPort, h.bot),
        (NotifyMessagesProvider, FakeSender()),
        (DatabasePlugin, h.db),
    ):
        injector.binder.bind(contract, to=instance)
    h.service = injector.get(ProductProfileServiceProtocol)
    h.driver = injector.get(RolloutEngine)
    h.adapter = injector.get(RolloutRepository)


@pytest_asyncio.fixture
async def runtime(business, replanning_configs):
    h = business
    h.bot = FakeBot("z_design", ("z_design", "a_build"))
    assemble(h, replanning_configs)
    with actor_context_scope(h.owner):
        profile = await h.service.create_product_profile("session-plans", h.stages)
        h.collet = await h.service.create_product_collet(
            profile.id, "最初的任务\n保留原始要求"
        )
    return h


def plan(h, action="OPTIMIZE", second="OPTIMIZE"):
    h.bot.get_run.return_value = {
        "status": "COMPLETED",
        "result": {
            "content": {
                "schema_version": "todo-replan@1",
                "action": action,
                "reason": "用户反馈需要处理",
                "adjustment": "总体计划不应泄露给每个阶段",
                "stages": [
                    {"stage": name, "action": decision, "adjustment": adjustment}
                    for name, decision, adjustment in (
                        ("z_design", action, "只修改设计部分"),
                        (
                            "a_build",
                            second,
                            "只修改构建部分" if second != "DO_NOTHING" else "",
                        ),
                    )
                ],
            }
        },
    }


def terminal(h, rollout, status=S.ACCEPTANCE_SUCCEED):
    with h.db.orm_session() as session:
        for stage in rollout.stages:
            row = session.get(StageRolloutRow, stage.stage_rollout_id)
            # Tests never fabricate sessions: previously sent runs only.
            row.status = status.value
        session.get(ColletRolloutRow, rollout.rollout_id).status = status.value
        session.get(ColletRow, h.collet.id).status = status.value


async def accept(h, stage):
    await h.driver.advance(
        h.collet.id, h.owner
    )  # real provider observation -> RUN_FINISHED
    await h.driver.report(
        ProgressEvent(E.ACCEPTANCE_SUCCEED, stage.stage_rollout_id, [], [], ""),
        ReportContext(
            replace(h.owner, source="product_progress"),
            f"accept-{stage.stage_rollout_id}",
        ),
    )


def assert_text(message):
    for wrapper in (
        '"previous_context"',
        '"stage_adjustments"',
        '"schema_version"',
        '"feedback"',
    ):
        assert wrapper not in message
    assert "总体计划不应泄露" not in message


def carry_plan(h):
    """Planner keeps one accepted stage and reworks its downstream stage.

    The overall action must agree with the strongest per-stage decision, so
    z_design carries a DO_NOTHING decision under an OPTIMIZE envelope.
    """
    h.bot.get_run.return_value = {
        "status": "COMPLETED",
        "result": {
            "content": {
                "schema_version": "todo-replan@1",
                "action": "OPTIMIZE",
                "reason": "用户反馈需要处理",
                "adjustment": "总体计划不应泄露给每个阶段",
                "stages": [
                    {"stage": "z_design", "action": "DO_NOTHING", "adjustment": ""},
                    {
                        "stage": "a_build",
                        "action": "OPTIMIZE",
                        "adjustment": "只修改构建部分",
                    },
                ],
            }
        },
    }


async def accept_with_evidence(h, stage, acceptances, artifacts=()):
    await h.driver.advance(
        h.collet.id, h.owner
    )  # real provider observation -> RUN_FINISHED
    await h.driver.report(
        ProgressEvent(
            E.ACCEPTANCE_SUCCEED,
            stage.stage_rollout_id,
            list(artifacts),
            acceptances,
            "",
        ),
        ReportContext(
            replace(h.owner, source="product_progress"),
            f"accept-{stage.stage_rollout_id}",
        ),
    )


def stage_columns(h, rollout_id, name):
    with h.db.orm_session() as session:
        row = (
            session.query(StageRolloutRow)
            .filter_by(collet_rollout_id=rollout_id, name=name)
            .one()
        )
        return {
            column: getattr(row, column)
            for column in (
                "id",
                "status",
                "input",
                "acceptances",
                "artifacts",
                "error_msg",
                "session_id",
                "assignee_type",
                "assignee_uuid",
            )
        }


def dispatched_stage_ids(h, rollout_id):
    with h.db.orm_session() as session:
        return {
            event.collet_stage_rollout_id
            for event in (
                session.query(EventRow)
                .filter_by(
                    event_kind="product_runtime.stage.dispatched",
                    collet_rollout_id=rollout_id,
                )
                .all()
            )
        }


def successor_created_event(h):
    with h.db.orm_session() as session:
        payload = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.successor_created")
            .order_by(EventRow.id.desc())
            .first()
            .payload
        )
    return load(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["OPTIMIZE", "RE_DO", "DO_NOTHING"])
async def test_successor_inherits_corresponding_sessions_and_dispatches_stage_only_text(
    runtime, replanning_configs, second
):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        await accept(h, old.stages[0])  # dispatches original build
        old = h.adapter.get_collet(h.collet.id).current()
        old_run_ids = dict(h.bot.runs)
        terminal(h, old)
        plan(h, second=second)
        result = await h.service.interactive(
            old.rollout_id, "optimize", "用户反馈：补齐遗漏场景"
        )
        current = h.adapter.get_collet(h.collet.id).current()
        assert current.stages[0].session_id == old.stages[0].session_id
        assert current.stages[1].session_id == (
            "" if second == "RE_DO" else old.stages[1].session_id
        )
        call = h.bot.send_message.await_args.kwargs
        assert call["metadata"]["session_id"] == old.stages[0].session_id
        assert "message_id" not in call
        sent = next(
            record.route
            for record in h.adapter.get_collet(h.collet.id).records
            if record.stage_id == current.stages[0].stage_rollout_id
        )
        assert sent.run_id == h.bot.runs[sent.session_id]
        assert UUID(sent.run_id).version == 4
        assert sent.run_id != old_run_ids[sent.session_id]
        assert call["bot_id"] == "worker:creator"
        assert (
            "继续在当前会话中优化本阶段任务。\nStage z_design：本阶段调整优化要求：\n只修改设计部分"
            in call["message"]
        )
        assert "补齐遗漏场景" not in call["message"]
        assert "只修改构建部分" not in call["message"]
        assert (
            "最初的任务" not in call["message"]
        )  # already present in the continued conversation
        assert_text(call["message"])
        # A fresh service must treat inherited build as a pending send, not observe its old run.
        assemble(h, replanning_configs)
        saved = h.adapter.get_collet(h.collet.id)
        assert (
            next(
                record.route
                for record in saved.records
                if record.stage_id == current.stages[0].stage_rollout_id
            )
            == sent
        )
        pending = next(
            r for r in saved.records if r.stage_id == current.stages[1].stage_rollout_id
        )
        assert pending.route is None
        assert bool(pending.continuation) is (second != "RE_DO")
        await accept(h, current.stages[0])
        latest = h.adapter.get_collet(h.collet.id).current()
        call = h.bot.send_message.await_args.kwargs
        assert latest.stages[1].status is S.RUNNING
        assert (call["metadata"].get("session_id") == old.stages[1].session_id) is (
            second != "RE_DO"
        )
        assert "只修改设计部分" not in call["message"]
        if second == "OPTIMIZE":
            assert (
                "继续在当前会话中优化本阶段任务。\nStage a_build：本阶段调整优化要求：\n只修改构建部分"
                in call["message"]
            )
        if second == "RE_DO":
            assert "最初的任务" in call["message"]
            assert "Stage a_build：本阶段重做要求：" in call["message"]
            assert "只修改构建部分" in call["message"]
            assert "不沿用历史会话，请基于原始任务内容重新执行。" in call["message"]
        if second == "DO_NOTHING":
            # The planner's empty build decision is cascade-repaired to OPTIMIZE
            # because the optimized design feeds it, so its cascade text dispatches.
            assert (
                "Stage a_build：本阶段调整优化要求：\n根据前序依赖的变化调整当前执行和结果"
                in call["message"]
            )
        assert "补齐遗漏场景" not in call["message"]
        assert_text(call["message"])
        count = h.bot.send_message.await_count
        assert (
            await h.service.interactive(
                old.rollout_id, "optimize", "用户反馈：补齐遗漏场景"
            )
            == result
        )
        assert h.bot.send_message.await_count == count
    with h.db.orm_session() as session:
        for stage in latest.stages:
            assert (
                session.query(EventRow)
                .filter_by(
                    collet_stage_rollout_id=stage.stage_rollout_id,
                    event_kind="product_runtime.stage.dispatched",
                )
                .count()
                == 1
            )


@pytest.mark.asyncio
async def test_redo_after_multiple_iterations_uses_original_collet_and_latest_feedback_only(
    runtime,
):
    h = runtime
    with actor_context_scope(h.owner):
        original = h.adapter.get_collet(h.collet.id).current()
        terminal(h, original, S.RUN_FAILED)
        plan(h)
        await h.service.interactive(original.rollout_id, "first", "先修复设计")
        optimized = h.adapter.get_collet(h.collet.id).current()
        # Build never ran, so OPTIMIZE cannot invent its session.
        assert optimized.stages[1].session_id == ""
        terminal(h, optimized, S.RUN_FAILED)
        plan(h, action="RE_DO", second="RE_DO")
        await h.service.interactive(
            optimized.rollout_id, "second", "这次从原始要求重做"
        )
        redo = h.adapter.get_collet(h.collet.id).current()
        call = h.bot.send_message.await_args.kwargs
        assert "session_id" not in call["metadata"]
        assert redo.stages[0].session_id not in {
            original.stages[0].session_id,
            optimized.stages[0].session_id,
        }
        assert "最初的任务\n保留原始要求" in call["message"]
        assert "Stage z_design：本阶段重做要求：" in call["message"]
        assert "只修改设计部分" in call["message"]
        assert "不沿用历史会话，请基于原始任务内容重新执行。" in call["message"]
        assert "这次从原始要求重做" not in call["message"]
        assert "先修复设计" not in call["message"]
        assert "只修改构建部分" not in call["message"]
        assert_text(call["message"])


def fail_only_worker_send(h):
    send = h.bot.send_message.side_effect

    async def dispatch(**kwargs):
        if kwargs["metadata"].get("product_capability") == "stage-improvement-agent@1":
            return await send(**kwargs)
        raise TimeoutError("worker response lost")

    h.bot.send_message.side_effect = dispatch


@pytest.mark.asyncio
async def test_unknown_continuation_reconstructs_and_reconciles_same_session_and_payload(
    runtime, replanning_configs
):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        terminal(h, old, S.RUN_FAILED)
        plan(h)
        fail_only_worker_send(h)
        with pytest.raises(TimeoutError):
            await h.service.interactive(old.rollout_id, "lost-reply", "继续改进")
        first = h.bot.send_message.await_args.kwargs.copy()
        assemble(h, replanning_configs)
        snapshot = h.adapter.get_collet(h.collet.id)
        stage = snapshot.current().stages[0]
        record = next(
            r for r in snapshot.records if r.stage_id == stage.stage_rollout_id
        )
        assert stage.status is S.CREATE and stage.session_id == old.stages[0].session_id
        assert record.dispatch_state == "unknown" and record.route is None
        assert record.continuation.session_id == old.stages[0].session_id
        with pytest.raises(Conflict, match="outcome unknown"):
            await h.driver.advance(h.collet.id, h.owner)
        h.bot.send_message.side_effect = h.bot._send_message
        await h.driver.advance(h.collet.id, h.owner, retry_unknown_delivery=True)
        assert h.bot.send_message.await_args.kwargs == first
        new = h.adapter.get_collet(h.collet.id)
        live = next(r for r in new.records if r.stage_id == stage.stage_rollout_id)
        assert "message_id" not in first
        assert live.route.run_id == h.bot.runs[live.route.session_id]
        assert UUID(live.route.run_id).version == 4
        assert live.route.run_id != record.continuation.run_id
        assert live.dispatch_state == "delivered" and live.continuation is None


@pytest.mark.asyncio
async def test_inherited_session_is_validated_against_real_predecessor(runtime):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        terminal(h, old, S.RUN_FAILED)
        plan(h)
        fail_only_worker_send(h)
        with pytest.raises(TimeoutError):
            await h.service.interactive(old.rollout_id, "reserve", "继续改进")
        with h.db.orm_session() as session:
            current_id = session.get(ColletRow, h.collet.id).current_rollout_id
            row = (
                session.query(StageRolloutRow)
                .filter_by(collet_rollout_id=current_id, name="z_design")
                .one()
            )
            row.session_id = "unrelated-session"
        with pytest.raises(Invalid, match="predecessor"):
            h.adapter.get_collet(h.collet.id)


@pytest.mark.asyncio
async def test_event_writers_and_intent_children_store_beijing_gmt(runtime):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        terminal(h, old, S.RUN_FAILED)
        plan(h)
        await h.service.interactive(old.rollout_id, "beijing-events", "继续改进")
        pending = h.adapter.pending_intents()
        assert pending
        fence = h.adapter.claim_intent(pending[0]["id"])
        h.adapter.finish_intent(pending[0]["id"], "done", fence)
    with h.db.orm_session() as session:
        rows = session.execute(
            text(
                "SELECT event_kind, occurred_at, gmt_create, gmt_modified FROM ac_context_collab_event"
            )
        ).all()
    kinds = {row[0] for row in rows}
    assert {
        "product_runtime.receipt",
        "product_runtime.stage.dispatched",
        "product_runtime.stage.successor_created",
    } <= kinds
    assert any("claim" in kind for kind in kinds) and any(
        "finish" in kind for kind in kinds
    )
    for _, occurred, created, modified in rows:
        assert datetime.fromisoformat(created) - datetime.fromisoformat(
            occurred
        ) == timedelta(hours=8)
        assert created == modified


@pytest.mark.asyncio
async def test_optimize_dispatches_never_executed_stage_fresh_with_readable_context(
    runtime,
):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        terminal(h, old, S.RUN_FAILED)
        plan(h)
        await h.service.interactive(old.rollout_id, "never-executed", "补齐用户需求")
        current = h.adapter.get_collet(h.collet.id).current()
        assert current.stages[1].session_id == ""
        await accept(h, current.stages[0])
        call = h.bot.send_message.await_args.kwargs
        assert "session_id" not in call["metadata"]
        assert "最初的任务\n保留原始要求" in call["message"]
        assert "补齐用户需求" not in call["message"]
        assert "Stage a_build：本阶段调整优化要求：\n只修改构建部分" in call["message"]
        assert "只修改设计部分" not in call["message"]
        assert_text(call["message"])


@pytest.mark.asyncio
async def test_successor_carries_accepted_do_nothing_stage_with_artifacts(runtime):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        await accept_with_evidence(
            h,
            old.stages[0],
            [AcceptanceResult("design accepted", True, "")],
            [Artifact("text", "design", ArtifactContentText("设计产物内容"))],
        )
        old = h.adapter.get_collet(h.collet.id).current()
        await accept(h, old.stages[1])
        old = h.adapter.get_collet(h.collet.id).current()
        assert old.status is S.ACCEPTANCE_SUCCEED
        carry_plan(h)
        sent = h.bot.send_message.await_count
        await h.service.interactive(old.rollout_id, "carry", "用户反馈：设计无需重做")
        # Only the planner handoff and the a_build dispatch talk to a Bot.
        assert h.bot.send_message.await_count == sent + 2
        call = h.bot.send_message.await_args.kwargs
        assert call["bot_id"] == "worker:creator"
        assert call["metadata"]["session_id"] == old.stages[1].session_id
        assert "Stage a_build：本阶段调整优化要求：\n只修改构建部分" in call["message"]
        assert "Stage z_design" not in call["message"]
        assert "用户反馈：设计无需重做" not in call["message"]
        current = h.adapter.get_current_collet(h.collet.id)
        assert current.current_rollout_id != old.rollout_id
    predecessor = stage_columns(h, old.rollout_id, "z_design")
    successor = stage_columns(h, current.current_rollout_id, "z_design")
    assert successor["status"] == S.ACCEPTANCE_SUCCEED.value
    for column in (
        "status",
        "input",
        "acceptances",
        "artifacts",
        "error_msg",
    ):
        assert successor[column] == predecessor[column], column
    assert (
        successor["session_id"]
        == successor["assignee_type"]
        == successor["assignee_uuid"]
        == ""
    )
    assert current.rollout.stages[0].session_id == predecessor["session_id"]
    assert current.rollout.stages[0].assignee_uuid == predecessor["assignee_uuid"]
    assert "设计产物内容" in successor["artifacts"]
    dispatched = dispatched_stage_ids(h, current.current_rollout_id)
    # The carried design never goes back to the Bot; the build does.
    assert successor["id"] not in dispatched
    build = stage_columns(h, current.current_rollout_id, "a_build")
    assert build["id"] in dispatched
    assert build["status"] == S.RUNNING.value


@pytest.mark.asyncio
async def test_successor_created_event_records_carried_stages(runtime):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        await accept(h, old.stages[0])
        old = h.adapter.get_collet(h.collet.id).current()
        await accept(h, old.stages[1])
        carry_plan(h)
        await h.service.interactive(
            old.rollout_id, "carry-events", "用户反馈：设计无需重做"
        )
    payload = successor_created_event(h)
    assert payload["carried_stages"] == ["z_design"]
    assert payload["affected_stages"] == ["a_build"]


@pytest.mark.asyncio
async def test_unbound_accepted_predecessor_row_copies_without_carry_audit(runtime):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        await accept_with_evidence(
            h,
            old.stages[0],
            [AcceptanceResult("design accepted", True, "")],
            [Artifact("text", "design", ArtifactContentText("设计产物内容"))],
        )
        old = h.adapter.get_collet(h.collet.id).current()
        await accept(h, old.stages[1])
        old = h.adapter.get_collet(h.collet.id).current()
        assert old.status is S.ACCEPTANCE_SUCCEED
        with h.db.orm_session() as session:
            (
                session.query(StageRolloutRow)
                .filter_by(collet_rollout_id=old.rollout_id, name="z_design")
                .one()
            ).session_id = ""
        carry_plan(h)
        # The successor commits, but the post-commit advance fails closed on
        # the unbound carried row: without a session there is no carried
        # provider identity, so the copy can never be reconciled as delivered.
        with pytest.raises(Conflict, match="dispatch outcome unknown"):
            await h.service.interactive(
                old.rollout_id, "unbound-carry", "用户反馈：设计无需重做"
            )
        successor_id = h.adapter.get_current_collet(h.collet.id).current_rollout_id
        assert successor_id != old.rollout_id
    predecessor = stage_columns(h, old.rollout_id, "z_design")
    successor = stage_columns(h, successor_id, "z_design")
    assert predecessor["session_id"] == ""
    assert successor["session_id"] == ""
    assert successor["status"] == S.ACCEPTANCE_SUCCEED.value
    assert successor["artifacts"] == predecessor["artifacts"]
    # An unbound predecessor has no provider identity to bind, so its copied
    # row is never audited as a carry.
    with h.db.orm_session() as session:
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.carried")
            .count()
            == 0
        )
    assert successor_created_event(h)["carried_stages"] == ["z_design"]
    dispatched = dispatched_stage_ids(h, successor_id)
    assert successor["id"] not in dispatched
    # Nothing binds the unbound carry, so the history stays fully readable.
    with actor_context_scope(h.owner):
        current = h.adapter.get_collet(h.collet.id).current()
    assert current.stages[0].status is S.ACCEPTANCE_SUCCEED


@pytest.mark.asyncio
async def test_uncarryable_do_nothing_stage_is_not_carried(runtime):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        # Rollout one is still running: the design is neither accepted nor
        # carryable, so its DO_NOTHING decision cannot be honoured.
        assert old.stages[0].status is S.RUNNING
        carry_plan(h)
        await h.service.interactive(
            old.rollout_id, "uncarryable", "用户反馈：补齐遗漏场景"
        )
        current = h.adapter.get_current_collet(h.collet.id)
        # The cascade repair floored the uncarryable DO_NOTHING to RE_DO.
        call = h.bot.send_message.await_args.kwargs
        assert "Stage z_design：本阶段重做要求：" in call["message"]
        assert "不沿用历史会话，请基于原始任务内容重新执行。" in call["message"]
        assert "session_id" not in call["metadata"]
        dispatched = dispatched_stage_ids(h, current.current_rollout_id)
    payload = successor_created_event(h)
    assert payload["carried_stages"] == []
    fresh = stage_columns(h, current.current_rollout_id, "z_design")
    assert fresh["status"] == S.RUNNING.value
    assert fresh["id"] in dispatched
    assert stage_columns(h, old.rollout_id, "z_design")["status"] == S.RUNNING.value


@pytest.mark.asyncio
async def test_cascade_keeps_explicit_downstream_requirement_in_actual_send(runtime):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        await accept(h, old.stages[0])
        old = h.adapter.get_collet(h.collet.id).current()
        await accept(h, old.stages[1])
        plan(h)
        payload = h.bot.get_run.return_value["result"]["content"]
        payload["stages"][0].update(action="RE_DO", adjustment="重新计算设计")
        payload["stages"][1]["adjustment"] = "增加CSV导出能力"
        await h.service.interactive(
            old.rollout_id, "preserve-business-change", "重算设计，同时增加CSV导出能力"
        )
        current = h.adapter.get_collet(h.collet.id).current()
        decisions = load(current.content)["stage_adjustments"]
        assert decisions[1] == {
            "stage": "a_build",
            "type": "RE_DO",
            "adjustment": "增加CSV导出能力",
        }
        await accept(h, current.stages[0])
        call = h.bot.send_message.await_args.kwargs
        assert "Stage a_build：本阶段重做要求：\n增加CSV导出能力" in call["message"]
        assert "session_id" not in call["metadata"]
        assert "重算设计，同时增加CSV导出能力" not in call["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("carry_count", [1, 2])
async def test_carry_history_is_readable_and_advanceable_by_legacy_reader(
    runtime, monkeypatch, carry_count
):
    from agentclaw.community.core.task.context_collab.l6_products.persistence import (
        product_relational_repository as storage,
    )
    from tests.community.repository.task.context_collab.legacy_product_route_reader import (
        read_provider_routes as legacy_routes,
    )

    h = runtime
    with actor_context_scope(h.owner):
        initial = h.adapter.get_collet(h.collet.id).current()
        await accept(h, initial.stages[0])
        for index in range(carry_count):
            old = h.adapter.get_collet(h.collet.id).current()
            await accept(h, old.stages[1])
            carry_plan(h)
            await h.service.interactive(
                old.rollout_id, f"compat-carry-{index}", "仅优化构建"
            )
        current = h.adapter.get_collet(h.collet.id).current()
        carried = current.stages[0]
        assert carried.session_id == initial.stages[0].session_id
        assert carried.assignee_uuid == initial.stages[0].assignee_uuid
        assert h.adapter.get_current_collet(h.collet.id).rollout == current
        with monkeypatch.context() as legacy:
            legacy.setattr(storage, "read_provider_routes", legacy_routes)
            restored = h.adapter.get_collet(h.collet.id)
            legacy_stage = restored.current().stages[0]
            record = next(
                r for r in restored.records if r.stage_id == carried.stage_rollout_id
            )
            # Old versions see accepted evidence with no new execution binding,
            # not an unknown dispatch that would block the whole workflow.
            assert legacy_stage.status is S.ACCEPTANCE_SUCCEED
            assert (
                legacy_stage.session_id
                == legacy_stage.assignee_type
                == legacy_stage.assignee_uuid
                == ""
            )
            assert record.dispatch_state == "pending" and record.route is None
            await h.driver.advance(h.collet.id, h.owner)
            assert (
                h.adapter.get_collet(h.collet.id).current().stages[1].status
                is S.RUN_FINISHED
            )
        restored = h.adapter.get_collet(h.collet.id).current()
        assert restored.stages[0].session_id == carried.session_id
    raw = stage_columns(h, current.rollout_id, "z_design")
    assert raw["session_id"] == raw["assignee_type"] == raw["assignee_uuid"] == ""
    assert raw["id"] not in dispatched_stage_ids(h, current.rollout_id)


@pytest.mark.asyncio
async def test_optimize_after_repeated_carry_recovers_the_original_session(
    runtime, monkeypatch
):
    from agentclaw.community.core.task.context_collab.l6_products.persistence import (
        product_relational_repository as storage,
    )
    from tests.community.repository.task.context_collab.legacy_product_route_reader import (
        read_provider_routes as legacy_routes,
    )

    h = runtime
    with actor_context_scope(h.owner):
        initial = h.adapter.get_collet(h.collet.id).current()
        await accept(h, initial.stages[0])
        for index in range(2):
            old = h.adapter.get_collet(h.collet.id).current()
            await accept(h, old.stages[1])
            carry_plan(h)
            await h.service.interactive(
                old.rollout_id, f"repeat-carry-{index}", "仅优化构建"
            )
        old = h.adapter.get_collet(h.collet.id).current()
        await accept(h, old.stages[1])
        plan(h)
        fail_only_worker_send(h)
        with pytest.raises(TimeoutError):
            await h.service.interactive(
                old.rollout_id, "optimize-carried", "现在优化设计"
            )
        reserved = h.adapter.get_collet(h.collet.id)
        stage = reserved.current().stages[0]
        record = next(
            r for r in reserved.records if r.stage_id == stage.stage_rollout_id
        )
        assert record.continuation.session_id == initial.stages[0].session_id
        assert (
            stage_columns(h, reserved.current_rollout_id, "z_design")["session_id"]
            == ""
        )
        with monkeypatch.context() as legacy:
            legacy.setattr(storage, "read_provider_routes", legacy_routes)
            assert (
                h.adapter.get_collet(h.collet.id).current_rollout_id
                == reserved.current_rollout_id
            )
        h.bot.send_message.side_effect = h.bot._send_message
        await h.driver.advance(h.collet.id, h.owner, retry_unknown_delivery=True)
        call = h.bot.send_message.await_args.kwargs
        assert call["metadata"]["session_id"] == initial.stages[0].session_id
        assert "Stage z_design：本阶段调整优化要求：\n只修改设计部分" in call["message"]
        with monkeypatch.context() as legacy:
            legacy.setattr(storage, "read_provider_routes", legacy_routes)
            assert (
                h.adapter.get_collet(h.collet.id).current().stages[0].status
                is S.RUNNING
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["session_id", "bot_id"])
async def test_carried_route_must_match_its_audited_identity(runtime, field):
    h = runtime
    with actor_context_scope(h.owner):
        old = h.adapter.get_collet(h.collet.id).current()
        await accept(h, old.stages[0])
        old = h.adapter.get_collet(h.collet.id).current()
        await accept(h, old.stages[1])
        carry_plan(h)
        await h.service.interactive(old.rollout_id, "bad-carry-audit", "仅优化构建")
        with h.db.orm_session() as session:
            event = (
                session.query(EventRow)
                .filter_by(event_kind="product_runtime.stage.carried")
                .one()
            )
            payload = load(event.payload)
            payload["route"][field] = "unrelated-provider-identity"
            from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
                canonical,
            )

            event.payload = canonical(payload)
        with pytest.raises(Invalid, match="route disagrees"):
            h.adapter.get_collet(h.collet.id)
