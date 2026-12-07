"""Rollback deploy + BaaS bot teardown, mixed into PublishFlowService."""
from __future__ import annotations

import copy

from agentclaw.community.core.devices.models import DeviceBindingStatus
from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
    PublishOperationKind,
    PublishStatus,
)
from agentclaw.community.core.service_bot.schemas.publish_schemas import PublishFlowResult
from agentclaw.community.core.service_bot.services.bot_publish_service import (
    PublishNotFoundError,
)
from agentclaw.community.core.service_bot.services.deploy.service_publish_env import (
    service_publish_extra_envs,
    service_publish_template_config,
)
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    PublishFlowServiceError,
)
from agentclaw.community.core.service_bot.services.publish_flow.operation_runner import (
    to_baas_request_id,
)
from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
    enqueue_progress_poll,
)
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.log import get_logger

logger = get_logger()

DEVICE_COUNT_CONFIG_BUSINESS_CODE = "service_bot_device_count"
DEVICE_COUNT_DEFAULT_PARAM_CODE = "default"


class RollbackOpsMixin:
    """Rollback deploy + BaaS bot teardown, mixed into PublishFlowService."""

    async def execute_rollback(
        self,
        current_publish_id: int,
        target_publish_id: int,
        operator: str,
    ) -> "PublishFlowResult":
        """Execute the rollback deployment.

        Re-deploys to online using the target version's configuration
        (migration_path/config_artifact/binding). The rollback deployment is performed
        on the target version; the frontend should track the deployment progress of target_publish_id.

        Args:
            current_publish_id: Current version ID (already changed to DRAFT, used only to obtain owner_id and bot_id)
            target_publish_id: Target version ID (rollback target, already changed to SUCCESS, deployed on this version)
            operator: Operator

        Returns:
            PublishFlowResult: Deployment result, with publish_id being target_publish_id
        """
        from agentclaw.community.core.service_bot.schemas.publish_schemas import PublishFlowResult

        logger.info(
            f"[PublishFlowService.execute_rollback] called: "
            f"current_publish_id={current_publish_id}, target_publish_id={target_publish_id}, "
            f"operator={operator}"
        )

        # 1. Get the target version record
        target_record = self._publish_service.get_publish_by_id(target_publish_id)
        if not target_record:
            raise PublishNotFoundError(f"Target publish record not found: {target_publish_id}")

        current_record = self._publish_service.get_publish_by_id(current_publish_id)
        if not current_record:
            raise PublishNotFoundError(f"Current publish record not found: {current_publish_id}")

        self.require_employee_approval(target_publish_id)

        # 2. Get the target version's build artifact
        target_ext = self._get_latest_ext(target_publish_id)
        expected_target_ext = copy.deepcopy(target_ext)
        migration_path = target_ext.get("migration_path")
        config_artifact = target_ext.get("config_artifact")

        if not migration_path and not config_artifact:
            raise PublishFlowServiceError(
                f"Target version is missing build artifact: target_publish_id={target_publish_id}"
            )

        # 3. Get the online binding from the target version
        online_binding_id = target_ext.get("binding", {}).get(PublishStage.ONLINE.value)
        if not online_binding_id:
            raise PublishFlowServiceError(
                f"Target version is missing online binding: target_publish_id={target_publish_id}"
            )

        binding = self._publish_service.get_device_binding_by_id(online_binding_id)
        if not binding or not binding.device_id:
            raise PublishFlowServiceError(
                f"Device binding record not found or missing device_id: binding_id={online_binding_id}"
            )

        bot_uuid = binding.device_id

        # 4. Get Bot info (obtained from current_record, since it is the original publish record)
        owner_id = current_record.owner_id
        bot = self._bot_service.get_bot_by_address(bot_id=current_record.source_bot_id, user_id=owner_id, source_bot_pk=current_record.source_bot_pk)
        if not bot:
            raise PublishFlowServiceError(f"Bot not found: {current_record.source_bot_id}")

        # 5. Call the BaaS upgrade interface to re-deploy. Compose the delivery
        # artifact for the online stage through the single seam (STORED overrides
        # slot: reproduce the target version's promoted online channels + release
        # stamp). The raw config_artifact read above is only the build-artifact
        # presence guard — what BaaS receives is composed here, so a rollback can no
        # longer silently ship the raw artifact (the single-config-slot hazard).
        version = f"{target_record.version}"
        delivery = self._ext_state.compose_stored(target_ext, PublishStage.ONLINE)
        skills_env = service_publish_extra_envs(target_ext, bot, publish_id=target_publish_id, stage=PublishStage.ONLINE)
        image_pin = self.resolve_publish_image_pin(
            target_record, device_provider=self.device_provider(bot)
        )

        # (#197) Crash-safe issuance via the operation runner (existing bot →
        # adopt-by-query on resume, never a second rollback deploy).
        op = self._operation_runner.open_operation(
            publish_id=target_publish_id,
            kind=PublishOperationKind.ROLLBACK_DEPLOY,
            stage=PublishStage.ONLINE,
            bot_uuid=bot_uuid,
            operator=operator,
        )

        async def _issue():
            return await self._build_service.upgrade_async(
                bot_uuid=bot_uuid,
                bot=bot,
                user_id=owner_id,
                device_count=1,
                migration_path=migration_path,
                publish_stage=PublishStage.ONLINE,
                version=version,
                delivery=delivery,
                ext_info={
                    "skills_manifest": target_ext["skills_manifest"]
                } if target_ext.get("skills_manifest") is not None else None,
                extra_envs=skills_env,
                docker_image=image_pin.docker_image,
                template_config=service_publish_template_config(bot),
            )

        op = await self._operation_runner.acquire_workflow(op, _issue)
        baas_publish_id = op.baas_publish_id
        if not baas_publish_id:
            raise PublishFlowServiceError("BaaS-layer upgrade did not return publish_id")

        # 6. Update the target version record with the new BaaS publish record ID (rollback deployment is performed on the target version)
        if "publish" not in target_ext:
            target_ext["publish"] = {}
        target_ext["publish"][PublishStage.ONLINE.value] = baas_publish_id

        self._update_publish_status(
            publish_id=target_publish_id,
            target_status=PublishStatus.ONLINE_PUB,
            source_status=PublishStatus.SUCCESS,
            ext=target_ext,
            expected_ext=expected_target_ext,
        )
        self._operation_runner.complete_operation(op)

        # 7. All-auto approval (#197): the rollback deploy workflow is
        # auto-approved server-side (upgrade payload sets auto_approve_publish) —
        # no client approve.

        # 8. Enqueue the durable progress poll on the TARGET record (#162). Rollback
        # parks the target at ONLINE_PUB with ext.publish.online set but never passes
        # through verify_flow/online_release, so pre-#105 only user /sync polling
        # ever finished it. The poll's advance_publish_progress reads
        # ext.publish.online and drives ONLINE_PUB → SUCCESS (binding activation +
        # supersede via _handle_sync_success), so the rollback self-completes with
        # no user polling — and becomes crash-safe.
        enqueue_progress_poll(self._task_queue_service, publish_id=target_publish_id)
        logger.info(
            f"[PublishFlowService.execute_rollback] Rollback deployment initiated: "
            f"current_publish_id={current_publish_id}, target_publish_id={target_publish_id}, "
            f"bot_uuid={bot_uuid}, baas_publish_id={baas_publish_id}"
        )

        return PublishFlowResult(
            publish_id=target_publish_id,
            status=PublishStatus.ONLINE_PUB,
            message="Rollback publish submitted",
            action="rollback",
            target_publish_id=target_publish_id,
            bot_uuid=bot_uuid,
            baas_publish_id=str(baas_publish_id),
            device_binding_id=online_binding_id,
        )

    async def execute_offline_destroy(
        self,
        publish_id: int,
        stage: str,
        operator: str = "system",
    ) -> dict:
        """Durable offline destroy (#197): tear down the stage's bot idempotently.

        NOT routed through the operation runner: BaaS ``/stop`` may not return a
        trackable ``publish_id``, so adopt-by-query cannot fence it. Idempotency is
        instead binding-status + stop-based:

        * a binding already ``RELEASED`` means the destroy already ran → no-op (so a
          re-enqueue, including ``offline_publish``'s crash-resume re-enqueue on a
          RELEASED record, is a true no-op);
        * ``stop_bot`` is idempotent server-side, so a duplicate delivery in the
          narrow pre-release window is harmless.

        Crucially this does NOT swallow BaaS failures — a ``stop_bot`` exception
        propagates so the durable task retries (the earlier best-effort path masked
        failures as done, stranding the online bot). Returns ``{success, ...}``."""
        stage_enum = PublishStage(stage)
        publish_record = self._publish_service.get_publish_by_id(publish_id)
        if not publish_record:
            return {"success": False, "message": f"Publish record not found: {publish_id}"}

        ext = publish_record.ext or {}
        binding_id = (ext.get("binding") or {}).get(stage_enum.value)
        if not binding_id:
            # Nothing bound for this stage → nothing to destroy (idempotent no-op).
            return {"success": True, "message": f"No binding for stage {stage_enum.value}"}

        binding = self._publish_service.get_device_binding_by_id(binding_id)
        if not binding or not binding.device_id:
            return {"success": True, "message": f"Binding missing device_id: {binding_id}"}

        # Idempotent short-circuit: a RELEASED binding means the destroy already ran.
        if binding.status == DeviceBindingStatus.RELEASED.value:
            return {"success": True, "message": f"Already released: binding_id={binding_id}"}

        bot_uuid = binding.device_id
        # Deterministic, correlation-only request id (stable across retries),
        # folded into BaaS's request_id contract (^[A-Za-z0-9_-]{32,64}$).
        request_id = to_baas_request_id(
            f"offline_destroy_pub_{publish_id}_{stage_enum.value}"
        )

        # stop_bot raises BaasServiceError on a real failure → propagates out of the
        # handler's asyncio.run → the queue retries (no longer masked as done).
        destroy_result = self._baas_service.stop_bot(
            bot_uuid=bot_uuid,
            operator=operator,
            request_id=request_id,
        )
        destroy_publish_id = destroy_result.get("publish_id")

        # DeviceBindingMixin owns the binding write; the RELEASED status is what the
        # next run's short-circuit reads.
        self._release_binding(binding_id, destroy_publish_id=destroy_publish_id)

        logger.info(
            "[PublishFlowService.execute_offline_destroy] destroy submitted: "
            "publish_id=%s stage=%s bot_uuid=%s destroy_publish_id=%s",
            publish_id, stage_enum.value, bot_uuid, destroy_publish_id,
        )
        return {
            "success": True,
            "message": f"Destroy submitted, stage={stage_enum.value}",
            "bot_uuid": bot_uuid,
            "baas_publish_id": destroy_publish_id,
        }

    def _destroy_bot_by_stage(
        self,
        publish_record: BotPublishRecord,
        stage: PublishStage,
    ) -> None:
        """Destroy the bot instance for the specified stage.

        Args:
            publish_record: Publish record
            stage: Publish stage (VERIFY/ONLINE)
        """
        ext = publish_record.ext or {}
        binding_info = ext.get("binding", {})
        binding_id = binding_info.get(stage.value)

        if not binding_id:
            logger.warning(
                f"[PublishFlowService._destroy_bot_by_stage] "
                f"No binding_id found for stage={stage.value}, skipping destroy"
            )
            return

        try:
            # Query device_binding to obtain bot_uuid
            binding = self._publish_service.get_device_binding_by_id(binding_id)
            if not binding:
                logger.warning(
                    f"[PublishFlowService._destroy_bot_by_stage] "
                    f"Device binding not found: binding_id={binding_id}"
                )
                return

            bot_uuid = binding.device_id
            if not bot_uuid:
                logger.warning(
                    f"[PublishFlowService._destroy_bot_by_stage] "
                    f"No device_id in binding: binding_id={binding_id}"
                )
                return

            logger.info(
                f"[PublishFlowService._destroy_bot_by_stage] "
                f"Destroying bot: bot_uuid={bot_uuid}, stage={stage.value}"
            )

            # Generate request_id (uses a special marker for the destroy scenario)
            request_id = self._build_service.generate_request_id(
                bot={"entity_id": binding.entity_id, "entity_type": binding.entity_type, "bot_id": publish_record.source_bot_id},
                publish_stage=f"destroy_{stage.value}",
            )

            # Call BaaS to destroy the bot
            destroy_result = self._baas_service.stop_bot(
                bot_uuid=bot_uuid,
                operator="system",
                request_id=request_id,
            )

            destroy_publish_id = destroy_result.get("publish_id")
            logger.info(
                f"[PublishFlowService._destroy_bot_by_stage] "
                f"Bot destroy initiated: bot_uuid={bot_uuid}, stage={stage.value}, destroy_publish_id={destroy_publish_id}"
            )

            # All-auto approval (#197): stop_bot's payload auto-approves the
            # DESTROY workflow server-side (auto_approve_publish default True) —
            # no client approve.

            # Update device_binding status to RELEASED (DeviceBindingMixin owns
            # the binding write).
            self._release_binding(binding_id, destroy_publish_id=destroy_publish_id)

        except Exception as e:
            logger.warning(
                f"[PublishFlowService._destroy_bot_by_stage] "
                f"Failed to destroy bot: binding_id={binding_id}, stage={stage.value}, error={e}"
            )
