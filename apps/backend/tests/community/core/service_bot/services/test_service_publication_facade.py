from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.adapters.http.openapi_v1.authorization import (
    AUTHORIZATION,
    Check,
)
from agentclaw.community.api.publish_approval import ApprovalResult
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
    PublishStatus,
)
from agentclaw.community.core.service_bot.errors import (
    ServicePublicationGateBlockedError,
    ServicePublicationGatePendingError,
    ServiceContainerConflictError,
    ServiceContainerNotFoundError,
    ServiceContainerUpstreamError,
    ServicePublicationConflictError,
    ServicePublicationLockedError,
    ServicePublicationNotFoundError,
    ServicePublicationStaleVersionError,
    ServicePublicationUnsupportedError,
)
from agentclaw.community.core.devices.errors import (
    DeviceServiceError,
    InvalidDeviceStatusError,
)
from agentclaw.community.core.devices.services.device_instance_service import (
    BotOnlinePublicationNotFoundError,
    BindingNotFoundError,
    BotPublishNotFoundError,
)
from agentclaw.community.core.service_bot.services.service_publication_facade import (
    ServicePublicationFacade,
)
from agentclaw.community.core.service_bot.services.publish_exceptions import (
    PublishNotFoundError,
    PublishStatusInvalidError,
)


NOW = datetime(2026, 8, 17, 12, 0, 0)


def record(
    record_id: int,
    status: PublishStatus,
    *,
    version: int | None = None,
    source_bot_pk: int = 10,
    source_bot_id: str = "bot-1",
    env: str = "dev",
    ext: dict | None = None,
) -> BotPublishRecord:
    return BotPublishRecord(
        id=record_id,
        source_bot_pk=source_bot_pk,
        source_bot_id=source_bot_id,
        publish_bot_id=source_bot_id,
        name="Service Bot",
        owner_id="owner",
        status=status.value,
        version=version if version is not None else record_id,
        env=env,
        ext=ext,
        permission_owner="owner",
        gmt_create=NOW,
        gmt_modified=NOW,
    )


@pytest.fixture
def deps():
    values = SimpleNamespace(
        bot_repo=Mock(),
        publish_repo=Mock(),
        publish_service=Mock(),
        flow_service=Mock(),
        approval_service=Mock(),
        collaborator_service=Mock(),
        lock_service=Mock(),
        bot_service=Mock(),
        device_service=Mock(),
        eval_gate=AsyncMock(),
        user_list_repo=Mock(),
    )
    values.bot_repo.get_by_id_and_owner.return_value = {
        "id": 10,
        "bot_id": "bot-1",
        "owner_id": "owner",
        "bot_type": "service",
        "active_engine": "openclaw",
    }
    values.collaborator_service.get_permission_level.return_value = (
        PermissionLevel.OWNER
    )
    # Default: no ledger fallback row exists for the publication under test, so
    # the ext-only resolution semantics of the existing progress tests are kept.
    values.flow_service.latest_attempt_workflow.return_value = None
    values.publish_repo.list_by_source_bot.return_value = []
    values.publish_service.can_upgrade_publish.return_value = True
    values.lock_service.get_lock_info.return_value = SimpleNamespace(
        lock=None,
        holder_name=None,
        has_collaborators=False,
        is_owner=False,
    )
    def matches(bot_id, locator):
        bot = values.bot_repo.get_by_id_and_owner(bot_id, locator)
        return [{"entity_id": "owner", "env": "dev", **bot}] if bot else []

    values.eval_gate.precheck.return_value = {
        "gate_status": "SKIPPED",
        "gate_result": "GATE_SKIPPED",
        "allowed": True,
        "reason": "EVAL_GATE_DISABLED",
        "display_message": "当前环境未启用统一评测门禁",
        "next_action": "CONTINUE",
    }
    values.bot_repo.list_matches_by_legacy_locator.side_effect = matches
    values.facade = ServicePublicationFacade(
        bot_repo=values.bot_repo,
        publish_repo=values.publish_repo,
        publish_service=values.publish_service,
        flow_service=values.flow_service,
        approval_service=values.approval_service,
        collaborator_service=values.collaborator_service,
        lock_service=values.lock_service,
        bot_service=values.bot_service,
        device_service=values.device_service,
        eval_gate=values.eval_gate,
        user_list_repo=values.user_list_repo,
    )
    return values


def test_list_projects_latest_two_and_deduplicates_released(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    rows = [
        record(1, PublishStatus.RELEASED, version=1),
        record(2, PublishStatus.RELEASED, version=2),
        record(3, PublishStatus.UPGRADED, version=3),
        record(4, PublishStatus.DRAFT, version=4),
        record(5, PublishStatus.SUCCESS, version=5),
    ]
    deps.publish_repo.list_by_source_bot.return_value = rows

    result = deps.facade.list_publications("bot-1", actor_id="owner", owner_id="owner")

    assert [item["publication_id"] for item in result["items"]] == [5, 4]
    assert result["items"][0]["status"] == "running"
    assert result["items"][0]["live_version"] == 5
    assert result["items"][0]["card_id"] == "service:bot-1:5"
    assert result["items"][1]["available_actions"] == ["publish_staging"]


def _container(health_status: str = "ABNORMAL") -> dict:
    return {
        "device_uuid": "DEVICE-001",
        "status": "FAILED",
        "health_status": health_status,
        "engine_type": "openclaw",
    }


def test_list_containers_authorizes_and_requests_realtime_health(deps):
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.MEMBER
    deps.device_service.get_instances_by_bot.return_value = {
        "bot_uuid": "runtime-1",
        "devices": [_container()],
    }

    result = deps.facade.list_containers("bot-1", actor_id="member", owner_id="owner")

    assert result == {"bot_id": "bot-1", "instances": [_container()]}
    call = deps.device_service.get_instances_by_bot.call_args
    assert call.kwargs["bot_id"] == "bot-1"
    assert call.kwargs["health_check"] is True
    assert call.kwargs["operator"].staff_id == "member"


def test_list_containers_masks_provider_failure(deps):
    deps.device_service.get_instances_by_bot.side_effect = DeviceServiceError("secret")

    with pytest.raises(ServiceContainerUpstreamError):
        deps.facade.list_containers("bot-1", actor_id="owner", owner_id="owner")


def test_list_containers_reports_missing_live_runtime_as_conflict(deps):
    deps.device_service.get_instances_by_bot.side_effect = BotPublishNotFoundError(
        "missing"
    )

    with pytest.raises(ServiceContainerConflictError):
        deps.facade.list_containers("bot-1", actor_id="owner", owner_id="owner")


def test_restart_container_accepts_owned_abnormal_instance(deps):
    deps.device_service.get_instances_by_bot.return_value = {
        "devices": [_container()]
    }
    deps.device_service.restart_device_by_bot.return_value = {"publish_id": 42}

    result = deps.facade.restart_container(
        "bot-1",
        "DEVICE-001",
        actor_id="owner",
        owner_id="owner",
    )

    assert result == {
        "bot_id": "bot-1",
        "instance_id": "DEVICE-001",
        "publish_id": 42,
        "accepted": True,
    }
    call = deps.device_service.restart_device_by_bot.call_args
    assert call.kwargs["bot_id"] == "bot-1"
    assert call.kwargs["device_uuid"] == "DEVICE-001"
    assert call.kwargs["operator"].staff_id == "owner"


def test_restart_container_refuses_instance_from_another_bot(deps):
    deps.device_service.get_instances_by_bot.return_value = {"devices": [_container()]}

    with pytest.raises(ServiceContainerNotFoundError):
        deps.facade.restart_container(
            "bot-1",
            "DEVICE-OTHER",
            actor_id="owner",
            owner_id="owner",
        )

    deps.device_service.restart_device_by_bot.assert_not_called()


def test_restart_container_refuses_healthy_instance(deps):
    deps.device_service.get_instances_by_bot.return_value = {
        "devices": [_container("ACTIVE")]
    }

    with pytest.raises(ServiceContainerConflictError):
        deps.facade.restart_container(
            "bot-1",
            "DEVICE-001",
            actor_id="owner",
            owner_id="owner",
        )


def test_restart_container_still_carries_the_owner_bar():
    """The bar this facade enforced, asserted where it is enforced now.

    ``_resolve_bot`` took ``required_level`` and refused below it; the four
    OWNER operations passed ``PermissionLevel.OWNER`` explicitly. That
    parameter is gone — every route reaching the facade declares its bar as a
    ``Check`` row and ``bot_access`` enforces it before the handler runs, with
    the same masked answer a missing bot gets.

    So a MEMBER can no longer be refused *here*, and asserting they are would
    be asserting against a facade that does not exist. What is still this
    group's to state is that the bar did not quietly become MEMBER on the way
    across — hence the row, read back.
    """
    key = ("POST", "/openapi/v1/bots/{bot_id}/containers/{instance_id}/restart")
    rule = AUTHORIZATION[key]

    assert isinstance(rule, Check), "container restart is no longer adjudicated"
    assert rule.level is PermissionLevel.OWNER, (
        "container restart moved off OWNER, which _resolve_bot enforced before "
        "the seam took it over"
    )


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (BotPublishNotFoundError("missing"), ServiceContainerConflictError),
        (InvalidDeviceStatusError("mismatch"), ServiceContainerNotFoundError),
        (DeviceServiceError("upstream"), ServiceContainerUpstreamError),
    ],
)
def test_restart_container_normalizes_runtime_failures(deps, failure, expected):
    deps.device_service.get_instances_by_bot.return_value = {"devices": [_container()]}
    deps.device_service.restart_device_by_bot.side_effect = failure

    with pytest.raises(expected):
        deps.facade.restart_container(
            "bot-1",
            "DEVICE-001",
            actor_id="owner",
            owner_id="owner",
        )


@pytest.mark.parametrize(
    ("status", "product_status", "actions"),
    [
        (PublishStatus.DRAFT, "draft", ["publish_staging", "delete"]),
        (PublishStatus.BUILDING, "deploying", []),
        (PublishStatus.BUILT, "deploying", []),
        (PublishStatus.VALIDATE_PUB, "deploying", []),
        (
            PublishStatus.VALIDATING,
            "prestable",
            ["publish_online", "restart_publish", "cancel_staging"],
        ),
        (PublishStatus.ONLINE_PUB, "deploying", []),
        (
            PublishStatus.SUCCESS,
            "running",
            ["upgrade", "restart_publish", "offline"],
        ),
        (PublishStatus.RELEASED, "offline", []),
        (PublishStatus.FAILED, "deploying", ["retry", "reset_to_draft"]),
    ],
)
def test_projection_status_and_actions(
    deps, monkeypatch, status, product_status, actions
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    row = record(1, status)
    deps.publish_repo.get_by_id.return_value = row
    deps.publish_repo.list_by_source_bot.return_value = [row]

    result = deps.facade.get_publication("bot-1", 1, actor_id="owner", owner_id="owner")

    assert result["status"] == product_status
    assert result["internal_status"] == status.value
    assert result["available_actions"] == actions


@pytest.mark.parametrize(
    "historical_status",
    [PublishStatus.UPGRADED, PublishStatus.RELEASED],
)
def test_draft_delete_remains_available_after_inactive_publish_history(
    deps, historical_status
):
    draft = record(2, PublishStatus.DRAFT, version=2)
    historical = record(1, historical_status, version=1)

    assert deps.facade._actions(
        draft,
        level=PermissionLevel.OWNER,
        all_records=[draft, historical],
    ) == ["publish_staging", "delete"]


def test_draft_delete_is_blocked_while_an_online_version_exists(deps):
    draft = record(2, PublishStatus.DRAFT, version=2)
    online = record(1, PublishStatus.SUCCESS, version=1)

    assert deps.facade._actions(
        draft,
        level=PermissionLevel.OWNER,
        all_records=[draft, online],
    ) == ["publish_staging"]


def test_running_upgrade_is_hidden_when_a_non_failed_successor_exists(deps):
    online = record(1, PublishStatus.SUCCESS, version=1)
    successor = record(2, PublishStatus.DRAFT, version=2)
    successor.last_pub_id = online.id

    assert deps.facade._actions(
        online,
        level=PermissionLevel.ADMIN,
        all_records=[online, successor],
    ) == ["restart_publish", "offline"]


def test_running_upgrade_remains_available_after_a_failed_successor(deps):
    online = record(1, PublishStatus.SUCCESS, version=1)
    failed = record(2, PublishStatus.FAILED, version=2)
    failed.last_pub_id = online.id

    assert deps.facade._actions(
        online,
        level=PermissionLevel.ADMIN,
        all_records=[online, failed],
    ) == ["upgrade", "restart_publish", "offline"]


def test_running_upgrade_is_hidden_from_members(deps):
    online = record(1, PublishStatus.SUCCESS, version=1)

    assert deps.facade._actions(
        online,
        level=PermissionLevel.MEMBER,
        all_records=[online],
    ) == ["restart_publish", "offline"]


def test_upgrade_publication_creates_and_projects_the_next_draft(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    online = record(1, PublishStatus.SUCCESS, version=1)
    created = record(2, PublishStatus.DRAFT, version=2)
    created.last_pub_id = online.id
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.ADMIN
    deps.publish_repo.get_by_id.side_effect = [online, created]
    deps.publish_repo.list_by_source_bot.side_effect = [[online], [online, created]]
    deps.publish_service.upgrade_publish.return_value = created

    result = deps.facade.upgrade_publication(
        "bot-1",
        online.id,
        actor_id="admin",
        owner_id="owner",
    )

    assert result["publication_id"] == created.id
    assert result["version"] == 2
    assert result["status"] == "draft"
    deps.publish_service.upgrade_publish.assert_called_once_with(
        publish_id=online.id,
        owner_id="owner",
    )


def test_can_rollback_projects_target_version_for_eligible_publication(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    online = record(2, PublishStatus.SUCCESS, version=2, ext={"rollback_restored_from": None})
    online.last_pub_id = 1
    predecessor = record(1, PublishStatus.UPGRADED, version=1)
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.ADMIN
    deps.publish_repo.get_by_id.side_effect = lambda rid: {2: online, 1: predecessor}.get(rid)
    deps.publish_service.can_rollback.return_value = (True, "可以回滚")

    result = deps.facade.can_rollback("bot-1", 2, actor_id="admin", owner_id="owner")

    assert result == {
        "can_rollback": True,
        "target_publish_id": 1,
        "target_version": 1,
    }
    deps.publish_service.can_rollback.assert_called_once_with(2)


def test_can_rollback_reports_reason_when_ineligible(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    online = record(1, PublishStatus.SUCCESS, version=1)
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.ADMIN
    deps.publish_repo.get_by_id.return_value = online
    deps.publish_service.can_rollback.return_value = (False, "没有可回滚的目标版本")

    result = deps.facade.can_rollback("bot-1", 1, actor_id="admin", owner_id="owner")

    assert result == {"can_rollback": False, "reason": "没有可回滚的目标版本"}


@pytest.mark.asyncio
async def test_rollback_publish_delegates_to_domain_service(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    online = record(2, PublishStatus.SUCCESS, version=2)
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.ADMIN
    deps.publish_repo.get_by_id.return_value = online
    deps.publish_service.rollback_publish = AsyncMock(
        return_value={
            "rolled_back_publish_id": 2,
            "target_publish_id": 1,
            "target_version": 1,
            "target_status": "online_pub",
        }
    )

    result = await deps.facade.rollback_publish(
        "bot-1", 2, actor_id="admin", owner_id="owner"
    )

    assert result["target_publish_id"] == 1
    deps.publish_service.rollback_publish.assert_awaited_once_with(
        publish_id=2, operator="admin"
    )


@pytest.mark.asyncio
async def test_rollback_publish_delegates_failed_publication_to_domain(
    deps, monkeypatch
):
    """FAILED(online 灰度失败)须透传给 domain 六条件裁决,由 domain 挡
    verify 失败(source_status=BUILT)。facade 不在 seam 层复制状态过滤。"""
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    failed = record(2, PublishStatus.FAILED, version=2)
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.ADMIN
    deps.publish_repo.get_by_id.return_value = failed
    deps.publish_service.rollback_publish = AsyncMock(
        return_value={
            "rolled_back_publish_id": 2,
            "target_publish_id": 1,
            "target_version": 1,
            "target_status": "online_pub",
        }
    )

    result = await deps.facade.rollback_publish(
        "bot-1", 2, actor_id="admin", owner_id="owner"
    )

    assert result["target_publish_id"] == 1
    deps.publish_service.rollback_publish.assert_awaited_once_with(
        publish_id=2, operator="admin"
    )


@pytest.mark.asyncio
async def test_rollback_publish_rejects_non_rollbackable_status_publication(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    draft = record(2, PublishStatus.DRAFT, version=2)
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.ADMIN
    deps.publish_repo.get_by_id.return_value = draft
    deps.publish_service.rollback_publish = AsyncMock()

    with pytest.raises(ServicePublicationConflictError):
        await deps.facade.rollback_publish(
            "bot-1", 2, actor_id="admin", owner_id="owner"
        )
    deps.publish_service.rollback_publish.assert_not_awaited()


async def _rollback_with_domain_failure(deps, monkeypatch, failure):
    """Drive rollback_publish into its try block (SUCCESS record) then raise ``failure``."""
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    online = record(2, PublishStatus.SUCCESS, version=2)
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.ADMIN
    deps.publish_repo.get_by_id.return_value = online
    deps.publish_service.rollback_publish = AsyncMock(side_effect=failure)
    return await deps.facade.rollback_publish("bot-1", 2, actor_id="admin", owner_id="owner")


@pytest.mark.asyncio
async def test_rollback_publish_maps_domain_not_found_to_conflict(deps, monkeypatch):
    from agentclaw.community.core.service_bot.services.publish_exceptions import (
        PublishNotFoundError, PublishStatusInvalidError,
    )
    for failure in (PublishNotFoundError("gone"), PublishStatusInvalidError("bad state")):
        with pytest.raises(ServicePublicationConflictError):
            await _rollback_with_domain_failure(deps, monkeypatch, failure)
        # Reset for the next iteration so get_by_id.return_value stays single.
        deps.publish_service.rollback_publish = AsyncMock()


@pytest.mark.asyncio
async def test_rollback_publish_maps_publish_service_error_to_conflict(deps, monkeypatch):
    from agentclaw.community.core.service_bot.services.publish_exceptions import (
        BotPublishServiceError,
    )
    with pytest.raises(ServicePublicationConflictError):
        await _rollback_with_domain_failure(
            deps, monkeypatch, BotPublishServiceError("flip failed")
        )


@pytest.mark.asyncio
async def test_rollback_publish_maps_flow_service_error_to_upstream(deps, monkeypatch):
    from agentclaw.community.core.service_bot.services.publish_flow_service import (
        PublishFlowServiceError,
    )
    with pytest.raises(ServiceContainerUpstreamError):
        await _rollback_with_domain_failure(
            deps, monkeypatch, PublishFlowServiceError("deploy submit failed")
        )


def test_upgrade_publication_rejects_a_publication_from_another_bot(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    deps.publish_repo.get_by_id.return_value = record(
        1,
        PublishStatus.SUCCESS,
        source_bot_pk=99,
    )

    with pytest.raises(ServicePublicationNotFoundError):
        deps.facade.upgrade_publication(
            "bot-1",
            1,
            actor_id="admin",
            owner_id="owner",
        )

    deps.publish_service.upgrade_publish.assert_not_called()


def test_upgrade_publication_rejects_member_permission(deps):
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.MEMBER

    with pytest.raises(ServicePublicationNotFoundError):
        deps.facade.upgrade_publication(
            "bot-1",
            1,
            actor_id="member",
            owner_id="owner",
        )

    deps.publish_repo.get_by_id.assert_not_called()
    deps.publish_service.upgrade_publish.assert_not_called()


def test_get_publish_progress_prefers_restart_workflow_for_online_stage(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    # An online-stage publication mid-restart: the original release workflow
    # (7701) still sits in ext["publish"]["online"] while the restart's fresh
    # workflow (7702) is in ext["restart"]["online"]. Progress must follow the
    # restart workflow, not the stale release one.
    restarted = record(
        1,
        PublishStatus.SUCCESS,
        ext={"publish": {"online": 7701}, "restart": {"online": 7702}},
    )
    deps.publish_repo.get_by_id.return_value = restarted
    deps.flow_service.get_baas_publish_progress.return_value = {
        "publish_id": 7702,
        "status": "ACTIVE",
        "overall_progress": {"progress_percentage": 50},
    }

    result = deps.facade.get_publish_progress(
        "bot-1",
        1,
        actor_id="member",
        owner_id="owner",
    )

    assert result["publish_id"] == 7702
    deps.flow_service.get_baas_publish_progress.assert_called_once_with(
        baas_publish_id=7702,
        include_devices=True,
    )


def test_get_publish_progress_verify_track_reads_only_verify(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    # VALIDATING is on the verify track — only the verify workflow is read even
    # when an online workflow also exists (e.g. a prior online release on the
    # same record). Reading online here would surface the wrong stage.
    verifying = record(
        1,
        PublishStatus.VALIDATING,
        ext={"publish": {"online": 7701, "verify": 6600}},
    )
    deps.publish_repo.get_by_id.return_value = verifying

    deps.facade.get_publish_progress(
        "bot-1",
        1,
        actor_id="member",
        owner_id="owner",
    )

    deps.flow_service.get_baas_publish_progress.assert_called_once_with(
        baas_publish_id=6600,
        include_devices=True,
    )


@pytest.mark.parametrize(
    "status",
    [PublishStatus.BUILDING, PublishStatus.BUILT, PublishStatus.VALIDATE_PUB],
)
def test_get_publish_progress_verify_track_statuses_read_verify(
    deps, monkeypatch, status
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    deps.publish_repo.get_by_id.return_value = record(
        1, status, ext={"publish": {"verify": 6600}}
    )

    deps.facade.get_publish_progress("bot-1", 1, actor_id="member", owner_id="owner")

    deps.flow_service.get_baas_publish_progress.assert_called_once_with(
        baas_publish_id=6600,
        include_devices=True,
    )


@pytest.mark.parametrize(
    "status",
    [PublishStatus.SUCCESS, PublishStatus.UPGRADED, PublishStatus.ONLINE_PUB],
)
def test_get_publish_progress_online_track_statuses_read_online(
    deps, monkeypatch, status
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    deps.publish_repo.get_by_id.return_value = record(
        1, status, ext={"publish": {"online": 7701, "verify": 6600}}
    )

    deps.facade.get_publish_progress("bot-1", 1, actor_id="member", owner_id="owner")

    deps.flow_service.get_baas_publish_progress.assert_called_once_with(
        baas_publish_id=7701,
        include_devices=True,
    )


@pytest.mark.parametrize("status", [PublishStatus.FAILED, PublishStatus.RELEASED])
def test_get_publish_progress_failed_or_released_prefers_online_then_verify(
    deps, monkeypatch, status
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    # FAILED/RELEASED lost stage identity: probe online first, fall back to verify.
    with_online_and_verify = record(
        1, status, ext={"publish": {"online": 7701, "verify": 6600}}
    )
    deps.publish_repo.get_by_id.return_value = with_online_and_verify

    deps.facade.get_publish_progress("bot-1", 1, actor_id="member", owner_id="owner")

    deps.flow_service.get_baas_publish_progress.assert_called_once_with(
        baas_publish_id=7701,
        include_devices=True,
    )

    # Same status, only verify present → fall back to verify.
    deps.flow_service.get_baas_publish_progress.reset_mock()
    deps.publish_repo.get_by_id.return_value = record(
        1, status, ext={"publish": {"verify": 6600}}
    )

    deps.facade.get_publish_progress("bot-1", 1, actor_id="member", owner_id="owner")

    deps.flow_service.get_baas_publish_progress.assert_called_once_with(
        baas_publish_id=6600,
        include_devices=True,
    )


def test_get_publish_progress_falls_back_to_publish_when_no_restart_workflow(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    # No in-flight restart: ext["restart"] missing/empty → read ext["publish"]
    # for the resolved stage.
    published = record(
        1,
        PublishStatus.SUCCESS,
        ext={"publish": {"online": 7701}},
    )
    deps.publish_repo.get_by_id.return_value = published

    deps.facade.get_publish_progress(
        "bot-1",
        1,
        actor_id="member",
        owner_id="owner",
    )

    deps.flow_service.get_baas_publish_progress.assert_called_once_with(
        baas_publish_id=7701,
        include_devices=True,
    )


def test_get_publish_progress_restarts_verify_stage_prefers_restart_workflow(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    # VALIDATING → verify stage; restart on verify must win over the original
    # verify release workflow.
    restarted = record(
        1,
        PublishStatus.VALIDATING,
        ext={"publish": {"verify": 6600}, "restart": {"verify": 6601}},
    )
    deps.publish_repo.get_by_id.return_value = restarted

    deps.facade.get_publish_progress(
        "bot-1",
        1,
        actor_id="member",
        owner_id="owner",
    )

    deps.flow_service.get_baas_publish_progress.assert_called_once_with(
        baas_publish_id=6601,
        include_devices=True,
    )


def test_get_publish_progress_rejects_publication_without_baas_workflow(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    deps.publish_repo.get_by_id.return_value = record(
        1, PublishStatus.DRAFT, ext={"publish": {}}
    )

    with pytest.raises(ServicePublicationConflictError):
        deps.facade.get_publish_progress(
            "bot-1",
            1,
            actor_id="member",
            owner_id="owner",
        )

    deps.flow_service.get_baas_publish_progress.assert_not_called()


def test_get_publish_progress_rejects_when_no_workflow_in_either_layer(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    # Neither the restart nor the publish layer carries an online or verify
    # workflow id — 409, the BaaS query is never issued. (A status that does
    # resolve a stage but lacks the workflow id, e.g. a pre-release FAILED,
    # hits this same branch.)
    deps.publish_repo.get_by_id.return_value = record(
        1, PublishStatus.VALIDATING, ext={"publish": {}, "restart": {}}
    )

    with pytest.raises(ServicePublicationConflictError):
        deps.facade.get_publish_progress(
            "bot-1",
            1,
            actor_id="member",
            owner_id="owner",
        )

    deps.flow_service.get_baas_publish_progress.assert_not_called()


def test_get_publish_progress_rejects_publication_from_another_bot(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    deps.publish_repo.get_by_id.return_value = record(
        1, PublishStatus.VALIDATING, source_bot_pk=99, ext={"publish": {"online": 7701}}
    )

    with pytest.raises(ServicePublicationNotFoundError):
        deps.facade.get_publish_progress(
            "bot-1",
            1,
            actor_id="member",
            owner_id="owner",
        )

    deps.flow_service.get_baas_publish_progress.assert_not_called()


@pytest.mark.parametrize(
    "status",
    [
        PublishStatus.DRAFT,
        PublishStatus.VALIDATING,
        PublishStatus.RELEASED,
        PublishStatus.FAILED,
    ],
)
def test_upgrade_publication_requires_a_running_source(deps, monkeypatch, status):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    source = record(1, status, version=1)
    deps.publish_repo.get_by_id.return_value = source
    deps.publish_repo.list_by_source_bot.return_value = [source]

    with pytest.raises(ServicePublicationConflictError):
        deps.facade.upgrade_publication(
            "bot-1",
            source.id,
            actor_id="admin",
            owner_id="owner",
        )

    deps.publish_service.upgrade_publish.assert_not_called()


def test_upgrade_publication_rejects_when_a_non_failed_successor_exists(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    online = record(1, PublishStatus.SUCCESS, version=1)
    successor = record(2, PublishStatus.DRAFT, version=2)
    successor.last_pub_id = online.id
    deps.publish_repo.get_by_id.return_value = online
    deps.publish_repo.list_by_source_bot.return_value = [online, successor]
    deps.publish_service.can_upgrade_publish.return_value = False

    with pytest.raises(ServicePublicationConflictError):
        deps.facade.upgrade_publication(
            "bot-1",
            online.id,
            actor_id="admin",
            owner_id="owner",
        )

    deps.publish_service.upgrade_publish.assert_not_called()


def test_upgrade_publication_preserves_legacy_failed_successor_retry(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    online = record(1, PublishStatus.SUCCESS, version=1)
    failed = record(2, PublishStatus.FAILED, version=2)
    failed.last_pub_id = online.id
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.ADMIN
    deps.publish_repo.get_by_id.side_effect = [online, failed]
    deps.publish_repo.list_by_source_bot.side_effect = [
        [online, failed],
        [online, failed],
    ]
    deps.publish_service.upgrade_publish.return_value = failed

    result = deps.facade.upgrade_publication(
        "bot-1",
        online.id,
        actor_id="admin",
        owner_id="owner",
    )

    assert result["publication_id"] == failed.id
    assert result["internal_status"] == PublishStatus.FAILED.value
    # 最新失败记录下发 reset_to_draft（版本最新性守卫的 actions 投影）。
    assert result["available_actions"] == ["retry", "reset_to_draft"]
    deps.publish_service.upgrade_publish.assert_called_once_with(
        publish_id=online.id,
        owner_id="owner",
    )


@pytest.mark.parametrize(
    "failure",
    [PublishNotFoundError("gone"), PublishStatusInvalidError("changed")],
)
def test_upgrade_publication_normalizes_concurrent_state_changes(
    deps, monkeypatch, failure
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    online = record(1, PublishStatus.SUCCESS, version=1)
    deps.publish_repo.get_by_id.return_value = online
    deps.publish_repo.list_by_source_bot.return_value = [online]
    deps.publish_service.upgrade_publish.side_effect = failure

    with pytest.raises(ServicePublicationConflictError):
        deps.facade.upgrade_publication(
            "bot-1",
            online.id,
            actor_id="admin",
            owner_id="owner",
        )


def test_version_upgrade_keeps_the_legacy_admin_authorization_bar():
    key = (
        "POST",
        "/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/upgrade",
    )
    rule = AUTHORIZATION[key]

    assert isinstance(rule, Check)
    assert rule.level is PermissionLevel.ADMIN


def test_failed_projection_sanitizes_error_and_uses_source_status(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    row = record(
        1,
        PublishStatus.FAILED,
        ext={
            "source_status": PublishStatus.ONLINE_PUB.value,
            "error_message": "token=secret\ninternal stack",
            "approval": {
                "status": "PROCESSING",
                "puid": "approval-1",
                "approval_url": "https://approval.example.test/1",
            },
        },
    )
    deps.publish_repo.get_by_id.return_value = row
    deps.publish_repo.list_by_source_bot.return_value = [row]

    result = deps.facade.get_publication("bot-1", 1, actor_id="owner", owner_id="owner")

    assert result["deployment"]["action"] == "publish_online"
    assert "secret" not in result["deployment"]["error_message"]
    assert result["approval"]["approval_id"] == "approval-1"


@pytest.mark.parametrize(
    "publication",
    [
        None,
        record(1, PublishStatus.DRAFT, source_bot_pk=99),
        record(1, PublishStatus.DRAFT, source_bot_id="other"),
        record(1, PublishStatus.DRAFT, env="prod"),
    ],
)
def test_publication_must_belong_to_resolved_bot_and_env(
    deps, monkeypatch, publication
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    deps.publish_repo.get_by_id.return_value = publication

    with pytest.raises(ServicePublicationNotFoundError):
        deps.facade.get_publication("bot-1", 1, actor_id="member", owner_id="owner")


def test_a_bot_absent_under_the_addressed_owner_is_still_not_found(deps):
    """Half of what this used to assert; the other half moved.

    It drove both masked answers — a bot that is not there, and a caller below
    the bar — and asserted they were the same. The second is the seam's now,
    and ``bot_access`` answers it with a 404 byte-identical to an absent bot's,
    which is the same guarantee stated one layer up (``test_bot_access.py``).

    The owner-scoped resolve stays here, and stays a not-found: it is what
    keeps a bot id from resolving under an owner it does not belong to, and no
    route-level check replaces it.
    """
    deps.bot_repo.get_by_id_and_owner.return_value = None

    with pytest.raises(ServicePublicationNotFoundError):
        deps.facade.list_publications("bot-1", actor_id="stranger", owner_id="owner")


def test_non_service_bot_is_rejected_from_publication_reads(deps):
    deps.bot_repo.get_by_id_and_owner.return_value["bot_type"] = "personal"
    with pytest.raises(ServicePublicationUnsupportedError):
        deps.facade.list_publications("bot-1", actor_id="owner", owner_id="owner")


def test_convert_rejects_local_or_existing_service(deps):
    """The OWNER bar it also asserted is on the row now — see
    ``test_the_four_owner_operations_kept_their_bar``. What is left is the
    domain refusals, which never were authorization."""
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.OWNER
    with pytest.raises(ServicePublicationConflictError):
        deps.facade.convert_to_service("bot-1", actor_id="owner", owner_id="owner")

    deps.bot_repo.get_by_id_and_owner.return_value.update(
        bot_type="personal", active_engine="aicoding"
    )
    with pytest.raises(ServicePublicationUnsupportedError):
        deps.facade.convert_to_service("bot-1", actor_id="owner", owner_id="owner")

    deps.bot_repo.get_by_id_and_owner.return_value.update(
        bot_type="personal", active_engine="hermes"
    )
    with pytest.raises(ServicePublicationUnsupportedError):
        deps.facade.convert_to_service("bot-1", actor_id="owner", owner_id="owner")


def test_convert_returns_created_publication(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    personal = {
        **deps.bot_repo.get_by_id_and_owner.return_value,
        "bot_type": "personal",
    }
    service = {**personal, "bot_type": "service"}
    deps.bot_repo.get_by_id_and_owner.side_effect = [personal, service]
    created = record(7, PublishStatus.DRAFT)
    deps.publish_service.upgrade_bot_to_service.return_value = {
        "publish_record": created
    }
    deps.publish_repo.get_by_id.return_value = created
    deps.publish_repo.list_by_source_bot.return_value = [created]

    result = deps.facade.convert_to_service("bot-1", actor_id="owner", owner_id="owner")

    assert result["publication_id"] == 7
    deps.publish_service.upgrade_bot_to_service.assert_called_once_with(
        bot_id="bot-1", owner_id="owner", audit_operator_id="owner"
    )


def test_convert_rejects_missing_publication(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    personal = {
        **deps.bot_repo.get_by_id_and_owner.return_value,
        "bot_type": "personal",
    }
    deps.bot_repo.get_by_id_and_owner.return_value = personal
    deps.publish_service.upgrade_bot_to_service.return_value = {}
    deps.publish_repo.list_by_source_bot.return_value = []

    with pytest.raises(ServicePublicationConflictError):
        deps.facade.convert_to_service("bot-1", actor_id="owner", owner_id="owner")


def test_service_config_read_and_owner_update_preserve_other_fields(deps):
    deps.bot_repo.get_by_id_and_owner.return_value["ext"] = {
        "service_bot_config": {"device_count": 2, "should_approval": False}
    }

    assert deps.facade.get_service_config(
        "bot-1", actor_id="member", owner_id="owner"
    ) == {"bot_id": "bot-1", "should_approval": False}

    updated = deps.facade.update_service_config(
        "bot-1",
        actor_id="owner",
        owner_id="owner",
        should_approval=True,
    )

    assert updated == {"bot_id": "bot-1", "should_approval": True}
    deps.bot_service.update_bot_ext.assert_called_once_with(
        "bot-1",
        "owner",
        {
            "service_bot_config": {
                "device_count": 2,
                "should_approval": True,
            }
        },
    )


def test_service_config_read_handles_legacy_ext(deps):
    deps.bot_repo.get_by_id_and_owner.return_value["ext"] = {
        "service_bot_config": {"should_approval": "false"}
    }
    assert (
        deps.facade.get_service_config("bot-1", actor_id="member", owner_id="owner")[
            "should_approval"
        ]
        is False
    )

    # The OWNER bar this also drove is on the row now — see
    # ``test_the_four_owner_operations_kept_their_bar``.


@pytest.mark.asyncio
async def test_staging_requires_collaborative_lock(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    row = record(1, PublishStatus.DRAFT)
    deps.publish_repo.list_by_source_bot.return_value = [row]
    deps.lock_service.get_lock_info.return_value = SimpleNamespace(
        has_collaborators=True,
        lock=SimpleNamespace(holder_user_id="other"),
    )

    with pytest.raises(ServicePublicationLockedError):
        await deps.facade.advance(
            "bot-1", "staging", actor_id="owner", owner_id="owner"
        )
    deps.flow_service.process.assert_not_called()


@pytest.mark.asyncio
async def test_staging_runs_when_actor_holds_lock(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    row = record(1, PublishStatus.DRAFT)
    deps.publish_repo.list_by_source_bot.return_value = [row]
    deps.lock_service.get_lock_info.return_value = SimpleNamespace(
        has_collaborators=True,
        lock=SimpleNamespace(holder_user_id="member"),
    )
    deps.flow_service.process = AsyncMock(
        return_value=SimpleNamespace(model_dump=lambda: {"status": "building"})
    )

    result = await deps.facade.advance(
        "bot-1", "staging", actor_id="member", owner_id="owner"
    )

    assert result["action"] == "publish_staging"
    assert result["operation_status"] == "pending"
    assert deps.eval_gate.precheck.call_args.args[0].bot_id == "bot-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("gate_status", "expected_error", "message"),
    [
        ("PENDING", ServicePublicationGatePendingError, "评测认证处理中"),
        ("FAILED", ServicePublicationGateBlockedError, "评测未通过"),
    ],
)
async def test_staging_rejects_gate_pending_and_blocked(
    deps, monkeypatch, gate_status, expected_error, message
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    deps.publish_repo.list_by_source_bot.return_value = [record(1, PublishStatus.DRAFT)]
    deps.eval_gate.precheck.return_value = {
        "gate_status": gate_status,
        "allowed": False,
        "display_message": message,
    }

    with pytest.raises(expected_error) as error:
        await deps.facade.advance(
            "bot-1", "staging", actor_id="owner", owner_id="owner"
        )

    assert error.value.gate_result["gate_status"] == gate_status
    assert str(error.value) == message
    deps.flow_service.process.assert_not_called()

@pytest.mark.asyncio
async def test_prestable_stage_alias_runs_the_existing_publish_flow(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    row = record(1, PublishStatus.DRAFT)
    deps.publish_repo.list_by_source_bot.return_value = [row]
    deps.lock_service.get_lock_info.return_value = SimpleNamespace(
        has_collaborators=False,
        lock=None,
    )
    deps.flow_service.process = AsyncMock(
        return_value=SimpleNamespace(model_dump=lambda: {"status": "building"})
    )

    result = await deps.facade.advance(
        "bot-1", "prestable", actor_id="owner", owner_id="owner"
    )

    assert result["action"] == "publish_staging"
    deps.flow_service.process.assert_awaited_once_with(1, "owner")


@pytest.mark.asyncio
async def test_online_returns_existing_approval_without_starting_flow(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    row = record(2, PublishStatus.VALIDATING)
    deps.publish_repo.list_by_source_bot.return_value = [row]
    deps.approval_service.check_and_process_should_approval = AsyncMock(
        return_value=ApprovalResult(
            should_approval=True,
            status="PROCESSING",
            approval={"puid": "p-1", "approval_url": "https://example.test/p-1"},
            message="waiting",
        )
    )

    result = await deps.facade.advance(
        "bot-1", "online", actor_id="member", owner_id="owner"
    )

    assert result["operation_status"] == "waiting_approval"
    assert result["approval"]["approval_id"] == "p-1"
    deps.flow_service.process.assert_not_called()


@pytest.mark.asyncio
async def test_online_owner_skips_approval_and_starts_flow(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    row = record(2, PublishStatus.VALIDATING)
    deps.publish_repo.list_by_source_bot.return_value = [row]
    deps.approval_service.check_and_process_should_approval = AsyncMock(
        return_value=ApprovalResult(False, "SKIP", None, "owner")
    )
    deps.flow_service.process = AsyncMock(
        return_value=SimpleNamespace(model_dump=lambda: {"status": "online_pub"})
    )

    result = await deps.facade.advance(
        "bot-1", "online", actor_id="owner", owner_id="owner"
    )

    assert result["operation_status"] == "pending"
    deps.flow_service.process.assert_awaited_once_with(2, "owner")


def test_restart_validates_status_and_domain_acceptance(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    deps.publish_repo.list_by_source_bot.return_value = []
    with pytest.raises(ServicePublicationConflictError):
        deps.facade.restart("bot-1", "online", actor_id="owner", owner_id="owner")

    deps.publish_repo.list_by_source_bot.return_value = [
        record(1, PublishStatus.SUCCESS)
    ]
    deps.flow_service.restart_bot.return_value = {"success": False}
    with pytest.raises(ServicePublicationConflictError):
        deps.facade.restart("bot-1", "online", actor_id="owner", owner_id="owner")

    deps.flow_service.restart_bot.return_value = {"success": True}
    result = deps.facade.restart("bot-1", "online", actor_id="owner", owner_id="owner")
    assert result["action"] == "restart_publish"


@pytest.mark.asyncio
async def test_cancel_staging_and_retry_delegate_to_domain(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    validating = record(2, PublishStatus.VALIDATING)
    deps.publish_repo.list_by_source_bot.return_value = [validating]
    deps.publish_service.offline_publish = AsyncMock(return_value={"success": True})

    cancelled = await deps.facade.cancel_staging(
        "bot-1", actor_id="member", owner_id="owner"
    )
    assert cancelled["action"] == "cancel_staging"

    failed = record(2, PublishStatus.FAILED)
    deps.publish_repo.list_by_source_bot.return_value = [failed]
    deps.flow_service.retry = AsyncMock(
        return_value=SimpleNamespace(model_dump=lambda: {"status": "building"})
    )
    retried = await deps.facade.retry("bot-1", actor_id="member", owner_id="owner")
    assert retried["action"] == "retry"


@pytest.mark.asyncio
async def test_offline_honors_approval_then_executes_when_skipped(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    row = record(3, PublishStatus.SUCCESS)
    deps.publish_repo.list_by_source_bot.return_value = [row]
    deps.approval_service.check_and_process_offline_approval = AsyncMock(
        return_value=ApprovalResult(True, "PROCESSING", {"puid": "p-2"}, "wait")
    )
    deps.publish_service.offline_publish = AsyncMock(return_value={"success": True})

    waiting = await deps.facade.offline("bot-1", actor_id="member", owner_id="owner")
    assert waiting["operation_status"] == "waiting_approval"
    deps.publish_service.offline_publish.assert_not_awaited()

    deps.approval_service.check_and_process_offline_approval.return_value = (
        ApprovalResult(False, "SKIP", None, "owner")
    )
    executed = await deps.facade.offline("bot-1", actor_id="owner", owner_id="owner")
    assert executed["operation_status"] == "pending"
    deps.publish_service.offline_publish.assert_awaited_once_with(3, operator_id="owner")


def test_delete_delegates_the_domain_rule(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    row = record(1, PublishStatus.DRAFT)
    deps.publish_repo.list_by_source_bot.return_value = [row]
    # The OWNER bar this also drove is on the row now — see
    # ``test_the_four_owner_operations_kept_their_bar``.
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.OWNER
    deps.publish_service.can_delete_bot.return_value = False
    with pytest.raises(ServicePublicationConflictError):
        deps.facade.delete_initial_draft("bot-1", actor_id="owner", owner_id="owner")

    deps.publish_service.can_delete_bot.return_value = True
    deps.publish_service.delete_service_bot.return_value = False
    with pytest.raises(ServicePublicationConflictError):
        deps.facade.delete_initial_draft("bot-1", actor_id="owner", owner_id="owner")

    deps.publish_service.delete_service_bot.return_value = True
    assert deps.facade.delete_initial_draft("bot-1", actor_id="owner", owner_id="owner")


def test_lock_operations_require_membership_and_delegate(deps):
    lock = SimpleNamespace(holder_user_id="member")
    deps.lock_service.get_lock_info.return_value = SimpleNamespace(
        lock=None,
        holder_name=None,
        has_collaborators=True,
        is_owner=False,
    )
    deps.publish_repo.list_by_source_bot.return_value = [record(1, PublishStatus.DRAFT)]
    deps.lock_service.acquire_lock.return_value = lock
    deps.lock_service.steal_lock.return_value = lock
    deps.lock_service.release_lock.return_value = True

    assert (
        deps.facade.acquire_lock("bot-1", actor_id="member", owner_id="owner") is lock
    )
    assert deps.facade.release_lock("bot-1", actor_id="member", owner_id="owner")
    info = deps.facade.get_lock("bot-1", actor_id="member", owner_id="owner")
    assert info.has_collaborators is True
    assert info.need_lock is True
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.MEMBER
    assert deps.facade.steal_lock("bot-1", actor_id="member", owner_id="owner") is lock


def test_lock_is_not_created_without_collaborators(deps):
    assert deps.facade.acquire_lock("bot-1", actor_id="owner", owner_id="owner") is None
    assert deps.facade.steal_lock("bot-1", actor_id="owner", owner_id="owner") is None
    deps.lock_service.acquire_lock.assert_not_called()
    deps.lock_service.steal_lock.assert_not_called()


def test_lock_projection_requires_lock_for_any_collaborative_write(deps):
    deps.lock_service.get_lock_info.return_value = SimpleNamespace(
        lock=None,
        holder_name=None,
        has_collaborators=True,
        is_owner=False,
    )
    deps.publish_repo.list_by_source_bot.return_value = [
        record(1, PublishStatus.SUCCESS)
    ]

    info = deps.facade.get_lock("bot-1", actor_id="member", owner_id="owner")

    assert info.has_collaborators is True
    assert info.need_lock is True


def test_lock_takeover_still_requires_bot_membership():
    """Takeover is the forceful operation, so its bar is worth stating twice.

    The lock service assumes authorization already happened, and PD grants
    takeover to every Bot member — which is why ``steal_lock`` used to pass
    ``required_level=PermissionLevel.MEMBER`` explicitly, with a COSEC comment
    saying so. The parameter is gone; the comment moved to the call site and
    points here, and the bar itself is the row.
    """
    rule = AUTHORIZATION[("POST", "/openapi/v1/bots/{bot_id}/edit-lock/steal")]

    assert isinstance(rule, Check), "lock takeover is no longer adjudicated"
    assert rule.level is PermissionLevel.MEMBER


def test_the_facade_itself_refuses_below_the_bar(deps, monkeypatch):
    """The Service API contract promises to authorize, so drive it directly.

    ``ServicePublicationFacadeProtocol``'s docstring says *"Resolve, authorize
    and orchestrate"*. This PR briefly deleted that refusal on the reasoning
    that ``bot_access`` adjudicates first — true for ``/openapi/v1``, and beside
    the point for a contract, which promises future callers too. A P2 in round 4
    caught the divergence; this is what keeps it caught.

    Driven through the facade with **no seam in front of it**, which is exactly
    the position a background consumer or a second adapter would be in. The row
    assertions in the sibling test cover the other half — that the seam declares
    the same bars — and neither test can substitute for the other.
    """
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services."
        "service_publication_facade.get_current_env",
        lambda: "dev",
    )
    deps.publish_repo.list_by_source_bot.return_value = [record(1, PublishStatus.DRAFT)]

    # An ADMIN collaborator is below OWNER, so every owner-only operation is a
    # masked not-found — not a 403, which would confirm the bot exists.
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.ADMIN
    for label, call in (
        ("restart_container", lambda: deps.facade.restart_container(
            "bot-1", "DEVICE-001", actor_id="admin", owner_id="owner")),
        ("convert_to_service", lambda: deps.facade.convert_to_service(
            "bot-1", actor_id="admin", owner_id="owner")),
        ("update_service_config", lambda: deps.facade.update_service_config(
            "bot-1", actor_id="admin", owner_id="owner", should_approval=True)),
        ("delete_initial_draft", lambda: deps.facade.delete_initial_draft(
            "bot-1", actor_id="admin", owner_id="owner")),
    ):
        with pytest.raises(ServicePublicationNotFoundError):
            call()
        assert True, label

    # And a caller with no relation at all is refused the MEMBER-barred read.
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.NONE
    with pytest.raises(ServicePublicationNotFoundError):
        deps.facade.list_publications("bot-1", actor_id="stranger", owner_id="owner")


def test_the_four_owner_operations_kept_their_bar():
    """The four that were OWNER, and the twelve that were MEMBER, still are.

    ``_resolve_bot``'s ``required_level`` was the only record of which
    operation sat at which bar, and deleting it would have left that record
    nowhere if the rows had not picked it up. This reads all sixteen back.
    """
    owner_only = {
        ("POST", "/openapi/v1/bots/{bot_id}/containers/{instance_id}/restart"),
        ("DELETE", "/openapi/v1/bots/{bot_id}/lifecycle"),
        ("PUT", "/openapi/v1/bots/{bot_id}/lifecycle/approval"),
        ("POST", "/openapi/v1/bots/{bot_id}/lifecycle/upgrade"),
    }
    member = {
        ("GET", "/openapi/v1/bots/{bot_id}/containers"),
        ("GET", "/openapi/v1/bots/{bot_id}/lifecycle"),
        ("GET", "/openapi/v1/bots/{bot_id}/lifecycle/approval"),
        ("POST", "/openapi/v1/bots/{bot_id}/lifecycle/advance"),
        ("POST", "/openapi/v1/bots/{bot_id}/lifecycle/cancel-staging"),
        ("POST", "/openapi/v1/bots/{bot_id}/lifecycle/offline"),
        ("POST", "/openapi/v1/bots/{bot_id}/lifecycle/restart"),
        ("POST", "/openapi/v1/bots/{bot_id}/lifecycle/retry"),
        ("GET", "/openapi/v1/bots/{bot_id}/edit-lock"),
        ("POST", "/openapi/v1/bots/{bot_id}/edit-lock"),
        ("DELETE", "/openapi/v1/bots/{bot_id}/edit-lock"),
        ("POST", "/openapi/v1/bots/{bot_id}/edit-lock/steal"),
    }
    assert len(owner_only) + len(member) == 16

    for key in owner_only:
        rule = AUTHORIZATION[key]
        assert isinstance(rule, Check) and rule.level is PermissionLevel.OWNER, (
            f"{key[0]} {key[1]} was OWNER in _resolve_bot and is not now"
        )
    for key in member:
        rule = AUTHORIZATION[key]
        assert isinstance(rule, Check) and rule.level is PermissionLevel.MEMBER, (
            f"{key[0]} {key[1]} was MEMBER in _resolve_bot and is not now"
        )


def test_lock_can_be_acquired_without_an_editable_draft(deps):
    deps.lock_service.get_lock_info.return_value = SimpleNamespace(
        lock=None,
        holder_name=None,
        has_collaborators=True,
        is_owner=False,
    )
    deps.publish_repo.list_by_source_bot.return_value = [
        record(1, PublishStatus.SUCCESS)
    ]

    deps.lock_service.acquire_lock.return_value = SimpleNamespace(
        holder_user_id="member"
    )

    result = deps.facade.acquire_lock("bot-1", actor_id="member", owner_id="owner")

    assert result.holder_user_id == "member"
    deps.lock_service.acquire_lock.assert_called_once_with("bot-1", "owner", "member")


def test_upgrade_publication_maps_retained_draft_failure_to_upstream(deps, monkeypatch):
    from agentclaw.community.core.service_bot.services.publish_exceptions import UpgradeDraftRestartError

    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    online = record(1, PublishStatus.SUCCESS, version=1)
    draft = record(2, PublishStatus.DRAFT, version=2)
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.ADMIN
    deps.publish_repo.get_by_id.return_value = online
    deps.publish_service.upgrade_publish.side_effect = UpgradeDraftRestartError(draft)
    with pytest.raises(ServiceContainerUpstreamError, match="draft"):
        deps.facade.upgrade_publication("bot-1", 1, actor_id="admin", owner_id="owner")


@pytest.mark.parametrize("allow_unpublished", [False, True])
def test_container_snapshot_without_publication_is_empty_only_when_requested(deps, allow_unpublished):
    deps.device_service.get_instances_by_bot.side_effect = BotOnlinePublicationNotFoundError("not published")
    if allow_unpublished:
        assert deps.facade.list_containers("bot-1", actor_id="owner", owner_id="owner", allow_unpublished=True) == {
            "bot_id": "bot-1", "instances": []
        }
    else:
        with pytest.raises(ServiceContainerConflictError):
            deps.facade.list_containers("bot-1", actor_id="owner", owner_id="owner")


@pytest.mark.parametrize("error,expected", [
    (BotPublishNotFoundError("invalid publication"), ServiceContainerConflictError),
    (BindingNotFoundError("missing binding"), ServiceContainerConflictError),
    (DeviceServiceError("provider failed"), ServiceContainerUpstreamError),
])
def test_allow_unpublished_does_not_hide_broken_runtime(deps, error, expected):
    deps.device_service.get_instances_by_bot.side_effect = error
    with pytest.raises(expected):
        deps.facade.list_containers("bot-1", actor_id="owner", owner_id="owner", allow_unpublished=True)


def test_allow_unpublished_does_not_bypass_bot_authorization(deps):
    deps.collaborator_service.get_permission_level.return_value = PermissionLevel.NONE
    with pytest.raises(ServicePublicationNotFoundError):
        deps.facade.list_containers("bot-1", actor_id="stranger", owner_id="owner", allow_unpublished=True)
    deps.device_service.get_instances_by_bot.assert_not_called()


def test_reset_failed_to_draft_reuses_generic_service_with_exact_entity(deps):
    original = {"source_status": "building", "nested": {"kept": True}}
    failed = record(91, PublishStatus.FAILED, version=3, ext=original)
    draft = record(91, PublishStatus.DRAFT, version=3, ext={**original, "source_status": ""})
    deps.bot_repo.get_by_id_and_entity.return_value = {
        "id": 10, "bot_id": "bot-1", "entity_id": "entity-1",
        "owner_id": "new-owner", "bot_type": "service", "env": "dev",
    }
    deps.publish_repo.get_by_source_bot_and_version.return_value = failed
    deps.publish_service.update_publish_status_with_ext.return_value = draft
    deps.publish_repo.list_by_source_bot.return_value = [draft]

    result = deps.facade.reset_failed_to_draft(
        "bot-1", 3, actor_id="new-owner", entity_id="entity-1"
    )

    assert result["publication_id"] == 91
    assert result["internal_status"] == "draft"
    deps.bot_repo.get_by_id_and_entity.assert_called_once_with("bot-1", "entity-1")
    deps.bot_repo.list_matches_by_legacy_locator.assert_not_called()
    deps.publish_repo.get_by_source_bot_and_version.assert_called_once_with(
        source_bot_pk=10, version=3, env="dev"
    )
    args = deps.publish_service.update_publish_status_with_ext.call_args.kwargs
    assert args == {"publish_id": 91, "target_status": "draft", "source_status": "failed",
                    "ext": {"source_status": "", "nested": {"kept": True}}, "expected_ext": original}
    assert args["ext"] is not original
    assert args["ext"]["nested"] is not original["nested"]
    assert original["source_status"] == "building"
    deps.lock_service.get_lock_info.assert_called_once_with("bot-1", "entity-1", "new-owner")


def test_reset_failed_to_draft_purges_stale_stage_refs(deps):
    """回退草稿须清掉残留的 stage 发布引用(publish/restart)。

    否则下次推进到预发,BUILDING/BUILT 窗口期 get_publish_progress 按
    progress_stage_order 探测到 ext["publish"]["verify"] 的上一轮 BaaS
    发布 id,前端会暂时查到老的脏发布id进度。binding 保留(复用设备)。
    """
    deps.bot_repo.get_by_id_and_entity.return_value = {
        "id": 10, "bot_id": "bot-1", "entity_id": "entity-1",
        "owner_id": "owner", "bot_type": "service", "env": "dev",
    }
    original = {
        "source_status": "online_pub",
        "publish": {"verify": 111, "online": 222},
        "restart": {"verify": 333, "online": 444},
        "binding": {"verify": "b-1"},
    }
    failed = record(91, PublishStatus.FAILED, version=3, ext=original)
    deps.publish_repo.get_by_source_bot_and_version.return_value = failed
    deps.publish_repo.list_by_source_bot.return_value = [failed]
    deps.publish_service.update_publish_status_with_ext.return_value = record(
        91, PublishStatus.DRAFT, version=3
    )

    deps.facade.reset_failed_to_draft("bot-1", 3, actor_id="actor", entity_id="entity-1")

    args = deps.publish_service.update_publish_status_with_ext.call_args.kwargs
    # 只清对应 stage(失败前 source_status=online_pub → online)的引用,
    # 另一 stage(verify)的数据不动。
    assert args["ext"]["publish"] == {"verify": 111}
    assert args["ext"]["restart"] == {"verify": 333}
    assert args["ext"]["binding"] == {"verify": "b-1"}
    # expected_ext 是写前快照,原引用仍在,供 CAS 乐观锁比对。
    assert args["expected_ext"]["publish"] == {"verify": 111, "online": 222}


@pytest.mark.parametrize("case", ["missing", "wrong-bot", "wrong-env", "draft", "race", "denied", "locked", "personal"])
def test_reset_failed_to_draft_refuses_without_unrelated_write(deps, case):
    deps.bot_repo.get_by_id_and_entity.return_value = {
        "id": 10, "bot_id": "bot-1", "entity_id": "entity-1",
        "owner_id": "owner", "bot_type": "personal" if case == "personal" else "service", "env": "dev",
    }
    failed_row = record(
        91, PublishStatus.DRAFT if case == "draft" else PublishStatus.FAILED,
        source_bot_pk=99 if case == "wrong-bot" else 10,
        env="other" if case == "wrong-env" else "dev",
    )
    deps.publish_repo.get_by_source_bot_and_version.return_value = (
        None if case == "missing" else failed_row
    )
    if case == "race":
        # 守卫需要全量记录集确认目标行仍是最新；fixture 之下版本链未前移，
        # CAS race 用例目标是 update_publish_status_with_ext 的 PublishNotFoundError。
        deps.publish_repo.list_by_source_bot.return_value = [failed_row]
        deps.publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError("changed")
    if case == "denied":
        deps.collaborator_service.get_permission_level.return_value = PermissionLevel.NONE
    if case == "locked":
        deps.lock_service.get_lock_info.return_value = SimpleNamespace(has_collaborators=True, lock=None)
    expected = {
        "missing": ServicePublicationNotFoundError, "wrong-bot": ServicePublicationNotFoundError,
        "wrong-env": ServicePublicationNotFoundError, "draft": ServicePublicationConflictError,
        "race": ServicePublicationConflictError, "denied": ServicePublicationNotFoundError,
        "locked": ServicePublicationLockedError, "personal": ServicePublicationUnsupportedError,
    }[case]
    with pytest.raises(expected):
        deps.facade.reset_failed_to_draft("bot-1", 3, actor_id="actor", entity_id="entity-1")
    if case != "race":
        deps.publish_service.update_publish_status_with_ext.assert_not_called()
    deps.flow_service.process.assert_not_called()


def test_reset_failed_to_draft_refuses_stale_publication_without_write(deps):
    """版本最新性守卫兜底：版本链已前移时旧失败记录拒绝退回且零写入。

    与 test_projection_status_and_actions 的 actions 投影同源——
    _actions 不下发 reset_to_draft 的记录，接口兜底同样拒绝
    （OpenSpec add-reset-draft-newer-version-guard，design D1/D2）。
    """
    stale = record(91, PublishStatus.FAILED, version=2)
    newer = record(92, PublishStatus.DRAFT, version=4)
    deps.bot_repo.get_by_id_and_entity.return_value = {
        "id": 10, "bot_id": "bot-1", "entity_id": "entity-1",
        "owner_id": "owner", "bot_type": "service", "env": "dev",
    }
    deps.publish_repo.get_by_source_bot_and_version.return_value = stale
    deps.publish_repo.list_by_source_bot.return_value = [stale, newer]

    with pytest.raises(ServicePublicationStaleVersionError, match="v4"):
        deps.facade.reset_failed_to_draft("bot-1", 2, actor_id="actor", entity_id="entity-1")

    deps.publish_service.update_publish_status_with_ext.assert_not_called()
    # 旧失败记录卡的 actions 投影同样不含 reset_to_draft。
    actions = deps.facade._actions(
        stale, level=PermissionLevel.OWNER, all_records=[stale, newer]
    )
    assert actions == ["retry"]
    latest_actions = deps.facade._actions(
        newer, level=PermissionLevel.OWNER, all_records=[stale, newer]
    )
    assert "reset_to_draft" not in latest_actions  # 新记录非 failed，本就不下发


def _setup_scale_deps(
    deps,
    *,
    bot_ext=None,
    capacity="32",
    supports_scale=True,
    has_success=True,
    has_binding=True,
    bot_type="service",
    permission=PermissionLevel.ADMIN,
):
    from agentclaw.community.core.user_list.models import UserListEntry
    from agentclaw.community.core.user_list.server_managed import (
        SERVICE_BOT_SCALE_USER_LIST_TYPE,
    )

    bot = {
        "id": 10,
        "bot_id": "bot-1",
        "entity_id": "entity-1",
        "owner_id": "owner-current",
        "bot_type": bot_type,
        "active_engine": "teclaw" if not supports_scale else "openclaw",
        "env": "dev",
        "ext": bot_ext,
    }
    deps.bot_repo.get_by_id_and_entity.return_value = bot
    deps.collaborator_service.get_permission_level.return_value = permission
    deps.flow_service.provider_behavior.return_value = SimpleNamespace(
        supports_scale=supports_scale
    )
    deps.flow_service.scale_bot = AsyncMock(
        return_value={
            "success": True,
            "publish_id": 50,
            "bot_uuid": "BOT-UUID-1",
            "target_count": 3,
            "baas_publish_id": 700,
        }
    )
    if has_success:
        pub = record(
            50,
            PublishStatus.SUCCESS,
            version=2,
            ext={"binding": {"online": 88}} if has_binding else {},
        )
        deps.publish_repo.list_by_source_bot.return_value = [pub]
    else:
        deps.publish_repo.list_by_source_bot.return_value = [
            record(49, PublishStatus.DRAFT, version=1)
        ]
    deps.publish_service.get_device_binding_by_id.return_value = (
        SimpleNamespace(id=88, device_id="BOT-UUID-1") if has_binding else None
    )
    deps.user_list_repo.get_entry.return_value = (
        UserListEntry(
            entity_id="bot-1:entity-1",
            subject_type="bot",
            bot_type="service",
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            env="dev",
            business_ext=f'{{"capacity": "{capacity}"}}' if capacity is not None else None,
        )
        if capacity is not None
        else None
    )
    return bot


@pytest.mark.asyncio
async def test_scale_service_bot_preserves_sibling_config_fields_and_returns_result(
    deps, monkeypatch
):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade_scale_mixin.get_current_env",
        lambda: "dev",
    )
    _setup_scale_deps(
        deps,
        bot_ext={
            "service_bot_config": {
                "device_count": 1,
                "cpu": "8",
                "memory": "16",
                "disk": "100",
                "should_approval": True,
            }
        },
        capacity="32",
    )

    result = await deps.facade.scale_service_bot(
        "bot-1", 4, actor_id="admin-1", entity_id="entity-1"
    )

    assert result == {
        "bot_id": "bot-1",
        "entity_id": "entity-1",
        "publication_id": 50,
        "bot_uuid": "BOT-UUID-1",
        "target_count": 4,
        "per_instance_cpu": 8,
        "cpu_source": "bot_config",
        "required_cpu": 32,
        "capacity_cpu": 32,
        "baas_publish_id": 700,
        "accepted": True,
    }
    deps.bot_service.update_bot_ext.assert_called_once_with(
        "bot-1",
        "owner-current",
        {
            "service_bot_config": {
                "device_count": 4,
                "cpu": "8",
                "memory": "16",
                "disk": "100",
                "should_approval": True,
            }
        },
    )
    deps.flow_service.scale_bot.assert_awaited_once_with(
        publish_id=50, operator="admin-1"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "expected_exc"),
    [
        ("non_service", ServicePublicationUnsupportedError),
        ("teclaw", ServicePublicationUnsupportedError),
        ("member_only", ServicePublicationNotFoundError),
        ("no_success", ServicePublicationConflictError),
        ("no_binding", ServicePublicationConflictError),
        ("no_whitelist", "not_allowed"),
        ("over_capacity", "capacity_exceeded"),
    ],
)
async def test_scale_service_bot_preflight_blocks_before_writing_bot_ext(
    deps, monkeypatch, case, expected_exc
):
    from agentclaw.community.core.service_bot.errors import (
        ServiceBotScaleCapacityExceededError,
        ServiceBotScaleNotAllowedError,
    )

    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade_scale_mixin.get_current_env",
        lambda: "dev",
    )
    _setup_scale_deps(
        deps,
        bot_ext={"service_bot_config": {"device_count": 1, "cpu": "8"}},
        bot_type="personal" if case == "non_service" else "service",
        supports_scale=case != "teclaw",
        permission=PermissionLevel.MEMBER if case == "member_only" else PermissionLevel.ADMIN,
        has_success=case != "no_success",
        has_binding=case != "no_binding",
        capacity=None if case == "no_whitelist" else ("16" if case == "over_capacity" else "32"),
    )
    exc_type = (
        ServiceBotScaleNotAllowedError
        if expected_exc == "not_allowed"
        else (
            ServiceBotScaleCapacityExceededError
            if expected_exc == "capacity_exceeded"
            else expected_exc
        )
    )

    with pytest.raises(exc_type):
        await deps.facade.scale_service_bot(
            "bot-1", 3, actor_id="admin-1", entity_id="entity-1"
        )
    deps.bot_service.update_bot_ext.assert_not_called()
    deps.flow_service.scale_bot.assert_not_called()


@pytest.mark.asyncio
async def test_scale_service_bot_compensates_previous_device_count_and_translates_conflict(
    deps, monkeypatch
):
    from agentclaw.community.core.service_bot.services.baas_service import (
        BaasServiceError,
    )

    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade_scale_mixin.get_current_env",
        lambda: "dev",
    )
    _setup_scale_deps(
        deps,
        bot_ext={"service_bot_config": {"device_count": 1, "cpu": "8", "memory": "16"}},
        capacity="32",
    )
    deps.flow_service.scale_bot = AsyncMock(
        side_effect=BaasServiceError(
            "Target count equals current count (3), no scaling needed"
        )
    )

    with pytest.raises(ServicePublicationConflictError):
        await deps.facade.scale_service_bot(
            "bot-1", 3, actor_id="admin-1", entity_id="entity-1"
        )

    assert deps.bot_service.update_bot_ext.call_count == 2
    assert deps.bot_service.update_bot_ext.call_args_list[1].args == (
        "bot-1",
        "owner-current",
        {"service_bot_config": {"device_count": 1, "cpu": "8", "memory": "16"}},
    )


@pytest.mark.asyncio
async def test_scale_service_bot_compensates_by_deleting_absent_device_count_and_raises_502(
    deps, monkeypatch
):
    from agentclaw.community.core.service_bot.errors import ServicePublishUpstreamError

    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade_scale_mixin.get_current_env",
        lambda: "dev",
    )
    _setup_scale_deps(
        deps,
        bot_ext={"service_bot_config": {"cpu": "8"}},
        capacity="32",
    )
    deps.flow_service.scale_bot = AsyncMock(side_effect=RuntimeError("baas timeout"))

    with pytest.raises(ServicePublishUpstreamError):
        await deps.facade.scale_service_bot(
            "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
        )

    assert deps.bot_service.update_bot_ext.call_count == 2
    restored_payload = deps.bot_service.update_bot_ext.call_args_list[1].args[2]
    assert restored_payload == {"service_bot_config": {"cpu": "8"}}
    assert "device_count" not in restored_payload["service_bot_config"]


@pytest.mark.asyncio
async def test_scale_service_bot_compensation_failure_does_not_mask_original_error(
    deps, monkeypatch, caplog
):
    import logging
    from agentclaw.community.core.service_bot.errors import ServicePublishUpstreamError

    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade_scale_mixin.get_current_env",
        lambda: "dev",
    )
    _setup_scale_deps(
        deps,
        bot_ext={"service_bot_config": {"device_count": 1, "cpu": "4"}},
        capacity="32",
    )
    deps.flow_service.scale_bot = AsyncMock(side_effect=RuntimeError("upstream 503"))
    deps.bot_service.update_bot_ext.side_effect = [None, RuntimeError("db write fail")]

    with caplog.at_level(logging.ERROR):
        with pytest.raises(ServicePublishUpstreamError):
            await deps.facade.scale_service_bot(
                "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
            )
    assert "service_publication.scale.compensate_failed" in caplog.text


@pytest.mark.asyncio
async def test_scale_service_bot_edge_cases_http_conflicts_missing_repo_and_publish_id(
    deps, monkeypatch
):
    import httpx
    from agentclaw.community.core.service_bot.errors import (
        ServiceBotScaleNotAllowedError,
        ServicePublishUpstreamError,
    )
    from agentclaw.community.core.service_bot.services.publish_exceptions import (
        PublishStatusInvalidError,
    )

    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade_scale_mixin.get_current_env",
        lambda: "dev",
    )
    _setup_scale_deps(
        deps,
        bot_ext={"service_bot_config": {"device_count": 1, "cpu": "4"}},
        capacity="32",
    )

    # 1) Missing binding record or missing device_id on online binding -> 409 before write
    deps.publish_service.get_device_binding_by_id.return_value = None
    with pytest.raises(ServicePublicationConflictError):
        await deps.facade.scale_service_bot(
            "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
        )
    deps.publish_service.get_device_binding_by_id.return_value = SimpleNamespace(
        id=88, device_id=""
    )
    with pytest.raises(ServicePublicationConflictError):
        await deps.facade.scale_service_bot(
            "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
        )
    deps.bot_service.update_bot_ext.assert_not_called()
    deps.publish_service.get_device_binding_by_id.return_value = SimpleNamespace(
        id=88, device_id="BOT-UUID-1"
    )

    # 2) user_list_repo missing -> fail-closed 403
    deps.facade._user_list_repo = None
    with pytest.raises(ServiceBotScaleNotAllowedError) as exc_repo:
        await deps.facade.scale_service_bot(
            "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
        )
    assert exc_repo.value.reason == "repository_not_configured"
    deps.facade._user_list_repo = deps.user_list_repo

    # 2) PublishStatusInvalidError -> 409 Conflict
    deps.flow_service.scale_bot = AsyncMock(side_effect=PublishStatusInvalidError("bad"))
    with pytest.raises(ServicePublicationConflictError):
        await deps.facade.scale_service_bot(
            "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
        )

    # 3) httpx.HTTPStatusError 409 & 400 conflict -> 409 Conflict
    req = httpx.Request("POST", "http://baas.test/scale")
    resp_409 = httpx.Response(409, text="in flight", request=req)
    deps.flow_service.scale_bot = AsyncMock(
        side_effect=httpx.HTTPStatusError("409", request=req, response=resp_409)
    )
    with pytest.raises(ServicePublicationConflictError):
        await deps.facade.scale_service_bot(
            "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
        )

    resp_400_conflict = httpx.Response(400, text="Target count equals current count", request=req)
    deps.flow_service.scale_bot = AsyncMock(
        side_effect=httpx.HTTPStatusError("400", request=req, response=resp_400_conflict)
    )
    with pytest.raises(ServicePublicationConflictError):
        await deps.facade.scale_service_bot(
            "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
        )

    resp_500 = httpx.Response(500, text="internal", request=req)
    deps.flow_service.scale_bot = AsyncMock(
        side_effect=httpx.HTTPStatusError("500", request=req, response=resp_500)
    )
    with pytest.raises(ServicePublishUpstreamError):
        await deps.facade.scale_service_bot(
            "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
        )

    # 4) Missing baas_publish_id -> compensate and raise 502
    deps.flow_service.scale_bot = AsyncMock(return_value={"success": True})
    with pytest.raises(ServicePublishUpstreamError):
        await deps.facade.scale_service_bot(
            "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
        )

    # 5) Nested data.publish_id fallback works
    deps.flow_service.scale_bot = AsyncMock(
        return_value={"success": True, "data": {"publish_id": 777}}
    )
    ok = await deps.facade.scale_service_bot(
        "bot-1", 2, actor_id="admin-1", entity_id="entity-1"
    )
    assert ok["baas_publish_id"] == 777


def test_retry_failed_devices_resolves_publication_and_uses_authorized_actor(deps):
    deps.publish_repo.get_by_id.return_value = record(7, PublishStatus.FAILED)
    expected = {"publication_id": 7, "baas_publish_id": 81, "accepted_count": 1}
    deps.flow_service.retry_failed_devices.return_value = expected
    value = deps.facade.retry_failed_devices("bot-1", 7, actor_id="member", owner_id="owner")
    assert value == expected
    deps.flow_service.retry_failed_devices.assert_called_once_with(7, operator="member", max_manual_retries=3)


@pytest.mark.parametrize("fields", [{"source_bot_pk": 999}, {"source_bot_id": "other"}, {"env": "prod"}])
def test_retry_failed_devices_rejects_foreign_publication_before_flow(deps, fields):
    deps.publish_repo.get_by_id.return_value = record(7, PublishStatus.FAILED, **fields)
    with pytest.raises(ServicePublicationNotFoundError):
        deps.facade.retry_failed_devices("bot-1", 7, actor_id="owner", owner_id="owner")
    deps.flow_service.retry_failed_devices.assert_not_called()


# --- publish-progress stale-run repair ----------------------------------------
# Two defects surfaced by the QA report 「发布单展示问题，展示的是上一个发布单」:
# (1) a record parked in a BaaS wait state (validate_pub/online_pub) whose
#     workflow already finished never heals when the durable poll is lost, so
#     the row keeps the「部署中」badge while the modal keeps showing the old
#     completed run;
# (2) a FAILED record whose failed-stage refs were never written (issue-time
#     failure) or were cleared falls through to the other stage's workflow and
#     displays a stale successful run as if it were the current publish.


def _progress_env(deps, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.service_publication_facade.get_current_env",
        lambda: "dev",
    )


def test_publish_progress_wait_state_rearms_durable_poll_when_terminal(deps, monkeypatch):
    _progress_env(deps, monkeypatch)
    # The reported shape: the verify workflow (123540) already finished
    # SUCCESS but the record is still parked at validate_pub — an authorized
    # progress read must re-arm the durable poll so the record heals instead of
    # showing「部署中」plus a completed run forever.
    parked = record(
        1,
        PublishStatus.VALIDATE_PUB,
        ext={"publish": {"verify": 123540}},
    )
    deps.publish_repo.get_by_id.return_value = parked
    deps.flow_service.get_baas_publish_progress.return_value = {
        "publish_id": 123540,
        "status": "SUCCESS",
        "overall_progress": {"progress_percentage": 100},
    }

    deps.facade.get_publish_progress("bot-1", 1, actor_id="member", owner_id="owner")

    deps.flow_service.reenqueue_progress_poll.assert_called_once_with(1)


@pytest.mark.parametrize(
    "status,progress_status",
    [
        (PublishStatus.VALIDATE_PUB, "ACTIVE"),
        (PublishStatus.ONLINE_PUB, "PENDING"),
        (PublishStatus.VALIDATING, "SUCCESS"),
        (PublishStatus.SUCCESS, "SUCCESS"),
    ],
)
def test_publish_progress_rearm_only_for_parked_terminal_reads(
    deps, monkeypatch, status, progress_status
):
    _progress_env(deps, monkeypatch)
    # Non-terminal workflow, or a record that is not parked in a wait state:
    # no self-heal enqueue may fire.
    active = record(
        1,
        status,
        ext={"publish": {"verify": 123540, "online": 7701}},
    )
    deps.publish_repo.get_by_id.return_value = active
    deps.flow_service.get_baas_publish_progress.return_value = {
        "publish_id": 123540,
        "status": progress_status,
        "overall_progress": {"progress_percentage": 10},
    }

    deps.facade.get_publish_progress("bot-1", 1, actor_id="member", owner_id="owner")

    deps.flow_service.reenqueue_progress_poll.assert_not_called()


def test_publish_progress_failed_issue_failure_reads_ledger_online_attempt(
    deps, monkeypatch
):
    _progress_env(deps, monkeypatch)
    # A record FAILED by an online attempt that never wrote ext.publish.online
    # (issue-time failure) must not fall through to the previous verify run:
    # the ledger holds the real (failed) online attempt to display.
    failed = record(
        1,
        PublishStatus.FAILED,
        ext={"publish": {"verify": 123540}, "source_status": "online_pub"},
    )
    deps.publish_repo.get_by_id.return_value = failed
    deps.flow_service.latest_attempt_workflow.return_value = 128271
    deps.flow_service.get_baas_publish_progress.return_value = {
        "publish_id": 128271,
        "status": "FAILED",
        "overall_progress": {"progress_percentage": 100},
    }

    result = deps.facade.get_publish_progress(
        "bot-1", 1, actor_id="member", owner_id="owner"
    )

    assert result["publish_id"] == 128271
    deps.flow_service.get_baas_publish_progress.assert_called_once_with(
        baas_publish_id=128271,
        include_devices=True,
    )


def test_publish_progress_failed_respects_recorded_failure_stage_first(
    deps, monkeypatch
):
    _progress_env(deps, monkeypatch)
    # A verify-stage failure must display the failed verify run even though a
    # stale successful online workflow (7777) sits in ext: the recorded
    # failure stage (ext.failure.stage) is probed before the default
    # (online, verify) order, and the ledger must not be consulted at all.
    verify_failed = record(
        1,
        PublishStatus.FAILED,
        ext={
            "publish": {"online": 7777, "verify": 128259},
            "failure": {"stage": "verify", "code": "HOOK_FAILED"},
            "source_status": "validate_pub",
        },
    )
    deps.publish_repo.get_by_id.return_value = verify_failed
    deps.flow_service.latest_attempt_workflow.return_value = 128271
    deps.flow_service.get_baas_publish_progress.return_value = {
        "publish_id": 128259,
        "status": "FAILED",
        "overall_progress": {"progress_percentage": 100},
    }

    result = deps.facade.get_publish_progress(
        "bot-1", 1, actor_id="member", owner_id="owner"
    )

    assert result["publish_id"] == 128259
    deps.flow_service.get_baas_publish_progress.assert_called_once_with(
        baas_publish_id=128259,
        include_devices=True,
    )
    deps.flow_service.latest_attempt_workflow.assert_not_called()


@pytest.mark.parametrize(
    "status",
    [PublishStatus.BUILDING, PublishStatus.BUILT, PublishStatus.DRAFT],
)
def test_publish_progress_republish_windows_never_consult_ledger(
    deps, monkeypatch, status
):
    _progress_env(deps, monkeypatch)
    # reset_failed_to_draft deliberately strips the stage refs so progress
    # reads during the republish windows never surface the old publish id.
    # Those windows (building/built/draft) must raise 409 without consulting
    # the ledger, even when the ledger still holds rows for this record.
    republished = record(
        1,
        status,
        ext={"failure": {"stage": "verify"}, "source_status": ""},
    )
    deps.publish_repo.get_by_id.return_value = republished
    deps.flow_service.latest_attempt_workflow.return_value = 128275

    with pytest.raises(ServicePublicationConflictError):
        deps.facade.get_publish_progress("bot-1", 1, actor_id="member", owner_id="owner")

    deps.flow_service.latest_attempt_workflow.assert_not_called()


def test_publish_progress_restored_online_pub_keeps_ext_priority(deps, monkeypatch):
    _progress_env(deps, monkeypatch)
    # After a rollback restores the previous version, the restored record sits
    # at online_pub with ext.publish.online written; the ext reference keeps
    # priority and the ledger is not consulted.
    restored = record(
        1,
        PublishStatus.ONLINE_PUB,
        ext={"publish": {"online": 125956}},
    )
    deps.publish_repo.get_by_id.return_value = restored
    deps.flow_service.latest_attempt_workflow.return_value = 128275
    deps.flow_service.get_baas_publish_progress.return_value = {
        "publish_id": 125956,
        "status": "ACTIVE",
        "overall_progress": {"progress_percentage": 40},
    }

    result = deps.facade.get_publish_progress("bot-1", 1, actor_id="member", owner_id="owner")

    assert result["publish_id"] == 125956
    deps.flow_service.latest_attempt_workflow.assert_not_called()


def test_publish_progress_failed_pre_issue_failure_fences_instead_of_falling_back(
    deps, monkeypatch
):
    _progress_env(deps, monkeypatch)
    # The pre-issue failure window: the online attempt failed before BaaS
    # returned a publish id, so neither ext nor the operation ledger holds an
    # online workflow id. The recorded failure stage fences the read — the
    # stale successful verify run (123540) still in ext must NOT be displayed;
    # the read reports 409 like any record without a current-attempt workflow.
    pre_issue_failed = record(
        1,
        PublishStatus.FAILED,
        ext={
            "publish": {"verify": 123540},
            "failure": {"stage": "online", "code": "HOOK_FAILED"},
            "source_status": "online_pub",
        },
    )
    deps.publish_repo.get_by_id.return_value = pre_issue_failed
    deps.flow_service.latest_attempt_workflow.return_value = None

    with pytest.raises(ServicePublicationConflictError):
        deps.facade.get_publish_progress("bot-1", 1, actor_id="member", owner_id="owner")

    deps.flow_service.get_baas_publish_progress.assert_not_called()


def test_publish_progress_failed_fence_holds_without_recorded_failure_stage(
    deps, monkeypatch
):
    _progress_env(deps, monkeypatch)
    # Same fence sourced from the parked source status (online_pub → online)
    # when no ext.failure was written: the ledger has no id for the failed
    # online attempt, so the earlier verify success cannot mask it. Contrast
    # with test_publish_progress_failed_issue_failure_reads_ledger_online_attempt,
    # where a ledger id exists and is displayed.
    failed = record(
        1,
        PublishStatus.FAILED,
        ext={"publish": {"verify": 123540}, "source_status": "online_pub"},
    )
    deps.publish_repo.get_by_id.return_value = failed
    deps.flow_service.latest_attempt_workflow.return_value = None

    with pytest.raises(ServicePublicationConflictError):
        deps.facade.get_publish_progress("bot-1", 1, actor_id="member", owner_id="owner")

    deps.flow_service.get_baas_publish_progress.assert_not_called()
