"""Shared publish-record ext/state helpers.

Every stage runner reads and writes the publish record's ``ext`` blob and status
through :class:`PublishExtState`, so the persistence conventions — latest-ext
read-back, atomic status+ext writes, and the DingTalk per-stage
``engine_overrides`` composition — live in one place instead of being scattered
across the flow. Behavior is a verbatim lift from the former private helpers on
``PublishFlowService``; the ``ext`` JSON keys are unchanged.
"""
from __future__ import annotations

import copy
from collections.abc import Callable
from typing import TYPE_CHECKING

from agentclaw.community.core.service_bot.repository.models import BotPublishRecord, PublishStatus
from agentclaw.community.core.service_bot.services.bot_publish_service import (
    BotPublishService,
    PublishNotFoundError,
)
from agentclaw.community.core.service_bot.services.deploy.engine_ext_stage import (
    DeliveryArtifact,
    EngineStageStamp,
    restamp_stage,
)
from agentclaw.community.core.service_bot.services.deploy.provider_resolver import (
    TECLAW_DEVICE_PROVIDER,
)
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    PublishFlowServiceError,
)
from agentclaw.community.core.service_bot.types import PublishStage

if TYPE_CHECKING:
    from agentclaw.community.core.channel.services.engine_overrides_reader import (
        ChannelEngineOverridesReader,
    )


class PublishExtState:
    """Read/write a publish record's ``ext`` + status and compose per-stage artifacts."""

    def __init__(
        self,
        publish_service: BotPublishService,
        channel_overrides_reader: "ChannelEngineOverridesReader",
    ) -> None:
        self._publish_service = publish_service
        self._channel_overrides_reader = channel_overrides_reader

    # ── owner / retry ────────────────────────────────────────────────────
    @staticmethod
    def owner_id(publish_record: BotPublishRecord) -> str:
        """The publish record's owner_id; a collaborator's action must run the
        execution chain under the owner's identity."""
        owner_id = publish_record.owner_id
        if not owner_id:
            raise PublishFlowServiceError(
                f"Publish record missing owner_id: publish_id={publish_record.id}"
            )
        return owner_id

    @staticmethod
    def clear_retry_flag(ext: dict) -> None:
        """Clear the publish record's transient retry marker."""
        ext.pop("retry", None)

    # ── ext read / write ─────────────────────────────────────────────────
    def get_record(self, publish_id: int) -> BotPublishRecord:
        """Read the publish record itself (status re-verification for build CAs)."""
        record = self._publish_service.get_publish_by_id(publish_id)
        if not record:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")
        return record

    def get_latest_ext(self, publish_id: int) -> dict:
        """Fetch the publish record's latest ext, avoiding write-back from a stale snapshot."""
        latest_record = self._publish_service.get_publish_by_id(publish_id)
        if not latest_record:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")
        return copy.deepcopy(latest_record.ext or {})

    def get_latest_ext_snapshot(
        self, publish_id: int
    ) -> tuple[dict, dict | None]:
        """Return mutable ext plus its exact nullable persistence snapshot."""
        latest_record = self._publish_service.get_publish_by_id(publish_id)
        if not latest_record:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")
        return copy.deepcopy(latest_record.ext or {}), copy.deepcopy(latest_record.ext)

    def mutate_and_update_ext(
        self,
        publish_id: int,
        mutator: Callable[[dict], None],
    ) -> dict:
        """Read-modify-write the ext: fetch the latest ext, apply ``mutator`` to it
        in place, then persist it. The mutator may make any change (not just a
        merge); reading the latest snapshot first reduces the risk of clobbering
        concurrent writes. Returns the persisted ext."""
        updated = self._publish_service.mutate_publish_ext(publish_id, mutator)
        return copy.deepcopy(updated.ext or {})

    def advance_status(
        self,
        publish_id: int,
        target_status: PublishStatus,
        source_status: PublishStatus,
        *,
        audit_operator_id: str | None = None,
    ) -> bool:
        """Atomically advance the status (no ext write) under the optimistic lock.

        Returns ``True`` if this call won the transition (the record was still at
        ``source_status``); ``False`` if a concurrent writer already moved it."""
        try:
            self._publish_service.update_publish_status(
                publish_id, target_status.value, source_status.value,
                **({"audit_operator_id": audit_operator_id} if audit_operator_id is not None else {}),
            )
            return True
        except PublishNotFoundError:
            return False

    def update_status(
        self,
        publish_id: int,
        target_status: PublishStatus,
        source_status: PublishStatus,
        ext: dict,
        expected_ext: dict | None,
        *,
        audit_operator_id: str | None = None,
    ) -> None:
        """Atomically update the publish record's status and ext fields.

        ``ext`` is written only when both ``source_status`` and the complete
        ``expected_ext`` snapshot still match. Concurrent ext writers therefore
        produce a rejected CAS instead of losing metadata.
        """
        self._publish_service.update_publish_status_with_ext(
            publish_id=publish_id,
            target_status=target_status,
            ext=ext,
            source_status=source_status,
            expected_ext=expected_ext,
            **({"audit_operator_id": audit_operator_id} if audit_operator_id is not None else {}),
        )

    def commit_built_artifact(
        self,
        *,
        publish_id: int,
        ext: dict,
        expected_ext: dict | None,
        center_skill_uuids: tuple[str, ...],
        env: str,
    ) -> None:
        """Atomically fence Offline and make the built Artifact replayable."""
        self._publish_service.commit_built_artifact(
            publish_id=publish_id,
            ext=ext,
            expected_ext=expected_ext,
            center_skill_uuids=center_skill_uuids,
            env=env,
        )

    # ── per-stage engine_overrides / artifact stamping ───────────────────
    def stage_overrides(
        self, publish_record: BotPublishRecord, stage: PublishStage
    ) -> dict | None:
        """That stage's ``engine_overrides`` (DingTalk channels), or ``None``.

        ``None`` when the record carries no ``config_artifact`` (the ARCA mount
        path handles per-stage channels out of band), so we skip the channel
        fetch entirely.
        """
        if not (publish_record.ext or {}).get("config_artifact"):
            return None
        return self._channel_overrides_reader.overrides_for_stage(
            user_id=self.owner_id(publish_record),
            bot_id=publish_record.source_bot_id,
            accept_stages={stage.value},
        )

    # ── delivery-composition seam ────────────────────────────────────────
    # The single boundary between a stored build artifact and what BaaS receives.
    # Every delivery path (release, restart, rollback, eval) composes through one of
    # these two producers rather than reading ``ext['config_artifact']`` itself, so a
    # path cannot skip the per-stage stamp+overlay and silently ship the raw artifact
    # (the "single-config-slot hazard" that bit restart and rollback). The two differ
    # only in *where the stage overrides come from* — the one legitimate per-path
    # choice, made explicit here instead of re-derived at each call site.
    def compose_live(
        self,
        publish_record: BotPublishRecord,
        stage: PublishStage,
        *,
        stage_stamp: EngineStageStamp | None = None,
    ) -> tuple[DeliveryArtifact, dict | None]:
        """Compose the final delivery artifact for ``stage`` using a LIVE re-fetch.

        The channel reader supplies that stage's currently-active
        ``engine_overrides``. ``stage_stamp`` is optional and only needed by a
        delivery-specific engine subtype (currently TeClaw Default/Eval evaluation);
        when omitted, the default ``PublishStage -> engine stage`` mapping is used.

        Used by the release (first/upgrade) and eval paths, which run *at promotion
        time* and want the stage's currently-active channels. Returns the composed
        ``DeliveryArtifact`` *and* the raw overrides applied — the release path
        persists the latter (``store_stage_overrides``) so a future restart/rollback
        can reproduce it, avoiding a second channel read; eval discards it. Both
        no-op for the ARCA mount path (``config_artifact=None``, ``overrides=None``)."""
        overrides = self.stage_overrides(publish_record, stage)
        base = (publish_record.ext or {}).get("config_artifact")
        return (
            DeliveryArtifact.compose(base, stage, overrides, stage_stamp=stage_stamp),
            overrides,
        )

    def compose_eval_delivery(
        self,
        publish_record: BotPublishRecord,
        *,
        default_tag: str,
        device_provider: str,
    ) -> DeliveryArtifact:
        """Compose the final EVAL delivery artifact for one evaluation instance.

        ``default_tag`` is the public business dimension; it is *not* an engine
        stage. The TeClaw engine, however, distinguishes the two long-lived
        evaluation runtimes as ``eval`` and ``eval-default`` in its own
        ``engine_ext.stage`` vocabulary. This helper is the single mapping seam:
        both the first eval release and subsequent refresh/update callers
        compose the same final artifact here, rather than one path shipping the
        raw production ``release`` artifact downstream.

        Non-TeClaw runtimes keep the ordinary ``PublishStage.EVAL`` mapping and
        carry no TeClaw subtype. A missing or unsupported TeClaw tag fails early;
        it is never silently delivered as production ``release``.
        """
        stage_stamp: EngineStageStamp | None
        if device_provider != TECLAW_DEVICE_PROVIDER:
            stage_stamp = None
        elif default_tag == "eval":
            stage_stamp = EngineStageStamp(stage="eval", default_tag="eval")
        elif default_tag == "default":
            stage_stamp = EngineStageStamp(stage="eval-default", default_tag="default")
        else:
            raise PublishFlowServiceError(
                "unsupported evaluation default_tag for TeClaw: "
                f"{default_tag!r}"
            )

        delivery, _ = self.compose_live(
            publish_record,
            PublishStage.EVAL,
            stage_stamp=stage_stamp,
        )
        return delivery

    def compose_stored(self, ext: dict, stage: PublishStage) -> DeliveryArtifact:
        """Compose the delivery artifact for ``stage`` from the STORED per-stage
        overrides slot (``ext['engine_overrides_by_stage'][stage]``).

        Used by the restart and rollback paths, which must *reproduce* what was
        promoted at release time rather than re-derive it live — restarting or
        rolling back to a non-latest stage must deliver that stage's own channels,
        never the currently-live ones. These paths only read the slot (they never
        persist), so no overrides are handed back. ``or {}`` (not a get-default):
        the slot may hold JSON ``null`` in a raw ext blob. No stored overrides
        (pre-feature record) or no ``config_artifact`` (ARCA) → the stamp+overlay
        no-ops, preserving the base."""
        overrides = (ext.get("engine_overrides_by_stage") or {}).get(stage.value)
        return DeliveryArtifact.compose(ext.get("config_artifact"), stage, overrides)

    @staticmethod
    def store_stage_overrides(
        ext: dict, stage: PublishStage, overrides: dict | None
    ) -> None:
        """Persist that stage's ``engine_overrides`` so restart/redeliver
        reproduces the promoted channels. No-op when ``overrides`` is ``None``."""
        if overrides is None:
            return
        ext.setdefault("engine_overrides_by_stage", {})[stage.value] = overrides

    @staticmethod
    def stamp_stage_on_stored_artifact(ext: dict, stage: PublishStage) -> None:
        """Persist the promoted ``stage`` into the stored ``config_artifact``
        snapshot's ``engine_ext.stage``. No-op for the ARCA mount path."""
        config_artifact = ext.get("config_artifact")
        if config_artifact is not None:
            ext["config_artifact"] = restamp_stage(config_artifact, stage)
