"""First-release vs. upgrade resolution, mixed into ``PublishFlowService``.

Both release stages must decide whether to create a new BaaS bot (first release)
or reuse an existing one (upgrade). That decision — reading the current/previous
publish record's binding and the previous release's status — is a self-contained,
read-only concern kept here rather than inline in the release orchestration:

* :meth:`_resolve_verify_binding` — verify stage: find an existing verify bot to
  upgrade (current record's ``ext.binding.verify``, else the previous record's).
* :meth:`_resolve_online_reuse_target` — online stage: the candidate bot to reuse
  (this record's own ``ext.binding.online`` first, else the previous record's).
* :meth:`_resolve_lossless_old_target` — lossless online stage: the *live previous*
  version traffic can shift from/fall back to. It never trusts this record's own
  online binding on a retry after a failed deploy.
* :meth:`_decide_online_deploy` — online stage: the provider-aware upgrade /
  retire-then-first-release / first-release decision from the candidate's live
  BaaS status.
"""
from __future__ import annotations

from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
)
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    PublishFlowServiceError,
)
from agentclaw.community.core.service_bot.types import (
    OnlineDeployDecision,
    PublishStage,
)
from agentclaw.community.log import get_logger

logger = get_logger()

# BaaS bot statuses that mean the candidate is gone / self-terminating, so there
# is nothing live to reuse or orphan — go straight to a fresh first release.
_ONLINE_GONE_BAAS_STATUSES = frozenset({"RELEASED", "DESTROYING"})

# BaaS statuses requiring provider-specific recovery. The selected behavior
# decides whether to retry UPDATE or retire and recreate the candidate.
#
# ``STOPPING`` is deliberately NOT here: it has an active STOP publish in flight,
# and BaaS ``create_publish`` rejects any new publish of a different type (an
# UPGRADE's UPDATE *or* a retire's DESTROY) while that runs. It is a transient
# wait state — settle to ``STOPPED`` first — handled separately below.
_ONLINE_NOT_LIVE_BAAS_STATUSES = frozenset({"FAILED", "STOPPED"})


class UpgradeResolutionMixin:
    """Decide first-release vs. upgrade for the verify and online stages."""

    def _resolve_verify_binding(
        self,
        publish_record: BotPublishRecord,
        ext: dict,
    ) -> tuple[int | None, str | None]:
        """Resolve the verify environment's binding info and determine whether to take the upgrade path.

        Looks up the verify environment's existing Bot binding by priority:
        1. The current publish record's ext.binding.verify
        2. The previous publish record's (last_pub_id) ext.binding.verify

        Args:
            publish_record: Current publish record
            ext: The current publish record's ext field

        Returns:
            tuple[int | None, str | None]: (verify_binding_id, bot_uuid)
                - If a valid binding is found, returns (binding_id, bot_uuid)
                - If not found, returns (None, None), indicating a first release is needed
        """
        publish_id = publish_record.id

        # Priority 1: the current publish record's ext.binding.verify
        current_verify_binding_id = ext.get("binding", {}).get(PublishStage.VERIFY.value)
        if current_verify_binding_id:
            binding = self._publish_service.get_device_binding_by_id(current_verify_binding_id)
            if binding and binding.device_id:
                logger.info(
                    f"[PublishFlowService._resolve_verify_binding] "
                    f"Verify Bot exists in current record: publish_id={publish_id}, "
                    f"bot_uuid={binding.device_id}, binding_id={current_verify_binding_id}"
                )
                return current_verify_binding_id, binding.device_id

        # Priority 2: fetch from the previous publish record's ext.binding.verify (upgrade release scenario)
        if not publish_record.last_pub_id or publish_record.last_pub_id <= 0:
            logger.info(
                f"[PublishFlowService._resolve_verify_binding] "
                f"No verify binding found, will do first release: publish_id={publish_id}"
            )
            return None, None

        last_publish = self._publish_service.get_publish_by_id(publish_record.last_pub_id)
        if not last_publish:
            logger.info(
                f"[PublishFlowService._resolve_verify_binding] "
                f"No verify binding found, will do first release: publish_id={publish_id}"
            )
            return None, None

        last_ext = last_publish.ext or {}
        last_verify_binding_id = last_ext.get("binding", {}).get(PublishStage.VERIFY.value)
        if not last_verify_binding_id:
            logger.info(
                f"[PublishFlowService._resolve_verify_binding] "
                f"No verify binding found, will do first release: publish_id={publish_id}"
            )
            return None, None

        binding = self._publish_service.get_device_binding_by_id(last_verify_binding_id)
        if not binding or not binding.device_id:
            logger.info(
                f"[PublishFlowService._resolve_verify_binding] "
                f"No verify binding found, will do first release: publish_id={publish_id}"
            )
            return None, None

        logger.info(
            f"[PublishFlowService._resolve_verify_binding] "
            f"Verify Bot exists in last record (last_pub_id={publish_record.last_pub_id}): "
            f"publish_id={publish_id}, bot_uuid={binding.device_id}, "
            f"binding_id={last_verify_binding_id}"
        )
        return last_verify_binding_id, binding.device_id

    def _resolve_online_reuse_target(
        self, publish_record: BotPublishRecord
    ) -> tuple[str | None, int | None]:
        """Resolve the candidate online bot this deploy could reuse, as
        ``(bot_uuid, binding_id)``.

        Priority mirrors the verify resolver, but crucially checks **this record's
        own** online binding first — so a retry of a *failed first release* treats
        the failed attempt's bot as the reuse candidate (previously invisible,
        which is what orphaned it):

        1. this record's ``ext.binding.online`` → binding → ``device_id``
        2. else the previous record's (``last_pub_id``) ``ext.binding.online``
        3. else ``(None, None)`` — nothing to reuse, first release.
        """
        ext = publish_record.ext or {}
        own_binding_id = ext.get("binding", {}).get(PublishStage.ONLINE.value)
        if own_binding_id:
            binding = self._publish_service.get_device_binding_by_id(own_binding_id)
            if binding and binding.device_id:
                return binding.device_id, own_binding_id

        last_pub_id = publish_record.last_pub_id
        if not last_pub_id or last_pub_id <= 0:
            return None, None

        last_publish = self._publish_service.get_publish_by_id(last_pub_id)
        if not last_publish:
            return None, None

        last_binding_id = (last_publish.ext or {}).get("binding", {}).get(
            PublishStage.ONLINE.value
        )
        if not last_binding_id:
            return None, None

        binding = self._publish_service.get_device_binding_by_id(last_binding_id)
        if not binding or not binding.device_id:
            return None, None
        return binding.device_id, last_binding_id

    def _resolve_lossless_old_target(
        self, publish_record: BotPublishRecord
    ) -> tuple[str | None, int | None]:
        """Resolve the live *previous* version for a lossless release.

        Unlike :meth:`_resolve_online_reuse_target`, this deliberately never
        trusts this record's own ``ext.binding.online``. On a retry after a
        failed online deploy that binding already points at the *failed new*
        bot, so treating it as the old version would route traffic and
        rollback/finalize actions at the wrong bot. The sources, in order:

        1. the lossless state's recorded ``old_bot_uuid`` / ``old_binding_id``
           (seeded by the first attempt; makes a retry idempotent);
        2. if the previous publish was itself a lossless release, the binding
           that release is *effectively routing traffic to*: the old version
           after a rollback / before cut-over, the new version after cut-over.
           Its raw ``ext.binding.online`` is never used because a rolled-back
           release keeps that id pointing at a now-destroyed new bot;
        3. otherwise the previous publish record's (``last_pub_id``) online
           binding — ``last_pub_id`` is only advanced on success, so this is
           the live version traffic is still being served by;
        4. ``(None, None)`` — nothing live to fall back to.
        """
        from agentclaw.community.core.service_bot.services.lossless_release_routing import (
            LOSSLESS_RELEASE_KEY,
            is_partial_switch,
            select_routed_binding,
        )

        ext = publish_record.ext or {}
        state = ext.get(LOSSLESS_RELEASE_KEY)
        if isinstance(state, dict):
            old_bot_uuid = state.get("old_bot_uuid")
            old_binding_id = state.get("old_binding_id")
            if old_bot_uuid and old_binding_id:
                # The recorded target was resolved once, but its bot could have
                # been retired since (e.g. a predecessor rollback/finalize). A
                # binding row alone is not proof of liveness, so re-check before
                # routing a new release's traffic at it (P1 review finding).
                if self._lossless_bot_is_gone(str(old_bot_uuid)):
                    logger.warning(
                        "[PublishFlowService._resolve_lossless_old_target] "
                        "recorded lossless old bot is gone: "
                        "publish_id=%s, bot_uuid=%s",
                        getattr(publish_record, "id", None),
                        old_bot_uuid,
                    )
                    return None, None
                return old_bot_uuid, int(old_binding_id)

        last_pub_id = publish_record.last_pub_id
        if not last_pub_id or last_pub_id <= 0:
            return None, None

        last_publish = self._publish_service.get_publish_by_id(last_pub_id)
        if not last_publish:
            return None, None

        last_ext = last_publish.ext or {}
        last_state = last_ext.get(LOSSLESS_RELEASE_KEY)
        if isinstance(last_state, dict) and last_state.get("enabled"):
            # A predecessor that is mid cut-over (0 < traffic < 100) has no
            # single live version: both bots are serving. Deriving an old target
            # from it would pick whichever side ``select_routed_binding`` happens
            # to return for ``traffic_key=None`` (the new side), silently
            # treating a partial canary as a full cut-over and bypassing the
            # remaining observation stages. Fail closed instead: the operator
            # must finalize or roll back the predecessor first (P1 review).
            if is_partial_switch(last_state):
                logger.warning(
                    "[PublishFlowService._resolve_lossless_old_target] "
                    "previous lossless publish is still switching traffic; "
                    "refusing to chain a new release from a partial cut-over: "
                    "publish_id=%s, last_pub_id=%s, state=%s, percent=%s",
                    getattr(publish_record, "id", None),
                    last_pub_id,
                    last_state.get("state"),
                    last_state.get("traffic_percent"),
                )
                raise PublishFlowServiceError(
                    "previous lossless release is still switching traffic "
                    f"(percent={last_state.get('traffic_percent')}); finalize or "
                    "roll it back before starting another lossless release: "
                    f"publish_id={getattr(publish_record, 'id', None)}, "
                    f"last_pub_id={last_pub_id}"
                )
            # The predecessor was a lossless release. Reuse the same routing
            # rule the connection resolver applies so we shift from whichever
            # version is *actually serving*: rolled_back/ready/releasing ->
            # old, switched/retired -> new. Falling back to the raw
            # ``ext.binding.online`` would target the predecessor's new version
            # even after a rollback destroyed it (P1).
            routed_binding_id = select_routed_binding(last_ext)
            if not routed_binding_id:
                logger.warning(
                    "[PublishFlowService._resolve_lossless_old_target] "
                    "previous lossless publish has no routed binding: "
                    "publish_id=%s, last_pub_id=%s, state=%s",
                    getattr(publish_record, "id", None),
                    last_pub_id,
                    (last_state or {}).get("state"),
                )
                return None, None
            binding = self._publish_service.get_device_binding_by_id(
                int(routed_binding_id)
            )
            if not binding or not binding.device_id:
                return None, None
            if self._lossless_bot_is_gone(binding.device_id):
                logger.warning(
                    "[PublishFlowService._resolve_lossless_old_target] "
                    "previous lossless routed bot is gone: "
                    "publish_id=%s, last_pub_id=%s, bot_uuid=%s",
                    getattr(publish_record, "id", None),
                    last_pub_id,
                    binding.device_id,
                )
                return None, None
            return binding.device_id, int(routed_binding_id)

        last_binding_id = last_ext.get("binding", {}).get(PublishStage.ONLINE.value)
        if not last_binding_id:
            return None, None

        binding = self._publish_service.get_device_binding_by_id(last_binding_id)
        if not binding or not binding.device_id:
            return None, None
        return binding.device_id, int(last_binding_id)

    def _lossless_bot_is_gone(self, bot_uuid: str) -> bool:
        """Best-effort liveness guard for a resolved lossless predecessor.

        A rolled-back release keeps its *new* binding id on the record after the
        new bot is destroyed, so a binding lookup alone is not proof of
        liveness. Read the BaaS bot status and treat an explicit terminal
        status as gone. A missing client or a transient read failure is *not*
        treated as gone — the state-based routing above already selected the
        live side, and a read blip must not fail an otherwise valid release.
        """
        baas_service = getattr(self, "_baas_service", None)
        if baas_service is None or not bot_uuid:
            return False
        try:
            bot = baas_service.get_bot(bot_uuid=bot_uuid)
        except Exception:  # transient read failure must not fail resolution
            return False
        return (bot or {}).get("status") in {"RELEASED", "DESTROYING", "DESTROYED"}

    def _decide_online_deploy(
        self, publish_record: BotPublishRecord, bot: dict
    ) -> OnlineDeployDecision:
        """Decide how the online deploy should treat the reuse candidate.

        Single, provider-aware rule shared by every online deploy seam. Reads the
        candidate's live BaaS status and the bot's container provider:

        - no candidate / ``RELEASED`` / ``DESTROYING`` → ``FIRST_RELEASE``
          (nothing live to reuse or orphan).
        - ``ACTIVE`` → ``UPGRADE`` (re-deliver in place; works for both providers).
        - ``STOPPING`` → raise (wait): a STOP publish is still in flight, and BaaS
          rejects any new publish of a different type while it runs, so neither an
          UPGRADE nor a retire could land — the durable task retries until it
          settles to ``STOPPED``.
        - ``FAILED`` / ``STOPPED`` → delegated to the selected provider's
          ``should_upgrade_not_live_bot(status)`` policy. By default it preserves
          the provider's recovery capability. Teclaw specializes ``FAILED`` to
          retry UPDATE; its ``STOPPED`` recovery still retires and recreates.
        - anything else (``PENDING``/unknown) → ``UPGRADE`` (optimistic; the deploy
          atom / progress poll settles a still-provisioning bot).

        ``get_bot`` already normalizes a genuine 404 to ``{"status":"RELEASED"}``,
        so a raised error here means a transient/non-404 BaaS failure — NOT that
        the candidate is gone. We let it propagate so the durable task retries the
        status read rather than creating a replacement for a possibly-live bot.
        An empty/absent status on a *successful* envelope is likewise ambiguous
        (``get_bot`` returns the response ``data`` which defaults to ``{}``), so
        we refuse to treat it as gone and raise so the task retries — only an
        explicit terminal status recreates.
        """
        bot_uuid, _ = self._resolve_online_reuse_target(publish_record)
        if not bot_uuid:
            return OnlineDeployDecision.FIRST_RELEASE

        # No try/except: a raised error is a transient/non-404 failure (a real 404
        # is already normalized to RELEASED); propagate so the deploy retries.
        baas_bot = self._baas_service.get_bot(bot_uuid=bot_uuid)
        status = (baas_bot or {}).get("status")

        if not status:
            # A genuine 404 is already normalized to RELEASED; an empty/absent
            # status from a 200 envelope is ambiguous — NOT proof the candidate is
            # gone. Refuse to recreate on it; raise so the durable task retries the
            # status read rather than replacing a possibly-live bot.
            raise PublishFlowServiceError(
                f"BaaS get_bot returned no status for candidate "
                f"bot_uuid={bot_uuid}; refusing to treat as gone"
            )

        if status in _ONLINE_GONE_BAAS_STATUSES:
            return OnlineDeployDecision.FIRST_RELEASE

        if status == "STOPPING":
            # A STOP publish is still in flight; BaaS create_publish rejects any
            # new publish of a different type (UPGRADE's UPDATE or a retire's
            # DESTROY) while it runs. Wait for it to settle to STOPPED — raise so
            # the durable task retries rather than issuing a doomed publish.
            raise PublishFlowServiceError(
                f"candidate bot_uuid={bot_uuid} is STOPPING (teardown publish in "
                f"flight); retry once it settles"
            )

        if status in _ONLINE_NOT_LIVE_BAAS_STATUSES:
            device_provider = self.device_provider(bot)
            behavior = self._provider_behaviors.resolve(device_provider)
            decision = (
                OnlineDeployDecision.UPGRADE
                if behavior.should_upgrade_not_live_bot(status)
                else OnlineDeployDecision.RETIRE_THEN_FIRST_RELEASE
            )
            logger.info(
                f"[PublishFlowService._decide_online_deploy] "
                f"candidate recovery: bot_uuid={bot_uuid}, status={status}, "
                f"provider={device_provider} -> {decision.value}"
            )
            return decision

        # ACTIVE / PENDING / unknown → reuse in place.
        return OnlineDeployDecision.UPGRADE
