"""Existing queue retries restart a stateless handler; no command/progress ledger."""

import pytest

from agentclaw.community.core.knowledge_management.automation.tasks import (
    KnowledgePolicyFillHandler,
)
from agentclaw.community.core.task_queue.types import Complete, Retry
from agentclaw.community.plugin_api.models import CommonConfig
from tests.community.knowledge_management.test_auto_authorization import (
    system as system,
    create,
    enable,
    fill,
    fill_payload,
    transitions,
    drain,
    grant,
)


def test_lost_reply_retries_from_start_without_duplicate_write(system):
    s = system
    create(s, captured=False)
    value = enable(s)
    s.gateway.lose_reply = True
    handler = KnowledgePolicyFillHandler(s.executor, environment="dev", app="test-auto")
    payload = fill_payload(s, value)
    assert isinstance(handler.handle(payload), Retry)
    assert isinstance(handler.handle(payload), Complete)
    assert len(s.gateway.calls) == 1
    with s.db.orm_session() as session:
        assert session.query(CommonConfig).count() == 1


def test_partial_fill_restarts_and_off_stops_remaining(system):
    s = system
    for i in range(25):
        create(s, name=f"b-{i}", captured=False)
    value = enable(s)
    original = s.gateway.set_grant

    def fail(**kwargs):
        if len(s.gateway.calls) == 3:
            raise TimeoutError("provider temporarily unavailable")
        return original(**kwargs)

    s.gateway.set_grant = fail
    with pytest.raises(TimeoutError):
        fill(s, value)
    assert len(s.gateway.calls) == 3
    enable(s, enabled=False, revision=1, op="off")
    s.gateway.set_grant = original
    fill(s, value)
    assert len(s.gateway.calls) == 3


def test_manual_lost_reply_does_not_block_exit(system):
    s = system
    create(s)
    grant(s, "kb-a")
    s.bots.update_space_by_owner(bot_id="bot", owner_id="owner", space_id=2)
    drain(s, transitions(s)[-1])
    assert not s.gateway.values[("kb-a", "bot", "owner")]["granted"]


def test_personal_legacy_null_is_resolved_without_projection(system):
    from agentclaw.community.core.spaces.repository.models import SpaceModel

    s = system
    with s.db.orm_session() as session:
        row = session.get(SpaceModel, 1)
        row.space_type, row.personal_owner_id = "PERSONAL", "owner"
    enable(s)
    create(s, space_id=None)
    drain(s, transitions(s)[-1])
    assert s.gateway.values[("kb-a", "bot", "owner")]["granted"]


def test_null_space_owner_handoff_uses_each_owners_personal_space(system):
    from dataclasses import replace
    from agentclaw.community.core.spaces.repository.models import SpaceModel
    from agentclaw.community.plugin_api.models import BotModel

    s = system
    with s.db.orm_session() as session:
        for pk, owner in [(1, "owner"), (2, "new-owner")]:
            row = session.get(SpaceModel, pk)
            row.space_type, row.personal_owner_id = "PERSONAL", owner
    enable(s, kb="kb-b", space=2)
    bot = create(s, space_id=None)
    original = transitions(s)[0]
    grant(s, "kb-a")
    with s.db.orm_session() as session:
        session.get(BotModel, bot["id"]).owner_id = "new-owner"
    change = replace(
        original,
        before=original.after,
        after=replace(original.after, owner_id="new-owner"),
    )
    drain(s, change)
    assert not s.gateway.states(kb_id="kb-a", identities=[("bot", "owner")])[0][
        "granted"
    ]
    assert s.gateway.states(kb_id="kb-b", identities=[("bot", "new-owner")])[0][
        "granted"
    ]
    assert s.repo.current_bot(bot["id"])["space_id"] is None


def test_fill_reuses_candidate_primary_keys_without_display_rescan(system):
    from unittest.mock import patch

    s = system
    for n in range(45):
        create(s, name=f"b-{n}", captured=False)
    public = s.source.candidates(1, cursor=0, limit=20, keyword="")
    assert all("bot_pk" not in item for item in public["items"])
    value = enable(s)
    with patch.object(
        s.source, "display", side_effect=AssertionError("redundant scan")
    ):
        fill(s, value)
    assert len(s.gateway.calls) == 45


def test_personal_space_normalization_preserves_manual_revocation(system):
    from agentclaw.community.core.spaces.repository.models import SpaceModel

    s = system
    with s.db.orm_session() as session:
        row = session.get(SpaceModel, 1)
        row.space_type, row.personal_owner_id = "PERSONAL", "owner"
    enable(s)
    create(s, space_id=None)
    drain(s, transitions(s)[-1])
    grant(s, "kb-a", granted=False)
    before = transitions(s)
    calls = len(s.gateway.calls)

    updated = s.bots.update_space_by_owner(
        bot_id="bot", owner_id="owner", space_id=1
    )

    assert updated["space_id"] == 1
    assert transitions(s) == before
    assert len(s.gateway.calls) == calls
    assert not s.gateway.values[("kb-a", "bot", "owner")]["granted"]


@pytest.mark.parametrize(
    "failure_at,raw_write_error",
    [("owner", False), ("states", False), ("set_grant", True)],
)
def test_deleted_library_does_not_block_other_entry_grants(
    system, failure_at, raw_write_error
):
    from agentclaw.community.kernel.knowledge_management import KnowledgeManagementError

    s = system
    enable(s, kb="kb-deleted", op="deleted")
    enable(s, kb="kb-healthy", op="healthy")
    deleted, healthy = [
        row["kb_id"] for row in s.repo.policies(1, cursor="", limit=20)["items"]
    ]
    original = getattr(s.gateway, failure_at)

    def fail_deleted(**kwargs):
        if kwargs["kb_id"] == deleted:
            if raw_write_error:
                from agentclaw.community.kernel.knowledge import KnowledgeError

                raise KnowledgeError("KNOWLEDGE_REMOTE_REJECTED", 404)
            raise KnowledgeManagementError("KNOWLEDGE_REMOTE_NOT_FOUND")
        return original(**kwargs)

    setattr(s.gateway, failure_at, fail_deleted)
    create(s)
    drain(s, transitions(s)[-1])
    assert s.gateway.values[(healthy, "bot", "owner")]["granted"]
    assert (deleted, "bot", "owner") not in s.gateway.values


@pytest.mark.parametrize(
    "error_code", ["KNOWLEDGE_REMOTE_ACCESS_DENIED", "KNOWLEDGE_REMOTE_CONFLICT"]
)
def test_entry_does_not_swallow_other_provider_errors(system, error_code):
    from agentclaw.community.kernel.knowledge_management import KnowledgeManagementError

    s = system
    enable(s)
    create(s)

    def fail(**kwargs):
        raise KnowledgeManagementError(error_code)

    s.gateway.owner = fail
    with pytest.raises(KnowledgeManagementError, match=error_code):
        drain(s, transitions(s)[-1])



def test_already_queued_personal_normalization_has_no_authorization_effect(system):
    from dataclasses import replace
    from agentclaw.community.core.spaces.repository.models import SpaceModel

    s = system
    with s.db.orm_session() as session:
        row = session.get(SpaceModel, 1)
        row.space_type, row.personal_owner_id = "PERSONAL", "owner"
    enable(s)
    create(s, space_id=None)
    original = transitions(s)[-1]
    grant(s, "kb-a", granted=False)
    s.bots.update_space_by_owner(bot_id="bot", owner_id="owner", space_id=1)
    change = replace(
        original, before=original.after, after=replace(original.after, space_id=1)
    )
    calls = len(s.gateway.calls)
    drain(s, change)
    assert len(s.gateway.calls) == calls
    assert not s.gateway.values[("kb-a", "bot", "owner")]["granted"]


@pytest.mark.parametrize("status", [403, 409, 503])
def test_entry_does_not_swallow_raw_provider_write_errors(system, status):
    from agentclaw.community.kernel.knowledge import KnowledgeError

    s = system
    enable(s)
    create(s)

    def fail(**kwargs):
        raise KnowledgeError("KNOWLEDGE_REMOTE_REJECTED", status)

    s.gateway.set_grant = fail
    with pytest.raises(KnowledgeError):
        drain(s, transitions(s)[-1])
