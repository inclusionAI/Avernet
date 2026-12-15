"""Enqueue helpers for the eval-environment teardown safety net.

Kept in its own module because ``tasks.py`` sits at the backend's 1000-line
architecture cap. ``tasks.py`` re-imports :data:`EVAL_TEARDOWN_TASK` for the
handler; the flow mixin imports the enqueue helpers from here.
"""

from __future__ import annotations

from agentclaw.community.core.task_queue.services.task_queue_service import (
    TaskQueueService,
)

from .eval_teardown_readiness import (
    STAGE_TASK_DEADLINE_SECONDS,
    eval_teardown_deadline_seconds,
)

EVAL_TEARDOWN_TASK = "service_bot.publish.eval_teardown"

# Eval environments are ephemeral: this is the TTL safety-net horizon after
# which an orphaned eval bot (its quality task never reached to_env_released)
# is torn down. The teardown task's give-up deadline must outlast the delay
# plus an execution window, or the row would be retired before it becomes
# eligible.
_EVAL_TEARDOWN_TTL_SECONDS = 86400
_EVAL_TEARDOWN_DEADLINE_SECONDS = (
    _EVAL_TEARDOWN_TTL_SECONDS + STAGE_TASK_DEADLINE_SECONDS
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
            delay_seconds + STAGE_TASK_DEADLINE_SECONDS,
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
