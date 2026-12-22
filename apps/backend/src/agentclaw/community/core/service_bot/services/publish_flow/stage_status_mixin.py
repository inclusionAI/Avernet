"""Stage-from-status helpers, mixed in.

Pure derivations (no persistence): map a publish status to the stage a restart
or progress sync applies to. The previous-publish supersede write moved to
``PublishExtMixin`` (it is a publish-record status+ext write).
"""
from __future__ import annotations

from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.log import get_logger

logger = get_logger()

# Ordered candidate stages probed for read-only publish progress, keyed by
# publication status. BUILDING/BUILT ride the verify track (their workflow lands
# on verify); VALIDATING/VALIDATE_PUB are verify; SUCCESS/UPGRADED/ONLINE_PUB
# are online; FAILED/RELEASED lost stage identity so probe online-first then
# verify. DRAFT/unlisted → empty (caller 409s).
_PROGRESS_STAGE_ORDER: dict[str, tuple[PublishStage, ...]] = {
    PublishStatus.BUILDING.value: (PublishStage.VERIFY,),
    PublishStatus.BUILT.value: (PublishStage.VERIFY,),
    PublishStatus.VALIDATE_PUB.value: (PublishStage.VERIFY,),
    PublishStatus.VALIDATING.value: (PublishStage.VERIFY,),
    PublishStatus.SUCCESS.value: (PublishStage.ONLINE,),
    PublishStatus.UPGRADED.value: (PublishStage.ONLINE,),
    PublishStatus.ONLINE_PUB.value: (PublishStage.ONLINE,),
    PublishStatus.FAILED.value: (PublishStage.ONLINE, PublishStage.VERIFY),
    PublishStatus.RELEASED.value: (PublishStage.ONLINE, PublishStage.VERIFY),
}


def progress_stage_order(status: str) -> tuple[PublishStage, ...]:
    """Stages whose ``ext[stage]`` may hold the BaaS workflow id for ``status``."""
    return _PROGRESS_STAGE_ORDER.get(status, ())


# Only the stage-lost statuses may fall back to the operation ledger for a
# progress display. Any other status keeps resolving from ext only — notably the
# reset_failed_to_draft republish windows (BUILDING/BUILT, and DRAFT itself),
# whose stage refs were deliberately cleared so progress reads never surface the
# old publish id.
_LOST_STAGE_STATUSES = (PublishStatus.FAILED.value, PublishStatus.RELEASED.value)

# Records parked in these states carry a BaaS workflow still owed a terminal
# advance by the durable poll; a progress read that observes them terminal may
# re-arm the poll (self-heal; the handler's status gate keeps repeats no-ops).
_PARKED_WAIT_STATUSES = (PublishStatus.VALIDATE_PUB.value, PublishStatus.ONLINE_PUB.value)

# BaaS workflow statuses the poll drives an advance on (progress-sync SUCCESS /
# FAILED handlers); other statuses mean the workflow is still running.
_TERMINAL_WORKFLOW_STATUSES = ("SUCCESS", "FAILED")


def _lost_stage(ext) -> PublishStage | None:
    """The stage a FAILED/RELEASED record's failure ext identifies, if any.

    Honors the recorded failure context first (``ext.failure.stage``, written by
    the failure handlers), then the parked source status; resets clear
    ``source_status`` so a reset-and-republished record no longer claims one.
    """
    failure = (ext or {}).get("failure")
    stage = failure.get("stage") if isinstance(failure, dict) else None
    if not stage:
        source_status = str((ext or {}).get("source_status") or "")
        if source_status in ("online_pub", "success"):
            stage = PublishStage.ONLINE.value
        elif source_status in ("validate_pub", "building", "built", "validating"):
            stage = PublishStage.VERIFY.value
    try:
        return PublishStage(stage)
    except ValueError:
        return None


def progress_workflow_id(publish_id, ext, status, latest_attempt=None):
    """Resolve the workflow id a progress read displays for one publication.

    Candidate stages come from :func:`progress_stage_order`; for the two
    stage-lost statuses the failure context's stage is probed first so a
    failure of one stage never displays the other stage's workflow. That
    stage is a fence, not an ordering hint: when it resolves yet holds no
    workflow id anywhere (the pre-issue failure window — the attempt died
    before BaaS returned a publish id, so the ledger row has none either),
    the read reports ``None`` (409 no BaaS publish workflow) instead of
    falling through to the other stage's older successful workflow. Within a
    stage, ``ext["restart"][stage]`` wins over ``ext["publish"][stage]`` (a
    restart in flight tracks its own workflow). Only the stage-lost statuses
    consult the operation ledger via ``latest_attempt(publish_id, stage,
    status)`` — and only when both ext refs are absent — so the reset-guarded
    republish windows keep their 409s. Returns ``(stage, workflow_id)``; a
    ``None`` workflow id means ``409 no BaaS publish workflow`` upstream, and
    ``(None, None)`` covers statuses with no candidate stage at all.
    """
    candidates = list(progress_stage_order(status))
    failed_stage = None
    if status in _LOST_STAGE_STATUSES:
        failed_stage = _lost_stage(ext)
        if failed_stage is not None:
            candidates = [failed_stage] + [
                stage for stage in candidates if stage != failed_stage
            ]
    restart_info = (ext or {}).get("restart") or {}
    publish_info = (ext or {}).get("publish") or {}
    for stage in candidates:
        workflow_id = restart_info.get(stage.value) or publish_info.get(stage.value)
        if not workflow_id and status in _LOST_STAGE_STATUSES and latest_attempt:
            workflow_id = latest_attempt(publish_id, stage, status)
        if workflow_id:
            return stage, workflow_id
        # The failure context's stage fences the read: no id for the failed
        # stage means the failed attempt never reached BaaS issue, so there
        # is no current-attempt workflow to display — the other stage's
        # older successful run is exactly the stale publish this repair
        # exists to stop displaying.
        if stage == failed_stage:
            return stage, None
    return (candidates[0], None) if candidates else (None, None)


def progress_read_should_reenqueue(status, workflow_status) -> bool:
    """Whether a progress read on a parked record should re-arm the poll.

    True only while the record still sits in a BaaS wait state whose recorded
    workflow is already terminal: the read returns the pre-heal snapshot and
    the (idempotent, status-gated) poll task advances the record afterwards.
    """
    return (
        status in _PARKED_WAIT_STATUSES
        and workflow_status in _TERMINAL_WORKFLOW_STATUSES
    )


class StageStatusMixin:
    """Stage-from-status helpers, mixed in."""

    def _determine_restart_stage(self, current_status: PublishStatus) -> PublishStage | None:
        """Determine the restart stage based on the current status.

        Args:
            current_status: Current publish record status

        Returns:
            Publish stage (VERIFY/ONLINE), or None if restart is not supported
        """
        # VALIDATING / VALIDATE_PUB: verify environment, restart the bot in the verify environment
        if current_status in (PublishStatus.VALIDATING, PublishStatus.VALIDATE_PUB):
            return PublishStage.VERIFY
        # SUCCESS / ONLINE_PUB: online environment, restart the online bot
        elif current_status in (PublishStatus.SUCCESS, PublishStatus.ONLINE_PUB):
            return PublishStage.ONLINE
        return None

    def _determine_sync_stage(self, current_status: PublishStatus) -> PublishStage | None:
        """Determine the sync stage based on the current status.

        Args:
            current_status: Current publish record status

        Returns:
            Publish stage (VERIFY/ONLINE), or None if sync is not supported
        """
        if current_status == PublishStatus.VALIDATE_PUB:
            return PublishStage.VERIFY
        elif current_status == PublishStatus.ONLINE_PUB:
            return PublishStage.ONLINE
        return None
