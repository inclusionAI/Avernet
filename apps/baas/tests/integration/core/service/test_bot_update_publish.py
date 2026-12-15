# mypy: disable-error-code="arg-type,attr-defined"
"""Integration tests for UPDATE publish flow.

Tests the full lifecycle: create_publish → bot record creation →
complete_publish with relationship transfer.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from secbaas.community.api.bot_manage import BotStatus
from secbaas.community.api.device_manage import DeviceOperationOutcome
from secbaas.community.api.publish_manage import (
    DeviceCallbackRequest,
    PublishConfig,
    PublishStatus,
    PublishType,
    StageConfig,
)
from secbaas.community.bootstrap import get_container
from secbaas.community.core.utils.env_utils import get_current_env


def _ps():
    return get_container().services.publish_service()


@pytest.mark.integration
class TestUpdatePublishCreate:
    """Integration tests for UPDATE publish creation."""

    @pytest.mark.asyncio
    async def test_create_update_publish_creates_pending_bot_record(
        self,
        bot_repository,
        device_repository,
        rel_repository,
        created_bot_ids,
        created_device_ids,
        created_rel_ids,
        created_publish_ids,
        created_tenant_ids,
        created_template_ids,
    ):
        from .conftest import (
            create_test_bot_record,
            create_test_devices_for_bot,
            create_test_tenant,
        )

        tenant_name, template_id = create_test_tenant(
            created_tenant_ids, created_template_ids
        )

        bot_id = create_test_bot_record(
            bot_repository,
            tenant=tenant_name,
            status=BotStatus.ACTIVE.value,
            created_bot_ids=created_bot_ids,
        )

        create_test_devices_for_bot(
            device_repository=device_repository,
            rel_repository=rel_repository,
            tenant=tenant_name,
            bot_id=bot_id,
            device_status="ACTIVE",
            num_devices=1,
            created_device_ids=created_device_ids,
            created_rel_ids=created_rel_ids,
        )

        publish = await _ps().create_publish(
            tenant=tenant_name,
            bot_id=bot_id,
            publish_type=PublishType.UPDATE,
            operator="test_user",
            request_id=uuid4().hex,
            config=PublishConfig(
                deploy_config={"after_create_cmd_hook": "/scripts/test.sh"},
            ),
        )
        created_publish_ids.append(publish.id)

        assert publish.status == PublishStatus.PENDING.value

        # Verify target_bot_id in extra_config
        assert publish.extra_config is not None
        assert publish.extra_config.target_bot_id is not None
        target_bot_id = publish.extra_config.target_bot_id

        # Verify new bot record exists with PENDING status
        env = get_current_env()
        new_bot = bot_repository.get_by_id(target_bot_id, tenant_name, env)
        assert new_bot is not None
        assert new_bot.status == BotStatus.PENDING.value
        assert (
            new_bot.bot_uuid
            == bot_repository.get_by_id(bot_id, tenant_name, env).bot_uuid
        )

        # Clean up new bot record
        created_bot_ids.append(target_bot_id)

    @pytest.mark.asyncio
    async def test_create_update_publish_old_bot_remains_active(
        self,
        bot_repository,
        device_repository,
        rel_repository,
        created_bot_ids,
        created_device_ids,
        created_rel_ids,
        created_publish_ids,
        created_tenant_ids,
        created_template_ids,
    ):
        from .conftest import (
            create_test_bot_record,
            create_test_devices_for_bot,
            create_test_tenant,
        )

        tenant_name, template_id = create_test_tenant(
            created_tenant_ids, created_template_ids
        )

        bot_id = create_test_bot_record(
            bot_repository,
            tenant=tenant_name,
            status=BotStatus.ACTIVE.value,
            created_bot_ids=created_bot_ids,
        )

        create_test_devices_for_bot(
            device_repository=device_repository,
            rel_repository=rel_repository,
            tenant=tenant_name,
            bot_id=bot_id,
            device_status="ACTIVE",
            num_devices=1,
            created_device_ids=created_device_ids,
            created_rel_ids=created_rel_ids,
        )

        publish = await _ps().create_publish(
            tenant=tenant_name,
            bot_id=bot_id,
            publish_type=PublishType.UPDATE,
            operator="test_user",
            request_id=uuid4().hex,
        )
        created_publish_ids.append(publish.id)

        # Old bot should still be ACTIVE
        env = get_current_env()
        old_bot = bot_repository.get_by_id(bot_id, tenant_name, env)
        assert old_bot is not None
        assert old_bot.status == BotStatus.ACTIVE.value


async def _run_update_callbacks(service, tenant, publish, failed_batches, monkeypatch):
    """Dispatch the actual stages and deliver asynchronous hook results in order."""
    publish_id = publish.id
    env = get_current_env()
    publish_args = dict(tenant=tenant, publish_id=publish_id, operator="test_user")

    def status():
        return service._publish_repo.get_by_id(publish_id, tenant, env).status

    update = AsyncMock(
        return_value=SimpleNamespace(
            status="PENDING", operation_outcome=DeviceOperationOutcome.HOOK_PENDING
        )
    )
    monkeypatch.setattr(service._device_service, "update_device", update)
    batches = service._publish_batch_repo.list_by_publish_id(publish_id, tenant, env)
    assert len(batches) >= 2
    failing_ids = {batches[index].id for index in failed_batches}
    expected_dispatches = []
    await service.approve_stage(**publish_args)
    for batch in batches:
        records = service._publish_record_repo.list_by_publish_id_and_batch_id(
            publish_id, batch.id, tenant, env
        )
        assert records and all(r.result_status == "PROCESSING" for r in records)
        for record in records:
            expected_dispatches.append(record.device_uuid)
            failed = batch.id in failing_ids and record.id == records[-1].id
            callback = DeviceCallbackRequest(
                tenant=tenant,
                publish_id=publish_id,
                event_type="start",
                device_uuid=record.device_uuid,
                result_status="FAILED" if failed else "SUCCESS",
            )
            result = await service.handle_device_callback(callback)
            assert result["status"] == "processed"
            if failed:
                assert status() == "FAILED"
                target_id = publish.extra_config.target_bot_id
                assert service._bot_repo.get_by_id(target_id, tenant, env) is None
                retry = await service.retry_failed_devices(**publish_args)
                assert retry["publish_id"] == publish_id
                assert retry["requested"] == retry["accepted_count"] == 1, retry
                expected_dispatches.append(record.device_uuid)
                assert retry["accepted"][0]["record_id"] == record.id
                assert status() == "FAILED"
                callback = callback.model_copy(update={"result_status": "SUCCESS"})
                result = await service.handle_device_callback(callback)
                assert result["status"] == "processed"
                duplicate = await service.handle_device_callback(callback)
                assert duplicate["status"] == "ignored"
        assert status() == ("SUCCESS" if batch.id == batches[-1].id else "ACTIVE")
    actual = [call.kwargs["device_uuid"] for call in update.await_args_list]
    assert sorted(actual) == sorted(expected_dispatches)
    assert all(
        b.status == "COMPLETED"
        for b in service._publish_batch_repo.list_by_publish_id(publish_id, tenant, env)
    )


@pytest.mark.integration
class TestUpdatePublishComplete:
    """Integration tests for UPDATE publish completion with relationship transfer."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("initial_status", "count", "failed_batches"),
        [
            ("ACTIVE", 1, ()),
            ("STOPPED", 1, ()),
            pytest.param("ACTIVE", 2, (), id="normal-async"),
            pytest.param("ACTIVE", 6, (-1,), id="retry-last"),
            pytest.param("ACTIVE", 2, (0,), id="resume-next"),
            pytest.param("ACTIVE", 2, (0, 1), id="retry-both"),
            pytest.param("ACTIVE", 6, (0, 1, 2, 3), id="retry-four-batches"),
        ],
    )
    async def test_complete_update_transfers_relationships(
        self,
        initial_status,
        count,
        failed_batches,
        monkeypatch,
        bot_repository,
        device_repository,
        rel_repository,
        created_bot_ids,
        created_device_ids,
        created_rel_ids,
        created_publish_ids,
        created_tenant_ids,
        created_template_ids,
    ):
        from .conftest import (
            create_test_bot_record,
            create_test_devices_for_bot,
            create_test_tenant,
        )

        tenant_name, template_id = create_test_tenant(
            created_tenant_ids, created_template_ids
        )
        env = get_current_env()

        bot_id = create_test_bot_record(
            bot_repository,
            tenant=tenant_name,
            status=initial_status,
            created_bot_ids=created_bot_ids,
        )

        source = bot_repository.get_by_id(bot_id, tenant_name, env)
        config = PublishConfig(auto_complete=False)
        if count > 1:
            templates = get_container().repository.device_template_repository()
            template = templates.get_by_id(template_id, tenant_name)
            template_uuid = template.template_uuid
            templates.update_status(
                template_uuid=template_uuid,
                tenant=tenant_name,
                current_status=template.status,
                new_status="ONLINE",
            )
            config = PublishConfig(
                template_uuid=template_uuid,
                stages={"PROD_OTHER_BATCH": StageConfig(pause_for_approval=False)},
            )
            bot_repository.update_bot(
                bot_id=bot_id,
                tenant=tenant_name,
                env=env,
                replica_desired=count,
                modifier="test_user",
            )
        rel_repo = get_container().repository.bot_device_rel_repository()
        devices = create_test_devices_for_bot(
            device_repository=device_repository,
            rel_repository=rel_repo,
            tenant=tenant_name,
            bot_id=bot_id,
            device_status=initial_status,
            num_devices=count,
            created_device_ids=created_device_ids,
            created_rel_ids=created_rel_ids,
        )

        publish = await _ps().create_publish(
            tenant=tenant_name,
            bot_id=bot_id,
            publish_type=PublishType.UPDATE,
            operator="test_user",
            config=config,
            request_id=uuid4().hex,
        )
        created_publish_ids.append(publish.id)
        assert publish.extra_config is not None
        target_bot_id = publish.extra_config.target_bot_id
        assert target_bot_id is not None
        created_bot_ids.append(target_bot_id)

        if count > 1:
            await _run_update_callbacks(
                _ps(), tenant_name, publish, failed_batches, monkeypatch
            )
            # Even later stages must use the target template after clone cleanup.
            for device in devices:
                current = device_repository.get_by_device_uuid(
                    device["device_uuid"], tenant_name, env, status=None
                )
                assert current.status == "ACTIVE"
                assert current.extra_config["template_uuid"] == template_uuid

        # Complete a normal publish or replay completion after recovery.
        result = await _ps().complete_publish(
            tenant=tenant_name,
            publish_id=publish.id,
            operator="test_user",
        )
        assert result.status == PublishStatus.SUCCESS.value

        # Verify old bot is RELEASED and soft-deleted
        old_bot = bot_repository.get_by_id_including_deleted(bot_id, tenant_name, env)
        assert old_bot is not None
        assert old_bot.status == BotStatus.RELEASED.value
        assert old_bot.is_deleted != 0

        # Verify new bot is ACTIVE
        new_bot = bot_repository.get_by_id(target_bot_id, tenant_name, env)
        assert new_bot is not None
        assert new_bot.status == BotStatus.ACTIVE.value

        # Verify old rels are soft-deleted
        old_rels = rel_repo.list_by_bot_id(bot_id=bot_id, tenant=tenant_name, env=env)
        assert len(old_rels) == 0

        # Verify new rels exist for new bot
        new_rels = rel_repo.list_by_bot_id(
            bot_id=target_bot_id, tenant=tenant_name, env=env
        )
        assert len(new_rels) == count
        assert {rel.device_uuid for rel in new_rels} == {
            d["device_uuid"] for d in devices
        }
        active = bot_repository.get_by_bot_uuid(
            source.bot_uuid, tenant_name, env, BotStatus.ACTIVE.value
        )
        assert active.id == target_bot_id
        assert (
            _ps()._publish_repo.get_by_id(publish.id, tenant_name, env).status
            == PublishStatus.SUCCESS.value
        )

    @pytest.mark.asyncio
    async def test_complete_update_idempotent(
        self,
        bot_repository,
        device_repository,
        rel_repository,
        created_bot_ids,
        created_device_ids,
        created_rel_ids,
        created_publish_ids,
        created_tenant_ids,
        created_template_ids,
    ):
        from .conftest import (
            create_test_bot_record,
            create_test_devices_for_bot,
            create_test_tenant,
        )

        tenant_name, template_id = create_test_tenant(
            created_tenant_ids, created_template_ids
        )

        bot_id = create_test_bot_record(
            bot_repository,
            tenant=tenant_name,
            status=BotStatus.ACTIVE.value,
            created_bot_ids=created_bot_ids,
        )

        create_test_devices_for_bot(
            device_repository=device_repository,
            rel_repository=rel_repository,
            tenant=tenant_name,
            bot_id=bot_id,
            device_status="ACTIVE",
            num_devices=1,
            created_device_ids=created_device_ids,
            created_rel_ids=created_rel_ids,
        )

        publish = await _ps().create_publish(
            tenant=tenant_name,
            bot_id=bot_id,
            publish_type=PublishType.UPDATE,
            operator="test_user",
            request_id=uuid4().hex,
        )
        created_publish_ids.append(publish.id)
        assert publish.extra_config is not None
        target_bot_id = publish.extra_config.target_bot_id
        assert target_bot_id is not None
        created_bot_ids.append(target_bot_id)

        # Complete once
        result1 = await _ps().complete_publish(
            tenant=tenant_name,
            publish_id=publish.id,
            operator="test_user",
        )
        assert result1.status == PublishStatus.SUCCESS.value

        # Complete again (should return early)
        result2 = await _ps().complete_publish(
            tenant=tenant_name,
            publish_id=publish.id,
            operator="test_user",
        )
        assert result2.status == PublishStatus.SUCCESS.value
