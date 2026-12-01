"""Durable ordinary-Bot restart policy for aicoding/claude_code only.

Published restart and Caller recovery continue to use prepare_restart_async;
this module is entered only through the ordinary HTTP execute_restart hook.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import asdict
from typing import Callable

from agentclaw.community.core.bot_management.bot_service_protocol import (
    BotServiceProtocol,
)
from agentclaw.community.core.bot_management.errors import DeviceRestartDeferred
from agentclaw.community.core.bot_management.passport_device_update import (
    GuardedAicodingRecovery,
    GuardedAicodingRestartPort,
    replacement_apply_reason,
)
from agentclaw.community.core.bot_management.readiness import is_bot_ready
from agentclaw.community.core.task_queue.types import (
    Complete,
    Fail,
    Reschedule,
    TERMINAL_STATUSES,
)
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import (
    avernet_tenant_scope,
    get_current_avernet_tenant,
)

from .restart_state import (
    BUSINESS_TIMEOUT,
    ENGINES,
    GUARDED_TASK_TYPE,
    GuardedAicodingAdmissionDenied,
    IN_PROGRESS,
    TASK_DEADLINE,
    TASK_TYPE,
    TERMINAL,
    RestartExecution,
    RestartState,
    RestartSuperseded,
    current_restart,
    journal,
    supports,
    task_key,
)

from .restart_backup import RestartBackupBlocked, log_restart_failure
from .restart_baas import find_rejection

logger = get_logger()
POLL_SECONDS = 3


def _state(repository, payload) -> RestartState:
    return RestartState(
        repository, payload["bot_id"], payload["owner_id"], payload["operation_id"]
    )


def _failure_message(error: Exception, *, fenced: bool) -> str:
    # Platform exceptions can contain commands/credentials. Only stable,
    # engine-owned messages cross the persisted/public boundary.
    if fenced:
        return "重启提交结果待确认，请查询实例状态；不会自动重复销毁或创建容器"
    if isinstance(error, RestartBackupBlocked):
        return str(error)
    reason = getattr(error, "reason", "")
    if isinstance(error, TimeoutError) or reason == "timeout":
        return "重启备份超时，本次重启已终止，旧容器未销毁"
    if reason in {
        "instance_changed",
        "binding_changed",
        "target_changed",
        "receipt_stale",
    }:
        return "重启目标或备份凭据已变化，本次重启已终止，旧容器未销毁"
    detail = {
        "backup_failed": "容器最终备份失败",
        "exec_failed": "执行容器备份命令失败",
        "invalid_response": "容器备份返回格式无效",
        "operation_mismatch": "容器备份操作标识不匹配",
        "unknown_status": "容器备份返回未知状态",
        "invalid_receipt": "缺少有效备份凭据",
        "generation_changed": "最终备份版本已变化",
        "helper_disappeared": "备份期间容器备份能力消失",
        "mount_changed": "备份期间挂载状态已变化",
        "missing_device": "无法定位旧容器",
    }.get(reason, "重启备份或前置检查失败")
    return f"{detail}，本次重启已终止，旧容器未销毁"


class AicodingDurableRestartMixin:
    # Its worker owns a separate operation journal and mutation fence.
    supports_guarded_device_restart = False

    async def execute_restart(self, ctx, restart, *, services=None, **kwargs):
        if str(ctx.active_engine or "").strip().lower() not in ENGINES:
            return restart(**kwargs)
        if services is None or services.task_queue is None:
            raise RuntimeError("重启任务队列不可用，未执行重启")
        # Only admission and persistence run here, never the backup or mutation.
        return await asyncio.to_thread(self._submit_restart, ctx, services, kwargs, restart)

    def _submit_restart(self, ctx, services, kwargs, restart=None):
        # Local import avoids a strategy <-> lifecycle implementation cycle and
        # preserves the existing domain error mapping at the HTTP boundary.
        from agentclaw.community.core.bot_management.services.bot_service import (
            BotInvalidLifecycleStateError,
            BotServiceError,
        )

        bot_id, owner_id = kwargs["bot_id"], kwargs["user_id"]
        bot = services.get_bot(bot_id, owner_id)
        from agentclaw.community.core.bot_management.engines.restart_contract import assert_not_recycling
        assert_not_recycling(bot)
        if not supports(bot) or bot.get("active_engine") != ctx.active_engine:
            raise BotServiceError("Bot 引擎已变化，请重新提交重启")
        if bot.get("bot_type") == "desktop":
            raise BotServiceError("Desktop Bot must use DesktopBotService")
        if not bot.get("entity_id"):
            raise BotServiceError("Bot has no entity_id; cannot restart")
        if bot.get("status") not in {"ACTIVE", "FAILED", "PENDING"}:
            raise BotInvalidLifecycleStateError(
                bot_id=bot_id, current_status=bot.get("status") or "UNKNOWN"
            )

        binding = bot.get("device_binding") or {}
        if bot.get("binding_id") is not None and not binding.get("device_id"):
            raise BotServiceError("无法确认当前设备绑定，未提交重启")
        recovery = kwargs.get("device_recovery")
        task_type = GUARDED_TASK_TYPE if recovery is not None else TASK_TYPE
        key = task_key(bot_id, owner_id)
        for kind in (TASK_TYPE, GUARDED_TASK_TYPE):
            existing = services.task_queue.find_by_idempotency_key(kind, key)
            if existing is not None and existing.status not in TERMINAL_STATUSES:
                return self._accept_task(services.repository, existing, recovery)
        if recovery is not None:
            self._validate_recovery_target(bot, binding, recovery)

        # No old binding means no backup to wait for. Keep historical unbound
        # provider recovery intact instead of changing its FAILED input to
        # PENDING. Likewise retain the existing activation-in-progress guard.
        if bot.get("binding_id") is None or (
            binding.get("status") == "PENDING" and bot.get("status") != "PENDING"
        ):
            if restart is None:
                raise BotServiceError("Original restart callback is required")
            return restart(**kwargs)

        # Save template snapshots using their existing encryption/authorization
        # contract, not as plaintext credentials in a task-queue payload.
        self.apply_restart_extra_configs(
            ctx, kwargs.get("extra_configs"), template_service=services.template_service,
        )
        # Run the existing provider preparation BEFORE accepting the task or
        # stopping business processes. Do not persist credential-bearing requests.
        if recovery is None and binding.get("device_provider") == "baas":
            from .restart_baas import AicodingBaasRestart

            in_progress = AicodingBaasRestart(services.lifecycle).preflight(bot, owner_id)
            if in_progress is not None:
                return in_progress
        payload = {
            "bot_id": bot_id,
            "owner_id": owner_id,
            "tenant": get_current_avernet_tenant(),
            "operation_id": uuid.uuid4().hex,
            "engine": bot["active_engine"],
            "binding_id": bot.get("binding_id"),
            "previous_status": bot["status"],
            "device_id": binding.get("device_id"),
            "provider": binding.get("device_provider"),
            "nick_name": kwargs.get("nick_name"),
            "started_at": time.time(),
        }
        if binding.get("device_provider") == "arca":
            # Physical identity is already on the binding, exactly as release
            # resolves it. No BaaS inventory or sandbox-list request is needed.
            payload["sandbox_id"] = (binding.get("device_props") or {}).get("sandbox_id")
        if recovery is not None:
            payload["device_recovery"] = asdict(recovery)
        task, _created = services.task_queue.enqueue(
            task_type,
            payload,
            deadline_seconds=TASK_DEADLINE,
            idempotency_key=key,
        )
        return self._accept_task(services.repository, task, recovery)

    @staticmethod
    def _validate_recovery_target(bot, binding, recovery):
        if (
            not isinstance(recovery, GuardedAicodingRecovery)
            or bot.get("bot_type") not in {"personal", "service"}
            or bot.get("binding_id") is None
            or bot.get("status") != "ACTIVE"
            or binding.get("status") != "ACTIVE"
        ):
            raise DeviceRestartDeferred("target_changed")
        provider = binding.get("device_provider")
        if provider == "baas" and recovery.baas_device_uuid is not None:
            return
        if (
            provider == "arca" and recovery.baas_device_uuid is None
            and (binding.get("device_props") or {}).get("sandbox_id") == recovery.sandbox_id
        ):
            return
        raise DeviceRestartDeferred("physical_target_required")

    def _accept_task(self, repository, task, recovery):
        # The task returned by enqueue owns its payload. The shared journal
        # additionally arbitrates manual and automatic tasks that race enqueue.
        state = _state(repository, task.payload)
        try:
            bot = state.ensure(task.payload, task.id)
        except RestartSuperseded:
            bot = state.read()
        result = self._accepted(bot)
        if recovery is not None and journal(bot).get("recovery_fault_id") == recovery.fault_id:
            if journal(bot).get("phase") in IN_PROGRESS:
                result["recovery_fault_id"] = recovery.fault_id
        return result

    def _accepted(self, bot):
        result = dict(bot)
        result["restart_in_progress"] = journal(bot).get("phase") in IN_PROGRESS
        result["restart_operation_id"] = journal(bot).get("operation_id")
        result["ext"] = self.project_status_ext(
            ext=bot.get("ext") or {}, response_ext=bot.get("ext") or {},
        )
        return result


class AicodingRestartHandler:
    task_type = TASK_TYPE

    def __init__(
        self,
        *,
        repository,
        task_queue,
        bot_service_provider: Callable[[], BotServiceProtocol],
        publish_progress: Callable[[int], dict],
        clock=time.time,
        recovery_port: Callable[[], GuardedAicodingRestartPort] | None = None,
        publish_request_id: Callable[[int], str | None] | None = None,
    ):
        self.repository = repository
        self.task_queue = task_queue
        self.bot_service_provider = bot_service_provider
        self.publish_progress = publish_progress
        self.clock = clock
        self.recovery_port = recovery_port
        self.publish_request_id = publish_request_id

    def handle(self, payload):
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("tenant"), str)
            or not payload["tenant"]
        ):
            return Fail("missing restart tenant")
        with avernet_tenant_scope(payload["tenant"]):
            return self._handle(payload)

    def _handle(self, payload):
        if not isinstance(payload, dict) or not all(
            payload.get(k) for k in ("bot_id", "owner_id", "operation_id", "engine")
        ):
            return Fail("invalid coding restart payload")
        if str(payload["engine"]).strip().lower() not in ENGINES:
            return Fail("not a coding restart")
        recovery = None
        if self.task_type == GUARDED_TASK_TYPE:
            try:
                recovery = GuardedAicodingRecovery(**(payload.get("device_recovery") or {}))
            except (TypeError, ValueError):
                return Fail("invalid guarded coding restart payload")
        elif "device_recovery" in payload:
            return Fail("guarded coding restart requires its own task type")
        state = _state(self.repository, payload)
        try:
            task = self.task_queue.find_by_idempotency_key(
                self.task_type, task_key(state.bot_id, state.owner_id)
            )
            if task is None or task.payload.get("operation_id") != state.operation_id:
                return Complete()
            bot = state.ensure(payload, task.id)
            record = journal(bot)
            if record.get("phase") in TERMINAL:
                return (
                    Complete()
                    if record["phase"] == "SUCCEEDED"
                    else Fail(record.get("error_message") or "重启失败")
                )
            if not supports(bot) or bot.get("active_engine") != payload["engine"]:
                state.fail("Bot 引擎已变化，本次重启已终止")
                return Fail("engine changed")
            if self.clock() - payload["started_at"] >= BUSINESS_TIMEOUT:
                state.fail("重启等待超时，请检查实例状态；不会自动重复执行重启")
                return Fail("restart deadline exceeded")
            if record["phase"] == "WAITING_READY":
                return self._observe(state, record)
            if record["phase"] == "RESTARTING":
                # Recover a persisted provider handoff without issuing mutation.
                self._capture_completion(state, payload)
                record = journal(state.read())
                if record.get("phase") == "WAITING_READY":
                    return self._observe(state, record)
                # A lease-lost worker may still be inside the mutation. Keep
                # dedup ownership until its handoff appears or our deadline;
                # never release the key merely because a delivery saw the fence.
                return Reschedule(POLL_SECONDS)
            state.update({"QUEUED", "BACKING_UP"}, phase="BACKING_UP")
            return self._execute(state, payload, recovery)
        except RestartSuperseded:
            return self._superseded(state)

    def _execute(self, state, payload, recovery=None):
        execution = RestartExecution(
            state, payload, recovery=recovery,
            recovery_port=self.recovery_port() if recovery is not None and self.recovery_port else None,
        )
        context_reset_handle = current_restart.set(execution)
        try:
            service = self.bot_service_provider()
            # Reload actual binding before any backup. The precondition and its
            # under-lock verifier fence a second time immediately before mutation.
            bot = service.get_bot(state.bot_id, state.owner_id)
            binding = bot.get("device_binding") or {}
            if (
                bot.get("binding_id") != payload["binding_id"]
                or bot.get("active_engine") != payload["engine"]
                or binding.get("device_id") != payload["device_id"]
                or binding.get("device_provider") != payload["provider"]
                or (
                    payload["provider"] == "arca" and "sandbox_id" in payload
                    and (binding.get("device_props") or {}).get("sandbox_id") != payload["sandbox_id"]
                )
            ):
                state.fail("重启目标已变化，本次重启已终止，旧容器未销毁")
                return Fail("target changed")
            props = binding.get("device_props") or {}
            state.update(
                {"BACKING_UP"},
                source_request_id=props.get("restart_request_id"),
                source_publish_id=props.get("restart_publish_id"),
            )
            if payload["provider"] == "baas":
                from .restart_baas import AicodingBaasRestart

                result = AicodingBaasRestart(service).execute(bot, execution)
            elif payload["provider"] == "arca":
                from .restart_arca_lifecycle import AicodingArcaRestart

                result = AicodingArcaRestart(service).execute(bot, execution)
            else:
                result = service.restart_bot(
                    bot_id=state.bot_id,
                    user_id=state.owner_id,
                    nick_name=payload.get("nick_name"),
                )
            if not execution.fenced:
                # Existing lock/activation guards may return without handing off.
                # They are not proof that this operation restarted a container.
                return Reschedule(POLL_SECONDS)
            self._capture_completion(state, payload, result=result)
            return Reschedule(POLL_SECONDS)
        except RestartSuperseded:
            return self._superseded(state)
        except GuardedAicodingAdmissionDenied:
            try:
                state.update(
                    {"BACKING_UP"},
                    phase="FAILED",
                    error_message="已跳过本次自动恢复，旧容器未执行替换",
                )
            except RestartSuperseded:
                return self._superseded(state)
            return Complete()
        except Exception as error:
            rejection = find_rejection(error)
            if rejection is not None:
                state.fail(str(rejection))
                return Fail(str(rejection))
            if execution.fenced:
                # Only observe durable provider intent; never reissue mutation
                # after an ambiguous response.
                self._capture_completion(state, payload)
                return Reschedule(POLL_SECONDS)
            if (
                not execution.fenced
                and journal(state.read()).get("phase") == "RESTARTING"
            ):
                return Reschedule(POLL_SECONDS)
            message = (
                "重启提交前准备失败；本次重启已终止，旧容器未执行替换"
                if execution.verify_backup is not None and not isinstance(error, RestartBackupBlocked)
                else _failure_message(error, fenced=execution.fenced)
            )
            log_restart_failure(
                error, bot_id=state.bot_id, operation_id=state.operation_id, owner_id=state.owner_id,
                target_id=payload.get("device_id"), sandbox_id=payload.get("sandbox_id"),
                binding_id=payload.get("binding_id"), phase="task_failed",
            )
            state.fail(message)
            return Fail(message)
        finally:
            current_restart.reset(context_reset_handle)

    def _capture_completion(self, state, payload, *, result=None):
        """Read existing provider records after the unmodified restart call.

        If the process dies before this observation is persisted, reclaimed
        RESTARTING deliveries wait for timeout rather than replaying mutation.
        """
        record = journal(state.read())
        if record.get("phase") != "RESTARTING":
            return
        bot = self.bot_service_provider().get_bot(state.bot_id, state.owner_id)
        binding = bot.get("device_binding") or {}
        props = binding.get("device_props") or {}
        recovery = payload.get("device_recovery")
        if payload["provider"] == "baas":
            if bot.get("binding_id") != payload["binding_id"]:
                return
            request_id = props.get("restart_request_id")
            publish_id = props.get("restart_publish_id")
            new_request = request_id and request_id != record.get("source_request_id")
            new_publish = (
                publish_id is not None
                and str(publish_id) != str(record.get("source_publish_id"))
            )
            if recovery is not None:
                if request_id != recovery["fault_id"]:
                    if request_id is not None or not self._publish_has_recovery_id(publish_id, recovery["fault_id"]):
                        return
                    request_id = recovery["fault_id"]
            elif not new_request and not (result is not None and new_publish):
                return
            handoff = {
                "provider": "baas", "binding_id": payload["binding_id"],
                "source_binding_id": payload["binding_id"],
                "restart_request_id": request_id, "publish_id": publish_id,
                "workflow_baseline": props.get("restart_workflow_baseline"),
            }
        else:
            target = bot.get("binding_id")
            if recovery is not None:
                # ARCA can reuse the binding row. The replacement apply marker,
                # not a logical binding-ID change, identifies this allocation.
                if (
                    binding.get("apply_reason") != replacement_apply_reason(recovery["fault_id"])
                    or not props.get("sandbox_id")
                    or props["sandbox_id"] == recovery["sandbox_id"]
                ):
                    if result is None:
                        return
                    target = None
            else:
                if result is None:
                    return
                if target == payload["binding_id"]:
                    target = None
            handoff = {
                "provider": "allocation",
                "source_binding_id": payload["binding_id"],
                "binding_id": target,
            }
            if recovery is not None:
                handoff["source_sandbox_id"] = recovery["sandbox_id"]
        state.update({"RESTARTING"}, phase="WAITING_READY", handoff=handoff)

    def _publish_has_recovery_id(self, publish_id, fault_id):
        if self.publish_request_id is None or not str(publish_id or "").isdigit():
            return False
        try:
            return self.publish_request_id(int(publish_id)) == fault_id
        except Exception:
            logger.warning("Could not verify BaaS coding restart operation")
            return False

    @staticmethod
    def _superseded(state):
        try:
            record = journal(state.read())
        except RestartSuperseded:
            return Complete()
        if (
            record.get("operation_id") == state.operation_id
            and record.get("phase") in IN_PROGRESS
        ):
            return Reschedule(POLL_SECONDS)
        return Complete()

    def _observe(self, state, record):
        bot = self.bot_service_provider().get_bot(state.bot_id, state.owner_id)
        handoff = record["handoff"]
        binding = bot.get("device_binding") or {}
        props = binding.get("device_props") or {}
        if handoff["provider"] == "baas":
            if bot.get("binding_id") != handoff["binding_id"]:
                state.fail("重启期间绑定已变化，请检查实例状态")
                return Fail("binding changed")
            publish_id = handoff.get("publish_id")
            if not publish_id:
                # Existing BaaS durable poller can adopt a publish after a lost
                # response. Adopt only the intent captured by this invocation.
                if (
                    handoff.get("restart_request_id")
                    and props.get("restart_request_id") == handoff["restart_request_id"]
                    and props.get("restart_publish_id")
                ):
                    handoff = {**handoff, "publish_id": props["restart_publish_id"]}
                    state.update({"WAITING_READY"}, handoff=handoff)
                    publish_id = handoff["publish_id"]
                else:
                    adopted = props.get("restart_publish_id")
                    baseline = handoff.get("workflow_baseline")
                    if (
                        props.get("restart_request_id") is None
                        and str(adopted or "").isdigit()
                        and isinstance(baseline, int)
                        and int(adopted) > baseline
                        and (
                            not record.get("recovery_fault_id")
                            or self._publish_has_recovery_id(adopted, record["recovery_fault_id"])
                        )
                    ):
                        # The existing provider poller may finish and clear its
                        # intent before this observer sees it. The captured
                        # pre-submit baseline excludes the old publish.
                        state.update(
                            {"WAITING_READY"},
                            handoff={**handoff, "publish_id": adopted},
                        )
                        return Reschedule(POLL_SECONDS)
                    if props.get("restart_request_id") not in (
                        None,
                        handoff.get("restart_request_id"),
                    ):
                        state.fail("重启请求已被其他操作替换，请检查实例状态")
                        return Fail("restart intent changed")
                    if (
                        bot.get("status") == "FAILED"
                        and binding.get("status") == "FAILED"
                    ):
                        state.fail("本次重启部署失败，请检查部署日志")
                        return Fail("restart deployment failed")
                    return Reschedule(POLL_SECONDS)
            if not props.get("restart_publish_id"):
                return Reschedule(POLL_SECONDS)
            if str(props.get("restart_publish_id") or "") != str(publish_id):
                state.fail("重启部署记录已变化，请检查实例状态")
                return Fail("publish changed")
            progress = self.publish_progress(int(publish_id))
            status = str((progress or {}).get("status") or "").upper()
            if status in {"FAILED", "REJECTED", "REVOKED"}:
                state.fail("本次容器重启失败，请检查部署日志")
                return Fail("publish failed")
            if status != "SUCCESS":
                return Reschedule(POLL_SECONDS)
            # The workflow can succeed before the existing provider handler
            # finishes token refresh and persists the corresponding Bot result.
            # Require its exact completion marker, not an old runtime ACTIVE.
            if (
                str((bot.get("ext") or {}).get("restart_publish_id") or "")
                != str(publish_id)
                or props.get("restart_request_id") is not None
            ):
                return Reschedule(POLL_SECONDS)
        else:
            expected = handoff.get("binding_id")
            fault_id = record.get("recovery_fault_id")
            if fault_id and bot.get("binding_id") is not None:
                if (
                    binding.get("apply_reason") != replacement_apply_reason(fault_id)
                    or not props.get("sandbox_id")
                    or props["sandbox_id"] == handoff.get("source_sandbox_id")
                ):
                    return Reschedule(POLL_SECONDS)
            if expected is None and bot.get("binding_id") is not None:
                # Allocation persists its new binding asynchronously.
                if not fault_id and bot["binding_id"] == handoff["source_binding_id"]:
                    return Reschedule(POLL_SECONDS)
                handoff = {**handoff, "binding_id": bot["binding_id"]}
                state.update({"WAITING_READY"}, handoff=handoff)
                expected = bot["binding_id"]
            if expected is None:
                if bot.get("status") == "FAILED":
                    state.fail("本次容器分配失败，请检查启动日志")
                    return Fail("allocation failed")
                return Reschedule(POLL_SECONDS)
            if bot.get("binding_id") != expected:
                state.fail("重启期间绑定已变化，请检查实例状态")
                return Fail("binding changed")
        if bot.get("status") == "FAILED":
            state.fail("本次容器启动失败，请检查启动日志")
            return Fail("startup failed")
        if bot.get("binding_id") is not None and is_bot_ready(bot):
            state.update({"WAITING_READY"}, phase="SUCCEEDED", error_message=None)
            return Complete()
        return Reschedule(POLL_SECONDS)


class GuardedAicodingRestartHandler(AicodingRestartHandler):
    task_type = GUARDED_TASK_TYPE


class AicodingRestartLifecycle(LifecycleBase):
    def __init__(self, registry, handler, guarded_handler=None):
        self.registry, self.handler = registry, handler
        self.guarded_handler = guarded_handler

    async def bootstrap(self):
        self.registry.register(self.handler, wake_on_enqueue=True)
        if self.guarded_handler is not None:
            self.registry.register(self.guarded_handler, wake_on_enqueue=True)
