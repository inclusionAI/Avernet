"""Dormant bot candidate filtering and scan/decision service.

Exposes:
  ``filter_candidates(session, N, env)`` — Stage-1/2 SQL+in-memory filter.
  ``DormantBotService`` — orchestrates a full scan run with single-signal
      active detection (/alive session check only).

Note: SQLite has no REGEXP, so entity_id digit-check is done in Python,
not in the SQL query.

Single-signal design (2026-06-22, limo):
  OpenAPI invocations land in session records and are reflected in
  alive.last_session_time.  The /alive endpoint is the sole activity
  signal; the openapi-invocation batch call has been removed.
"""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from injector import inject
from sqlalchemy import func

from agentclaw.community.core.bot_dormant.alive_probe import (
    probe_candidates_bounded,
)
from agentclaw.community.core.bot_dormant.baas_client import (
    AliveResult,
    BaasDormantClient,
)
from agentclaw.community.core.bot_dormant.datetime_utils import (
    compute_cooldown_days,
    max_datetime,
    parse_dt,
    utc_now_naive,
)
from agentclaw.community.core.bot_dormant.notify_log import (
    commit_notify_log_idempotent,
    recycle_notification,
)
from agentclaw.community.core.bot_dormant.recycle_service import RecycleBotService
from agentclaw.community.core.bot_dormant.scan_lock import (
    ScanLeaseLostError,
    acquire_dormant_scan_lock,
    assert_scan_lease_held,
    release_dormant_scan_lock,
    run_with_scan_lock_renewal,
)
from agentclaw.community.core.bot_dormant.scan_policy import (
    DEFAULT_INACTIVE_THRESHOLD_DAYS,
    DEFAULT_RECYCLE_GRACE_DAYS,
    DormantScanPolicy,
    DormantScanPolicyService,
    resolve_scan_policy,
)
from agentclaw.community.core.bot_dormant.sqlite_models import (
    DormantCheckAudit,
    DormantNotifyLog,
)
from agentclaw.community.core.common_config import CommonWhiteListService
from agentclaw.community.core.repository.protocols.bot import (
    BotRestartLockRepositoryProtocol,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.env_utils import get_current_env


if TYPE_CHECKING:
    from agentclaw.community.core.bot_dormant.protocols import BotServiceProtocol

# Re-export so existing callers importing from this module continue to work.
from agentclaw.community.core.bot_dormant.candidates import (  # noqa: F401
    Candidate,
    filter_candidates,
    owner_is_protected,
    partition_by_protected_owner,
)


logger = get_logger()
OWNER_PROTECTION_BUSINESS_CODE = "bot_dormant"
OWNER_PROTECTION_PARAM_CODE = "protected_owner_ids"


# ---------------------------------------------------------------------------
# RunSummary
# ---------------------------------------------------------------------------


@dataclass
class RunSummary:
    """Result summary of a single DormantBotService.process_run() call."""

    scanned: int = 0
    warned: int = 0
    recycled: int = 0
    skipped: int = 0
    errors: int = 0


# ---------------------------------------------------------------------------
# DormantBotService
# ---------------------------------------------------------------------------


class DormantBotService:
    """Orchestrates a dormant-bot scan+decision run.

    Dependencies are constructor-injected so the caller (DI module) can
    provide real or mock implementations.

    Activity is judged by a single signal: /alive (check_alive).
    OpenAPI invocations land in session records and are reflected in
    alive.last_session_time (limo, 2026-06-22).

    Args:
        db: DatabasePlugin — a fresh ORM session is opened per process_run call
            via ``db.orm_session()``, so this singleton is safe for long-lived
            cron use without holding a connection between runs.
        baas_client: Async BaaS health-checker client (/alive only).
        bot_service: BotServiceProtocol for stop_bot / update_status calls.
        N: Default dormant threshold (days) if scan_policy omits it.
        M: Default recycle grace period (days) if scan_policy omits it.
        recycle_service: Shared personal Bot recycle operation.
    """

    @inject
    def __init__(
        self,
        db: DatabasePlugin,
        baas_client: BaasDormantClient,
        bot_service: BotServiceProtocol,
        recycle_service: RecycleBotService,
        scan_policy: DormantScanPolicyService,
        common_whitelist_service: CommonWhiteListService,
        scan_lock_repo: BotRestartLockRepositoryProtocol,
        N: int = DEFAULT_INACTIVE_THRESHOLD_DAYS,
        M: int = DEFAULT_RECYCLE_GRACE_DAYS,
        dry_run: bool | None = None,
        action_link_pattern: str = "",
    ) -> None:
        """Construct DormantBotService.

        dry_run None → reads dynamic DormantScanPolicyService. action_link_pattern
        is the bot-detail link template (DormantNotifyConfig); "" ⇒ no link.
        """
        self._db = db
        self._baas_client = baas_client
        self._bot_service = bot_service
        self._default_N = N
        self._default_M = M
        self._N = N
        self._M = M
        self._recycle_service = recycle_service
        self._dry_run_override = dry_run
        self._scan_policy = scan_policy
        self._common_whitelist_service = common_whitelist_service
        self._scan_lock_repo = scan_lock_repo
        self._action_link_pattern = action_link_pattern

    # ------------------------------------------------------------------
    # Environment & distributed lock helpers
    # ------------------------------------------------------------------

    def is_dry_run(self) -> bool:
        """Return the active dry-run flag from dynamic scan_policy."""
        if self._dry_run_override is not None:
            return self._dry_run_override
        return self._scan_policy.dry_run()

    def acquire_scan_lock(
        self, holder: str = "dormant_scan:manual"
    ) -> tuple[str, str] | None:
        """Acquire the shared database-backed scan lock for the current environment.

        Returns ``(env, lock_token)`` on success, or ``None`` if another scan
        already holds the lock.
        """
        env = get_current_env()
        token = acquire_dormant_scan_lock(self._scan_lock_repo, env, holder)
        if token is None:
            return None
        return (env, token)

    def release_scan_lock(self, env: str, lock_token: str) -> None:
        """Release a previously acquired scan lock."""
        try:
            release_dormant_scan_lock(self._scan_lock_repo, env, lock_token)
        except Exception as exc:
            logger.warning(
                "[DormantBotService] release_scan_lock failed env=%s error=%s",
                env,
                exc,
            )

    async def process_run_with_lock(
        self,
        *,
        env: str,
        lock_token: str,
        dry_run: bool,
        run_id: str | None = None,
    ) -> RunSummary:
        """Run process_run while renewing and then releasing the scan lock."""
        return await run_with_scan_lock_renewal(
            self._scan_lock_repo,
            env,
            lock_token,
            lambda: self.process_run(dry_run=dry_run, run_id=run_id),
        )

    def record_manual_recycle_error(
        self,
        *,
        run_id: str,
        bot_id: str,
        owner_id: str,
        error_msg: str,
    ) -> None:
        """Persist an error audit row for a failed manual ops recycle."""
        with self._db.orm_session() as err_session:
            self._write_audit(
                err_session,
                run_id=run_id,
                bot_id=bot_id,
                owner_id=owner_id,
                check_result="error",
                action_taken="skipped",
                days_inactive=None,
                dry_run=False,
                error_msg=error_msg[:512],
                source="manual_ops",
            )

    def record_manual_recycle(
        self,
        *,
        run_id: str,
        bot_id: str,
        owner_id: str,
        dry_run: bool,
        validate_dry_run: Callable[[dict], None],
    ) -> None:
        """Validate (when dry_run), enqueue recycle notify, and write manual_ops audit."""
        with self._db.orm_session() as session:
            env = get_current_env()
            bot = (
                session.query(BotModel)
                .filter(
                    BotModel.bot_id == bot_id,
                    BotModel.owner_id == owner_id,
                    BotModel.is_delete == 0,
                    BotModel.env == env,
                )
                .order_by(BotModel.gmt_modified.desc(), BotModel.id.desc())
                .first()
            )
            if bot is None:
                logger.warning(
                    "[dormant.ops.recycle_one] event=missing_bot run_id=%s "
                    "bot_id=%s owner_id=%s",
                    run_id,
                    bot_id,
                    owner_id,
                )
                raise ValueError(f"bot not found: bot_id={bot_id} owner_id={owner_id}")

            # Real submissions have already passed shared admission. Dry-run
            # keeps the old preview validation and has no lifecycle side effects.
            if dry_run:
                status = getattr(bot, "status", None)
                bot_type = getattr(bot, "bot_type", None)
                if status != "ACTIVE":
                    logger.warning(
                        "[dormant.ops.recycle_one] event=invalid_status run_id=%s "
                        "bot_id=%s owner_id=%s status=%s",
                        run_id,
                        bot_id,
                        owner_id,
                        status,
                    )
                    raise ValueError(
                        f"only ACTIVE bot can be manually recycled, current: {status}"
                    )
                if bot_type != "personal":
                    logger.warning(
                        "[dormant.ops.recycle_one] event=invalid_bot_type run_id=%s "
                        "bot_id=%s owner_id=%s bot_type=%s",
                        run_id,
                        bot_id,
                        owner_id,
                        bot_type,
                    )
                    raise ValueError(
                        f"only personal bot can be manually recycled, current: {bot_type}"
                    )
                validate_dry_run(bot.to_dict())

            now = utc_now_naive()
            gmt_create = getattr(bot, "gmt_create", None) or now
            candidate = Candidate(
                bot_id=bot.bot_id,
                entity_id=bot.entity_id,
                owner_id=bot.owner_id,
                bot_name=bot.bot_name,
                gmt_create=gmt_create,
            )
            self._enqueue_recycle(
                session, candidate, 0, dry_run, now=now,
            )
            self._write_audit(
                session,
                run_id=run_id,
                bot_id=bot_id,
                owner_id=owner_id,
                check_result="inactive",
                action_taken="recycled",
                days_inactive=None,
                dry_run=dry_run,
                source="manual_ops",
                now=now,
            )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _write_audit(
        self,
        session,
        *,
        run_id: str,
        bot_id: str,
        check_result: str,
        action_taken: str,
        owner_id: str | None = None,
        days_inactive: int | None = None,
        dry_run: bool = False,
        error_msg: str | None = None,
        source: str = "dormant_bot_service",
        commit: bool = True,
        now: datetime | None = None,
    ) -> None:
        row = DormantCheckAudit(
            run_id=run_id,
            bot_id=bot_id,
            owner_id=owner_id,
            check_result=check_result,
            action_taken=action_taken,
            days_inactive=days_inactive,
            source=source,
            error_msg=error_msg,
            dry_run=1 if dry_run else 0,
            gmt_create=now or utc_now_naive(),
        )
        session.add(row)
        if commit:
            session.commit()
        else:
            session.flush()
        logger.info(
            "[dormant.run=%s] event=%s audit_id=%s bot_id=%s "
            "owner_id=%s check_result=%s action_taken=%s source=%s dry_run=%s",
            run_id,
            "audit_written" if commit else "audit_staged",
            row.id,
            bot_id,
            owner_id,
            check_result,
            action_taken,
            source,
            dry_run,
        )

    def _first_warn_dt(
        self,
        session,
        *,
        bot_id: str,
        owner_id: str,
        last_active: datetime,
        gate_effective_from: datetime,
    ) -> datetime | None:
        """Return the earliest delivered warn gmt_create for this bot in the
        current governance segment.

        Filters:
        - notify_type='warn' — only warn notifications count
        - notify_source='internal_scan' — internal scan only
        - dry_run=0 — real notifications only
        - send_status='sent' — must be actually delivered (not pending/failed/cancelled)
        - gmt_create > last_active — user return resets the governance segment
        - gmt_create >= gate_effective_from — ignore pre-rollout historical rows
        """
        return (
            session.query(func.min(DormantNotifyLog.gmt_create))
            .filter(
                DormantNotifyLog.bot_id == bot_id,
                DormantNotifyLog.owner_id == owner_id,
                DormantNotifyLog.notify_type == "warn",
                DormantNotifyLog.notify_source == "internal_scan",
                DormantNotifyLog.dry_run == 0,
                DormantNotifyLog.send_status == "sent",
                DormantNotifyLog.gmt_create > last_active,
                DormantNotifyLog.gmt_create >= gate_effective_from,
            )
            .scalar()
        )

    def _enqueue_warn(
        self,
        session,
        candidate: Candidate,
        days_inactive: int,
        cooldown_days: int,
        dry_run: bool,
        *,
        grace_days: int | None = None,
        now: datetime | None = None,
    ) -> None:
        """Insert a DormantNotifyLog row with notify_type='warn' and status='pending'.

        When a warn is enqueued, any older pending warn rows for the same
        ``(bot_id, owner_id)`` are collapsed to ``cancelled`` (reason:
        ``superseded``) so each Bot has at most one pending warn. Dry-run scans
        only collapse prior ``dry_run=1`` rows and never cancel real rows.
        """
        from agentclaw.community.core.bot_dormant.templates import render_warn

        effective_now = now or utc_now_naive()
        effective_m = self._default_M if grace_days is None else grace_days
        dt_str = effective_now.strftime("%Y%m%d")
        content = render_warn(
            bot_name=candidate.bot_name or candidate.bot_id,
            days_inactive=days_inactive,
            cooldown_days=cooldown_days,
            M=effective_m,
            bot_id=candidate.bot_id,
            action_link_pattern=self._action_link_pattern,
        )
        log_row = DormantNotifyLog(
            bot_id=candidate.bot_id,
            owner_id=candidate.owner_id,
            entity_id=candidate.entity_id,
            notify_type="warn",
            notify_target=candidate.owner_id,
            notify_source="internal_scan",
            content=content,
            dt=dt_str,
            send_status="pending",
            dry_run=1 if dry_run else 0,
            gmt_create=effective_now,
        )
        log_row, created = commit_notify_log_idempotent(session, log_row)

        if log_row is not None:
            superseded_q = session.query(DormantNotifyLog).filter(
                DormantNotifyLog.bot_id == candidate.bot_id,
                DormantNotifyLog.owner_id == candidate.owner_id,
                DormantNotifyLog.notify_type == "warn",
                DormantNotifyLog.send_status == "pending",
                DormantNotifyLog.id != log_row.id,
            )
            if dry_run:
                superseded_q = superseded_q.filter(DormantNotifyLog.dry_run == 1)
            superseded_rows = superseded_q.all()
            if superseded_rows:
                for old_row in superseded_rows:
                    old_row.send_status = "cancelled"
                    old_row.error_msg = "superseded by newer warn"
                session.commit()

        logger.info(
            "[dormant.enqueue] event=%s notify_log_id=%s "
            "notify_type=warn notify_source=internal_scan "
            "bot_id=%s owner_id=%s days=%d cooldown=%d dry_run=%s",
            "notify_enqueued" if created else "notify_already_exists",
            log_row.id if log_row is not None else None,
            candidate.bot_id,
            candidate.owner_id,
            days_inactive,
            cooldown_days,
            dry_run,
        )

    def _enqueue_recycle(
        self,
        session,
        candidate: Candidate,
        days_inactive: int,
        dry_run: bool,
        *,
        now: datetime | None = None,
    ) -> None:
        """Insert a DormantNotifyLog row with notify_type='recycle' and status='pending'."""
        log_row = recycle_notification(
            bot_id=candidate.bot_id,
            owner_id=candidate.owner_id,
            bot_name=candidate.bot_name,
            action_link_pattern=self._action_link_pattern,
            dry_run=dry_run,
            now=now or utc_now_naive(),
        )
        log_row, created = commit_notify_log_idempotent(session, log_row)
        logger.info(
            "[dormant.enqueue] event=%s notify_log_id=%s "
            "notify_type=recycle notify_source=internal_scan "
            "bot_id=%s owner_id=%s days=%d dry_run=%s",
            "notify_enqueued" if created else "notify_already_exists",
            log_row.id if log_row is not None else None,
            candidate.bot_id,
            candidate.owner_id,
            days_inactive,
            dry_run,
        )

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    async def process_run(
        self, dry_run: bool, run_id: str | None = None,
    ) -> RunSummary:
        """Run a full dormant-bot scan+decision cycle.

        Opens a fresh ORM session for the duration of this run; the session is
        closed (and the connection returned to the pool) before returning, making
        the service safe for long-lived cron use.
        """
        with self._db.orm_session() as session:
            return await self._process_run_inner(session, dry_run, run_id=run_id)

    async def _process_run_inner(
        self, session, dry_run: bool, run_id: str | None = None,
    ) -> RunSummary:
        """Inner implementation of process_run with an already-open session."""
        if run_id is None:
            run_id = str(uuid.uuid4())
        summary = RunSummary()
        policy = resolve_scan_policy(
            self._scan_policy,
            default_inactive_threshold_days=self._default_N,
            default_recycle_grace_days=self._default_M,
        )
        env = get_current_env()
        protected_owner_ids = self._common_whitelist_service.get_owner_ids(
            business_code=OWNER_PROTECTION_BUSINESS_CODE,
            param_code=OWNER_PROTECTION_PARAM_CODE,
            env=env,
        )
        logger.info(
            "[dormant.run=%s] event=protected_owners_loaded env=%s owner_count=%d",
            run_id,
            env,
            len(protected_owner_ids),
        )

        logger.info(
            "[dormant.run=%s] event=run_start dry_run=%s N=%d M=%d "
            "alive_check_concurrency=%d gate_effective_from=%s",
            run_id,
            dry_run,
            policy.inactive_threshold_days,
            policy.recycle_grace_days,
            policy.alive_check_concurrency,
            policy.gate_effective_from.isoformat()
            if policy.gate_effective_from is not None
            else None,
        )

        # Step 1: gather candidates
        candidates = filter_candidates(session, policy.inactive_threshold_days, env)
        protected_candidates, candidates = partition_by_protected_owner(
            candidates, protected_owner_ids
        )
        teclaw_candidates: list[Candidate] = []
        managed_candidates: list[Candidate] = []
        for candidate in candidates:
            target = (
                teclaw_candidates
                if self._bot_service.is_teclaw_bot(candidate.active_engine)
                else managed_candidates
            )
            target.append(candidate)
        candidates = managed_candidates
        summary.scanned = len(candidates)
        logger.info(
            "[dormant.run=%s] event=protected_owners_filtered skipped=%d sample=%s",
            run_id,
            len(protected_candidates),
            [f"{c.bot_id}@{c.owner_id}" for c in protected_candidates[:5]],
        )
        logger.info(
            "[dormant.run=%s] event=teclaw_candidates_filtered skipped=%d sample=%s",
            run_id,
            len(teclaw_candidates),
            [f"{c.bot_id}@{c.owner_id}" for c in teclaw_candidates[:5]],
        )

        sample_ids = [f"{c.bot_id}@{c.owner_id}" for c in candidates[:5]]
        logger.info(
            "[dormant.run=%s] event=candidates_filtered scanned=%d sample=%s",
            run_id,
            len(candidates),
            sample_ids,
        )

        if not candidates:
            logger.info(
                "[dormant.run=%s] event=internal_loop_skipped reason=no_candidates",
                run_id,
            )

        now = utc_now_naive()
        window_minutes = policy.inactive_threshold_days * 1440

        # Step 2: per-candidate decision via bounded concurrent /alive probes.
        # Only check_alive network I/O is concurrent; all session reads/writes
        # run serially on the event-loop thread via _on_probe_result/_on_probe_error.
        def _on_probe_result(candidate: Candidate, alive: AliveResult) -> None:
            try:
                self._apply_candidate_decision(
                    session,
                    candidate,
                    alive,
                    now,
                    run_id,
                    dry_run,
                    summary,
                    policy=policy,
                )
            except ScanLeaseLostError:
                raise
            except Exception as exc:
                self._record_candidate_error(
                    session,
                    candidate,
                    exc,
                    now=now,
                    run_id=run_id,
                    dry_run=dry_run,
                    summary=summary,
                )

        def _on_probe_error(candidate: Candidate, exc: Exception) -> None:
            self._record_candidate_error(
                session,
                candidate,
                exc,
                now=now,
                run_id=run_id,
                dry_run=dry_run,
                summary=summary,
            )

        try:
            await probe_candidates_bounded(
                candidates,
                concurrency=policy.alive_check_concurrency,
                probe=lambda c: self._baas_client.check_alive(
                    bot_id=c.bot_id,
                    entity_id=c.entity_id,
                    minutes=window_minutes,
                    env=env,
                ),
                on_result=_on_probe_result,
                on_error=_on_probe_error,
                assert_lease=assert_scan_lease_held,
            )
        except ScanLeaseLostError:
            session.rollback()
            logger.warning(
                "[dormant.run=%s] event=run_aborted reason=scan_lease_lost",
                run_id,
            )
            raise
        except asyncio.CancelledError:
            session.rollback()
            logger.warning(
                "[dormant.run=%s] event=run_aborted reason=cancelled",
                run_id,
            )
            raise

        logger.info(
            "[dormant.run=%s] event=run_end dry_run=%s "
            "scanned=%d warned=%d recycled=%d skipped=%d errors=%d",
            run_id,
            dry_run,
            summary.scanned,
            summary.warned,
            summary.recycled,
            summary.skipped,
            summary.errors,
        )
        return summary

    def _record_candidate_error(
        self,
        session,
        c: Candidate,
        exc: Exception,
        *,
        now: datetime,
        run_id: str,
        dry_run: bool,
        summary: RunSummary,
    ) -> None:
        """Roll back the current session, bump errors, and write an error audit row."""
        session.rollback()
        summary.errors += 1
        logger.error(
            "[DormantBotService.process_run] candidate failed "
            "run_id=%s bot_id=%s — continuing with next",
            run_id,
            c.bot_id,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        try:
            self._write_audit(
                session,
                run_id=run_id,
                bot_id=c.bot_id,
                owner_id=c.owner_id,
                check_result="error",
                action_taken="skipped",
                dry_run=dry_run,
                error_msg=str(exc)[:512],
                now=now,
            )
        except Exception:
            try:
                session.rollback()
            except Exception:
                pass
            logger.exception(
                "[DormantBotService.process_run] audit write failed "
                "run_id=%s bot_id=%s",
                run_id,
                c.bot_id,
            )

    def _apply_candidate_decision(
        self,
        session,
        c: Candidate,
        alive: AliveResult,
        now: datetime,
        run_id: str,
        dry_run: bool,
        summary: RunSummary,
        *,
        policy: DormantScanPolicy,
    ) -> None:
        """Decide and act on a single candidate after /alive probing."""
        logger.info(
            "[dormant.run=%s] event=alive_check bot_id=%s owner_id=%s "
            "alive_result=%s last_session_time=%s",
            run_id,
            c.bot_id,
            c.owner_id,
            alive.result,
            alive.last_session_time,
        )

        # Branch B1: unknown (or any unexpected value) → skip.
        if alive.result not in ("true", "false"):
            if alive.result != "unknown":
                logger.warning(
                    "[DormantBotService] Unexpected alive.result=%r for bot_id=%s"
                    " — treating as unknown, skipping",
                    alive.result,
                    c.bot_id,
                )
            error_msg = None
            if alive.error_type:
                error_msg = f"check_alive exhausted: {alive.error_type}"
            self._write_audit(
                session,
                run_id=run_id,
                bot_id=c.bot_id,
                owner_id=c.owner_id,
                check_result="unknown",
                action_taken="skipped",
                dry_run=dry_run,
                error_msg=error_msg,
                now=now,
            )
            summary.skipped += 1
            return

        # Branch B3: alive → active
        if alive.result == "true":
            self._write_audit(
                session,
                run_id=run_id,
                bot_id=c.bot_id,
                owner_id=c.owner_id,
                check_result="active",
                action_taken="none",
                dry_run=dry_run,
                now=now,
            )
            return

        # alive.result == 'false' — compute days_inactive
        last_session_dt = parse_dt(alive.last_session_time)
        last_active = max_datetime(last_session_dt, c.gmt_create)
        if last_active is None:
            last_active = c.gmt_create
        days_inactive = (now - last_active).days

        if days_inactive < policy.inactive_threshold_days:
            self._write_audit(
                session,
                run_id=run_id,
                bot_id=c.bot_id,
                owner_id=c.owner_id,
                check_result="active",
                action_taken="none",
                days_inactive=days_inactive,
                dry_run=dry_run,
                now=now,
            )
            return

        # days_inactive >= N → check delivered warn gate
        if policy.gate_effective_from is None:
            logger.warning(
                "[dormant.run=%s] event=gate_missing_fail_safe bot_id=%s owner_id=%s "
                "— gate_effective_from is unset/invalid; skipping auto-recycle, enqueuing warn",
                run_id,
                c.bot_id,
                c.owner_id,
            )
            first_warn_dt = None
        else:
            first_warn_dt = self._first_warn_dt(
                session,
                bot_id=c.bot_id,
                owner_id=c.owner_id,
                last_active=last_active,
                gate_effective_from=policy.gate_effective_from,
            )

        cooldown_days = compute_cooldown_days(now, first_warn_dt)
        if first_warn_dt is None or cooldown_days < policy.recycle_grace_days:
            assert_scan_lease_held()
            self._enqueue_warn(
                session,
                c,
                days_inactive,
                cooldown_days,
                dry_run,
                grace_days=policy.recycle_grace_days,
                now=now,
            )
            self._write_audit(
                session,
                run_id=run_id,
                bot_id=c.bot_id,
                owner_id=c.owner_id,
                check_result="inactive",
                action_taken="warn_enqueued",
                days_inactive=days_inactive,
                dry_run=dry_run,
                now=now,
            )
            summary.warned += 1
            return

        # cooldown_days >= M → recycle via unified submit() path
        if dry_run:
            logger.info(
                "[DormantBotService] dry_run=True, skipping recycle for bot_id=%s",
                c.bot_id,
            )
            self._enqueue_recycle(session, c, days_inactive, dry_run=True, now=now)
            self._write_audit(
                session,
                run_id=run_id,
                bot_id=c.bot_id,
                owner_id=c.owner_id,
                check_result="inactive",
                action_taken="recycled",
                days_inactive=days_inactive,
                dry_run=True,
                now=now,
            )
            summary.recycled += 1
            return

        assert_scan_lease_held()
        result = self._recycle_service.submit(
            bot_id=c.bot_id,
            owner_id=c.owner_id,
            request_id=run_id,
            source="dormant_bot_service",
            reason=f"dormant_scan_inactive_{days_inactive}d",
            days_inactive=days_inactive,
        )
        if result.get("operation_id") is not None:
            if result.get("phase") == "FAILED":
                err_parts = [
                    str(part)
                    for part in (result.get("error_code"), result.get("message"))
                    if part
                ]
                error_msg = (
                    ": ".join(err_parts)
                    if err_parts
                    else f"async recycle failed: operation_id={result['operation_id']}"
                )
                self._write_audit(
                    session,
                    run_id=run_id,
                    bot_id=c.bot_id,
                    owner_id=c.owner_id,
                    check_result="error",
                    action_taken="skipped",
                    days_inactive=days_inactive,
                    dry_run=False,
                    error_msg=error_msg[:512],
                    now=now,
                )
                summary.errors += 1
                return
            # Async path: RecycleRepository.finish() writes recycle notification
            # and final 'recycled' audit in the completion transaction.
            self._write_audit(
                session,
                run_id=run_id,
                bot_id=c.bot_id,
                owner_id=c.owner_id,
                check_result="inactive",
                action_taken="recycle_submitted",
                days_inactive=days_inactive,
                dry_run=False,
                now=now,
            )
            summary.recycled += 1
            return

        if result.get("changed"):
            # Sync path succeeded: enqueue recycle notification AFTER recycle.
            self._enqueue_recycle(session, c, days_inactive, dry_run=False, now=now)
            self._write_audit(
                session,
                run_id=run_id,
                bot_id=c.bot_id,
                owner_id=c.owner_id,
                check_result="inactive",
                action_taken="recycled",
                days_inactive=days_inactive,
                dry_run=False,
                now=now,
            )
            summary.recycled += 1
            return

        self._write_audit(
            session,
            run_id=run_id,
            bot_id=c.bot_id,
            owner_id=c.owner_id,
            check_result="inactive",
            action_taken="skipped",
            days_inactive=days_inactive,
            dry_run=False,
            now=now,
        )
        summary.skipped += 1
