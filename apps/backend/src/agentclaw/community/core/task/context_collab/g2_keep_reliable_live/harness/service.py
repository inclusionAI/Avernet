"""Bounded Collet supervision; ordinary Product APIs retain transition authority."""

import asyncio
from collections.abc import Callable, Mapping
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
    WorkHistory,
)
from .policy import probe_deferral

logger = get_logger()

_HISTORY_QUERY_RETRIES = 3
_HISTORY_RETRY_DELAY = 1.0
# Upper bound for the in-process probe cooldown table. Each row is one epoch
# key plus an instant, so the default keeps the table well under 1 MiB.
_MAX_PROBE_DEFERRALS = 1024


class _ProbeDeferrals:
    """Bounded skip-until table keyed by the deterministic harness epoch.

    The key is ``HarnessAction.action_id``: it already spans scope, Collet,
    rollout, Stage, state entry and human activity, so a new dispatch or a new
    human message opens a new key and probes immediately without any explicit
    invalidation. Entries expire on their own and ``clear`` bounds a scan cycle.
    """

    def __init__(self, capacity: int = _MAX_PROBE_DEFERRALS) -> None:
        if type(capacity) is not int or capacity < 1:
            raise ValueError("probe deferral capacity must be a positive integer")
        self._capacity = capacity
        self._skip_until: dict[str, datetime] = {}

    def __len__(self) -> int:
        return len(self._skip_until)

    def defer(self, action_id: str, skip_until: datetime, now: datetime) -> None:
        self.prune(now)
        if action_id not in self._skip_until and len(self._skip_until) >= self._capacity:
            # Bound memory: drop the entry closest to expiring first. Losing a
            # live row costs one redundant read, never a missed intervention.
            del self._skip_until[min(self._skip_until, key=self._skip_until.get)]
        self._skip_until[action_id] = skip_until

    def deferred(self, action_id: str, now: datetime) -> bool:
        skip_until = self._skip_until.get(action_id)
        if skip_until is None:
            return False
        if now >= skip_until:
            del self._skip_until[action_id]
            return False
        return True

    def prune(self, now: datetime) -> None:
        for action_id in [
            key for key, until in self._skip_until.items() if now >= until
        ]:
            del self._skip_until[action_id]

    def clear(self) -> None:
        self._skip_until.clear()


def _parse_instant(value) -> datetime | None:
    """Normalize a provider message timestamp to an aware UTC instant."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 1e12:  # epoch milliseconds
            seconds /= 1000.0
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            # The provider omitted an offset; do not guess the host timezone.
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return None


def _message_instant(message) -> datetime | None:
    if not isinstance(message, Mapping):
        return None
    for key in ("created_at", "gmt_created", "gmt_create", "timestamp", "created"):
        if key in message:
            instant = _parse_instant(message.get(key))
            if instant is not None:
                return instant
    return None


def _latest_message_instant(messages) -> datetime | None:
    instants = [
        instant
        for message in (messages or ())
        if (instant := _message_instant(message)) is not None
    ]
    return max(instants) if instants else None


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
        self.can_schedule: Callable[[], bool] | None = None
        self._clock = clock
        self._mode_recovery = mode_recovery
        self._after_ids: dict[tuple[str, str], int] = {}
        self._page_full: dict[tuple[str, str], bool] = {}
        self._probe_deferrals = _ProbeDeferrals()
        self._tick_lock = asyncio.Lock()

    async def run_once(self, *, limit: int = 50) -> dict[str, int]:
        """One bounded page, in the caller's trusted tenant/environment scope."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("harness limit must be an integer in 1..1000")
        async with self._tick_lock:
            if self.can_schedule is not None and not await asyncio.to_thread(
                self.can_schedule
            ):
                return {"scanned": 0, "sent": 0, "skipped": 0, "errors": 0}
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
                now = self._clock()
                identities = await asyncio.to_thread(
                    self._repository.scan,
                    self._after_ids.get(scope, 0),
                    limit,
                    now,
                )
                self._probe_deferrals.prune(now)
                full = len(identities) == limit
                if not full and self._page_full.get(scope):
                    # The keyset scan just wrapped past its last page; drop the
                    # finished cycle's cooldowns so the table stays bounded.
                    self._probe_deferrals.clear()
                self._page_full[scope] = full
                self._after_ids[scope] = identities[-1] if full else 0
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
        probe = await asyncio.to_thread(
            self._repository.history_candidate, collet_id, now
        )
        if probe is not None:
            if self._probe_deferrals.deferred(probe.action_id, now):
                # A recent nonempty-history read already proved no history rule
                # can fire before skip_until. Ordinary idle rules are pure SQL
                # and still run on every tick.
                return await asyncio.to_thread(
                    self._repository.claim, collet_id, self._clock()
                )
            history = await self._read_work_history(probe)
            if not history.has_messages:
                # Remote reads hold no SQL lock. Reserve only if the exact
                # execution and human-activity epoch still match.
                return await asyncio.to_thread(
                    self._repository.claim,
                    collet_id,
                    self._clock(),
                    expected=probe,
                )
            if probe.dispatched_at is not None:
                skip_until = probe_deferral(
                    has_messages=True,
                    last_message_at=history.last_message_at,
                    dispatched_at=probe.dispatched_at,
                )
                if skip_until is not None:
                    self._probe_deferrals.defer(
                        probe.action_id, skip_until, now
                    )
            if history.last_message_at is not None:
                # Nonempty session: try the stale-work rule first, then fall
                # through to the ordinary idle rules when the messages are fresh.
                stale = await asyncio.to_thread(
                    self._repository.claim_stale,
                    collet_id,
                    self._clock(),
                    expected=probe,
                    last_message_at=history.last_message_at,
                )
                if stale is not None:
                    return stale
        return await asyncio.to_thread(self._repository.claim, collet_id, self._clock())

    async def _read_work_history(self, action: HarnessAction) -> WorkHistory:
        route = action.route
        if self._delivery is None or route is None or route.provider != "openapi_bot":
            raise RuntimeError("harness history delivery is unavailable")
        attempts = _HISTORY_QUERY_RETRIES + 1
        for attempt in range(1, attempts + 1):
            try:
                # BaaS applies a prefix limit; do not reduce the provider's
                # recent history window to only its first message.
                messages = await self._delivery.get_session_messages(
                    route.session_id,
                    limit=1000,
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
                last_message_at = _latest_message_instant(messages)
                logger.info(
                    "CONTEXT_COLLAB harness.history_checked collet_id=%d "
                    "rollout_id=%d stage_id=%d has_messages=%s "
                    "has_timestamp=%s attempts=%d",
                    action.collet_id,
                    action.rollout_id,
                    action.stage_id,
                    bool(messages),
                    last_message_at is not None,
                    attempt,
                )
                return WorkHistory(bool(messages), last_message_at)
        # This is a configured recovery heuristic, not proof of engine failure.
        return WorkHistory(False, None)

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
