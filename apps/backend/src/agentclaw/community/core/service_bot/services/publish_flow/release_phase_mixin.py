"""Online release admission and provider-aware deployment orchestration."""
from __future__ import annotations

import copy
from agentclaw.community.core.service_bot.services.publish_flow.publish_failure import from_exception
from agentclaw.community.core.service_bot.repository.models import BotPublishRecord, PublishStatus
from agentclaw.community.core.service_bot.schemas.publish_schemas import PublishFlowResult
from agentclaw.community.core.service_bot.services.publish_flow.errors import PublishFlowServiceError
from agentclaw.community.core.service_bot.types import OnlineDeployDecision
from agentclaw.community.log import get_logger

logger = get_logger()


class ReleasePhaseMixin:
    def require_employee_approval(self, publish_id: int) -> None:
        """Admit an already-built version before any online state mutation."""
        if self._employee_publication_provider is not None:
            self._employee_publication_provider().require_approved(publish_id)

    async def execute_release_phase(
        self,
        publish_record: BotPublishRecord,
        operator: str,
    ) -> PublishFlowResult:
        """Run the publish stage.

        Determines first release vs. upgrade release based on last_pub_id:
        - First release: call BotBuildService.release_async() to create a new Bot
        - Upgrade release: call BotBuildService.upgrade_async() to update the existing Bot

        Args:
            publish_record: Publish record
            operator: Operator

        Returns:
            PublishFlowResult: Publish result
        """
        publish_id = publish_record.id
        bot_id = publish_record.source_bot_id
        owner_id = self._get_owner_id(publish_record)
        if self._employee_publication_provider is not None:
            self._employee_publication_provider().require_approved(publish_id)

        # Fetch the build artifact from the ext field. ARCA = migration_path (mounted); teclaw = frozen
        # config_artifact (non-mounted delivery). Neither present → not yet built.
        migration_path = None
        config_artifact = None
        if publish_record.ext:
            migration_path = publish_record.ext.get("migration_path")
            config_artifact = publish_record.ext.get("config_artifact")

        if not migration_path and not config_artifact:
            error_msg = "Build artifact path does not exist, please run the build first"
            logger.error(f"[PublishFlowService]{publish_id}, publish_record={publish_record},  {error_msg}")
            ext = self._get_latest_ext(publish_id)
            expected_ext = copy.deepcopy(ext)
            self._clear_retry_flag(ext)
            failure = from_exception(RuntimeError(error_msg), PublishStatus.ONLINE_PUB.value, ext)
            ext["failure"] = failure.model_dump(mode="json")
            logger.info("publish.failure.captured publication_id=%s code=%s stage=%s", publish_id, failure.code, failure.stage)
            ext["error_message"] = error_msg
            # The online release runs within ONLINE_PUB (process owns the
            # VALIDATING -> ONLINE_PUB advance), so failures roll back to ONLINE_PUB.
            ext["source_status"] = PublishStatus.ONLINE_PUB.value
            self._update_publish_status(
                publish_id=publish_id,
                target_status=PublishStatus.FAILED,
                source_status=PublishStatus.ONLINE_PUB,
                ext=ext,
                expected_ext=expected_ext,
            )
            return PublishFlowResult(
                publish_id=publish_id,
                status=PublishStatus.FAILED,
                message=failure.message,
                failure=failure,
            )

        try:
            logger.info(
                f"[PublishFlowService] Starting release phase for: "
                f"publish_id={publish_id}, bot_id={bot_id}, operator={operator}, owner_id={owner_id}"
            )

            # Fetch Bot info
            bot = self._bot_service.get_bot_by_address(bot_id=bot_id, user_id=owner_id, source_bot_pk=publish_record.source_bot_pk)
            if not bot:
                raise PublishFlowServiceError(f"Bot does not exist: {bot_id}")

            # ===== Core logic: provider-aware reuse-vs-recreate decision =====
            # A lossless release is an explicit opt-in on the upgrade draft: the
            # new version is created as a *new* bot while the previous bot keeps
            # serving, and traffic is shifted by the canary control API.  It must
            # never fall through to the in-place upgrade decision below.
            if self._should_use_lossless_release(publish_record):
                # Resolve the *previous live* version, never this record's own
                # online binding: a retry after a failed online deploy leaves that
                # binding pointing at the failed new bot, which must not be treated
                # as the version traffic can shift back to.
                old_bot_uuid, old_binding_id = self._resolve_lossless_old_target(
                    publish_record
                )
                if not old_bot_uuid or not old_binding_id:
                    # Never silently degrade to an in-place upgrade/first release:
                    # that would repurpose the failed attempt's binding and lose
                    # the co-existing old version the operator asked to keep.
                    raise PublishFlowServiceError(
                        "lossless release requires a resolvable previous live "
                        f"version to shift traffic from: publish_id={publish_id}"
                    )
                return await self._execute_lossless_release(
                    publish_record=publish_record,
                    operator=operator,
                    migration_path=migration_path,
                    bot=bot,
                    old_bot_uuid=old_bot_uuid,
                    old_binding_id=old_binding_id,
                )

            # One shared decision (see UpgradeResolutionMixin._decide_online_deploy):
            # reuse the existing bot in place when it is live/rebuildable, else
            # create a fresh one — retiring the superseded bot first when it would
            # otherwise be orphaned (e.g. a teclaw container an UPDATE can't rebuild).
            decision = self._decide_online_deploy(publish_record, bot)
            if decision == OnlineDeployDecision.UPGRADE:
                return await self._execute_upgrade_release(
                    publish_record=publish_record,
                    operator=operator,
                    migration_path=migration_path,
                    bot=bot,
                )
            if decision == OnlineDeployDecision.RETIRE_THEN_FIRST_RELEASE:
                # Retire the superseded bot first (else the fresh create orphans
                # it), then release its now-stale binding so it does not linger
                # ACTIVE pointing at a destroyed bot, then fall into first-release.
                candidate_bot_uuid, candidate_binding_id = (
                    self._resolve_online_reuse_target(publish_record)
                )
                if candidate_bot_uuid:
                    destroy_publish_id = self._build_service.retire_superseded_bot(
                        candidate_bot_uuid, operator=operator
                    )
                    if candidate_binding_id:
                        self._release_binding(
                            candidate_binding_id,
                            destroy_publish_id=destroy_publish_id,
                        )
                return await self._execute_first_release(
                    publish_record=publish_record,
                    operator=operator,
                    migration_path=migration_path,
                    bot=bot,
                )
            if decision == OnlineDeployDecision.FIRST_RELEASE:
                return await self._execute_first_release(
                    publish_record=publish_record,
                    operator=operator,
                    migration_path=migration_path,
                    bot=bot,
                )
            # Exhaustive: every decision is handled explicitly above. A new enum
            # value must fail loudly here rather than silently first-release.
            raise PublishFlowServiceError(
                f"Unhandled online deploy decision: {decision}"
            )

        except Exception as e:
            logger.error(f"[PublishFlowService] Release failed: {e}")

            # Publish failed; update the status and error info
            ext = self._get_latest_ext(publish_id)
            expected_ext = copy.deepcopy(ext)
            self._clear_retry_flag(ext)
            failure = from_exception(e, PublishStatus.ONLINE_PUB.value, ext)
            ext["failure"] = failure.model_dump(mode="json")
            logger.info("publish.failure.captured publication_id=%s code=%s stage=%s", publish_id, failure.code, failure.stage)
            ext["error_message"] = str(e)
            # Roll back to ONLINE_PUB (the state the release runs within).
            ext["source_status"] = PublishStatus.ONLINE_PUB.value
            self._update_publish_status(
                publish_id=publish_id,
                target_status=PublishStatus.FAILED,
                source_status=PublishStatus.ONLINE_PUB,
                ext=ext,
                expected_ext=expected_ext,
            )

            return PublishFlowResult(
                publish_id=publish_id,
                status=PublishStatus.FAILED,
                message=failure.message,
                failure=failure,
                action="process",
            )
