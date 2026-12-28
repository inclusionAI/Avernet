"""Unit and regression tests for cooldown day startup-jitter tolerance."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from agentclaw.community.core.bot_dormant import candidates as candidates_mod
from agentclaw.community.core.bot_dormant import service as service_mod
from agentclaw.community.core.bot_dormant.baas_client import (
    AliveResult,
    BaasDormantClient,
)
from agentclaw.community.core.bot_dormant.datetime_utils import (
    COOLDOWN_JITTER_TOLERANCE,
    compute_cooldown_days,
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
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return _FakeDB(factory), factory


def _seed_bot(
    session: Session,
    *,
    bot_id: str,
    owner_id: str,
    created_at: datetime,
) -> BotModel:
    bot = BotModel(
        bot_id=bot_id,
        entity_id="10001",
        entity_type="staff",
        creator_id=owner_id,
        owner_id=owner_id,
        bot_name=f"Bot {bot_id}",
        bot_type="personal",
        active_engine="openclaw",
        status="ACTIVE",
        ext=None,
        is_delete=0,
        env=get_current_env(),
        gmt_create=created_at,
        gmt_modified=created_at,
    )
    session.add(bot)
    session.commit()
    return bot


def _make_policy(
    *,
    N: int = 14,
    M: int = 3,
    gate_effective_from: datetime = datetime(2020, 1, 1),
) -> DormantScanPolicyService:
    svc = MagicMock(spec=DormantScanPolicyService)
    policy = DormantScanPolicy(
        scheduled_scan_enabled=True,
        dry_run=False,
        source="common_config",
        env=get_current_env(),
        inactive_threshold_days=N,
        recycle_grace_days=M,
        gate_effective_from=gate_effective_from,
        push_scope="all",
        push_allowlist_owners=frozenset(),
    )
    svc.get_policy.return_value = policy
    svc.dry_run.return_value = False
    return svc


def _make_service(
    db: _FakeDB,
    *,
    N: int = 14,
    M: int = 3,
) -> tuple[DormantBotService, MagicMock]:
    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive = AsyncMock(
        return_value=AliveResult(result="false", last_session_time=None)
    )
    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    recycle_svc = MagicMock(spec=RecycleBotService)
    recycle_svc.submit.return_value = {"changed": True}
    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()
    svc = DormantBotService(
        db=db,
        baas_client=baas,
        bot_service=bot_svc,
        recycle_service=recycle_svc,
        scan_policy=_make_policy(N=N, M=M),
        common_whitelist_service=wl,
        scan_lock_repo=MagicMock(spec=BotRestartLockRepositoryProtocol),
    )
    return svc, recycle_svc


# ---------------------------------------------------------------------------
# 1. Pure function boundary tests: compute_cooldown_days
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_compute_cooldown_days_none_and_non_positive():
    base = datetime(2026, 12, 20, 19, 0, 1)
    assert COOLDOWN_JITTER_TOLERANCE == timedelta(minutes=10)
    assert compute_cooldown_days(base, None) == 0
    assert compute_cooldown_days(base, base) == 0
    assert compute_cooldown_days(base - timedelta(seconds=1), base) == 0
    assert compute_cooldown_days(base - timedelta(hours=2), base) == 0


@pytest.mark.unit
@pytest.mark.parametrize(
    ("elapsed", "expected"),
    [
        # Same-day repeated scans / short cross-midnight intervals stay at 0
        (timedelta(hours=11), 0),
        (timedelta(hours=3, minutes=30), 0),
        # Day 1/2/3 scans starting 1 second early tolerate jitter
        (timedelta(hours=23, minutes=59, seconds=59), 1),
        (timedelta(days=1, hours=23, minutes=59, seconds=59), 2),
        (timedelta(days=2, hours=23, minutes=59, seconds=59), 3),
        # Exact 10-minute tolerance boundary: 9m59s & 10m00s early vs 10m01s early
        (timedelta(days=2, hours=23, minutes=50, seconds=1), 3),
        (timedelta(days=2, hours=23, minutes=50, seconds=0), 3),
        (timedelta(days=2, hours=23, minutes=49, seconds=59), 2),
        # 1 hour early must NOT round up to 3 (no premature recycle)
        (timedelta(days=2, hours=23), 2),
    ],
)
def test_compute_cooldown_days_boundaries(elapsed: timedelta, expected: int):
    first_warn_dt = datetime(2026, 12, 20, 19, 0, 1)
    now = first_warn_dt + elapsed
    assert compute_cooldown_days(now, first_warn_dt) == expected


# ---------------------------------------------------------------------------
# 2. End-to-end regression tests: DormantBotService.process_run
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_process_run_day2_one_second_early_warns_remaining_1_day(
    monkeypatch: pytest.MonkeyPatch,
):
    """Day 0 19:00:01 UTC -> Day 2 19:00:00 UTC yields cooldown_days=2 ('1 天后')."""
    day0_warn = datetime(2026, 12, 20, 19, 0, 1)
    day2_now = datetime(2026, 12, 22, 19, 0, 0)

    monkeypatch.setattr(service_mod, "utc_now_naive", lambda: day2_now)
    monkeypatch.setattr(candidates_mod, "utc_now_naive", lambda: day2_now)

    db, factory = _make_db()
    with factory() as s:
        _seed_bot(
            s,
            bot_id="b_day2",
            owner_id="u1",
            created_at=day0_warn - timedelta(days=30),
        )
        s.add(
            DormantNotifyLog(
                bot_id="b_day2",
                owner_id="u1",
                entity_id="10001",
                notify_type="warn",
                notify_target="u1",
                notify_source="internal_scan",
                content="day0 warn",
                dt=day0_warn.strftime("%Y%m%d"),
                send_status="sent",
                dry_run=0,
                gmt_create=day0_warn,
            )
        )
        s.commit()

    svc, recycle_svc = _make_service(db, N=14, M=3)
    summary = await svc.process_run(dry_run=False)

    assert summary.warned == 1
    assert summary.recycled == 0
    recycle_svc.submit.assert_not_called()

    with factory() as s:
        pending_warn = (
            s.query(DormantNotifyLog)
            .filter_by(
                bot_id="b_day2",
                notify_type="warn",
                send_status="pending",
            )
            .one()
        )
        assert "将在 1 天后被自动回收" in pending_warn.content
        assert "将在 2 天后被自动回收" not in pending_warn.content


@pytest.mark.unit
@pytest.mark.asyncio
async def test_process_run_day3_one_second_early_triggers_recycle(
    monkeypatch: pytest.MonkeyPatch,
):
    """Day 0 19:00:01 UTC -> Day 3 19:00:00 UTC meets cooldown_days >= 3 and recycles."""
    day0_warn = datetime(2026, 12, 20, 19, 0, 1)
    day3_now = datetime(2026, 12, 23, 19, 0, 0)

    monkeypatch.setattr(service_mod, "utc_now_naive", lambda: day3_now)
    monkeypatch.setattr(candidates_mod, "utc_now_naive", lambda: day3_now)

    db, factory = _make_db()
    with factory() as s:
        _seed_bot(
            s,
            bot_id="b_day3",
            owner_id="u1",
            created_at=day0_warn - timedelta(days=30),
        )
        s.add(
            DormantNotifyLog(
                bot_id="b_day3",
                owner_id="u1",
                entity_id="10001",
                notify_type="warn",
                notify_target="u1",
                notify_source="internal_scan",
                content="day0 warn",
                dt=day0_warn.strftime("%Y%m%d"),
                send_status="sent",
                dry_run=0,
                gmt_create=day0_warn,
            )
        )
        s.commit()

    svc, recycle_svc = _make_service(db, N=14, M=3)
    summary = await svc.process_run(dry_run=False)

    assert summary.warned == 0
    assert summary.recycled == 1
    recycle_svc.submit.assert_called_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_process_run_2d23h_does_not_trigger_premature_recycle(
    monkeypatch: pytest.MonkeyPatch,
):
    """At 2d 23h after first warn, cooldown_days stays 2 and must not recycle."""
    day0_warn = datetime(2026, 12, 20, 19, 0, 1)
    early_now = day0_warn + timedelta(days=2, hours=23)

    monkeypatch.setattr(service_mod, "utc_now_naive", lambda: early_now)
    monkeypatch.setattr(candidates_mod, "utc_now_naive", lambda: early_now)

    db, factory = _make_db()
    with factory() as s:
        _seed_bot(
            s,
            bot_id="b_early",
            owner_id="u1",
            created_at=day0_warn - timedelta(days=30),
        )
        s.add(
            DormantNotifyLog(
                bot_id="b_early",
                owner_id="u1",
                entity_id="10001",
                notify_type="warn",
                notify_target="u1",
                notify_source="internal_scan",
                content="day0 warn",
                dt=day0_warn.strftime("%Y%m%d"),
                send_status="sent",
                dry_run=0,
                gmt_create=day0_warn,
            )
        )
        s.commit()

    svc, recycle_svc = _make_service(db, N=14, M=3)
    summary = await svc.process_run(dry_run=False)

    assert summary.warned == 1
    assert summary.recycled == 0
    recycle_svc.submit.assert_not_called()
