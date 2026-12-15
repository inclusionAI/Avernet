"""Durable publish task handlers.

The backend-driven stage advances become persisted, idempotent, self-chaining
``TaskQueueService`` tasks instead of fire-and-forget ``asyncio.create_task``, so
a pod restart mid-build/mid-release resumes instead of stranding the record.

The user-driven ``process`` (or a retry) moves the status forward synchronously
before enqueuing — DRAFT→BUILDING and VALIDATING→ONLINE_PUB — under the optimistic
lock, so a concurrent double-submit loses the CAS and only one task is ever
enqueued. Each task then owns only the remainder, keyed off the record's own
status (the transitions are optimistic-locked and atomic), so a re-run is a
status-guarded checkpoint:

* ``verify_flow``  — build (BUILDING→BUILT) then verify release
  (BUILT→VALIDATE_PUB); a BUILDING crash simply rebuilds. On success enqueues the
  poll.
* ``online_release`` — runs the online release *within* ONLINE_PUB (no self-
  advance); the ledger-driven ``is_current_online_deployment`` gate keeps a
  re-run from creating a second bot. On success enqueues the poll.
* ``progress_poll`` — drives the BaaS-publish wait to terminal (VALIDATE_PUB→
  VALIDATING, ONLINE_PUB→SUCCESS) by reusing ``advance_publish_progress``;
  reschedules until the record leaves the ``*_PUB`` state.
* ``restart_poll`` — the same job for a restart, which has no status transition
  of its own to key on; its wait state is ``ext.restart.restarting`` and it
  reuses ``sync_restart_progress``. Enqueued by ``restart`` on a successful
  submit.

The create sub-step's rare "crash between BaaS create and status/ext persist"
window re-creates a bot (the accepted Option-C orphan) — bounded because the
verify create's BUILT→VALIDATE_PUB transition is atomic with the ext write, and
the online create's ``ext.publish.online`` marker is written with the status, so
any re-run at or past that point skips the create.

Failure semantics: a phase that does not reach its expected status (and a missing
publish record) returns ``Fail`` so the task row lands terminally FAILED with the
error in ``last_error`` — mirroring the domain failure the phase already recorded
on the publish record — instead of a semantically dishonest SUCCEEDED. Domain
retry stays user-driven (``retry()`` enqueues a fresh task); the worker never
re-runs a failed stage on its own.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Callable, Optional

from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
from agentclaw.community.core.task_queue.services.task_queue_service import (
    TaskQueueService,
)
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    DraftRestoreRetryableError,
)
from agentclaw.community.core.task_queue.types import (
    Complete,
    Fail,
    Reschedule,
    Retry,
    TaskOutcome,
)
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.log import get_logger

if TYPE_CHECKING:
    from agentclaw.community.core.bot_knowledge.protocols import BotKnowledgePublicationSelectionProtocol
    from agentclaw.community.core.service_bot.services.publish_approval_service import (
        PublishApprovalService,
    )
    from agentclaw.community.core.service_bot.services.publish_flow_service import (
        PublishFlowService,
    )

logger = get_logger()

VERIFY_FLOW_TASK = "service_bot.publish.verify_flow"
ONLINE_RELEASE_TASK = "service_bot.publish.online_release"
PROGRESS_POLL_TASK = "service_bot.publish.progress_poll"
DRAFT_RESTORE_TASK = "service_bot.publish.draft_restore"
RESTART_TASK = "service_bot.publish.restart"
RESTART_POLL_TASK = "service_bot.publish.restart_poll"
DESTROY_TASK = "service_bot.publish.destroy"
EVAL_TEARDOWN_TASK = "service_bot.publish.eval_teardown"
APPROVAL_TRIGGER_TASK = "service_bot.publish.approval_trigger"

# Give-up horizons (DB-enforced). Build+release can be slow; the poll waits on the
# BaaS workflow, matching the devices poll deadline.
_STAGE_TASK_DEADLINE_SECONDS = 3600
_POLL_TASK_DEADLINE_SECONDS = 86400
_POLL_DELAY_SECONDS = 8.0
# The restart poll waits on a BaaS deploy workflow just like the publish poll, so
# it shares its cadence and give-up horizon.
_RESTART_POLL_DELAY_SECONDS = 8.0
_RESTART_POLL_TASK_DEADLINE_SECONDS = 86400
_DRAFT_RESTORE_POLL_DELAY_SECONDS = 2.0
# The operation itself expires at 30 minutes. Keep the queue alive one extra
# minute so a final handler run can persist operation=FAILED before the task
# queue retires the row at its own deadline.
_DRAFT_RESTORE_DEADLINE_SECONDS = 1860

# Eval environments are ephemeral: this is the TTL safety-net horizon after which
# an orphaned eval bot (its quality task never reached to_env_released) is torn
# down. The teardown task's give-up deadline must outlast the delay plus an
# execution window, or the row would be retired before it ever becomes eligible.
_EVAL_TEARDOWN_TTL_SECONDS = 86400
_EVAL_TEARDOWN_DEADLINE_SECONDS = (
    _EVAL_TEARDOWN_TTL_SECONDS + _STAGE_TASK_DEADLINE_SECONDS
)

# Readiness-gated eval teardown (``ttl_seconds`` counted from container ready).
# The safety net polls the BaaS publish workflow until it reports SUCCESS and
# only then arms the TTL, so a slow deployment no longer eats into the usable
# window. A deployment that never becomes ready is still reaped: the handler
# gives up watching after this much deployment grace (never less than the TTL
# the caller asked for) and destroys whatever exists.
_EVAL_READY_POLL_SECONDS = 60.0
_EVAL_READY_MAX_WAIT_SECONDS = 3600
# BaaS terminal statuses that mean "no ready container is coming"; the safety
# net cleans up whatever was created instead of watching out the grace window.
_EVAL_READY_FAILED_STATUSES = frozenset({"FAILED", "REJECTED", "REVOKED"})

# States still waiting on a BaaS publish → the poll keeps driving them.
_POLL_ACTIVE_STATES = {PublishStatus.VALIDATE_PUB, PublishStatus.ONLINE_PUB}


def _require_int(payload: Optional[dict], key: str) -> int:
    if not isinstance(payload, dict) or key not in payload:
        raise ValueError(f"missing required field: {key}")
    value = payload[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"field {key} must be int")
    return value


def _require_str(payload: Optional[dict], key: str) -> str:
    if not isinstance(payload, dict) or key not in payload:
        raise ValueError(f"missing required field: {key}")
    value = payload[key]
    if not isinstance(value, str):
        raise ValueError(f"field {key} must be str")
    return value


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(value: object) -> Optional[datetime]:
    """Parse a checkpoint timestamp; a malformed value restarts the watch."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def build_stage_payload(*, publish_id: int, operator: str) -> dict:
    return {"publish_id": publish_id, "operator": operator}


def build_poll_payload(*, publish_id: int) -> dict:
    return {"publish_id": publish_id}


def enqueue_verify_flow(
    task_queue_service: TaskQueueService, *, publish_id: int, operator: str
) -> None:
    task_queue_service.enqueue(
        VERIFY_FLOW_TASK,
        build_stage_payload(publish_id=publish_id, operator=operator),
        deadline_seconds=_STAGE_TASK_DEADLINE_SECONDS,
    )


def enqueue_online_release(
    task_queue_service: TaskQueueService, *, publish_id: int, operator: str
) -> None:
    task_queue_service.enqueue(
        ONLINE_RELEASE_TASK,
        build_stage_payload(publish_id=publish_id, operator=operator),
        deadline_seconds=_STAGE_TASK_DEADLINE_SECONDS,
    )


def enqueue_progress_poll(
    task_queue_service: TaskQueueService, *, publish_id: int
) -> None:
    task_queue_service.enqueue(
        PROGRESS_POLL_TASK,
        build_poll_payload(publish_id=publish_id),
        deadline_seconds=_POLL_TASK_DEADLINE_SECONDS,
    )


def enqueue_restart_poll(
    task_queue_service: TaskQueueService, *, publish_id: int
) -> None:
    task_queue_service.enqueue(
        RESTART_POLL_TASK,
        build_poll_payload(publish_id=publish_id),
        deadline_seconds=_RESTART_POLL_TASK_DEADLINE_SECONDS,
    )


def enqueue_draft_restore(
    task_queue_service: TaskQueueService,
    *,
    draft_publish_id: int,
    operation_id: int,
    operator: str,
) -> None:
    task_queue_service.enqueue(
        DRAFT_RESTORE_TASK,
        {
            "draft_publish_id": draft_publish_id,
            "operation_id": operation_id,
            "operator": operator,
        },
        deadline_seconds=_DRAFT_RESTORE_DEADLINE_SECONDS,
    )


def build_restart_payload(
    *, publish_id: int, stage: str, operator: str, in_place: bool = False
) -> dict:
    payload = {"publish_id": publish_id, "stage": stage, "operator": operator}
    if in_place:
        payload["in_place"] = True
    return payload


def enqueue_restart(
    task_queue_service: TaskQueueService, *, publish_id: int, stage: str, operator: str,
    in_place: bool = False, operation_id: str | None = None,
) -> None:
    payload = build_restart_payload(
        publish_id=publish_id, stage=stage, operator=operator, in_place=in_place,
    )
    if operation_id is not None:
        payload['operation_id'] = operation_id
    task_queue_service.enqueue(
        RESTART_TASK,
        payload,
        deadline_seconds=_STAGE_TASK_DEADLINE_SECONDS,
    )


def enqueue_destroy(
    task_queue_service: TaskQueueService, *, publish_id: int, stage: str, operator: str
) -> None:
    task_queue_service.enqueue(
        DESTROY_TASK,
        build_restart_payload(publish_id=publish_id, stage=stage, operator=operator),
        deadline_seconds=_STAGE_TASK_DEADLINE_SECONDS,
    )


def build_approval_trigger_payload(
    *, publish_id: int, action: str, operator: str
) -> dict:
    return {"publish_id": publish_id, "action": action, "operator": operator}


def enqueue_approval_trigger(
    task_queue_service: TaskQueueService,
    *,
    publish_id: int,
    action: str,
    operator: str,
) -> None:
    """Enqueue the durable AGREED-trigger (online release / offline)."""
    task_queue_service.enqueue(
        APPROVAL_TRIGGER_TASK,
        build_approval_trigger_payload(
            publish_id=publish_id, action=action, operator=operator
        ),
        deadline_seconds=_STAGE_TASK_DEADLINE_SECONDS,
    )


def build_eval_teardown_payload(
    *,
    publish_id: int,
    bot_uuid: str,
    operator: str,
    ttl_seconds: int | None = None,
    baas_publish_id: int | None = None,
) -> dict:
    payload = {"publish_id": publish_id, "bot_uuid": bot_uuid, "operator": operator}
    # ``ttl_seconds`` opts the task into the readiness-gated safety net; a
    # payload without it keeps the legacy fixed-delay behaviour so in-flight
    # tasks enqueued before this rollout still destroy exactly when due.
    if ttl_seconds is not None:
        payload["ttl_seconds"] = int(ttl_seconds)
    if baas_publish_id is not None:
        payload["baas_publish_id"] = int(baas_publish_id)
    return payload


def _eval_teardown_idempotency_key(publish_id: int, bot_uuid: str) -> str:
    return f"eval_teardown:{publish_id}:{bot_uuid}"


def _eval_explicit_teardown_idempotency_key(publish_id: int, bot_uuid: str) -> str:
    """Key for an immediate (post-eval / API-requested) teardown.

    Deliberately distinct from the safety-net key: the safety net now holds its
    key for the whole readiness watch, and an explicit teardown must not join
    that live row (it would otherwise wait out the TTL). Both rows converge on
    the same ``eval_teardown`` operation, so only one BaaS destroy is issued.
    """
    return f"eval_teardown:explicit:{publish_id}:{bot_uuid}"


def _eval_ready_wait_cap_seconds(ttl_seconds: int) -> int:
    """How long the safety net watches a deployment before giving up on ready."""
    return max(int(ttl_seconds), _EVAL_READY_MAX_WAIT_SECONDS)


def eval_teardown_deadline_seconds(ttl_seconds: int) -> int:
    """Queue give-up horizon for a readiness-gated safety net.

    Worst case readiness is first observed at the end of the deployment grace
    window, after which the full TTL must still elapse before the teardown runs.
    """
    return (
        _eval_ready_wait_cap_seconds(ttl_seconds)
        + int(ttl_seconds)
        + _STAGE_TASK_DEADLINE_SECONDS
    )


def enqueue_eval_teardown(
    task_queue_service: TaskQueueService,
    *,
    publish_id: int,
    bot_uuid: str,
    operator: str,
    delay_seconds: int = 0,
    ready_based_ttl_seconds: int | None = None,
    baas_publish_id: int | None = None,
) -> None:
    """Enqueue the durable eval teardown.

    ``ready_based_ttl_seconds`` opts into the readiness-gated safety net: the
    task is due immediately, polls the BaaS publish workflow until the container
    is ready, and only then arms a ``ttl_seconds`` delay. ``ttl_seconds == 0``
    disables the safety net entirely (no task is enqueued).

    ``delay_seconds`` keeps the legacy fixed-delay behaviour for callers that
    already know the exact due time; the explicit early teardown uses ``0``.

    An ``idempotency_key`` derived from ``(publish_id, bot_uuid)`` ensures at
    most one **live** safety-net task per environment+app — duplicate enqueues
    (e.g. from a renewal loop) join the existing live task instead of inserting
    new rows. The deadline retains the existing floor but extends for longer
    TTLs so the task has at least one hour to execute after it becomes eligible.
    """
    if ready_based_ttl_seconds is not None:
        ttl_seconds = int(ready_based_ttl_seconds)
        if ttl_seconds <= 0:
            # 0 means "no safety net": the caller manages the lifecycle.
            return
        # Start watching immediately; the handler owns the delay from here.
        delay_seconds = 0
        deadline_seconds = eval_teardown_deadline_seconds(ttl_seconds)
        payload = build_eval_teardown_payload(
            publish_id=publish_id,
            bot_uuid=bot_uuid,
            operator=operator,
            ttl_seconds=ttl_seconds,
            baas_publish_id=baas_publish_id,
        )
    else:
        deadline_seconds = max(
            _EVAL_TEARDOWN_DEADLINE_SECONDS,
            delay_seconds + _STAGE_TASK_DEADLINE_SECONDS,
        )
        payload = build_eval_teardown_payload(
            publish_id=publish_id, bot_uuid=bot_uuid, operator=operator
        )

    task_queue_service.enqueue(
        EVAL_TEARDOWN_TASK,
        payload,
        deadline_seconds=deadline_seconds,
        delay_seconds=delay_seconds,
        idempotency_key=_eval_teardown_idempotency_key(publish_id, bot_uuid),
    )


def enqueue_explicit_eval_teardown(
    task_queue_service: TaskQueueService,
    *,
    publish_id: int,
    bot_uuid: str,
    operator: str,
) -> None:
    """Enqueue an immediate teardown (post-eval or API-requested).

    Uses its own idempotency key so it never joins a live safety-net row that is
    still watching for readiness. Both rows converge on the same teardown
    operation, so the second one adopts the recorded destroy instead of issuing
    a duplicate.
    """
    task_queue_service.enqueue(
        EVAL_TEARDOWN_TASK,
        build_eval_teardown_payload(
            publish_id=publish_id, bot_uuid=bot_uuid, operator=operator
        ),
        deadline_seconds=_EVAL_TEARDOWN_DEADLINE_SECONDS,
        delay_seconds=0,
        idempotency_key=_eval_explicit_teardown_idempotency_key(publish_id, bot_uuid),
    )


class _PublishTaskBase:
    def __init__(
        self, *, flow: "PublishFlowService", task_queue_service: TaskQueueService
    ) -> None:
        self._flow = flow
        self._task_queue_service = task_queue_service

    def _status(self, publish_id: int):
        record = self._flow.get_publish_record(publish_id)
        if not record:
            return None, None
        return record, PublishStatus(record.status)


class PublishVerifyFlowHandler(_PublishTaskBase):
    """BUILDING → BUILT → VALIDATE_PUB, then enqueue the poll.

    The record enters at BUILDING — the user-driven ``process`` (or a retry) owns
    the preceding DRAFT → BUILDING advance under the optimistic lock, so a
    concurrent double-submit can't reach this task twice. A crash mid-build leaves
    BUILDING and a re-run rebuilds; the BUILT → VALIDATE_PUB transition is the
    idempotency guard that keeps the create/release from re-running.
    """

    def __init__(
        self, *, flow: "PublishFlowService", task_queue_service: TaskQueueService,
        selection_provider: Callable[[], BotKnowledgePublicationSelectionProtocol],
    ) -> None:
        super().__init__(flow=flow, task_queue_service=task_queue_service)
        self._selection_provider = selection_provider

    @property
    def task_type(self) -> str:
        return VERIFY_FLOW_TASK

    def handle(self, payload: Optional[dict]) -> TaskOutcome:
        publish_id = _require_int(payload, "publish_id")
        operator = _require_str(payload, "operator")
        return asyncio.run(self._run(publish_id, operator))

    async def _run(self, publish_id: int, operator: str) -> TaskOutcome:
        record, status = self._status(publish_id)
        if record is None:
            return Fail(f"publish record not found: publish_id={publish_id}")

        # Each phase records the domain failure on the publish record itself
        # (FAILED + ext.error_message); the Fail outcome mirrors it onto the task
        # so the queue row is semantically honest (FAILED, not SUCCEEDED).
        if status == PublishStatus.BUILDING:
            # Optional display data, independent of native state/transactions.
            # The outer guard also isolates lazy provider-construction failures.
            try:
                self._selection_provider().record_build_selection(publication_id=publish_id)
            except Exception:
                logger.exception("Knowledge observation failed: publication_id=%s", publish_id)
            build_result = await self._flow.execute_build_phase(record, operator)
            if build_result.status != PublishStatus.BUILT:
                return Fail(
                    f"build failed: publish_id={publish_id}, {build_result.message}"
                )
            record, status = self._status(publish_id)

        if status == PublishStatus.BUILT:
            release_result = await self._flow.execute_verify_release_phase(
                record, operator
            )
            if release_result.status != PublishStatus.VALIDATE_PUB:
                return Fail(
                    f"verify release failed: publish_id={publish_id}, {release_result.message}"
                )
            record, status = self._status(publish_id)

        # Release submitted (now/previously) → ensure the poll drives it terminal.
        if status == PublishStatus.VALIDATE_PUB:
            enqueue_progress_poll(self._task_queue_service, publish_id=publish_id)
        return Complete()


class PublishOnlineReleaseHandler(_PublishTaskBase):
    """Run the online release within ONLINE_PUB, then enqueue the poll.

    The record enters at ONLINE_PUB — the user-driven ``process`` (or a retry) owns
    the go-live VALIDATING → ONLINE_PUB advance, so a concurrent double-submit can't
    reach this task twice. The release runs within ONLINE_PUB (no self-advance);
    the ledger-driven ``is_current_online_deployment`` gate is the idempotency
    guard: the release is skipped only when this record's release is the current
    live deployment on its bot, so a crash-resume re-run does not create a second
    BaaS bot and a stale/failed release re-runs. The poll then drives
    ONLINE_PUB → SUCCESS.
    """

    @property
    def task_type(self) -> str:
        return ONLINE_RELEASE_TASK

    def handle(self, payload: Optional[dict]) -> TaskOutcome:
        publish_id = _require_int(payload, "publish_id")
        operator = _require_str(payload, "operator")
        return asyncio.run(self._run(publish_id, operator))

    async def _run(self, publish_id: int, operator: str) -> TaskOutcome:
        record, status = self._status(publish_id)
        if record is None:
            return Fail(f"publish record not found: publish_id={publish_id}")

        # is_current_online_deployment is the crash-resume guard: the release runs
        # within ONLINE_PUB (no self-advance), so the status alone cannot tell a
        # not-yet-run release from one that already created the BaaS bot. Only the
        # ledger's bot timeline does — a lease-expiry re-run of this task must not
        # create a second bot, and a stale or failed release must re-run.
        if (
            status == PublishStatus.ONLINE_PUB
            and not self._flow.is_current_online_deployment(publish_id)
        ):
            release_result = await self._flow.execute_release_phase(record, operator)
            if release_result.status != PublishStatus.ONLINE_PUB:
                return Fail(
                    f"online release failed: publish_id={publish_id}, {release_result.message}"
                )
            record, status = self._status(publish_id)

        if status == PublishStatus.ONLINE_PUB:
            enqueue_progress_poll(self._task_queue_service, publish_id=publish_id)
        return Complete()


class PublishRestartHandler(_PublishTaskBase):
    """Durable Bot restart (re-deploy) — replaces the old fire-and-forget
    ``asyncio.create_task``.

    The restart work runs through the operation runner (``execute_restart``), so a
    crash-resume adopts the in-doubt restart workflow (existing bot) instead of
    issuing a second one. Approval is server-side (all-auto). On success the
    restart poll is enqueued to observe the BaaS workflow's outcome — see
    :class:`PublishRestartPollHandler` for why that observation is load-bearing
    rather than cosmetic."""

    @property
    def task_type(self) -> str:
        return RESTART_TASK

    def handle(self, payload: Optional[dict]) -> TaskOutcome:
        publish_id = _require_int(payload, "publish_id")
        stage = _require_str(payload, "stage")
        operator = _require_str(payload, "operator")
        return asyncio.run(self._run(
            publish_id, stage, operator, in_place=(payload or {}).get("in_place", False),
            operation_id=(payload or {}).get("operation_id"),
        ))

    async def _run(
        self, publish_id: int, stage: str, operator: str, in_place: bool = False,
        operation_id: str | None = None,
    ) -> TaskOutcome:
        # Redelivery guard. The queue is at-least-once and ``execute_restart``
        # COMPLETEs its ledger op before returning, so past that point a second
        # delivery would open the next attempt and issue a second BaaS restart.
        # When the record already carries a submitted-but-unreconciled restart
        # for this stage, re-run only the handoff. That is what lets the enqueue
        # below propagate its failures instead of swallowing them: the task
        # retries, lands here, and re-enqueues the poll without re-deploying.
        if self._flow.has_unreconciled_restart(publish_id, stage):
            enqueue_restart_poll(self._task_queue_service, publish_id=publish_id)
            return Complete()

        result = await self._flow.execute_restart(
            publish_id=publish_id, stage=stage, operator=operator,
            **({"in_place": True} if in_place else {}),
            **({"operation_id": operation_id} if operation_id else {}),
        )
        if not result or not result.get("success"):
            message = (result or {}).get("message", "unknown error")
            # Deliberately does NOT touch ext.restart.restarting. Preflight
            # failures never wrote it; engine policies own any failure
            # state they wrote. Anything still
            # present may belong to someone else — ``restart_bot`` does
            # not reject a restart while one is in flight, so a concurrent
            # restart's marker (and its poll's wait state) can be sitting there.
            # Clearing it would strand that restart exactly the way this task
            # exists to prevent.
            return Fail(f"restart failed: publish_id={publish_id}, {message}")

        # Enqueue the poll HERE rather than alongside ``enqueue_restart``: by now
        # the workflow id is recorded (ledger + ext.restart.<stage>), so the poll
        # cannot read ext.restart before the restart wrote it — the same-batch
        # race that forces ``_retry_via_restart`` to run its restart inline.
        #
        # A failure propagates (AGENTS.md: never swallow a failed persistence
        # write and return success). The redelivery guard at the top of this
        # method is what makes that safe — the retry re-enqueues the poll without
        # issuing a second restart.
        enqueue_restart_poll(self._task_queue_service, publish_id=publish_id)
        return Complete()


class PublishDestroyHandler(_PublishTaskBase):
    """Durable bot destroy (offline) — replaces the fire-and-forget background
    destroy. Idempotent via ``execute_offline_destroy``: a RELEASED binding
    short-circuits (destroy already ran) and ``stop_bot`` is idempotent
    server-side, so a re-delivery is a no-op. A genuine ``stop_bot`` failure
    propagates so the task retries rather than masking it as done."""

    @property
    def task_type(self) -> str:
        return DESTROY_TASK

    def handle(self, payload: Optional[dict]) -> TaskOutcome:
        publish_id = _require_int(payload, "publish_id")
        stage = _require_str(payload, "stage")
        operator = _require_str(payload, "operator")
        return asyncio.run(self._run(publish_id, stage, operator))

    async def _run(self, publish_id: int, stage: str, operator: str) -> TaskOutcome:
        # execute_offline_destroy raises on a real BaaS/ledger failure → the
        # exception propagates out of asyncio.run and the queue retries the task
        # (resuming the same non-terminal op → adopt), so a transient destroy
        # failure is no longer silently completed.
        result = await self._flow.execute_offline_destroy(
            publish_id=publish_id, stage=stage, operator=operator
        )
        if not result or not result.get("success"):
            return Fail(
                f"destroy failed: publish_id={publish_id}, {(result or {}).get('message')}"
            )
        return Complete()


class PublishEvalTeardownHandler(_PublishTaskBase):
    """Durable eval-environment teardown — idempotent via the ``eval_teardown``
    operation runner op (existing bot → adopt-by-query, never a second destroy).

    Two enqueues converge here: the TTL safety net from ``eval_publish`` and the
    explicit post-eval teardown (delay 0). Both key on the same teardown
    operation, so whichever runs first destroys and completes the op; the other
    adopts the recorded DESTROY workflow and is a no-op.

    The safety net is readiness-gated when its payload carries
    ``ttl_seconds``: it polls the BaaS publish workflow until the container is
    ready (``SUCCESS``) and only then arms a ``ttl_seconds`` delay, so a slow
    deployment does not shrink the usable window. The watch phase is persisted
    in ``business_ext`` because a reschedule never rewrites the payload. A
    deployment that never reports ready is still reaped after the deployment
    grace window (``_EVAL_READY_MAX_WAIT_SECONDS``, floored by the TTL), so this
    stays a safety net rather than an unbounded watcher.

    A payload without ``ttl_seconds`` (an explicit teardown, or a row enqueued
    before this rollout) keeps the legacy behaviour: destroy as soon as it runs.
    """

    @property
    def task_type(self) -> str:
        return EVAL_TEARDOWN_TASK

    def handle(self, payload: Optional[dict]) -> TaskOutcome:
        return self._dispatch(payload, business_ext=None)

    def handle_task(self, task) -> TaskOutcome:
        """Read the persisted watch checkpoint (``HandlesTaskRecord``)."""
        return self._dispatch(task.payload, business_ext=task.business_ext)

    def _dispatch(
        self, payload: Optional[dict], *, business_ext: Optional[dict]
    ) -> TaskOutcome:
        publish_id = _require_int(payload, "publish_id")
        bot_uuid = _require_str(payload, "bot_uuid")
        operator = _require_str(payload, "operator")
        ttl_seconds = payload.get("ttl_seconds")
        baas_publish_id = payload.get("baas_publish_id")
        return asyncio.run(
            self._run(
                publish_id=publish_id,
                bot_uuid=bot_uuid,
                operator=operator,
                ttl_seconds=ttl_seconds,
                baas_publish_id=baas_publish_id,
                business_ext=business_ext,
            )
        )

    async def _run(
        self,
        *,
        publish_id: int,
        bot_uuid: str,
        operator: str,
        ttl_seconds: object = None,
        baas_publish_id: object = None,
        business_ext: Optional[dict] = None,
    ) -> TaskOutcome:
        if not _is_positive_int(ttl_seconds):
            return await self._destroy(publish_id, bot_uuid, operator)

        ext = dict(business_ext or {})
        if ext.get("armed") is True:
            # Readiness was observed on an earlier run; the TTL has now elapsed.
            return await self._destroy(publish_id, bot_uuid, operator)

        if not _is_positive_int(baas_publish_id):
            # No workflow id to observe readiness with: fall back to the legacy
            # fixed-delay safety net rather than watching forever.
            return await self._destroy(publish_id, bot_uuid, operator)

        started_at = _parse_utc(ext.get("ready_wait_started_at")) or _utcnow()
        progress: Optional[dict] = None
        probe_error: Optional[str] = None
        try:
            progress = self._flow.get_baas_publish_progress(
                baas_publish_id=int(baas_publish_id), include_devices=False
            )
        except Exception as exc:  # transient: keep watching until the cap
            probe_error = repr(exc)

        status = str((progress or {}).get("status") or "")
        if status == "SUCCESS":
            # Container ready: arm the caller's TTL from this observation.
            # Observing at the poll cadence can only lengthen the window, never
            # shorten it.
            return Reschedule(
                delay_seconds=float(ttl_seconds),
                business_ext={
                    "armed": True,
                    "ready_observed_at": _utcnow().isoformat(),
                    "ready_wait_started_at": started_at.isoformat(),
                },
            )
        if status in _EVAL_READY_FAILED_STATUSES:
            # Deployment failed; clean up whatever BaaS created.
            return await self._destroy(publish_id, bot_uuid, operator)

        now = _utcnow()
        if (now - started_at).total_seconds() >= _eval_ready_wait_cap_seconds(
            int(ttl_seconds)
        ):
            # Never observed ready within the deployment grace window: the
            # safety net reaps the environment as it always did.
            logger.warning(
                "[PublishEvalTeardownHandler] readiness not observed within %ss; "
                "reaping eval env: publish_id=%s, bot_uuid=%s, last_status=%s, "
                "last_probe_error=%s",
                _eval_ready_wait_cap_seconds(int(ttl_seconds)),
                publish_id,
                bot_uuid,
                status or "-",
                probe_error or "-",
            )
            return await self._destroy(publish_id, bot_uuid, operator)

        checkpoint = {"ready_wait_started_at": started_at.isoformat()}
        if probe_error is not None:
            checkpoint["last_probe_error"] = probe_error
        return Reschedule(
            delay_seconds=_EVAL_READY_POLL_SECONDS, business_ext=checkpoint
        )

    async def _destroy(
        self, publish_id: int, bot_uuid: str, operator: str
    ) -> TaskOutcome:
        # Short-circuit: if the bot no longer exists on BaaS, the teardown
        # goal is already met — no need to call destroy_bot (which would
        # fail with BOT_NOT_FOUND and trigger infinite Retry).
        try:
            bot_info = self._flow._baas_service.get_bot(bot_uuid=bot_uuid)
            if not bot_info:
                return Complete()
        except Exception:
            # Non-fatal: if the existence check itself fails, proceed
            # with the normal teardown path — the operation runner's
            # adopt-by-query will handle it.
            pass

        result = await self._flow.execute_eval_teardown(
            publish_id=publish_id, bot_uuid=bot_uuid, operator=operator
        )
        if not result or not result.get("success"):
            message = (result or {}).get("message", "unknown error")
            return Fail(f"eval teardown failed: bot_uuid={bot_uuid}, {message}")
        return Complete()


class PublishApprovalTriggerHandler:
    """Durable AGREED-trigger — replaces the inline await in the approval callback.

    Runs the online-release / offline trigger through the approval service, whose
    status-CAS-guarded ``process()``/offline makes an AGREED-then-crash converge on
    retry and a duplicate callback delivery a no-op. Holds a lazy provider to break
    the approval-service ↔ flow-service DI cycle."""

    def __init__(
        self, *, approval_service_provider: Callable[[], "PublishApprovalService"]
    ) -> None:
        self._approval_service_provider = approval_service_provider

    @property
    def task_type(self) -> str:
        return APPROVAL_TRIGGER_TASK

    def handle(self, payload: Optional[dict]) -> TaskOutcome:
        publish_id = _require_int(payload, "publish_id")
        action = _require_str(payload, "action")
        operator = _require_str(payload, "operator")
        return asyncio.run(self._run(publish_id, action, operator))

    async def _run(self, publish_id: int, action: str, operator: str) -> TaskOutcome:
        approval_service = self._approval_service_provider()
        result = await approval_service.execute_approval_trigger(
            publish_id=publish_id, action=action, operator=operator
        )
        if not result or not result.get("success"):
            message = (result or {}).get("message", "unknown error")
            return Fail(f"approval trigger failed: publish_id={publish_id}, {message}")
        return Complete()


def _observe_online_selection(provider, publish_id):
    # Failure here must not prevent native sync from running.
    try:
        return provider().observe_online_selection(publication_id=publish_id)
    except Exception:
        logger.exception("Optional knowledge identity read failed: publish_id=%s", publish_id)
        return None


def _project_online_selection(provider, publish_id, observed):
    # Native sync has already completed. This optional, separate transaction
    # cannot change its outcome and must never wrap the native call itself.
    if observed is None:
        return
    try:
        provider().project_online_selection(publication_id=publish_id, observed=observed)
    except Exception:
        logger.exception("Optional knowledge projection failed: publish_id=%s", publish_id)


class PublishProgressPollHandler(_PublishTaskBase):
    """Drive a BaaS-publish wait to terminal by reusing ``advance_publish_progress``."""

    def __init__(
        self,
        *,
        flow: "PublishFlowService",
        task_queue_service: TaskQueueService,
        selection_provider: Callable[[], BotKnowledgePublicationSelectionProtocol],
        poll_delay_seconds: float = _POLL_DELAY_SECONDS,
    ) -> None:
        super().__init__(flow=flow, task_queue_service=task_queue_service)
        self._poll_delay = poll_delay_seconds
        self._selection_provider = selection_provider

    @property
    def task_type(self) -> str:
        return PROGRESS_POLL_TASK

    def handle(self, payload: Optional[dict]) -> TaskOutcome:
        publish_id = _require_int(payload, "publish_id")
        record, status = self._status(publish_id)
        if record is None:
            return Fail(f"publish record not found: publish_id={publish_id}")
        if status not in _POLL_ACTIVE_STATES:
            return Complete()  # already advanced / terminal / not a wait state

        # advance_publish_progress advances on BaaS SUCCESS/FAILED (and internally
        # redirects a retry record to restart-sync); a no-op on PENDING.
        observed = (_observe_online_selection(self._selection_provider, publish_id)
                    if status == PublishStatus.ONLINE_PUB else None)
        sync_result = self._flow.advance_publish_progress(publish_id)

        if (getattr(sync_result, "status", None) == PublishStatus.SUCCESS
                and (getattr(sync_result, "data", None) or {}).get("status") == "SUCCESS"):
            _project_online_selection(self._selection_provider, publish_id, observed)

        _record, status = self._status(publish_id)
        if status in _POLL_ACTIVE_STATES:
            return Reschedule(self._poll_delay)  # BaaS not terminal yet
        if status == PublishStatus.FAILED:
            # BaaS reported the publish failed; the record is already FAILED with
            # ext.error_message — mirror it onto the task.
            return Fail(
                f"BaaS publish failed: publish_id={publish_id}, {sync_result.message}"
            )
        return Complete()


class PublishRestartPollHandler(_PublishTaskBase):
    """Drive a BaaS *restart* to terminal by reusing ``sync_restart_progress``.

    Distinct from ``progress_poll`` because a restart has no publish-status
    transition to key on: it runs on a stable record (VALIDATING / SUCCESS, per
    ``_determine_restart_stage``) and ``execute_restart`` deliberately does not
    advance the status, so ``progress_poll`` would short-circuit on
    ``_POLL_ACTIVE_STATES`` and complete without doing anything. The wait state
    here is ``ext.restart.restarting`` instead, and the terminal signal is the
    BaaS restart workflow's own status.

    That observation is load-bearing, not cosmetic — everything the restart still
    owes happens inside ``sync_restart_progress``:

    * a recreate leg (target bot gone / a non-UPGRADE online decision) mints its
      new binding PENDING, and only the sync activates it — otherwise it stays
      PENDING and binding consumers reject it;
    * a recreated teclaw container only gets its post-deploy MCP outbound/auth
      rule there;
    * a BaaS-side restart failure is only marked there (record FAILED, plus the
      ledger outcome correction that stops a failed deploy from reading as the
      live deployment on the next online release);
    * the ``restarting`` marker is only cleared there.

    Before this task those all depended on a client polling ``/restart_status``.
    """

    def __init__(
        self,
        *,
        flow: "PublishFlowService",
        task_queue_service: TaskQueueService,
        poll_delay_seconds: float = _RESTART_POLL_DELAY_SECONDS,
    ) -> None:
        super().__init__(flow=flow, task_queue_service=task_queue_service)
        self._poll_delay = poll_delay_seconds

    @property
    def task_type(self) -> str:
        return RESTART_POLL_TASK

    def handle(self, payload: Optional[dict]) -> TaskOutcome:
        publish_id = _require_int(payload, "publish_id")
        record, _status = self._status(publish_id)
        if record is None:
            return Fail(f"publish record not found: publish_id={publish_id}")

        # Already reconciled: a /restart_status call (or an earlier run of this
        # task) observed the workflow terminal and cleared the marker, or the
        # record left the statuses the sync can resolve a stage for.
        if not self._flow.is_restart_in_progress(publish_id):
            return Complete()

        sync_result = self._flow.sync_restart_progress(publish_id)
        baas_status = (sync_result.data or {}).get("status", "")
        if baas_status == "SUCCESS":
            return Complete()
        if baas_status == "FAILED":
            # The sync already marked the record FAILED with ext.error_message —
            # mirror it onto the task row rather than a dishonest SUCCEEDED.
            return Fail(
                f"BaaS restart failed: publish_id={publish_id}, {sync_result.message}"
            )
        # Non-terminal (INIT/PENDING/APPROVING/...), or the sync could not resolve
        # the restart workflow / its progress fetch errored — those return no
        # data, and a fetch error must retry. Keep polling; the task's own
        # deadline is the give-up horizon.
        return Reschedule(self._poll_delay)


class PublishDraftRestoreHandler(_PublishTaskBase):
    """Run or resume one draft restore attempt from its durable ledger row."""

    def __init__(
        self,
        *,
        flow: "PublishFlowService",
        task_queue_service: TaskQueueService,
        poll_delay_seconds: float = _DRAFT_RESTORE_POLL_DELAY_SECONDS,
    ) -> None:
        super().__init__(flow=flow, task_queue_service=task_queue_service)
        self._poll_delay = poll_delay_seconds

    @property
    def task_type(self) -> str:
        return DRAFT_RESTORE_TASK

    def handle(self, payload: Optional[dict]) -> TaskOutcome:
        draft_publish_id = _require_int(payload, "draft_publish_id")
        operation_id = _require_int(payload, "operation_id")
        operator = _require_str(payload, "operator")
        return asyncio.run(self._run(draft_publish_id, operation_id, operator))

    async def _run(
        self, draft_publish_id: int, operation_id: int, operator: str
    ) -> TaskOutcome:
        try:
            result = await self._flow.execute_restore_draft(
                draft_publish_id=draft_publish_id,
                operation_id=operation_id,
                operator=operator,
            )
        except DraftRestoreRetryableError as exc:
            return Retry(
                "draft restore temporarily unavailable; retrying the same operation: "
                f"publish_id={draft_publish_id}, operation_id={operation_id}, {exc}"
            )
        except Exception as exc:
            return Fail(
                "draft restore failed: "
                f"publish_id={draft_publish_id}, operation_id={operation_id}, {exc}"
            )
        if result.get("status") == "restoring":
            return Reschedule(self._poll_delay)
        return Complete()


class PublishTaskLifecycle(LifecycleBase):
    """Register the durable publish handlers into the shared ``HandlerRegistry``.

    Bound as a singleton ``Lifecycle`` so discovery runs ``bootstrap()`` (which
    populates the registry) before ``TaskWorker.startup()`` claims — mirroring
    ``BaasPublishTaskLifecycle``.
    """

    def __init__(
        self,
        *,
        registry: HandlerRegistry,
        flow: "PublishFlowService",
        task_queue_service: TaskQueueService,
        approval_service_provider: Callable[[], "PublishApprovalService"],
        selection_provider: Callable[[], BotKnowledgePublicationSelectionProtocol],
    ) -> None:
        self._registry = registry
        self._flow = flow
        self._task_queue_service = task_queue_service
        self._approval_service_provider = approval_service_provider
        self._selection_provider = selection_provider

    async def bootstrap(self) -> None:
        self._registry.register(
            PublishVerifyFlowHandler(
                flow=self._flow, task_queue_service=self._task_queue_service,
                selection_provider=self._selection_provider,
            )
        )
        self._registry.register(
            PublishOnlineReleaseHandler(
                flow=self._flow, task_queue_service=self._task_queue_service
            )
        )
        self._registry.register(
            PublishRestartHandler(
                flow=self._flow, task_queue_service=self._task_queue_service
            )
        )
        self._registry.register(
            PublishDestroyHandler(
                flow=self._flow, task_queue_service=self._task_queue_service
            )
        )
        self._registry.register(
            PublishEvalTeardownHandler(
                flow=self._flow, task_queue_service=self._task_queue_service
            )
        )
        self._registry.register(
            PublishApprovalTriggerHandler(
                approval_service_provider=self._approval_service_provider
            )
        )
        self._registry.register(
            PublishProgressPollHandler(
                flow=self._flow, task_queue_service=self._task_queue_service,
                selection_provider=self._selection_provider
            )
        )
        self._registry.register(
            PublishRestartPollHandler(
                flow=self._flow, task_queue_service=self._task_queue_service
            )
        )
        self._registry.register(
            PublishDraftRestoreHandler(
                flow=self._flow, task_queue_service=self._task_queue_service
            )
        )
