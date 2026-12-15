"""Eval-environment publish/teardown + status query, mixed in."""
from __future__ import annotations

from typing import Any, Dict

from agentclaw.community.kernel.device_dto import ResourceSpecification

from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
    PublishOperationKind,
    PublishStatus,
)
from agentclaw.community.core.service_bot.services.bot_publish_service import (
    PublishNotFoundError,
)
from agentclaw.community.core.service_bot.baas_service_errors import BaasBotNotFoundError
from agentclaw.community.core.service_bot.services.deploy.engine_ext_stage import (
    DeliveryArtifact,
)
from agentclaw.community.core.service_bot.services.deploy.service_publish_env import (
    service_publish_extra_envs,
    service_publish_template_config,
)
from agentclaw.community.plugin_api.eval_env import DYNAMIC_ENV_TAG_KEY
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    PublishFlowServiceError,
)
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.log import get_logger

logger = get_logger()

DEVICE_COUNT_CONFIG_BUSINESS_CODE = "service_bot_device_count"
DEVICE_COUNT_DEFAULT_PARAM_CODE = "default"


class EvalPublishMixin:
    """Eval-environment publish/teardown + status query, mixed in."""

    async def eval_publish(
        self,
        publish_id: int,
        operator: str,
        biz_id: str = "",
        default_tag: str = "eval",
        template_uuid: str = "",
        ttl_seconds: int | None = None,
        migration_path: str | None = None,
        config_artifact: str | None = None,
        docker_image: str | None = None,
        resource_spec: ResourceSpecification | None = None,
        device_count: int = 1,
        *,
        artifact_ext: dict[str, Any] | None = None,
    ) -> dict:
        """Publish to the eval environment.

        The eval environment is a side branch outside the main publish flow:
        - it does not advance the main publish-record state machine
        - it does not write publish.ext / binding
        - it only reuses the publish record's build artifact + bot base info

        This path always targets the EVAL stage, so the stage is not a parameter.

        Args:
            publish_id: 发布记录 ID
            operator: 操作者
            biz_id: 业务标识
            default_tag: 评测标签
            template_uuid: 显式模板 UUID（可选）。非空时跳过
                _resolve_baas_template_uuid 路由，用于评测沙箱强制注入评测模板。
            ttl_seconds: Eval 区 TTL 安全网窗口（秒），从首次观测到容器就绪
                （BaaS 进度为 SUCCESS）时起算。未指定时使用默认值 86400（24h）。
                Default 区常驻续期仍按入队时间起算。
            migration_path: 外部传入的构建产物路径（可选）。优先级高于
                publish_record.ext 中的值，用于 Eval DRAFT 构建路径。
            config_artifact: 外部传入的 config_artifact（可选）。优先级高于
                publish_record.ext 中的值。
            resource_spec: 本次发布的资源覆盖；None 保持原配置，不修改源 Bot。
            device_count: 本次发布的 BaaS 设备/实例数量。小于 1 视为调用方错误发失败。
            docker_image: 外部传入的镜像 pin（可选）。非空时跳过
                resolve_publish_image_pin，用于 Eval DRAFT 构建路径。
            artifact_ext: 本次 Eval DRAFT build 的临时产物元数据，对应
                BuildArtifactOnlyResult.artifact_ext。仅用于本次 eval 发布，
                不写入 ac_bot_publish.ext；skills_manifest 以该参数为准，
                参数中缺少该键时表示本次构建没有 skills_manifest，不能回退
                ac_bot_publish.ext 中的旧值。
        """
        # This flow is EVAL-only; the stage is fixed here rather than taken as an arg.
        # `default_tag` is an orthogonal instance dimension, not a lifecycle stage.
        if not default_tag:
            raise PublishFlowServiceError(
                "eval_publish requires default_tag to distinguish default/eval environments"
            )

        publish_stage = PublishStage.EVAL
        logger.info(
            f"[PublishFlowService.eval_publish] Start release: "
            f"publish_id={publish_id}, operator={operator}"
        )

        publish_record = self._publish_service.get_publish_by_id(publish_id)
        if not publish_record:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")

        owner_id = self._get_owner_id(publish_record)

        base_ext = publish_record.ext or {}
        if artifact_ext is None:
            effective_ext = base_ext
        else:
            effective_ext = {**base_ext, **artifact_ext}
            # The current DRAFT build is authoritative for the Skills manifest.
            # A missing key must not fall back to a stale value in ac_bot_publish.ext.
            effective_ext["skills_manifest"] = artifact_ext.get("skills_manifest")

        mp = migration_path or effective_ext.get("migration_path", "")
        ca = config_artifact or effective_ext.get("config_artifact")
        if not mp and not ca:
            raise PublishFlowServiceError("Build artifact path not found; run the build first")

        bot = self._bot_service.get_bot_by_address(
            bot_id=publish_record.source_bot_id,
            user_id=owner_id,
            source_bot_pk=publish_record.source_bot_pk,
        )
        if not bot:
            raise PublishFlowServiceError(f"Bot not found: {publish_record.source_bot_id}")

        if device_count < 1:
            raise PublishFlowServiceError("device_count must be at least 1")

        # Resolve the provider once. It selects the TeClaw delivery-specific engine
        # stage inside the shared eval composer below, and is reused by image-pin
        # resolution so the two layers cannot disagree about the target runtime.
        provider = self.device_provider(bot)

        # Compose through the single delivery seam (LIVE overrides re-fetch). This is
        # the same seam used by eval refresh/update, ensuring every path receives
        # ``eval`` or ``eval-default`` rather than the raw production ``release``
        # artifact. The raw config_artifact read above is only the build-artifact
        # presence guard, and eval discards the live overlay snapshot.
        delivery = self.compose_eval_delivery(
            publish_record,
            default_tag=default_tag,
            device_provider=provider,
        )
        if docker_image:
            image_pin_docker_image = docker_image
        else:
            image_pin = self.resolve_publish_image_pin(
                publish_record, device_provider=provider
            )
            image_pin_docker_image = image_pin.docker_image

        ext_info = {}
        if biz_id:
            ext_info["biz_id"] = biz_id
        if default_tag:
            ext_info["default_tag"] = default_tag
        skills_manifest = effective_ext.get("skills_manifest")
        if skills_manifest is not None:
            ext_info["skills_manifest"] = skills_manifest

        # (#197) Crash-safe issuance via the operation runner. Eval is a CREATION
        # (no bot to adopt), so a crash after the BaaS create but before the id is
        # recorded re-creates a bounded orphan — the in-flight PENDING op makes that
        # orphan observable. The workflow id + bot_uuid land in the ledger.
        op = self._operation_runner.open_operation(
            publish_id=publish_id,
            kind=PublishOperationKind.EVAL_PUBLISH,
            stage=publish_stage,
            operator=operator,
            params={"biz_id": biz_id} if biz_id else None,
        )

        async def _issue():
            # 注入评测环境容器环境变量，使容器内进程可通过 os.environ 感知区标识
            eval_envs = dict(service_publish_extra_envs(effective_ext, bot))
            if default_tag:
                eval_envs[DYNAMIC_ENV_TAG_KEY] = default_tag

            template_config = service_publish_template_config(bot)
            if resource_spec is not None:
                template_config = {
                    **(template_config or {}),
                    "resource_spec": resource_spec.to_dict(),
                }

            release_kwargs: dict[str, Any] = dict(
                bot=bot,
                user_id=owner_id,
                migration_path=mp,
                device_count=device_count,
                publish_stage=publish_stage,
                version=str(publish_record.version or 1),
                delivery=delivery,
                runtime_kind=provider,
                ext_info=ext_info,
                extra_envs=eval_envs,
                docker_image=image_pin_docker_image,
                template_config=template_config,
            )
            if template_uuid:
                release_kwargs["template_uuid"] = template_uuid
            return await self._build_service.release_async(**release_kwargs)

        op = await self._operation_runner.acquire_workflow(op, _issue)
        bot_uuid = op.bot_uuid
        baas_publish_id = op.baas_publish_id
        if not bot_uuid:
            raise PublishFlowServiceError("Eval-environment release failed: BaaS returned no bot_uuid")
        if baas_publish_id is None:
            # Defensive: completing with None would hide an un-recorded workflow now
            # that complete() also accepts PENDING (#197).
            raise PublishFlowServiceError(
                f"Eval release did not record a BaaS publish_id: publish_id={publish_id}"
            )
        self._operation_runner.complete_operation(op)

        # Enqueue the TTL teardown safety net. Eval-zone timers start with a
        # deployment grace period and are re-armed to ttl_seconds when progress
        # first reports SUCCESS, so deployment time does not consume the TTL.
        # If readiness is never observed the deployment safety net still bounds
        # the orphan's lifetime. The explicit post-eval teardown (delay 0)
        # converges on the same runner op.
        from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
            enqueue_eval_teardown,
            _EVAL_TEARDOWN_TTL_SECONDS,
        )

        effective_ttl = ttl_seconds if ttl_seconds is not None else _EVAL_TEARDOWN_TTL_SECONDS
        enqueue_eval_teardown(
            self._task_queue_service,
            publish_id=publish_id,
            bot_uuid=bot_uuid,
            operator=operator,
            delay_seconds=effective_ttl,
            default_tag=default_tag,
            ttl_seconds=effective_ttl,
            baas_publish_id=baas_publish_id,
        )

        # All-auto approval (#197): the eval CREATE workflow is auto-approved
        # server-side — no client approve.
        result = {
            "success": True,
            "publish_id": publish_id,
            "stage": publish_stage.value,
            "bot_uuid": bot_uuid,
            "baas_publish_id": baas_publish_id,
            "baas_bot_status": None,
        }
        logger.info(
            f"[PublishFlowService.eval_publish] Release success: {result}"
        )
        return result

    def rearm_eval_teardown_ttl(self, *, baas_publish_id: int) -> bool:
        """Start the eval TTL window at the first observed readiness.

        Called by progress reads that observe ``SUCCESS``. Best-effort by
        design: a missing or already-claimed timer returns ``False`` and leaves
        the deployment safety net in place; a progress read must never fail
        because the timer could not be moved.
        """
        if not baas_publish_id:
            return False
        try:
            workflow_id = int(baas_publish_id)
        except (TypeError, ValueError):
            return False
        from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
            rearm_eval_teardown_after_ready,
        )

        try:
            return rearm_eval_teardown_after_ready(
                self._task_queue_service,
                baas_publish_id=workflow_id,
            )
        except Exception as e:
            logger.warning(
                "[PublishFlowService.rearm_eval_teardown_ttl] failed: "
                "baas_publish_id=%s, error=%s",
                baas_publish_id,
                e,
            )
            return False

    def compose_eval_delivery(
        self,
        publish_record: BotPublishRecord,
        *,
        default_tag: str,
        device_provider: str,
    ) -> DeliveryArtifact:
        """Compose the final EVAL delivery artifact for one evaluation instance."""
        return self._ext_state.compose_eval_delivery(
            publish_record,
            default_tag=default_tag,
            device_provider=device_provider,
        )

    def eval_teardown(
        self,
        bot_uuid: str,
        *,
        operator: str = "system",
        publish_id: int = 0,
        default_tag: str = "",
    ) -> dict:
        """Tear down the eval environment (#197: enqueue the durable teardown).

        Depends only on the eval environment's own bot_uuid; a caller may pass the
        originating ``publish_id`` so this early teardown and the TTL safety net
        (enqueued at ``eval_publish``) converge on the SAME runner op — otherwise it
        defaults to 0. Enqueuing (rather than destroying inline) makes the teardown
        crash-safe and idempotent via the ``eval_teardown`` op; the sync caller does
        not block on the BaaS destroy. Does not touch the main publish record.
        """
        if not bot_uuid:
            raise PublishFlowServiceError("bot_uuid must not be empty")

        from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
            enqueue_eval_teardown,
        )

        enqueue_eval_teardown(
            self._task_queue_service,
            publish_id=publish_id,
            bot_uuid=bot_uuid,
            operator=operator,
        )
        result = {
            "success": True,
            "bot_uuid": bot_uuid,
            "default_tag": default_tag,
            "message": "Eval environment teardown enqueued",
        }
        logger.info(
            f"[PublishFlowService.eval_teardown] Teardown enqueued: default_tag={default_tag}, {result}"
        )
        return result

    async def execute_eval_teardown(
        self,
        *,
        publish_id: int,
        bot_uuid: str,
        operator: str = "system",
    ) -> dict:
        """Durable eval teardown work (#197): destroy the eval bot through the
        operation runner so a crash-resume adopts the in-doubt DESTROY workflow
        (existing bot) instead of issuing a second destroy.

        Keyed on ``(publish_id, eval_teardown)`` with ``bot_uuid``, so the TTL and
        the explicit teardown that share a publish_id resume the same op. Returns
        ``{success, bot_uuid, baas_publish_id}``."""
        if not bot_uuid:
            raise PublishFlowServiceError("bot_uuid must not be empty")

        op = self._operation_runner.open_operation(
            publish_id=publish_id,
            kind=PublishOperationKind.EVAL_TEARDOWN,
            stage=PublishStage.EVAL,
            bot_uuid=bot_uuid,
            operator=operator,
        )

        async def _issue():
            return self._baas_service.destroy_bot(
                bot_uuid=bot_uuid,
                operator=operator,
                request_id=op.request_id,
            )

        # acquire_workflow exceptions propagate (durable retry resumes the same
        # non-terminal op → adopt-by-query), mirroring execute_restart.
        try:
            op = await self._operation_runner.acquire_workflow(op, _issue)
        except BaasBotNotFoundError:
            # Teardown's postcondition already holds. Complete the same ledger
            # operation so the durable task does not retry an absent target.
            logger.info(
                "[PublishFlowService.execute_eval_teardown] Target already absent: bot_uuid=%s",
                bot_uuid,
            )
            self._operation_runner.complete_without_workflow(op)
        else:
            self._operation_runner.complete_operation(op)
        destroy_publish_id = op.baas_publish_id

        result = {
            "success": True,
            "bot_uuid": bot_uuid,
            "baas_publish_id": destroy_publish_id,
            "message": "Eval environment teardown submitted",
        }
        logger.info(
            f"[PublishFlowService.execute_eval_teardown] Destroy success: {result}"
        )
        return result

    def get_publish_bot_status(
        self,
        publish_id: int,
        stage: PublishStage,
    ) -> Dict[str, Any]:
        """Query the BaaS bot status / detail for the given publish-record stage."""
        logger.info(
            f"[PublishFlowService.get_publish_bot_status] Start query: publish_id={publish_id}, stage={stage.value}"
        )

        publish_record = self._publish_service.get_publish_by_id(publish_id)
        if not publish_record:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")

        ext = publish_record.ext or {}
        binding_info = ext.get("binding", {})
        binding_id = binding_info.get(stage.value)
        if not binding_id:
            raise PublishFlowServiceError(f"No binding found for the {stage.value} stage")

        binding = self._publish_service.get_device_binding_by_id(binding_id)
        if not binding:
            raise PublishFlowServiceError(f"Binding record not found: binding_id={binding_id}")

        bot_uuid = getattr(binding, "device_id", "")
        if not bot_uuid:
            raise PublishFlowServiceError(f"Binding record missing bot_uuid: binding_id={binding_id}")

        baas_bot = self._baas_service.get_bot(bot_uuid=bot_uuid)
        result = {
            "publish_id": publish_id,
            "stage": stage.value,
            "binding_id": binding_id,
            "bot_uuid": bot_uuid,
            "baas_bot_status": baas_bot.get("status"),
        }
        logger.info(
            f"[PublishFlowService.get_publish_bot_status] Query success: {result}"
        )
        return result

    def destroy_publish_history(
        self,
        publish_id: int,
        stage: PublishStage,
    ) -> dict:
        """Destroy publish history.

        Note: before calling this, advance the bot to the appropriate status:
        - verify stage (VERIFY): first roll back to draft (DRAFT)
        - online stage (ONLINE): first advance to offline (RELEASED)

        Destroy flow:
        1. Look up the BotPublishRecord by publish_id
        2. Call _destroy_bot_by_stage to destroy the BaaS-layer bot for the stage

        Args:
            publish_id: AgentClaw-layer publish record id
            stage: Publish stage (VERIFY/ONLINE)

        Returns:
            dict: Destroy result, containing:
                - success: whether it succeeded
                - bot_destroyed: whether a bot was destroyed
                - message: result message

        Raises:
            PublishNotFoundError: publish record not found
            PublishFlowServiceError: destroy failed
        """
        logger.info(f"[PublishFlowService.destroy_publish_history] Starting destroy: publish_id={publish_id}, stage={stage.value}")

        # Step 1: look up the publish record
        publish_record = self._publish_service.get_publish_by_id(publish_id)
        if not publish_record:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")

        current_status = PublishStatus(publish_record.status)

        # Check status: only DRAFT and RELEASED can be destroyed.
        allowed_statuses = [PublishStatus.DRAFT, PublishStatus.RELEASED]
        if current_status not in allowed_statuses:
            raise PublishFlowServiceError(
                f"Publish record status does not allow destroy: current status={current_status}, "
                f"allowed statuses: {[s.value for s in allowed_statuses]}"
            )

        result = {
            "success": True,
            "bot_destroyed": False,
            "message": "",
        }

        # Step 2: destroy the BaaS-layer bot
        try:
            self._destroy_bot_by_stage(publish_record, stage)
            result["bot_destroyed"] = True
            logger.info(
                f"[PublishFlowService.destroy_publish_history] "
                f"Bot destroyed: publish_id={publish_id}, stage={stage.value}"
            )

        except Exception as e:
            logger.warning(
                f"[PublishFlowService.destroy_publish_history]"
                f"Failed to destroy BaaS bots: publish_id={publish_id}, stage={stage.value}, error={e}"
            )
            # A failed bot destroy does not block the overall flow.

        result["message"] = f"Publish history destroy completed: publish_id={publish_id}, stage={stage.value}"

        logger.info(f"[PublishFlowService.destroy_publish_history] Destroy completed: {result}")

        return result
