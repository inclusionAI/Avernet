"""Candidate identity validation and frozen allocation retry semantics."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
)
from agentclaw.community.core.task.context_collab.l5_methods import rollout_engine
from agentclaw.community.core.task.context_collab.l5_methods.hosted_rollout_capabilities import (
    BotProductRuntimeAuthorization,
    BotRepositoryRolloutIdentity,
)
from agentclaw.community.core.task.context_collab.l5_methods.openapi_rollout_execution import (
    OpenApiRolloutExecution,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_engine import (
    RolloutEngine,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    SessionRoute,
)
from .helpers import persist_profile


@pytest.mark.parametrize("state", ["missing", "deleted", "ambiguous"])
def test_invalid_bare_bot_identity_is_rejected(state):
    bots = Mock(spec=BotRepository)
    bots.classify_forum_recipient.return_value = (state, None)
    with pytest.raises(Invalid, match=state):
        BotRepositoryRolloutIdentity(bots).resolve(AgentRef("bot", "worker"), None)


@pytest.mark.parametrize("count", [0, 2])
def test_explicit_owner_must_resolve_a_unique_live_record(count):
    bots = Mock(spec=BotRepository)
    bots.list_matches_by_current_owner.return_value = [{}] * count
    with pytest.raises(Invalid, match="unique live owner match"):
        BotRepositoryRolloutIdentity(bots).resolve(
            AgentRef("bot", "worker:other-owner"), None
        )
    bots.list_matches_by_current_owner.assert_called_once_with("worker", "other-owner")
    bots.classify_forum_recipient.assert_not_called()


@pytest.mark.parametrize("qualified", [False, True])
def test_candidate_validation_is_independent_of_caller_and_collet_owner(qualified):
    bots = Mock(spec=BotRepository)
    bots.classify_forum_recipient.return_value = ("live", "other-owner")
    bots.list_matches_by_current_owner.return_value = [{"owner_id": "other-owner"}]
    identities = BotRepositoryRolloutIdentity(bots)
    authorization = BotProductRuntimeAuthorization(identities)
    candidate = AgentRef("bot", "worker:other-owner" if qualified else "worker")
    # The candidate validator has no dependency on the caller or Collet owner.
    authorization.check_candidate(candidate, None, SimpleNamespace())
    assert identities.resolve(candidate, None).owner_id == "other-owner"


@pytest.mark.asyncio
@pytest.mark.parametrize("continuing", [False, True])
async def test_unknown_delivery_retry_cannot_randomly_switch_reserved_bot(
    runtime, monkeypatch, continuing
):
    h = runtime
    bots = Mock(spec=BotRepository)
    bots.classify_forum_recipient.side_effect = lambda bot_id: (
        "live",
        f"{bot_id}-owner",
    )
    bots.list_matches_by_current_owner.return_value = [{"owner_id": "worker-b-owner"}]
    identities = BotRepositoryRolloutIdentity(bots)
    engine = RolloutEngine(
        h.repository,
        OpenApiRolloutExecution(h.bot, identities, h.evidence),
        BotProductRuntimeAuthorization(identities),
    )
    stages = h.stages.replace(
        "uuid: worker-a", "uuid: worker-a\n      - type: bot\n        uuid: worker-b"
    )
    if continuing:
        stages = stages.replace("uuid: worker-b", "uuid: worker-b:worker-b-owner")
    profile = persist_profile(h, "unknown-random", h.composition, stages)
    collet = await h.service.create_product_collet(profile.id, "build it")
    if continuing:
        pending = h.repository.get_collet(collet.id)
        old = SessionRoute(
            "openapi_bot",
            "original-session",
            "worker-b",
            "worker-b-owner",
            "online",
            "original-run",
        )
        pending.records[0].continuation = old
        pending.current().stages[0] = replace(
            pending.current().stages[0], session_id=old.session_id
        )
        h.repository.save(pending, pending.revision)
    choose = Mock(side_effect=lambda pool: pool[-1])
    monkeypatch.setattr(rollout_engine, "choice", choose)
    original_send = h.bot.send_message.side_effect
    h.bot.send_message.side_effect = RuntimeError("unknown delivery")
    with pytest.raises(RuntimeError, match="unknown delivery"):
        await engine.advance(collet.id, h.owner)
    reserved = h.repository.get_collet(collet.id)
    assert reserved.current().stages[0].assignee_uuid == "worker-b"
    frozen_input = reserved.current().stages[0].input
    choose.side_effect = lambda pool: pool[0]

    async def send(**kwargs):
        result = await original_send(**kwargs)
        return replace(result, session_id="original-session") if continuing else result

    h.bot.send_message.side_effect = send
    await engine.advance(collet.id, h.owner, retry_unknown_delivery=True)
    expected = "worker-b:worker-b-owner" if continuing else "worker-b"
    assert choose.call_args.args[0] == [AgentRef("bot", expected)]
    restored = h.repository.get_collet(collet.id)
    assert restored.records[0].route.owner_id == "worker-b-owner"
    assert restored.current().stages[0].input == frozen_input
    assert h.bot.send_message.await_args.kwargs["bot_id"] == "worker-b:worker-b-owner"
