"""Bind an approved RSI edit to the upgrade draft visible in Bot Workshop."""

from __future__ import annotations

from typing import Any, Protocol

from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.core.service_bot.errors import (
    ServiceContainerUpstreamError,
    ServicePublicationConflictError,
)
from agentclaw.community.core.service_bot.repository.models import PublishStatus

from .draft_editor import DraftEditor, unchanged
from .objects import require
from .protocols import Failure, Rejected


class PublicationUpgrade(Protocol):
    """Request an owner-authorized draft from the evaluated publication."""

    def upgrade_publication(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]: ...


class ServiceDraftEditor(DraftEditor):
    """One editor per worker attempt. Keep the public editor's lock, CAS and compensation."""

    def __init__(
        self,
        *,
        publications: PublicationUpgrade,
        records: BotPublishRepositoryProtocol,
        environment: str,
        **ports,
    ):
        super().__init__(**ports)
        self.publications = publications
        self.records = records
        self.environment = environment
        self._target: tuple[int, int] | None = None
        self._resume = False
        self._expect_absent = False

    def _successor(self, bot, pair):
        row = self.bot_record(bot)
        unchanged(
            row
            and row["owner_id"] == bot.owner_id
            and row["entity_id"] == bot.entity_id
        )
        records = self.records.list_by_source_bot(row["id"], self.environment)
        latest = max(records, key=lambda r: (r.version or 0, r.id), default=None)
        unchanged(
            latest is not None
            and latest.source_bot_pk == row["id"]
            and latest.source_bot_id == bot.bot_id
            and latest.env == self.environment
        )
        drafts = [r for r in records if r.status == PublishStatus.DRAFT]
        if latest.id == pair["publish_id"]:
            unchanged(not drafts)
            unchanged(
                latest.status == PublishStatus.SUCCESS
                and latest.version == pair["version"]
            )
            return None
        require(
            latest.status == PublishStatus.DRAFT
            and latest.last_pub_id == pair["publish_id"]
            and latest.version > pair["version"]
            and latest.id
            and len(drafts) == 1,
            "draft_publication_conflict",
            Failure.CONFLICT,
        )
        return latest.id, latest.version

    def guard(self, bot, pair):
        super().guard(bot, pair)
        target = self._successor(bot, pair)
        unchanged(not self._expect_absent or target is None)
        # Resume can skip prepare() when the files already match the candidate.
        unchanged(not self._resume or target is not None)
        if self._target is not None:
            unchanged(target == self._target)
        self._target = target
        if target:
            status = self.bot_record(bot)["status"].upper()
            if status in {"PENDING", "PROVISIONING", "REACTIVATING"}:
                raise Rejected(Failure.CONFLICT, "apply_busy")
            require(status == "ACTIVE", "draft_not_ready", Failure.CONFLICT)

    def _upgrade(self, bot, pair, remember):
        try:
            card = self.publications.upgrade_publication(
                bot.bot_id,
                pair["publish_id"],
                actor_id=bot.owner_id,
                owner_id=bot.owner_id,
            )
        except ServicePublicationConflictError:
            if remember:
                raise Rejected(Failure.CONFLICT, "draft_publication_conflict") from None
            # A concurrent Workshop upgrade is acceptable only for this exact parent.
            unchanged(self._successor(bot, pair) is not None)
        except ServiceContainerUpstreamError as exc:
            # Only retain the exact successor attested by the failed upgrade.
            created = getattr(exc.__cause__, "draft_record", None)
            if remember and created is not None:
                successor = (created.id, created.version)
                unchanged(self._successor(bot, pair) == successor)
                remember(successor=successor)
            raise Rejected(Failure.UNAVAILABLE, "draft_restart_failed") from exc
        else:
            unchanged(
                self._successor(bot, pair) == (card["publication_id"], card["version"])
            )
            if remember:
                remember(successor=(card["publication_id"], card["version"]))
        # Upgrade restarts the source instance. Release the manifest lock and re-enter
        # through the durable queue to check readiness and recapture the entire baseline.
        raise Rejected(Failure.CONFLICT, "apply_busy")

    async def apply(
        self,
        ctx,
        bot,
        snapshot,
        review,
        pair,
        revision,
        raw,
        *,
        resume,
        mark_applying,
        delivery=None,
    ):
        unchanged(ctx.environment == self.environment)
        self._resume = resume
        if snapshot.publication:
            target = self._successor(bot, pair)
            frozen = snapshot.publication["draft_id"]
            if frozen is None:
                if delivery["status"] == "queued" and not delivery.get("successor"):
                    self._expect_absent = True
                else:
                    unchanged(target and list(target) == delivery.get("successor"))
                    self._target = target
            if frozen is not None:
                unchanged(target is not None and target[0] == frozen)
                self._target = target

        def prepare():
            # Called under the manifest lock only after evidence, refs and editor
            # contents match. Fence the attempt before making any lifecycle change.
            self.guard(bot, pair)
            if self._target is None:
                mark_applying(upgrading=True)
                self.guard(bot, pair)
                if self._target is not None:
                    # Another editor created the draft while we fenced this attempt.
                    raise Rejected(Failure.CONFLICT, "apply_busy")
                self._upgrade(
                    bot, pair, mark_applying if snapshot.publication else None
                )
            mark_applying()

        receipt = await super().apply(
            ctx,
            bot,
            snapshot,
            review,
            pair,
            revision,
            raw,
            resume=resume,
            mark_applying=prepare,
        )
        unchanged(self._target is not None)
        draft_id, version = self._target
        return receipt | {"draft_publication_id": draft_id, "draft_version": version}
