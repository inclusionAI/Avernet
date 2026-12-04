"""Capture at the real existing handoff commit, not at runtime activation."""

from functools import partial

import pytest
from sqlalchemy import event, select

from agentclaw.community.core.repository.implementations.bot.knowledge_effects import (
    QueuedBotKnowledgePersistenceEffects,
)
from agentclaw.community.core.repository.implementations.bot.owner_handoff import (
    OwnerHandoffRepository,
)
from agentclaw.community.core.spaces.models import SpaceRole
from agentclaw.community.core.task_queue.repository.models import TaskQueueModel
from agentclaw.community.core.ports.bot_knowledge_lifecycle import (
    TASK_TYPE,
    BotKnowledgeChangeKind,
    BotKnowledgeTransition,
)
from agentclaw.community.plugin_api.models import BotModel
from tests.community.core.bot_management import test_owner_handoff as fixtures
from tests.community.core.bot_management.test_owner_handoff import (
    begin,
    drain,
    world as world,
)
from tests.community.core.bot_management.test_resource_handoff import (
    persisted as persisted,
)


@pytest.fixture(autouse=True)
def capture_handoff_construction(monkeypatch):
    # Keep the existing real repository/service/provider graph, changing only
    # the explicit capture dependency selected at construction.
    monkeypatch.setattr(
        fixtures,
        "OwnerHandoffRepository",
        partial(
            OwnerHandoffRepository,
            knowledge_effects=QueuedBotKnowledgePersistenceEffects(app="handoff-test"),
        ),
    )


def events(world):
    with world.db.orm_session() as session:
        rows = session.scalars(
            select(TaskQueueModel)
            .where(TaskQueueModel.task_type == TASK_TYPE)
            .order_by(TaskQueueModel.id)
        ).all()
        return [
            BotKnowledgeTransition.from_payload(row.to_record().payload) for row in rows
        ]


def assign(world, space_id):
    with world.db.orm_session() as session:
        session.get(BotModel, world.bot["id"]).space_id = space_id


def team(world):
    with world.spaces_repo.create_team_transaction(
        name="Team", creator_id="A", creator_user_name=None, env="dev"
    ) as space:
        pk = space.id
    world.spaces_repo.add_member(
        space_id=pk, user_id="B", role=SpaceRole.MEMBER, creator_id="A", env="dev"
    )
    assign(world, pk)
    return pk


def test_same_space_owner_commit_captures_once_without_reentry(world):
    pk = team(world)
    operation = begin(world)
    assert events(world) == []
    drain(world, operation)
    assert begin(world) == operation
    (change,) = events(world)
    assert change.kind == BotKnowledgeChangeKind.OWNER_HANDOFF
    assert (change.before.owner_id, change.after.owner_id) == ("A", "B")
    assert change.before.space_id == change.after.space_id == pk
    assert change.before.entity_id == change.after.entity_id == "A"


def test_personal_handoff_captures_old_and_new_space_and_owner(world):
    source = world.spaces.initialize_personal(user_id="A", create_sc_team=False)[0]
    assign(world, source.id)
    operation = begin(world)
    drain(world, operation)
    (change,) = events(world)
    assert change.kind == BotKnowledgeChangeKind.MOVE
    target = world.spaces_repo.get_personal_space(user_id="B", env="dev")
    assert (change.before.space_id, change.after.space_id) == (source.id, target.id)
    assert (change.before.owner_id, change.after.owner_id) == ("A", "B")


def test_failed_capture_rolls_back_owner_space_unfreeze_and_terminal_phase(world):
    pk = team(world)
    operation = begin(world)
    for _ in range(5):
        world.service().step(operation)
    assert world.repo.get(operation)["phase"] == "COMMITTING_OWNER"

    def fail(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO AC_TASK_QUEUE"):
            raise RuntimeError("injected capture failure")

    event.listen(world.db.engine, "before_cursor_execute", fail)
    try:
        assert not world.service().step(operation)
    finally:
        event.remove(world.db.engine, "before_cursor_execute", fail)
    bot = world.bots.get_by_pk(world.bot["id"])
    assert (bot["owner_id"], bot["space_id"]) == ("A", pk)
    assert bot["ext"]["owner_handoff"] == operation
    assert world.repo.get(operation)["phase"] == "COMMITTING_OWNER"
    assert events(world) == []
    drain(world, operation)
    assert len(events(world)) == 1
