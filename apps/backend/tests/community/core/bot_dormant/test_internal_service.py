"""Unit tests for DormantInternalService."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session

from agentclaw.community.core.bot_dormant.datetime_utils import utc_now_naive
from agentclaw.community.core.bot_dormant.internal_service import DormantInternalService
from agentclaw.community.core.bot_dormant.scan_policy import (
    DormantScanPolicy,
    DormantScanPolicyService,
)
from agentclaw.community.core.bot_dormant.sqlite_models import DormantNotifyLog
from agentclaw.community.plugin_api.models import Base, BotModel


def _make_policy_service(
    *,
    push_scope: str = "all",
    push_allowlist_owners: frozenset[str] = frozenset(),
    gate_effective_from: datetime | None = None,
) -> DormantScanPolicyService:
    svc = MagicMock(spec=DormantScanPolicyService)
    svc.get_policy.return_value = DormantScanPolicy(
        scheduled_scan_enabled=True,
        dry_run=False,
        source="common_config",
        env="test",
        push_scope=push_scope,
        push_allowlist_owners=push_allowlist_owners,
        gate_effective_from=gate_effective_from,
    )
    return svc


def _make_svc(
    session: Session,
    *,
    push_scope: str = "all",
    push_allowlist_owners: frozenset[str] = frozenset(),
    gate_effective_from: datetime | None = None,
) -> DormantInternalService:
    return DormantInternalService(
        db=FakeDB(session),
        bot_service=MagicMock(),
        scan_policy=_make_policy_service(
            push_scope=push_scope,
            push_allowlist_owners=push_allowlist_owners,
            gate_effective_from=gate_effective_from,
        ),
    )


def _make_session() -> Session:
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    return SessionLocal()


class FakeDB:
    def __init__(self, session: Session) -> None:
        self._session = session

    @contextmanager
    def orm_session(self):
        yield self._session


def _insert_bot(
    session, bot_id: str, status: str = "RECYCLED", owner_id: str = "ow",
    entity_id: str = "123", *, env: str | None = None, is_delete: int = 0,
    gmt_modified: datetime | None = None,
) -> None:
    now = datetime.now()
    kwargs = dict(
        bot_id=bot_id, entity_id=entity_id, entity_type="staff",
        creator_id=owner_id, owner_id=owner_id, bot_name=bot_id,
        bot_type="personal", status=status, is_delete=is_delete,
        gmt_create=now, gmt_modified=gmt_modified or now,
    )
    if env is not None:
        kwargs["env"] = env
    session.add(BotModel(**kwargs))
    session.commit()


def _insert_notify(
    session, *, bot_id: str, owner_id: str = "ow", notify_type: str = "warn",
    send_status: str = "pending", dry_run: int = 0,
    gmt_create: datetime | None = None,
    error_msg: str | None = None,
) -> int:
    row = DormantNotifyLog(
        bot_id=bot_id, owner_id=owner_id, entity_id="123",
        notify_type=notify_type,
        notify_target="ow_staff", notify_source="internal_scan",
        content=f"hello {bot_id}", dt="20260623",
        send_status=send_status, dry_run=dry_run,
        gmt_create=gmt_create or utc_now_naive(),
        error_msg=error_msg,
    )
    session.add(row)
    session.commit()
    return row.id


# ---------------------------------------------------------------------------
# list_pending
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_list_pending_returns_only_pending_non_dryrun():
    session = _make_session()
    _insert_bot(session, "bot_a", status="ACTIVE")
    _insert_bot(session, "bot_a2", status="ACTIVE")
    _insert_bot(session, "bot_a3", status="ACTIVE")
    pending_id = _insert_notify(session, bot_id="bot_a", notify_type="warn",
                                send_status="pending", dry_run=0)
    _insert_notify(session, bot_id="bot_a2", notify_type="warn",
                   send_status="sent", dry_run=0)
    _insert_notify(session, bot_id="bot_a3", notify_type="warn",
                   send_status="pending", dry_run=1)  # dry_run skipped

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)
    assert [r["id"] for r in rows] == [pending_id]


@pytest.mark.unit
def test_list_pending_include_dry_run_returns_dryrun_rows():
    """include_dry_run=True: dry_run=1 rows are returned too (pre/dev test path)."""
    session = _make_session()
    _insert_bot(session, "bot_dr1", status="ACTIVE")
    _insert_bot(session, "bot_dr2", status="ACTIVE")
    real_id = _insert_notify(session, bot_id="bot_dr1", dry_run=0)
    dry_id = _insert_notify(session, bot_id="bot_dr2", dry_run=1)

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10, include_dry_run=True)
    ids = sorted(r["id"] for r in rows)
    assert ids == sorted([real_id, dry_id])


@pytest.mark.unit
def test_list_pending_filters_recycle_when_bot_not_recycled_anymore():
    """A recycle notification whose bot was meanwhile reactivated must be
    cancelled (not returned)."""
    session = _make_session()
    _insert_bot(session, "bot_b", status="ACTIVE")  # NOT RECYCLED anymore
    nid = _insert_notify(session, bot_id="bot_b", notify_type="recycle",
                         send_status="pending")

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)
    assert rows == []
    # Row was marked cancelled
    row = (session.query(DormantNotifyLog)
           .filter(DormantNotifyLog.id == nid).first())
    assert row.send_status == "cancelled"


@pytest.mark.unit
def test_list_pending_returns_recycle_when_bot_is_recycled():
    session = _make_session()
    _insert_bot(session, "bot_c", status="RECYCLED")
    nid = _insert_notify(session, bot_id="bot_c", notify_type="recycle",
                         send_status="pending")

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)
    assert [r["id"] for r in rows] == [nid]


@pytest.mark.unit
def test_list_pending_filters_recycle_when_bot_missing():
    """No matching BotModel row → also cancelled."""
    session = _make_session()
    nid = _insert_notify(session, bot_id="ghost", notify_type="recycle",
                         send_status="pending")

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)
    assert rows == []
    row = (session.query(DormantNotifyLog)
           .filter(DormantNotifyLog.id == nid).first())
    assert row.send_status == "cancelled"


@pytest.mark.unit
def test_list_pending_recycle_gate_isolates_default_bot_per_owner():
    """bot_id='default' is per-owner; the recycle gate must match (bot_id,
    owner_id), not bot_id alone, or else owner A's gate decision leaks
    onto owner B's default bot.

    Setup:
      - owner A has a default bot still ACTIVE (the recycle notify must
        be cancelled)
      - owner B has a default bot already RECYCLED (the recycle notify
        must be returned to the in-container sender)

    A bot_id-only gate would pick whichever default bot the DB returned
    first and apply that single status to both notifies — wrong.
    """
    session = _make_session()
    # Distinct entity_id per owner, as a personal bot really has: the two rows
    # share bot_id="default" but are different bots, and
    # uk_bot_id_entity_id_env_tenant is what says so.
    _insert_bot(session, "default", owner_id="ownerA", status="ACTIVE",
                entity_id="entA")
    _insert_bot(session, "default", owner_id="ownerB", status="RECYCLED",
                entity_id="entB")
    a_nid = _insert_notify(session, bot_id="default", owner_id="ownerA",
                           notify_type="recycle", send_status="pending")
    b_nid = _insert_notify(session, bot_id="default", owner_id="ownerB",
                           notify_type="recycle", send_status="pending")

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)

    # Only owner B's recycle notify survives the gate
    assert [r["id"] for r in rows] == [b_nid]

    a_row = (session.query(DormantNotifyLog)
             .filter(DormantNotifyLog.id == a_nid).first())
    b_row = (session.query(DormantNotifyLog)
             .filter(DormantNotifyLog.id == b_nid).first())
    assert a_row.send_status == "cancelled"
    assert b_row.send_status == "pending"


@pytest.mark.unit
def test_list_pending_recycle_gate_ignores_other_env_active_row(monkeypatch):
    """Cross-env isolation: pre ACTIVE row (even with newer gmt_modified) must
    not cancel prod RECYCLED notification when current env is prod."""
    monkeypatch.setenv("SERVER_ENV", "prod")
    monkeypatch.delenv("REAL_SERVER_ENV", raising=False)
    monkeypatch.delenv("ALIPAY_APP_ENV", raising=False)

    now = utc_now_naive()
    session = _make_session()
    _insert_bot(
        session, "default", owner_id="200176", entity_id="200176",
        status="ACTIVE", env="pre", gmt_modified=now + timedelta(minutes=5),
    )
    _insert_bot(
        session, "default", owner_id="200176", entity_id="200176",
        status="RECYCLED", env="prod", gmt_modified=now,
    )
    nid = _insert_notify(
        session, bot_id="default", owner_id="200176",
        notify_type="recycle", send_status="pending",
    )

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)
    assert [r["id"] for r in rows] == [nid]

    row = (
        session.query(DormantNotifyLog)
        .filter(DormantNotifyLog.id == nid)
        .first()
    )
    assert row.send_status == "pending"


@pytest.mark.unit
def test_list_pending_recycle_gate_cancels_when_current_env_active_despite_other_env_recycled(
    monkeypatch,
):
    """Reverse cross-env: pre RECYCLED row (even with newer gmt_modified) must
    not keep prod ACTIVE bot's recycle notification alive when current env is prod."""
    monkeypatch.setenv("SERVER_ENV", "prod")
    monkeypatch.delenv("REAL_SERVER_ENV", raising=False)
    monkeypatch.delenv("ALIPAY_APP_ENV", raising=False)

    now = utc_now_naive()
    session = _make_session()
    _insert_bot(
        session, "default", owner_id="200176", entity_id="200176",
        status="RECYCLED", env="pre", gmt_modified=now + timedelta(minutes=5),
    )
    _insert_bot(
        session, "default", owner_id="200176", entity_id="200176",
        status="ACTIVE", env="prod", gmt_modified=now,
    )
    nid = _insert_notify(
        session, bot_id="default", owner_id="200176",
        notify_type="recycle", send_status="pending",
    )

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)
    assert rows == []

    row = (
        session.query(DormantNotifyLog)
        .filter(DormantNotifyLog.id == nid)
        .first()
    )
    assert row.send_status == "cancelled"


@pytest.mark.unit
def test_list_pending_recycle_gate_cancels_when_only_other_env_recycled_row_exists(
    monkeypatch,
):
    """If only another env has a RECYCLED row and current env has none, the
    recycle notification must be cancelled."""
    monkeypatch.setenv("SERVER_ENV", "prod")
    monkeypatch.delenv("REAL_SERVER_ENV", raising=False)
    monkeypatch.delenv("ALIPAY_APP_ENV", raising=False)

    session = _make_session()
    _insert_bot(
        session, "default", owner_id="200176", entity_id="200176",
        status="RECYCLED", env="pre",
    )
    nid = _insert_notify(
        session, bot_id="default", owner_id="200176",
        notify_type="recycle", send_status="pending",
    )

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)
    assert rows == []

    row = (
        session.query(DormantNotifyLog)
        .filter(DormantNotifyLog.id == nid)
        .first()
    )
    assert row.send_status == "cancelled"


@pytest.mark.unit
def test_list_pending_recycle_gate_ignores_soft_deleted_row(monkeypatch):
    """A soft-deleted ACTIVE row in the same env (even with newer gmt_modified)
    must be ignored when a live RECYCLED row exists."""
    monkeypatch.setenv("SERVER_ENV", "prod")
    monkeypatch.delenv("REAL_SERVER_ENV", raising=False)
    monkeypatch.delenv("ALIPAY_APP_ENV", raising=False)

    now = utc_now_naive()
    session = _make_session()
    _insert_bot(
        session, "default", owner_id="200176", entity_id="ent_deleted",
        status="ACTIVE", env="prod", is_delete=1,
        gmt_modified=now + timedelta(minutes=5),
    )
    _insert_bot(
        session, "default", owner_id="200176", entity_id="ent_live",
        status="RECYCLED", env="prod", is_delete=0, gmt_modified=now,
    )
    nid = _insert_notify(
        session, bot_id="default", owner_id="200176",
        notify_type="recycle", send_status="pending",
    )

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)
    assert [r["id"] for r in rows] == [nid]

    row = (
        session.query(DormantNotifyLog)
        .filter(DormantNotifyLog.id == nid)
        .first()
    )
    assert row.send_status == "pending"


@pytest.mark.unit
def test_list_pending_recycle_gate_cancels_when_only_soft_deleted_row_exists(
    monkeypatch,
):
    """If the current env only has a soft-deleted row (even RECYCLED), the
    recycle notification must be cancelled."""
    monkeypatch.setenv("SERVER_ENV", "prod")
    monkeypatch.delenv("REAL_SERVER_ENV", raising=False)
    monkeypatch.delenv("ALIPAY_APP_ENV", raising=False)

    session = _make_session()
    _insert_bot(
        session, "default", owner_id="200176", entity_id="ent_deleted",
        status="RECYCLED", env="prod", is_delete=1,
    )
    nid = _insert_notify(
        session, bot_id="default", owner_id="200176",
        notify_type="recycle", send_status="pending",
    )

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)
    assert rows == []

    row = (
        session.query(DormantNotifyLog)
        .filter(DormantNotifyLog.id == nid)
        .first()
    )
    assert row.send_status == "cancelled"


@pytest.mark.unit
def test_list_pending_cancels_stale_recycle_older_than_72h():
    """Pending recycle notifications older than RECYCLE_STALE_TTL_HOURS (72h)
    are bulk-cancelled, while fresh (< 72h) recycles are still returned."""
    now = utc_now_naive()
    session = _make_session()
    _insert_bot(session, "bot_old_rec", status="RECYCLED")
    _insert_bot(session, "bot_fresh_rec", status="RECYCLED")
    old_id = _insert_notify(
        session,
        bot_id="bot_old_rec",
        notify_type="recycle",
        gmt_create=now - timedelta(hours=73),
    )
    fresh_id = _insert_notify(
        session,
        bot_id="bot_fresh_rec",
        notify_type="recycle",
        gmt_create=now - timedelta(hours=71),
    )
    dry_old_id = _insert_notify(
        session,
        bot_id="bot_dry_rec",
        notify_type="recycle",
        dry_run=1,
        gmt_create=now - timedelta(hours=100),
    )

    svc = _make_svc(session)
    rows = svc.list_pending(limit=10)
    assert [r["id"] for r in rows] == [fresh_id]

    session.expire_all()
    old_row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == old_id).first()
    assert old_row.send_status == "cancelled"
    assert old_row.error_msg == "stale: recycle older than 72h"

    dry_row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == dry_old_id).first()
    assert dry_row.send_status == "pending"


@pytest.mark.unit
def test_list_pending_cancels_pre_cutover_recycle_even_under_empty_allowlist():
    """Pending recycles created before policy.gate_effective_from are
    bulk-cancelled before push-scope filtering so historical backlog cannot
    resurface when switching to push_scope='all'."""
    now = utc_now_naive()
    cutover = now - timedelta(hours=1)
    session = _make_session()
    _insert_bot(session, "bot_pre_cut", status="RECYCLED")
    _insert_bot(session, "bot_post_cut", status="RECYCLED")
    pre_id = _insert_notify(
        session,
        bot_id="bot_pre_cut",
        notify_type="recycle",
        gmt_create=now - timedelta(hours=2),
    )
    post_id = _insert_notify(
        session,
        bot_id="bot_post_cut",
        notify_type="recycle",
        gmt_create=now - timedelta(minutes=30),
    )

    # Empty allowlist still converges pre-cutover recycles before returning [].
    svc_wl = _make_svc(
        session,
        push_scope="allowlist",
        push_allowlist_owners=frozenset(),
        gate_effective_from=cutover,
    )
    assert svc_wl.list_pending(limit=10) == []

    session.expire_all()
    pre_row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == pre_id).first()
    assert pre_row.send_status == "cancelled"
    assert pre_row.error_msg == "stale: recycle before gate_effective_from"

    post_row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == post_id).first()
    assert post_row.send_status == "pending"

    # Switching to push_scope='all' returns only the post-cutover recycle.
    svc_all = _make_svc(session, push_scope="all", gate_effective_from=cutover)
    rows = svc_all.list_pending(limit=10)
    assert [r["id"] for r in rows] == [post_id]


@pytest.mark.unit
def test_list_pending_respects_limit_and_orders_by_gmt_create():
    session = _make_session()
    # Use distinct bot_ids to avoid the UniqueConstraint(bot_id, dt, notify_type)
    bot_ids = [f"bot_d{i}" for i in range(5)]
    for bid in bot_ids:
        _insert_bot(session, bid, status="ACTIVE")
    ids = [_insert_notify(session, bot_id=bid) for bid in bot_ids]

    svc = _make_svc(session)
    rows = svc.list_pending(limit=3)
    assert [r["id"] for r in rows] == ids[:3]


# ---------------------------------------------------------------------------
# mark_sent
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_mark_sent_success_path():
    session = _make_session()
    _insert_bot(session, "bot_e", status="ACTIVE")
    nid = _insert_notify(session, bot_id="bot_e")
    svc = _make_svc(session)
    assert svc.mark_sent(notify_log_id=nid, success=True) == "sent"
    row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == nid).first()
    assert row.send_status == "sent"
    assert row.error_msg is None


@pytest.mark.unit
def test_mark_sent_failure_requires_error_msg():
    svc = _make_svc(_make_session())
    with pytest.raises(ValueError):
        svc.mark_sent(notify_log_id=1, success=False)
    with pytest.raises(ValueError):
        svc.mark_sent(notify_log_id=1, success=False, error_msg="")


@pytest.mark.unit
def test_mark_sent_failure_records_error_msg():
    session = _make_session()
    _insert_bot(session, "bot_f", status="ACTIVE")
    nid = _insert_notify(session, bot_id="bot_f")
    svc = _make_svc(session)
    assert svc.mark_sent(notify_log_id=nid, success=False,
                          error_msg="dingtalk 500") == "failed"
    row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == nid).first()
    assert row.send_status == "failed"
    assert row.error_msg == "dingtalk 500"


@pytest.mark.unit
def test_mark_sent_promotes_failed_to_sent_and_updates_first_warn_dt():
    """failed + success=True promotes to sent, clears error_msg, and makes the
    warn visible to DormantBotService._first_warn_dt."""
    from agentclaw.community.core.bot_dormant.service import DormantBotService

    session = _make_session()
    _insert_bot(session, "bot_retry", status="ACTIVE")
    warn_ts = utc_now_naive() - timedelta(hours=2)
    last_active = warn_ts - timedelta(days=14)
    gate_effective_from = warn_ts - timedelta(days=1)

    nid = _insert_notify(
        session,
        bot_id="bot_retry",
        notify_type="warn",
        send_status="failed",
        dry_run=0,
        gmt_create=warn_ts,
        error_msg="transient timeout",
    )

    dormant_svc = object.__new__(DormantBotService)
    assert (
        dormant_svc._first_warn_dt(
            session,
            bot_id="bot_retry",
            owner_id="ow",
            last_active=last_active,
            gate_effective_from=gate_effective_from,
        )
        is None
    )

    svc = _make_svc(session)
    assert svc.mark_sent(notify_log_id=nid, success=True) == "sent"

    row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == nid).first()
    assert row.send_status == "sent"
    assert row.error_msg is None
    assert (
        dormant_svc._first_warn_dt(
            session,
            bot_id="bot_retry",
            owner_id="ow",
            last_active=last_active,
            gate_effective_from=gate_effective_from,
        )
        == warn_ts
    )


@pytest.mark.unit
def test_mark_sent_failed_with_failure_returns_already_resolved_and_keeps_error():
    session = _make_session()
    _insert_bot(session, "bot_f2", status="ACTIVE")
    nid = _insert_notify(
        session,
        bot_id="bot_f2",
        send_status="failed",
        error_msg="first error",
    )
    svc = _make_svc(session)
    assert (
        svc.mark_sent(notify_log_id=nid, success=False, error_msg="second error")
        == "already_resolved"
    )
    row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == nid).first()
    assert row.send_status == "failed"
    assert row.error_msg == "first error"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("success", "error_msg"),
    [(True, None), (False, "late failure")],
)
def test_mark_sent_sent_is_terminal(success: bool, error_msg: str | None):
    session = _make_session()
    _insert_bot(session, "bot_g", status="ACTIVE")
    nid = _insert_notify(session, bot_id="bot_g", send_status="sent")
    svc = _make_svc(session)
    assert (
        svc.mark_sent(notify_log_id=nid, success=success, error_msg=error_msg)
        == "already_resolved"
    )
    row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == nid).first()
    assert row.send_status == "sent"
    assert row.error_msg is None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("success", "error_msg"),
    [(True, None), (False, "late failure")],
)
def test_mark_sent_cancelled_is_terminal(success: bool, error_msg: str | None):
    session = _make_session()
    _insert_bot(session, "bot_h", status="ACTIVE")
    nid = _insert_notify(
        session,
        bot_id="bot_h",
        send_status="cancelled",
        error_msg="stale: warn older than 24h",
    )
    svc = _make_svc(session)
    assert (
        svc.mark_sent(notify_log_id=nid, success=success, error_msg=error_msg)
        == "already_resolved"
    )
    row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == nid).first()
    assert row.send_status == "cancelled"
    assert row.error_msg == "stale: warn older than 24h"


@pytest.mark.unit
def test_mark_sent_stale_failed_warn_not_promoted():
    """A failed warn older than 24h must NOT promote to sent (prevents backdating cooldown)."""
    session = _make_session()
    _insert_bot(session, "bot_stale_warn", status="ACTIVE")
    now = utc_now_naive()
    stale_ts = now - timedelta(hours=25)
    nid = _insert_notify(
        session,
        bot_id="bot_stale_warn",
        owner_id="ow",
        notify_type="warn",
        send_status="failed",
        error_msg="old gateway timeout",
        gmt_create=stale_ts,
    )

    svc = _make_svc(session)
    assert svc.mark_sent(notify_log_id=nid, success=True) == "already_resolved"

    row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == nid).first()
    assert row.send_status == "failed"
    assert row.error_msg == "old gateway timeout"

    from agentclaw.community.core.bot_dormant.service import DormantBotService

    dormant_svc = object.__new__(DormantBotService)
    assert (
        dormant_svc._first_warn_dt(
            session,
            bot_id="bot_stale_warn",
            owner_id="ow",
            last_active=stale_ts - timedelta(days=15),
            gate_effective_from=stale_ts - timedelta(days=1),
        )
        is None
    )


@pytest.mark.unit
def test_mark_sent_stale_failed_recycle_still_promoted():
    """Non-warn failed notifications (e.g. recycle) may still promote after 24h."""
    session = _make_session()
    _insert_bot(session, "bot_stale_rec", status="RECYCLED")
    stale_ts = utc_now_naive() - timedelta(hours=30)
    nid = _insert_notify(
        session,
        bot_id="bot_stale_rec",
        owner_id="ow",
        notify_type="recycle",
        send_status="failed",
        error_msg="transient failure",
        gmt_create=stale_ts,
    )

    svc = _make_svc(session)
    assert svc.mark_sent(notify_log_id=nid, success=True) == "sent"

    row = session.query(DormantNotifyLog).filter(DormantNotifyLog.id == nid).first()
    assert row.send_status == "sent"
    assert row.error_msg is None


@pytest.mark.unit
def test_mark_sent_not_found():
    svc = _make_svc(_make_session())
    assert svc.mark_sent(notify_log_id=999, success=True) == "not_found"
