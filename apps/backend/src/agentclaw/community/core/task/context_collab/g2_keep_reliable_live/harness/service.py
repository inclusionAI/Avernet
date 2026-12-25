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
from .policy import STALE_WORK_RUN_AGE, probe_deferral

logger = get_logger()

_HISTORY_QUERY_RETRIES = 3
_HISTORY_RETRY_DELAY = 1.0
# A probe window is one short string (the product-harness-v1 action id, ~80 B)
# plus an aware datetime. 1024 entries stay well under 1 MB while bounding a
# process that sees many Collets; expired entries are pruned on every tick.
_PROBE_SKIP_MAX_ENTRIES = 1024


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
        # Keyed by (tenant/environment scope, product-harness-v1 action id), so
        # a pagination wrap in one scope never discards another scope's windows.
        self._probe_skip_until: dict[tuple[tuple[str, str], str], datetime] = {}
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
                cursor = self._after_ids.get(scope, 0)
                identities = await asyncio.to_thread(
                    self._repository.scan,
                    cursor,
                    limit,
                    now,
                )
                short_page = len(identities) < limit
                # A non-zero cursor followed by a short page is a genuine keyset
                # wrap. A single-page fleet keeps cursor 0 every tick, so its
                # windows must survive across ticks; expiry and the capacity cap
                # still bound the table for those fleets.
                pagination_wrapped = cursor != 0 and short_page
                self._after_ids[scope] = 0 if short_page else identities[-1]
                self._prune_probe_skips(now)
                result = {
                    "scanned": len(identities),
                    "sent": 0,
                    "skipped": 0,
                    "errors": 0,
                }
                for identity in identities:
                    try:
                        action = await self._next_action(identity, scope)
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
                if pagination_wrapped:
                    # The keyset cursor wrapped: the next tick starts a fresh
                    # pagination cycle, so no window from the old cycle applies.
                    self._clear_probe_skips(scope)
                return result

    async def _next_action(
        self, collet_id: int, scope: tuple[str, str]
    ) -> HarnessAction | None:
        now = self._clock()
        probe = await asyncio.to_thread(
            self._repository.history_candidate, collet_id, now
        )
        if probe is not None:
            key = (scope, probe.action_id)
            skip_until = self._probe_skip_until.get(key)
            if skip_until is not None and now < skip_until:
                # The newest known history is fresh and the Stage is too young
                # for stale work, so a remote read cannot change the verdict
                # before skip_until. Ordinary idle rules still run in SQL below.
                logger.info(
                    "CONTEXT_COLLAB harness.history_deferred collet_id=%d "
                    "rollout_id=%d stage_id=%d skip_until=%s",
                    probe.collet_id,
                    probe.rollout_id,
                    probe.stage_id,
                    skip_until.isoformat(),
                )
                return await asyncio.to_thread(
                    self._repository.claim, collet_id, self._clock()
                )
            history = await self._read_work_history(probe)
            if not history.has_messages:
                # Remote reads hold no SQL lock. Reserve only if the exact
                # execution and human-activity epoch still match.
                self._probe_skip_until.pop(key, None)
                return await asyncio.to_thread(
                    self._repository.claim,
                    collet_id,
                    self._clock(),
                    expected=probe,
                )
            if probe.dispatched_at is not None:
                skip_until = probe_deferral(
                    dispatched_at=probe.dispatched_at,
                    has_messages=True,
                    last_message_at=history.last_message_at,
                )
                if skip_until is not None:
                    # A provider-skewed future timestamp must not suppress
                    # probing indefinitely; a stage-aging window is the longest
                    # deterministic interval either history rule can need.
                    skip_until = min(skip_until, now + STALE_WORK_RUN_AGE)
                stored = self._remember_probe_skip(
                    key, skip_until, now
                )
                if stored:
                    logger.info(
                        "CONTEXT_COLLAB harness.history_cooled collet_id=%d "
                        "rollout_id=%d stage_id=%d skip_until=%s",
                        probe.collet_id,
                        probe.rollout_id,
                        probe.stage_id,
                        skip_until.isoformat(),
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

    def _prune_probe_skips(self, now: datetime) -> None:
        """Drop expired windows and enforce the process-local capacity bound."""
        if not self._probe_skip_until:
            return
        for key in [
            key for key, until in self._probe_skip_until.items() if now >= until
        ]:
            self._probe_skip_until.pop(key, None)
        if len(self._probe_skip_until) > _PROBE_SKIP_MAX_ENTRIES:
            keep = sorted(
                self._probe_skip_until.items(), key=lambda item: item[1]
            )[-_PROBE_SKIP_MAX_ENTRIES:]
            self._probe_skip_until = dict(keep)

    def _remember_probe_skip(
        self,
        key: tuple[tuple[str, str], str],
        skip_until: datetime | None,
        now: datetime,
    ) -> bool:
        if skip_until is None or now >= skip_until:
            self._probe_skip_until.pop(key, None)
            return False
        if (
            key not in self._probe_skip_until
            and len(self._probe_skip_until) >= _PROBE_SKIP_MAX_ENTRIES
        ):
            earliest = min(
                self._probe_skip_until, key=self._probe_skip_until.__getitem__
            )
            self._probe_skip_until.pop(earliest, None)
        self._probe_skip_until[key] = skip_until
        return True

    def _clear_probe_skips(self, scope: tuple[str, str]) -> None:
        for key in [key for key in self._probe_skip_until if key[0] == scope]:
            self._probe_skip_until.pop(key, None)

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
