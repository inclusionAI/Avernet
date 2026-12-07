"""Owner handoff admission and a competing approval cannot interleave on SQLite."""

import asyncio

import pytest
from sqlalchemy.exc import OperationalError

from agentclaw.community.core.bot_collaborator.models import BotCollabLockModel
from agentclaw.community.core.bot_management.owner_handoff.contracts import HandoffError
from agentclaw.community.core.bot_management.owner_handoff.guard import (
    assert_bot_mutable,
)
from agentclaw.community.core.bot_management.owner_handoff.models import (
    OwnerHandoffModel,
)
from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
from agentclaw.community.core.repository.implementations.bot.owner_handoff import (
    OwnerHandoffRepository,
)
from agentclaw.community.core.work_orders.repository.models import WorkOrderModel
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.plugins.community.sqlite_database import (
    CommunitySqliteDatabase,
)


@pytest.fixture
def admission(tmp_path, monkeypatch):
    monkeypatch.setenv("SERVER_ENV", "dev")
    # Disjoint engines give independent connections; fail on contention without sleeps.
    url = f"sqlite:///{tmp_path / 'handoff.db'}?timeout=0"
    handoff_db = CommunitySqliteDatabase(url)
    intake_db = CommunitySqliteDatabase(url)
    try:
        asyncio.run(handoff_db.bootstrap())
        repo = OwnerHandoffRepository(handoff_db)
        bot = BotRepository(handoff_db).insert(
            {
                "bot_id": "service",
                "entity_id": "owner",
                "entity_type": "staff",
                "owner_id": "owner",
                "creator_id": "owner",
                "bot_type": "service",
                "active_engine": "moltis",
                "status": "ACTIVE",
            }
        )
        yield repo, intake_db, bot["id"]
    finally:
        handoff_db._engine.dispose()
        intake_db._engine.dispose()


def _begin(repo, bot_pk):
    return repo.begin(
        bot_pk=bot_pk,
        actor_id="owner",
        new_owner_id="next-owner",
        new_owner_name="Next Owner",
        request_key="test-handoff",
        administrators=(),
    )


def _write_pending_approval(session, bot_pk):
    # Model the guarded writer's local DB work, not BCS notification delivery.
    bot = session.get(BotModel, bot_pk)
    assert_bot_mutable({"ext": bot.ext})
    session.add(
        WorkOrderModel(
            work_order_no="friend-approval",
            biz_type="BOT_FRIEND",
            biz_id="opaque-request-id",
            applicant_user_id="applicant",
            reviewer_user_id=bot.owner_id,
            status="PENDING",
            env="dev",
        )
    )
    session.flush()


def test_handoff_wins_and_competing_approval_cannot_write_after_precheck(
    admission, monkeypatch
):
    repo, intake_db, bot_pk = admission
    check_orders = repo._assert_orders

    def check_then_attempt_intake(session, bot):
        check_orders(session, bot)
        # Without a writer reservation this second connection can commit an
        # approval after the precheck, before the handoff writes its freeze.
        with pytest.raises(OperationalError, match="database is locked"):
            with intake_db.transactional_orm_session() as intake:
                _write_pending_approval(intake, bot_pk)

    monkeypatch.setattr(repo, "_assert_orders", check_then_attempt_intake)
    operation = _begin(repo, bot_pk)
    assert operation["phase"] == "QUEUED"
    with pytest.raises(HandoffError, match="BOT_OWNER_HANDOFF_IN_PROGRESS"):
        with intake_db.transactional_orm_session() as intake:
            _write_pending_approval(intake, bot_pk)
    with intake_db.orm_session() as session:
        assert session.query(WorkOrderModel).count() == 0
        assert (
            session.query(OwnerHandoffModel).one().operation_id
            == operation["operation_id"]
        )
        assert session.query(BotCollabLockModel).count() == 1


def test_approval_wins_and_handoff_cannot_freeze_bot(admission):
    repo, intake_db, bot_pk = admission
    with intake_db.transactional_orm_session() as intake:
        _write_pending_approval(intake, bot_pk)
        with pytest.raises(OperationalError, match="database is locked"):
            _begin(repo, bot_pk)

    with pytest.raises(HandoffError, match="BOT_APPROVAL_PENDING"):
        _begin(repo, bot_pk)
    with intake_db.orm_session() as session:
        bot = session.get(BotModel, bot_pk)
        assert_bot_mutable({"ext": bot.ext})
        assert bot.owner_id == "owner"
        assert session.query(WorkOrderModel).one().status == "PENDING"
        assert session.query(OwnerHandoffModel).count() == 0
        assert session.query(BotCollabLockModel).count() == 0
