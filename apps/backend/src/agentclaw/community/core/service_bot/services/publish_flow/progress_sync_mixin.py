"""Progress-sync mixin for the publish flow.

The BaaS-publish progress polling and status advancement — the durable poll
task's engine (``advance_publish_progress``), the ``/scale/status`` and
``/restart_status`` entry points, and their SUCCESS/FAILURE handlers — split out
of ``PublishFlowService`` as a mixin. The user-facing ``/sync`` endpoint is a
read-only status report on the facade; only the poll task drives advancement
through this mixin. It shares ``self`` with the facade (same instance, same
collaborators), so the bodies stay interceptable by tests.
"""
from __future__ import annotations

import copy
from agentclaw.community.core.service_bot.services.publish_flow.publish_failure import from_progress, project_failure
from typing import Dict, Literal

from agentclaw.community.core.bot_management.engines.registry import (
    resolve_published_status_ext, resolve_published_restart_result, observe_published_restart_status,
)
from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
    PublishOperationKind,
    PublishStatus,
)
from agentclaw.community.core.service_bot.schemas.publish_schemas import PublishFlowResult
from agentclaw.community.core.service_bot.services.bot_publish_service import (
    PublishNotFoundError,
)
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    PublishFlowServiceError,
)
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.log import get_logger

logger = get_logger()

# The sync-success handler only ever runs for the two backend-driven publish
# stages, and the source/target publish status are 1:1 with the stage (both
# ``_determine_sync_stage`` and ``_determine_restart_stage`` only yield these two,
# and the restart path filters out VALIDATING/SUCCESS before the success handler).
# So they are derived from the stage rather than passed in.
_SyncStage = Literal[PublishStage.VERIFY, PublishStage.ONLINE]
_SUCCESS_SOURCE_STATUS: Dict[PublishStage, PublishStatus] = {
    PublishStage.VERIFY: PublishStatus.VALIDATE_PUB,
    PublishStage.ONLINE: PublishStatus.ONLINE_PUB,
}
_SUCCESS_TARGET_STATUS: Dict[PublishStage, PublishStatus] = {
    PublishStage.VERIFY: PublishStatus.VALIDATING,
    PublishStage.ONLINE: PublishStatus.SUCCESS,
}

# The failure handler marks the record FAILED from whatever non-terminal status it
# was in; unlike the success path this is genuinely variable (the restart path can
# fail from VALIDATING/SUCCESS too), so it stays an explicit parameter.
_FailureSourceStatus = Literal[
    PublishStatus.VALIDATE_PUB,
    PublishStatus.ONLINE_PUB,
    PublishStatus.VALIDATING,
    PublishStatus.SUCCESS,
]


class ProgressSyncMixin:
    """BaaS progress sync + status advancement (mixed into PublishFlowService).

    Persistence goes through the shared seams: publish-record status/ext writes
    via ``_update_publish_status`` (the ``PublishExtState`` plumbing),
    device-binding writes via ``DeviceBindingMixin``
    (``_activate_binding``), and the BaaS progress query via
    ``BaasPublishOpsMixin`` (``get_baas_publish_progress``).
    """

    def _handle_sync_success(
        self,
        publish_id: int,
        publish_record: BotPublishRecord,
        stage: _SyncStage,
        ext: dict,
        baas_publish_id: int,
        progress: dict,
    ) -> PublishFlowResult:
        """Handle a successful BaaS publish.

        Runs only for the two backend-driven stages (VERIFY/ONLINE). The source and
        target publish status are derived from ``stage`` (they are 1:1 with it), so
        the caller does not pass ``current_status``.

        Args:
            publish_id: Publish record ID
            publish_record: Publish record
            stage: Publish stage (VERIFY/ONLINE)
            ext: Extension fields
            baas_publish_id: BaaS publish record ID
            progress: BaaS publish progress information

        Returns:
            PublishFlowResult: Sync result
        """
        baas_status = progress.get("status", "")
        source_status = _SUCCESS_SOURCE_STATUS[stage]
        target_status = _SUCCESS_TARGET_STATUS[stage]
        expected_ext = copy.deepcopy(ext)
        if stage == PublishStage.ONLINE:
            employee_provider = getattr(self, "_employee_publication_provider", None)
            if employee_provider is not None:
                employee_provider().finalize_scope(publish_id)

        # Clear the transient retry marker, then atomically advance the status
        # together with ext under the optimistic lock (a separate status-then-ext
        # write would be a TOCTOU race against a concurrent transition).
        ext.pop("retry", None)
        ext.pop("device_retry", None)
        ext.pop("failure", None)
        # Clear restart in-progress marker
        restart_ext = ext.get("restart")
        if isinstance(restart_ext, dict):
            restart_ext.pop("restarting", None)
        # Lossless releases record the new version's binding and flip the canary
        # to ``ready`` with 0% traffic here, before the optimistic status/ext CAS,
        # so the connection resolver can see both bindings atomically once the
        # new version is deployed.
        if stage == PublishStage.ONLINE:
            self.mark_lossless_ready(ext, publish_id)
        try:
            self._update_publish_status(
                publish_id=publish_id,
                target_status=target_status,
                source_status=source_status,
                ext=ext,
                expected_ext=expected_ext,
            )
        except PublishNotFoundError:
            # The durable poll task and a client-driven /restart_status (or /sync)
            # poll can observe the same terminal BaaS workflow concurrently and
            # both run this handler. The loser's conditional update hits zero rows
            # and used to surface as an ERROR "Order not found" (a 404 for the
            # caller). Re-read and decide by the record's current status; only a
            # genuinely missing record still raises.
            reconciled = self.get_publish_record(publish_id)
            if reconciled is None:
                raise
            current_status = PublishStatus(reconciled.status)
            if current_status == source_status:
                # An ext-only concurrent writer fenced the whole-ext snapshot
                # without advancing the status, so the transition this handler
                # owes is still pending. Do not report the terminal progress
                # payload — pollers key on it and would complete without
                # reconciling; report a retryable conflict instead so they
                # reschedule against a fresh snapshot.
                logger.warning(
                    f"[PublishFlowService._handle_sync_success] CAS conflict "
                    f"with an ext-only write, transition still pending: "
                    f"publish_id={publish_id}, status={current_status}"
                )
                return PublishFlowResult(
                    publish_id=publish_id,
                    status=current_status,
                    message=(
                        "Publish progress sync hit a concurrent ext write: "
                        f"publish_id={publish_id} still at {current_status.value}, retry pending"
                    ),
                )
            # A concurrent reconciler already advanced the record. Report it;
            # the winner ran the post-advance side effects, so skip them here.
            logger.warning(
                f"[PublishFlowService._handle_sync_success] Concurrent writer "
                f"already advanced publish_id={publish_id}: expected "
                f"{source_status} -> {target_status}, now {current_status}; "
                f"skipping post-advance side effects"
            )
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=(
                    "Publish progress already reconciled by a concurrent writer: "
                    f"publish_id={publish_id}, current status: {current_status.value}"
                ),
                data=progress,
            )
        logger.info(
            f"[PublishFlowService._handle_sync_success] "
            f"Publish status updated: {source_status} -> {target_status}"
        )

        # If the online stage succeeded, update the previous publish record status to UPGRADED
        self._mark_previous_publish_superseded(publish_record, stage, target_status)

        # Update the device_binding status to ACTIVE
        self._activate_binding(
            ext=ext,
            stage=stage,
            progress=progress,
            baas_status=baas_status,
            baas_publish_id=baas_publish_id,
            bot_id=publish_record.source_bot_id,
        )

        # All-auto approval (#197): teclaw's post-upgrade MCP outbound-rule
        # refresh — formerly gated on the (now-removed) client approve return —
        # triggers here, on observed deploy success. No-op for ARCA/baas;
        # idempotent (a re-push) for teclaw, so running it for both first-release
        # and upgrade successes is safe.
        self._refresh_provider_mcp_after_success(publish_record, ext, stage)

        if stage == PublishStage.ONLINE:
            self._destroy_verify_bot_after_online_success(publish_id, publish_record)

        return PublishFlowResult(
            publish_id=publish_id,
            status=target_status,
            message=f"Publish progress synced successfully, status: {baas_status}",
            data=progress,
        )

    def _refresh_provider_mcp_after_success(
        self,
        publish_record: BotPublishRecord,
        ext: dict,
        stage: PublishStage,
    ) -> None:
        """Re-establish the provider's post-upgrade MCP outbound rule after a
        BaaS publish reaches SUCCESS (teclaw re-pushes; ARCA/baas no-op).

        Best-effort — a failure is logged and does not block the publish. This
        replaces the former approve-gated refresh in ``upgrade_release`` (#197
        all-auto): the refresh now keys off observed deploy success."""
        binding_id = (ext.get("binding") or {}).get(stage.value)
        if not binding_id:
            return
        binding = self._publish_service.get_device_binding_by_id(binding_id)
        if not binding or not binding.device_id:
            return
        owner_id = self._get_owner_id(publish_record)
        bot = self._bot_service.get_bot_by_address(
            bot_id=publish_record.source_bot_id, user_id=owner_id,
            source_bot_pk=publish_record.source_bot_pk,
        )
        if not bot:
            return
        try:
            self.provider_behavior(bot).refresh_after_upgrade(
                bot_uuid=binding.device_id, bot=bot
            )
        except Exception as e:
            logger.warning(
                "[PublishFlowService._refresh_provider_mcp_after_success] "
                "refresh failed: publish_id=%s stage=%s error=%s",
                publish_record.id, stage.value, e,
            )

    def _mark_previous_publish_superseded(
        self,
        publish_record: BotPublishRecord,
        stage: PublishStage,
        target_status: PublishStatus,
    ) -> None:
        """Update the previous publish record status to UPGRADED (only when the online stage succeeds).

        Part of the sync-success handling (its only caller); the actual write
        goes through the ``_update_publish_status`` plumbing.

        Args:
            publish_record: Current publish record
            stage: Publish stage (VERIFY/ONLINE)
            target_status: Target status
        """
        # Only update the previous publish record when the online stage succeeds
        if stage != PublishStage.ONLINE or target_status != PublishStatus.SUCCESS:
            return

        last_pub_id = publish_record.last_pub_id
        if not last_pub_id or last_pub_id <= 0:
            return

        # Query the previous publish record
        last_publish = self.get_publish_record(last_pub_id)
        if not last_publish:
            logger.warning(
                f"[PublishFlowService._mark_previous_publish_superseded] "
                f"Last publish record not found: last_pub_id={last_pub_id}"
            )
            return

        # Clear the rollback_restored_from marker (if present)
        expected_last_ext = copy.deepcopy(last_publish.ext)
        last_ext = copy.deepcopy(last_publish.ext or {})
        if last_ext.pop("rollback_restored_from", None):
            logger.info(
                f"[PublishFlowService._mark_previous_publish_superseded] "
                f"Clearing rollback_restored_from for publish {last_pub_id}"
            )

        # Update the previous publish record status to UPGRADED, and update ext at the same time
        try:
            self._update_publish_status(
                publish_id=last_pub_id,
                target_status=PublishStatus.UPGRADED,
                source_status=PublishStatus.SUCCESS,
                ext=last_ext,
                expected_ext=expected_last_ext,
            )
            logger.info(
                f"[PublishFlowService._mark_previous_publish_superseded] "
                f"Last publish status updated to UPGRADED: last_pub_id={last_pub_id}"
            )
        except Exception as e:
            logger.warning(
                f"[PublishFlowService._mark_previous_publish_superseded] "
                f"Failed to update last publish status: last_pub_id={last_pub_id}, error={e}"
            )

    def _destroy_verify_bot_after_online_success(
        self, publish_id: int, publish_record: BotPublishRecord
    ) -> None:
        """After the online stage succeeds, tear down the verify-stage BaaS bot
        (provider-permitting — teclaw keeps it). Best-effort: a destroy failure is
        logged and does not block the publish."""
        owner_id = self._get_owner_id(publish_record)
        bot = self._bot_service.get_bot_by_address(
            bot_id=publish_record.source_bot_id,
            user_id=owner_id,
            source_bot_pk=publish_record.source_bot_pk,
        )
        if not bot:
            raise PublishFlowServiceError(
                f"Bot does not exist: {publish_record.source_bot_id}"
            )

        if not self.provider_behavior(bot).destroys_verify_bot_on_online:
            logger.info(
                "[PublishFlowService._destroy_verify_bot_after_online_success] "
                "Skip destroying verify BaaS bot for this provider: "
                f"publish_id={publish_id}, bot_id={publish_record.source_bot_id}"
            )
            return

        try:
            self._destroy_bot_by_stage(publish_record, PublishStage.VERIFY)
            logger.info(
                "[PublishFlowService._destroy_verify_bot_after_online_success] "
                f"Bot destroyed: publish_id={publish_id}, stage={PublishStage.VERIFY.value}"
            )
        except Exception as e:
            logger.warning(
                "[PublishFlowService._destroy_verify_bot_after_online_success] "
                f"Failed to destroy BaaS bots: publish_id={publish_id}, "
                f"stage={PublishStage.VERIFY.value}, error={e}"
            )
            # A destroy failure does not block the overall flow.

    def _handle_sync_failure(
        self,
        publish_id: int,
        current_status: _FailureSourceStatus,
        ext: dict,
        progress: dict,
        baas_publish_id: int,
        error_message: str | None = None,
    ) -> PublishFlowResult:
        """Handle a failed BaaS publish.

        Args:
            publish_id: Publish record ID
            current_status: Current status
            ext: Extension fields
            progress: BaaS publish progress information
            baas_publish_id: The failed BaaS workflow's id — its ledger op is
                outcome-corrected to FAILED so liveness readers stop treating
                the deploy as landed
            error_message: Custom error message; generated from the number of failed devices when not provided

        Returns:
            PublishFlowResult: Sync result
        """
        if error_message is None:
            failed_devices = progress.get("failed_devices", [])
            error_message = f"BaaS publish failed: {len(failed_devices)} device(s) failed"

        failure = from_progress(progress, current_status.value, ext, baas_publish_id)
        expected_ext = copy.deepcopy(ext)

        # Outcome correction, before the record's FAILED write: the op's steps
        # completed at bookkeeping time, but its workflow just terminally failed —
        # without this, the failed deploy still reads as the live deployment, so
        # the online-release gate would skip the re-issue on retry (a FAILED
        # retry loop) and the deploy would wrongly supersede a live release.
        self._publish_operation_repo.fail_by_workflow(
            publish_id, baas_publish_id, error_message
        )

        self._clear_retry_flag(ext)
        ext.pop("device_retry", None)
        # Clear restart in-progress marker
        restart_ext = ext.get("restart")
        if isinstance(restart_ext, dict):
            restart_ext.pop("restarting", None)
        ext["error_message"] = error_message
        ext["failure"] = failure.model_dump(mode="json")
        logger.info("publish.failure.captured publication_id=%s workflow_id=%s code=%s stage=%s failed_count=%s", publish_id, baas_publish_id, failure.code, failure.stage, failure.failed_count)
        ext["source_status"] = current_status.value
        try:
            self._update_publish_status(
                publish_id=publish_id,
                target_status=PublishStatus.FAILED,
                source_status=current_status,
                ext=ext,
                expected_ext=expected_ext,
            )
        except PublishNotFoundError:
            # Same concurrent-reconcile race as the success handler: the durable
            # poll task and a client-driven /restart_status poll can both observe
            # the terminal BaaS FAILED outcome, and the loser's conditional
            # update hits zero rows. The ledger outcome correction above is
            # idempotent, so re-running it was harmless. Decide by the record's
            # current status; only a genuinely missing record still raises.
            reconciled = self.get_publish_record(publish_id)
            if reconciled is None:
                raise
            reconciled_status = PublishStatus(reconciled.status)
            if reconciled_status == current_status:
                # An ext-only concurrent writer fenced the whole-ext snapshot
                # without advancing the status, so the FAILED marking this
                # handler owes is still pending. Do not report the terminal
                # progress payload — pollers key on it and would give up
                # without reconciling; report a retryable conflict instead so
                # they reschedule against a fresh snapshot.
                logger.warning(
                    f"[PublishFlowService._handle_sync_failure] CAS conflict "
                    f"with an ext-only write, failure marking still pending: "
                    f"publish_id={publish_id}, status={reconciled_status}"
                )
                return PublishFlowResult(
                    publish_id=publish_id,
                    status=reconciled_status,
                    message=(
                        "BaaS failure sync hit a concurrent ext write: "
                        f"publish_id={publish_id} still at {reconciled_status.value}, retry pending"
                    ),
                )
            # A concurrent reconciler already marked the record FAILED (or moved
            # it on). Report the reconciled record instead of raising a noisy
            # "Order not found".
            logger.warning(
                f"[PublishFlowService._handle_sync_failure] Concurrent writer "
                f"already reconciled publish_id={publish_id}: expected "
                f"{current_status} -> {PublishStatus.FAILED}, now {reconciled_status}"
            )
            return PublishFlowResult(
                publish_id=publish_id,
                status=reconciled_status,
                failure=project_failure(reconciled),
                message=(
                    "BaaS failure already reconciled by a concurrent writer: "
                    f"publish_id={publish_id}, current status: {reconciled_status.value}"
                ),
                data=progress,
            )

        logger.error(f"[PublishFlowService._handle_sync_failure] {error_message}")

        return PublishFlowResult(
            publish_id=publish_id,
            status=PublishStatus.FAILED,
            failure=failure,
            message=failure.message,
            data=progress,
        )

    def advance_publish_progress(
        self,
        publish_id: int,
    ) -> PublishFlowResult:
        """Query the BaaS-layer publish progress and advance the publish record.

        The engine behind the durable progress-poll task (its only caller — the
        user-facing ``/sync`` endpoint is a read-only status report on the
        facade). When the BaaS-layer status is SUCCESS, advance the record and
        update the device_binding; when FAILED, mark the record FAILED.

        The stage is determined automatically from the publish record status:
        - VALIDATE_PUB -> verify
        - ONLINE_PUB -> release

        Args:
            publish_id: Publish record ID

        Returns:
            PublishFlowResult: Sync result
        """
        logger.info(f"[PublishFlowService.advance_publish_progress] Syncing: publish_id={publish_id}")

        # Step 1: Query the publish record
        publish_record = self.get_publish_record(publish_id)
        if not publish_record:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")

        ext = publish_record.ext or {}

        # If this is a retry publish record (retry=True) and source_status is VALIDATE_PUB or ONLINE_PUB, return the restart progress directly

        if ext.get("retry"):
            source_status = ext.get("source_status")
            if source_status in (PublishStatus.VALIDATE_PUB.value, PublishStatus.ONLINE_PUB.value):
                logger.info(f"[PublishFlowService.advance_publish_progress] Detected retry flag with source_status={source_status}, redirecting to sync_restart_progress: publish_id={publish_id}")
                return self.sync_restart_progress(publish_id)

        # A publish-parked restart (a restart whose publish record was parked at
        # ONLINE_PUB/VALIDATE_PUB to surface 部署中 while it re-deploys) re-enters
        # _POLL_ACTIVE_STATES, so a stale/redelivered PROGRESS_POLL_TASK can call
        # this method on it. Without this guard it would fall through to
        # _handle_sync_success (supersede + destroy the verify bot) — which is
        # the normal-online-publish semantics a restart must NOT run (a restart
        # re-deploys the same record, it is not a new version). Route it to
        # sync_restart_progress's stable branch, which advances the restart on
        # its own terms (activate the (re)binding, write back the terminal
        # status, clear ext.restart.restarting — no supersede). Same shape as the
        # retry redirect above.
        if (ext.get("restart") or {}).get("restarting"):
            logger.info(
                "[PublishFlowService.advance_publish_progress] Detected restart "
                "in-progress marker, redirecting to sync_restart_progress: "
                "publish_id=%s", publish_id,
            )
            return self.sync_restart_progress(publish_id)

        current_status = PublishStatus(publish_record.status)

        # Step 2: Determine the stage based on the current status. The poll task
        # only fires in the *_PUB wait states, so a None stage is the TOCTOU
        # catch-all: the record moved (advanced/failed) between the poll's status
        # check and this re-read — nothing to drive, report and stop.
        stage = self._determine_sync_stage(current_status)
        if not stage:
            logger.warning(
                f"[PublishFlowService.advance_publish_progress] "
                f"Not in a BaaS wait state: {current_status}, publish_id={publish_id}"
            )
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=f"Current status {current_status} does not support progress sync",
            )

        # Step 3: Get the BaaS-layer publish record ID
        publish_info = ext.get("publish", {})
        baas_publish_id = publish_info.get(stage.value)
        if not baas_publish_id:
            logger.warning(
                f"[PublishFlowService.advance_publish_progress] "
                f"No baas_publish_id found for stage={stage.value}, publish_id={publish_id}"
            )
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=f"BaaS publish record ID not found for the {stage.value} stage",
            )

        # Step 4: Call the BaaS layer to get the publish progress
        try:
            progress = self.get_baas_publish_progress(
                baas_publish_id=baas_publish_id,
            )
        except Exception as e:
            logger.error(f"[PublishFlowService.advance_publish_progress] Failed to get progress: {e}")
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=f"Failed to get BaaS publish progress: {str(e)}",
            )

        if ext.get("device_retry"):
            progress = self._device_retry_progress(publish_id, baas_publish_id, ext, progress)
        baas_status = progress.get("status", "")
        logger.info(
            f"[PublishFlowService.advance_publish_progress] "
            f"BaaS status: {baas_status}, publish_id={publish_id}"
        )

        # Step 5: Dispatch handling based on the BaaS status
        if baas_status == "SUCCESS":
            return self._handle_sync_success(
                publish_id=publish_id,
                publish_record=publish_record,
                stage=stage,
                ext=ext,
                baas_publish_id=baas_publish_id,
                progress=progress,
            )

        elif baas_status == "FAILED":
            return self._handle_sync_failure(
                publish_id=publish_id,
                current_status=current_status,
                ext=ext,
                progress=progress,
                baas_publish_id=baas_publish_id,
            )

        else:
            # Other statuses (INIT, PENDING, APPROVING, etc.)
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=f"BaaS publish status: {baas_status}",
                data=progress,
            )

    def sync_scale_progress(
        self,
        publish_id: int,
    ) -> PublishFlowResult:
        """Query the scale publish record status.

        Get the BaaS-layer scale publish record ID from the publish record's
        ext.scale.publish_id, call the BaaS layer to get the publish progress, and return it.

        Args:
            publish_id: Publish record ID

        Returns:
            PublishFlowResult: Scale progress result
        """
        logger.info(f"[PublishFlowService.sync_scale_progress] Syncing scale progress: publish_id={publish_id}")

        publish_record = self.get_publish_record(publish_id)
        if not publish_record:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")

        current_status = PublishStatus(publish_record.status)
        ext = publish_record.ext or {}

        # (#197) Prefer the ledger's scale op workflow id (source of truth);
        # fall back to the dual-written ext.scale marker for pre-ledger records.
        scale_publish_id = None
        scale_op = self._publish_operation_repo.get_latest_by_kind(
            publish_id, PublishOperationKind.SCALE.value, PublishStage.ONLINE.value
        )
        if scale_op is not None and scale_op.baas_publish_id is not None:
            scale_publish_id = scale_op.baas_publish_id
        if not scale_publish_id:
            scale_publish_id = (ext.get("scale", {}) or {}).get("publish_id")

        if not scale_publish_id:
            logger.warning(
                f"[PublishFlowService.sync_scale_progress] "
                f"No scale_publish_id found, publish_id={publish_id}"
            )
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message="Scale publish record ID not found",
            )

        try:
            progress = self.get_baas_publish_progress(
                baas_publish_id=scale_publish_id,
            )
        except Exception as e:
            logger.error(f"[PublishFlowService.sync_scale_progress] Failed to get scale progress: {e}")
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=f"Failed to get BaaS scale publish progress: {str(e)}",
            )

        baas_status = progress.get("status", "")
        logger.info(
            f"[PublishFlowService.sync_scale_progress] "
            f"BaaS scale status: {baas_status}, publish_id={publish_id}"
        )

        return PublishFlowResult(
            publish_id=publish_id,
            status=current_status,
            message=f"BaaS scale status: {baas_status}",
            data=progress,
        )

    def sync_restart_progress(
        self,
        publish_id: int,
    ) -> PublishFlowResult:
        """Query the restart publish record status.

        Determine the current stage from the publish record status, get the BaaS-layer
        restart publish record ID from ext, call the BaaS layer to get the publish
        progress, and return it.

        Args:
            publish_id: Publish record ID

        Returns:
            PublishFlowResult: Restart progress result
        """
        logger.info(f"[PublishFlowService.sync_restart_progress] Syncing restart progress: publish_id={publish_id}")

        # Step 1: Query the publish record
        publish_record = self.get_publish_record(publish_id)
        if not publish_record:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")

        current_status = PublishStatus(publish_record.status)
        engine_result = resolve_published_restart_result(publish_record)
        if engine_result is not None:
            engine_result.failure = project_failure(publish_record)
            if engine_result.failure is not None:
                engine_result.message = engine_result.failure.message
                engine_result.ext = resolve_published_status_ext(publish_record, public=True)
            return engine_result

        # Step 2: Determine the restart stage based on the status
        stage = self._determine_restart_stage(current_status)
        if not stage:
            logger.warning(
                f"[PublishFlowService.sync_restart_progress] "
                f"Invalid status for restart sync: {current_status}, publish_id={publish_id}"
            )
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=f"Current status {current_status} does not support querying restart progress",
                ext=resolve_published_status_ext(publish_record),
            )

        # Step 3: Get the BaaS-layer restart publish record ID.
        # (#197) Prefer the ledger's restart op workflow id (source of truth); fall
        # back to the dual-written ext.restart marker. execute_restart writes that
        # marker best-effort, so a failed ext write must not leave restart status
        # unqueryable when the ledger already holds the workflow id.
        ext = publish_record.ext or {}
        restart_publish_id = None
        restart_op = self._publish_operation_repo.get_latest_by_kind(
            publish_id, PublishOperationKind.RESTART.value, stage.value
        )
        if restart_op is not None and restart_op.baas_publish_id is not None:
            restart_publish_id = restart_op.baas_publish_id
        if not restart_publish_id:
            restart_publish_id = (ext.get("restart", {}) or {}).get(stage.value)

        if not restart_publish_id:
            logger.warning(
                f"[PublishFlowService.sync_restart_progress] "
                f"No restart_publish_id found for stage={stage.value}, publish_id={publish_id}"
            )
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=f"Restart publish record ID not found for the {stage.value} stage",
            )

        # Step 4: Call the BaaS layer to get the publish progress
        try:
            progress = self.get_baas_publish_progress(
                baas_publish_id=restart_publish_id,
            )
        except Exception as e:
            logger.error(f"[PublishFlowService.sync_restart_progress] Failed to get restart progress: {e}")
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=f"Failed to get BaaS restart publish progress: {str(e)}",
            )

        if ext.get("device_retry"):
            progress = self._device_retry_progress(publish_id, restart_publish_id, ext, progress)
        baas_status = progress.get("status", "")
        logger.info(
            f"[PublishFlowService.sync_restart_progress] "
            f"BaaS restart status: {baas_status}, publish_id={publish_id}, stage={stage.value}"
        )

        # Step 5: Advance the publish record status based on the BaaS status
        # The restart-driven stable branch: the record sits at a stable state
        # (VALIDATING/SUCCESS — a restart that has not been parked) OR at a
        # publish-parked state (ONLINE_PUB/VALIDATE_PUB — a restart parked to
        # surface 部署中 while it re-deploys). Either way, while
        # ext.restart.restarting is set the restart owns this record's terminal
        # handling (activate binding / write back terminal / clear marker / mark
        # FAILED) — it must NOT fall through to _handle_sync_success, whose
        # supersede + destroy-verify semantics belong to a new-version online
        # publish, not a same-record restart. A normal online publish at
        # ONLINE_PUB has no restarting marker and correctly skips this branch.
        _restart_in_flight = bool((ext.get("restart") or {}).get("restarting"))
        # The restart-driven stable branch runs for:
        #  - VALIDATING/SUCCESS unconditionally: a restart that has not been
        #    parked (or whose restarting marker was already cleared by a prior
        #    success) still needs its (re)binding activated here (the recreate
        #    leg mints a PENDING binding that only this branch activates), and
        #    must NOT fall through to _handle_sync_success (supersede/destroy).
        #  - ONLINE_PUB/VALIDATE_PUB ONLY when a restart is in flight: a
        #    publish-parked restart surfaces 部署中 while BaaS re-deploys. A
        #    normal online publish at ONLINE_PUB has no restarting marker and
        #    correctly skips this branch (it must hit _handle_sync_success for
        #    its supersede/destroy semantics).
        if current_status in (
            PublishStatus.VALIDATING,
            PublishStatus.SUCCESS,
        ) or (
            _restart_in_flight
            and current_status in (PublishStatus.ONLINE_PUB, PublishStatus.VALIDATE_PUB)
        ):
            logger.info(
                f"[PublishFlowService.sync_restart_progress] "
                f"Current status is {current_status}, skip status update: publish_id={publish_id}"
            )

            # If it failed, update the current publish record status to failed
            if baas_status == "FAILED":
                result = self._handle_sync_failure(
                    publish_id=publish_id,
                    current_status=current_status,
                    ext=ext,
                    progress=progress,
                    baas_publish_id=restart_publish_id,
                    error_message=f"Restart publish status: {baas_status}",
                )
                observe_published_restart_status(
                    publish_record, progress=progress, mutate_ext=self._mutate_and_update_ext,
                )
                result.ext = resolve_published_status_ext(publish_record, progress=progress)
                return result

            # A restart that RECREATED the target minted a NEW binding as PENDING
            # (the normal in-place upgrade reuses the already-ACTIVE one, and
            # ext.binding.<stage> now points at the new binding). The stable
            # SUCCESS/VALIDATING record skips the status advance, but the recreated
            # binding must still be activated on deploy success or it stays PENDING
            # forever and binding consumers reject it. _activate_binding is
            # idempotent — a no-op refresh for the in-place upgrade path.
            if baas_status == "SUCCESS":
                self._activate_binding(
                    ext=ext,
                    stage=stage,
                    progress=progress,
                    baas_status=baas_status,
                    baas_publish_id=restart_publish_id,
                    bot_id=publish_record.source_bot_id,
                )
                # _activate_binding writes device_props via reuse_binding, which
                # REPLACES (not merges) the dict — dropping the teclaw status-read
                # handle publish_id that execute_restart / _recreate_restart_target
                # stored. Re-merge it (refresh_publish_handle merges) so teclaw
                # consumers keep pointing at the current restart workflow.
                binding_id = (ext.get("binding") or {}).get(stage.value)
                if binding_id:
                    self.refresh_publish_handle(binding_id, restart_publish_id)

                # A restart that RECREATED a teclaw target minted a fresh container
                # that needs the post-deploy MCP outbound/auth rule normal
                # first-release success establishes (via _handle_sync_success). This
                # stable-record branch bypasses that path, so apply it here. No-op
                # for ARCA/baas; idempotent (a re-push) for teclaw, so it is safe on
                # the in-place upgrade path too.
                self._refresh_provider_mcp_after_success(publish_record, ext, stage)

                # Terminal write-back for a publish-parked restart (ONLINE_PUB/
                # VALIDATE_PUB). A restart that was parked to surface 部署中 must
                # return to its stable terminal (ONLINE_PUB->SUCCESS,
                # VALIDATE_PUB->VALIDATING) on BaaS SUCCESS — same transition
                # _handle_sync_success would make, but WITHOUT supersede/destroy.
                # A SUCCESS/VALIDATING (non-parked) record stays put: no advance.
                # CAS misses raise PublishNotFoundError (not a silent no-op) —
                # sync_restart_progress is driven by BOTH the durable restart_poll
                # and a client /restart_status concurrently, so the loser's CAS
                # hits zero rows; re-read and, if already terminal, skip side
                # effects (mirrors _handle_sync_success's reconcile below).
                if current_status in (PublishStatus.ONLINE_PUB, PublishStatus.VALIDATE_PUB):
                    target_status = (
                        PublishStatus.SUCCESS
                        if current_status == PublishStatus.ONLINE_PUB
                        else PublishStatus.VALIDATING
                    )
                    expected_ext = copy.deepcopy(ext)
                    restart_ext_expected = expected_ext.get("restart")
                    if isinstance(restart_ext_expected, dict):
                        restart_ext_expected.pop("restarting", None)
                        # 保留 ext.restart.<stage>(workflow id):get_publish_progress
                        # 优先读 ext.restart.<stage> → 重启成功后查看发布单显示的是
                        # 重启对应的 BaaS workflow(而非老的原发布 workflow)。retry 判别
                        # 风险被 supersede 模型挡住(SUCCESS 记录不重入正常发布)。
                    # Clear the transient retry flag too: a retry that rolled to a
                    # *_PUB wait state and re-deployed via the restart work is now
                    # terminal, so the retry-flag poll redirect must stop (mirrors
                    # _handle_sync_success's ext.pop("retry") on the normal path).
                    expected_ext.pop("retry", None)
                    try:
                        self._update_publish_status(
                            publish_id=publish_id,
                            target_status=target_status,
                            source_status=current_status,
                            ext=expected_ext,
                            expected_ext=copy.deepcopy(ext),
                        )
                        current_status = target_status
                    except PublishNotFoundError:
                        reconciled = self.get_publish_record(publish_id)
                        if reconciled is None:
                            raise
                        reconciled_status = PublishStatus(reconciled.status)
                        if reconciled_status == current_status:
                            # Still parked — an ext-only concurrent writer fenced
                            # the snapshot without advancing. Retry pending; do not
                            # report terminal progress (pollers key on it).
                            logger.warning(
                                "[PublishFlowService.sync_restart_progress] CAS "
                                "conflict on parked-restart write-back, transition "
                                "still pending: publish_id=%s, status=%s",
                                publish_id, reconciled_status,
                            )
                            return PublishFlowResult(
                                publish_id=publish_id,
                                status=reconciled_status,
                                message=(
                                    "Restart progress sync hit a concurrent write: "
                                    f"publish_id={publish_id} still at "
                                    f"{reconciled_status.value}, retry pending"
                                ),
                            )
                        # A concurrent reconciler already advanced the record.
                        current_status = reconciled_status

                # Clear the restart in-progress marker on success. The stable-state
                # path bypasses _handle_sync_success (which normally clears this flag),
                # so we must clear it here to prevent the marker from persisting.
                # Use _mutate_and_update_ext to persist the ext change separately from
                # status updates (the stable record must not change status).
                observed_change_id = ext.get("_release_audit_wait_restart")

                def _clear_restarting_flag(latest_ext: dict) -> None:
                    marker = latest_ext.get("device_retry") or {}
                    if marker.get("baas_publish_id") == int(restart_publish_id):
                        latest_ext.pop("device_retry", None)
                    restart_ext = latest_ext.get("restart")
                    if isinstance(restart_ext, dict):
                        restart_ext.pop("restarting", None)
                        if (observed_change_id
                                and latest_ext.get("_release_audit_wait_restart") == observed_change_id
                                and restart_ext.get(stage.value) == restart_publish_id):
                            latest_ext["_release_audit_restart_completed"] = observed_change_id

                self._mutate_and_update_ext(publish_id=publish_id, mutator=_clear_restarting_flag)

            observe_published_restart_status(
                publish_record, progress=progress, mutate_ext=self._mutate_and_update_ext,
            )

            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=f"Restart publish status: {baas_status}",
                action="sync_restart",
                data=progress,
                ext=resolve_published_status_ext(publish_record, progress=progress),
            )

        if baas_status == "SUCCESS":
            result = self._handle_sync_success(
                publish_id=publish_id,
                publish_record=publish_record,
                stage=stage,
                ext=ext,
                baas_publish_id=restart_publish_id,
                progress=progress,
            )

        elif baas_status == "FAILED":
            result = self._handle_sync_failure(
                publish_id=publish_id,
                current_status=current_status,
                ext=ext,
                progress=progress,
                baas_publish_id=restart_publish_id,
            )

        else:
            # Other statuses (INIT, PENDING, APPROVING, etc.)
            return PublishFlowResult(
                publish_id=publish_id,
                status=current_status,
                message=f"Restart publish status: {baas_status}",
                action="sync_restart",
                data=progress,
            )

        observe_published_restart_status(
            publish_record, progress=progress, mutate_ext=self._mutate_and_update_ext,
        )
        result.ext = resolve_published_status_ext(publish_record, progress=progress)
        return result
