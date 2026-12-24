"""Bounded Collet supervision; ordinary Product APIs retain transition authority."""

import asyncio
from collections.abc import Callable
from datetime import datetime, timezone

from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env

from ...g1_secure_govern.actor_context import actor_context_scope
from ...l1_interoperate_deliver.openapi_bot_delivery import OpenApiBotDeliveryPort
from ...l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from ...runtime_logging import runtime_span
from .contracts import (
    PendingModeRecovery,
    HARNESS_ACTOR,
    MESSAGES,
    ColletHarnessRepository,
    HarnessAction,
    HarnessActionKind,
)
from .policy import latest_message_at, stale_message_due

logger = get_logger()

_HISTORY_QUERY_RETRIES = 3
_HISTORY_RETRY_DELAY = 1.0
_HISTORY_PAGE_LIMIT = 50


class ColletHarness:
    def __init__(
        self,
        repository: ColletHarnessRepository,
        products: ProductProfileServiceProtocol,
        delivery: OpenApiBotDeliveryPort | None,
        *,
        mode_recovery: PendingModeRecovery | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._repository, self._products, self._delivery = (
            repository,
            products,
            delivery,
        )
        self._clock = clock
        self._mode_recovery = mode_recovery
        self._after_ids: dict[tuple[str, str], int] = {}
        self._tick_lock = asyncio.Lock()

    async def run_once(self, *, limit: int = 50) -> dict[str, int]:
        """One bounded page, in the caller's trusted tenant/environment scope."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("harness limit must be an integer in 1..1000")
        async with self._tick_lock:
            with actor_context_scope(HARNESS_ACTOR):
                if self._mode_recovery is not None:
                    try:
                        await self._mode_recovery.recover_due(self._clock(), limit)
                    except Exception as exc:
                        logger.warning(
                            "CONTEXT_COLLAB_ERROR, harness.mode_recovery_failed error_type=%s",
                            type(exc).__name__,
                        )
                scope = (get_current_avernet_tenant(), get_current_env())
                identities = await asyncio.to_thread(
                    self._repository.scan,
                    self._after_ids.get(scope, 0),
                    limit,
                    self._clock(),
                )
                self._after_ids[scope] = (
                    identities[-1] if len(identities) == limit else 0
                )
                result = {
                    "scanned": len(identities),
                    "sent": 0,
                    "skipped": 0,
                    "errors": 0,
                }
                for identity in identities:
                    try:
                        action = await self._next_action(identity)
                        if action is None:
                            result["skipped"] += 1
                            continue
                        if not await asyncio.to_thread(
                            self._repository.is_current, action, self._clock()
                        ):
                            await asyncio.to_thread(
                                self._repository.finish,
                                action,
                                "skipped",
                                "stale_before_delivery",
                            )
                            result["skipped"] += 1
                            continue
                        await self._send(action)
                    except asyncio.CancelledError:
                        # A persisted claim fences an interrupted/unknown send.
                        raise
                    except Exception as exc:  # noqa: BLE001 - isolate each Collet
                        result["errors"] += 1
                        logger.warning(
                            "CONTEXT_COLLAB_ERROR, harness.failed collet_id=%d error_type=%s",
                            identity,
                            type(exc).__name__,
                        )
                    else:
                        result["sent"] += 1
                return result

    async def _next_action(self, collet_id: int) -> HarnessAction | None:
        now = self._clock()
        candidate = await asyncio.to_thread(
            self._repository.history_candidate, collet_id, now
        )
        if candidate is not None:
            kind = await self._history_recovery_kind(candidate, now)
            if kind is not None:
                expected = candidate
                if expected.kind is not kind:
                    # >1h with empty history: the legacy missing-work message
                    # still applies, so re-read the candidate under that kind.
                    expected = await asyncio.to_thread(
                        self._repository.history_candidate,
                        collet_id,
                        now,
                        kind=kind,
                    )
                if expected is not None:
                    # Remote reads hold no SQL lock. Reserve only if the exact
                    # execution and human-activity epoch still match.
                    return await asyncio.to_thread(
                        self._repository.claim,
                        collet_id,
                        self._clock(),
                        expected=expected,
                    )
        return await asyncio.to_thread(self._repository.claim, collet_id, self._clock())

    async def _history_recovery_kind(
        self, action: HarnessAction, now: datetime
    ) -> HarnessActionKind | None:
        """Classify one bounded history page into a recoverable rule.

        Empty history keeps the legacy missing-work RE_DO. Nonempty history only
        qualifies for the new stale-message rule when the Stage has already been
        RUNNING for more than one hour (the probe kind encodes that) and its
        newest message is strictly more than thirty minutes old.
        """
        route = action.route
        if self._delivery is None or route is None or route.provider != "openapi_bot":
            raise RuntimeError("harness history delivery is unavailable")
        attempts = _HISTORY_QUERY_RETRIES + 1
        for attempt in range(1, attempts + 1):
            try:
                messages = await self._delivery.get_session_messages(
                    route.session_id,
                    limit=_HISTORY_PAGE_LIMIT,
                    bot_id=f"{route.bot_id}:{route.owner_id}",
                    lifecycle_stage=route.lifecycle_stage,
                )
            except Exception as exc:  # noqa: BLE001 - bounded external read failures
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.history_query_failed "
                    "collet_id=%d rollout_id=%d stage_id=%d attempt=%d "
                    "max_attempts=%d error_type=%s",
                    action.collet_id,
                    action.rollout_id,
                    action.stage_id,
                    attempt,
                    attempts,
                    type(exc).__name__,
                )
                if attempt < attempts:
                    await asyncio.sleep(_HISTORY_RETRY_DELAY)
            else:
                logger.info(
                    "CONTEXT_COLLAB harness.history_checked collet_id=%d "
                    "rollout_id=%d stage_id=%d has_messages=%s "
                    "latest_message_at=%s attempts=%d",
                    action.collet_id,
                    action.rollout_id,
                    action.stage_id,
                    bool(messages),
                    latest_message_at(messages),
                    attempt,
                )
                return self._classify_history(action, messages, now)
        # This is a configured recovery heuristic, not proof of engine failure.
        return HarnessActionKind.MISSING_WORK_INTERVENTION

    @staticmethod
    def _classify_history(
        action: HarnessAction, messages: list, now: datetime
    ) -> HarnessActionKind | None:
        if not messages:
            return HarnessActionKind.MISSING_WORK_INTERVENTION
        if action.kind is not HarnessActionKind.STALE_WORK_INTERVENTION:
            return None
        latest = latest_message_at(messages)
        if latest is None:
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.message_time_unavailable "
                "collet_id=%d rollout_id=%d stage_id=%d",
                action.collet_id,
                action.rollout_id,
                action.stage_id,
            )
            return None
        if stale_message_due(now=now, latest_message_at=latest):
            return HarnessActionKind.STALE_WORK_INTERVENTION
        return None

    async def _send(self, action: HarnessAction) -> None:
        try:
            if action.kind is HarnessActionKind.ASK_PROGRESS:
                route = action.route
                if (
                    self._delivery is None
                    or route is None
                    or route.provider != "openapi_bot"
                ):
                    raise RuntimeError("harness progress delivery is unavailable")
                with runtime_span(
                    "harness.dispatch.api",
                    collet_id=action.collet_id,
                    rollout_id=action.rollout_id,
                    stage_id=action.stage_id,
                    route=route,
                    message_id=action.action_id,
                ):
                    sent = await self._delivery.send_message(
                        bot_id=f"{route.bot_id}:{route.owner_id}",
                        message=MESSAGES[action.kind],
                        message_id=action.action_id,
                        metadata={
                            "session_id": route.session_id,
                            "sender_options": {"from": route.owner_id},
                            "lifecycle_stage": route.lifecycle_stage,
                            "product_capability": "context-collab-harness@1",
                        },
                    )
                if not sent.run_id or sent.session_id != route.session_id:
                    raise RuntimeError(
                        "harness delivery returned a different session or no run"
                    )
                detail = sent.run_id
            else:
                response = await self._products.interactive(
                    action.rollout_id,
                    action.action_id,
                    MESSAGES[action.kind].format(stage_name=action.stage_name),
                )
                detail = response.type.value
        except Exception as exc:
            # Never log private provider messages or exception text into the audit.
            await asyncio.to_thread(
                self._repository.finish, action, "unknown", type(exc).__name__
            )
            raise
        await asyncio.to_thread(self._repository.finish, action, "sent", detail)
        logger.info(
            "CONTEXT_COLLAB harness.sent collet_id=%d rollout_id=%d stage_id=%d kind=%s",
            action.collet_id,
            action.rollout_id,
            action.stage_id,
            action.kind.value,
        )
