"""Auto-reactivation orchestration after a successful dormant recycle.

Kept out of ``service.py`` so the scan/decision service stays focused on the
criteria itself and the new reactivation concern (policy + whitelist + activate
call + failure isolation) has a single home.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from agentclaw.community.core.bot_dormant.candidates import Candidate
from agentclaw.community.log import get_logger


if TYPE_CHECKING:
    from agentclaw.community.core.bot_dormant.activate_service import (
        ActivateBotService,
    )
    from agentclaw.community.core.bot_dormant.auto_reactivate_policy import (
        AutoReactivatePolicyService,
    )
    from agentclaw.community.core.bot_dormant.auto_reactivate_whitelist import (
        AutoReactivateWhitelistService,
    )


logger = get_logger()


def try_auto_reactivate(
    session,
    candidate: Candidate,
    run_id: str,
    dry_run: bool,
    *,
    policy: "AutoReactivatePolicyService | None",
    whitelist: "AutoReactivateWhitelistService | None",
    activate_service: "ActivateBotService | None",
    write_audit: Callable[..., None],
) -> None:
    """Attempt auto-reactivation after a successful recycle.

    Guards, in order:
      1. scan-level ``dry_run`` — preview runs never reactivate
      2. auto-reactivate policy exists and ``auto_reactivate_enabled`` is True
      3. the policy's own ``dry_run`` is False — operator preview mode skips
         the activation call entirely
      4. the bot is on the auto-reactivate whitelist
      5. ``activate_service`` is wired by DI

    Failures are logged and audited independently; they never raise into the
    recycle path so a reactivation error cannot roll back a completed recycle.
    """
    if dry_run:
        return

    if policy is None:
        return

    if not policy.auto_reactivate_enabled():
        return

    if policy.dry_run():
        logger.info(
            "[dormant.run=%s] event=auto_reactivate_skipped "
            "reason=policy_dry_run bot_id=%s owner_id=%s",
            run_id, candidate.bot_id, candidate.owner_id,
        )
        return

    if whitelist is None:
        return

    if not whitelist.is_enabled(
        bot_id=candidate.bot_id, owner_id=candidate.owner_id
    ):
        return

    if activate_service is None:
        logger.warning(
            "[dormant.run=%s] event=auto_reactivate_skipped "
            "reason=activate_service_not_wired "
            "bot_id=%s owner_id=%s",
            run_id, candidate.bot_id, candidate.owner_id,
        )
        return

    try:
        activate_service.activate(
            bot_id=candidate.bot_id,
            owner_id=candidate.owner_id,
        )
        write_audit(
            session,
            run_id=run_id,
            bot_id=candidate.bot_id,
            owner_id=candidate.owner_id,
            check_result="auto_reactivate",
            action_taken="auto_reactivate_triggered",
            dry_run=False,
            source="auto_reactivate",
        )
    except Exception as exc:
        # Auto-reactivate failure must never block or roll back the recycle —
        # log and audit independently.
        logger.exception(
            "[dormant.run=%s] event=auto_reactivate_failed "
            "bot_id=%s owner_id=%s",
            run_id, candidate.bot_id, candidate.owner_id,
        )
        try:
            write_audit(
                session,
                run_id=run_id,
                bot_id=candidate.bot_id,
                owner_id=candidate.owner_id,
                check_result="auto_reactivate",
                action_taken="auto_reactivate_failed",
                dry_run=False,
                error_msg=str(exc)[:512],
                source="auto_reactivate",
            )
        except Exception:
            logger.exception(
                "[dormant.run=%s] event=auto_reactivate_audit_failed "
                "bot_id=%s owner_id=%s",
                run_id, candidate.bot_id, candidate.owner_id,
            )
