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
    write_audit_async: Callable[..., None] | None = None,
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

    ``activate()`` only dispatches a background thread, so the audit must
    follow the *terminal* result rather than the dispatch: the returned
    ``changed`` flag decides whether this was a real transition, and
    ``write_audit_async`` (a fresh-session writer supplied by the scan service)
    is invoked from the activation completion callback with the final status
    and any async error summary.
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

    def _on_complete(result, error: str | None) -> None:
        """Audit the real terminal outcome reported by ActivateBotService."""
        status = getattr(result, "status", None)
        if error is None and status == "ACTIVE":
            action_taken = "auto_reactivate_triggered"
            error_msg = None
        else:
            action_taken = "auto_reactivate_failed"
            error_msg = error or f"unexpected terminal status: {status}"
        logger.info(
            "[dormant.run=%s] event=%s bot_id=%s owner_id=%s "
            "terminal_status=%s error=%s",
            run_id, action_taken, candidate.bot_id, candidate.owner_id,
            status, error_msg,
        )
        try:
            if write_audit_async is not None:
                write_audit_async(
                    bot_id=candidate.bot_id,
                    owner_id=candidate.owner_id,
                    action_taken=action_taken,
                    error_msg=error_msg,
                )
            else:
                write_audit(
                    session,
                    run_id=run_id,
                    bot_id=candidate.bot_id,
                    owner_id=candidate.owner_id,
                    check_result="auto_reactivate",
                    action_taken=action_taken,
                    dry_run=False,
                    error_msg=error_msg,
                    source="auto_reactivate",
                )
        except Exception:
            logger.exception(
                "[dormant.run=%s] event=auto_reactivate_audit_failed "
                "bot_id=%s owner_id=%s",
                run_id, candidate.bot_id, candidate.owner_id,
            )

    try:
        result = activate_service.activate(
            bot_id=candidate.bot_id,
            owner_id=candidate.owner_id,
            on_complete=_on_complete,
        )
    except Exception as exc:
        # Synchronous dispatch failure (bot missing, invalid state, claim lost,
        # thread start failure): the background callback will never fire.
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
        return

    if not getattr(result, "changed", False):
        # Idempotent no-op (bot already ACTIVE/REACTIVATING, or another run
        # holds the activation claim): record skipped/noop instead of
        # claiming a trigger that never happened.
        logger.info(
            "[dormant.run=%s] event=auto_reactivate_skipped "
            "reason=noop_status=%s bot_id=%s owner_id=%s",
            run_id, getattr(result, "status", None),
            candidate.bot_id, candidate.owner_id,
        )
        try:
            write_audit(
                session,
                run_id=run_id,
                bot_id=candidate.bot_id,
                owner_id=candidate.owner_id,
                check_result="auto_reactivate",
                action_taken="auto_reactivate_skipped",
                dry_run=False,
                source="auto_reactivate",
            )
        except Exception:
            logger.exception(
                "[dormant.run=%s] event=auto_reactivate_audit_failed "
                "bot_id=%s owner_id=%s",
                run_id, candidate.bot_id, candidate.owner_id,
            )
        return

    logger.info(
        "[dormant.run=%s] event=auto_reactivate_dispatched "
        "bot_id=%s owner_id=%s",
        run_id, candidate.bot_id, candidate.owner_id,
    )
