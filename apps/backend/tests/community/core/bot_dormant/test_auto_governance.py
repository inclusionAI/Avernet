"""Unit and integration tests for dormant-bot auto-governance refactor (Parts A–E)."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, InstanceProvider, singleton
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from agentclaw.community.adapters.http.bot_dormant import router as dormant_router_module
from agentclaw.community.adapters.http.bot_dormant.auth import verify_dormant_internal_token
from agentclaw.community.core.bot_dormant.activate_service import (
    ActivateBotService,
    validate_activation,
)
from agentclaw.community.core.bot_dormant.baas_client import AliveResult, BaasDormantClient
from agentclaw.community.core.bot_dormant.candidates import filter_candidates
from agentclaw.community.core.bot_dormant.datetime_utils import parse_dt, utc_now_naive
from agentclaw.community.core.bot_dormant.internal_service import DormantInternalService
from agentclaw.community.core.bot_dormant.notify_log import commit_notify_log_idempotent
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
    DormantWhitelist,
)
from agentclaw.community.core.bot_management.engines.restart_contract import RecycleServices
from agentclaw.community.core.common_config import CommonWhiteListService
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
    binding_id: int | None = None,
    device_id: str | None = None,
    ext: dict | None = None,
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
        binding_id=binding_id,
        device_id=device_id,
        ext=json.dumps(ext) if ext is not None else None,
        is_delete=0,
        env=get_current_env(),
        gmt_create=now - timedelta(days=days_old),
        gmt_modified=now,
    )
    session.add(bot)
    session.commit()
    return bot


def _make_policy(
    *,
    N: int = 14,
    M: int = 3,
    dry_run: bool = False,
    gate_effective_from: datetime | None = datetime(2020, 1, 1),
    push_scope: str = "allowlist",
    push_allowlist_owners: frozenset[str] = frozenset(),
) -> DormantScanPolicyService:
    svc = MagicMock(spec=DormantScanPolicyService)
    policy = DormantScanPolicy(
        scheduled_scan_enabled=True,
        dry_run=dry_run,
        source="common_config",
        env=get_current_env(),
        inactive_threshold_days=N,
        recycle_grace_days=M,
        gate_effective_from=gate_effective_from,
        push_scope=push_scope,
        push_allowlist_owners=push_allowlist_owners,
    )
    svc.get_policy.return_value = policy
    svc.dry_run.return_value = dry_run
    return svc


# ---------------------------------------------------------------------------
# A. Sent-warn gate, gate_effective_from fail-safe, clock normalization
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("send_status", ["pending", "failed", "cancelled"])
async def test_undelivered_warns_never_trigger_recycle(send_status: str):
    """A.1/A.3: pending/failed/cancelled warns must NOT start recycle cooldown."""
    db, factory = _make_db()
    now = utc_now_naive()
    with factory() as s:
        _seed_bot(s, bot_id="b1", owner_id="u1", days_old=30)
        s.add(
            DormantNotifyLog(
                bot_id="b1",
                owner_id="u1",
                entity_id="10001",
                notify_type="warn",
                notify_target="u1",
                notify_source="internal_scan",
                content="old warn",
                dt=(now - timedelta(days=5)).strftime("%Y%m%d"),
                send_status=send_status,
                dry_run=0,
                gmt_create=now - timedelta(days=5),
            )
        )
        s.commit()

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive = AsyncMock(
        return_value=AliveResult(result="false", last_session_time=None)
    )
    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    recycle_svc = MagicMock(spec=RecycleBotService)
    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()

    svc = DormantBotService(
        db=db,
        baas_client=baas,
        bot_service=bot_svc,
        recycle_service=recycle_svc,
        scan_policy=_make_policy(N=14, M=3),
        common_whitelist_service=wl,
    )
    summary = await svc.process_run(dry_run=False)

    assert summary.warned == 1
    assert summary.recycled == 0
    recycle_svc.submit.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_missing_gate_effective_from_fail_safe_skips_recycle():
    """A.2: missing/invalid gate_effective_from must fail-safe (warn only, no recycle)."""
    db, factory = _make_db()
    now = utc_now_naive()
    with factory() as s:
        _seed_bot(s, bot_id="b_gate", owner_id="u1", days_old=30)
        s.add(
            DormantNotifyLog(
                bot_id="b_gate",
                owner_id="u1",
                entity_id="10001",
                notify_type="warn",
                notify_target="u1",
                notify_source="internal_scan",
                content="sent warn",
                dt=(now - timedelta(days=5)).strftime("%Y%m%d"),
                send_status="sent",
                dry_run=0,
                gmt_create=now - timedelta(days=5),
            )
        )
        s.commit()

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive = AsyncMock(
        return_value=AliveResult(result="false", last_session_time=None)
    )
    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    recycle_svc = MagicMock(spec=RecycleBotService)
    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()

    svc = DormantBotService(
        db=db,
        baas_client=baas,
        bot_service=bot_svc,
        recycle_service=recycle_svc,
        scan_policy=_make_policy(N=14, M=3, gate_effective_from=None),
        common_whitelist_service=wl,
    )
    summary = await svc.process_run(dry_run=False)

    assert summary.warned == 1
    assert summary.recycled == 0
    recycle_svc.submit.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sent_warn_before_gate_effective_from_is_ignored():
    """A.1/A.2: historical sent warns before gate_effective_from do not trigger recycle."""
    db, factory = _make_db()
    now = utc_now_naive()
    with factory() as s:
        _seed_bot(s, bot_id="b_hist", owner_id="u1", days_old=30)
        s.add(
            DormantNotifyLog(
                bot_id="b_hist",
                owner_id="u1",
                entity_id="10001",
                notify_type="warn",
                notify_target="u1",
                notify_source="internal_scan",
                content="pre-rollout warn",
                dt=(now - timedelta(days=5)).strftime("%Y%m%d"),
                send_status="sent",
                dry_run=0,
                gmt_create=now - timedelta(days=5),
            )
        )
        s.commit()

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive = AsyncMock(
        return_value=AliveResult(result="false", last_session_time=None)
    )
    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    recycle_svc = MagicMock(spec=RecycleBotService)
    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()

    svc = DormantBotService(
        db=db,
        baas_client=baas,
        bot_service=bot_svc,
        recycle_service=recycle_svc,
        scan_policy=_make_policy(
            N=14, M=3, gate_effective_from=now - timedelta(days=1)
        ),
        common_whitelist_service=wl,
    )
    summary = await svc.process_run(dry_run=False)

    assert summary.warned == 1
    assert summary.recycled == 0
    recycle_svc.submit.assert_not_called()


@pytest.mark.unit
def test_parse_dt_normalizes_timezone_aware_iso_to_naive_utc():
    """A.4: ISO timestamps with +08:00 / Z normalize to naive UTC consistently."""
    dt_cst = parse_dt("2026-12-21T08:00:00+08:00")
    dt_utc = parse_dt("2026-12-21T00:00:00Z")
    assert dt_cst == datetime(2026, 12, 21, 0, 0, 0)
    assert dt_cst == dt_utc
    assert dt_cst.tzinfo is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_user_return_resets_governance_segment_on_sent_warn():
    """A.1: a sent warn earlier than last_active is ignored after user returns."""
    db, factory = _make_db()
    now = utc_now_naive()
    with factory() as s:
        _seed_bot(s, bot_id="b_ret", owner_id="u1", days_old=60)
        # Old sent warn 25 days ago; user returned 15 days ago -> must re-warn.
        s.add(
            DormantNotifyLog(
                bot_id="b_ret",
                owner_id="u1",
                entity_id="10001",
                notify_type="warn",
                notify_target="u1",
                notify_source="internal_scan",
                content="old sent",
                dt=(now - timedelta(days=25)).strftime("%Y%m%d"),
                send_status="sent",
                dry_run=0,
                gmt_create=now - timedelta(days=25),
            )
        )
        s.commit()

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive = AsyncMock(
        return_value=AliveResult(
            result="false",
            last_session_time=(now - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S"),
        )
    )
    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    recycle_svc = MagicMock(spec=RecycleBotService)
    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()

    svc = DormantBotService(
        db=db,
        baas_client=baas,
        bot_service=bot_svc,
        recycle_service=recycle_svc,
        scan_policy=_make_policy(N=14, M=3),
        common_whitelist_service=wl,
    )
    summary = await svc.process_run(dry_run=False)
    assert summary.warned == 1
    assert summary.recycled == 0
    recycle_svc.submit.assert_not_called()


# ---------------------------------------------------------------------------
# B. Outbox rules: collapse old pending, dry_run upgrade, 24h stale, allowlist
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_new_warn_collapses_older_pending_warns_to_cancelled():
    """B.1: enqueuing a new warn cancels older pending warns for same (bot_id, owner_id)."""
    db, factory = _make_db()
    now = utc_now_naive()
    with factory() as s:
        _seed_bot(s, bot_id="b_col", owner_id="u1", days_old=30)
        old_pending = DormantNotifyLog(
            bot_id="b_col",
            owner_id="u1",
            entity_id="10001",
            notify_type="warn",
            notify_target="u1",
            notify_source="internal_scan",
            content="yesterday warn",
            dt=(now - timedelta(days=1)).strftime("%Y%m%d"),
            send_status="pending",
            dry_run=0,
            gmt_create=now - timedelta(hours=20),
        )
        s.add(old_pending)
        s.commit()
        old_id = old_pending.id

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
        recycle_service=MagicMock(spec=RecycleBotService),
        scan_policy=_make_policy(N=14, M=3),
        common_whitelist_service=wl,
    )
    await svc.process_run(dry_run=False)

    with factory() as s:
        old_row = s.query(DormantNotifyLog).filter_by(id=old_id).one()
        assert old_row.send_status == "cancelled"
        assert "superseded" in (old_row.error_msg or "")
        pending_rows = (
            s.query(DormantNotifyLog)
            .filter_by(bot_id="b_col", owner_id="u1", send_status="pending")
            .all()
        )
        assert len(pending_rows) == 1
        assert pending_rows[0].dry_run == 0


@pytest.mark.unit
def test_commit_notify_log_upgrades_same_day_dry_run_in_place():
    """B.2: same-day dry_run=1 row upgrades in-place on real scan; real row stays idempotent."""
    _, factory = _make_db()
    with factory() as s:
        dry_row = DormantNotifyLog(
            bot_id="b_up",
            owner_id="u1",
            entity_id="10001",
            notify_type="warn",
            notify_target="u1",
            notify_source="internal_scan",
            content="dry content",
            dt="20261221",
            send_status="cancelled",
            error_msg="old err",
            dry_run=1,
            gmt_create=datetime(2026, 12, 21, 1, 0, 0),
        )
        row1, created1 = commit_notify_log_idempotent(s, dry_row)
        assert created1 is True
        dry_id = row1.id

        real_row = DormantNotifyLog(
            bot_id="b_up",
            owner_id="u1",
            entity_id="10001",
            notify_type="warn",
            notify_target="u1",
            notify_source="internal_scan",
            content="real content",
            dt="20261221",
            send_status="pending",
            dry_run=0,
            gmt_create=datetime(2026, 12, 21, 3, 0, 0),
        )
        row2, created2 = commit_notify_log_idempotent(s, real_row)
        assert created2 is True
        assert row2.id == dry_id
        assert row2.dry_run == 0
        assert row2.send_status == "pending"
        assert row2.content == "real content"
        assert row2.error_msg is None

        # Second real row with same key is idempotent (does not overwrite).
        real_row_2 = DormantNotifyLog(
            bot_id="b_up",
            owner_id="u1",
            entity_id="10001",
            notify_type="warn",
            notify_target="u1",
            notify_source="internal_scan",
            content="second real content",
            dt="20261221",
            send_status="pending",
            dry_run=0,
        )
        row3, created3 = commit_notify_log_idempotent(s, real_row_2)
        assert created3 is False
        assert row3.content == "real content"


@pytest.mark.unit
def test_list_pending_cancels_stale_warns_and_enforces_push_allowlist():
    """B.3 & B.4: >24h warns become cancelled; allowlist empty->[], non-empty filters, all->all."""
    db, factory = _make_db()
    now = utc_now_naive()
    with factory() as s:
        stale_warn = DormantNotifyLog(
            bot_id="b_stale",
            owner_id="u_allow",
            entity_id="10001",
            notify_type="warn",
            notify_target="u_allow",
            notify_source="internal_scan",
            content="stale",
            dt="20261219",
            send_status="pending",
            dry_run=0,
            gmt_create=now - timedelta(hours=25),
        )
        fresh_allow = DormantNotifyLog(
            bot_id="b_allow",
            owner_id="u_allow",
            entity_id="10001",
            notify_type="warn",
            notify_target="u_allow",
            notify_source="internal_scan",
            content="fresh allow",
            dt="20261221",
            send_status="pending",
            dry_run=0,
            gmt_create=now - timedelta(hours=2),
        )
        fresh_other = DormantNotifyLog(
            bot_id="b_other",
            owner_id="u_other",
            entity_id="10002",
            notify_type="warn",
            notify_target="u_other",
            notify_source="internal_scan",
            content="fresh other",
            dt="20261221",
            send_status="pending",
            dry_run=0,
            gmt_create=now - timedelta(hours=1),
        )
        s.add_all([stale_warn, fresh_allow, fresh_other])
        s.commit()
        stale_id, allow_id, other_id = stale_warn.id, fresh_allow.id, fresh_other.id

    # 1. Default allowlist with empty owners -> returns [] AND converges stale warn
    svc_empty = DormantInternalService(
        db=db,
        bot_service=MagicMock(),
        scan_policy=_make_policy(push_scope="allowlist", push_allowlist_owners=frozenset()),
    )
    assert svc_empty.list_pending() == []
    with factory() as s:
        assert s.query(DormantNotifyLog).filter_by(id=stale_id).one().send_status == "cancelled"
        assert s.query(DormantNotifyLog).filter_by(id=allow_id).one().send_status == "pending"
        assert s.query(DormantNotifyLog).filter_by(id=other_id).one().send_status == "pending"

    # 2. Allowlist with u_allow -> returns only u_allow; u_other remains pending
    svc_allow = DormantInternalService(
        db=db,
        bot_service=MagicMock(),
        scan_policy=_make_policy(
            push_scope="allowlist", push_allowlist_owners=frozenset({"u_allow"})
        ),
    )
    rows = svc_allow.list_pending()
    assert [r["id"] for r in rows] == [allow_id]
    with factory() as s:
        assert s.query(DormantNotifyLog).filter_by(id=other_id).one().send_status == "pending"

    # 3. Explicit push_scope='all' -> returns both fresh rows
    svc_all = DormantInternalService(
        db=db,
        bot_service=MagicMock(),
        scan_policy=_make_policy(push_scope="all", push_allowlist_owners=frozenset()),
    )
    rows_all = svc_all.list_pending()
    assert [r["id"] for r in rows_all] == [allow_id, other_id]


# ---------------------------------------------------------------------------
# C. Unified submit(), async completion, release failure details, manual_ops NULL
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
    )
    summary = await svc.process_run(dry_run=False)
    assert summary.recycled == 1

    # Before worker runs: audit is recycle_submitted and NO recycle notify exists yet.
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

    # Now run the async worker handler to completion.
    with factory() as s:
        bot_row = s.query(BotModel).filter_by(bot_id="b_async", owner_id="u1").one()
        recycle_record = json.loads(bot_row.ext)["recycle"]
    handler = RecycleHandler(operations, passport)
    handler.handle(recycle_record)

    # After worker finishes: Bot is RECYCLED, recycled audit has days_inactive=30,
    # and recycle notification is now enqueued.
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
    )
    recycle_svc = MagicMock(spec=RecycleBotService)
    ops = DormantOpsService(dormant, MagicMock(), recycle_svc)
    ops.recycle_one(bot_id="b_man", owner_id="u1", dry_run=True)

    with factory() as s:
        audit = s.query(DormantCheckAudit).filter_by(bot_id="b_man").one()
        assert audit.source == "manual_ops"
        assert audit.days_inactive is None


# ---------------------------------------------------------------------------
# D. BaaS N*1440 + env, whitelist (bot_id, owner_id), strict bool, lock, snapshot
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scan_passes_n_times_1440_and_env_and_preserves_singleton_defaults():
    """D.1 & D.4: BaaS window is N*1440 with explicit env; singleton _N/_M not mutated."""
    db, factory = _make_db()
    with factory() as s:
        _seed_bot(s, bot_id="b_win", owner_id="u1", entity_id="12345", days_old=30)

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive = AsyncMock(
        return_value=AliveResult(result="true", last_session_time=None)
    )
    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()

    svc = DormantBotService(
        db=db,
        baas_client=baas,
        bot_service=bot_svc,
        recycle_service=MagicMock(spec=RecycleBotService),
        scan_policy=_make_policy(N=14, M=3),
        common_whitelist_service=wl,
        N=7,
        M=2,
    )
    await svc.process_run(dry_run=True)

    baas.check_alive.assert_awaited_once_with(
        bot_id="b_win",
        entity_id="12345",
        minutes=14 * 1440,
        env=get_current_env(),
    )
    # Singleton defaults were not mutated by the per-run policy snapshot.
    assert svc._N == 7
    assert svc._M == 2


@pytest.mark.unit
def test_whitelist_matches_owner_id_not_entity_id():
    """D.2: DormantWhitelist matches (bot_id, owner_id), NOT (bot_id, entity_id)."""
    _, factory = _make_db()
    with factory() as s:
        _seed_bot(s, bot_id="b_keep", owner_id="owner_real", entity_id="111", days_old=40)
        _seed_bot(s, bot_id="b_skip", owner_id="owner_wl", entity_id="222", days_old=40)
        # Wrongly matches entity_id of b_keep -> must NOT exclude b_keep
        s.add(DormantWhitelist(bot_id="b_keep", owner_id="111"))
        # Properly matches (bot_id, owner_id) of b_skip -> MUST exclude b_skip
        s.add(DormantWhitelist(bot_id="b_skip", owner_id="owner_wl"))
        s.commit()

        candidates = filter_candidates(s, 14, env=get_current_env())
        assert [c.bot_id for c in candidates] == ["b_keep"]


@pytest.mark.unit
def test_strict_as_bool_fail_safe_on_invalid_strings():
    """D.3: invalid bool strings -> dry_run=True, scheduled_scan_enabled=False."""
    common_config = MagicMock()
    common_config.get_config.return_value = {
        "enable": "1",
        "param_value": {
            "dry_run": "maybe",
            "scheduled_scan_enabled": "invalid_bool",
        },
    }
    svc = DormantScanPolicyService(common_config)
    with patch(
        "agentclaw.community.core.bot_dormant.scan_policy.get_current_env",
        return_value="prod",
    ):
        policy = svc.get_policy()
    assert policy.dry_run is True
    assert policy.scheduled_scan_enabled is False


@pytest.mark.unit
def test_trigger_scan_returns_409_when_scan_lock_busy():
    """D.5: trigger-scan shares bot_dormant_scan_lock:{env} and returns 409 when busy."""
    app = FastAPI()
    app.include_router(dormant_router_module.internal_router)
    app.dependency_overrides[verify_dormant_internal_token] = (
        lambda authorization=None: None
    )
    bot_svc = MagicMock(spec=DormantBotService)
    bot_svc.acquire_scan_lock.return_value = None

    injector = Injector()
    injector.binder.bind(DormantBotService, InstanceProvider(bot_svc), scope=singleton)
    attach_injector(app, injector)
    client = TestClient(app)

    resp = client.post(
        "/api/internal/dormant/trigger-scan",
        headers={"Authorization": "Bearer tok"},
    )
    assert resp.status_code == 409
    assert "already in progress" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# E. Passport freeze failure observability + clear on activation unfreeze
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_sync_passport_freeze_failure_marks_ext_and_writes_audit_and_activation_clears():
    """E: sync recycle records ext marker + error audit; activation unfreeze clears marker."""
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
        ext = json.loads(bot_row.ext or "{}")
        assert ext["dormant_passport_freeze"]["status"] == "failed"
        assert "passport rpc 503" in ext["dormant_passport_freeze"]["error"]
        err_audit = (
            s.query(DormantCheckAudit)
            .filter_by(bot_id="b_pf", check_result="error")
            .one()
        )
        assert "PASSPORT_FREEZE_FAILED" in (err_audit.error_msg or "")

    # Now activate -> unfreeze succeeds -> marker is cleared!
    store = RecycleRepository(
        db,
        "agentclaw",
        validate_activation=lambda bot: validate_activation(bot, lambda _e: False),
    )
    passport.unfreeze_agent_passport.return_value = None
    passport.query_token.return_value = "tok-ok"
    activate_svc = ActivateBotService(
        bot_service=bot_svc, passport_plugin=passport, activation_control=store
    )
    activate_svc._reactivate_async("b_pf", "u1", "u1")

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


# ---------------------------------------------------------------------------
# Additional coverage: scan_policy parsing, scan_lock renewal, baas env, ops error
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_scan_policy_parses_gate_push_scope_and_allowlist_valid_and_invalid():
    """Exercise valid and invalid parsing for gate_effective_from, push_scope, allowlist."""
    common_config = MagicMock()
    common_config.get_config.return_value = {
        "enable": "1",
        "param_value": {
            "scheduled_scan_enabled": "true",
            "dry_run": "false",
            "gate_effective_from": "2026-12-21T08:00:00+08:00",
            "push_scope": "all",
            "push_allowlist_owners": [" u1 ", "u2", "", 123],
        },
    }
    svc = DormantScanPolicyService(common_config)
    with patch(
        "agentclaw.community.core.bot_dormant.scan_policy.get_current_env",
        return_value="prod",
    ):
        policy = svc.get_policy()
    assert policy.gate_effective_from == datetime(2026, 12, 21, 0, 0, 0)
    assert policy.push_scope == "all"
    assert policy.push_allowlist_owners == frozenset({"u1", "u2"})

    # Invalid values fail-safe cleanly.
    common_config.get_config.return_value = {
        "enable": "1",
        "param_value": {
            "gate_effective_from": "not-a-date",
            "push_scope": "everyone",
            "push_allowlist_owners": "not-a-list",
        },
    }
    with patch(
        "agentclaw.community.core.bot_dormant.scan_policy.get_current_env",
        return_value="prod",
    ):
        bad = svc.get_policy()
    assert bad.gate_effective_from is None
    assert bad.push_scope == "allowlist"
    assert bad.push_allowlist_owners == frozenset()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scan_lock_acquire_renew_and_release(monkeypatch):
    """Exercise DormantBotService scan lock lifecycle and periodic renewal."""
    import asyncio
    from agentclaw.community.core.bot_dormant import scan_lock as scan_lock_mod

    monkeypatch.setattr(scan_lock_mod, "SCAN_LOCK_RENEW_INTERVAL", 0.01)

    cache = MagicMock()
    cache.acquire_lock.side_effect = ["tok-1", None]
    cache.renew_lock_strict.return_value = True

    db, _ = _make_db()
    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()
    svc = DormantBotService(
        db=db,
        baas_client=AsyncMock(spec=BaasDormantClient),
        bot_service=MagicMock(),
        recycle_service=MagicMock(spec=RecycleBotService),
        scan_policy=_make_policy(),
        common_whitelist_service=wl,
        cache=cache,
    )

    acquired = svc.acquire_scan_lock()
    assert acquired is not None
    lock_key, token = acquired
    assert token == "tok-1"
    assert svc.acquire_scan_lock() is None  # second acquire busy

    async def _slow_run(**_kw):
        await asyncio.sleep(0.03)
        return MagicMock()

    svc.process_run = AsyncMock(side_effect=_slow_run)
    await svc.process_run_with_lock(
        lock_key=lock_key, lock_token=token, dry_run=True, run_id="r1"
    )
    assert cache.renew_lock_strict.call_count >= 1
    cache.release_lock.assert_called_once_with(lock_key, "tok-1")

    # release_scan_lock swallows release exceptions gracefully.
    cache.release_lock.side_effect = RuntimeError("redis down")
    svc.release_scan_lock(lock_key, "tok-1")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_baas_client_forwards_env_query_param():
    """D.1: BaasDormantClient.check_alive includes env in query params when supplied."""
    http = MagicMock()
    resp = MagicMock()
    resp.json.return_value = {
        "code": 0,
        "data": {"overall_alive": False, "devices": []},
    }
    http.get.return_value = resp

    client = BaasDormantClient(http_client=http)
    res = await client.check_alive(
        bot_id="b1", entity_id="123", minutes=14 * 1440, env="pre"
    )
    assert res.result == "false"
    call_kwargs = http.get.call_args.kwargs
    assert call_kwargs["params"] == {
        "bot_id": "b1",
        "entity_id": "123",
        "minutes": 14 * 1440,
        "env": "pre",
    }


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
