"""Tests for stale REACTIVATING claim lease recovery (Part F)."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import json
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.bot_dormant.activate_service import (
    ActivateBotService,
    validate_activation,
)
from agentclaw.community.core.repository.implementations.bot.recycle import (
    REACTIVATING_CLAIM_LEASE_SECONDS,
    RecycleRepository,
)
from agentclaw.community.plugin_api.models import Base, BotModel
from agentclaw.community.utils.env_utils import get_current_env


class _FakeDB:
    def __init__(self, factory) -> None:
        self._factory = factory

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


def _setup():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    db = _FakeDB(factory)
    store = RecycleRepository(
        db,
        "agentclaw",
        validate_activation=lambda bot: validate_activation(bot, lambda _e: False),
    )
    return db, factory, store


def _seed_bot(factory, *, bot_id="b1", owner_id="u1", status="RECYCLED", binding_id=None, ext=None):
    now = datetime(2026, 12, 21, 10, 0, 0)
    with factory() as s:
        s.add(
            BotModel(
                bot_id=bot_id,
                entity_id="10001",
                entity_type="staff",
                creator_id=owner_id,
                owner_id=owner_id,
                bot_name="Bot",
                bot_type="personal",
                active_engine="openclaw",
                status=status,
                binding_id=binding_id,
                ext=json.dumps(ext) if ext is not None else None,
                is_delete=0,
                env=get_current_env(),
                gmt_create=now - timedelta(days=20),
                gmt_modified=now,
            )
        )
        s.commit()


@pytest.mark.unit
def test_claim_activation_records_claimed_at_and_blocks_within_lease(monkeypatch):
    _, factory, store = _setup()
    _seed_bot(factory, status="RECYCLED")
    t0 = datetime(2026, 12, 21, 10, 0, 0)
    monkeypatch.setattr(
        "agentclaw.community.core.repository.implementations.bot.recycle.utc_now_naive",
        lambda: t0,
    )

    status, claimed, claim_id = store.claim_activation("b1", "u1")
    assert (status, claimed) == ("REACTIVATING", True)
    assert claim_id
    with factory() as s:
        row = s.query(BotModel).filter_by(bot_id="b1", owner_id="u1").one()
        ext = json.loads(row.ext)
        assert ext["dormant_reactivation"]["claimed_at"] == t0.isoformat()
        assert ext["dormant_reactivation"]["claim_id"] == claim_id

    # Still within 15-minute lease -> idempotent no-op
    monkeypatch.setattr(
        "agentclaw.community.core.repository.implementations.bot.recycle.utc_now_naive",
        lambda: t0 + timedelta(seconds=REACTIVATING_CLAIM_LEASE_SECONDS - 1),
    )
    assert store.claim_activation("b1", "u1") == ("REACTIVATING", False, None)


@pytest.mark.unit
def test_claim_activation_reclaims_stale_reactivating_without_binding_and_is_idempotent(
    monkeypatch,
):
    _, factory, store = _setup()
    t0 = datetime(2026, 12, 21, 10, 0, 0)
    _seed_bot(
        factory,
        status="REACTIVATING",
        binding_id=None,
        ext={"dormant_reactivation": {"claimed_at": t0.isoformat()}},
    )

    t1 = t0 + timedelta(seconds=REACTIVATING_CLAIM_LEASE_SECONDS + 5)
    monkeypatch.setattr(
        "agentclaw.community.core.repository.implementations.bot.recycle.utc_now_naive",
        lambda: t1,
    )

    # First caller after lease expiry reclaims and refreshes claimed_at + claim_id.
    status, claimed, claim_id = store.claim_activation("b1", "u1")
    assert (status, claimed) == ("REACTIVATING", True)
    assert claim_id
    with factory() as s:
        row = s.query(BotModel).filter_by(bot_id="b1", owner_id="u1").one()
        ext = json.loads(row.ext)
        assert ext["dormant_reactivation"]["claimed_at"] == t1.isoformat()
        assert ext["dormant_reactivation"]["claim_id"] == claim_id

    # Concurrent / immediate second caller sees refreshed lease -> False.
    assert store.claim_activation("b1", "u1") == ("REACTIVATING", False, None)


@pytest.mark.unit
def test_claim_activation_never_reclaims_reactivating_with_binding(monkeypatch):
    _, factory, store = _setup()
    t0 = datetime(2026, 12, 21, 10, 0, 0)
    _seed_bot(
        factory,
        status="REACTIVATING",
        binding_id=42,
        ext={"dormant_reactivation": {"claimed_at": t0.isoformat()}},
    )

    t1 = t0 + timedelta(hours=2)
    monkeypatch.setattr(
        "agentclaw.community.core.repository.implementations.bot.recycle.utc_now_naive",
        lambda: t1,
    )
    assert store.claim_activation("b1", "u1") == ("REACTIVATING", False, None)


@pytest.mark.unit
def test_activate_service_re_dispatches_background_thread_on_stale_reclaim(monkeypatch):
    _, factory, store = _setup()
    t0 = datetime(2026, 12, 21, 10, 0, 0)
    _seed_bot(
        factory,
        status="REACTIVATING",
        binding_id=None,
        ext={"dormant_reactivation": {"claimed_at": t0.isoformat()}},
    )

    t1 = t0 + timedelta(seconds=REACTIVATING_CLAIM_LEASE_SECONDS + 60)
    monkeypatch.setattr(
        "agentclaw.community.core.repository.implementations.bot.recycle.utc_now_naive",
        lambda: t1,
    )

    bot_svc = MagicMock()
    bot_svc.is_teclaw_bot.return_value = False
    bot_svc.get_bot.return_value = {
        "bot_id": "b1",
        "owner_id": "u1",
        "bot_type": "personal",
        "active_engine": "openclaw",
        "status": "REACTIVATING",
    }
    passport = MagicMock()
    passport.unfreeze_agent_passport.return_value = None
    passport.query_token.return_value = "tok"

    started = []

    class _SyncThread:
        def __init__(self, target, args=(), daemon=False, **kw):
            self._target = target
            self._args = args

        def start(self):
            started.append(self._args)
            self._target(*self._args)

    monkeypatch.setattr(
        "agentclaw.community.core.bot_dormant.activate_service.threading.Thread",
        _SyncThread,
    )

    svc = ActivateBotService(bot_svc, passport, activation_control=store)
    res = svc.activate(bot_id="b1", owner_id="u1", owner_name="Alice")
    assert res.status == "REACTIVATING"
    assert res.changed is True
    assert len(started) == 1
    bot_svc.start_bot.assert_called_once_with(
        bot_id="b1", user_id="u1", nick_name="Alice"
    )


@pytest.mark.unit
def test_activation_rollback_clears_reactivation_claim_timestamp():
    _, factory, store = _setup()
    _seed_bot(factory, status="RECYCLED")
    status, claimed, claim_id = store.claim_activation("b1", "u1")
    assert (status, claimed) == ("REACTIVATING", True)
    assert claim_id

    with store.activation_rollback("b1", "u1", claim_id=claim_id) as allowed:
        assert allowed is True

    with factory() as s:
        row = s.query(BotModel).filter_by(bot_id="b1", owner_id="u1").one()
        assert row.status == "RECYCLED"
        ext = json.loads(row.ext or "{}")
        assert "dormant_reactivation" not in ext


@pytest.mark.unit
def test_stale_worker_a_rollback_cannot_clobber_reclaimed_worker_b(monkeypatch):
    """Expired worker A arriving late must be rejected by claim_id holder guard."""
    _, factory, store = _setup()
    _seed_bot(factory, status="RECYCLED")

    t0 = datetime(2026, 12, 21, 10, 0, 0)
    monkeypatch.setattr(
        "agentclaw.community.core.repository.implementations.bot.recycle.utc_now_naive",
        lambda: t0,
    )
    status_a, claimed_a, claim_a = store.claim_activation("b1", "u1")
    assert (status_a, claimed_a) == ("REACTIVATING", True)
    assert claim_a

    t1 = t0 + timedelta(seconds=REACTIVATING_CLAIM_LEASE_SECONDS + 10)
    monkeypatch.setattr(
        "agentclaw.community.core.repository.implementations.bot.recycle.utc_now_naive",
        lambda: t1,
    )
    status_b, claimed_b, claim_b = store.claim_activation("b1", "u1")
    assert (status_b, claimed_b) == ("REACTIVATING", True)
    assert claim_b and claim_b != claim_a

    with store.activation_rollback("b1", "u1", claim_id=claim_a) as allowed:
        assert allowed is False

    passport = MagicMock()
    svc = ActivateBotService(MagicMock(), passport, activation_control=store)
    svc._rollback("b1", "u1", freeze=True, claim_id=claim_a)
    passport.freeze_agent_passport.assert_not_called()

    with factory() as s:
        row = s.query(BotModel).filter_by(bot_id="b1", owner_id="u1").one()
        assert row.status == "REACTIVATING"
        ext = json.loads(row.ext)
        assert ext["dormant_reactivation"]["claim_id"] == claim_b
        assert ext["dormant_reactivation"]["claimed_at"] == t1.isoformat()
