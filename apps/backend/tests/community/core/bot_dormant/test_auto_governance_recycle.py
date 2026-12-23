"""Tests for dormant auto-governance: unified recycle submit, async completion, and passport freeze markers."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from agentclaw.community.core.bot_dormant.activate_service import (
    ActivateBotService,
    validate_activation,
)
from agentclaw.community.core.bot_dormant.baas_client import AliveResult, BaasDormantClient
from agentclaw.community.core.bot_dormant.datetime_utils import utc_now_naive
from agentclaw.community.core.bot_dormant.ops_service import DormantOpsService
from agentclaw.community.core.bot_dormant.recycle_service import (
    RecycleBotService,
    RecycleReleaseFailed,
)
from agentclaw.community.core.bot_dormant.recycle_task import RecycleHandler, RecycleOperations
from agentclaw.community.core.bot_dormant.scan_policy import (
    DormantScanPolicy,
    DormantScanPolicyService,
)
from agentclaw.community.core.bot_dormant.service import DormantBotService
from agentclaw.community.core.bot_dormant.sqlite_models import (
    DormantCheckAudit,
    DormantNotifyLog,
)
from agentclaw.community.core.bot_management.engines.restart_contract import RecycleServices
from agentclaw.community.core.common_config import CommonWhiteListService
from agentclaw.community.core.repository.protocols.bot import (
    BotRestartLockRepositoryProtocol,
)
from agentclaw.community.core.repository.implementations.bot.recycle import RecycleRepository
from agentclaw.community.core.repository.implementations.platform.task_queue import (
    TaskQueueRepository,
)
from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
from agentclaw.community.core.task_queue.services.task_queue_service import TaskQueueService
from agentclaw.community.core.task_queue.services.wakeup import WorkerWakeup
from agentclaw.community.di.config import TaskQueueConfig
from agentclaw.community.plugin_api.models import Base, BotModel
from agentclaw.community.utils.env_utils import get_current_env


class _FakeDB:
    def __init__(self, session_factory) -> None:
        self._factory = session_factory

    @contextmanager
    def orm_session(self):
        with self._factory() as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    transactional_orm_session = orm_session


class _SyncThread:
    """Runs background thread targets synchronously inside tests."""

    def __init__(self, target, args=(), daemon=False, **kw):
        self._target = target
        self._args = args

    def start(self):
        self._target(*self._args)


def _make_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return _FakeDB(factory), factory


def _seed_bot(
    session: Session,
    *,
    bot_id: str = "bot1",
    owner_id: str = "owner1",
    entity_id: str = "10001",
    status: str = "ACTIVE",
    days_old: int = 30,
) -> BotModel:
    now = utc_now_naive()
    bot = BotModel(
        bot_id=bot_id,
        entity_id=entity_id,
        entity_type="staff",
        creator_id=owner_id,
        owner_id=owner_id,
        bot_name=f"Bot {bot_id}",
        bot_type="personal",
        active_engine="openclaw",
        status=status,
        is_delete=0,
        env=get_current_env(),
        gmt_create=now - timedelta(days=days_old),
        gmt_modified=now,
    )
    session.add(bot)
    session.commit()
    return bot


def _make_policy(*, N: int = 14, M: int = 3, dry_run: bool = False) -> DormantScanPolicyService:
    svc = MagicMock(spec=DormantScanPolicyService)
    policy = DormantScanPolicy(
        scheduled_scan_enabled=True,
        dry_run=dry_run,
        source="common_config",
        env=get_current_env(),
        inactive_threshold_days=N,
        recycle_grace_days=M,
        gate_effective_from=datetime(2020, 1, 1),
    )
    svc.get_policy.return_value = policy
    svc.dry_run.return_value = dry_run
    return svc


# ---------------------------------------------------------------------------
# C. Unified submit(), async completion, FAILED submit, release failure, manual_ops
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scan_uses_submit_async_and_defers_recycle_notification_to_finish():
    """C.1/C.2/C.3: async scan writes recycle_submitted without early notify; finish writes both."""
    db, factory = _make_db()
    now = utc_now_naive()
    with factory() as s:
        _seed_bot(s, bot_id="b_async", owner_id="u1", days_old=30)
        s.add(
            DormantNotifyLog(
                bot_id="b_async",
                owner_id="u1",
                entity_id="10001",
                notify_type="warn",
                notify_target="u1",
                notify_source="internal_scan",
                content="sent warn",
                dt=(now - timedelta(days=4)).strftime("%Y%m%d"),
                send_status="sent",
                dry_run=0,
                gmt_create=now - timedelta(days=4),
            )
        )
        s.commit()

    config = TaskQueueConfig(app="agentclaw")
    store = RecycleRepository(
        db,
        config.app,
        validate_activation=lambda bot: validate_activation(bot, lambda _e: False),
    )
    runtime = MagicMock()
    runtime.target.return_value = {"binding_id": None, "provider": None, "device_id": None}
    runtime.prepare.return_value = lambda: None
    runtime.submit_release.return_value = {"confirmed": True}
    tracer = MagicMock()
    tracer.current_trace_id.return_value = None
    tracer.export_trace_carrier.return_value = None
    queue = TaskQueueService(
        TaskQueueRepository(db), HandlerRegistry(), WorkerWakeup(), config, tracer
    )
    operations = RecycleOperations(
        store=store,
        runtime=runtime,
        queue=queue,
        guard=lambda _bot: nullcontext(),
        app=config.app,
        worker_enabled=True,
        is_teclaw=lambda _e: False,
        should_queue=lambda _bot: True,
    )
    passport = MagicMock()
    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    bot_svc.get_bot.return_value = {
        "bot_id": "b_async",
        "owner_id": "u1",
        "bot_type": "personal",
        "active_engine": "openclaw",
        "status": "ACTIVE",
    }
    recycle_svc = RecycleBotService(
        bot_service=bot_svc,
        passport_plugin=passport,
        recycle_services=RecycleServices(operations=lambda: operations),
        db=db,
    )
    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive = AsyncMock(
        return_value=AliveResult(result="false", last_session_time=None)
    )
    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()

    svc = DormantBotService(
        db=db,
        baas_client=baas,
        bot_service=bot_svc,
        recycle_service=recycle_svc,
        scan_policy=_make_policy(N=14, M=3),
        common_whitelist_service=wl,
        scan_lock_repo=MagicMock(spec=BotRestartLockRepositoryProtocol),
    )
    summary = await svc.process_run(dry_run=False)
    assert summary.recycled == 1

    with factory() as s:
        audits = s.query(DormantCheckAudit).filter_by(bot_id="b_async").all()
        assert len(audits) == 1
        assert audits[0].action_taken == "recycle_submitted"
        assert audits[0].days_inactive == 30
        assert (
            s.query(DormantNotifyLog)
            .filter_by(bot_id="b_async", notify_type="recycle")
            .count()
            == 0
        )

    with factory() as s:
        bot_row = s.query(BotModel).filter_by(bot_id="b_async", owner_id="u1").one()
        recycle_record = json.loads(bot_row.ext)["recycle"]
    handler = RecycleHandler(operations, passport)
    handler.handle(recycle_record)

    with factory() as s:
        bot_row = s.query(BotModel).filter_by(bot_id="b_async", owner_id="u1").one()
        assert bot_row.status == "RECYCLED"
        recycled_audits = (
            s.query(DormantCheckAudit)
            .filter_by(bot_id="b_async", action_taken="recycled")
            .all()
        )
        assert len(recycled_audits) == 1
        assert recycled_audits[0].source == "dormant_bot_service"
        assert recycled_audits[0].days_inactive == 30
        recycle_notifies = (
            s.query(DormantNotifyLog)
            .filter_by(bot_id="b_async", notify_type="recycle")
            .all()
        )
        assert len(recycle_notifies) == 1
        assert recycle_notifies[0].dry_run == 0
        assert recycle_notifies[0].send_status == "pending"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_async_submit_returning_failed_phase_records_error_not_recycled():
    """When submit() repairs an interrupted task and returns phase='FAILED', record error, not recycle_submitted."""
    db, factory = _make_db()
    now = utc_now_naive()
    with factory() as s:
        _seed_bot(s, bot_id="b_fail", owner_id="u1", days_old=30)
        s.add(
            DormantNotifyLog(
                bot_id="b_fail",
                owner_id="u1",
                entity_id="10001",
                notify_type="warn",
                notify_target="u1",
                notify_source="internal_scan",
                content="sent warn",
                dt=(now - timedelta(days=4)).strftime("%Y%m%d"),
                send_status="sent",
                dry_run=0,
                gmt_create=now - timedelta(days=4),
            )
        )
        s.commit()

    recycle_svc = MagicMock(spec=RecycleBotService)
    recycle_svc.submit.return_value = {
        "bot_id": "b_fail",
        "owner_id": "u1",
        "status": "ACTIVE",
        "changed": False,
        "operation_id": "op-interrupted",
        "phase": "FAILED",
        "error_code": "TASK_INTERRUPTED",
        "message": "回收任务已结束，请核对本次操作结果",
    }
    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive = AsyncMock(
        return_value=AliveResult(result="false", last_session_time=None)
    )
    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()

    svc = DormantBotService(
        db=db,
        baas_client=baas,
        bot_service=bot_svc,
        recycle_service=recycle_svc,
        scan_policy=_make_policy(N=14, M=3),
        common_whitelist_service=wl,
        scan_lock_repo=MagicMock(spec=BotRestartLockRepositoryProtocol),
    )
    summary = await svc.process_run(dry_run=False)

    assert summary.recycled == 0
    assert summary.errors == 1
    with factory() as s:
        audit = s.query(DormantCheckAudit).filter_by(bot_id="b_fail").one()
        assert audit.check_result == "error"
        assert audit.action_taken == "skipped"
        assert "TASK_INTERRUPTED" in (audit.error_msg or "")


@pytest.mark.unit
def test_sync_release_failure_includes_binding_and_device_id():
    """C.4: stop_bot returning False raises RecycleReleaseFailed with binding_id/device_id."""
    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    bot_svc.get_bot.return_value = {
        "bot_id": "b_rel",
        "owner_id": "u1",
        "bot_type": "personal",
        "active_engine": "openclaw",
        "status": "ACTIVE",
        "binding_id": 9988,
        "device_id": "dev-xyz-123",
    }
    bot_svc.stop_bot.return_value = False
    svc = RecycleBotService(bot_service=bot_svc, passport_plugin=MagicMock())

    with pytest.raises(RecycleReleaseFailed) as exc_info:
        svc.recycle(bot_id="b_rel", owner_id="u1")

    msg = str(exc_info.value)
    assert "binding_id=9988" in msg
    assert "device_id=dev-xyz-123" in msg


@pytest.mark.unit
def test_manual_ops_writes_null_days_inactive():
    """C.5: manual_ops audit must write days_inactive=None (not age from gmt_create)."""
    db, factory = _make_db()
    with factory() as s:
        _seed_bot(s, bot_id="b_man", owner_id="u1", days_old=45)

    dormant = DormantBotService(
        db=db,
        baas_client=AsyncMock(spec=BaasDormantClient),
        bot_service=MagicMock(),
        recycle_service=MagicMock(spec=RecycleBotService),
        scan_policy=_make_policy(),
        common_whitelist_service=MagicMock(spec=CommonWhiteListService),
        scan_lock_repo=MagicMock(spec=BotRestartLockRepositoryProtocol),
    )
    recycle_svc = MagicMock(spec=RecycleBotService)
    ops = DormantOpsService(dormant, MagicMock(), recycle_svc)
    ops.recycle_one(bot_id="b_man", owner_id="u1", dry_run=True)

    with factory() as s:
        audit = s.query(DormantCheckAudit).filter_by(bot_id="b_man").one()
        assert audit.source == "manual_ops"
        assert audit.days_inactive is None


@pytest.mark.unit
def test_ops_recycle_one_writes_error_audit_on_release_failure():
    """C.4: manual_ops writes error audit with binding_id/device_id when release fails."""
    db, factory = _make_db()
    dormant = DormantBotService(
        db=db,
        baas_client=AsyncMock(spec=BaasDormantClient),
        bot_service=MagicMock(),
        recycle_service=MagicMock(spec=RecycleBotService),
        scan_policy=_make_policy(),
        common_whitelist_service=MagicMock(spec=CommonWhiteListService),
        scan_lock_repo=MagicMock(spec=BotRestartLockRepositoryProtocol),
    )
    recycle_svc = MagicMock(spec=RecycleBotService)
    recycle_svc.submit.side_effect = RecycleReleaseFailed(
        "stop_bot reported release failure for bot_id=b_err binding_id=77 device_id=d-77"
    )
    ops = DormantOpsService(dormant, MagicMock(), recycle_svc)
    with pytest.raises(RecycleReleaseFailed):
        ops.recycle_one(bot_id="b_err", owner_id="u1", dry_run=False)

    with factory() as s:
        audit = s.query(DormantCheckAudit).filter_by(bot_id="b_err").one()
        assert audit.check_result == "error"
        assert audit.source == "manual_ops"
        assert "binding_id=77" in (audit.error_msg or "")
        assert "device_id=d-77" in (audit.error_msg or "")


# ---------------------------------------------------------------------------
# E. Passport freeze failure observability + clear via public activate()
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_sync_passport_freeze_failure_marks_ext_and_public_activate_clears(monkeypatch):
    """E: sync recycle records ext marker + error audit; public activate() clears marker."""
    db, factory = _make_db()
    with factory() as s:
        _seed_bot(s, bot_id="b_pf", owner_id="u1", status="ACTIVE", days_old=30)

    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    bot_svc.get_bot.return_value = {
        "bot_id": "b_pf",
        "owner_id": "u1",
        "bot_type": "personal",
        "active_engine": "openclaw",
        "status": "ACTIVE",
    }
    bot_svc.stop_bot.return_value = True
    passport = MagicMock()
    passport.freeze_agent_passport.side_effect = RuntimeError("passport rpc 503")

    recycle_svc = RecycleBotService(
        bot_service=bot_svc, passport_plugin=passport, db=db
    )
    res = recycle_svc.recycle(bot_id="b_pf", owner_id="u1")
    assert res.status == "RECYCLED"
    assert res.changed is True

    with factory() as s:
        bot_row = s.query(BotModel).filter_by(bot_id="b_pf", owner_id="u1").one()
        bot_row.status = "RECYCLED"
        s.commit()
        ext = json.loads(bot_row.ext or "{}")
        assert ext["dormant_passport_freeze"]["status"] == "failed"
        assert "passport rpc 503" in ext["dormant_passport_freeze"]["error"]
        err_audit = (
            s.query(DormantCheckAudit)
            .filter_by(bot_id="b_pf", check_result="error")
            .one()
        )
        assert "PASSPORT_FREEZE_FAILED" in (err_audit.error_msg or "")

    # Activate through public activate() with synchronous test thread
    store = RecycleRepository(
        db,
        "agentclaw",
        validate_activation=lambda bot: validate_activation(bot, lambda _e: False),
    )
    bot_svc.get_bot.return_value = {
        "bot_id": "b_pf",
        "owner_id": "u1",
        "bot_type": "personal",
        "active_engine": "openclaw",
        "status": "RECYCLED",
    }
    passport.unfreeze_agent_passport.return_value = None
    passport.query_token.return_value = "tok-ok"
    monkeypatch.setattr(
        "agentclaw.community.core.bot_dormant.activate_service.threading.Thread",
        _SyncThread,
    )
    activate_svc = ActivateBotService(
        bot_service=bot_svc, passport_plugin=passport, activation_control=store
    )
    act_res = activate_svc.activate(bot_id="b_pf", owner_id="u1", owner_name="Alice")
    assert act_res.status == "REACTIVATING"
    assert act_res.changed is True

    with factory() as s:
        bot_row = s.query(BotModel).filter_by(bot_id="b_pf", owner_id="u1").one()
        ext = json.loads(bot_row.ext or "{}")
        assert "dormant_passport_freeze" not in ext


@pytest.mark.unit
def test_async_passport_freeze_failure_marks_ext_and_writes_error_audit():
    """E: async finish persists ext['dormant_passport_freeze'] and error audit on freeze failure."""
    db, factory = _make_db()
    with factory() as s:
        _seed_bot(s, bot_id="b_apf", owner_id="u1", status="ACTIVE", days_old=30)

    config = TaskQueueConfig(app="agentclaw")
    store = RecycleRepository(
        db,
        config.app,
        validate_activation=lambda bot: validate_activation(bot, lambda _e: False),
    )
    runtime = MagicMock()
    runtime.target.return_value = {"binding_id": None, "provider": None, "device_id": None}
    runtime.prepare.return_value = lambda: None
    runtime.submit_release.return_value = {"confirmed": True}
    tracer = MagicMock()
    tracer.current_trace_id.return_value = None
    tracer.export_trace_carrier.return_value = None
    queue = TaskQueueService(
        TaskQueueRepository(db), HandlerRegistry(), WorkerWakeup(), config, tracer
    )
    operations = RecycleOperations(
        store=store,
        runtime=runtime,
        queue=queue,
        guard=lambda _bot: nullcontext(),
        app=config.app,
        worker_enabled=True,
        is_teclaw=lambda _e: False,
        should_queue=lambda _bot: True,
    )
    operations.submit(
        bot_id="b_apf",
        owner_id="u1",
        source="dormant_bot_service",
        days_inactive=20,
    )
    with factory() as s:
        bot_row = s.query(BotModel).filter_by(bot_id="b_apf", owner_id="u1").one()
        payload = json.loads(bot_row.ext)["recycle"]

    passport = MagicMock()
    passport.freeze_agent_passport.side_effect = RuntimeError("freeze timeout")
    handler = RecycleHandler(operations, passport)
    handler.handle(payload)

    with factory() as s:
        bot_row = s.query(BotModel).filter_by(bot_id="b_apf", owner_id="u1").one()
        assert bot_row.status == "RECYCLED"
        ext = json.loads(bot_row.ext or "{}")
        assert ext["dormant_passport_freeze"]["status"] == "failed"
        assert ext["dormant_passport_freeze"]["source"] == "dormant_bot_service"
        err_audits = (
            s.query(DormantCheckAudit)
            .filter_by(bot_id="b_apf", check_result="error")
            .all()
        )
        assert len(err_audits) == 1
        assert "PASSPORT_FREEZE_FAILED" in (err_audits[0].error_msg or "")
