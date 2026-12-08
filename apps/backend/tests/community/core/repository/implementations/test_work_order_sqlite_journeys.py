"""Real joined services and file SQLite; only external boundaries are mocked."""


from agentclaw.community.core.repository.implementations.spaces.persistence_effects import NoKnowledgeSpacePersistenceEffects
import asyncio
from types import SimpleNamespace
from unittest.mock import create_autospec

import httpx
import pytest
import re

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from agentclaw.community.core.bot_collaborator.manager_sync.dispatcher import (
    DisabledBotManagerSync,
)
from agentclaw.community.core.bot_collaborator.services.member_management_capability import (
    MemberManagementCapabilityService,
)
from agentclaw.community.core.bot_collaborator.models import BotCollaboratorModel
from agentclaw.community.core.bot_management.owner_handoff.contracts import HandoffError
from agentclaw.community.core.repository.implementations.bot.owner_handoff import (
    OwnerHandoffRepository,
)
from agentclaw.community.core.bot_collaborator.protocols import (
    CollaboratorServiceProtocol,
)
from agentclaw.community.core.models.space_skill import SkillGrant
from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
from agentclaw.community.core.repository.implementations.bot.collaborator import (
    CollaboratorRepository,
)
from agentclaw.community.core.repository.implementations.spaces.space import (
    SpaceRepository,
)
from agentclaw.community.core.skill_center.services.skill_collaborator_approval_handler import (
    SkillCollaboratorApprovalHandler,
)
from agentclaw.community.core.skill_center.services.space_skill_editor_request_service import (
    SpaceSkillEditorRequestService,
)
from agentclaw.community.core.spaces.services.space_access_service import (
    SpaceAccessService,
)
from agentclaw.community.core.spaces.repository.models import SpaceMemberModel
from agentclaw.community.core.work_orders.callbacks import (
    WorkOrderCallbackCredential,
    WorkOrderDecisionCallbackDispatcher,
)
from agentclaw.community.core.work_orders.errors import (
    WorkOrderAlreadyProcessedError,
    WorkOrderCallbackError,
    WorkOrderLocalFinalizeError,
)
from agentclaw.community.core.work_orders.models import (
    NotificationCategory,
    WorkOrderApprovalMode,
    WorkOrderBizType,
    WorkOrderDecision,
    WorkOrderEventStatus,
    WorkOrderEventType,
    WorkOrderStatus,
)
from agentclaw.community.core.work_orders.repository.models import (
    WorkOrderModel,
    WorkOrderApproverModel,
    WorkOrderNotificationModel,
)
from agentclaw.community.core.work_orders.services.work_order_service import (
    WorkOrderService,
    WorkOrderNotificationService,
)
from agentclaw.community.plugin_api.http_client import HttpClient
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.plugin_api.staff_dept import StaffDeptPlugin, StaffProfileInfo
from agentclaw.community.plugins.community.sqlite_database import CommunitySqliteDatabase
from agentclaw.community.plugins.local import database
from tests.community.core.repository.implementations.test_skill_auto_approval_prerequisite import (
    _space_skill,
    _skill_editor_requests,
    _work_orders,
)


@pytest.fixture
def world(tmp_path, monkeypatch):
    database.reset_for_tests()
    path = tmp_path / "work-order-journey.sqlite"
    monkeypatch.setattr(database, "_DATABASE_URL", f"sqlite:///{path}")
    monkeypatch.setenv("ENV", "dev")
    db = database.SqliteDB()
    asyncio.run(db.bootstrap())
    space_id, skill_id = _space_skill(db)
    with db.orm_session() as session:
        bot = BotModel(
            bot_id="journey-bot",
            bot_name="Journey",
            entity_id="owner-1",
            entity_type="user",
            creator_id="owner-1",
            owner_id="owner-1",
            status="ACTIVE",
            bot_type="service",
            space_id=space_id,
            env="dev",
        )
        session.add(bot)
        session.flush()
        bot_pk = bot.id
    repo = _work_orders(db)
    skills = _skill_editor_requests(db)
    spaces = SpaceRepository(db, NoKnowledgeSpacePersistenceEffects())
    staff = create_autospec(StaffDeptPlugin, instance=True)
    staff.get_profile_by_work_no.return_value = StaffProfileInfo(
        work_no="applicant-1", nick_name="Applicant"
    )
    http = create_autospec(HttpClient, instance=True)
    http.post.return_value = httpx.Response(
        200, json={"code": 20000}, request=httpx.Request("POST", "https://bcn.invalid/")
    )
    downstream = create_autospec(CollaboratorServiceProtocol, instance=True)
    handler = SkillCollaboratorApprovalHandler(skills, lambda: "dev")
    service = WorkOrderService(
        repo,
        spaces,
        SpaceAccessService(spaces),
        WorkOrderNotificationService(repo),
        BotRepository(db),
        CollaboratorRepository(db),
        downstream,
        create_autospec(MemberManagementCapabilityService, instance=True),
        staff,
        handler,
        WorkOrderDecisionCallbackDispatcher(http, resign_principal=lambda value: value),
        DisabledBotManagerSync(),
    )
    entry = SpaceSkillEditorRequestService(repo, skills, service, staff, lambda: "dev")
    yield SimpleNamespace(
        db=db,
        path=path,
        repo=repo,
        service=service,
        entry=entry,
        space_id=space_id,
        skill_id=skill_id,
        bot_pk=bot_pk,
        http=http,
        downstream=downstream,
        handler=handler,
    )
    database.reset_for_tests()


def snapshot(w, order_id):
    with w.db.orm_session() as session:
        order = session.get(WorkOrderModel, order_id)
        result = {
            "status": order.status,
            "reviewer": order.reviewer_user_id,
            "approvers": session.query(WorkOrderApproverModel)
            .filter_by(work_order_id=order_id)
            .count(),
            "notices": [
                (row.notification_category, row.recipient_user_id)
                for row in session.query(WorkOrderNotificationModel)
                .filter_by(work_order_id=order_id)
                .order_by(WorkOrderNotificationModel.id)
            ],
            "grants": session.query(SkillGrant)
            .filter_by(skill_id=w.skill_id, user_id="applicant-1", status="ACTIVE")
            .count(),
            "collaborators": session.query(BotCollaboratorModel)
            .filter_by(bot_pk=w.bot_pk, user_id="applicant-1")
            .count(),
        }
    print(f"STEP order={order_id}: {result}")
    return result


def review(w, order_id, decision=WorkOrderDecision.APPROVED, actor="owner-1"):
    return w.service.process_approval(
        work_order_id=order_id,
        actor_id=actor,
        decision=decision,
        review_remark="reviewed",
        callback_credential=WorkOrderCallbackCredential(headers={}),
    )


def friend(w, auto):
    return w.service.create_work_order_event(
        event_category=NotificationCategory.APPROVAL,
        approval_mode=WorkOrderApprovalMode.AUTO
        if auto
        else WorkOrderApprovalMode.MANUAL,
        biz_type=WorkOrderBizType.BOT_FRIEND.value,
        biz_id="friend-request",
        event_type=WorkOrderEventType.HUMAN2BOT_FRIEND_APPLIED.value,
        applicant_user_id="applicant-1",
        approver_user_ids=[] if auto else ["owner-1"],
        recipient_user_ids=["owner-1"] if auto else [],
        title="Friend request",
        content=None,
        apply_reason="connect",
        biz_data={"request_ids": ["request-local"]},
        actor_id="applicant-1",
    )


def _friend_approval_event(
    w, *, biz_id: str, target_bot_id: str = "journey-bot",
    approvers: list[str] | None = None,
):
    """Send the exact payload BCS replays on a lost-response retry."""
    return w.service.create_work_order_event(
        event_category=NotificationCategory.APPROVAL,
        approval_mode=WorkOrderApprovalMode.MANUAL,
        biz_type=WorkOrderBizType.BOT_FRIEND.value,
        biz_id=biz_id,
        event_type=WorkOrderEventType.HUMAN2BOT_FRIEND_APPLIED.value,
        applicant_user_id="applicant-1",
        approver_user_ids=["owner-1"] if approvers is None else approvers,
        recipient_user_ids=[],
        title="Friend request",
        content=None,
        apply_reason="connect",
        biz_data={"request_ids": [biz_id], "target_bot_id": target_bot_id},
        actor_id="applicant-1",
    )


def test_friend_approval_retry_reuses_one_work_order(world):
    """A lost HTTP response must not leave two owner approval items."""
    w = world
    first = _friend_approval_event(w, biz_id="friend-idem")
    second = _friend_approval_event(w, biz_id="friend-idem")

    assert first.work_order_id is not None
    assert second.work_order_id == first.work_order_id
    assert second.notification_ids == first.notification_ids
    assert second.status is WorkOrderEventStatus.PENDING

    with w.db.orm_session() as session:
        assert (
            session.query(WorkOrderModel).filter_by(biz_id="friend-idem").count()
            == 1
        ), "retry must not create a second work order"
        assert (
            session.query(WorkOrderApproverModel)
            .filter_by(work_order_id=first.work_order_id)
            .count()
            == 1
        ), "retry must not duplicate approvers"
        assert (
            session.query(WorkOrderNotificationModel)
            .filter_by(work_order_id=first.work_order_id)
            .count()
            == 1
        ), "retry must not duplicate the approval notification"


@pytest.mark.parametrize(
    "target",
    ["journey-bot:owner-1", "journey-bot:old-address", "external:no-match"],
)
def test_friend_approval_checks_queued_handoff(world, target):
    with world.db.orm_session() as session:
        if target.endswith(":old-address"):
            session.get(BotModel, world.bot_pk).ext = (
                '{"bcn_provider_bot_ref":"journey-bot:old-address"}'
            )
        session.add(SpaceMemberModel(
            space_id=world.space_id, user_id="owner-next", role="MEMBER",
            created_by="owner-1", env="dev",
        ))
    handoff = OwnerHandoffRepository(world.db).begin(
        bot_pk=world.bot_pk, actor_id="owner-1", new_owner_id="owner-next",
        new_owner_name="Next Owner", request_key="handoff-test", administrators=(),
    )
    assert handoff["phase"] == "QUEUED"
    with pytest.raises(HandoffError, match="BOT_OWNER_HANDOFF_IN_PROGRESS"):
        _friend_approval_event(
            world, biz_id="friend-frozen", target_bot_id=target,
            approvers=["owner-1"] if target.startswith("external:") else ["stale-owner"],
        )
    with world.db.orm_session() as session:
        assert not session.query(WorkOrderModel).filter_by(biz_id="friend-frozen").count()
        assert not session.query(WorkOrderNotificationModel).filter_by(biz_id="friend-frozen").count()


def _seed_legacy_friend_approval(w):
    with w.db.orm_session() as session:
        legacy = WorkOrderModel(
            work_order_no="WOLEGACYFRIEND",
            biz_type=WorkOrderBizType.BOT_FRIEND.value,
            biz_id="friend-legacy",
            biz_data='{"request_ids": ["friend-legacy"], "target_bot_id": "journey-bot"}',
            applicant_user_id="applicant-1",
            apply_reason="connect",
            status="PENDING",
            approval_mode=WorkOrderApprovalMode.MANUAL.value,
            env="dev",
        )
        session.add(legacy)
        session.flush()
        session.add(
            WorkOrderApproverModel(
                work_order_id=legacy.id,
                approver_user_id="owner-1",
                status="PENDING",
                env="dev",
            )
        )
        session.add(
            WorkOrderNotificationModel(
                work_order_id=legacy.id,
                recipient_user_id="owner-1",
                notification_category=NotificationCategory.APPROVAL.value,
                event_type=WorkOrderEventType.HUMAN2BOT_FRIEND_APPLIED.value,
                biz_type=WorkOrderBizType.BOT_FRIEND.value,
                biz_id="friend-legacy",
                title="Friend request",
                content=None,
                env="dev",
            )
        )
        return legacy.id


def test_friend_approval_retry_reuses_legacy_row_without_dedup_key(world):
    """Existing work orders with the same approver set remain actionable."""
    w = world
    legacy_id = _seed_legacy_friend_approval(w)
    retry = _friend_approval_event(w, biz_id="friend-legacy")
    assert retry.work_order_id == legacy_id
    assert retry.status is WorkOrderEventStatus.PENDING

    with w.db.orm_session() as session:
        assert (
            session.query(WorkOrderModel).filter_by(biz_id="friend-legacy").count()
            == 1
        ), "legacy row must be reused instead of creating a deploy-window duplicate"


def test_friend_approval_does_not_reuse_legacy_with_only_overlapping_approver(world):
    legacy_id = _seed_legacy_friend_approval(world)
    first = _friend_approval_event(world, biz_id="friend-legacy", approvers=["owner-1", "owner-2"])
    retry = _friend_approval_event(world, biz_id="friend-legacy", approvers=[" owner-2 ", "owner-1", "owner-1"])
    assert first.work_order_id != legacy_id
    assert retry.work_order_id == first.work_order_id
    assert retry.notification_ids == first.notification_ids
    with world.db.orm_session() as session:
        assert {row.approver_user_id for row in session.query(WorkOrderApproverModel).filter_by(
            work_order_id=first.work_order_id
        )} == {"owner-1", "owner-2"}
    old_retry = _friend_approval_event(world, biz_id="friend-legacy")
    assert old_retry.work_order_id == legacy_id


def test_persistent_sqlite_bootstrap_upgrades_legacy_work_orders(world):
    legacy_id = _seed_legacy_friend_approval(world)
    db = CommunitySqliteDatabase(f"sqlite:///{world.path}")
    try:
        # Reconstruct the previous layout while retaining actual historical
        # approval and notification rows and the other production columns.
        with db._engine.begin() as conn:
            ddl = conn.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE name = 'ac_work_order'"
            ).scalar_one()
            legacy_ddl = "\n".join(
                line for line in ddl.splitlines() if "dedup_key" not in line
            )
            legacy_ddl = re.sub(r",\s*\)$", "\n)", legacy_ddl)
            conn.exec_driver_sql("ALTER TABLE ac_work_order RENAME TO modern_work_order")
            conn.exec_driver_sql(legacy_ddl)
            columns = ", ".join(c["name"] for c in inspect(conn).get_columns("ac_work_order"))
            conn.exec_driver_sql(
                f"INSERT INTO ac_work_order ({columns}) SELECT {columns} FROM modern_work_order"
            )
            conn.exec_driver_sql("DROP TABLE modern_work_order")
        asyncio.run(db.bootstrap())
        asyncio.run(db.bootstrap())  # restarts must be idempotent
        retry = _friend_approval_event(world, biz_id="friend-legacy")
        assert retry.work_order_id == legacy_id
        first = _friend_approval_event(world, biz_id="friend-after-upgrade")
        assert _friend_approval_event(world, biz_id="friend-after-upgrade").work_order_id == first.work_order_id
        indexes = inspect(db._engine).get_indexes("ac_work_order")
        unique = next(i for i in indexes if i["name"] == "uk_work_order_dedup_key")
        assert unique["unique"]
        assert unique["column_names"] == ["avernet_tenant", "dedup_key", "env"]
    finally:
        db._engine.dispose()


def test_friend_approval_retry_does_not_reopen_decided_work_order(world):
    """A retry after the owner decided must return the terminal row, not mint a
    fresh pending approval item."""
    w = world
    first = _friend_approval_event(w, biz_id="friend-terminal")
    with w.db.orm_session() as session:
        order = (
            session.query(WorkOrderModel)
            .filter_by(id=first.work_order_id)
            .one()
        )
        order.status = "APPROVED"
        session.flush()

    retry = _friend_approval_event(w, biz_id="friend-terminal")
    assert retry.work_order_id == first.work_order_id
    assert retry.status is WorkOrderEventStatus.APPROVED

    with w.db.orm_session() as session:
        assert (
            session.query(WorkOrderModel)
            .filter_by(biz_id="friend-terminal")
            .count()
            == 1
        ), "terminal work order must never be reopened"


def test_friend_approval_helpers_ignore_invalid_inputs():
    """Pure helper branches used only for defensive parsing / status mapping.

    These are cheap to exercise directly and keep the changed-line coverage of
    the creation module honest instead of padding with point-free tests.
    """
    from agentclaw.community.core.repository.implementations.work_orders.creation import (
        _WorkOrderCreationRepository,
    )

    target = _WorkOrderCreationRepository._target_bot_id_from_biz_data
    assert target(None) is None
    assert target("") is None
    assert target("not-json") is None
    assert target("[1, 2]") is None
    assert target('{"target_bot_id": 7}') is None
    assert target('{"target_bot_id": ""}') is None
    assert target('{"target_bot_id": "journey-bot"}') == "journey-bot"

    dedup = _WorkOrderCreationRepository._friend_approval_dedup_key
    assert (
        dedup(
            event_type="x",
            biz_type=WorkOrderBizType.BOT_COLLABORATOR.value,
            biz_id="id",
            approver_user_ids=["owner-1"],
        )
        is None
    )
    assert (
        dedup(
            event_type="x",
            biz_type=WorkOrderBizType.BOT_FRIEND.value,
            biz_id="id",
            approver_user_ids=["", "   "],
        )
        is None
    )
    first = dedup(
        event_type="x",
        biz_type=WorkOrderBizType.BOT_FRIEND.value,
        biz_id="id",
        approver_user_ids=["owner-2", "owner-1"],
    )
    second = dedup(
        event_type="x",
        biz_type=WorkOrderBizType.BOT_FRIEND.value,
        biz_id="id",
        approver_user_ids=["owner-1", "owner-2", "owner-1"],
    )
    assert first is not None and first == second

    status = _WorkOrderCreationRepository._event_status_for_existing
    assert status(WorkOrderStatus.PENDING.value) is WorkOrderEventStatus.PENDING
    assert status(WorkOrderStatus.PROCESSING.value) is WorkOrderEventStatus.PROCESSING
    assert status(WorkOrderStatus.APPROVED.value) is WorkOrderEventStatus.APPROVED
    assert status(WorkOrderStatus.REJECTED.value) is WorkOrderEventStatus.FAILED
    assert status(WorkOrderStatus.FAILED.value) is WorkOrderEventStatus.FAILED


def test_friend_approval_insert_race_reuses_winner(world, monkeypatch):
    """The unique (tenant, dedup_key, env) index is the last line of defence.

    Simulate a race that slipped past the locking read: the first lookup misses,
    the INSERT violates the unique index, and the savepoint rollback returns the
    winner row instead of failing the replay.
    """
    w = world
    first = _friend_approval_event(w, biz_id="friend-insert-race")
    creation = w.repo._creation
    original = creation._find_existing_friend_approval
    calls = {"count": 0}

    def race_once(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return original(*args, **kwargs)

    monkeypatch.setattr(creation, "_find_existing_friend_approval", race_once)
    replay = _friend_approval_event(w, biz_id="friend-insert-race")

    assert calls["count"] >= 2, "replay must re-read after the unique violation"
    assert replay.work_order_id == first.work_order_id
    assert replay.notification_ids == first.notification_ids
    with w.db.orm_session() as session:
        assert (
            session.query(WorkOrderModel).filter_by(biz_id="friend-insert-race").count()
            == 1
        ), "unique-index loser must not leave a second work order behind"


def test_distinct_friend_requests_get_distinct_work_orders(world):
    """Idempotency is scoped to one request id: a new friend application is a
    new approval item."""
    w = world
    first = _friend_approval_event(w, biz_id="friend-new-a")
    second = _friend_approval_event(w, biz_id="friend-new-b")
    assert first.work_order_id != second.work_order_id


def test_concurrent_friend_approval_replays_create_one_work_order(world):
    """Concurrent notification replays still converge on one actionable item."""
    import concurrent.futures

    w = world

    def replay(_: int):
        return _friend_approval_event(w, biz_id="friend-race")

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(replay, range(2)))

    assert results[0].work_order_id == results[1].work_order_id
    with w.db.orm_session() as session:
        assert (
            session.query(WorkOrderModel).filter_by(biz_id="friend-race").count()
            == 1
        ), "concurrent replays must converge on one work order"


@pytest.mark.parametrize("kind", ["skill", "bot", "friend"])
@pytest.mark.parametrize("mode", ["auto", "approve", "reject"])
def test_joined_success_and_manual_rejection(world, kind, mode):
    w = world
    auto = mode == "auto"
    print(f"JOURNEY {kind}/{mode} SQLite={w.path}")
    if kind == "skill":
        w.entry.update_approval_policy(
            space_id=w.space_id,
            skill_id=w.skill_id,
            actor_id="owner-1",
            auto_approve_editor_requests=auto,
        )
        result = w.entry.create_request(
            space_id=w.space_id,
            skill_id=w.skill_id,
            applicant_user_id="applicant-1",
            reason="edit",
        )
        order_id = result.work_order_id
    elif kind == "bot":
        w.service.update_bot_editor_request_policy(
            bot_id="journey-bot",
            owner_id="owner-1",
            actor_id="owner-1",
            auto_approve=auto,
        )
        result = w.service.create_bot_editor_request(
            bot_id="journey-bot",
            owner_id="owner-1",
            applicant_user_id="applicant-1",
            reason="edit",
        )
        order_id = result.id
    else:
        callback_states = []
        response = w.http.post.return_value

        def callback(*args, **kwargs):
            with w.db.orm_session() as session:
                order_id = session.query(WorkOrderModel).one().id
            callback_states.append(snapshot(w, order_id))
            return response

        w.http.post.side_effect = callback
        order_id = friend(w, auto).work_order_id
    created = snapshot(w, order_id)
    assert w.path.is_file()
    if not auto:
        assert created["status"] == "PENDING"
        assert created["grants"] == created["collaborators"] == 0
        assert created["approvers"] == 1
        assert created["notices"] == [("APPROVAL", "owner-1")]
        w.http.post.assert_not_called()
        review(
            w,
            order_id,
            WorkOrderDecision.REJECTED
            if mode == "reject"
            else WorkOrderDecision.APPROVED,
        )
    final = snapshot(w, order_id)
    assert final["status"] == ("REJECTED" if mode == "reject" else "APPROVED")
    assert final["grants"] == int(kind == "skill" and mode != "reject")
    assert final["collaborators"] == int(kind == "bot" and mode != "reject")
    assert final["notices"][-1] == (
        "NOTICE",
        "owner-1" if kind == "friend" and auto else "applicant-1",
    )
    if auto:
        assert final["approvers"] == 0
        assert final["reviewer"] == (None if kind == "bot" else "SYSTEM")
    if kind == "friend":
        assert len(callback_states) == 1
        assert callback_states[0]["status"] == ("PROCESSING" if auto else "PENDING")
        assert not any(
            category == "NOTICE" for category, _ in callback_states[0]["notices"]
        )
        assert w.http.post.call_count == 1
    else:
        w.http.post.assert_not_called()
    assert w.downstream.on_collaboration_changed.call_count == int(
        kind == "bot" and mode != "reject"
    )
    with pytest.raises(WorkOrderAlreadyProcessedError):
        review(
            w, order_id, actor="applicant-1" if auto and kind != "friend" else "owner-1"
        )
    assert snapshot(w, order_id) == final


@pytest.mark.parametrize("auto", [False, True])
def test_friend_callback_failure_keeps_db_consistent(world, auto):
    w = world
    w.http.post.side_effect = TimeoutError("remote outcome unknown")
    if auto:
        result = friend(w, True)
        order_id = result.work_order_id
        assert result.status.value == "FAILED"
    else:
        order_id = friend(w, False).work_order_id
        with pytest.raises(WorkOrderCallbackError):
            review(w, order_id)
    state = snapshot(w, order_id)
    assert state["status"] == ("FAILED" if auto else "PENDING")
    assert sum(category == "NOTICE" for category, _ in state["notices"]) == int(auto)


def reject_result_notice(session, _context, _instances):
    if any(
        isinstance(row, WorkOrderNotificationModel)
        and row.notification_category == "NOTICE"
        for row in session.new
    ):
        raise RuntimeError("injected result notice storage failure")


@pytest.mark.parametrize("auto", [False, True])
def test_friend_remote_success_local_write_failure(world, auto, caplog):
    caplog.set_level("INFO", logger="start")
    w = world
    if not auto:
        order_id = friend(w, False).work_order_id
    event.listen(Session, "before_flush", reject_result_notice)
    try:
        with pytest.raises(WorkOrderLocalFinalizeError) as failure:
            if auto:
                friend(w, True)
            else:
                review(w, order_id)
    finally:
        event.remove(Session, "before_flush", reject_result_notice)
    with w.db.orm_session() as session:
        order_id = session.query(WorkOrderModel).one().id
    assert failure.value.work_order_id == order_id
    assert isinstance(failure.value.__cause__, RuntimeError)
    assert any(getattr(r, "remote_confirmed", False) for r in caplog.records)
    state = snapshot(w, order_id)
    assert state["status"] == ("PROCESSING" if auto else "PENDING")
    assert not any(category == "NOTICE" for category, _ in state["notices"])
    assert w.http.post.call_count == 1
    if not auto:
        review(w, order_id)
        assert w.http.post.call_count == 2
        assert snapshot(w, order_id)["status"] == "APPROVED"


@pytest.mark.parametrize("auto", [False, True])
def test_bot_downstream_failure_after_commit(world, auto, caplog):
    caplog.set_level("INFO", logger="start")
    w = world
    w.service.update_bot_editor_request_policy(
        bot_id="journey-bot", owner_id="owner-1", actor_id="owner-1", auto_approve=auto
    )
    w.downstream.on_collaboration_changed.side_effect = RuntimeError(
        "downstream unavailable"
    )
    if auto:
        result = w.service.create_bot_editor_request(
            bot_id="journey-bot",
            owner_id="owner-1",
            applicant_user_id="applicant-1",
            reason="edit",
        )
        with w.db.orm_session() as session:
            order_id = session.query(WorkOrderModel).one().id
    else:
        result = w.service.create_bot_editor_request(
            bot_id="journey-bot",
            owner_id="owner-1",
            applicant_user_id="applicant-1",
            reason="edit",
        )
        order_id = result.id
        result = review(w, order_id)
    state = snapshot(w, order_id)
    assert state["status"] == "APPROVED"
    assert state["collaborators"] == 1
    assert state["notices"][-1] == ("NOTICE", "applicant-1")

    logs = [
        r
        for r in caplog.records
        if getattr(r, "phase", "") == "bot_post_commit_sync"
        and getattr(r, "outcome", "") == "failed"
    ]
    assert len(logs) == 1
    assert logs[0].work_order_id == order_id
    assert logs[0].local_committed is True
    assert logs[0].exception_type == "RuntimeError"
    assert "downstream unavailable" not in caplog.text


@pytest.mark.parametrize("kind", ["skill", "bot"])
@pytest.mark.parametrize("auto", [False, True])
def test_local_business_and_notice_roll_back_together(world, kind, auto):
    w = world
    if kind == "skill":
        w.entry.update_approval_policy(
            space_id=w.space_id,
            skill_id=w.skill_id,
            actor_id="owner-1",
            auto_approve_editor_requests=auto,
        )

        def create():
            return w.entry.create_request(
                space_id=w.space_id,
                skill_id=w.skill_id,
                applicant_user_id="applicant-1",
                reason="edit",
            ).work_order_id
    else:
        w.service.update_bot_editor_request_policy(
            bot_id="journey-bot",
            owner_id="owner-1",
            actor_id="owner-1",
            auto_approve=auto,
        )

        def create():
            return w.service.create_bot_editor_request(
                bot_id="journey-bot",
                owner_id="owner-1",
                applicant_user_id="applicant-1",
                reason="edit",
            ).id

    if not auto:
        order_id = create()
    event.listen(Session, "before_flush", reject_result_notice)
    try:
        with pytest.raises(RuntimeError, match="injected"):
            if auto:
                create()
            else:
                review(w, order_id)
    finally:
        event.remove(Session, "before_flush", reject_result_notice)
    with w.db.orm_session() as session:
        assert session.query(SkillGrant).filter_by(user_id="applicant-1").count() == 0
        assert (
            session.query(BotCollaboratorModel).filter_by(user_id="applicant-1").count()
            == 0
        )
        orders = session.query(WorkOrderModel).all()
        # Dedicated Bot AUTO is one transaction; Skill AUTO creation precedes completion.
        if auto and kind == "bot":
            assert orders == []
        else:
            assert len(orders) == 1
            state = snapshot(w, orders[0].id)
            assert state["status"] == ("PROCESSING" if auto else "PENDING")
            assert not any(category == "NOTICE" for category, _ in state["notices"])
    w.downstream.on_collaboration_changed.assert_not_called()


def test_generic_bot_auto_uses_same_post_commit_failure_semantics(world, caplog):
    caplog.set_level("INFO", logger="start")
    w = world
    w.service.update_bot_editor_request_policy(
        bot_id="journey-bot", owner_id="owner-1", actor_id="owner-1", auto_approve=True
    )
    w.downstream.on_collaboration_changed.side_effect = RuntimeError(
        "secret downstream payload"
    )
    result = w.service.create_work_order_event(
        event_category=NotificationCategory.APPROVAL,
        approval_mode=WorkOrderApprovalMode.AUTO,
        biz_type=WorkOrderBizType.BOT_COLLABORATOR.value,
        biz_id="journey-bot",
        event_type=WorkOrderEventType.BOT_COLLABORATOR_APPLIED.value,
        applicant_user_id="applicant-1",
        approver_user_ids=[],
        recipient_user_ids=["applicant-1"],
        title="Bot edit",
        content=None,
        apply_reason="edit",
        actor_id="applicant-1",
        biz_data={
            "bot_pk": w.bot_pk,
            "bot_id": "journey-bot",
            "owner_id": "owner-1",
            "space_id": w.space_id,
        },
    )
    state = snapshot(w, result.work_order_id)
    assert result.status.value == state["status"] == "APPROVED"
    assert state["collaborators"] == 1
    assert state["notices"] == [("NOTICE", "applicant-1")]
    assert w.downstream.on_collaboration_changed.call_count == 1
    assert "secret downstream payload" not in caplog.text
    assert any(
        getattr(r, "phase", "") == "bot_post_commit_sync"
        and getattr(r, "outcome", "") == "failed"
        for r in caplog.records
    )


def test_auto_friend_stage_logs_and_failure_notice_do_not_claim_remote_rejection(
    world, caplog
):
    caplog.set_level("INFO", logger="start")
    w = world
    w.http.post.side_effect = TimeoutError("sensitive response body")
    result = friend(w, True)
    with w.db.orm_session() as session:
        order = session.get(WorkOrderModel, result.work_order_id)
        notice = (
            session.query(WorkOrderNotificationModel)
            .filter_by(work_order_id=order.id)
            .one()
        )
        assert "external outcome may require reconciliation" in order.review_remark
        assert "external outcome may require reconciliation" in notice.content
    phases = [
        (getattr(r, "phase", None), getattr(r, "outcome", None)) for r in caplog.records
    ]
    assert ("event_create", "completed") in phases
    assert ("auto_callback", "failed") in phases
    assert ("auto_failure_record", "completed") in phases
    assert "sensitive response body" not in caplog.text


def test_auto_friend_success_stages_are_ordered(world, caplog):
    caplog.set_level("INFO", logger="start")
    result = friend(world, True)
    phases = [
        (getattr(r, "phase", None), getattr(r, "outcome", None)) for r in caplog.records
    ]
    assert phases.index(("event_create", "completed")) < phases.index(
        ("auto_callback", "completed")
    )
    assert phases.index(("auto_callback", "completed")) < phases.index(
        ("auto_finalize", "completed")
    )
    records = [r for r in caplog.records if getattr(r, "phase", "") == "auto_finalize"]
    assert all(r.work_order_id == result.work_order_id for r in records)
    assert all(r.env == "dev" for r in records)
