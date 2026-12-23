"""Unit tests for DormantBotLifecycle.

Lifecycle tests:
  L1 - lock not acquired  → process_run not called, release not called
  L2 - lock acquired      → process_run called, release called with fencing token
  L3 - stale lock present → token-fenced reclaim + process_run called
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agentclaw.community.core.bot_dormant.lifecycle import DormantBotLifecycle
from agentclaw.community.core.bot_dormant.scan_lock import (
    SCAN_LOCK_BOT_ID,
    SCAN_LOCK_ENTITY_ID,
    SCAN_LOCK_TTL,
)
from agentclaw.community.core.bot_management.repository.models import (
    BotRestartLockRecord,
)
from agentclaw.community.core.repository.protocols.bot import (
    BotRestartLockRepositoryProtocol,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_lock_record(
    *, env: str = "test", holder: str = "dormant_scan:scheduled", token: str = "token-abc"
) -> BotRestartLockRecord:
    return BotRestartLockRecord(
        id=1,
        env=env,
        entity_id=SCAN_LOCK_ENTITY_ID,
        bot_id=SCAN_LOCK_BOT_ID,
        holder_user_id=holder,
        lock_token=token,
    )


def _make_lifecycle(
    service=None,
    locks=None,
    scan_policy=None,
) -> DormantBotLifecycle:
    if service is None:
        service = MagicMock()
        service.is_dry_run.return_value = False
        service.process_run = AsyncMock(return_value=None)
    if locks is None:
        locks = MagicMock(spec=BotRestartLockRepositoryProtocol)
    if scan_policy is None:
        scan_policy = MagicMock()
        scan_policy.get_policy.return_value.scheduled_scan_enabled = True
        scan_policy.get_policy.return_value.dry_run = False
        scan_policy.get_policy.return_value.env = "test"
        scan_policy.get_policy.return_value.source = "test"
    # Patch get_current_env so tests are env-independent
    with patch("agentclaw.community.core.bot_dormant.lifecycle.get_current_env", return_value="test"):
        lc = DormantBotLifecycle(service, locks, scan_policy)
    return lc


# ---------------------------------------------------------------------------
# L1 — scan: lock not acquired → process_run skipped
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_scan_skipped_when_lock_not_acquired():
    """L1: acquire returns None and lock is fresh → process_run not called, no release."""
    svc = MagicMock()
    svc.is_dry_run.return_value = False
    svc.process_run = AsyncMock(return_value=None)
    locks = MagicMock(spec=BotRestartLockRepositoryProtocol)
    locks.acquire.return_value = None
    locks.get_if_stale.return_value = None
    policy = MagicMock()
    policy.get_policy.return_value.scheduled_scan_enabled = True
    policy.get_policy.return_value.dry_run = False
    policy.get_policy.return_value.env = "prod"
    policy.get_policy.return_value.source = "common_config"

    lc = _make_lifecycle(service=svc, locks=locks, scan_policy=policy)
    lc._run_scan()

    svc.process_run.assert_not_called()
    locks.release.assert_not_called()
    locks.get_if_stale.assert_called_once_with(
        "test", SCAN_LOCK_ENTITY_ID, SCAN_LOCK_BOT_ID, SCAN_LOCK_TTL, use_modified=True
    )


# ---------------------------------------------------------------------------
# L2 — scan: lock acquired → process_run called, lock released
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_scan_runs_when_lock_acquired():
    """L2: acquire returns record → process_run called, release called with token."""
    svc = MagicMock()
    svc.is_dry_run.return_value = True
    svc.process_run = AsyncMock(return_value=None)
    locks = MagicMock(spec=BotRestartLockRepositoryProtocol)
    locks.acquire.return_value = _make_lock_record(token="token-abc")
    policy = MagicMock()
    policy.get_policy.return_value.scheduled_scan_enabled = True
    policy.get_policy.return_value.dry_run = True
    policy.get_policy.return_value.env = "prod"
    policy.get_policy.return_value.source = "common_config"

    lc = _make_lifecycle(service=svc, locks=locks, scan_policy=policy)
    lc._run_scan()

    locks.acquire.assert_called_once_with(
        "test", SCAN_LOCK_ENTITY_ID, SCAN_LOCK_BOT_ID, "dormant_scan:scheduled"
    )
    svc.process_run.assert_called_once_with(dry_run=True)
    locks.release.assert_called_once_with(
        "test", SCAN_LOCK_ENTITY_ID, SCAN_LOCK_BOT_ID, "token-abc"
    )


@pytest.mark.unit
def test_scan_reclaims_stale_lock_and_runs():
    """L3: stale DB lock is released with its fencing token and reacquired."""
    svc = MagicMock()
    svc.process_run = AsyncMock(return_value=None)
    locks = MagicMock(spec=BotRestartLockRepositoryProtocol)
    stale_rec = _make_lock_record(holder="dormant_scan:crashed", token="stale-tok")
    fresh_rec = _make_lock_record(holder="dormant_scan:scheduled", token="fresh-tok")
    locks.acquire.side_effect = [None, fresh_rec]
    locks.get_if_stale.return_value = stale_rec
    locks.release_if_stale.return_value = True
    policy = MagicMock()
    policy.get_policy.return_value.scheduled_scan_enabled = True
    policy.get_policy.return_value.dry_run = False
    policy.get_policy.return_value.env = "prod"
    policy.get_policy.return_value.source = "common_config"

    lc = _make_lifecycle(service=svc, locks=locks, scan_policy=policy)
    lc._run_scan()

    from agentclaw.community.core.bot_dormant.scan_lock import SCAN_LOCK_TTL

    svc.process_run.assert_called_once_with(dry_run=False)
    locks.release_if_stale.assert_called_once_with(
        "test",
        SCAN_LOCK_ENTITY_ID,
        SCAN_LOCK_BOT_ID,
        "stale-tok",
        SCAN_LOCK_TTL,
        use_modified=True,
    )
    locks.release.assert_called_once_with(
        "test", SCAN_LOCK_ENTITY_ID, SCAN_LOCK_BOT_ID, "fresh-tok"
    )


@pytest.mark.unit
def test_scan_skipped_when_policy_disabled():
    """Policy disabled → do not acquire lock or call process_run."""
    svc = MagicMock()
    svc.process_run = AsyncMock(return_value=None)
    locks = MagicMock(spec=BotRestartLockRepositoryProtocol)
    policy = MagicMock()
    policy.get_policy.return_value.scheduled_scan_enabled = False
    policy.get_policy.return_value.dry_run = True
    policy.get_policy.return_value.env = "pre"
    policy.get_policy.return_value.source = "common_config"

    with patch("agentclaw.community.core.bot_dormant.lifecycle.get_current_env", return_value="pre"):
        lc = DormantBotLifecycle(svc, locks, policy)

    lc._run_scan()

    locks.acquire.assert_not_called()
    svc.process_run.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_startup_starts_auto_scan_thread_outside_prod():
    """Non-prod starts the loop; policy decides at run time whether scan runs."""
    svc = MagicMock()
    locks = MagicMock(spec=BotRestartLockRepositoryProtocol)
    policy = MagicMock()
    with patch("agentclaw.community.core.bot_dormant.lifecycle.get_current_env", return_value="pre"):
        lc = DormantBotLifecycle(svc, locks, policy)

    with patch.object(lc, "_loop") as loop:
        await lc.startup()
        assert lc._scan_thread is not None
        lc._stop_event.set()
        lc._scan_thread.join(timeout=1)

    loop.assert_called_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_startup_starts_auto_scan_in_prod():
    """Prod still starts the 03:00 cron thread."""
    svc = MagicMock()
    locks = MagicMock(spec=BotRestartLockRepositoryProtocol)
    policy = MagicMock()
    with patch("agentclaw.community.core.bot_dormant.lifecycle.get_current_env", return_value="prod"):
        lc = DormantBotLifecycle(svc, locks, policy)

    with patch.object(lc, "_loop") as loop:
        await lc.startup()
        assert lc._scan_thread is not None
        lc._stop_event.set()
        lc._scan_thread.join(timeout=1)

    loop.assert_called_once()
