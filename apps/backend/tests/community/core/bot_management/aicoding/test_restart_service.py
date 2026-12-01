"""Actual BotService lifecycle + coding worker, with only platform I/O faked."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from agentclaw.community.core.bot_management.engines.aicoding.restart_dependencies import RestartBackupDependencies

from agentclaw.community.core.bot_management.engines.aicoding.restart_state import (
    journal,
    task_key,
    TASK_TYPE,
)
from agentclaw.community.core.bot_management.engines.aicoding.restart_task import (
    AicodingRestartHandler,
)
from agentclaw.community.core.bot_management.engines.aicoding.restart_backup import (
    AicodingRestartBackupMixin,
    RestartBackupError,
)
from agentclaw.community.core.task_queue.types import (
    Reschedule,
    Complete,
    Fail,
    EnqueueResult,
    TaskStatus,
)
from tests.community.core.bot_management.services.test_bot_service_restart_idempotency import (
    _make_service,
)
from tests.community.core.bot_management.aicoding.test_restart_task import (
    Repository,
    Queue,
)


class PlatformQueue(Queue):
    def __init__(self):
        super().__init__()
        self.provider_tasks = []

    def enqueue(
        self, kind, payload, deadline_seconds, *, idempotency_key=None, delay_seconds=0
    ):
        if idempotency_key is None:
            self.provider_tasks.append((kind, payload))
            return EnqueueResult(
                SimpleNamespace(id=100, payload=payload, status=TaskStatus.PENDING),
                True,
            )
        return super().enqueue(
            kind, payload, deadline_seconds, idempotency_key=idempotency_key
        )


@pytest.fixture
def lifecycle():
    repo, queue = Repository(), PlatformQueue()
    repo.bot.update(
        entity_type="staff",
        template_type="personalCoding",
        bot_name="Coding",
        engine_types=["aicoding"],
    )

    def update(_bot_id, _owner, values, *, expected_binding_id=None):
        if expected_binding_id is not None and repo.bot.get("binding_id") != expected_binding_id:
            return None
        repo.bot.update(deepcopy(values))
        return deepcopy(repo.bot)

    repo.update_by_owner = update
    binding = dict(
        id=7, status="ACTIVE", device_provider="baas", device_id="old", device_props={}
    )
    device = Mock()
    device.get_device.side_effect = lambda **_: SimpleNamespace(
        **binding, to_dict=lambda: deepcopy(binding)
    )
    binding_repo = Mock()

    def update_props(*, binding_id, props):
        binding["device_props"].update(props)

    def update_status(*, binding_id, status):
        binding["status"] = str(status.value if hasattr(status, "value") else status)

    def clear_intent(*, binding_id, publish_id, request_id, keys):
        if binding["device_props"].get("restart_request_id") != request_id:
            return False
        update_props(binding_id=binding_id, props=dict.fromkeys(keys))
        return True

    def adopt_publish(*, binding_id, request_id, workflow_baseline, publish_id):
        props = binding["device_props"]
        if (
            props.get("restart_request_id") != request_id
            or props.get("restart_workflow_baseline") != workflow_baseline
            or props.get("restart_publish_id") is not None
        ):
            return False
        update_props(
            binding_id=binding_id,
            props={"publish_id": str(publish_id), "restart_publish_id": str(publish_id)},
        )
        return True

    binding_repo.update_device_props.side_effect = update_props
    binding_repo.update_status.side_effect = update_status
    binding_repo.clear_baas_restart_intent_if_matches.side_effect = clear_intent
    binding_repo.adopt_baas_restart_publish_if_matches.side_effect = adopt_publish
    platform = Mock()
    platform.list_bot_publishes.return_value = [{"id": 10}]
    platform.upgrade_bot.return_value = {"publish_id": 12}  # unchanged other engines
    platform.post_bots_api.return_value = {"publish_id": 12}
    platform._build_create_bot_payload.return_value = {"config": {}}
    service = _make_service(
        bot_repository=repo,
        device_binding_repo=binding_repo,
        device_provider=device,
        baas_service_provider=lambda: platform,
        task_queue_service=queue,
    )
    service._template_service.get_template.return_value = None
    service._template_service.get_template_config.return_value = None
    service._resolve_bcn_provider_connection_mode = Mock(return_value="ws")
    service._build_engine_extra_envs = Mock(return_value=None)
    service._attach_template_uid_context = Mock(return_value=None)
    service._resolve_baas_restart_template_uuid = Mock(return_value=None)
    progress = Mock(return_value={"status": "PENDING"})
    handler = AicodingRestartHandler(
        repository=repo,
        task_queue=queue,
        bot_service_provider=lambda: service,
        publish_progress=progress,
    )
    return SimpleNamespace(
        repo=repo,
        queue=queue,
        binding=binding,
        platform=platform,
        service=service,
        handler=handler,
        progress=progress,
    )


@pytest.mark.asyncio
async def test_real_baas_restart_observes_existing_intent_after_platform_call(lifecycle):
    s = lifecycle
    accepted = await s.service.restart_bot_async(bot_id="b", user_id="o")
    assert accepted["status"] == "ACTIVE"
    s.platform.post_bots_api.assert_not_called()

    def upgrade(**kwargs):
        record = journal(s.repo.bot)
        assert record["phase"] == "RESTARTING"
        assert "handoff" not in record
        assert s.binding["device_props"]["restart_workflow_baseline"] == 10
        assert s.repo.bot["status"] == "PENDING"
        assert s.binding["status"] == "PENDING"
        assert len(s.queue.provider_tasks) == 1
        return {"publish_id": 12}

    s.platform.post_bots_api.side_effect = upgrade
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    with patch.object(
        AicodingRestartBackupMixin, "_prepare_restart", return_value=lambda: None
    ):
        assert isinstance(s.handler.handle(task.payload), Reschedule)
    record = journal(s.repo.bot)
    assert record["handoff"]["publish_id"] == "12"
    assert s.service.get_bot("b", "o")["status"] == "PENDING"
    s.repo.bot["status"] = "ACTIVE"
    s.binding["status"] = "ACTIVE"
    # Old runtime ACTIVE is not enough; the exact workflow is still pending.
    assert isinstance(s.handler.handle(task.payload), Reschedule)
    s.repo.bot["ext"]["restart_publish_id"] = "12"
    s.binding["device_props"]["restart_request_id"] = None
    s.progress.return_value = {"status": "SUCCESS"}
    assert isinstance(s.handler.handle(task.payload), Complete)
    s.platform.post_bots_api.assert_called_once()
    assert s.service.get_bot("b", "o")["status"] == "ACTIVE"


@pytest.mark.asyncio
async def test_real_backup_failure_never_reaches_platform(lifecycle):
    s = lifecycle
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    with patch.object(
        AicodingRestartBackupMixin,
        "_prepare_restart",
        side_effect=RestartBackupError("backup_failed", "secret"),
    ):
        assert isinstance(s.handler.handle(task.payload), Fail)
    s.platform.post_bots_api.assert_not_called()
    assert not s.queue.provider_tasks
    assert s.repo.bot["binding_id"] == 7
    assert s.service.get_bot("b", "o")["status"] == "ACTIVE"


@pytest.mark.asyncio
async def test_real_lost_baas_response_uses_existing_recovery_intent(lifecycle):
    s = lifecycle
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    def lose_response(**kwargs):
        raise ConnectionError("accepted but response lost")

    s.platform.post_bots_api.side_effect = lose_response
    with patch.object(
        AicodingRestartBackupMixin, "_prepare_restart", return_value=lambda: None
    ):
        assert isinstance(s.handler.handle(task.payload), Reschedule)
    assert journal(s.repo.bot)["phase"] == "WAITING_READY"
    # Simulate the existing durable BaaS poller adopting the workflow.
    s.binding["device_props"]["restart_publish_id"] = "12"
    assert isinstance(s.handler.handle(task.payload), Reschedule)
    s.repo.bot["status"] = "ACTIVE"
    s.binding["status"] = "ACTIVE"
    s.repo.bot["ext"]["restart_publish_id"] = "12"
    s.binding["device_props"]["restart_request_id"] = None
    s.progress.return_value = {"status": "SUCCESS"}
    assert isinstance(s.handler.handle(task.payload), Complete)
    s.platform.post_bots_api.assert_called_once()


@pytest.mark.parametrize("engine", ["aicoding", "claude_code"])
@pytest.mark.parametrize("backup_outcome", ["committed", "transport_error", "legacy", "not_mounted"])
@pytest.mark.asyncio
async def test_real_arca_async_backup_precedes_stop_start(lifecycle, engine, backup_outcome):
    import json
    from agentclaw.community.core.devices.services.device_service_router import DeviceServiceRouter
    from agentclaw.community.core.bot_management.engines.aicoding import restart_backup

    s = lifecycle
    s.repo.bot["active_engine"] = engine
    s.binding.update(device_provider="arca", device_props={"sandbox_id": "old-sandbox@8"})
    events = []
    s.service._resolve_restart_target_provider = Mock(return_value="arca")
    s.service.restart_bot = Mock(side_effect=AssertionError("coding must not use generic restart"))
    provider = s.service._device_service_provider()
    binding_repo = Mock()
    binding_repo.get_by_id.side_effect = lambda _: SimpleNamespace(**deepcopy(s.binding))
    router = DeviceServiceRouter(
        repository=binding_repo, bot_query=Mock(), providers={"arca": provider},
        default_provider_key="arca",
    )
    s.service._device_service_provider = lambda: router
    from agentclaw.community.core.bot_management.engines.aicoding.restart_arca import ArcaRestartTransport
    s.service._restart_backup_dependencies = RestartBackupDependencies(
        baas_runtime=lambda: s.platform,
        arca_transport=lambda: ArcaRestartTransport(provider._exec_shell_new),
    )
    provider.release_device.side_effect = lambda **_: events.append("release")

    def start(**kwargs):
        assert journal(s.repo.bot)["phase"] == "RESTARTING"
        assert s.repo.bot["binding_id"] is None
        events.append("allocate")
        s.repo.bot.update(binding_id=8, status="PENDING")
        s.binding.update(id=8, device_id="new", device_props={"sandbox_id": "new-sandbox"})
        return deepcopy(s.repo.bot)

    s.service.start_bot = Mock(side_effect=start)
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    assert task.payload["sandbox_id"] == "old-sandbox@8"
    assert events == []  # HTTP admission never waits for backup or releases.
    provider._exec_shell_new.assert_not_called()
    operation = task.payload["operation_id"]
    from tests.community.core.bot_management.aicoding.test_restart_fastdisk import detection, detection_command

    def execute(*, device, shell_cmd):
        assert device.device_props == {"sandbox_id": "old-sandbox@8"}
        assert "release" not in events
        if shell_cmd == detection_command():
            events.append("detect")
            return detection()
        assert operation in shell_cmd
        events.append("backup")
        if backup_outcome == "transport_error":
            raise ConnectionError("old sandbox unavailable")
        running = events.count("backup") == 1
        return SimpleNamespace(exit_code=0, stdout=json.dumps({
            "version": 1, "operation_id": operation, "boot_id": "old-boot",
            "status": ("running" if running else "committed")
            if backup_outcome == "committed" else backup_outcome,
            "backup": {"status": "success", "generation_id": "g1", "operation_id": operation},
        }))

    provider._exec_shell_new.side_effect = execute
    with patch.object(restart_backup.time, "sleep"):
        assert isinstance(s.handler.handle(task.payload), Reschedule)
    backup_calls = {"transport_error": 1, "legacy": 1, "not_mounted": 1, "committed": 2}
    assert events == ["detect"] + ["backup"] * backup_calls[backup_outcome] + ["release", "allocate"]
    assert isinstance(s.handler.handle(task.payload), Reschedule)
    s.repo.bot["status"] = "ACTIVE"
    assert isinstance(s.handler.handle(task.payload), Complete)
    s.platform.post_bots_api.assert_not_called()
    provider.exec_shell_new.assert_not_called()  # ordinary exec guards unchanged
    s.service.start_bot.assert_called_once()


@pytest.mark.asyncio
async def test_sync_preflight_failure_does_not_accept_or_stop_runtime(lifecycle):
    s = lifecycle
    s.platform.list_bot_publishes.side_effect = RuntimeError("provider unavailable")
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart") as backup:
        with pytest.raises(Exception, match="snapshot BaaS restart"):
            await s.service.restart_bot_async(bot_id="b", user_id="o")
    backup.assert_not_called()
    s.platform.post_bots_api.assert_not_called()
    assert s.repo.bot["status"] == "ACTIVE"
    assert not s.queue.tasks
    assert not s.queue.provider_tasks


@pytest.mark.asyncio
async def test_pending_is_written_once_for_successful_baas_restart(lifecycle):
    s = lifecycle
    update = s.repo.update_by_owner
    s.repo.update_by_owner = Mock(side_effect=update)
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    receipt = Mock()
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=receipt):
        assert isinstance(s.handler.handle(task.payload), Reschedule)
    pending_writes = [c for c in s.repo.update_by_owner.call_args_list
                      if c.args[2].get("status") == "PENDING"]
    assert len(pending_writes) == 1
    assert receipt.call_count == 2
    s.platform.post_bots_api.assert_called_once()


@pytest.mark.asyncio
async def test_backup_success_then_preparation_failure_is_terminal(lifecycle):
    s = lifecycle
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    s.platform.list_bot_publishes.side_effect = RuntimeError("private provider output")
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=Mock()):
        assert isinstance(s.handler.handle(task.payload), Fail)
    assert s.repo.bot["status"] == "ACTIVE"
    assert journal(s.repo.bot)["phase"] == "FAILED"
    assert "提交前准备失败" in journal(s.repo.bot)["error_message"]
    assert "private provider output" not in journal(s.repo.bot)["error_message"]
    s.platform.post_bots_api.assert_not_called()
    assert isinstance(s.handler.handle(task.payload), Fail)
    s.platform.post_bots_api.assert_not_called()


@pytest.mark.asyncio
async def test_definitive_404_marks_failed_and_clears_poll_intent(lifecycle):
    import httpx

    s = lifecycle
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    request = httpx.Request("POST", "https://provider.invalid/update")
    response = httpx.Response(404, request=request)
    def reject(**kwargs):
        raise httpx.HTTPStatusError(
            "private upstream response", request=request, response=response,
        )

    s.platform.post_bots_api.side_effect = reject
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=Mock()):
        assert isinstance(s.handler.handle(task.payload), Fail)
    assert s.repo.bot["status"] == "FAILED"
    assert "HTTP 404" in s.repo.bot["ext"]["start_message"]
    assert "private upstream response" not in s.repo.bot["ext"]["start_message"]
    assert s.binding["device_props"].get("restart_request_id") is None
    assert s.binding["device_props"]["restart_workflow_baseline"] is None
    s.platform.post_bots_api.assert_called_once()
    assert isinstance(s.handler.handle(task.payload), Fail)
    s.platform.post_bots_api.assert_called_once()


@pytest.mark.asyncio
async def test_final_identity_change_clears_intent_without_remote_submit(lifecycle):
    s = lifecycle
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    receipt = Mock(side_effect=[None, RestartBackupError("instance_changed", "changed")])
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=receipt):
        assert isinstance(s.handler.handle(task.payload), Fail)
    assert s.repo.bot["status"] == "ACTIVE"
    assert s.binding["device_props"].get("restart_request_id") is None
    s.platform.post_bots_api.assert_not_called()


@pytest.mark.asyncio
async def test_persisting_provider_intent_failure_ends_without_waiting(lifecycle):
    s = lifecycle
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    update_props = s.service._device_binding_repo.update_device_props.side_effect
    calls = 0

    def fail_first(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("database temporarily unavailable")
        return update_props(**kwargs)

    s.service._device_binding_repo.update_device_props.side_effect = fail_first
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=Mock()):
        assert isinstance(s.handler.handle(task.payload), Fail)
    assert s.repo.bot["status"] == "ACTIVE"
    s.platform.post_bots_api.assert_not_called()


@pytest.mark.asyncio
async def test_request_body_build_failure_is_not_ambiguous_submission(lifecycle):
    s = lifecycle
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    s.platform._build_create_bot_payload.side_effect = ValueError("invalid request configuration")
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=Mock()):
        assert isinstance(s.handler.handle(task.payload), Fail)
    assert journal(s.repo.bot)["phase"] == "FAILED"
    assert s.binding["device_props"].get("restart_request_id") is None
    assert "提交前准备失败" in journal(s.repo.bot)["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["openclaw", "moltis", "hermes", "unknown"])
async def test_other_engines_keep_original_pending_write(lifecycle, engine):
    s = lifecycle
    s.repo.bot.update(active_engine=engine, status="PENDING")
    update = s.repo.update_by_owner
    s.repo.update_by_owner = Mock(side_effect=update)
    with patch.object(s.service, "_restart_bot_baas", wraps=s.service._restart_bot_baas) as provider:
        with patch.object(AicodingRestartBackupMixin, "_prepare_restart") as backup:
            await s.service.restart_bot_async(bot_id="b", user_id="o")
    assert not s.queue.tasks
    assert provider.call_count == 1
    assert "prepare_only" not in provider.call_args.kwargs
    backup.assert_not_called()
    pending_writes = [c for c in s.repo.update_by_owner.call_args_list
                      if c.args[2].get("status") == "PENDING"]
    assert len(pending_writes) == 1  # Old behavior, even when already PENDING.
    assert "before_submit" not in s.platform.upgrade_bot.call_args.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["openclaw", "moltis"])
async def test_other_engines_keep_original_preparation_rollback(lifecycle, engine):
    s = lifecycle
    s.repo.bot.update(active_engine=engine, status="PENDING")
    s.repo.update_by_owner = Mock(side_effect=[None, deepcopy(s.repo.bot)])
    with pytest.raises(Exception, match="Bot not found while preparing restart"):
        await s.service.restart_bot_async(bot_id="b", user_id="o")
    s.platform.upgrade_bot.assert_not_called()
    writes = [c.args[2] for c in s.repo.update_by_owner.call_args_list]
    assert writes == [{"status": "PENDING"}, {"status": "PENDING"}]
    assert not s.queue.tasks


@pytest.mark.parametrize("engine", ["aicoding", "claude_code"])
@pytest.mark.parametrize("name", ["平台助手", None])
def test_coding_restart_request_carries_platform_creator_name(lifecycle, engine, name):
    from agentclaw.community.core.bot_management.engines.aicoding.restart_request import AicodingBaasPreparation
    from agentclaw.community.core.bot_management.services.bot_service import BotService

    lifecycle.repo.bot.update(active_engine=engine, bot_name=name)
    lifecycle.service._build_engine_extra_envs = BotService._build_engine_extra_envs.__get__(lifecycle.service, BotService)
    AicodingBaasPreparation(lifecycle.service).prepare(
        bot_id="b", user_id="o", binding_id=7, bot=lifecycle.repo.bot,
    )
    envs = lifecycle.platform._build_create_bot_payload.call_args.kwargs["extra_envs"] or {}
    assert envs.get("TEAMCLAW_BOT_NAME") == name
    if name is None:
        assert "TEAMCLAW_BOT_NAME" not in envs


def test_coding_preflight_does_not_call_shared_restart_or_mutate_status(lifecycle):
    from agentclaw.community.core.bot_management.engines.aicoding.restart_baas import AicodingBaasRestart

    s = lifecycle
    update = s.repo.update_by_owner
    s.repo.update_by_owner = Mock(side_effect=update)
    with patch.object(s.service, "_restart_bot_baas", side_effect=AssertionError("shared restart called")):
        result = AicodingBaasRestart(s.service).preflight(s.service.get_bot("b", "o"), "o")
    assert result is None
    s.platform.list_bot_publishes.assert_called_once()
    s.platform.post_bots_api.assert_not_called()
    s.repo.update_by_owner.assert_not_called()
    s.service._device_binding_repo.update_status.assert_not_called()
    s.service._device_binding_repo.update_device_props.assert_not_called()
    assert not s.queue.provider_tasks


@pytest.mark.asyncio
async def test_coding_worker_never_calls_shared_restart_or_upgrade(lifecycle):
    s = lifecycle
    with patch.object(s.service, "restart_bot", side_effect=AssertionError("legacy restart")), \
         patch.object(s.service, "_restart_bot_baas", side_effect=AssertionError("legacy baas")), \
         patch.object(s.platform, "upgrade_bot", side_effect=AssertionError("legacy client")):
        await s.service.restart_bot_async(bot_id="b", user_id="o")
        task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
        with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=Mock()):
            assert isinstance(s.handler.handle(task.payload), Reschedule)
    s.platform.post_bots_api.assert_called_once()


@pytest.mark.asyncio
async def test_coding_policy_builds_request_then_verifies_then_posts(lifecycle):
    s = lifecycle
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    events = []
    s.platform._build_create_bot_payload.side_effect = lambda **_: events.append("build") or {"config": {}}

    def post(**kwargs):
        assert journal(s.repo.bot)["phase"] == "RESTARTING"
        assert kwargs["payload"] == {"config": {}}
        events.append("post")
        return {"publish_id": 12}

    s.platform.post_bots_api.side_effect = post
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart",
                      return_value=lambda: events.append("verify")):
        assert isinstance(s.handler.handle(task.payload), Reschedule)
    assert events == ["verify", "build", "verify", "post"]


@pytest.mark.asyncio
async def test_sync_payload_failure_never_enqueues_or_backs_up(lifecycle):
    s = lifecycle
    s.platform._build_create_bot_payload.side_effect = ValueError("invalid configuration")
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart") as backup:
        with pytest.raises(ValueError, match="invalid configuration"):
            await s.service.restart_bot_async(bot_id="b", user_id="o")
    backup.assert_not_called()
    s.platform.post_bots_api.assert_not_called()
    assert not s.queue.tasks
    assert s.repo.bot["status"] == "ACTIVE"


@pytest.mark.asyncio
async def test_binding_target_changed_during_request_build_never_posts(lifecycle):
    s = lifecycle
    await s.service.restart_bot_async(bot_id="b", user_id="o")

    def build(**kwargs):
        s.binding["device_id"] = "replacement"
        return {"config": {}}

    s.platform._build_create_bot_payload.side_effect = build
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o"))
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=Mock()):
        assert isinstance(s.handler.handle(task.payload), Fail)
    s.platform.post_bots_api.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["openclaw", "moltis", "hermes"])
async def test_other_engines_never_enter_coding_pipeline(lifecycle, engine):
    from agentclaw.community.core.bot_management.engines.aicoding.restart_baas import AicodingBaasRestart

    s = lifecycle
    s.repo.bot["active_engine"] = engine
    with patch.object(AicodingBaasRestart, "preflight", side_effect=AssertionError("coding preflight")), \
         patch.object(AicodingBaasRestart, "execute", side_effect=AssertionError("coding executor")):
        await s.service.restart_bot_async(bot_id="b", user_id="o")
    s.platform.upgrade_bot.assert_called_once()
    s.platform.post_bots_api.assert_not_called()
    assert not s.queue.tasks


@pytest.mark.asyncio
async def test_strategy_request_matches_existing_upgrade_payload_defaults(lifecycle):
    s = lifecycle
    await s.service.restart_bot_async(bot_id="b", user_id="o")
    kwargs = s.platform._build_create_bot_payload.call_args.kwargs
    assert kwargs["device_count"] == 1
    assert kwargs["migration_path"] == ""
    assert kwargs["version"] == "1"
    assert kwargs["auto_approve_publish"] is True
    assert kwargs["mount_home_dir_storage"] is True
    assert kwargs["in_place"] is False
    assert kwargs["ext_info"] is None
    assert kwargs["owner_id"] == "o"
    assert "bot_uuid" not in kwargs
    # Credentials/configurations are deliberately NOT serialized into queue data.
    payload = s.queue.find_by_idempotency_key(TASK_TYPE, task_key("b", "o")).payload
    assert "request_payload" not in payload and "template_config" not in payload


@pytest.mark.parametrize("bot_type", ["personal", "service"])
def test_engine_preparation_matches_legacy_payload_builder_arguments(lifecycle, bot_type):
    import inspect
    from agentclaw.community.core.bot_management.engines.aicoding.restart_baas import AicodingBaasRestart
    from agentclaw.community.core.service_bot.services.baas_service import BaasService

    s = lifecycle
    s.repo.bot["bot_type"] = bot_type
    bot = s.service.get_bot("b", "o")
    AicodingBaasRestart(s.service).preflight(deepcopy(bot), "o")
    coding_arguments = dict(s.platform._build_create_bot_payload.call_args.kwargs)
    s.platform._post_bots_api.return_value = {"publish_id": 12}
    s.platform.upgrade_bot.side_effect = lambda **kwargs: BaasService.upgrade_bot(s.platform, **kwargs)
    s.service._restart_bot_baas(bot_id="b", user_id="o", binding_id=7, bot=deepcopy(bot))
    legacy_arguments = dict(s.platform._build_create_bot_payload.call_args.kwargs)
    signature = inspect.signature(BaasService._build_create_bot_payload)

    def normalized(arguments):
        bound = signature.bind(None, **arguments)
        bound.apply_defaults()
        values = dict(bound.arguments)
        values.pop("request_id")  # Independent operations must not share an id.
        return values

    assert normalized(coding_arguments) == normalized(legacy_arguments)


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['prepare_failed', 'submitted', 'ambiguous'])
async def test_degraded_backup_real_worker_submission_boundary(lifecycle, outcome):
    s = lifecycle
    await s.service.restart_bot_async(bot_id='b', user_id='o')
    s.platform.list_devices_by_bot_uuid.return_value = [
        {'status': 'ACTIVE', 'provider_device_id': 'physical'}]
    mutations = []

    def post(**kwargs):
        if kwargs['action'] == 'aicoding_restart_backup':
            raise ConnectionError('private backup output')
        assert journal(s.repo.bot)['phase'] == 'RESTARTING'
        mutations.append(kwargs)
        if outcome == 'ambiguous':
            raise TimeoutError('private submission output')
        return {'publish_id': 12}

    s.platform.post_bots_api.side_effect = post
    if outcome == 'prepare_failed':
        s.platform._build_create_bot_payload.side_effect = ValueError('private config')
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key('b', 'o'))
    result = s.handler.handle(task.payload)
    if outcome == 'prepare_failed':
        assert isinstance(result, Fail)
        assert not mutations
        message = journal(s.repo.bot)['error_message']
        assert '提交前准备失败' in message
        assert '备份已完成' not in message and 'private' not in message
    else:
        assert isinstance(result, Reschedule)
        assert len(mutations) == 1
        assert s.repo.bot['status'] == 'PENDING'
        assert s.repo.bot['ext'].get('start_status') != 'FAILED'
    s.handler.handle(task.payload)
    assert len(mutations) == (0 if outcome == 'prepare_failed' else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', [False, True])
async def test_inventory_change_after_initial_failure_does_not_veto_submission(lifecycle, changed, caplog):
    s = lifecycle
    await s.service.restart_bot_async(bot_id='b', user_id='o')
    def inventory(target):
        return [{'status': 'ACTIVE', 'provider_device_id': target}]
    s.platform.list_devices_by_bot_uuid.side_effect = [
        ConnectionError('unavailable'), inventory('old'), inventory('new' if changed else 'old')]
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key('b', 'o'))
    result = s.handler.handle(task.payload)
    assert isinstance(result, Reschedule)
    s.platform.post_bots_api.assert_called_once()
    assert s.platform.post_bots_api.call_args.kwargs['action'] == 'coding_restart'
    if changed:
        assert 'reason=target_changed' in caplog.text
    assert s.repo.bot['ext'].get('start_status') != 'FAILED'
    assert isinstance(s.handler.handle(task.payload), Reschedule)
    s.platform.post_bots_api.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['prepare', 'verify'])
@pytest.mark.parametrize('changed', [False, True])
async def test_slow_backup_poll_degrades_but_completed_backup_is_not_rechecked(lifecycle, phase, changed, caplog):
    import json
    from tests.community.core.bot_management.aicoding.test_restart_fastdisk import detection, detection_command
    from agentclaw.community.core.bot_management.engines.aicoding import restart_backup as backup
    from agentclaw.community.core.bot_management.engines.aicoding.restart_state import current_restart

    s = lifecycle
    await s.service.restart_bot_async(bot_id='b', user_id='o')
    s.platform.list_devices_by_bot_uuid.return_value = [
        {'status': 'ACTIVE', 'provider_device_id': 'physical'}]
    now = [0]
    commands, mutations = [], []

    def post(**kwargs):
        if kwargs['action'] != 'aicoding_restart_backup':
            mutations.append(kwargs)
            return {'publish_id': 12}
        if kwargs['payload']['cmd'] == detection_command():
            return detection()
        commands.append(kwargs)
        late = len(commands) == 2
        if late:
            now[0] = 1501
        operation = current_restart.get().operation_id
        status = 'running' if phase == 'prepare' and not late else 'committed'
        return {'exit_code': 0, 'stdout': json.dumps({
            'version': 1, 'operation_id': operation, 'status': status,
            'boot_id': 'B' if late and changed else 'A',
            'backup': {'status': 'success', 'generation_id': 'g', 'operation_id': operation},
        })}

    s.platform.post_bots_api.side_effect = post
    task = s.queue.find_by_idempotency_key(TASK_TYPE, task_key('b', 'o'))
    with patch.object(backup.time, 'monotonic', side_effect=lambda: now[0]), \
         patch.object(backup.time, 'sleep'):
        result = s.handler.handle(task.payload)
    assert len(commands) == (2 if phase == 'prepare' else 1)
    assert isinstance(result, Reschedule)
    assert len(mutations) == 1
    if phase == 'prepare':
        assert 'reason=timeout' in caplog.text
        assert 'action=continue_restart' in caplog.text
    else:
        assert 'phase=verify status=' not in caplog.text
        assert 'reason=timeout' not in caplog.text
        assert 'action=continue_restart' not in caplog.text
    assert s.repo.bot['ext'].get('start_status') != 'FAILED'
    assert isinstance(s.handler.handle(task.payload), Reschedule)
    assert len(mutations) == 1  # Redelivery observes; it never repeats the mutation.


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["openclaw", "moltis", "hermes", "unknown"])
async def test_other_engines_arca_restart_never_resolves_backup_transport(lifecycle, engine):
    s = lifecycle
    s.repo.bot["active_engine"] = engine
    s.binding.update(device_provider="arca", device_props={"sandbox_id": "old-sandbox@8"})
    s.service._resolve_restart_target_provider = Mock(return_value="arca")
    transport = Mock(side_effect=AssertionError("non-coding must not resolve backup transport"))
    s.service._restart_backup_dependencies = RestartBackupDependencies(
        baas_runtime=transport, arca_transport=transport,
    )
    device = s.service._device_service_provider()
    events = []
    device.release_device.side_effect = lambda **_: events.append("release")

    def start(**kwargs):
        assert s.repo.bot["binding_id"] is None
        events.append("allocate")
        s.repo.bot.update(binding_id=8, status="PENDING")
        return deepcopy(s.repo.bot)

    s.service.start_bot = Mock(side_effect=start)
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart") as backup:
        result = await s.service.restart_bot_async(bot_id="b", user_id="o")
    assert result["status"] == "PENDING"
    assert events == ["release", "allocate"]
    assert not s.queue.tasks
    transport.assert_not_called()
    backup.assert_not_called()
    device.exec_shell_new.assert_not_called()
    device._exec_shell_new.assert_not_called()
    s.platform.post_bots_api.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("allow", [False, True])
async def test_guarded_coding_baas_restart_uses_real_backup_boundary(lifecycle, allow):
    from agentclaw.community.core.bot_management.engines.aicoding.restart_state import GUARDED_TASK_TYPE
    from agentclaw.community.core.bot_management.engines.aicoding.restart_task import GuardedAicodingRestartHandler
    from agentclaw.community.core.bot_management.passport_device_update import GuardedAicodingRecovery

    s = lifecycle
    s.repo.bot["ext"].update(start_status="SUCCEEDED", start_message="serving")
    recovery = GuardedAicodingRecovery("fault-1", "sandbox-7", "device-7")
    result = await s.service.restart_bot_async(bot_id="b", user_id="o", device_recovery=recovery)

    assert result["status"] == "ACTIVE"
    assert result["recovery_fault_id"] == "fault-1"
    task = s.queue.find_by_idempotency_key(GUARDED_TASK_TYPE, task_key("b", "o"))
    events = []

    def remember_verify(*args, **kwargs):
        events.append("prepare")
        return lambda: events.append("verify")

    def claim(target, *, bot, owner_id, provider, target_provider):
        assert target == recovery
        assert bot["status"] == "ACTIVE"
        assert s.binding["status"] == "ACTIVE"
        assert journal(bot)["phase"] == "BACKING_UP"
        assert owner_id == "o"
        assert provider == target_provider == "baas"
        assert not s.queue.provider_tasks
        assert events == ["prepare", "verify", "verify"]
        events.append("claim")
        return allow

    handler = GuardedAicodingRestartHandler(
        repository=s.repo, task_queue=s.queue, bot_service_provider=lambda: s.service,
        publish_progress=s.progress, recovery_port=lambda: SimpleNamespace(claim=claim),
    )
    def submit(**kwargs):
        assert s.repo.bot["status"] == s.binding["status"] == "ACTIVE"
        assert s.repo.bot["ext"]["start_status"] == "SUCCEEDED"
        assert s.repo.bot["ext"]["start_message"] == "serving"
        assert s.binding["device_props"]["restart_request_id"] == "fault-1"
        return {"publish_id": 12}

    s.platform.post_bots_api.side_effect = submit
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", side_effect=remember_verify):
        outcome = handler.handle(task.payload)

    assert events[-1] == "claim"
    if not allow:
        assert isinstance(outcome, Complete)
        assert s.repo.bot["status"] == s.binding["status"] == "ACTIVE"
        assert not s.binding["device_props"]
        assert not s.queue.provider_tasks
        s.platform.post_bots_api.assert_not_called()
        return

    assert isinstance(outcome, Reschedule)
    assert s.repo.bot["status"] == s.binding["status"] == "ACTIVE"
    assert s.repo.bot["ext"]["start_status"] == "SUCCEEDED"
    assert s.platform._build_create_bot_payload.call_args.kwargs["request_id"] == "fault-1"
    assert s.platform.post_bots_api.call_args.kwargs["path"].endswith("/update-exclusive-device")
    assert s.platform.post_bots_api.call_args.kwargs["payload"]["expected_recovery_target"] == {
        "sandbox_id": "sandbox-7", "device_uuid": "device-7",
    }
    _, observation = s.queue.provider_tasks[0]
    assert observation["require_request_match"] is True
    assert observation["request_id"] == "fault-1"
    assert journal(s.repo.bot)["handoff"]["restart_request_id"] == "fault-1"
    assert journal(s.repo.bot)["handoff"]["publish_id"] == "12"
    assert isinstance(handler.handle(task.payload), Reschedule)
    s.platform.post_bots_api.assert_called_once()


@pytest.mark.asyncio
async def test_passport_recovery_cannot_replace_live_manual_coding_restart(lifecycle):
    from agentclaw.community.core.bot_management.engines.aicoding.restart_state import GUARDED_TASK_TYPE
    from agentclaw.community.core.bot_management.passport_device_update import GuardedAicodingRecovery

    s = lifecycle
    manual = await s.service.restart_bot_async(bot_id="b", user_id="o")
    result = await s.service.restart_bot_async(
        bot_id="b", user_id="o", device_recovery=GuardedAicodingRecovery("fault-1", "sandbox-7", "device-7"),
    )
    assert "recovery_fault_id" not in result
    assert result["restart_operation_id"] == manual["restart_operation_id"]
    assert s.queue.find_by_idempotency_key(GUARDED_TASK_TYPE, task_key("b", "o")) is None


@pytest.mark.asyncio
async def test_guarded_coding_arca_observes_only_its_exact_replacement(lifecycle):
    from agentclaw.community.core.bot_management.engines.aicoding.restart_state import GUARDED_TASK_TYPE
    from agentclaw.community.core.bot_management.engines.aicoding.restart_task import GuardedAicodingRestartHandler
    from agentclaw.community.core.bot_management.passport_device_update import (
        GuardedAicodingRecovery,
        replacement_apply_reason,
    )

    s = lifecycle
    s.binding.update(device_provider="arca", device_props={"sandbox_id": "sandbox-old"})
    s.service._resolve_restart_target_provider = Mock(return_value="arca")
    s.service.stop_bot = Mock(return_value=True)
    s.service.start_bot = Mock(return_value={"status": "PENDING"})
    recovery = GuardedAicodingRecovery("fault-1", "sandbox-old")
    events = []

    def claim(target, *, bot, owner_id, provider, target_provider):
        assert target == recovery
        assert bot["status"] == "ACTIVE"
        assert journal(bot)["phase"] == "BACKING_UP"
        assert owner_id == "o"
        assert provider == target_provider == "arca"
        assert events == ["verified"]
        events.append("claim")
        return True

    handler = GuardedAicodingRestartHandler(
        repository=s.repo, task_queue=s.queue, bot_service_provider=lambda: s.service,
        publish_progress=s.progress, recovery_port=lambda: SimpleNamespace(claim=claim),
    )
    await s.service.restart_bot_async(bot_id="b", user_id="o", device_recovery=recovery)
    task = s.queue.find_by_idempotency_key(GUARDED_TASK_TYPE, task_key("b", "o"))
    with patch.object(
        AicodingRestartBackupMixin, "_prepare_restart", return_value=lambda: events.append("verified"),
    ):
        assert isinstance(handler.handle(task.payload), Reschedule)

    assert events == ["verified", "claim"]
    released = s.service.stop_bot.call_args.kwargs
    assert released["expected_binding_id"] == 7
    assert released["expected_arca_sandbox_id"] == "sandbox-old"
    assert "[recovery:fault-1]" in released["release_reason"]
    assert s.service.start_bot.call_args.kwargs["recovery_operation_id"] == "fault-1"

    s.repo.bot["status"] = "ACTIVE"
    s.binding["apply_reason"] = replacement_apply_reason("fault-1")
    assert isinstance(handler.handle(task.payload), Reschedule)
    # The actual allocation can reuse the source binding row.
    s.binding.update(device_props={"sandbox_id": "sandbox-new"})
    assert isinstance(handler.handle(task.payload), Complete)
    s.service.stop_bot.assert_called_once()
    s.service.start_bot.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("handoff", [False, True])
async def test_guarded_coding_timeout_cannot_mark_reused_binding_failed(lifecycle, handoff):
    from agentclaw.community.core.bot_management.engines.aicoding.restart_state import BUSINESS_TIMEOUT, GUARDED_TASK_TYPE
    from agentclaw.community.core.bot_management.engines.aicoding.restart_task import GuardedAicodingRestartHandler
    from agentclaw.community.core.bot_management.passport_device_update import (
        GuardedAicodingRecovery,
        replacement_apply_reason,
    )

    s = lifecycle
    s.binding.update(device_provider="arca", device_props={"sandbox_id": "sandbox-old"})
    s.service._resolve_restart_target_provider = Mock(return_value="arca")
    s.service.stop_bot = Mock(return_value=True)
    s.service.start_bot = Mock(return_value={"status": "PENDING"})
    await s.service.restart_bot_async(
        bot_id="b", user_id="o", device_recovery=GuardedAicodingRecovery("fault-1", "sandbox-old"),
    )
    task = s.queue.find_by_idempotency_key(GUARDED_TASK_TYPE, task_key("b", "o"))
    handler = GuardedAicodingRestartHandler(
        repository=s.repo, task_queue=s.queue, bot_service_provider=lambda: s.service,
        publish_progress=s.progress, recovery_port=lambda: SimpleNamespace(claim=lambda *a, **kw: True),
    )
    def start(**kwargs):
        s.binding.update(
            apply_reason=replacement_apply_reason(kwargs["recovery_operation_id"]),
            device_props={"sandbox_id": "recovery-replacement"},
        )
        return {"status": "PENDING"}

    if handoff:
        s.service.start_bot.side_effect = start
    else:
        s.service.stop_bot.side_effect = ConnectionError("release receipt lost")
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=lambda: None):
        assert isinstance(handler.handle(task.payload), Reschedule)
    assert journal(s.repo.bot)["phase"] == ("WAITING_READY" if handoff else "RESTARTING")
    # An unrelated manual allocation reuses the logical row meanwhile.
    s.binding.update(device_props={"sandbox_id": "manual-replacement"}, apply_reason="manual")
    s.repo.bot["status"] = "ACTIVE"
    s.repo.bot["ext"]["start_status"] = "SUCCEEDED"
    handler.clock = lambda: task.payload["started_at"] + BUSINESS_TIMEOUT
    assert isinstance(handler.handle(task.payload), Fail)
    assert journal(s.repo.bot)["phase"] == "FAILED"
    assert s.repo.bot["status"] == "ACTIVE"
    assert s.repo.bot["ext"]["start_status"] == "SUCCEEDED"
    s.service.stop_bot.assert_called_once()
    assert s.service.start_bot.call_count == int(handoff)


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_rejection", [False, True])
async def test_guarded_coding_baas_inexact_result_preserves_serving_state(lifecycle, explicit_rejection):
    import httpx
    from agentclaw.community.core.bot_management.engines.aicoding.restart_state import (
        BUSINESS_TIMEOUT,
        GUARDED_TASK_TYPE,
    )
    from agentclaw.community.core.bot_management.engines.aicoding.restart_task import GuardedAicodingRestartHandler
    from agentclaw.community.core.bot_management.passport_device_update import GuardedAicodingRecovery

    s = lifecycle
    s.repo.bot["ext"].update(start_status="SUCCEEDED", start_message="serving")
    request = httpx.Request("POST", "https://provider.invalid/update-exclusive-device")
    response = httpx.Response(
        409, request=request, json={"detail": {"error_code": "EXCLUSIVE_UPDATE_CONFLICT"}},
    )
    s.platform.post_bots_api.side_effect = (
        httpx.HTTPStatusError("scope changed", request=request, response=response)
        if explicit_rejection else httpx.ReadTimeout("receipt lost", request=request)
    )
    await s.service.restart_bot_async(
        bot_id="b", user_id="o", device_recovery=GuardedAicodingRecovery("fault-1", "sandbox-7", "device-7"),
    )
    task = s.queue.find_by_idempotency_key(GUARDED_TASK_TYPE, task_key("b", "o"))
    handler = GuardedAicodingRestartHandler(
        repository=s.repo, task_queue=s.queue, bot_service_provider=lambda: s.service,
        publish_progress=s.progress, recovery_port=lambda: SimpleNamespace(claim=lambda *a, **kw: True),
    )
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=lambda: None):
        outcome = handler.handle(task.payload)
    if explicit_rejection:
        assert isinstance(outcome, Fail)
        assert s.binding["device_props"].get("restart_request_id") is None
    else:
        assert isinstance(outcome, Reschedule)
        assert s.binding["device_props"]["restart_request_id"] == "fault-1"
        handler.clock = lambda: task.payload["started_at"] + BUSINESS_TIMEOUT
        assert isinstance(handler.handle(task.payload), Fail)
    assert s.repo.bot["status"] == s.binding["status"] == "ACTIVE"
    assert s.repo.bot["ext"]["start_status"] == "SUCCEEDED"
    assert s.repo.bot["ext"]["start_message"] == "serving"
    s.platform.post_bots_api.assert_called_once()


@pytest.mark.asyncio
async def test_guarded_coding_arca_deferring_exact_release_keeps_serving_state(lifecycle):
    from agentclaw.community.core.bot_management.engines.aicoding.restart_state import GUARDED_TASK_TYPE
    from agentclaw.community.core.bot_management.engines.aicoding.restart_task import GuardedAicodingRestartHandler
    from agentclaw.community.core.bot_management.errors import DeviceRestartDeferred
    from agentclaw.community.core.bot_management.passport_device_update import GuardedAicodingRecovery

    s = lifecycle
    s.repo.bot["ext"].update(start_status="SUCCEEDED", start_message="serving")
    s.binding.update(device_provider="arca", device_props={"sandbox_id": "sandbox-old"})
    s.service._resolve_restart_target_provider = Mock(return_value="arca")
    s.service.stop_bot = Mock(side_effect=DeviceRestartDeferred("target_changed"))
    s.service.start_bot = Mock()
    await s.service.restart_bot_async(
        bot_id="b", user_id="o", device_recovery=GuardedAicodingRecovery("fault-1", "sandbox-old"),
    )
    task = s.queue.find_by_idempotency_key(GUARDED_TASK_TYPE, task_key("b", "o"))
    handler = GuardedAicodingRestartHandler(
        repository=s.repo, task_queue=s.queue, bot_service_provider=lambda: s.service,
        publish_progress=s.progress, recovery_port=lambda: SimpleNamespace(claim=lambda *a, **kw: True),
    )
    with patch.object(AicodingRestartBackupMixin, "_prepare_restart", return_value=lambda: None):
        assert isinstance(handler.handle(task.payload), Reschedule)
    assert s.repo.bot["status"] == s.binding["status"] == "ACTIVE"
    assert s.repo.bot["ext"]["start_status"] == "SUCCEEDED"
    assert s.repo.bot["ext"]["start_message"] == "serving"
    s.service.start_bot.assert_not_called()
