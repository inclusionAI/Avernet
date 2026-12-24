"""Real source/config/queue transactions with an explicitly controlled provider."""

from types import SimpleNamespace

import pytest
from sqlalchemy import event, select

from agentclaw.community.core.base import Base
from agentclaw.community.core.knowledge_management.automation.executor import (
    KnowledgeAutomationExecutor,
)
from agentclaw.community.core.knowledge_management.automation.types import (
    POLICY_TASK,
)
from agentclaw.community.core.knowledge_management.repository.source import (
    KnowledgeSourceRepository,
)
from agentclaw.community.core.ports.bot_knowledge_lifecycle import (
    BotKnowledgeTransition,
)
from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
from agentclaw.community.core.repository.implementations.bot.knowledge_effects import (
    QueuedBotKnowledgePersistenceEffects,
)
from agentclaw.community.core.repository.implementations.config.knowledge_automation import (
    SqlKnowledgeAutomationRepository,
)
from agentclaw.community.core.spaces.repository.models import (
    SpaceModel,
    SpaceMemberModel,
)
from agentclaw.community.core.task_queue.repository.models import TaskQueueModel
from agentclaw.community.kernel.knowledge_management import KnowledgeManagementError
from agentclaw.community.plugin_api.models import BotModel, CommonConfig
from agentclaw.community.plugins.community.sqlite_database import (
    CommunitySqliteDatabase,
)
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope


class ControlledGrants:
    def __init__(self):
        self.values, self.calls = {}, []
        self.catalogs = {1: ["kb-a", "kb-off"], 2: ["kb-b"]}
        self.lose_reply = False
        self.missing_spaces = set()

    def catalog(self, *, space_id, cursor, limit):
        if space_id in self.missing_spaces:
            raise KnowledgeManagementError("KNOWLEDGE_REMOTE_NOT_FOUND")
        keys = [key for key in self.catalogs[space_id] if key > cursor]
        return {
            "items": [
                {"kb_id": key, "owner_id": self.owner(space_id=space_id, kb_id=key)}
                for key in keys[:limit]
            ],
            "next_cursor": keys[limit - 1] if len(keys) > limit else None,
        }

    def owner(self, *, space_id, kb_id):
        return "kb-owner"

    def states(self, *, kb_id, identities, **kwargs):
        return [
            {
                "bot_id": bot,
                "owner_id": owner,
                **self.values.get(
                    (kb_id, bot, owner), {"granted": False, "revision": 0}
                ),
            }
            for bot, owner in identities
        ]

    def grant_states(self, *, kb_id, identities, **kwargs):
        return {"items": self.states(kb_id=kb_id, identities=identities)}

    def set_grant(
        self, *, kb_id, bot_id, owner_id, granted, expected_revision, **kwargs
    ):
        key = kb_id, bot_id, owner_id
        old = self.values.get(key, {"revision": 0, "granted": False})
        if old["revision"] != expected_revision:
            raise KnowledgeManagementError("KNOWLEDGE_REMOTE_CONFLICT")
        value = {
            "revision": old["revision"]
            + int(old["revision"] == 0 or old["granted"] != granted),
            "granted": granted,
        }
        self.values[key] = value
        self.calls.append((key, granted, expected_revision))
        if self.lose_reply:
            self.lose_reply = False
            raise TimeoutError("controlled lost response")
        return {"bot_id": bot_id, "owner_id": owner_id, **value}


@pytest.fixture
def system(tmp_path, monkeypatch):
    monkeypatch.setenv("SERVER_ENV", "dev")
    db = CommunitySqliteDatabase(
        f"sqlite:///{tmp_path / 'automation.db'}", create_schema=False
    )
    with avernet_tenant_scope("automation-test"):
        Base.metadata.create_all(
            db._engine,
            tables=[
                t.__table__
                for t in (
                    BotModel,
                    SpaceModel,
                    SpaceMemberModel,
                    TaskQueueModel,
                    CommonConfig,
                )
            ],
        )
        with db.orm_session() as session:
            for pk in (1, 2):
                session.add(
                    SpaceModel(
                        id=pk,
                        space_code=f"s-{pk}",
                        space_type="TEAM",
                        name="Space",
                        env="dev",
                        created_by="owner",
                        updated_by="owner",
                    )
                )
        repo = SqlKnowledgeAutomationRepository(db, env="dev", app="test-auto")
        bots = BotRepository(
            db,
            QueuedBotKnowledgePersistenceEffects(app="test-auto"),
        )
        gateway = ControlledGrants()
        source = KnowledgeSourceRepository(db, "dev", "automation-test")
        executor = KnowledgeAutomationExecutor(repo, gateway, source)
        yield SimpleNamespace(
            db=db,
            repo=repo,
            bots=bots,
            gateway=gateway,
            executor=executor,
            source=source,
        )
    db._engine.dispose()


def create(s, *, name="bot", space_id=1, captured=True):
    repository = s.bots if captured else BotRepository(s.db)
    return repository.insert(
        {
            "bot_id": name,
            "entity_id": f"entity-{name}",
            "entity_type": "staff",
            "owner_id": "owner",
            "creator_id": "owner",
            "space_id": space_id,
            "env": "dev",
        }
    )


def enable(s, kb="kb-a", space=1, revision=0, enabled=True, op="op"):
    return s.repo.set_policy(
        space,
        kb,
        enabled=enabled,
        expected_revision=revision,
        operation_id=op,
        actor_id="creator",
    )


def transitions(s):
    with s.db.orm_session() as session:
        rows = session.scalars(
            select(TaskQueueModel)
            .where(TaskQueueModel.task_type != POLICY_TASK)
            .order_by(TaskQueueModel.id)
        ).all()
        return [
            BotKnowledgeTransition.from_payload(row.to_record().payload) for row in rows
        ]


def drain(s, transition):
    s.executor.apply(transition)


def fill_payload(s, value):
    with s.db.orm_session() as session:
        return session.get(TaskQueueModel, value["task_id"]).to_record().payload


def fill(s, value):
    s.executor.fill(fill_payload(s, value))


def grant(s, kb, *, name="bot", owner="owner", granted=True):
    state = s.gateway.states(kb_id=kb, identities=[(name, owner)])[0]
    return s.gateway.set_grant(
        kb_id=kb,
        bot_id=name,
        owner_id=owner,
        granted=granted,
        expected_revision=state["revision"],
    )


def test_default_off_has_no_config_rows(system):
    assert system.repo.policy(1, "kb-a")["enabled"] is False
    with system.db.orm_session() as session:
        assert session.query(CommonConfig).count() == 0


def test_switch_cas_atomic_task_and_off_keeps_grants(system):
    s = system
    value = enable(s)
    assert enable(s) == value
    with pytest.raises(KnowledgeManagementError, match="POLICY_CONFLICT"):
        enable(s, op="stale")
    grant(s, "kb-a")
    enable(s, enabled=False, revision=1, op="off")
    fill(s, value)
    assert s.gateway.values[("kb-a", "bot", "owner")]["granted"]
    with s.db.orm_session() as session:
        assert (
            session.query(CommonConfig).count() == 1
        )  # switch only, no execution ledger


def test_policy_and_task_roll_back_together(system):
    def fail(_conn, _cursor, statement, *_args):
        if statement.startswith("INSERT INTO ac_task_queue"):
            raise RuntimeError("queue failure")

    event.listen(system.db._engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError, match="queue failure"):
            enable(system)
    finally:
        event.remove(system.db._engine, "before_cursor_execute", fail)
    assert not system.repo.policy(1, "kb-a")["enabled"]


def test_fill_pages_reenable_restores_revoked_grants_and_retries_skip_true(system):
    s = system
    for i in range(45):
        create(s, name=f"b-{i}", captured=False)
    value = enable(s)
    fill(s, value)
    assert len(s.gateway.calls) == 45
    fill(s, value)
    assert len(s.gateway.calls) == 45

    for name in ("b-0", "b-21"):
        grant(s, "kb-a", name=name, granted=False)
    calls = len(s.gateway.calls)
    enable(s, enabled=False, revision=1, op="off")
    fill(s, value)  # An old task cannot override the closed switch.
    assert len(s.gateway.calls) == calls
    assert not s.gateway.values[("kb-a", "b-0", "owner")]["granted"]
    assert s.gateway.values[("kb-a", "b-1", "owner")]["granted"]

    reopened = enable(s, revision=2, op="on-again")
    fill(s, value)  # A stale ON revision cannot grant either.
    assert len(s.gateway.calls) == calls
    fill(s, reopened)
    assert len(s.gateway.calls) == calls + 2
    assert all(state["granted"] for state in s.gateway.values.values())
    fill(s, reopened)
    assert len(s.gateway.calls) == calls + 2
    with s.db.orm_session() as session:
        assert session.query(CommonConfig).count() == 1


@pytest.mark.parametrize("previous", [None, False, True])
def test_first_enable_grants_existing_bot_regardless_of_history(system, previous):
    s = system
    create(s, captured=False)
    if previous is not None:
        grant(s, "kb-a", granted=previous)
    calls = len(s.gateway.calls)
    fill(s, enable(s))
    state = s.gateway.values[("kb-a", "bot", "owner")]
    assert state["granted"] is True
    assert len(s.gateway.calls) == calls + (previous is not True)


def test_missing_old_space_catalog_does_not_block_new_space_grant(system):
    s = system
    enable(s)
    create(s, space_id=2)
    s.gateway.missing_spaces.add(2)

    s.bots.update_space_by_owner(bot_id="bot", owner_id="owner", space_id=1)
    drain(s, transitions(s)[-1])

    assert s.gateway.values[("kb-a", "bot", "owner")]["granted"]


def test_create_move_delete_revoke_off_library_and_reentry(system):
    s = system
    enable(s)
    create(s)
    drain(s, transitions(s)[-1])
    grant(s, "kb-off")
    s.bots.update_space_by_owner(bot_id="bot", owner_id="owner", space_id=2)
    drain(s, transitions(s)[-1])
    assert all(not v["granted"] for v in s.gateway.values.values())
    s.bots.update_space_by_owner(bot_id="bot", owner_id="owner", space_id=1)
    drain(s, transitions(s)[-1])
    assert s.gateway.values[("kb-a", "bot", "owner")]["granted"]
    s.bots.soft_delete_by_owner("bot", "owner")
    drain(s, transitions(s)[-1])
    assert not s.gateway.states(kb_id="kb-a", identities=[("bot", "owner")])[0][
        "granted"
    ]


def test_reverse_delivery_skips_stale_entry_and_exit_after_return(system):
    s = system
    enable(s)
    enable(s, kb="kb-b", space=2, op="b")
    create(s)
    s.bots.update_space_by_owner(bot_id="bot", owner_id="owner", space_id=2)
    s.bots.update_space_by_owner(bot_id="bot", owner_id="owner", space_id=1)
    for change in reversed(transitions(s)):
        drain(s, change)
    assert s.gateway.values[("kb-a", "bot", "owner")]["granted"]
    assert not s.gateway.states(kb_id="kb-b", identities=[("bot", "owner")])[0][
        "granted"
    ]


def test_no_policy_rows_written_by_bot_tasks(system):
    create(system)
    drain(system, transitions(system)[0])
    with system.db.orm_session() as session:
        assert session.query(CommonConfig).count() == 0


@pytest.mark.parametrize("choice", [True, False, None])
def test_owner_carryover_and_retry_without_snapshot(system, choice):
    from dataclasses import replace
    from agentclaw.community.plugin_api.models import BotModel

    s = system
    bot = create(s)
    original = transitions(s)[0]
    if choice is not None:
        grant(s, "kb-a", granted=choice)
    with s.db.orm_session() as session:
        session.get(BotModel, bot["id"]).owner_id = "new-owner"
    handoff = replace(
        original,
        before=original.after,
        after=replace(original.after, owner_id="new-owner"),
    )
    drain(s, handoff)
    drain(s, handoff)
    state = s.gateway.states(kb_id="kb-a", identities=[("bot", "new-owner")])[0]
    assert state["granted"] == bool(choice)
    assert (state["revision"] > 0) == (choice is not None)
    assert not s.gateway.states(kb_id="kb-a", identities=[("bot", "owner")])[0][
        "granted"
    ]
