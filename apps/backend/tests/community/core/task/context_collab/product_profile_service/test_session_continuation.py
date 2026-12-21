"""Execution contract pins a continuation target without weakening Bot identity."""

from dataclasses import replace

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    BotSendResult,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    SessionRoute,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
    encode_snapshot,
    decode_snapshot,
    load,
    canonical,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_lifecycle import (
    replace_stage,
)

OLD = SessionRoute(
    "openapi_bot", "old-session", "worker-a", "actual-owner", "production", "old-run"
)


@pytest.mark.asyncio
async def test_continuation_sends_fresh_message_to_old_session(runtime):
    h = runtime
    h.bot.send_message.side_effect = None
    h.bot.send_message.return_value = BotSendResult("provider-new-run", OLD.session_id)
    route = await h.execution.start(
        "openapi-bot/v1",
        AgentRef("bot", "worker-a"),
        "继续在当前会话中优化本阶段任务。\nStage d2：本阶段调整优化要求：\n补充测试",
        "new-run",
        h.owner,
        continuation=OLD,
    )
    assert route == replace(OLD, run_id="provider-new-run")
    call = h.bot.send_message.await_args.kwargs
    assert call["bot_id"] == "worker-a:actual-owner"
    assert "message_id" not in call
    assert call["metadata"] == {
        "session_id": "old-session",
        "product_stage_attempt": "new-run",
        "sender_options": {"from": "actual-owner"},
        "lifecycle_stage": "production",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"provider": "other"},
        {"bot_id": "different-bot"},
        {"owner_id": "different-owner"},
        {"lifecycle_stage": "different-runtime"},
        {"session_id": ""},
        {"run_id": "new-run"},
    ],
)
async def test_continuation_rejects_identity_changes_or_old_run_reuse_before_send(
    runtime, change
):
    h = runtime
    with pytest.raises(Invalid, match="original worker identity"):
        await h.execution.start(
            "openapi-bot/v1",
            AgentRef("bot", "worker-a"),
            "优化要求",
            "new-run",
            h.owner,
            continuation=replace(OLD, **change),
        )
    h.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_continuation_rejects_provider_creating_another_session(runtime):
    h = runtime
    h.bot.send_message.side_effect = None
    h.bot.send_message.return_value = BotSendResult("new-run", "unexpected-session")
    with pytest.raises(Invalid, match="different session"):
        await h.execution.start(
            "openapi-bot/v1",
            AgentRef("bot", "worker-a"),
            "优化要求",
            "new-run",
            h.owner,
            continuation=OLD,
        )
    h.bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_snapshot_codec_keeps_old_snapshot_compatibility_and_pending_target(
    created,
):
    h = created
    snapshot = h.repository.get_collet(h.collet.id)
    old_data = load(encode_snapshot(snapshot))
    for record in old_data["records"]:
        assert "continuation" not in record
    assert decode_snapshot(canonical(old_data)).records == snapshot.records

    old_data["specs"][0].pop("review_required", None)
    old_snapshot = decode_snapshot(canonical(old_data))
    assert old_snapshot.specs == snapshot.specs
    assert old_snapshot.specs[0].review_required is False
    stage = snapshot.current().stages[0]
    replace_stage(snapshot, replace(stage, session_id=OLD.session_id))
    record = next(r for r in snapshot.records if r.stage_id == stage.stage_rollout_id)
    record.continuation = OLD
    decoded = decode_snapshot(encode_snapshot(snapshot))
    assert decoded.records[0].route is None
    assert decoded.records[0].continuation == OLD


@pytest.mark.asyncio
async def test_resume_sends_stable_message_to_exact_persisted_session(runtime):
    h = runtime
    h.bot.send_message.side_effect = None
    h.bot.send_message.return_value = BotSendResult("clarification-run", OLD.session_id)

    route = await h.execution.resume(
        OLD,
        "需求确认已完成。",
        "clarification:evt_1:result",
        h.owner,
    )

    assert route == replace(OLD, run_id="clarification-run")
    call = h.bot.send_message.await_args.kwargs
    assert call == {
        "bot_id": "worker-a:actual-owner",
        "message": "需求确认已完成。",
        "metadata": {
            "session_id": OLD.session_id,
            "lifecycle_stage": OLD.lifecycle_stage,
            "sender_options": {"from": OLD.owner_id},
        },
        "message_id": "clarification:evt_1:result",
    }


@pytest.mark.asyncio
async def test_resume_rejects_provider_creating_another_session(runtime):
    h = runtime
    h.bot.send_message.side_effect = None
    h.bot.send_message.return_value = BotSendResult(
        "clarification-run", "unexpected-session"
    )

    with pytest.raises(Invalid, match="different session"):
        await h.execution.resume(
            OLD,
            "需求确认已完成。",
            "clarification:evt_1:result",
            h.owner,
        )


@pytest.mark.asyncio
async def test_resume_rejects_reusing_the_observed_run(runtime):
    h = runtime
    h.bot.send_message.side_effect = None
    h.bot.send_message.return_value = BotSendResult(OLD.run_id, OLD.session_id)

    with pytest.raises(Invalid, match="new real run"):
        await h.execution.resume(
            OLD,
            "需求确认已完成。",
            "clarification:evt_1:result",
            h.owner,
        )
