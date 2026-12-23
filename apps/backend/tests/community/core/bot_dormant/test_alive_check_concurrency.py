"""Tests for bounded sliding-window concurrent /alive probing in DormantBotService."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta
import gc
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.bot_dormant import scan_lock as scan_lock_mod
from agentclaw.community.core.bot_dormant.baas_client import AliveResult, BaasDormantClient
from agentclaw.community.core.bot_dormant.datetime_utils import utc_now_naive
from agentclaw.community.core.bot_dormant.recycle_service import RecycleBotService
from agentclaw.community.core.bot_dormant.scan_policy import (
    DormantScanPolicy,
    DormantScanPolicyService,
)
from agentclaw.community.core.bot_dormant.service import DormantBotService
from agentclaw.community.core.bot_dormant.sqlite_models import (
    DormantCheckAudit,
    DormantNotifyLog,
)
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
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return _FakeDB(factory), factory


def _seed_bots(session: Session, count: int, *, days_old: int = 30) -> list[str]:
    now = utc_now_naive()
    bot_ids: list[str] = []
    for idx in range(count):
        bot_id = f"bot_{idx:02d}"
        owner_id = f"owner_{idx:02d}"
        bot_ids.append(bot_id)
        session.add(
            BotModel(
                bot_id=bot_id,
                entity_id=str(10000 + idx),
                entity_type="staff",
                creator_id=owner_id,
                owner_id=owner_id,
                bot_name=f"Bot {bot_id}",
                bot_type="personal",
                active_engine="openclaw",
                status="ACTIVE",
                is_delete=0,
                env=get_current_env(),
                gmt_create=now - timedelta(days=days_old),
                gmt_modified=now,
            )
        )
    session.commit()
    return bot_ids


def _make_service(
    db: _FakeDB,
    baas: BaasDormantClient,
    *,
    concurrency: int = 4,
    dry_run: bool = False,
    recycle_svc: RecycleBotService | None = None,
    locks: BotRestartLockRepositoryProtocol | None = None,
) -> DormantBotService:
    policy_svc = MagicMock(spec=DormantScanPolicyService)
    policy = DormantScanPolicy(
        scheduled_scan_enabled=True,
        dry_run=dry_run,
        source="common_config",
        env=get_current_env(),
        inactive_threshold_days=14,
        recycle_grace_days=3,
        gate_effective_from=datetime(2020, 1, 1),
        alive_check_concurrency=concurrency,
    )
    policy_svc.get_policy.return_value = policy
    policy_svc.dry_run.return_value = dry_run

    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False

    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()

    return DormantBotService(
        db=db,
        baas_client=baas,
        bot_service=bot_svc,
        recycle_service=recycle_svc or MagicMock(spec=RecycleBotService),
        scan_policy=policy_svc,
        common_whitelist_service=wl,
        scan_lock_repo=locks or MagicMock(spec=BotRestartLockRepositoryProtocol),
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_bounded_concurrency_runs_in_parallel_within_window(caplog):
    """10 candidates with concurrency=4 run genuinely concurrently and never exceed 4 in flight."""
    db, factory = _make_db()
    with factory() as s:
        bot_ids = _seed_bots(s, 10)

    in_flight = 0
    max_in_flight = 0

    async def _probe(*, bot_id: str, **_kw) -> AliveResult:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            await asyncio.sleep(0.05)
            return AliveResult(result="false", last_session_time=None)
        finally:
            in_flight -= 1

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive.side_effect = _probe

    svc = _make_service(db, baas, concurrency=4, dry_run=True)
    with caplog.at_level(logging.INFO):
        summary = await svc.process_run(dry_run=True, run_id="run-concurrent")

    assert 2 <= max_in_flight <= 4
    assert summary.scanned == 10
    assert summary.warned == 10
    assert summary.errors == 0
    assert any(
        "event=run_start" in r.message and "alive_check_concurrency=4" in r.message
        for r in caplog.records
    )

    with factory() as s:
        audits = s.query(DormantCheckAudit).filter_by(run_id="run-concurrent").all()
        assert len(audits) == 10
        assert {a.bot_id for a in audits} == set(bot_ids)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_concurrency_one_degrades_to_serial():
    """alive_check_concurrency=1 executes strictly one probe at a time."""
    db, factory = _make_db()
    with factory() as s:
        _seed_bots(s, 4)

    in_flight = 0
    max_in_flight = 0

    async def _probe(*, bot_id: str, **_kw) -> AliveResult:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            await asyncio.sleep(0.01)
            return AliveResult(result="true", last_session_time=None)
        finally:
            in_flight -= 1

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive.side_effect = _probe

    svc = _make_service(db, baas, concurrency=1, dry_run=True)
    summary = await svc.process_run(dry_run=True, run_id="run-serial")

    assert max_in_flight == 1
    assert summary.scanned == 4
    assert summary.errors == 0


@pytest.mark.unit
@pytest.mark.asyncio
async def test_no_head_of_line_blocking_fast_candidates_audit_before_slow():
    """Fast candidates complete and persist audits before a slow first candidate finishes."""
    db, factory = _make_db()
    with factory() as s:
        _seed_bots(s, 5)

    fast_done = asyncio.Event()
    fast_completed = 0
    slow_bot_id: str | None = None

    async def _probe(*, bot_id: str, **_kw) -> AliveResult:
        nonlocal fast_completed, slow_bot_id
        if slow_bot_id is None:
            slow_bot_id = bot_id
        if bot_id == slow_bot_id:
            await asyncio.wait_for(fast_done.wait(), timeout=5.0)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        else:
            await asyncio.sleep(0)
            fast_completed += 1
            if fast_completed == 4:
                fast_done.set()
        return AliveResult(result="true", last_session_time=None)

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive.side_effect = _probe

    svc = _make_service(db, baas, concurrency=4, dry_run=True)
    summary = await svc.process_run(dry_run=True, run_id="run-hol")
    assert summary.scanned == 5
    assert summary.errors == 0

    with factory() as s:
        audits = (
            s.query(DormantCheckAudit)
            .filter_by(run_id="run-hol")
            .order_by(DormantCheckAudit.id.asc())
            .all()
        )
        ordered_ids = [a.bot_id for a in audits]
        assert len(ordered_ids) == 5
        assert ordered_ids[-1] == slow_bot_id


@pytest.mark.unit
@pytest.mark.asyncio
async def test_single_candidate_probe_error_isolated():
    """One check_alive RuntimeError writes check_result='error' without affecting other candidates."""
    db, factory = _make_db()
    with factory() as s:
        _seed_bots(s, 6)

    async def _probe(*, bot_id: str, **_kw) -> AliveResult:
        await asyncio.sleep(0.01)
        if bot_id == "bot_02":
            raise RuntimeError("transient client bug")
        return AliveResult(result="true", last_session_time=None)

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive.side_effect = _probe

    svc = _make_service(db, baas, concurrency=4, dry_run=True)
    summary = await svc.process_run(dry_run=True, run_id="run-err")

    assert summary.scanned == 6
    assert summary.errors == 1
    assert summary.skipped == 0

    with factory() as s:
        audits = s.query(DormantCheckAudit).filter_by(run_id="run-err").all()
        by_bot = {a.bot_id: a for a in audits}
        assert len(by_bot) == 6
        assert by_bot["bot_02"].check_result == "error"
        assert by_bot["bot_02"].action_taken == "skipped"
        assert "transient client bug" in (by_bot["bot_02"].error_msg or "")
        for idx in (0, 1, 3, 4, 5):
            assert by_bot[f"bot_{idx:02d}"].check_result == "active"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_lease_loss_cancels_in_flight_probes_without_leaks_or_further_writes(
    monkeypatch,
):
    """Losing the scan lease mid-window aborts immediately, cancels in-flight probes, and writes no recycle."""
    monkeypatch.setattr(scan_lock_mod, "SCAN_LOCK_RENEW_INTERVAL", 0.03)
    db, factory = _make_db()
    now = utc_now_naive()
    with factory() as s:
        bot_ids = _seed_bots(s, 8)
        for idx, bot_id in enumerate(bot_ids):
            s.add(
                DormantNotifyLog(
                    bot_id=bot_id,
                    owner_id=f"owner_{idx:02d}",
                    notify_type="warn",
                    notify_target=f"owner_{idx:02d}",
                    notify_source="internal_scan",
                    dt=(now - timedelta(days=4)).strftime("%Y%m%d"),
                    send_status="sent",
                    dry_run=0,
                    gmt_create=now - timedelta(days=4),
                )
            )
        s.commit()

    locks = MagicMock(spec=BotRestartLockRepositoryProtocol)
    locks.renew.return_value = False
    locks.release.return_value = True

    cancelled_bots: list[str] = []

    async def _slow_probe(*, bot_id: str, **_kw) -> AliveResult:
        try:
            await asyncio.sleep(5.0)
            return AliveResult(result="false", last_session_time=None)
        except asyncio.CancelledError:
            cancelled_bots.append(bot_id)
            raise

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive.side_effect = _slow_probe
    recycle_svc = MagicMock(spec=RecycleBotService)

    loop = asyncio.get_running_loop()
    loop_errors: list[dict] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: loop_errors.append(ctx))
    try:
        svc = _make_service(
            db, baas, concurrency=4, dry_run=False, recycle_svc=recycle_svc, locks=locks,
        )
        with pytest.raises(scan_lock_mod.ScanLeaseLostError):
            await svc.process_run_with_lock(
                env="test",
                lock_token="lease-lost-tok",
                dry_run=False,
                run_id="run-lease-lost",
            )
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(prev_handler)

    assert len(cancelled_bots) == 4
    assert loop_errors == []
    recycle_svc.submit.assert_not_called()
    with factory() as s:
        assert s.query(DormantCheckAudit).filter_by(run_id="run-lease-lost").count() == 0


@pytest.mark.unit
@pytest.mark.asyncio
async def test_external_cancellation_drains_in_flight_probes_cleanly():
    """External task cancellation cancels and drains all in-flight probes with no unretrieved-task warnings."""
    db, factory = _make_db()
    with factory() as s:
        _seed_bots(s, 8)

    started_four = asyncio.Event()
    started_count = 0
    cancelled_bots: list[str] = []

    async def _probe(*, bot_id: str, **_kw) -> AliveResult:
        nonlocal started_count
        started_count += 1
        if started_count == 4:
            started_four.set()
        try:
            await asyncio.sleep(5.0)
            return AliveResult(result="false", last_session_time=None)
        except asyncio.CancelledError:
            cancelled_bots.append(bot_id)
            raise

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive.side_effect = _probe

    loop = asyncio.get_running_loop()
    loop_errors: list[dict] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: loop_errors.append(ctx))
    try:
        svc = _make_service(db, baas, concurrency=4, dry_run=False)
        run_task = asyncio.create_task(svc.process_run(dry_run=False, run_id="run-cancel"))
        await asyncio.wait_for(started_four.wait(), timeout=2.0)
        run_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run_task
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(prev_handler)

    assert len(cancelled_bots) == 4
    assert loop_errors == []
    with factory() as s:
        assert s.query(DormantCheckAudit).filter_by(run_id="run-cancel").count() == 0
        assert s.query(DormantNotifyLog).count() == 0
