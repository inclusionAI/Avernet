"""Caller recovery uses the real database lock and instance ledger."""
import asyncio

import pytest
from unittest.mock import AsyncMock

from agentclaw.community.core.repository.implementations.chat.expert_chat_instance import ExpertChatInstanceRepository
from agentclaw.community.core.expert_chat.sqlite_models import AcExpertChatInstance  # noqa: F401
from agentclaw.community.core.expert_chat.errors import CallerLifecycleBusyError, ConnectionError
from tests.community.repository.bot.test_bot_restart_lock_repository import repo  # noqa: F401
from tests.community.core.expert_chat.services.test_expert_chat_instance_service import (
    BOT_ID, BOT_UUID, OWNER_ID, USER_ID, BINDING_ID, _make_service,
    _wire_publish, _make_ws_info,
)

ARGS = {"user_id": USER_ID, "bot_id": BOT_ID, "owner_id": OWNER_ID}
CREDENTIAL = "caller-credential"


def make_lifecycle(locks):
    ledger = ExpertChatInstanceRepository(locks._db)
    ledger.upsert_instance(**ARGS, status="success", ext={
        "bot_uuid": BOT_UUID, "binding_id": BINDING_ID, "version": 1,
        "baas_publish_id": 10, "service_bot_publish_id": 123,
    })
    service, _, baas, publish, *_ = _make_service(instance_repo=ledger)
    service._restart_lock_repo = locks
    _wire_publish(publish)
    baas.get_ws_info_by_bot_uuid.return_value = _make_ws_info()
    service.get_caller_instance_status = AsyncMock(return_value={"exists": True, "alive": False})
    service._upgrade_container = AsyncMock(return_value={"bot_uuid": BOT_UUID, "publish_id": 20})
    service._exchange_caller_identity = AsyncMock()
    return service, ledger, baas


@pytest.mark.asyncio
@pytest.mark.parametrize("immediate", [True, False])
async def test_recovery_reinstalls_caller_credential(repo, immediate):
    service, ledger, baas = make_lifecycle(repo)
    baas.get_publish_progress.return_value = {"status": "SUCCESS" if immediate else "RUNNING"}
    if immediate:
        service.get_caller_instance_status.side_effect = [
            {"exists": True, "alive": False}, {"exists": True, "alive": True},
        ]
    assert await service.recover_existing_caller_instance(
        **ARGS, poll=False, iam_token=CREDENTIAL,
    ) is immediate
    if not immediate:
        assert ledger.get_instance(USER_ID, BOT_ID, OWNER_ID)["status"] == "init"
        service._exchange_caller_identity.assert_not_awaited()
        baas.get_publish_progress.return_value = {"status": "SUCCESS"}
        service.get_caller_instance_status.return_value = {"exists": True, "alive": True}
        assert await service.recover_existing_caller_instance(**ARGS, poll=True, iam_token=CREDENTIAL)
    service._upgrade_container.assert_awaited_once()
    service._exchange_caller_identity.assert_awaited_once_with(
        **ARGS, iam_token=CREDENTIAL, publish_id=123, binding_id=BINDING_ID,
        force_runtime_refresh=True,
    )
    assert ledger.get_instance(USER_ID, BOT_ID, OWNER_ID)["status"] == "success"


@pytest.mark.asyncio
async def test_concurrent_restart_and_legacy_connection_share_lock(repo):
    service, ledger, baas = make_lifecycle(repo)
    other, _, _, other_publish, *_ = _make_service(instance_repo=ledger)
    _wire_publish(other_publish)
    other._restart_lock_repo = repo
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def upgrade(**kwargs):
        entered.set()
        await finish.wait()
        return {"bot_uuid": BOT_UUID, "publish_id": 20}

    service._upgrade_container = AsyncMock(side_effect=upgrade)
    other._upgrade_container = AsyncMock()
    baas.get_publish_progress.return_value = {"status": "RUNNING"}
    first = asyncio.create_task(service.recover_existing_caller_instance(**ARGS, poll=False))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        with pytest.raises(CallerLifecycleBusyError):
            await other.recover_existing_caller_instance(**ARGS, poll=False)
        assert not await other.recover_existing_caller_instance(**ARGS, poll=True)
        with pytest.raises(CallerLifecycleBusyError):
            await other.get_caller_connection(**ARGS, force_upgrade=True)
        assert (await other.get_caller_connection(**ARGS))["need_poll"]
        assert (await other.refresh_existing_caller_instance(USER_ID, BOT_ID, OWNER_ID))["status"] == "init"
        other._upgrade_container.assert_not_awaited()
    finally:
        finish.set()
        assert not await first
    instance = ledger.get_instance(USER_ID, BOT_ID, OWNER_ID)
    assert instance["status"] == "init"
    assert instance["ext"]["baas_publish_id"] == 20
    baas.get_publish_progress.return_value = {"status": "SUCCESS"}
    service.get_caller_instance_status.return_value = {"exists": True, "alive": True}
    assert await service.recover_existing_caller_instance(**ARGS, poll=True, iam_token=CREDENTIAL)
    assert await service.recover_existing_caller_instance(**ARGS, poll=False)
    service._upgrade_container.assert_awaited_once()


@pytest.mark.asyncio
async def test_lost_lease_cannot_overwrite_new_progress(repo):
    service, ledger, _ = make_lifecycle(repo)

    async def upgrade(**kwargs):
        # Simulate a lease loss while the provider call is in flight.
        from agentclaw.community.core.expert_chat.services.caller_lifecycle import _ACTIVE_LEASE
        lease = _ACTIVE_LEASE.get()
        assert repo.release(*lease)
        ledger.update_instance(**ARGS, status="init", ext={"baas_publish_id": 30})
        return {"bot_uuid": BOT_UUID, "publish_id": 20}

    service._upgrade_container = AsyncMock(side_effect=upgrade)
    with pytest.raises(ConnectionError, match="lease lost"):
        await service.recover_existing_caller_instance(**ARGS, poll=False)
    current = ledger.get_instance(USER_ID, BOT_ID, OWNER_ID)
    assert current["status"] == "init"
    assert current["ext"]["baas_publish_id"] == 30

@pytest.mark.asyncio
async def test_authorized_connection_only_forwards_own_iam(repo):
    service, _, _ = make_lifecycle(repo)
    service.get_caller_connection = AsyncMock(return_value={"need_poll": True})
    await service.get_authorized_caller_connection(
        **ARGS, operator_id=USER_ID, is_super_admin=False, iam_token=CREDENTIAL,
    )
    assert service.get_caller_connection.await_args.kwargs["iam_token"] == CREDENTIAL
    await service.get_authorized_caller_connection(
        **ARGS, operator_id="admin", is_super_admin=True, iam_token=CREDENTIAL,
    )
    assert "iam_token" not in service.get_caller_connection.await_args.kwargs


def test_stale_lock_reclaimed_and_old_token_cannot_release(repo, monkeypatch):
    from agentclaw.community.core.expert_chat.services import caller_lifecycle
    from agentclaw.community.core.expert_chat.services.caller_lifecycle import _ACTIVE_LEASE

    service, _, _ = make_lifecycle(repo)
    monkeypatch.setattr(caller_lifecycle, "_LOCK_TTL", 0)
    with service._caller_lifecycle_lock(USER_ID, BOT_ID, OWNER_ID) as acquired:
        assert acquired
        previous = _ACTIVE_LEASE.get()
        with service._caller_lifecycle_lock(USER_ID, BOT_ID, OWNER_ID) as reclaimed:
            assert reclaimed
            current = _ACTIVE_LEASE.get()
            assert previous != current
            assert not repo.release(*previous)
            service._assert_caller_lifecycle_held()
    with service._caller_lifecycle_lock(USER_ID, BOT_ID, OWNER_ID) as acquired:
        assert acquired


def test_lock_scope_uses_entity_and_caller(repo):
    service, _, _ = make_lifecycle(repo)
    service._find_chat_bot = lambda bot_id, owner_id: {"entity_id": "immutable-entity"}
    with service._caller_lifecycle_lock(USER_ID, BOT_ID, OWNER_ID) as acquired:
        assert acquired
        with service._caller_lifecycle_lock(USER_ID, BOT_ID, "new-owner") as same:
            assert not same
        with service._caller_lifecycle_lock("other-user", BOT_ID, "new-owner") as independent:
            assert independent
        service._assert_caller_lifecycle_held()


@pytest.mark.asyncio
async def test_reusable_connection_ignores_residual_lifecycle_lock(repo):
    service, ledger, baas = make_lifecycle(repo)
    with service._caller_lifecycle_lock(USER_ID, BOT_ID, OWNER_ID) as acquired:
        assert acquired
        result = await service.get_caller_connection(**ARGS)
        assert not result["need_poll"]
        assert result["connection"]["bot_uuid"] == BOT_UUID
        assert ledger.get_instance(USER_ID, BOT_ID, OWNER_ID)["status"] == "success"
    service._upgrade_container.assert_not_awaited()
    baas.get_publish_progress.assert_not_called()


@pytest.mark.asyncio
async def test_contended_restart_is_retried_before_polling(repo):
    service, ledger, baas = make_lifecycle(repo)
    with service._caller_lifecycle_lock(USER_ID, BOT_ID, OWNER_ID) as acquired:
        assert acquired
        with pytest.raises(CallerLifecycleBusyError):
            await service.recover_existing_caller_instance(**ARGS, poll=False)
        service._upgrade_container.assert_not_awaited()
    baas.get_publish_progress.return_value = {"status": "RUNNING"}
    assert not await service.recover_existing_caller_instance(**ARGS, poll=False, iam_token=CREDENTIAL)
    instance = ledger.get_instance(USER_ID, BOT_ID, OWNER_ID)
    assert instance["status"] == "init"
    assert instance["ext"]["baas_publish_id"] == 20
    baas.get_publish_progress.return_value = {"status": "SUCCESS"}
    service.get_caller_instance_status.return_value = {"exists": True, "alive": True}
    assert await service.recover_existing_caller_instance(**ARGS, poll=True, iam_token=CREDENTIAL)
    service._upgrade_container.assert_awaited_once()
    service._exchange_caller_identity.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelled_submission_keeps_lease_until_publication_is_recorded(repo):
    service, ledger, baas = make_lifecycle(repo)
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def upgrade(**kwargs):
        entered.set()
        await finish.wait()
        return {"bot_uuid": BOT_UUID, "publish_id": 20}

    service._upgrade_container = AsyncMock(side_effect=upgrade)
    baas.get_publish_progress.return_value = {"status": "RUNNING"}
    first = asyncio.create_task(service.recover_existing_caller_instance(**ARGS, poll=False))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        first.cancel()
        await asyncio.sleep(0)
        # The pending worker still owns the lock after HTTP cancellation.
        with pytest.raises(CallerLifecycleBusyError):
            await service.recover_existing_caller_instance(**ARGS, poll=False)
        assert not first.done()
    finally:
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await first
    assert ledger.get_instance(USER_ID, BOT_ID, OWNER_ID)["ext"]["baas_publish_id"] == 20
    assert not await service.recover_existing_caller_instance(**ARGS, poll=False)
    service._upgrade_container.assert_awaited_once()


@pytest.mark.asyncio
async def test_read_failure_does_not_overwrite_a_locked_instance(repo):
    service, ledger, baas = make_lifecycle(repo)
    baas.get_ws_info_by_bot_uuid.side_effect = RuntimeError("unavailable")
    with service._caller_lifecycle_lock(USER_ID, BOT_ID, OWNER_ID) as acquired:
        assert acquired
        with pytest.raises(ConnectionError):
            await service.get_caller_connection(**ARGS)
        assert ledger.get_instance(USER_ID, BOT_ID, OWNER_ID)["status"] == "success"


@pytest.mark.asyncio
async def test_upgrade_with_no_publication_id_is_not_accepted(repo):
    service, ledger, _ = make_lifecycle(repo)
    service._upgrade_container.return_value = {"bot_uuid": BOT_UUID}
    with pytest.raises(ConnectionError, match="no publication ID"):
        await service.recover_existing_caller_instance(**ARGS, poll=False)
    assert ledger.get_instance(USER_ID, BOT_ID, OWNER_ID)["status"] == "failed"


@pytest.mark.asyncio
async def test_long_mutation_renews_lease(repo, monkeypatch):
    from agentclaw.community.core.expert_chat.services import caller_lifecycle

    service, _, baas = make_lifecycle(repo)
    entered = asyncio.Event()
    renewed = asyncio.Event()
    finish = asyncio.Event()
    renew = repo.renew

    def observe_renewal(*args):
        result = renew(*args)
        if entered.is_set() and not finish.is_set():
            renewed.set()
        return result

    async def upgrade(**kwargs):
        entered.set()
        await finish.wait()
        return {"bot_uuid": BOT_UUID, "publish_id": 20}

    monkeypatch.setattr(caller_lifecycle, "_LOCK_RENEW_INTERVAL", 0.01)
    monkeypatch.setattr(repo, "renew", observe_renewal)
    service._upgrade_container = AsyncMock(side_effect=upgrade)
    baas.get_publish_progress.return_value = {"status": "RUNNING"}
    first = asyncio.create_task(service.recover_existing_caller_instance(**ARGS, poll=False))
    try:
        await asyncio.wait_for(renewed.wait(), timeout=5)
        with pytest.raises(CallerLifecycleBusyError):
            await service.recover_existing_caller_instance(**ARGS, poll=False)
    finally:
        finish.set()
        assert not await first
