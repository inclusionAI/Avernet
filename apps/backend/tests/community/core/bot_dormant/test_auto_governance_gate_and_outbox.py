"""Tests for dormant auto-governance: sent-warn gate, clock/dt consistency, and outbox rules."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from agentclaw.community.core.bot_dormant.baas_client import AliveResult, BaasDormantClient
from agentclaw.community.core.bot_dormant.datetime_utils import parse_dt, utc_now_naive
from agentclaw.community.core.bot_dormant.internal_service import DormantInternalService
from agentclaw.community.core.bot_dormant.notify_log import (
    commit_notify_log_idempotent,
    recycle_notification,
)
from agentclaw.community.core.bot_dormant.recycle_service import RecycleBotService
from agentclaw.community.core.bot_dormant.scan_policy import (
    DormantScanPolicy,
    DormantScanPolicyService,
)
from agentclaw.community.core.bot_dormant.service import DormantBotService
from agentclaw.community.core.bot_dormant.sqlite_models import DormantNotifyLog
from agentclaw.community.core.common_config import CommonWhiteListService
from agentclaw.community.core.repository.protocols.bot import (
    BotRestartLockRepositoryProtocol,
)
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
    now: datetime | None = None,
    ext: dict | None = None,
) -> BotModel:
    base = now or utc_now_naive()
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
        ext=json.dumps(ext) if ext is not None else None,
        is_delete=0,
        env=get_current_env(),
        gmt_create=base - timedelta(days=days_old),
        gmt_modified=base,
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


def _make_dormant_service(
    db: _FakeDB,
    *,
    last_session_time: str | None = None,
    policy: DormantScanPolicyService | None = None,
) -> tuple[DormantBotService, MagicMock]:
    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive = AsyncMock(
        return_value=AliveResult(result="false", last_session_time=last_session_time)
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
        scan_policy=policy or _make_policy(N=14, M=3),
        common_whitelist_service=wl,
        scan_lock_repo=MagicMock(spec=BotRestartLockRepositoryProtocol),
    )
    return svc, recycle_svc


# ---------------------------------------------------------------------------
# A. Sent-warn gate, gate_effective_from fail-safe, clock & dt consistency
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

    svc, recycle_svc = _make_dormant_service(db)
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

    svc, recycle_svc = _make_dormant_service(
        db, policy=_make_policy(N=14, M=3, gate_effective_from=None)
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

    svc, recycle_svc = _make_dormant_service(
        db, policy=_make_policy(N=14, M=3, gate_effective_from=now - timedelta(days=1))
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
async def test_cross_midnight_dt_matches_gmt_create_and_tz_aware_gate_and_stale_ttl(
    monkeypatch,
):
    """Cross-midnight UTC (19:00 UTC == 03:00+08:00 next day): dt, gmt_create, gate, and 24h TTL align."""
    # Simulated 2026-12-21 03:00+08:00 == 2026-12-20 19:00:00 UTC
    frozen_utc = datetime(2026, 12, 20, 19, 0, 0)
    monkeypatch.setattr(
        "agentclaw.community.core.bot_dormant.service.utc_now_naive",
        lambda: frozen_utc,
    )
    monkeypatch.setattr(
        "agentclaw.community.core.bot_dormant.candidates.utc_now_naive",
        lambda: frozen_utc,
    )
    monkeypatch.setattr(
        "agentclaw.community.core.bot_dormant.internal_service.utc_now_naive",
        lambda: frozen_utc,
    )

    db, factory = _make_db()
    with factory() as s:
        _seed_bot(s, bot_id="b_mid", owner_id="u1", days_old=30, now=frozen_utc)

    # gate_effective_from specified in +08:00 and Z both parse to 2026-12-20 19:00:00 UTC
    gate_cst = parse_dt("2026-12-21T03:00:00+08:00")
    gate_z = parse_dt("2026-12-20T19:00:00Z")
    assert gate_cst == gate_z == frozen_utc

    svc, _ = _make_dormant_service(
        db, policy=_make_policy(N=14, M=3, gate_effective_from=gate_cst)
    )
    await svc.process_run(dry_run=False)

    with factory() as s:
        warn_row = s.query(DormantNotifyLog).filter_by(bot_id="b_mid").one()
        assert warn_row.gmt_create == frozen_utc
        assert warn_row.dt == "20261220"

    # recycle_notification also derives dt from the same clock, never local date.today()
    rec_row = recycle_notification(
        bot_id="b_mid",
        owner_id="u1",
        bot_name="Bot b_mid",
        action_link_pattern="",
        now=frozen_utc,
    )
    assert rec_row.gmt_create == frozen_utc
    assert rec_row.dt == "20261220"

    # 24h stale TTL uses the same utc_now_naive() clock:
    # at +23h59m still pending; at +24h01m cancelled as stale.
    monkeypatch.setattr(
        "agentclaw.community.core.bot_dormant.internal_service.utc_now_naive",
        lambda: frozen_utc + timedelta(hours=23, minutes=59),
    )
    internal_svc = DormantInternalService(
        db=db,
        bot_service=MagicMock(),
        scan_policy=_make_policy(push_scope="all"),
    )
    assert len(internal_svc.list_pending(dt="20261220")) == 1

    monkeypatch.setattr(
        "agentclaw.community.core.bot_dormant.internal_service.utc_now_naive",
        lambda: frozen_utc + timedelta(hours=24, minutes=1),
    )
    assert internal_svc.list_pending(dt="20261220") == []
    with factory() as s:
        assert s.query(DormantNotifyLog).filter_by(bot_id="b_mid").one().send_status == "cancelled"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_user_return_resets_governance_segment_on_sent_warn():
    """A.1: a sent warn earlier than last_active is ignored after user returns."""
    db, factory = _make_db()
    now = utc_now_naive()
    with factory() as s:
        _seed_bot(s, bot_id="b_ret", owner_id="u1", days_old=60)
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

    svc, recycle_svc = _make_dormant_service(
        db,
        last_session_time=(now - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S"),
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

    svc, _ = _make_dormant_service(db)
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

    svc_all = DormantInternalService(
        db=db,
        bot_service=MagicMock(),
        scan_policy=_make_policy(push_scope="all", push_allowlist_owners=frozenset()),
    )
    rows_all = svc_all.list_pending()
    assert [r["id"] for r in rows_all] == [allow_id, other_id]
