"""Tests for dormant auto-governance: policy parsing, BaaS params, whitelist, scan lock, and trigger-scan."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, InstanceProvider, singleton
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from agentclaw.community.adapters.http.bot_dormant import router as dormant_router_module
from agentclaw.community.adapters.http.bot_dormant.auth import verify_dormant_internal_token
from agentclaw.community.core.bot_dormant.baas_client import AliveResult, BaasDormantClient
from agentclaw.community.core.bot_dormant.candidates import filter_candidates
from agentclaw.community.core.bot_dormant.datetime_utils import utc_now_naive
from agentclaw.community.core.bot_dormant.recycle_service import RecycleBotService
from agentclaw.community.core.bot_dormant.scan_policy import (
    DormantScanPolicy,
    DormantScanPolicyService,
)
from agentclaw.community.core.bot_dormant.service import DormantBotService
from agentclaw.community.core.bot_dormant.sqlite_models import DormantWhitelist
from agentclaw.community.core.common_config import CommonWhiteListService
from agentclaw.community.core.repository.implementations.bot.restart_lock import (
    BotRestartLockRepository,
)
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


def _seed_bot(
    session: Session,
    *,
    bot_id: str = "bot1",
    owner_id: str = "owner1",
    entity_id: str = "10001",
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
        status="ACTIVE",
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


def _make_trigger_scan_client(bot_svc: DormantBotService, *, raise_server_exceptions: bool = True) -> TestClient:
    app = FastAPI()
    app.include_router(dormant_router_module.internal_router)
    app.dependency_overrides[verify_dormant_internal_token] = (
        lambda authorization=None: None
    )
    injector = Injector()
    injector.binder.bind(DormantBotService, InstanceProvider(bot_svc), scope=singleton)
    attach_injector(app, injector)
    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


# ---------------------------------------------------------------------------
# D. BaaS N*1440 + env, whitelist (bot_id, owner_id), strict bool, policy parsing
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
        scan_lock_repo=MagicMock(spec=BotRestartLockRepositoryProtocol),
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
    assert svc._N == 7
    assert svc._M == 2


@pytest.mark.unit
def test_whitelist_matches_both_entity_id_and_owner_id():
    """DormantWhitelist protects both entity_id (post-handoff) and legacy owner_id entries."""
    _, factory = _make_db()
    with factory() as s:
        _seed_bot(s, bot_id="b_entity_wl", owner_id="owner_new", entity_id="111", days_old=40)
        _seed_bot(s, bot_id="b_owner_wl", owner_id="owner_wl", entity_id="222", days_old=40)
        _seed_bot(s, bot_id="b_keep", owner_id="owner_other", entity_id="333", days_old=40)
        s.add(DormantWhitelist(bot_id="b_entity_wl", owner_id="111"))
        s.add(DormantWhitelist(bot_id="b_owner_wl", owner_id="owner_wl"))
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


# ---------------------------------------------------------------------------
# Scan lock renewal & trigger-scan thread/lock safety
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scan_lock_acquire_renew_stale_takeover_and_release(monkeypatch):
    """Exercise DB-backed scan lock lifecycle, periodic renewal, and stale takeover."""
    from agentclaw.community.core.bot_dormant import scan_lock as scan_lock_mod
    from agentclaw.community.core.bot_management.repository.models import (
        BotRestartLockModel,
    )

    monkeypatch.setattr(scan_lock_mod, "SCAN_LOCK_RENEW_INTERVAL", 0.3)

    db, factory = _make_db()
    locks = BotRestartLockRepository(db)
    renew_calls = 0
    orig_renew = locks.renew
    loop = asyncio.get_running_loop()
    renewed_once = asyncio.Event()

    def _counting_renew(*args, **kwargs):
        nonlocal renew_calls
        renew_calls += 1
        res = orig_renew(*args, **kwargs)
        loop.call_soon_threadsafe(renewed_once.set)
        return res

    monkeypatch.setattr(locks, "renew", _counting_renew)

    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()
    svc = DormantBotService(
        db=db,
        baas_client=AsyncMock(spec=BaasDormantClient),
        bot_service=MagicMock(),
        recycle_service=MagicMock(spec=RecycleBotService),
        scan_policy=_make_policy(),
        common_whitelist_service=wl,
        scan_lock_repo=locks,
    )

    acquired = svc.acquire_scan_lock(holder="dormant_scan:manual")
    assert acquired is not None
    lock_env, token = acquired
    assert lock_env == get_current_env()
    assert token
    # Second concurrent caller is blocked while the lock is fresh.
    assert svc.acquire_scan_lock(holder="dormant_scan:scheduled") is None

    async def _slow_run(**_kw):
        await asyncio.wait_for(renewed_once.wait(), timeout=5.0)
        return MagicMock()

    svc.process_run = AsyncMock(side_effect=_slow_run)
    await svc.process_run_with_lock(
        env=lock_env, lock_token=token, dry_run=True, run_id="r1"
    )
    assert renew_calls >= 1
    assert (
        locks.get(
            lock_env,
            scan_lock_mod.SCAN_LOCK_ENTITY_ID,
            scan_lock_mod.SCAN_LOCK_BOT_ID,
        )
        is None
    )

    # Stale lock takeover: backdate gmt_modified past SCAN_LOCK_TTL.
    crashed = locks.acquire(
        lock_env,
        scan_lock_mod.SCAN_LOCK_ENTITY_ID,
        scan_lock_mod.SCAN_LOCK_BOT_ID,
        "dormant_scan:crashed",
    )
    assert crashed is not None
    with factory() as s:
        row = s.query(BotRestartLockModel).filter_by(id=crashed.id).one()
        row.gmt_modified = datetime(2020, 1, 1, 0, 0, 0)
        s.commit()

    taken = svc.acquire_scan_lock(holder="dormant_scan:manual")
    assert taken is not None
    taken_env, taken_token = taken
    assert taken_token != crashed.lock_token
    svc.release_scan_lock(taken_env, taken_token)
    assert (
        locks.get(
            taken_env,
            scan_lock_mod.SCAN_LOCK_ENTITY_ID,
            scan_lock_mod.SCAN_LOCK_BOT_ID,
        )
        is None
    )

    # release_scan_lock swallows unexpected DB errors safely.
    broken_locks = MagicMock(spec=BotRestartLockRepositoryProtocol)
    broken_locks.release.side_effect = RuntimeError("db down")
    svc_broken = DormantBotService(
        db=db,
        baas_client=AsyncMock(spec=BaasDormantClient),
        bot_service=MagicMock(),
        recycle_service=MagicMock(spec=RecycleBotService),
        scan_policy=_make_policy(),
        common_whitelist_service=wl,
        scan_lock_repo=broken_locks,
    )
    svc_broken.release_scan_lock(lock_env, "tok-1")


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "renew_effect",
    [
        [False],
        [RuntimeError("db timeout")],
    ],
)
async def test_scan_aborts_immediately_when_lease_renewal_fails(
    monkeypatch, renew_effect
):
    """Lease loss (False or exception) cancels the scan and stops further recycles."""
    from agentclaw.community.core.bot_dormant import scan_lock as scan_lock_mod
    from agentclaw.community.core.bot_dormant.baas_client import AliveResult

    monkeypatch.setattr(scan_lock_mod, "SCAN_LOCK_RENEW_INTERVAL", 0.01)

    locks = MagicMock(spec=BotRestartLockRepositoryProtocol)
    locks.renew.side_effect = renew_effect

    db, factory = _make_db()
    now = datetime(2026, 12, 21, 10, 0, 0)
    monkeypatch.setattr(
        "agentclaw.community.core.bot_dormant.service.utc_now_naive",
        lambda: now,
    )
    monkeypatch.setattr(
        "agentclaw.community.core.bot_dormant.candidates.utc_now_naive",
        lambda: now,
    )
    with factory() as s:
        from agentclaw.community.core.bot_dormant.sqlite_models import DormantNotifyLog
        from agentclaw.community.plugin_api.models import BotModel
        from agentclaw.community.utils.env_utils import get_current_env

        for bid, eid in (("b1", "1001"), ("b2", "1002")):
            s.add(
                BotModel(
                    bot_id=bid,
                    entity_id=eid,
                    entity_type="staff",
                    creator_id="u1",
                    owner_id="u1",
                    bot_name=bid,
                    bot_type="personal",
                    active_engine="openclaw",
                    status="ACTIVE",
                    is_delete=0,
                    env=get_current_env(),
                    gmt_create=now - timedelta(days=20),
                    gmt_modified=now,
                )
            )
            s.add(
                DormantNotifyLog(
                    bot_id=bid,
                    owner_id="u1",
                    entity_id=eid,
                    notify_type="warn",
                    notify_target="u1",
                    notify_source="internal_scan",
                    content="warn",
                    dt="20261217",
                    send_status="sent",
                    dry_run=0,
                    gmt_create=now - timedelta(days=4),
                )
            )
        s.commit()

    async def _slow_alive(**_kw):
        await asyncio.sleep(0.05)
        return AliveResult(result="false", last_session_time=None)

    baas = AsyncMock(spec=BaasDormantClient)
    baas.check_alive.side_effect = _slow_alive
    recycle_svc = MagicMock(spec=RecycleBotService)
    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()
    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False

    svc = DormantBotService(
        db=db,
        baas_client=baas,
        bot_service=bot_svc,
        recycle_service=recycle_svc,
        scan_policy=_make_policy(dry_run=False),
        common_whitelist_service=wl,
        scan_lock_repo=locks,
    )

    with pytest.raises(scan_lock_mod.ScanLeaseLostError):
        await svc.process_run_with_lock(
            env="test",
            lock_token="tok-lost",
            dry_run=False,
            run_id="r-lost",
        )

    recycle_svc.submit.assert_not_called()
    locks.release.assert_called_once_with(
        "test",
        scan_lock_mod.SCAN_LOCK_ENTITY_ID,
        scan_lock_mod.SCAN_LOCK_BOT_ID,
        "tok-lost",
    )


@pytest.mark.unit
def test_trigger_scan_returns_409_when_scan_lock_busy():
    """D.5: trigger-scan shares the DB scan lock with scheduled cron and returns 409 when busy."""
    from agentclaw.community.core.bot_dormant import scan_lock as scan_lock_mod

    db, _ = _make_db()
    locks = BotRestartLockRepository(db)
    # Simulate scheduled cron already holding the shared DB lock.
    held = locks.acquire(
        get_current_env(),
        scan_lock_mod.SCAN_LOCK_ENTITY_ID,
        scan_lock_mod.SCAN_LOCK_BOT_ID,
        "dormant_scan:scheduled",
    )
    assert held is not None

    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()
    bot_svc = DormantBotService(
        db=db,
        baas_client=AsyncMock(spec=BaasDormantClient),
        bot_service=MagicMock(),
        recycle_service=MagicMock(spec=RecycleBotService),
        scan_policy=_make_policy(dry_run=True),
        common_whitelist_service=wl,
        scan_lock_repo=locks,
    )
    client = _make_trigger_scan_client(bot_svc)

    resp = client.post(
        "/api/internal/dormant/trigger-scan",
        headers={"Authorization": "Bearer tok"},
    )
    assert resp.status_code == 409
    assert "already in progress" in resp.json()["detail"]


@pytest.mark.unit
def test_trigger_scan_policy_error_does_not_acquire_or_leak_lock():
    """If is_dry_run() raises, acquire_scan_lock() must NOT be called (no 1800s lock leak)."""
    bot_svc = MagicMock(spec=DormantBotService)
    bot_svc.is_dry_run.side_effect = RuntimeError("config db down")
    client = _make_trigger_scan_client(bot_svc, raise_server_exceptions=False)

    resp = client.post(
        "/api/internal/dormant/trigger-scan",
        headers={"Authorization": "Bearer tok"},
    )
    assert resp.status_code == 500
    bot_svc.acquire_scan_lock.assert_not_called()


@pytest.mark.unit
def test_trigger_scan_thread_start_failure_releases_lock(monkeypatch):
    """If starting the background scan thread fails, release_scan_lock() is called immediately."""
    bot_svc = MagicMock(spec=DormantBotService)
    bot_svc.is_dry_run.return_value = True
    bot_svc.acquire_scan_lock.return_value = ("dev", "tok-fail")

    orig_start = threading.Thread.start

    def _fail_scan_thread_start(self):
        if self.name.startswith("dormant-trigger-scan-"):
            raise RuntimeError("cannot spawn thread")
        return orig_start(self)

    monkeypatch.setattr(threading.Thread, "start", _fail_scan_thread_start)
    client = _make_trigger_scan_client(bot_svc, raise_server_exceptions=False)

    resp = client.post(
        "/api/internal/dormant/trigger-scan",
        headers={"Authorization": "Bearer tok"},
    )
    assert resp.status_code == 500
    bot_svc.release_scan_lock.assert_called_once_with("dev", "tok-fail")


@pytest.mark.unit
def test_trigger_scan_runs_in_daemon_thread_and_releases_lock_on_completion():
    """trigger-scan runs on a dedicated daemon thread and releases the DB lock when finished."""
    from agentclaw.community.core.bot_dormant import scan_lock as scan_lock_mod

    done = threading.Event()
    worker_thread_names: list[str] = []

    db, _ = _make_db()
    locks = BotRestartLockRepository(db)
    orig_release = locks.release

    def _release_and_signal(*args, **kwargs):
        try:
            return orig_release(*args, **kwargs)
        finally:
            done.set()

    locks.release = _release_and_signal

    wl = MagicMock(spec=CommonWhiteListService)
    wl.get_owner_ids.return_value = frozenset()
    svc = DormantBotService(
        db=db,
        baas_client=AsyncMock(spec=BaasDormantClient),
        bot_service=MagicMock(),
        recycle_service=MagicMock(spec=RecycleBotService),
        scan_policy=_make_policy(dry_run=True),
        common_whitelist_service=wl,
        scan_lock_repo=locks,
    )

    async def _fake_run(**_kw):
        worker_thread_names.append(threading.current_thread().name)
        return MagicMock()

    svc.process_run = AsyncMock(side_effect=_fake_run)
    client = _make_trigger_scan_client(svc)

    resp = client.post(
        "/api/internal/dormant/trigger-scan",
        headers={"Authorization": "Bearer tok"},
    )
    assert resp.status_code == 200
    assert done.wait(timeout=5), "background scan thread did not release lock in time"
    assert len(worker_thread_names) == 1
    assert worker_thread_names[0].startswith("dormant-trigger-scan-")
    assert (
        locks.get(
            get_current_env(),
            scan_lock_mod.SCAN_LOCK_ENTITY_ID,
            scan_lock_mod.SCAN_LOCK_BOT_ID,
        )
        is None
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_run_with_scan_lock_renewal_releases_lock_on_external_cancel(monkeypatch):
    """External cancellation must still cancel renew_task and release the DB lock."""
    from agentclaw.community.core.bot_dormant import scan_lock as scan_lock_mod

    monkeypatch.setattr(scan_lock_mod, "SCAN_LOCK_RENEW_INTERVAL", 60.0)
    db, _ = _make_db()
    locks = BotRestartLockRepository(db)
    lease_id = scan_lock_mod.acquire_dormant_scan_lock(locks, "dev", "dormant_scan:manual")
    assert lease_id is not None

    started = asyncio.Event()

    async def _hang() -> None:
        started.set()
        await asyncio.sleep(60)

    outer = asyncio.create_task(
        scan_lock_mod.run_with_scan_lock_renewal(locks, "dev", lease_id, _hang)
    )
    await started.wait()
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer

    assert (
        locks.get(
            "dev",
            scan_lock_mod.SCAN_LOCK_ENTITY_ID,
            scan_lock_mod.SCAN_LOCK_BOT_ID,
        )
        is None
    )
