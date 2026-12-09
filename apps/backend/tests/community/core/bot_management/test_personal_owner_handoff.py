"""Personal Bots use the existing durable transfer without moving resources."""

from unittest.mock import Mock

import pytest

from agentclaw.community.core.bot_management.bcn_identity import bcn_bot_reference
from agentclaw.community.core.bot_management.owner_handoff.contracts import HandoffError
from agentclaw.community.core.bot_management.owner_handoff.guard import (
    assert_bot_mutable,
)
from agentclaw.community.plugin_api.models import BotModel
from tests.community.core.bot_management import test_owner_handoff as handoff_support
from tests.community.core.bot_management.test_owner_handoff import begin, drain
from tests.community.core.bot_management.test_resource_handoff import persisted  # noqa: F401


world = handoff_support.world


@pytest.fixture
def personal(world):
    with world.db.orm_session() as db:
        db.get(BotModel, world.bot["id"]).bot_type = "personal"
    world.passport.bot_type = "personal"
    return world


@pytest.mark.parametrize(
    "engine",
    [
        "moltis",
        "openclaw",
        "hermes",
        "deepseek_harness",
        "aicoding",
        "claude_code",
        "teclaw",
    ],
)
def test_personal_transfer_reuses_credentials_and_preserves_identity(personal, engine):
    w = personal
    with w.db.orm_session() as db:
        db.get(BotModel, w.bot["id"]).active_engine = engine
    op = begin(w)
    with pytest.raises(HandoffError, match="IN_PROGRESS"):
        assert_bot_mutable(w.bots.get_by_pk(w.bot["id"]))
    drain(w, op)
    bot = w.bots.get_by_pk(w.bot["id"])
    assert (
        bot["owner_id"],
        bot["entity_id"],
        bot["binding_id"],
        bot["active_engine"],
    ) == ("B", "A", w.bot["binding_id"], engine)
    assert bcn_bot_reference(bot) == "service:A"
    assert w.passport.issues[0]["bot_type"] == "personal"
    assert w.passport.issues[0]["execution_workno"] == "B"
    assert (
        len(w.passport.issues) == len(w.runtime.calls) == len(w.passport.retired) == 1
    )
    assert w.runtime.calls[0]["user_id"] == "A"
    assert_bot_mutable(bot)
    assert begin(w) == op


def test_personal_moves_personal_space_and_can_transfer_again(personal):
    w = personal
    source = w.spaces.initialize_personal(user_id="A", create_sc_team=False)[0]
    with w.db.orm_session() as db:
        db.get(BotModel, w.bot["id"]).space_id = source.id
    drain(w, begin(w))
    target = w.spaces_repo.get_personal_space(user_id="B", env="dev")
    assert w.bots.get_by_pk(w.bot["id"])["space_id"] == target.id
    w.passport.target_owner, w.passport.next_credential_id = "C", "next-generation"
    row = w.service().create(
        bot_pk=w.bot["id"], actor_id="B", new_owner_id="C", request_key="next-owner"
    )
    drain(w, row["operation_id"])
    bot = w.bots.get_by_pk(w.bot["id"])
    assert (bot["owner_id"], bot["entity_id"], bcn_bot_reference(bot)) == (
        "C",
        "A",
        "service:A",
    )
    assert (
        bot["space_id"] == w.spaces_repo.get_personal_space(user_id="C", env="dev").id
    )
    w.space_client.create_team.assert_not_called()


def test_personal_preflight_only_reads_its_own_binding(personal, monkeypatch):
    w = personal
    forbidden = Mock(
        side_effect=AssertionError("personal has no publications or caller targets")
    )
    monkeypatch.setattr(w.publishes, "get_by_publish_bot_id", forbidden)
    monkeypatch.setattr(w.devices, "list_active_caller_instance_bindings", forbidden)
    assert w.repo.get(begin(w))["phase"] == "QUEUED"
    forbidden.assert_not_called()


@pytest.mark.parametrize(
    "field,value,error",
    [
        ("binding_id", None, "HANDOFF_RUNTIME_TARGET_REQUIRED"),
        ("entity_id", "", "INVALID_OWNER_HANDOFF"),
    ],
)
def test_incomplete_personal_fails_before_freezing(personal, field, value, error):
    w = personal
    with w.db.orm_session() as db:
        setattr(db.get(BotModel, w.bot["id"]), field, value)
    with pytest.raises(HandoffError, match=error):
        begin(w)
    assert not w.repo.recoverable()
    assert_bot_mutable(w.bots.get_by_pk(w.bot["id"]))
    assert not w.passport.issues


@pytest.mark.parametrize(
    "bot_type,bot_id",
    [("personal", "default"), ("desktop", "service"), (None, "service")],
)
def test_ineligible_types_remain_rejected(personal, bot_type, bot_id):
    w = personal
    with w.db.orm_session() as db:
        bot = db.get(BotModel, w.bot["id"])
        bot.bot_type, bot.bot_id = bot_type, bot_id
    with pytest.raises(HandoffError, match="SERVICE_BOT_REQUIRED"):
        begin(w)
    with pytest.raises(HandoffError, match="SERVICE_BOT_REQUIRED"):
        w.repo.begin(
            bot_pk=w.bot["id"],
            actor_id="A",
            new_owner_id="B",
            new_owner_name="B",
            request_key="direct",
            administrators=frozenset(),
        )
    assert not w.repo.recoverable()
