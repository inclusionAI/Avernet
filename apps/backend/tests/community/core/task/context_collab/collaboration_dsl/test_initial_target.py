"""Only trusted initial HandOff recruitment is pinned; live scope still applies."""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CollaborationHostNotReady,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from .fixtures import finish
from .host_fixtures import production as production
from .test_task_recruitment import BINDING, INTENT, OPTIONS, create, duty as duty

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("mode", ["single", "open"])
async def test_target_is_only_on_initial_recruit(duty, mode):
    h = duty
    c = await create(h)
    h.duty.resolve_target = lambda *_: "c:1"  # post-admission rename
    h.host.results["recruit"] = {"participants": ["b:1"]}
    await h.dsl.worker.drive(c.id, h.actor)
    [(kind, _, payload, _), (_, _, dispatch, _)] = h.host.calls
    assert kind == "recruit" and payload["target_bot"] == "b:1"
    assert dispatch["bot"] == "b:1" and "target_bot" not in dispatch
    await finish(
        h,
        c,
        event="propose_next",
        request="propose",
        body={
            "objective": "continue",
            "acceptance": ["evidence"],
            "mode": mode,
            **({"participants": ["c:1"]} if mode == "single" else {}),
        },
    )
    await finish(h, c)
    h.host.results["recruit"] = {"participants": ["c:1"]}
    await h.dsl.worker.drive(c.id, h.actor)
    assert [p["bot"] for k, _, p, _ in h.host.calls if k == "dispatch"] == [
        "b:1",
        "c:1",
    ]
    assert all("target_bot" not in p for _, _, p, _ in h.host.calls[1:])
    assert sum(k == "recruit" for k, *_ in h.host.calls) == (2 if mode == "open" else 1)


async def test_no_target_uses_unmodified_recruitment(duty):
    c = await create(duty, replace(INTENT, selector=None))
    duty.host.results["recruit"] = {"participants": ["a:1"]}
    await duty.dsl.worker.drive(c.id, duty.actor)
    assert "target_bot" not in duty.host.calls[0][2]
    assert duty.host.calls[-1][2]["bot"] == "a:1"


async def test_rejected_recruitment_and_unknown_recovery_cannot_change_target(duty):
    h = duty
    c = await create(h)
    h.host.results["recruit"] = {"participants": ["c:1"]}
    with pytest.raises(Invalid, match="frozen target"):
        await h.dsl.worker.drive(c.id, h.actor)
    op_id = h.host.calls[0][1]
    h.host.results["reconcile"] = {
        "resolved": True,
        "result": {"participants": ["a:1"]},
    }
    with pytest.raises(Invalid, match="frozen target"):
        await h.dsl.worker.drive(c.id, h.actor)
    assert not h.storage.read(c.id, h.actor).dispatches
    h.host.results["reconcile"]["result"] = {"participants": ["b:1"]}
    await h.dsl.worker.drive(c.id, h.actor)
    assert [k for k, *_ in h.host.calls] == [
        "recruit",
        "reconcile",
        "reconcile",
        "dispatch",
    ]
    assert all(key == op_id for _, key, *_ in h.host.calls[:3])
    assert h.host.calls[-1][2]["bot"] == "b:1"


@pytest.mark.parametrize("after_recruit", [True, False])
async def test_revocation_before_recruit_or_dispatch_never_reassigns(
    duty, after_recruit
):
    h = duty
    c = await create(h)
    if after_recruit:
        h.host.results["recruit"] = {"participants": ["b:1"]}
        await h.dsl.worker.drive(c.id, h.actor, limit=1)
    h.duty.scope = CandidateScope("allowlist", ("c:1",))
    with pytest.raises(Invalid, match="outside"):
        await h.dsl.worker.drive(c.id, h.actor)
    assert [k for k, *_ in h.host.calls] == (["recruit"] if after_recruit else [])


async def test_production_task_uses_frozen_full_identity(production):
    h = production
    target = "bot-b:entity-bot-b"
    h.candidate_hook.scope = CandidateScope(
        "allowlist", ("bot-a:entity-bot-a", target, "bot-c:entity-bot-c")
    )
    h.candidate_hook.resolve_target = lambda ref, selector, scope: selector["bot_id"]
    h.dsl.candidate_scopes.hooks[BINDING.hook] = h.candidate_hook
    c = await create(h, replace(INTENT, selector={"bot_id": target}))
    await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    assert [s["assignee_uuid"] for s in state.stages] == [target]
    assert len(h.providers.sent) == 1
    h.discovery.search_by_keyword.assert_not_called()


async def test_sender_target_rejected_before_persisting_receipt(production):
    h = production
    sender = "sender:entity-sender"
    other = "bot-b:entity-bot-b"
    h.candidate_hook.scope = CandidateScope("allowlist", (other, sender))
    h.candidate_hook.resolve_target = lambda ref, selector, scope: selector["bot_id"]
    h.dsl.candidate_scopes.hooks[BINDING.hook] = h.candidate_hook
    with pytest.raises(Invalid, match="sender"):
        await create(h, replace(INTENT, selector={"bot_id": sender}))
    # Reuse the request ID with a valid target: denied requests must leave no receipt.
    await create(h, replace(INTENT, selector={"bot_id": other}))
    assert not h.providers.sent


async def test_production_target_replay_and_no_fallback(production):
    h = production
    c = await h.dsl.create_collet(None, "goal", OPTIONS)
    payload = {
        "candidate_scope": CandidateScope(
            "allowlist", ("bot-a", "bot-b", "sender")
        ).to_dict(),
        "min_participants": 1,
        "max_participants": 1,
        "objective": "goal",
        "collet_id": c.id,
        "target_bot": "bot-b",
    }
    h.candidates.eligible = Mock(return_value=["bot-a", "bot-b", "sender"])
    for target in ("sender", "bot-c"):
        with pytest.raises(CollaborationHostNotReady, match="not eligible"):
            await h.host.execute(
                "recruit", "bad-" + target, dict(payload, target_bot=target), h.actor
            )
    h.candidates.eligible.return_value = ["bot-a"]
    with pytest.raises(CollaborationHostNotReady, match="not eligible"):
        await h.host.execute("recruit", "unavailable", payload, h.actor)
    h.candidates.eligible.return_value = ["bot-a", "bot-b"]
    assert await h.host.execute("recruit", "abc", payload, h.actor) == {
        "participants": ["bot-b"]
    }
    h.candidates.eligible.side_effect = AssertionError("replay must not reselect")
    assert await h.host.execute("recruit", "abc", payload, h.actor) == {
        "participants": ["bot-b"]
    }
    with pytest.raises(Invalid, match="mismatch"):
        await h.host.execute(
            "recruit", "abc", dict(payload, target_bot="bot-a"), h.actor
        )
