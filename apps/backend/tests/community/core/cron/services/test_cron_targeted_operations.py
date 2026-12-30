"""Single-container routing, delegated Caller identity and boundary diagnostics."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.core.engine_runtime.errors import EngineStageNotLiveError
from agentclaw.community.core.cron.errors import CronRelayError
from agentclaw.community.core.cron.services import cron_runtime_operations
from agentclaw.community.core.cron.services.cron_relay import CronRelayService
from agentclaw.community.core.devices.services.device_context import (
    DeviceConnectionUnavailableError,
    DeviceOfflineError,
)
from agentclaw.community.core.runtime_binding.models import (
    ResolvedRuntimeBinding,
    RuntimeBindingSource,
)
from agentclaw.community.core.runtime_binding.errors import CallerInstanceNotReadyError
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterHTTPStatusError,
)
from agentclaw.community.plugins.community.device_adapter_transport import (
    is_runtime_sandbox_unavailable_response,
)


def service(*, caller=False, provider="baas", devices=("instance-a", "instance-b")):
    bot = MagicMock()
    bot.get_bot.return_value = dict(
        id=7,
        bot_id="bot",
        bot_type="service",
        owner_id="owner",
        bot_name="Scheduled",
        call_type="caller" if caller else "shared",
        binding_id=1,
    )
    device = MagicMock()
    device.get_device.return_value = dict(
        status="ACTIVE", device_provider=provider, device_id="sandbox"
    )
    device.list_devices_by_runtime_binding.return_value = list(devices)
    resolver = MagicMock()
    resolver.resolve_for_binding.return_value = SimpleNamespace(
        conn_info={"headers": {"Authorization": "Bearer test-secret"}},
    )
    bindings = MagicMock()
    bindings.resolve.return_value = ResolvedRuntimeBinding(
        99,
        RuntimeBindingSource.CALLER_INSTANCE
        if caller
        else RuntimeBindingSource.SERVICE_ONLINE,
    )
    return CronRelayService(
        bot,
        device,
        AsyncMock(),
        resolver,
        MagicMock(),
        MagicMock(),
        bindings,
        MagicMock(),
        MagicMock(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["draft", "verify", "online"])
async def test_creation_locks_one_device_and_returns_target(stage):
    svc = service()
    svc._transport.invoke.return_value = {"success": True, "data": {"task_id": "job"}}
    result = await svc.create_cron(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        body={"name": "Daily", "command": "Summarize"},
        runtime_stage=stage,
        device_uuid="instance-a",
        authenticated_user_id="owner",
    )
    assert svc._transport.invoke.await_count == 1
    assert svc._resolver.resolve_for_bot.call_count == 0
    svc._resolver.resolve_for_binding.assert_called_once_with(
        99, "owner", bot_id="bot", device_uuid="instance-a"
    )
    assert result["data"]["runtime_stage"] == stage
    assert result["data"]["device_uuid"] == "instance-a"
    assert result["data"]["operator_id"] == "owner"
    assert "create_by_id" not in result["data"]
    assert "device_id" not in result["data"]


@pytest.mark.asyncio
async def test_caller_identity_is_not_authenticated_user_and_checks_delegation():
    svc = service(caller=True)
    svc._transport.invoke.return_value = {"success": True, "data": {"task_id": "job"}}
    await svc.create_cron(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        body={},
        runtime_stage="online",
        device_uuid="instance-b",
        operator_id="caller",
        authenticated_user_id="admin",
    )
    request = svc._runtime_bindings.resolve.call_args.args[0]
    assert request.actor_user_id == "caller"
    assert request.owner_id == "owner"
    assert svc._collaborators.check_permission.call_args.args[:3] == (
        7,
        "admin",
        "owner",
    )
    assert svc._resolver.resolve_for_binding.call_args.args == (99, "admin")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,expected",
    [
        ("wrong_device", 404),
        ("missing_device", 400),
        ("delegation", 403),
        ("caller_missing", 409),
        ("inactive", 409),
    ],
)
async def test_failed_target_never_forwards_or_falls_back(failure, expected):
    svc = service(caller=failure == "caller_missing")
    kwargs = dict(runtime_stage="online", device_uuid="instance-a", authenticated_user_id="owner")
    if failure == "wrong_device":
        kwargs["device_uuid"] = "foreign-instance"
    elif failure == "missing_device":
        kwargs["device_uuid"] = None
    elif failure == "delegation":
        kwargs["operator_id"] = "caller"
        svc._collaborators.check_permission.side_effect = PermissionError("Denied")
    elif failure == "caller_missing":
        svc._runtime_bindings.resolve.side_effect = CallerInstanceNotReadyError(
            "Not ready"
        )
    elif failure == "inactive":
        svc._device_provider.get_device.return_value["status"] = "PENDING"
    with pytest.raises(CronRelayError) as exc:
        await svc.create_cron(
            bot_id="bot", user_id="owner", nick_name="Owner", body={}, **kwargs
        )
    assert exc.value.error_code == expected
    svc._transport.invoke.assert_not_called()
    svc._resolver.resolve_for_bot.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["draft", "verify"])
async def test_explicit_caller_stage_is_rejected(stage):
    svc = service(caller=True)
    with pytest.raises(CronRelayError, match="only support"):
        await svc.create_cron(
            bot_id="bot",
            user_id="owner",
            nick_name="Owner",
            body={},
            runtime_stage=stage,
            device_uuid="instance-a",
        )
    svc._runtime_bindings.resolve.assert_not_called()
    svc._transport.invoke.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation",
    [
        "get_cron_detail",
        "update_cron",
        "delete_cron",
        "run_cron",
        "get_cron_runs",
        "list_running_crons",
    ],
)
async def test_management_targets_original_container(operation):
    svc = service(caller=True)
    svc._transport.invoke.return_value = {"success": True, "data": {"task_id": "job"}}
    kwargs = dict(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        runtime_stage="online",
        device_uuid="instance-a",
        operator_id="caller",
        authenticated_user_id="owner",
    )
    if operation != "list_running_crons":
        kwargs["task_id"] = "job"
    if operation == "update_cron":
        kwargs["body"] = {"command": "Edited task"}
    await getattr(svc, operation)(**kwargs)
    assert svc._transport.invoke.await_count == 1
    assert (
        svc._resolver.resolve_for_binding.call_args.kwargs["device_uuid"]
        == "instance-a"
    )
    svc._resolver.resolve_for_bot.assert_not_called()


@pytest.mark.asyncio
async def test_single_instance_without_device_is_selected_once():
    svc = service(devices=("only-instance",))
    svc._transport.invoke.return_value = {"success": True, "data": {"task_id": "job"}}
    result = await svc.create_cron(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        body={},
        runtime_stage="online",
    )
    assert result["data"]["device_uuid"] == "only-instance"
    assert svc._transport.invoke.await_count == 1


@pytest.mark.asyncio
async def test_legacy_caller_draft_uses_parent_binding():
    svc = service(caller=True)
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(conn_info={})
    svc._transport.invoke.return_value = {"success": True, "data": {"task_id": "job"}}
    await svc.create_cron(bot_id="bot", user_id="owner", nick_name="Owner", body={})
    svc._runtime_bindings.resolve.assert_not_called()
    svc._resolver.resolve_for_bot.assert_called_once_with("bot", "owner")
    assert svc._transport.invoke.await_count == 1


@pytest.mark.asyncio
async def test_transport_boundary_events_keep_session_key_and_exclude_credentials(
    monkeypatch,
):
    from agentclaw.community.core.cron.services import cron_targeted_operations

    log = MagicMock()
    monkeypatch.setattr(cron_targeted_operations, "logger", log)
    svc = service()
    svc._transport.invoke.return_value = {"success": True, "data": {"task_id": "job"}}
    kwargs = dict(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        runtime_stage="online",
        device_uuid="instance-a",
    )
    await svc.create_cron(
        body={
            "command": "Task",
            "sessionKey": "business-session",
            "notify": {"token": "notify-secret"},
        },
        **kwargs,
    )
    output = "\n".join(call.args[0] % call.args[1:] for call in log.mock_calls)
    for event in [
        "cron.request",
        "cron.target.resolved",
        "cron.transport.request",
        "cron.transport.success",
        "cron.response",
    ]:
        assert event in output
    assert "business-session" in output
    assert "'operator_id': 'owner'" in output
    assert "'authenticated_user_id': 'owner'" in output
    assert "test-secret" not in output
    assert "notify-secret" not in output
    svc._transport.invoke.side_effect = RuntimeError("Adapter unavailable")
    with pytest.raises(RuntimeError):
        await svc.create_cron(body={}, **kwargs)
    assert "cron.transport.failure" in str(log.mock_calls)
    assert "cron.failure" in str(log.mock_calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["arca", "local"])
async def test_single_provider_checks_device_identity(provider):
    svc = service(provider=provider)
    svc._transport.invoke.return_value = {"success": True, "data": {"task_id": "job"}}
    kwargs = dict(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        body={},
        runtime_stage="online",
    )
    await svc.create_cron(device_uuid="sandbox", **kwargs)
    assert svc._transport.invoke.await_count == 1
    svc._device_provider.list_devices_by_runtime_binding.assert_not_called()
    with pytest.raises(CronRelayError) as exc:
        await svc.create_cron(device_uuid="another-sandbox", **kwargs)
    assert exc.value.error_code == 404
    assert svc._transport.invoke.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error,code", [(TimeoutError(), 504), (RuntimeError("Unavailable"), 409)]
)
async def test_device_query_failure_is_explicit(error, code):
    svc = service()
    svc._device_provider.list_devices_by_runtime_binding.side_effect = error
    with pytest.raises(CronRelayError) as exc:
        await svc.create_cron(
            bot_id="bot",
            user_id="owner",
            nick_name="Owner",
            body={},
            runtime_stage="online",
        )
    assert exc.value.error_code == code
    svc._transport.invoke.assert_not_called()


@pytest.mark.asyncio
async def test_list_is_routed_to_caller_and_decorates_every_row():
    svc = service(caller=True)
    svc._transport.invoke.return_value = {
        "success": True,
        "data": [{"id": "task-a"}, {"id": "task-b"}],
    }
    result = await svc.list_all_crons(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        runtime_stage="online",
        device_uuid="instance-a",
        operator_id="caller",
    )
    assert [row["device_uuid"] for row in result["data"]] == ["instance-a", "instance-a"]
    assert [row["operator_id"] for row in result["data"]] == ["caller", "caller"]
    assert svc._transport.invoke.await_count == 1
    with pytest.raises(CronRelayError):
        await svc.list_all_crons(
            bot_id="all",
            user_id="owner",
            nick_name="Owner",
            runtime_stage="online",
            device_uuid="instance-a",
        )


@pytest.mark.asyncio
async def test_adapter_failure_preserves_result_and_records_failure(monkeypatch):
    from agentclaw.community.core.cron.services import cron_targeted_operations

    log = MagicMock()
    monkeypatch.setattr(cron_targeted_operations, "logger", log)
    svc = service()
    svc._transport.invoke.return_value = {
        "success": False,
        "message": "rejected",
        "data": None,
    }
    result = await svc.create_cron(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        body={},
        runtime_stage="online",
        device_uuid="instance-a",
    )
    assert result == {"success": False, "message": "rejected", "data": None}
    output = "\n".join(call.args[0] % call.args[1:] for call in log.mock_calls)
    assert "cron.transport.failure" in output
    assert "success=False" in output


def test_same_namespace_injector_resolves_cron_dependencies(test_injector):
    from agentclaw.community.core.runtime_binding.service import (
        RuntimeBindingResolutionService,
    )
    from agentclaw.community.core.bot_collaborator.services.collaborator_service import (
        CollaboratorService,
    )
    from agentclaw.community.api.cron_relay_service import CronRelayServiceProtocol

    svc = test_injector.get(CronRelayServiceProtocol)
    assert type(svc) is CronRelayService
    assert svc._runtime_bindings is test_injector.get(RuntimeBindingResolutionService)
    assert svc._collaborators is test_injector.get(CollaboratorService)


@pytest.mark.asyncio
async def test_target_failure_does_not_claim_transport_was_called(monkeypatch):
    from agentclaw.community.core.cron.services import cron_targeted_operations

    log = MagicMock()
    monkeypatch.setattr(cron_targeted_operations, "logger", log)
    svc = service()
    with pytest.raises(CronRelayError):
        await svc.create_cron(
            bot_id="bot",
            user_id="owner",
            nick_name="Owner",
            body={},
            runtime_stage="online",
            device_uuid="wrong-instance",
        )
    output = "\n".join(call.args[0] % call.args[1:] for call in log.mock_calls)
    assert "cron.failure" in output
    assert "does not belong" in output
    assert "cron.transport.failure" not in output
    assert "cron.transport.request" not in output
    svc._transport.invoke.assert_not_called()


@pytest.mark.asyncio
async def test_running_rows_keep_caller_target_metadata():
    svc = service(caller=True)
    svc._transport.invoke.return_value = {
        "success": True,
        "data": {"running": [{"task_id": "job"}]},
    }
    result = await svc.list_running_crons(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        runtime_stage="online",
        device_uuid="instance-a",
        operator_id="caller",
    )
    assert result["data"][0]["device_uuid"] == "instance-a"
    assert result["data"][0]["operator_id"] == "caller"


def test_log_projection_includes_notify_contract_fields_only():
    from agentclaw.community.core.cron.services.cron_targeted_operations import (
        _cron_business_fields,
    )

    fields = _cron_business_fields(
        {
            "name": "Daily",
            "notify": {"enabled": True, "user_ids": ["staff"], "token": "hidden"},
            "Authorization": "hidden",
            "sessionKey": "visible",
        }
    )
    assert fields == {
        "name": "Daily",
        "notify": {"enabled": True, "user_ids": ["staff"]},
        "sessionKey": "visible",
    }

@pytest.mark.asyncio
async def test_create_adapter_rejects_non_object_body():
    import inspect
    from unittest.mock import AsyncMock, MagicMock
    from agentclaw.community.adapters.http.cron.router import create_cron
    from agentclaw.community.adapters.http.auth.models import AuthenticatedUser

    request = MagicMock()
    request.json = AsyncMock(return_value=["not an object"])
    svc = MagicMock()
    svc.create_cron = AsyncMock()
    result = await inspect.unwrap(create_cron)(
        request=request,
        user=AuthenticatedUser(
            id="owner", staffId="owner", nickName="Owner", operatorName="Owner"
        ),
        service=svc,
        bot_service=MagicMock(),
    )
    assert result.success is False
    assert result.error_code == 400
    svc.create_cron.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage,message",
    [
        ("verify", "预发运行环境当前不可用，请先发布到预发，待实例就绪后重试。"),
        ("online", "生产运行环境当前不可用，请先发布到生产，待实例就绪后重试。"),
    ],
)
async def test_unavailable_stage_returns_actionable_business_error(stage, message, caplog):
    svc = service()
    cause = EngineStageNotLiveError(f"no live {stage} runtime for bot=bot env=pre")
    svc._runtime_bindings.resolve.side_effect = cause
    with pytest.raises(CronRelayError) as caught:
        await svc.create_cron(
            bot_id="bot",
            user_id="owner",
            nick_name="Owner",
            body={"name": "Daily"},
            runtime_stage=stage,
            authenticated_user_id="owner",
        )
    assert caught.value.error_code == 409
    assert str(caught.value) == message
    assert caught.value.__cause__ is cause
    svc._transport.invoke.assert_not_awaited()
    assert "cron.target.runtime_unavailable" in caplog.text
    assert str(cause) in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("bot_filter", ["bot", "all"])
async def test_default_listing_uses_authenticated_users_caller_not_parent(bot_filter):
    """Owner-scoped Bot lookup must not choose the owner's Caller container."""
    svc = service(caller=True, provider="local")
    caller = dict(svc._bot_provider.get_bot.return_value)
    svc._bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": [caller]}
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(conn_info={"binding": 1})
    svc._publish_repo.get_latest_by_source_bot_and_status.return_value = None
    svc._resolver.resolve_for_binding.side_effect = lambda binding, actor, **kw: SimpleNamespace(
        conn_info={"binding": binding, "actor": actor}
    )
    svc._transport.invoke.side_effect = lambda conn, *args, **kw: {
        "success": True,
        "data": [{"id": "caller-job" if conn.get("binding") == 99 else "parent-job"}],
    }

    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id=bot_filter,
        authenticated_user_id="viewer",
    )

    assert [row["id"] for row in result["data"]] == ["caller-job"]
    assert result["data"][0]["operator_id"] == "viewer"
    assert result["data"][0]["runtime_stage"] == "online"
    assert result["failed_targets"] == []
    request = svc._runtime_bindings.resolve.call_args.args[0]
    assert (request.owner_id, request.actor_user_id, request.stage) == ("owner", "viewer", "online")
    assert svc._resolver.resolve_for_binding.call_args.args == (99, "viewer")
    svc._publish_repo.get_latest_by_source_bot_and_status.assert_not_called()


@pytest.mark.asyncio
async def test_default_listing_merges_shared_and_callers_existing_instances():
    svc = service(caller=True)
    caller = dict(svc._bot_provider.get_bot.return_value)
    personal = dict(caller, bot_id="personal", bot_type="personal", call_type="owner", binding_id=2)
    svc._bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": [personal, caller]}
    svc._device_provider.get_device.side_effect = lambda *, binding_id: {
        "status": "ACTIVE", "device_provider": "baas" if binding_id == 99 else "local"
    }
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(conn_info={"binding": 2})
    svc._resolver.resolve_for_binding.side_effect = lambda binding, actor, **kw: SimpleNamespace(
        conn_info={"binding": binding, "actor": actor, "device": kw.get("device_uuid")}
    )
    svc._transport.invoke.side_effect = lambda conn, *args, **kw: {
        "success": True, "data": [{"id": "same-id", "source": conn["binding"]}],
    }

    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="all", authenticated_user_id="viewer",
    )

    assert sorted(row["source"] for row in result["data"]) == [2, 99, 99]
    caller_rows = [row for row in result["data"] if row["source"] == 99]
    assert {row["device_uuid"] for row in caller_rows} == {"instance-a", "instance-b"}
    assert {row["operator_id"] for row in caller_rows} == {"viewer"}
    assert {call.args[1] for call in svc._resolver.resolve_for_binding.call_args_list} == {"viewer"}
    assert result["total"] == 3
    svc._runtime_bindings.resolve.assert_called_once()
    svc._device_provider.list_devices_by_runtime_binding.assert_called_once_with(
        binding_id=99, timeout=10.0,
    )


@pytest.mark.asyncio
async def test_missing_current_caller_does_not_fall_back_or_block_other_bots():
    svc = service(caller=True, provider="local")
    caller = dict(svc._bot_provider.get_bot.return_value)
    personal = dict(caller, bot_id="personal", bot_type="personal", call_type="owner", binding_id=2)
    svc._bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": [caller, personal]}
    svc._runtime_bindings.resolve.side_effect = CallerInstanceNotReadyError("Caller instance is not ready")
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(conn_info={"binding": 2})
    svc._transport.invoke.return_value = {"success": True, "data": [{"id": "personal-job"}]}

    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="all", authenticated_user_id="viewer",
    )

    assert [row["id"] for row in result["data"]] == ["personal-job"]
    assert len(result["failed_targets"]) == 1
    assert result["failed_targets"][0]["bot_id"] == "bot"
    assert result["failed_targets"][0]["reason"] == "caller_unavailable"
    assert svc._transport.invoke.await_count == 1
    assert svc._resolver.resolve_for_bot.call_args.args[:2] == ("personal", "owner")
    svc._resolver.resolve_for_binding.assert_not_called()


@pytest.mark.asyncio
async def test_default_caller_online_filter_and_internal_user_fallback():
    svc = service(caller=True, provider="local")
    svc._transport.invoke.return_value = {"success": True, "data": [{"id": "job"}]}
    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="bot", runtime_stage="online",
    )
    assert result["data"][0]["operator_id"] == "owner"
    assert svc._runtime_bindings.resolve.call_args.args[0].actor_user_id == "owner"


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["draft", "verify"])
async def test_explicit_non_online_listing_does_not_select_caller(stage):
    svc = service(caller=True, provider="local")
    svc._publish_repo.get_latest_by_source_bot_and_status.return_value = None
    svc._publish_repo.get_retained_verify_by_source_bot_id_and_owner.return_value = None
    svc._transport.invoke.return_value = {"success": True, "data": []}
    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="bot", runtime_stage=stage,
        authenticated_user_id="viewer",
    )
    assert result["success"] is True
    svc._runtime_bindings.resolve.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [CallerInstanceNotReadyError("not ready"), RuntimeError("lookup failed")])
async def test_caller_resolution_failures_return_failed_targets_without_parent_read(error):
    svc = service(caller=True, provider="local")
    svc._runtime_bindings.resolve.side_effect = error
    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="bot", authenticated_user_id="viewer",
    )
    assert result["data"] == []
    assert result["failed_targets"][0]["reason"] == "caller_unavailable"
    svc._transport.invoke.assert_not_called()
    svc._publish_repo.get_latest_by_source_bot_and_status.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_implicit_caller_read_keeps_boundary_logs_and_credentials_private(monkeypatch, fails):
    from agentclaw.community.core.cron.services import cron_targeted_operations, cron_relay

    log = MagicMock()
    monkeypatch.setattr(cron_targeted_operations, "logger", log)
    monkeypatch.setattr(cron_relay, "logger", log)
    svc = service(caller=True, provider="local")
    if fails:
        svc._transport.invoke.side_effect = ValueError("adapter offline")
    else:
        svc._transport.invoke.return_value = {
            "success": True,
            "data": [{"id": "caller-job", "sessionKey": "business-session", "Authorization": "response-secret"}],
        }
    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="bot", authenticated_user_id="viewer",
    )
    output = "\n".join(call.args[0] % call.args[1:] for call in log.mock_calls if call.args)
    assert "cron.list.caller_selected" in output
    assert "cron.request" in output
    assert "cron.transport.request" in output
    assert "viewer" in output and "owner" in output and "99" in output
    assert "test-secret" not in output and "response-secret" not in output
    if fails:
        assert result["data"] == []
        assert len(result["failed_targets"]) == 1
        assert "cron.transport.failure" in output
        assert "exception_type=ValueError" in output
    else:
        assert result["data"][0]["id"] == "caller-job"
        assert "cron.transport.success" in output and "cron.response" in output
        assert "business-session" in output


@pytest.mark.asyncio
async def test_caller_read_timeout_is_classified_and_keeps_other_bots(monkeypatch):
    from agentclaw.community.core.cron.services import cron_relay
    from agentclaw.community.plugin_api.device_adapter_transport import (
        DeviceAdapterTimeoutError,
    )

    log = MagicMock()
    monkeypatch.setattr(cron_relay, "logger", log)
    svc = service(caller=True, provider="local")
    caller = dict(svc._bot_provider.get_bot.return_value)
    personal = dict(caller, bot_id="personal", bot_type="personal", call_type="owner", binding_id=2)
    svc._bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": [personal, caller]}
    svc._device_provider.get_device.side_effect = lambda *, binding_id: {
        "status": "ACTIVE", "device_provider": "local", "device_id": "sandbox"
    }
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(conn_info={"binding": 2})
    svc._resolver.resolve_for_binding.side_effect = lambda binding, *args, **kwargs: SimpleNamespace(
        conn_info={"binding": binding}
    )

    async def invoke(conn, *args, **kwargs):
        if conn.get("binding") == 99:
            raise DeviceAdapterTimeoutError("Adapter request timed out: GET /api/cron")
        return {"success": True, "data": [{"id": "personal-job"}]}

    svc._transport.invoke = AsyncMock(side_effect=invoke)

    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="all", authenticated_user_id="viewer",
    )

    # 超时的 Caller 实例按 cron_api_timeout 分类，其他 Bot 的结果照常返回。
    assert [row["id"] for row in result["data"]] == ["personal-job"]
    assert [f["reason"] for f in result["failed_targets"]] == ["cron_api_timeout"]
    assert "no response within" in result["failed_targets"][0]["message"]
    output = "\n".join(call.args[0] % call.args[1:] for call in log.mock_calls if call.args)
    assert "[list_all_crons] Adapter request timed out" in output
    log.error.assert_not_called()


@pytest.mark.asyncio
async def test_caller_read_device_offline_is_classified_and_keeps_other_bots(monkeypatch):
    """BaaS BOT_NOT_FOUND 映射出的 DeviceOfflineError 是预期设备可用性失败:
    按 device_unavailable 分类走 WARNING,不产生 ERROR 级告警,其他 Bot 照常返回。"""
    from agentclaw.community.core.cron.services import cron_relay
    from agentclaw.community.core.devices.services.device_context import (
        DeviceOfflineError,
    )

    log = MagicMock()
    monkeypatch.setattr(cron_relay, "logger", log)
    svc = service(caller=True, provider="local")
    caller = dict(svc._bot_provider.get_bot.return_value)
    personal = dict(caller, bot_id="personal", bot_type="personal", call_type="owner", binding_id=2)
    svc._bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": [personal, caller]}
    svc._device_provider.get_device.side_effect = lambda *, binding_id: {
        "status": "ACTIVE", "device_provider": "local", "device_id": "sandbox"
    }
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(conn_info={"binding": 2})

    def resolve_for_binding(binding, *args, **kwargs):
        if binding == 99:
            raise DeviceOfflineError(
                "Bot not found on BaaS for binding=99 "
                "(bot released, expired or unpublished)"
            )
        return SimpleNamespace(conn_info={"binding": binding})

    svc._resolver.resolve_for_binding = MagicMock(side_effect=resolve_for_binding)
    svc._transport.invoke = AsyncMock(
        side_effect=lambda conn, *args, **kwargs: {
            "success": True, "data": [{"id": "personal-job"}]
        }
    )

    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="all", authenticated_user_id="viewer",
    )

    assert [row["id"] for row in result["data"]] == ["personal-job"]
    assert [f["reason"] for f in result["failed_targets"]] == ["device_unavailable"]
    assert "Bot not found on BaaS" in result["failed_targets"][0]["message"]
    output = "\n".join(call.args[0] % call.args[1:] for call in log.mock_calls if call.args)
    assert "[list_all_crons] Device unavailable" in output
    log.error.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (DeviceOfflineError("Bot not found on BaaS for binding=99"), "device_unavailable"),
        (DeviceConnectionUnavailableError("temporarily unavailable"), "cron_api_failed"),
        (ValueError("boom"), "cron_api_failed"),
    ],
)
async def test_list_running_crons_shares_fetch_failure_classification(error, reason):
    """list_running_crons 聚合分支与 list_all_crons 共用异常分类:
    预期设备可用性失败 (DeviceOfflineError) → device_unavailable,
    暂时连接故障 (DeviceConnectionUnavailableError) 与其余异常 → cron_api_failed。"""
    svc = service(provider="local", devices=("instance-a",))
    bot = dict(
        svc._bot_provider.get_bot.return_value,
        bot_id="personal",
        bot_type="personal",
        call_type="owner",
        binding_id=2,
    )
    svc._bot_provider.get_bot.return_value = bot
    svc._device_provider.get_device.side_effect = lambda *, binding_id: {
        "status": "ACTIVE", "device_provider": "local", "device_id": "sandbox"
    }
    svc._fetch_runtime_target_crons = AsyncMock(side_effect=error)

    result = await svc.list_running_crons(
        user_id="owner", nick_name="Owner", bot_id="personal"
    )

    assert result["data"] == []
    assert [f["reason"] for f in result["failed_targets"]] == [reason]


@pytest.mark.asyncio
async def test_list_running_crons_device_offline_through_real_fetch_path(monkeypatch):
    """经真实 _prepare_runtime_query/_fetch_runtime_target_crons 路径验证:
    resolver 阶段映射出的 DeviceOfflineError (BaaS BOT_NOT_FOUND) 产出的
    失败项 reason 为 device_unavailable,而不是通用 resolver_failed。"""
    from agentclaw.community.core.cron.services import cron_runtime_targets

    log = MagicMock()
    monkeypatch.setattr(cron_runtime_targets, "logger", log)
    svc = service(provider="local", devices=("instance-a",))
    bot = dict(
        svc._bot_provider.get_bot.return_value,
        bot_id="personal",
        bot_type="personal",
        call_type="owner",
        binding_id=2,
    )
    svc._bot_provider.get_bot.return_value = bot
    svc._device_provider.get_device.side_effect = lambda *, binding_id: {
        "status": "ACTIVE", "device_provider": "local", "device_id": "sandbox"
    }
    svc._resolver.resolve_for_bot.side_effect = DeviceOfflineError(
        "Bot not found on BaaS for binding=2 (bot released, expired or unpublished)"
    )

    result = await svc.list_running_crons(
        user_id="owner", nick_name="Owner", bot_id="personal"
    )

    assert result["data"] == []
    failed = result["failed_targets"]
    assert len(failed) == 1
    assert failed[0]["reason"] == "device_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (DeviceOfflineError("Bot not found on BaaS for binding=2"), "device_unavailable"),
        (DeviceConnectionUnavailableError("temporarily unavailable"), "cron_api_failed"),
    ],
)
async def test_list_running_crons_transport_failures_classified_through_real_fetch_path(
    monkeypatch, error, reason
):
    """经真实 _fetch_runtime_target_crons 验证 transport 层异常分类:
    DeviceOfflineError → device_unavailable (WARNING),
    暂时连接故障 DeviceConnectionUnavailableError → cron_api_failed (ERROR)。"""
    from agentclaw.community.core.cron.services import cron_runtime_targets

    log = MagicMock()
    monkeypatch.setattr(cron_runtime_targets, "logger", log)
    svc = service(provider="local", devices=("instance-a",))
    bot = dict(
        svc._bot_provider.get_bot.return_value,
        bot_id="personal",
        bot_type="personal",
        call_type="owner",
        binding_id=2,
    )
    svc._bot_provider.get_bot.return_value = bot
    svc._device_provider.get_device.side_effect = lambda *, binding_id: {
        "status": "ACTIVE", "device_provider": "local", "device_id": "sandbox"
    }
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(conn_info={"binding": 2})
    svc._transport.invoke = AsyncMock(side_effect=error)

    result = await svc.list_running_crons(
        user_id="owner", nick_name="Owner", bot_id="personal"
    )

    assert result["data"] == []
    failed = result["failed_targets"]
    assert len(failed) == 1
    assert failed[0]["reason"] == reason
    output = "\n".join(call.args[0] % call.args[1:] for call in log.mock_calls if call.args)
    if isinstance(error, DeviceOfflineError):
        assert "[_fetch_runtime_target_crons] Device unavailable" in output
        log.error.assert_not_called()
    else:
        assert "[_fetch_runtime_target_crons] Adapter request failed" in output
        log.error.assert_called_once()


# 下游 Arca 沙箱已回收/不存在时，engine adapter 以 HTTP 500 + 结构化信封回包，
# 经 transport 边界 (is_runtime_sandbox_unavailable_response -> _map_status_error)
# 翻译为 provider-neutral 的 DeviceOfflineError（见 plugins/community/
# device_adapter_transport）。复用 transport 的判定函数驱动真实 list_all_crons
# 的 caller_binding -> classify_cron_fetch_exception 分支：DeviceOfflineError
# 降级为 WARNING + device_unavailable，而通用 5xx 信封仍保持 ERROR + cron_api_failed。
_SANDBOX_NOT_EXIST_BODY = (
    '{"success":false,"message":"报错类型: 沙箱信息前置校验失败, '
    '原始信息: sandbox info not exist","code":"11-50003","data":null}'
)
_GENERIC_500_BODY = '{"detail":"upstream failure"}'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("transport_body", "reason", "warns"),
    [
        (_SANDBOX_NOT_EXIST_BODY, "device_unavailable", True),
        (_GENERIC_500_BODY, "cron_api_failed", False),
    ],
)
async def test_list_all_crons_caller_binding_sandbox_envelope_degraded(
    monkeypatch, transport_body, reason, warns
):
    """经真实 list_all_crons 的 caller_binding -> classify_cron_fetch_exception 分支
    验证：transport 边界把沙箱不存在信封经 is_runtime_sandbox_unavailable_response
    识别并翻译为 DeviceOfflineError 后，cron 聚合降级为 device_unavailable
    (WARNING，无 ERROR 告警)；其余 5xx 信封保持 cron_api_failed + ERROR。"""
    from agentclaw.community.core.cron.services import cron_relay

    # 复用 transport 边界的判定函数：沙箱不存在信封被识别为 True，其余 5xx 为 False。
    assert is_runtime_sandbox_unavailable_response(transport_body) is (
        reason == "device_unavailable"
    )

    log = MagicMock()
    monkeypatch.setattr(cron_relay, "logger", log)
    svc = service(caller=True, provider="local")
    caller = dict(svc._bot_provider.get_bot.return_value)
    personal = dict(
        caller, bot_id="personal", bot_type="personal", call_type="owner", binding_id=2
    )
    svc._bot_provider.list_bots_by_owner_or_collaborator.return_value = {
        "items": [personal, caller]
    }
    svc._device_provider.get_device.side_effect = lambda *, binding_id: {
        "status": "ACTIVE", "device_provider": "local", "device_id": "sandbox"
    }
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(conn_info={"binding": 2})
    svc._resolver.resolve_for_binding = MagicMock(
        side_effect=lambda binding, *args, **kwargs: SimpleNamespace(
            conn_info={"binding": binding}
        )
    )

    async def invoke(conn, *args, **kwargs):
        if conn.get("binding") != 99:
            return {"success": True, "data": [{"id": "personal-job"}]}
        if is_runtime_sandbox_unavailable_response(transport_body):
            raise DeviceOfflineError(
                "Adapter runtime sandbox unavailable: " + transport_body
            )
        raise DeviceAdapterHTTPStatusError(500, transport_body)

    svc._transport.invoke = AsyncMock(side_effect=invoke)

    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="all", authenticated_user_id="viewer",
    )

    assert [row["id"] for row in result["data"]] == ["personal-job"]
    assert [f["reason"] for f in result["failed_targets"]] == [reason]
    output = "\n".join(call.args[0] % call.args[1:] for call in log.mock_calls if call.args)
    if warns:
        assert "[list_all_crons] Device unavailable" in output
        log.error.assert_not_called()
    else:
        assert "[list_all_crons] Failed to fetch crons" in output
        log.error.assert_called_once()


@pytest.mark.asyncio
async def test_list_all_crons_real_transport_seam_maps_sandbox_500_to_device_unavailable(
    monkeypatch,
):
    """跨真实 transport -> relay seam 的回归用例（不 mock transport.invoke）。

    上一个用例用 ``AsyncMock`` 直接让 ``transport.invoke`` 抛 ``DeviceOfflineError``，
    只锁住了 relay 侧分类；本用例注入真实 ``CommunityDeviceAdapterTransport``，让其经
    BaaS ``invoke_http`` 返回的 httpx 500（携带沙箱不存在信封）-> 真实
    ``_map_status_error`` -> ``is_runtime_sandbox_unavailable_response`` -> 翻译为
    ``DeviceOfflineError`` -> 真实 ``classify_cron_fetch_exception`` 降级为
    ``device_unavailable`` + WARNING（无 ERROR）。任一侧（transport 翻译 / relay
    分类）静默改坏时本用例会失败，覆盖两者之间的真实 seam。
    """
    import httpx

    from agentclaw.community.core.cron.services import cron_relay
    from agentclaw.community.plugins.community.device_adapter_transport import (
        CommunityDeviceAdapterTransport,
    )

    log = MagicMock()
    monkeypatch.setattr(cron_relay, "logger", log)
    svc = service(caller=True, provider="local")
    caller = dict(svc._bot_provider.get_bot.return_value)
    personal = dict(
        caller, bot_id="personal", bot_type="personal", call_type="owner", binding_id=2
    )
    svc._bot_provider.list_bots_by_owner_or_collaborator.return_value = {
        "items": [personal, caller]
    }
    svc._device_provider.get_device.side_effect = lambda *, binding_id: {
        "status": "ACTIVE", "device_provider": "local", "device_id": "sandbox"
    }
    # 真实 transport 的 _binding_id 读 conn_info["binding_id"]，所以 resolver 返回带
    # binding_id 的 conn_info，让 HTTPStatusError -> DeviceOfflineError -> relay 分类
    # 的端到端 seam 真实驱动（而非 mock invoke 抛 DeviceOfflineError）。
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(
        conn_info={"binding_id": 2, "engine_port": 20003}
    )
    svc._resolver.resolve_for_binding = MagicMock(
        side_effect=lambda binding, *args, **kwargs: SimpleNamespace(
            conn_info={"binding_id": binding, "engine_port": 20003}
        )
    )

    sandbox_envelope = {
        "success": False,
        "message": "报错类型: 沙箱信息前置校验失败, 原始信息: sandbox info not exist",
        "code": "11-50003",
        "data": None,
    }

    def invoke_http(*, bind_id, **kwargs):
        if bind_id == 99:
            return httpx.Response(
                500,
                json=dict(sandbox_envelope),
                request=httpx.Request("GET", "https://proxy.example/api/cron"),
            )
        return httpx.Response(
            200,
            json={"success": True, "data": [{"id": "personal-job"}]},
            request=httpx.Request("GET", "https://proxy.example/api/cron"),
        )

    baas = MagicMock()
    baas.invoke_http.side_effect = invoke_http
    # 注入真实 transport（替换 AsyncMock），让 transport.invoke -> _map_status_error
    # 真实驱动，跨真实 transport -> relay seam 端到端验证降级与无 ERROR 噪音。
    svc._transport = CommunityDeviceAdapterTransport(baas)

    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="all", authenticated_user_id="viewer",
    )

    assert [row["id"] for row in result["data"]] == ["personal-job"]
    assert [f["reason"] for f in result["failed_targets"]] == ["device_unavailable"]
    output = "\n".join(call.args[0] % call.args[1:] for call in log.mock_calls if call.args)
    assert "[list_all_crons] Device unavailable" in output
    log.error.assert_not_called()




@pytest.mark.asyncio
async def test_caller_read_transient_unavailability_keeps_error_classification(monkeypatch):
    """暂时连接故障 (timeout/5xx 映射的 DeviceConnectionUnavailableError) 不并入
    预期设备降级:caller 聚合保持 ERROR 日志与 cron_api_failed 分类。"""
    from agentclaw.community.core.cron.services import cron_relay

    log = MagicMock()
    monkeypatch.setattr(cron_relay, "logger", log)
    svc = service(caller=True, provider="local")
    caller = dict(svc._bot_provider.get_bot.return_value)
    personal = dict(caller, bot_id="personal", bot_type="personal", call_type="owner", binding_id=2)
    svc._bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": [personal, caller]}
    svc._device_provider.get_device.side_effect = lambda *, binding_id: {
        "status": "ACTIVE", "device_provider": "local", "device_id": "sandbox"
    }
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(conn_info={"binding": 2})

    def resolve_for_binding(binding, *args, **kwargs):
        if binding == 99:
            raise DeviceConnectionUnavailableError(
                "Device connection is temporarily unavailable for binding=99"
            )
        return SimpleNamespace(conn_info={"binding": binding})

    svc._resolver.resolve_for_binding = MagicMock(side_effect=resolve_for_binding)
    svc._transport.invoke = AsyncMock(
        side_effect=lambda conn, *args, **kwargs: {
            "success": True, "data": [{"id": "personal-job"}]
        }
    )

    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="all", authenticated_user_id="viewer",
    )

    assert [row["id"] for row in result["data"]] == ["personal-job"]
    assert [f["reason"] for f in result["failed_targets"]] == ["cron_api_failed"]
    output = "\n".join(call.args[0] % call.args[1:] for call in log.mock_calls if call.args)
    assert "[list_all_crons] Failed to fetch crons" in output


@pytest.mark.asyncio
async def test_caller_read_generic_failure_keeps_error_classification(monkeypatch):
    # 非超时异常仍保持 ERROR 日志和 cron_api_failed 分类，不与超时混同。
    from agentclaw.community.core.cron.services import cron_relay

    log = MagicMock()
    monkeypatch.setattr(cron_relay, "logger", log)
    svc = service(caller=True, provider="local")
    svc._transport.invoke = AsyncMock(side_effect=ValueError("adapter offline"))

    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="bot", authenticated_user_id="viewer",
    )

    assert result["data"] == []
    assert result["failed_targets"][0]["reason"] == "cron_api_failed"
    log.error.assert_called_once()


@pytest.mark.asyncio
async def test_unsupported_caller_engine_is_not_resolved_or_queried():
    svc = service(caller=True)
    svc._bot_provider.get_bot.return_value["active_engine"] = "hermes"
    result = await svc.list_all_crons(user_id="owner", nick_name="Owner", bot_id="bot")
    assert result["data"] == [] and result["failed_targets"] == []
    svc._runtime_bindings.resolve.assert_not_called()
    svc._transport.invoke.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("bot_filter", ["bot", "all"])
@pytest.mark.parametrize("stage_filter", [None, "draft", "verify", "online"])
async def test_teclaw_caller_lists_service_stage_bindings(bot_filter, stage_filter, caplog):
    svc = service(caller=True, provider="teclaw", devices=("instance-a",))
    bot = svc._bot_provider.get_bot.return_value
    bot["active_engine"] = "teclaw"
    svc._bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": [bot]}
    svc._publish_repo.get_latest_by_source_bot_and_status.side_effect = (
        lambda **kwargs: SimpleNamespace(
            id=8, status=kwargs["status"], ext={"binding": {"verify": 2, "online": 3}}
        )
    )
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(conn_info={"binding": 1})
    svc._resolver.resolve_for_binding.side_effect = lambda binding, *args, **kwargs: SimpleNamespace(
        conn_info={"binding": binding}
    )
    svc._resolver.resolve_for_binding_invoke.side_effect = svc._resolver.resolve_for_binding.side_effect
    svc._transport.invoke.side_effect = lambda conn, *args, **kwargs: {
        "success": True, "data": [{"id": "job", "binding": conn["binding"]}]
    }
    with caplog.at_level("INFO"):
        result = await svc.list_all_crons(
            user_id="owner", nick_name="Owner", bot_id=bot_filter,
            runtime_stage=stage_filter, authenticated_user_id="viewer",
        )
    expected = {"draft": 1, "verify": 2, "online": 3}
    if stage_filter:
        expected = {stage_filter: expected[stage_filter]}
    assert {row["runtime_stage"]: row["binding"] for row in result["data"]} == expected
    assert result["failed_targets"] == []
    svc._runtime_bindings.resolve.assert_not_called()
    assert "cron.list.teclaw_stage_targets" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["draft", "verify", "online"])
async def test_teclaw_caller_targeted_stage_reads_are_allowed(stage):
    svc = service(caller=True, provider="teclaw")
    svc._bot_provider.get_bot.return_value["active_engine"] = "teclaw"
    svc._runtime_bindings.resolve.return_value = ResolvedRuntimeBinding(
        99, RuntimeBindingSource.SERVICE_DRAFT if stage == "draft" else
        RuntimeBindingSource.SERVICE_VERIFY if stage == "verify" else RuntimeBindingSource.SERVICE_ONLINE,
    )
    svc._transport.invoke.return_value = {"success": True, "data": [{"id": "job"}]}
    result = await svc.list_all_crons(
        user_id="owner", nick_name="Owner", bot_id="bot", runtime_stage=stage,
        device_uuid="instance-a", authenticated_user_id="owner",
    )
    assert result["data"][0]["runtime_stage"] == stage
    svc._resolver.resolve_for_binding.assert_called_once_with(
        99, "owner", bot_id="bot", device_uuid="instance-a"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["owner", "new-owner"])
@pytest.mark.parametrize("selected_device", ["instance-a", "foreign-instance"])
async def test_draft_history_without_operator_keeps_instance_and_authorization(owner, selected_device):
    svc = service()
    svc._bot_provider.get_bot.return_value["owner_id"] = owner
    svc._transport.invoke.return_value = {"success": True, "data": {"runs": [{"job_id": "job", "status": "ok"}]}}
    kwargs = dict(bot_id="bot", user_id="owner", nick_name="Owner", task_id="job",
                  runtime_stage="draft", device_uuid=selected_device, authenticated_user_id=owner)
    if selected_device == "foreign-instance":
        with pytest.raises(CronRelayError) as exc:
            await svc.get_cron_runs(**kwargs)
        assert exc.value.error_code == 404
        svc._transport.invoke.assert_not_called()
    else:
        result = await svc.get_cron_runs(**kwargs)
        assert result["data"]["runs"][0]["status"] == "ok"
        assert svc._transport.invoke.await_count == 1
        request = svc._runtime_bindings.resolve.call_args.args[0]
        assert request.owner_id == owner
        assert request.actor_user_id == owner
        assert request.stage == "draft"
        svc._resolver.resolve_for_binding.assert_called_once_with(99, owner, bot_id="bot", device_uuid=selected_device)
    svc._resolver.resolve_for_bot.assert_not_called()


@pytest.mark.asyncio
async def test_targeted_update_cron_adapter_no_fields_response_is_noop():
    """Adapter 400 "No fields to update" 在定向路径同样按幂等 no-op 返回，
    并回读任务当前记录作为 data（与其它 update 成功响应形状一致）。"""
    svc = service(caller=True)
    exc = DeviceAdapterHTTPStatusError(400, '{"detail":"No fields to update"}')
    assert cron_runtime_operations._is_no_fields_to_update_error(exc)
    current_job = {"task_id": "job", "name": "Daily", "enabled": True}

    async def invoke(conn_info, method, path, body=None, params=None, *, timeout=None):
        if method == "PUT":
            raise exc
        return {"success": True, "data": dict(current_job)}

    svc._transport.invoke = AsyncMock(side_effect=invoke)

    result = await svc.update_cron(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        task_id="job",
        body={"command": "Edited task"},
        runtime_stage="online",
        device_uuid="instance-a",
        operator_id="caller",
        authenticated_user_id="owner",
    )

    assert result["success"] is True
    assert result["message"] == "No fields to update"
    assert result["error_code"] == 200
    # 定向 GET 详情会附带 bot/deployment 上下文装饰；任务字段即当前记录。
    assert result["data"]["task_id"] == current_job["task_id"]
    assert result["data"]["name"] == current_job["name"]
    assert result["data"]["enabled"] == current_job["enabled"]
    assert result["failed_targets"] == []
    # PUT 被拒绝后回读了一次 GET。
    assert svc._transport.invoke.await_count == 2


@pytest.mark.asyncio
async def test_targeted_update_cron_unrecognized_keys_not_degraded():
    """定向路径同样只对空体/已识别字段的更新体降级；拼错/未识别键按 400 上抛。"""
    svc = service(caller=True)
    exc = DeviceAdapterHTTPStatusError(400, '{"detail":"No fields to update"}')

    async def invoke(conn_info, method, path, body=None, params=None, *, timeout=None):
        raise exc

    svc._transport.invoke = AsyncMock(side_effect=invoke)

    with pytest.raises(DeviceAdapterHTTPStatusError):
        await svc.update_cron(
            bot_id="bot",
            user_id="owner",
            nick_name="Owner",
            task_id="job",
            body={"modle": "typo-key"},
            runtime_stage="online",
            device_uuid="instance-a",
            operator_id="caller",
            authenticated_user_id="owner",
        )
    assert svc._transport.invoke.await_count == 1
