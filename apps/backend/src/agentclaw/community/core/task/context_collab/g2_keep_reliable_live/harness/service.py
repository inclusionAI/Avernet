"""Bounded Collet supervision; ordinary Product APIs retain transition authority.

The minute scan is deliberately separated from remote work. A scanner only
advances a keyset page into a bounded in-process queue; a fixed worker pool
re-reads authoritative facts, reserves an action and performs the external
send. One slow provider call therefore cannot hold the tick loop or the other
candidates of the same page.

Durable coordination is unchanged: SQL claim/`intervention_id()` remains the
only cross-replica authority, a claim is never taken before the worker starts,
and a claimed action is never automatically resent.
"""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from time import monotonic

from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import (
    avernet_tenant_scope,
    get_current_avernet_tenant,
)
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
from .metrics import (
    EXTERNAL_CALL_SECONDS,
    OLDEST_UNOBSERVED_AGE_SECONDS,
    QUEUE_DEPTH,
    QUEUE_WAIT_SECONDS,
    TIMEOUT_TOTAL,
    UNKNOWN_DELIVERY_TOTAL,
    HarnessMetrics,
    LoggingHarnessMetrics,
)
from .settings import HarnessSettings

logger = get_logger()

_HISTORY_QUERY_RETRIES = 3
_HISTORY_RETRY_DELAY = 1.0


class HistoryObservation(StrEnum):
    """Three-state remote history read; timeout is never "empty and successful"."""

    MESSAGES = "messages"
    EMPTY = "empty"
    TIMEOUT_OR_ERROR = "timeout_or_error"


@dataclass(frozen=True)
class HarnessCandidate:
    """Process-local scheduling key; never an action or an eligibility snapshot."""

    tenant: str
    env: str
    collet_id: int

    @property
    def key(self) -> tuple[str, str, int]:
        return (self.tenant, self.env, self.collet_id)


@dataclass
class _Pending:
    """One admitted queue item plus the compatibility waiter for run_once()."""

    enqueued_at: float
    done: asyncio.Future


@dataclass(frozen=True)
class _Resolution:
    action: HarnessAction | None
    outcome: str  # claimed | skipped | deferred | error


class HarnessSendUnavailable(RuntimeError):
    """A local configuration/route prerequisite failed before any external call.

    This must not be recorded as an unknown delivery: no provider request was
    attempted, so there is nothing that could have been accepted remotely.
    """


_TIMEOUT_TYPE_NAMES = frozenset(
    {
        "ReadTimeout",
        "ConnectTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "TimeoutException",
        "Timeout",
    }
)


def _timeout_like(error: BaseException) -> bool:
    """Recognize a timeout through wrapper exceptions and their cause chain.

    L1 wraps ``httpx.ReadTimeout`` in ``OpenApiBotError``; the explicit
    ``timed_out`` flag is preferred, but walking ``__cause__``/``__context__``
    keeps harness-level timeout accounting correct for other adapters and
    test doubles too.
    """

    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, TimeoutError) or getattr(current, "timed_out", False):
            return True
        if type(current).__name__ in _TIMEOUT_TYPE_NAMES:
            return True
        current = current.__cause__ or current.__context__
    return False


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
        settings: HarnessSettings | None = None,
        metrics: HarnessMetrics | None = None,
        monotonic_clock: Callable[[], float] = monotonic,
    ) -> None:
        self._repository, self._products, self._delivery = (
            repository,
            products,
            delivery,
        )
        self.can_schedule: Callable[[], bool] | None = None
        self._clock = clock
        self._monotonic = monotonic_clock
        self._mode_recovery = mode_recovery
        self._settings = settings if settings is not None else HarnessSettings()
        self._metrics = metrics if metrics is not None else LoggingHarnessMetrics()
        self._after_ids: dict[tuple[str, str], int] = {}
        self._tick_lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self._queue: asyncio.Queue | None = None
        self._workers: list[asyncio.Task] = []
        self._inflight: dict[tuple[str, str, int], _Pending] = {}
        self._completed: dict[tuple[str, str, int], str] = {}
        self._awaited: set[tuple[str, str, int]] = set()
        self._accepting = True
        self._persistent_pool = False
        self._active_batches = 0

    # ------------------------------------------------------------------ pool
    async def start(self, *, persistent: bool = False) -> bool:
        """Create the fixed worker pool; return True only when it was created here."""

        async with self._start_lock:
            if any(not worker.done() for worker in self._workers):
                if persistent:
                    self._persistent_pool = True
                return False
            self._workers = []
            if self._queue is None:
                self._queue = asyncio.Queue(maxsize=self._settings.queue_capacity)
            self._accepting = True
            self._persistent_pool = persistent
            self._workers = [
                asyncio.create_task(
                    self._worker(index),
                    name=f"context-collab-harness-worker-{index}",
                )
                for index in range(self._settings.workers)
            ]
            return True

    def stop_accepting(self) -> None:
        """Stop admitting new candidates; already queued work may finish."""

        self._accepting = False

    @property
    def running(self) -> bool:
        """True while at least one pool worker task is alive."""

        return any(not worker.done() for worker in self._workers)

    async def drain(self, timeout: float | None = None) -> bool:
        """Wait for the queue and in-flight work within one bounded deadline."""

        queue = self._queue
        if queue is None:
            return True
        deadline = (
            self._settings.drain_timeout_seconds if timeout is None else timeout
        )
        try:
            async with asyncio.timeout(deadline):
                await queue.join()
            return True
        except TimeoutError:
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.drain_timeout pending=%d workers=%d",
                queue.qsize(),
                len(self._workers),
            )
            return False

    async def aclose(self) -> None:
        """Cancel remaining workers after a successful or timed-out drain."""

        self.stop_accepting()
        await self._stop_workers()

    async def _stop_workers(self) -> None:
        workers, self._workers = self._workers, []
        self._persistent_pool = False
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        self._discard_pending()

    def _discard_pending(self) -> None:
        queue = self._queue
        if queue is not None:
            while True:
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                else:
                    queue.task_done()
        for key, pending in list(self._inflight.items()):
            if not pending.done.done():
                pending.done.set_result("skipped")
            self._inflight.pop(key, None)

    # -------------------------------------------------------------- scanning
    async def run_once(self, *, limit: int = 50) -> dict[str, int]:
        """Compatibility entry: scan one page, drain it, return the old counters.

        The scheduler does not use this path; it calls :meth:`scan_once` so a
        slow worker never holds the next tick. Callers of this helper still get
        the per-page aggregate used by existing tests and ad-hoc probes.
        """

        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("harness limit must be an integer in 1..1000")
        await self.start()
        self._active_batches += 1
        try:
            async with self._tick_lock:
                summary, keys = await self._scan_locked(limit)
            outcomes = await self._await_keys(keys)
        finally:
            self._active_batches -= 1
            if self._active_batches == 0 and not self._persistent_pool:
                await self._stop_workers()
        result = {
            "scanned": summary["scanned"],
            "sent": 0,
            "skipped": 0,
            "errors": 0,
        }
        for outcome in outcomes:
            if outcome == "sent":
                result["sent"] += 1
            elif outcome == "error":
                result["errors"] += 1
            else:
                result["skipped"] += 1
        return result

    async def scan_once(self, *, limit: int = 50) -> dict[str, int]:
        """Scan one bounded page and enqueue candidates; never wait for sends."""

        await self.start()
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("harness limit must be an integer in 1..1000")
        async with self._tick_lock:
            summary, _ = await self._scan_locked(limit)
            return summary

    async def _await_keys(self, keys) -> list[str]:
        self._awaited.update(keys)
        waiters = [
            self._inflight[key].done
            for key in keys
            if key in self._inflight and not self._inflight[key].done.done()
        ]
        if not waiters:
            outcomes = [self._inflight_outcome(key) for key in keys]
            self._awaited.difference_update(keys)
            return outcomes
        outcomes = list(await asyncio.gather(*waiters))
        for key in keys:
            self._completed.pop(key, None)
        self._awaited.difference_update(keys)
        return outcomes

    def _inflight_outcome(self, key) -> str:
        pending = self._inflight.get(key)
        if pending is not None and pending.done.done():
            return str(pending.done.result())
        return self._completed.pop(key, "skipped")

    async def _scan_locked(
        self, limit: int
    ) -> tuple[dict[str, int], list[tuple[str, str, int]]]:
        empty = {
            "scanned": 0,
            "enqueued": 0,
            "duplicates": 0,
            "deferred": 0,
            "queue_full": 0,
        }
        queue = self._queue
        if queue is None or not self._accepting:
            return empty, []
        if self.can_schedule is not None and not await asyncio.to_thread(
            self.can_schedule
        ):
            return empty, []
        with actor_context_scope(HARNESS_ACTOR):
            if self._mode_recovery is not None:
                # Independent capacity: pending-mode recovery and the DSL pump
                # never share the ordinary history/delivery worker pool.
                try:
                    await self._mode_recovery.recover_due(self._clock(), limit)
                except Exception as exc:  # noqa: BLE001 - keeps the tick alive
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
            summary = dict(empty, scanned=len(identities))
            if not identities:
                self._after_ids[scope] = 0
                return summary, []
            # Count distinct new keys in page order. A key already queued or in
            # flight is "arranged" and may be stepped over by the cursor.
            seen: set[tuple[str, str, int]] = set()
            new_count = 0
            for collet_id in identities:
                key = (scope[0], scope[1], collet_id)
                if key in self._inflight or key in seen:
                    continue
                seen.add(key)
                new_count += 1
            summary["duplicates"] = len(identities) - new_count
            capacity_room = max(0, self._settings.queue_capacity - queue.qsize())
            # scan_budget=0 means "no extra candidate budget", not "admit
            # nothing": a legal zero must never recreate the empty-spin bug.
            budget_room = (
                self._settings.scan_budget
                if self._settings.scan_budget > 0
                else new_count
            )
            allowed = min(new_count, capacity_room, budget_room)
            summary["queue_full"] = int(capacity_room < new_count)
            arranged: list[int] = []
            admitted: list[HarnessCandidate] = []
            page_seen: set[tuple[str, str, int]] = set()
            try:
                for collet_id in identities:
                    key = (scope[0], scope[1], collet_id)
                    if key in self._inflight or key in page_seen:
                        arranged.append(collet_id)
                        continue
                    if len(admitted) >= allowed:
                        # Prefix admission: stop before the first candidate this
                        # tick cannot arrange, so the cursor can never skip it.
                        break
                    page_seen.add(key)
                    candidate = HarnessCandidate(scope[0], scope[1], collet_id)
                    # put_nowait and bookkeeping run without an await, so the
                    # capacity prefix cannot be invalidated mid-page.
                    queue.put_nowait(candidate)
                    pending = _Pending(
                        self._monotonic(),
                        asyncio.get_running_loop().create_future(),
                    )
                    self._inflight[candidate.key] = pending
                    admitted.append(candidate)
                    arranged.append(collet_id)
            except asyncio.QueueFull:  # pragma: no cover - defensive only
                for candidate in admitted:
                    self._inflight.pop(candidate.key, None)
                summary["enqueued"] = 0
                summary["queue_full"] = 1
                return summary, []
            summary["enqueued"] = len(admitted)
            summary["deferred"] = len(identities) - len(arranged)
            if arranged:
                if len(arranged) == len(identities):
                    self._after_ids[scope] = (
                        identities[-1] if len(identities) == limit else 0
                    )
                else:
                    self._after_ids[scope] = arranged[-1]
            self._record_queue_metrics()
            return summary, [candidate.key for candidate in admitted]

    def _record_queue_metrics(self) -> None:
        queue = self._queue
        depth = 0 if queue is None else queue.qsize()
        self._metrics.gauge(QUEUE_DEPTH, depth)
        if self._inflight:
            oldest = min(pending.enqueued_at for pending in self._inflight.values())
            age = max(0.0, self._monotonic() - oldest)
        else:
            age = 0.0
        self._metrics.gauge(OLDEST_UNOBSERVED_AGE_SECONDS, age)

    # --------------------------------------------------------------- workers
    async def _worker(self, index: int) -> None:
        queue = self._queue
        if queue is None:  # pragma: no cover - start() always creates it
            return
        while True:
            candidate = await queue.get()
            outcome = "error"
            try:
                pending = self._inflight.get(candidate.key)
                if pending is not None:
                    self._metrics.histogram(
                        QUEUE_WAIT_SECONDS,
                        max(0.0, self._monotonic() - pending.enqueued_at),
                    )
                outcome = await self._process(candidate)
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    # Real shutdown/worker cancellation: never claim more work.
                    self._resolve(candidate.key, "skipped")
                    raise
                # A provider that raises CancelledError without cancelling this
                # task is an isolated failure, not permission to stop the pool.
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.worker_cancelled collet_id=%d "
                    "worker=%d",
                    candidate.collet_id,
                    index,
                )
                outcome = "error"
            except Exception as exc:  # noqa: BLE001 - isolate one candidate
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.worker_failed collet_id=%d "
                    "worker=%d error_type=%s",
                    candidate.collet_id,
                    index,
                    type(exc).__name__,
                )
                outcome = "error"
            finally:
                self._resolve(candidate.key, outcome)
                queue.task_done()

    def _resolve(self, key, outcome: str) -> None:
        pending = self._inflight.pop(key, None)
        if pending is None:
            return
        if key in self._awaited:
            self._completed[key] = outcome
        if not pending.done.done():
            pending.done.set_result(outcome)
        self._record_queue_metrics()

    async def _process(self, candidate: HarnessCandidate) -> str:
        # A worker task is reused: re-establish the trusted scope on every item
        # instead of inheriting whatever the previous candidate left behind.
        if candidate.env != get_current_env():
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.worker_env_mismatch collet_id=%d",
                candidate.collet_id,
            )
            return "skipped"
        with avernet_tenant_scope(candidate.tenant), actor_context_scope(HARNESS_ACTOR):
            if self.can_schedule is not None and not await asyncio.to_thread(
                self.can_schedule
            ):
                return "skipped"
            resolution = await self._resolve_action(candidate.collet_id)
            if resolution.action is None:
                return "error" if resolution.outcome == "error" else "skipped"
            action = resolution.action
            if not await asyncio.to_thread(
                self._repository.is_current, action, self._clock()
            ):
                await asyncio.to_thread(
                    self._repository.finish,
                    action,
                    "skipped",
                    "stale_before_delivery",
                )
                return "skipped"
            try:
                await self._send(action)
            except asyncio.CancelledError:
                # _send already recorded the unknown outcome before re-raising.
                raise
            except HarnessSendUnavailable:
                # No provider request happened: a local pre-send failure is a
                # skip, not an unknown delivery.
                await asyncio.to_thread(
                    self._repository.finish,
                    action,
                    "skipped",
                    "pre_send_unavailable",
                )
                return "skipped"
            except Exception:  # noqa: BLE001 - isolated per Collet
                return "error"
            return "sent"

    async def _resolve_action(self, collet_id: int) -> _Resolution:
        """Re-read authoritative facts at worker time; enqueue never claims."""

        probe = await asyncio.to_thread(
            self._repository.history_candidate, collet_id, self._clock()
        )
        if probe is not None:
            observation, last_message_at = await self._read_work_history(probe)
            if observation is HistoryObservation.TIMEOUT_OR_ERROR:
                # A timed-out read is not proof of an empty session. Release
                # this tick; the candidate stays eligible for a later scan.
                return _Resolution(None, "deferred")
            if observation is HistoryObservation.EMPTY:
                return await self._claim(collet_id, expected=probe)
            if last_message_at is not None:
                stale = await self._claim_stale(probe, last_message_at)
                if stale.action is not None or stale.outcome == "error":
                    return stale
        return await self._claim(collet_id)

    async def _claim(
        self, collet_id: int, *, expected: HarnessAction | None = None
    ) -> _Resolution:
        # Cancellability boundary: asyncio cannot interrupt a blocked DBAPI
        # call inside ``to_thread``. The 5s deadline bounds the waiting
        # coroutine and guarantees no send follows it; the server-side bound
        # remains the deployment's MySQL ``innodb_lock_wait_timeout`` /
        # ``max_execution_time``. A transaction that commits late is still
        # safe because the persisted ``intervention_id()`` Event makes any
        # later claim retry idempotent.
        try:
            async with asyncio.timeout(self._settings.claim_timeout_seconds):
                if expected is None:
                    action = await asyncio.to_thread(
                        self._repository.claim, collet_id, self._clock()
                    )
                else:
                    action = await asyncio.to_thread(
                        self._repository.claim,
                        collet_id,
                        self._clock(),
                        expected=expected,
                    )
        except TimeoutError:
            # The transaction may or may not have committed; its persisted
            # identity keeps a later retry idempotent. Do not pretend it failed.
            self._metrics.counter(TIMEOUT_TOTAL, stage="claim")
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.claim_timeout collet_id=%d",
                collet_id,
            )
            return _Resolution(None, "error")
        return _Resolution(action, "claimed" if action is not None else "skipped")

    async def _claim_stale(
        self, probe: HarnessAction, last_message_at: datetime
    ) -> _Resolution:
        try:
            async with asyncio.timeout(self._settings.claim_timeout_seconds):
                action = await asyncio.to_thread(
                    self._repository.claim_stale,
                    probe.collet_id,
                    self._clock(),
                    expected=probe,
                    last_message_at=last_message_at,
                )
        except TimeoutError:
            self._metrics.counter(TIMEOUT_TOTAL, stage="claim")
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.claim_timeout collet_id=%d",
                probe.collet_id,
            )
            return _Resolution(None, "error")
        return _Resolution(action, "claimed" if action is not None else "skipped")

    # ------------------------------------------------------------ remote I/O
    async def _read_work_history(
        self, action: HarnessAction
    ) -> tuple[HistoryObservation, datetime | None]:
        route = action.route
        if self._delivery is None or route is None or route.provider != "openapi_bot":
            raise RuntimeError("harness history delivery is unavailable")
        attempts = _HISTORY_QUERY_RETRIES + 1
        for attempt in range(1, attempts + 1):
            started = self._monotonic()
            try:
                async with asyncio.timeout(self._settings.observe_timeout_seconds):
                    # BaaS applies a prefix limit; do not reduce the provider's
                    # recent history window to only its first message.
                    messages = await self._delivery.get_session_messages(
                        route.session_id,
                        limit=1000,
                        bot_id=f"{route.bot_id}:{route.owner_id}",
                        lifecycle_stage=route.lifecycle_stage,
                    )
            except TimeoutError:
                self._metrics.counter(TIMEOUT_TOTAL, stage="observe")
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.history_query_timeout "
                    "collet_id=%d rollout_id=%d stage_id=%d attempt=%d max_attempts=%d",
                    action.collet_id,
                    action.rollout_id,
                    action.stage_id,
                    attempt,
                    attempts,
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
                return (
                    HistoryObservation.MESSAGES
                    if messages
                    else HistoryObservation.EMPTY,
                    last_message_at,
                )
            finally:
                self._metrics.histogram(
                    EXTERNAL_CALL_SECONDS,
                    max(0.0, self._monotonic() - started),
                    call="observe",
                )
            if attempt < attempts:
                await asyncio.sleep(_HISTORY_RETRY_DELAY)
        return HistoryObservation.TIMEOUT_OR_ERROR, None

    async def _send(self, action: HarnessAction) -> None:
        started = self._monotonic()
        try:
            timeout = self._settings.send_timeout_seconds
            if timeout > 0:
                # Harness-level deadline around the whole provider call. It
                # bounds planner/transport waits the provider itself may retry.
                async with asyncio.timeout(timeout):
                    detail = await self._send_once(action)
            else:
                detail = await self._send_once(action)
        except HarnessSendUnavailable:
            # Local prerequisite failure before any external call.
            raise
        except asyncio.CancelledError:
            # A cancelled send is an unknown delivery, never permission to resend.
            await self._record_unknown(action, "cancelled")
            raise
        except TimeoutError as exc:
            self._metrics.counter(TIMEOUT_TOTAL, stage="send")
            await self._record_unknown(action, type(exc).__name__)
            raise
        except Exception as exc:
            # L1 wraps httpx.ReadTimeout in OpenApiBotError; count real provider
            # timeouts as timeouts, but still record the delivery as unknown.
            if _timeout_like(exc):
                self._metrics.counter(TIMEOUT_TOTAL, stage="send")
            # Never log private provider messages or exception text into the audit.
            await self._record_unknown(action, type(exc).__name__)
            raise
        else:
            await asyncio.to_thread(self._repository.finish, action, "sent", detail)
            logger.info(
                "CONTEXT_COLLAB harness.sent collet_id=%d rollout_id=%d stage_id=%d kind=%s",
                action.collet_id,
                action.rollout_id,
                action.stage_id,
                action.kind.value,
            )
        finally:
            self._metrics.histogram(
                EXTERNAL_CALL_SECONDS,
                max(0.0, self._monotonic() - started),
                call="send",
            )

    async def _send_once(self, action: HarnessAction) -> str:
        """One external send with no harness deadline; returns the ledger detail."""

        if action.kind is HarnessActionKind.ASK_PROGRESS:
            route = action.route
            if (
                self._delivery is None
                or route is None
                or route.provider != "openapi_bot"
            ):
                # Raised before any provider call, so it cannot be unknown.
                raise HarnessSendUnavailable(
                    "harness progress delivery is unavailable"
                )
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
                # The provider accepted the request but answered inconsistently.
                raise RuntimeError(
                    "harness delivery returned a different session or no run"
                )
            return sent.run_id
        response = await self._products.interactive(
            action.rollout_id,
            action.action_id,
            MESSAGES[action.kind].format(stage_name=action.stage_name),
        )
        return response.type.value

    async def _record_unknown(self, action: HarnessAction, detail: str) -> None:
        self._metrics.counter(UNKNOWN_DELIVERY_TOTAL)
        try:
            await asyncio.to_thread(
                self._repository.finish, action, "unknown", detail
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep the original failure
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.unknown_outcome_failed "
                "collet_id=%d error_type=%s",
                action.collet_id,
                type(exc).__name__,
            )
