"""Bounded Collet supervision; ordinary Product APIs retain transition authority.

The supervisor is split into three stages that never share a blocking boundary:

``scan``            one keyset page of candidate Collet ids (short SQL read);
``queue``           a bounded, in-process FIFO deduplicated by tenant/env/Collet;
``worker pool``     a fixed set of tasks that re-read facts, claim and send.

Only the scanner touches the keyset cursor, and it advances it exclusively over
candidates it actually accepted (enqueued or already scheduled). A saturated
queue therefore stops reception without skipping unarranged candidates. Remote
observation, SQL claim and external send each have their own timeout because
their cancellation semantics differ; a timed-out observation never masquerades
as a successful empty read, and a cancelled/timed-out claim or send is never
automatically retried.
"""

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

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
    HARNESS_ACTOR,
    MESSAGES,
    ColletHarnessRepository,
    HarnessAction,
    HarnessActionKind,
    PendingModeRecovery,
    WorkHistory,
)
from .metrics import HarnessMetrics
from .settings import HarnessWorkPoolSettings

logger = get_logger()

_HISTORY_QUERY_RETRIES = 3
_HISTORY_RETRY_DELAY = 1.0

# Placement outcomes for one scanned candidate.
class _ItemInterrupted(Exception):
    """A provider-side cancellation, not a cancellation of the worker task."""


_PLACED = "queued"
_DUPLICATE = "duplicate"
_QUEUE_FULL = "full"
_CLOSED = "closed"


def _parse_instant(value) -> datetime | None:
    """Normalize a provider message timestamp to an aware UTC instant."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 1e12:  # epoch milliseconds
            seconds /= 1000.0
        try:
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            # The provider omitted an offset; do not guess the host timezone.
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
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


@dataclass
class _Tick:
    """Per-scan bookkeeping shared with the workers that drain its page."""

    scope: tuple[str, str]
    counts: dict[str, int] = field(
        default_factory=lambda: {"scanned": 0, "sent": 0, "skipped": 0, "errors": 0}
    )
    pending: int = 0
    enqueued: int = 0
    stopped: str | None = None
    queue_wait_total_ms: float = 0.0
    queue_wait_max_ms: float = 0.0
    interrupted: BaseException | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(frozen=True)
class _WorkItem:
    key: tuple[str, str, int]
    tenant: str
    env: str
    collet_id: int
    tick: _Tick
    enqueued_at: float


class ColletHarness:
    """A scanner plus a fixed worker pool; one page per tick.

    ``run_once`` keeps the historical synchronous contract for offline callers
    (scan one page and wait for its work). The lifecycle scheduler instead calls
    ``scan_once`` so a slow remote observation can never delay the next tick.
    """

    def __init__(
        self,
        repository: ColletHarnessRepository,
        products: ProductProfileServiceProtocol,
        delivery: OpenApiBotDeliveryPort | None,
        *,
        mode_recovery: PendingModeRecovery | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        settings: HarnessWorkPoolSettings | None = None,
        metrics: HarnessMetrics | None = None,
    ) -> None:
        self._repository, self._products, self._delivery = (
            repository,
            products,
            delivery,
        )
        self.can_schedule: Callable[[], bool] | None = None
        self._clock = clock
        self._mode_recovery = mode_recovery
        self._settings = settings or HarnessWorkPoolSettings.from_env()
        self._metrics = metrics or HarnessMetrics()
        self._after_ids: dict[tuple[str, str], int] = {}
        self._last_observed_at: dict[tuple[str, str], float] = {}
        self._scan_lock = asyncio.Lock()
        self._queue: asyncio.Queue[_WorkItem] | None = None
        self._workers: list[asyncio.Task] = []
        self._scheduled_keys: set[tuple[str, str, int]] = set()
        self._mode_task: asyncio.Task | None = None
        self._accepting = True
        self._started = False

    # -- public lifecycle -------------------------------------------------

    @property
    def settings(self) -> HarnessWorkPoolSettings:
        return self._settings

    def metrics_snapshot(self) -> dict[str, float]:
        return self._metrics.snapshot()

    async def start(self) -> None:
        """Create the bounded queue and the fixed set of consumer tasks."""
        self._ensure_started()

    async def shutdown(self) -> None:
        """Withdraw acceptance, then drain in bounds and cancel the workers.

        The caller (the lifecycle scheduler) revokes readiness *before* calling
        this method. Already-claimed sends may complete during the bounded drain;
        anything still running afterwards is cancelled with its durable claim
        left in place so it can never be automatically resent.
        """
        self._accepting = False
        task, self._mode_task = self._mode_task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._bounded_drain()
        await self._stop_workers()

    # -- public entrypoints ------------------------------------------------

    async def run_once(self, *, limit: int = 50) -> dict[str, int]:
        """Scan one page and wait for its enqueued work (offline/test contract)."""
        self._validate_limit(limit)
        scoped_pool = not self._started
        self._ensure_started()
        tick = _Tick(scope=(get_current_avernet_tenant(), get_current_env()))
        try:
            await self._scan_page(limit, tick)
            await self._await_mode_recovery()
            if tick.pending > 0:
                await tick.done.wait()
        finally:
            if scoped_pool:
                await self._stop_workers()
        if tick.interrupted is not None:
            # Preserve the historical contract: a provider cancellation (or a
            # cancellation of the caller) ends the synchronous run_once with
            # CancelledError instead of being folded into a "skipped" result.
            raise tick.interrupted
        return dict(tick.counts)

    async def scan_once(self, *, limit: int = 50) -> dict[str, int | str | None]:
        """Scan one page, enqueue it and return without waiting for remote IO."""
        self._validate_limit(limit)
        self._ensure_started()
        tick = _Tick(scope=(get_current_avernet_tenant(), get_current_env()))
        await self._scan_page(limit, tick)
        depth = self._queue.qsize() if self._queue is not None else 0
        self._metrics.gauge("harness.queue.depth", depth)
        logger.info(
            "CONTEXT_COLLAB harness.tick scanned=%d enqueued=%d depth=%d "
            "stopped=%s metrics=%s",
            tick.counts["scanned"],
            tick.enqueued,
            depth,
            tick.stopped,
            self._metrics.snapshot(),
        )
        return {
            **tick.counts,
            "enqueued": tick.enqueued,
            "queue_depth": depth,
            "stopped": tick.stopped,
        }

    # -- scanner -----------------------------------------------------------

    @staticmethod
    def _validate_limit(limit: int) -> None:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("harness limit must be an integer in 1..1000")

    async def _scan_page(self, limit: int, tick: _Tick) -> None:
        async with self._scan_lock:
            if not self._accepting:
                tick.stopped = "closed"
                return
            if self.can_schedule is not None and not await asyncio.to_thread(
                self.can_schedule
            ):
                return
            with actor_context_scope(HARNESS_ACTOR):
                scope = (get_current_avernet_tenant(), get_current_env())
                tick.scope = scope
                self._observe_scan_age(scope)
                self._schedule_mode_recovery(limit)
                started = time.perf_counter()
                try:
                    identities = await asyncio.wait_for(
                        asyncio.to_thread(
                            self._repository.scan,
                            self._after_ids.get(scope, 0),
                            limit,
                            self._clock(),
                        ),
                        timeout=self._settings.scan_timeout_seconds,
                    )
                except TimeoutError:
                    # The read-only scan may be cancelled; keep the cursor so the
                    # same page is retried instead of skipping ahead.
                    self._metrics.inc("harness.scan.timeouts")
                    tick.stopped = "scan_timeout"
                    logger.warning(
                        "CONTEXT_COLLAB_ERROR, harness.scan_timeout tenant=%s env=%s",
                        scope[0],
                        scope[1],
                    )
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - next tick retries the page
                    self._metrics.inc("harness.scan.failures")
                    tick.stopped = "scan_failed"
                    logger.warning(
                        "CONTEXT_COLLAB_ERROR, harness.scan_failed error_type=%s",
                        type(exc).__name__,
                    )
                    return
                finally:
                    self._metrics.observe_ms(
                        "harness.scan", (time.perf_counter() - started) * 1000
                    )

                tick.counts["scanned"] = len(identities)
                accepted = 0
                for index, collet_id in enumerate(identities):
                    if (
                        time.perf_counter() - started
                        >= self._settings.scan_budget_seconds
                    ):
                        tick.stopped = "scan_budget"
                        self._metrics.inc("harness.scan.budget_exhausted")
                        break
                    placement = self._enqueue(scope, collet_id, tick)
                    if placement == _QUEUE_FULL:
                        tick.stopped = "queue_full"
                        break
                    if placement == _CLOSED:
                        tick.stopped = "closed"
                        break
                    accepted = index + 1
                # Cursor discipline: only ever advance over candidates this scan
                # accepted. A full queue or exhausted budget leaves the next
                # unscanned candidate at the cursor.
                if tick.stopped is None:
                    self._after_ids[scope] = (
                        identities[-1] if len(identities) == limit else 0
                    )
                elif accepted:
                    self._after_ids[scope] = identities[accepted - 1]
                if tick.stopped is not None:
                    logger.warning(
                        "CONTEXT_COLLAB harness.scan_stopped reason=%s scanned=%d "
                        "accepted=%d",
                        tick.stopped,
                        len(identities),
                        accepted,
                    )

    def _observe_scan_age(self, scope: tuple[str, str]) -> None:
        """Expose how long the least recently observed scope went unobserved."""
        now = time.monotonic()
        previous = self._last_observed_at.get(scope)
        if previous is not None:
            self._metrics.gauge("harness.oldest_unobserved_seconds", now - previous)
        self._last_observed_at[scope] = now

    def _schedule_mode_recovery(self, limit: int) -> None:
        """Run pending-mode recovery on its own task, not the worker pool."""
        recovery = self._mode_recovery
        if recovery is None:
            return
        if self._mode_task is not None and not self._mode_task.done():
            return
        now = self._clock()
        self._metrics.gauge("harness.mode_recovery.inflight", 1)
        self._mode_task = asyncio.create_task(
            self._run_mode_recovery(recovery, now, limit),
            name="context-collab-mode-recovery",
        )

    async def _run_mode_recovery(self, recovery, now: datetime, limit: int) -> None:
        try:
            with actor_context_scope(HARNESS_ACTOR):
                await recovery.recover_due(now, limit)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad pump must not stop ticks
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.mode_recovery_failed error_type=%s",
                type(exc).__name__,
            )
        finally:
            self._metrics.gauge("harness.mode_recovery.inflight", 0)

    async def _await_mode_recovery(self) -> None:
        task = self._mode_task
        if task is None or task.done():
            return
        try:
            await asyncio.wait_for(task, timeout=self._settings.drain_timeout_seconds)
        except TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # -- bounded queue -----------------------------------------------------

    def _ensure_started(self) -> None:
        if self._queue is None:
            self._queue = asyncio.Queue(maxsize=self._settings.queue_capacity)
        if self._started:
            return
        self._started = True
        self._accepting = True
        for index in range(self._settings.workers):
            self._workers.append(
                asyncio.create_task(
                    self._worker(index),
                    name=f"context-collab-harness-worker-{index}",
                )
            )
        logger.info(
            "CONTEXT_COLLAB harness.pool_started workers=%d queue_capacity=%d",
            self._settings.workers,
            self._settings.queue_capacity,
        )

    async def _stop_workers(self) -> None:
        workers, self._workers = self._workers, []
        self._started = False
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)

    def _enqueue(self, scope: tuple[str, str], collet_id: int, tick: _Tick) -> str:
        queue = self._queue
        if queue is None or not self._accepting:
            return _CLOSED
        key = (scope[0], scope[1], collet_id)
        if key in self._scheduled_keys:
            self._metrics.inc("harness.queue.deduplicated")
            return _DUPLICATE
        if queue.full():
            self._metrics.inc("harness.queue.full")
            return _QUEUE_FULL
        tick.pending += 1
        tick.enqueued += 1
        self._scheduled_keys.add(key)
        queue.put_nowait(
            _WorkItem(key, scope[0], scope[1], collet_id, tick, time.monotonic())
        )
        self._metrics.inc("harness.queue.enqueued")
        depth = queue.qsize()
        self._metrics.gauge("harness.queue.depth", depth)
        self._metrics.max_gauge("harness.queue.depth_max", depth)
        return _PLACED

    async def _worker(self, index: int) -> None:
        queue = self._queue
        assert queue is not None
        while True:
            item = await queue.get()
            try:
                outcome = await self._run_item(item)
            except asyncio.CancelledError:
                # The durable claim, if any, still fences an unknown delivery.
                item.tick.counts["errors"] += 1
                raise
            except Exception as exc:  # noqa: BLE001 - isolate each Collet
                item.tick.counts["errors"] += 1
                self._metrics.inc("harness.job.errors")
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.failed collet_id=%d "
                    "worker=%d error_type=%s",
                    item.collet_id,
                    index,
                    type(exc).__name__,
                )
            else:
                item.tick.counts[outcome] += 1
                self._metrics.inc(f"harness.job.{outcome}")
            finally:
                self._scheduled_keys.discard(item.key)
                self._metrics.gauge("harness.queue.depth", queue.qsize())
                queue.task_done()
                item.tick.pending -= 1
                if item.tick.pending <= 0:
                    item.tick.done.set()

    async def _run_item(self, item: _WorkItem) -> str:
        waited_ms = (time.monotonic() - item.enqueued_at) * 1000
        item.tick.queue_wait_total_ms += waited_ms
        item.tick.queue_wait_max_ms = max(item.tick.queue_wait_max_ms, waited_ms)
        self._metrics.observe_ms("harness.queue.wait", waited_ms)

        # A worker never inherits the previous item's tenant/actor. The env is
        # process-scoped, so a mismatch means this item would run under another
        # deployment's data; fail closed instead of guessing.
        if item.env != get_current_env():
            self._metrics.inc("harness.scope.mismatch")
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.scope_changed collet_id=%d",
                item.collet_id,
            )
            return "skipped"
        with avernet_tenant_scope(item.tenant), actor_context_scope(HARNESS_ACTOR):
            # Recheck environment-wide ownership before touching remote IO; the
            # SQL claim re-checks it again inside its own short transaction.
            if self.can_schedule is not None and not await asyncio.to_thread(
                self.can_schedule
            ):
                self._metrics.inc("harness.claim.not_owner")
                return "skipped"
            try:
                return await self._process_collet(item.collet_id)
            except asyncio.CancelledError as exc:
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    # This is a real shutdown/caller cancellation.
                    raise
                # A provider or inner-await cancelled itself after the claim.
                # No outcome is written: the durable claim already fences a
                # potential unknown delivery and must never be resent.
                item.tick.interrupted = exc
                raise _ItemInterrupted() from None

    async def _process_collet(self, collet_id: int) -> str:
        action = await self._next_action(collet_id)
        if action is None:
            return "skipped"
        if not await self._is_current(action):
            await self._finish(action, "skipped", "stale_before_delivery")
            return "skipped"
        await self._send_with_timeout(action)
        return "sent"

    # -- per-Collet decision + IO -----------------------------------------

    async def _next_action(self, collet_id: int) -> HarnessAction | None:
        try:
            probe = await self._claim_call(
                "history_candidate",
                self._repository.history_candidate,
                collet_id,
                self._clock(),
            )
        except TimeoutError:
            return None
        if probe is not None:
            history = await self._read_work_history(probe)
            if history.status == "ok":
                if not history.has_messages:
                    # Remote reads hold no SQL lock. Reserve only if the exact
                    # execution and human-activity epoch still match.
                    try:
                        return await self._claim_call(
                            "claim",
                            self._repository.claim,
                            collet_id,
                            self._clock(),
                            expected=probe,
                        )
                    except TimeoutError:
                        return None
                if history.last_message_at is not None:
                    # Nonempty session: try the stale-work rule first, then fall
                    # through to the ordinary idle rules when messages are fresh.
                    try:
                        stale = await self._claim_call(
                            "claim_stale",
                            self._repository.claim_stale,
                            collet_id,
                            self._clock(),
                            expected=probe,
                            last_message_at=history.last_message_at,
                        )
                    except TimeoutError:
                        return None
                    if stale is not None:
                        return stale
            else:
                # A timeout/failure is not an empty session: it must never
                # authorize a history-derived intervention. Ordinary idle rules
                # still apply through the fall-through below.
                logger.info(
                    "CONTEXT_COLLAB harness.history_untrusted collet_id=%d status=%s",
                    collet_id,
                    history.status,
                )
        try:
            return await self._claim_call(
                "claim", self._repository.claim, collet_id, self._clock()
            )
        except TimeoutError:
            return None

    async def _claim_call(self, label: str, function, *args, **kwargs):
        """Run one short SQL call under the claim timeout.

        Cancelling the wait does not cancel the worker thread: a claim may still
        commit. That is intentional and safe (the reservation is the durable
        fence); the caller never sends from a claim it could not observe.
        """
        started = time.perf_counter()
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(function, *args, **kwargs),
                timeout=self._settings.claim_timeout_seconds,
            )
        except TimeoutError:
            self._metrics.inc("harness.claim.timeouts")
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.claim_timeout stage=%s", label
            )
            raise
        finally:
            self._metrics.observe_ms(
                "harness.claim", (time.perf_counter() - started) * 1000
            )

    async def _is_current(self, action: HarnessAction) -> bool:
        # A timeout propagates: never send on an unverified fence, and the
        # claim stays behind for audit.
        return await self._claim_call(
            "is_current",
            self._repository.is_current,
            action,
            self._clock(),
        )

    async def _finish(self, action: HarnessAction, outcome: str, detail: str) -> None:
        try:
            await asyncio.wait_for(
                asyncio.to_thread(
                    self._repository.finish, action, outcome, detail
                ),
                timeout=self._settings.claim_timeout_seconds,
            )
        except TimeoutError:
            self._metrics.inc("harness.claim.timeouts")
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.finish_timeout collet_id=%d",
                action.collet_id,
            )
            raise

    async def _read_work_history(self, action: HarnessAction) -> WorkHistory:
        route = action.route
        if self._delivery is None or route is None or route.provider != "openapi_bot":
            raise RuntimeError("harness history delivery is unavailable")
        attempts = _HISTORY_QUERY_RETRIES + 1
        timed_out = 0
        for attempt in range(1, attempts + 1):
            started = time.perf_counter()
            try:
                # BaaS applies a prefix limit; do not reduce the provider's
                # recent history window to only its first message.
                messages = await asyncio.wait_for(
                    self._delivery.get_session_messages(
                        route.session_id,
                        limit=1000,
                        bot_id=f"{route.bot_id}:{route.owner_id}",
                        lifecycle_stage=route.lifecycle_stage,
                    ),
                    timeout=self._settings.observe_timeout_seconds,
                )
            except TimeoutError:
                timed_out += 1
                self._metrics.inc("harness.observe.timeouts")
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.history_query_timeout "
                    "collet_id=%d rollout_id=%d stage_id=%d attempt=%d "
                    "max_attempts=%d",
                    action.collet_id,
                    action.rollout_id,
                    action.stage_id,
                    attempt,
                    attempts,
                )
                if attempt < attempts:
                    await asyncio.sleep(_HISTORY_RETRY_DELAY)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - bounded external read failures
                self._metrics.inc("harness.observe.failures")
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
                self._metrics.observe_ms(
                    "harness.observe", (time.perf_counter() - started) * 1000
                )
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
                return WorkHistory(bool(messages), last_message_at, "ok")
        # An untrustworthy observation is explicitly not "empty history".
        return WorkHistory(
            False, None, "timeout" if timed_out else "failed"
        )

    async def _send_with_timeout(self, action: HarnessAction) -> None:
        """Bound only the external send; persist its outcome separately.

        ``send_timeout_seconds`` covers the provider call itself. The
        ``finish`` ledger write is a short SQL statement and is bounded by
        ``claim_timeout_seconds`` inside ``_finish``. Keeping them apart means a
        slow result write can never turn an already-delivered message into an
        ``unknown``/``send_timeout`` outcome.
        """
        started = time.perf_counter()
        try:
            try:
                detail = await asyncio.wait_for(
                    self._deliver(action),
                    timeout=self._settings.send_timeout_seconds,
                )
            finally:
                # Success, failure and timeout all contribute the external-call
                # latency; the subsequent SQL result write is excluded.
                self._metrics.observe_ms(
                    "harness.send", (time.perf_counter() - started) * 1000
                )
        except TimeoutError:
            # Covers both the wait_for deadline and a provider-raised
            # TimeoutError: either way the provider outcome is unknown.
            self._metrics.inc("harness.send.timeouts")
            self._metrics.inc("harness.unknown_delivery")
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.send_timeout collet_id=%d "
                "rollout_id=%d stage_id=%d kind=%s",
                action.collet_id,
                action.rollout_id,
                action.stage_id,
                action.kind.value,
            )
            try:
                await self._finish(action, "unknown", "send_timeout")
            except Exception:  # noqa: BLE001 - the send timeout is primary
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.unknown_finish_failed "
                    "collet_id=%d error_type=send_timeout",
                    action.collet_id,
                )
            raise
        except asyncio.CancelledError:
            # Do not write an outcome: the claim is the unknown-delivery fence.
            raise
        except Exception as exc:
            # Never log private provider messages or exception text into the audit.
            self._metrics.inc("harness.unknown_delivery")
            try:
                await self._finish(action, "unknown", type(exc).__name__)
            except Exception:  # noqa: BLE001 - the send failure is the primary one
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.unknown_finish_failed "
                    "collet_id=%d error_type=%s",
                    action.collet_id,
                    type(exc).__name__,
                )
            raise
        await self._finish(action, "sent", detail)
        logger.info(
            "CONTEXT_COLLAB harness.sent collet_id=%d rollout_id=%d stage_id=%d kind=%s",
            action.collet_id,
            action.rollout_id,
            action.stage_id,
            action.kind.value,
        )

    async def _deliver(self, action: HarnessAction) -> str:
        """Perform exactly one external send and return its audit detail."""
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
            return sent.run_id
        response = await self._products.interactive(
            action.rollout_id,
            action.action_id,
            MESSAGES[action.kind].format(stage_name=action.stage_name),
        )
        return response.type.value

    async def _bounded_drain(self) -> None:
        deadline = time.monotonic() + self._settings.drain_timeout_seconds
        while self._scheduled_keys and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if self._scheduled_keys:
            self._metrics.gauge("harness.drain.abandoned", len(self._scheduled_keys))
            logger.warning(
                "CONTEXT_COLLAB_ERROR, harness.drain_timeout pending=%d",
                len(self._scheduled_keys),
            )
