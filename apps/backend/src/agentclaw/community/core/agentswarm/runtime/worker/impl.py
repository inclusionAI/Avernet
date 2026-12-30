"""AgentSwarmWorker — claims dispatches off ac_agent_swarm_run_dispatch and
runs each as a bounded slice. Concept map: Run 1:1 run_dispatch row; one
dispatch row hosts N claim_epoch incarnations (each = one slice episode);
Agent 1:1 agent_result.
"""
from __future__ import annotations

import asyncio
import random
import threading
import time
import uuid
from typing import Any, Callable

from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.kernel.lifecycle import LifecycleBase

from agentclaw.community.core.agentswarm.config.settings import (
    DEFAULT_WORKER_CONCURRENCY, AgentSwarmConfig,
)
from agentclaw.community.core.agentswarm.runtime.handler import SwarmRunHandler
from agentclaw.community.plugin_api.agentswarm.bridges import RunBridgeProtocol
from agentclaw.community.core.agentswarm.runtime.offload import run_blocking
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.cache import (
    CacheLockInfrastructureError,
    CachePlugin,
)
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger("agentswarm")

# 12.2: join-window cap after drain grace expires; see shutdown().
_ABORT_JOIN_MAX_SECONDS = 5.0

# 4.1 sweep page size: one maintenance pass pages RUNNING runs in
# bounded chunks so a large fleet never holds one oversized session.
_SWEEP_PAGE_SIZE = 100


class _NoRunBridges:
    """The seam for callers that have no transport: do nothing, loudly enough
    to be swappable but quiet enough not to spam a test run."""

    def open(self, run_id: str, max_workers: int) -> None:
        return None

    def close(self, run_id: str) -> None:
        return None


_NO_RUN_BRIDGES = _NoRunBridges()

# 4.1/4.2: dispatch statuses the claim/reclaim predicates can never match —
# a RUNNING run whose row sits here (or has no row at all) is a queue
# orphan: no worker will ever pick it up again without the reaper.
_DEAD_DISPATCH_STATUSES = frozenset((
    dm.DispatchStatus.DONE.value,
    dm.DispatchStatus.FAILED.value,
))

# Terminal run statuses: a run here can never be claimed again, so its
# personas must be destroyed. The reconciliation pass asks the ledger for
# the ones the slice paths did not reach (crash between terminal write
# and inline destroy).
_TERMINAL_RUN_STATUSES = (
    dm.RunStatus.COMPLETED,
    dm.RunStatus.FAILED,
    dm.RunStatus.CANCELLED,
    dm.RunStatus.TIMED_OUT,
    dm.RunStatus.GUARD_KILLED,
    dm.RunStatus.STUCK,
)

# One maintenance sweep per env at a time across every worker of every pod:
# each worker process hosts the reaper, and the sweep's work is the same
# fleet-wide set wherever it runs. The env suffix keeps co-deployed envs
# sharing one cache from locking each other out.
_SWEEP_LOCK_PREFIX = "agentswarm:reaper"

# Poll-path exception types that are infra flakes, not swarm defects: a
# single tick lost to the connection pool recovers on the next poll
# (orchestration.poll_interval), and no dispatch is lost — a READY row
# stays claimable, and a LEASED row is reclaimed on lease expiry without the
# D40 breaker counting it (nothing was committed). Logged with a
# `transient=true` marker instead of assuming swarm damage. Matched by type
# NAME so this module stays free of DB-driver imports.
_TRANSIENT_POLL_ERRORS = frozenset((
    "PoolError",
    "OperationalError",
    "InterfaceError",
    "DatabaseError",
    "TimeoutError",
    "DeadlockDetected",
    "LockWaitTimeout",
))

# Consecutive failed ticks after which the poll loop stops treating the
# failure as a one-off and logs at error — a sustained outage must not look
# identical to a single blip (default poll 2s => ~10s).
_POLL_FAILURE_ALERT_TICKS = 5

# Lease-renewal thread: bounded join on shutdown. The thread only does a
# short sync DB update per in-flight run, so 5s is generous headroom; a
# hung join must never wedge drain past its abort window.
_LEASE_THREAD_JOIN_MAX_SECONDS = 5.0


def _now_ms() -> int:
    return int(time.time() * 1000)


class AgentSwarmWorker(LifecycleBase):

    def __init__(
        self,
        config: AgentSwarmConfig,
        handler: SwarmRunHandler,
        dispatch_repo: Any,
        run_repo: Any = None,
        guard_repo: Any = None,
        attempt_repo: Any = None,
        cache: CachePlugin | None = None,
        handler_factory: Callable[[], SwarmRunHandler] | None = None,
        run_bridges: RunBridgeProtocol | None = None,
    ) -> None:
        # handler_factory builds a handler bound to a FRESH runtime, so each run
        # gets its own work queue, upstream breaker and claim epoch. Without it
        # every run shares one runtime: a burst inside one run trips the shared
        # breaker and sheds another run's agents, and the pod is capped at one
        # run's ``max_width`` no matter how many runs are waiting. ``handler``
        # stays for embedded uses and tests that inject a single one.
        # run_repo/guard_repo host the maintenance reaper (async-run-and-
        # -resume 4.1). None keeps the pre-reaper constructor surface working
        # for embedded uses that opt out of the sweep — the DI composition
        # root always passes both, so production always sweeps.
        # attempt_repo backs the terminal-cleanup reconciliation leg; None
        # skips only that leg. cache, when given, serializes sweeps fleet-wide
        # through a distributed lock; None sweeps unlocked.
        self._config = config
        self._handler = handler
        self._handler_factory = handler_factory
        # Per-run handlers, each wrapped around its own runtime. Keyed by
        # run_id and released when the run's slice ends, so the map only ever
        # holds the runs this worker is executing right now.
        self._run_handlers: dict[str, SwarmRunHandler] = {}
        # Dispatch coroutines running in the background. run_once no longer
        # awaits them (see run_once), so drain has to: these are the slices
        # whose leases the pod still holds.
        self._dispatch_tasks: set[asyncio.Task] = set()
        # Dispatches this worker runs at once. Runs share no execution state —
        # each has its own runtime — so overlapping them is safe; the bound
        # only stops one poll tick from opening unbounded work on a pod.
        # Distinct from ``tenant_limits.max_concurrent_runs``, which is
        # admission control and counts runs, not dispatches.
        orchestration = getattr(config, "orchestration", None)
        self._max_concurrent_runs = max(
            1, int(getattr(orchestration, "worker_concurrency", None)
                   or DEFAULT_WORKER_CONCURRENCY))
        self._dispatch_repo = dispatch_repo
        self._run_repo = run_repo
        self._guard_repo = guard_repo
        self._attempt_repo = attempt_repo
        self._cache = cache
        #: Per-run chat/platform pools, opened around each slice. Defaults to
        #: the no-op seam so an embedded worker (and every test that does not
        #: care about pools) runs without one.
        self._run_bridges = run_bridges or _NO_RUN_BRIDGES
        self._worker_id = uuid.uuid4().hex[:16]
        self._running = False
        self._task: asyncio.Task | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._maintenance_task: asyncio.Task | None = None
        self._inflight: dict[str, dict] = {}
        # Lease renewal runs on a dedicated wall-clock thread so slice work
        # starving the asyncio loop cannot lapse a lease and hand the dispatch to
        # a peer's reclaim. Every _inflight access is serialized by _inflight_lock.
        self._inflight_lock = threading.Lock()
        self._lease_thread: threading.Thread | None = None
        self._lease_stop = threading.Event()
        self._loop_ref: asyncio.AbstractEventLoop | None = None
        # Poll-tick failure streak: consecutive run_once() failures, reset by
        # any successful tick; drives the sustained-outage escalation.
        self._poll_failures = 0

    def _maintenance_enabled(self) -> bool:
        return (
            self._config.maintenance.enabled
            and self._run_repo is not None
            and self._guard_repo is not None
            and self._attempt_repo is not None
        )

    async def startup(self) -> None:
        if not self._config.enabled:
            logger.info("[agentswarm][worker] disabled, not starting")
            return
        self._running = True
        logger.info("[agentswarm][worker] started worker_id=%s", self._worker_id)
        self._loop_ref = asyncio.get_running_loop()
        self._lease_stop.clear()
        self._lease_thread = threading.Thread(
            target=self._lease_renewal_loop,
            name=f"agentswarm-lease-{self._worker_id}",
            daemon=True,
        )
        self._lease_thread.start()
        self._task = asyncio.create_task(self._loop())
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        if self._maintenance_enabled():
            self._maintenance_task = asyncio.create_task(self._maintenance_loop())
            logger.info(
                "[agentswarm][worker] maintenance reaper started interval=%ss "
                "lock=%s worker_id=%s",
                self._config.maintenance.reaper_interval_seconds,
                "on" if self._cache is not None else "off", self._worker_id,
            )

    async def shutdown(self) -> None:
        """Graceful drain (12.2, §9.3 / D34).

        State machine:

        1. stop claiming — ``_running=False``: the poll loop exits after
           its current iteration; dispatches already claimed by that iteration
           still complete normally.
        2. grace wait — up to ``config.drain.grace_seconds`` for in-flight
           ``handle_slice`` calls to finish. The dedicated lease-renewal
           thread keeps renewing in-flight leases while ``_inflight`` is
           non-empty (and the heartbeat loop keeps the drain life-cycle
           alive), so a healthy drain does not lose claims to lease expiry.
           Tracked via ``self._inflight``.
        3. cooperative abort — grace expired with slices still in flight:
           signal ``set_slice_lost(True)`` per in-flight run so the slice
           unwinds through its checkpoint+release path (the dispatch is
           rescheduled for reclaim, no partial writes persisted), then
           join a bounded short window.
        4. hard cancel — anything still unwinding after the abort window
           is cancelled, as before (D23).

        Deploy lead time must be >= slice budget + lease
        (``orchestration.slice_max_seconds`` + ``orchestration.lease_seconds``).
        No signal handler is installed here: the app shutdown hook calls
        this method; the intended stop-claiming signal is recorded in
        ``config.drain.stop_claiming_signal`` for the operations runbook.
        """
        logger.info("[agentswarm][worker] draining worker_id=%s", self._worker_id)
        self._running = False
        # 4.1: the reaper holds no claims and renews nothing — there is
        # nothing to drain — so it is cancelled outright, before the poll
        # ladder, and never re-enqueues work into a pod that is leaving.
        maintenance_task = self._maintenance_task
        if maintenance_task is not None:
            maintenance_task.cancel()
            try:
                await maintenance_task
            except asyncio.CancelledError:
                pass
        loop_task = self._task
        if loop_task is not None:
            grace = self._config.drain.grace_seconds
            done, pending = await asyncio.wait(
                {loop_task}, timeout=max(0.0, grace),
            )
            if pending:
                for run_id in self._inflight_snapshot():
                    self._live_handler(run_id).set_slice_lost(True, run_id)
                abort_join = min(grace, _ABORT_JOIN_MAX_SECONDS)
                _, still_pending = await asyncio.wait(
                    {loop_task}, timeout=max(0.0, abort_join),
                )
                if still_pending:
                    logger.warning(
                        "[agentswarm][worker] drain abort timed out, cancelling %d in-flight run(s)",
                        self._inflight_count(),
                    )
                    loop_task.cancel()
                    try:
                        await loop_task
                    except asyncio.CancelledError:
                        pass
            if loop_task.done():
                self._consume(loop_task)
        # Background dispatch tasks hold the pod's leases: the poll loop no
        # longer awaits them, so drain must. Same ladder as the loop task —
        # grace to finish, cooperative slice_lost to unwind, then cancel.
        await self._await_dispatch_tasks(
            grace=self._config.drain.grace_seconds)
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            try:
                await self._heartbeat_task
            except asyncio.CancelledError:
                pass
        self._stop_lease_thread()
        logger.info("[agentswarm][worker] stopped worker_id=%s", self._worker_id)

    def _stop_lease_thread(self) -> None:
        thread = self._lease_thread
        if thread is None:
            return
        self._lease_stop.set()
        thread.join(timeout=_LEASE_THREAD_JOIN_MAX_SECONDS)
        if thread.is_alive():
            logger.warning(
                "[agentswarm][worker] lease renewal thread did not exit within %ss",
                _LEASE_THREAD_JOIN_MAX_SECONDS,
            )
        self._lease_thread = None

    @staticmethod
    def _consume(task: asyncio.Task) -> None:
        try:
            task.exception()
        except asyncio.CancelledError:
            pass

    async def run_once(self) -> int:
        """Claim what is due and hand it off; return without waiting.

        Awaiting the claimed dispatches here serialised the pod ACROSS polls as
        well as within one: the poll loop could not start its next tick until
        every slice of the previous tick had finished, so a run that became
        ready one second later waited for the whole previous batch — and two
        runs never overlapped no matter how wide the executor was.

        Now the claim hands each dispatch to a background task and returns. The
        loop ticks again on schedule and picks up whatever became ready since,
        so slices genuinely overlap. Each run keeps its own runtime (see
        _handler_for), so overlapping runs share no execution state.

        Concurrency stays bounded: a dispatch is only claimed while fewer than
        ``worker_concurrency`` background slices are live, so the pod cannot
        accumulate unbounded work however fast dispatches arrive.
        """
        lease = self._config.orchestration.lease_seconds
        live = len(self._dispatch_tasks)
        headroom = self._max_concurrent_runs - live
        if headroom <= 0:
            return 0
        batch = min(self._config.orchestration.batch_size, headroom)
        reclaimed = await asyncio.to_thread(
            self._dispatch_repo.reclaim_batch, self._worker_id, batch * 2, lease
        )
        claimed = await asyncio.to_thread(
            self._dispatch_repo.claim_batch, self._worker_id, None, batch, lease
        )
        queued = [
            (d, True) for d in reclaimed
        ] + [
            (d, False) for d in claimed
        ]
        if not queued:
            return 0
        for dispatch, is_reclaim in queued:
            task = asyncio.create_task(
                self._run_dispatch(dispatch, reclaimed=is_reclaim))
            self._dispatch_tasks.add(task)
            task.add_done_callback(self._dispatch_tasks.discard)
        return len(queued)

    async def _run_dispatch(self, dispatch: dict, *, reclaimed: bool) -> None:
        run_id = dispatch["run_id"]
        tenant = dispatch["tenant"]
        epoch = dispatch["claim_epoch"]
        cancel = dispatch.get("cancel_requested", False)
        # One handler — and therefore one runtime — per run. The runtime owns
        # the work queue, the upstream breaker and the claim epoch; sharing it
        # across runs let one run's burst trip another run's agents.
        handler = self._handler_for(run_id)
        if reclaimed and dispatch.get("reclaims", 0) > self._config.orchestration.reclaim_max:
            # D40 circuit breaker: reclaim_max no-progress reclaims -> STUCK.
            await asyncio.to_thread(
                handler.force_stuck,
                run_id, tenant, epoch,
                f"reclaim circuit breaker: {dispatch['reclaims']} no-progress reclaims",
                self._worker_id,
            )
            self._release_handler(run_id)
            return
        self._mark_inflight(run_id, dispatch)
        # Open this run's own chat/platform pools for the slice, and close them
        # when it ends. Per run, because a chat leg can hold a thread for
        # bot_chat_timeout_seconds: on a shared pool one run's chats occupy
        # every thread and starve another run's creation.
        self._run_bridges.open(
            run_id, self._config.orchestration.max_width)
        try:
            outcome = await handler.handle_slice(
                    run_id, tenant, epoch, cancel, worker_id=self._worker_id,
                )
            logger.info(
                "[agentswarm][worker] run=%s outcome=%s", run_id, outcome
            )
        except Exception as exc:
            logger.exception("[agentswarm][worker] run=%s error=%s", run_id, exc)
            fenced = await asyncio.to_thread(
                handler.force_fail,
                run_id, tenant, epoch, str(exc), self._worker_id,
            )
            if not fenced:
                await asyncio.to_thread(
                    self._dispatch_repo.fail,
                    run_id, tenant, str(exc), self._worker_id, epoch,
                )
        finally:
            self._clear_inflight(run_id)
            # The slice is over: drop the handler so its runtime — and the
            # consumers it started — go with it, and close the pools the
            # subagents were using.
            self._release_handler(run_id)
            self._run_bridges.close(run_id)

    def _live_handler(self, run_id: str) -> SwarmRunHandler:
        """The handler driving ``run_id`` right now, or the injected fallback.

        Used by the out-of-band paths (lease lost, drain abort) which must not
        *create* a handler for a run the worker is not executing: creating one
        would spin up a runtime and its consumers for nothing.
        """
        if self._handler_factory is None:
            return self._handler
        return self._run_handlers.get(run_id) or self._handler

    async def _await_dispatch_tasks(self, grace: float) -> None:
        """Drain the background dispatch tasks before the pod leaves."""
        pending = set(self._dispatch_tasks)
        if not pending:
            return
        _, still = await asyncio.wait(pending, timeout=max(0.0, grace))
        if not still:
            return
        for run_id in self._inflight_snapshot():
            self._live_handler(run_id).set_slice_lost(True, run_id)
        _, still = await asyncio.wait(
            still, timeout=min(grace, _ABORT_JOIN_MAX_SECONDS))
        if still:
            logger.warning(
                "[agentswarm][worker] drain cancelling %d dispatch task(s)",
                len(still))
            for task in still:
                task.cancel()
            await asyncio.gather(*still, return_exceptions=True)

    def _handler_for(self, run_id: str) -> SwarmRunHandler:
        """The handler bound to this run's own runtime.

        Falls back to the injected handler when no factory was supplied
        (embedded uses and tests), which preserves the pre-isolation shape.
        """
        if self._handler_factory is None:
            return self._handler
        handler = self._run_handlers.get(run_id)
        if handler is None:
            handler = self._handler_factory()
            self._run_handlers[run_id] = handler
        return handler

    def _release_handler(self, run_id: str) -> None:
        """Drop the run's handler once its slice is over.

        The handler owns the runtime that started this slice's consumers, so
        releasing it here is what keeps the map bounded: a worker only holds
        handlers for the runs it is executing.
        """
        self._run_handlers.pop(run_id, None)

    def _mark_inflight(self, run_id: str, dispatch: dict) -> None:
        with self._inflight_lock:
            self._inflight[run_id] = dispatch

    def _clear_inflight(self, run_id: str) -> None:
        with self._inflight_lock:
            self._inflight.pop(run_id, None)

    def _inflight_snapshot(self) -> dict[str, dict]:
        with self._inflight_lock:
            return dict(self._inflight)

    def _inflight_count(self) -> int:
        with self._inflight_lock:
            return len(self._inflight)

    def _lease_should_run(self) -> bool:
        with self._inflight_lock:
            have_inflight = bool(self._inflight)
        return (
            self._running
            or have_inflight
            or (self._task is not None and not self._task.done())
        )

    def _notify_slice_lost(self, run_id: str) -> None:
        loop = self._loop_ref
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._on_lease_lost, run_id)
        except RuntimeError:
            # Loop already closed during teardown; nothing to unwind.
            pass

    def _on_lease_lost(self, run_id: str) -> None:
        self._live_handler(run_id).set_slice_lost(True, run_id)
        self._clear_inflight(run_id)

    def _lease_renewal_loop(self) -> None:
        # Runs on a dedicated thread: renews leases on wall-clock time so a
        # CPU-bound slice starving the asyncio loop cannot let the lease lapse
        # and hand the dispatch to a peer's reclaim (the slice_lost root cause).
        lease = self._config.orchestration.lease_seconds
        while not self._lease_stop.is_set() and self._lease_should_run():
            self._renew_inflight_leases(lease)
            # Wall-clock wait, not asyncio.sleep: the whole point is that
            # this loop does not depend on the event loop being scheduled.
            if self._lease_stop.wait(self._lease_interval(lease)):
                break

    def _lease_interval(self, lease: int) -> float:
        return lease / 3.0

    def _renew_inflight_leases(self, lease: int) -> None:
        for run_id, dispatch in self._inflight_snapshot().items():
            try:
                ok = self._dispatch_repo.renew_lease(
                    run_id, dispatch["tenant"], self._worker_id, lease,
                    dispatch["claim_epoch"],
                )
            except Exception:
                logger.exception(
                    "[agentswarm][worker] lease renew failed for run=%s",
                    run_id,
                )
                continue
            if not ok:
                logger.warning(
                    "[agentswarm][worker] lease lost for run=%s (epoch=%d)",
                    run_id, dispatch["claim_epoch"],
                )
                self._notify_slice_lost(run_id)

    async def _loop(self) -> None:
        poll = self._config.orchestration.poll_interval
        jitter = self._config.orchestration.poll_jitter
        while self._running:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._poll_failures += 1
                self._log_poll_failure(exc)
            else:
                if self._poll_failures:
                    logger.info(
                        "[agentswarm][worker] poll recovered after %d failed "
                        "tick(s) worker_id=%s",
                        self._poll_failures, self._worker_id,
                    )
                    self._poll_failures = 0
            delay = poll + random.uniform(-jitter, jitter)
            await asyncio.sleep(max(0.0, delay))

    def _log_poll_failure(self, exc: Exception) -> None:
        """Report a failed poll tick with the classification its type deserves.

        A transient infra failure is expected to clear on the next tick, so
        it is not worth a stack trace per occurrence — but a SUSTAINED run of
        them is an outage, so the streak escalates to error. Anything not
        recognised keeps the original full-traceback shape: an unexpected
        exception is a defect and must stay maximally visible.
        """
        transient = type(exc).__name__ in _TRANSIENT_POLL_ERRORS
        sustained = self._poll_failures >= _POLL_FAILURE_ALERT_TICKS
        if transient and not sustained:
            logger.warning(
                "[agentswarm][worker] poll tick failed exc=%s transient=true "
                "tick=%d worker_id=%s: %s",
                type(exc).__name__, self._poll_failures, self._worker_id, exc,
            )
            return
        if transient:
            logger.error(
                "[agentswarm][worker] poll tick failed exc=%s transient=true "
                "tick=%d worker_id=%s (sustained, %d consecutive)",
                type(exc).__name__, self._poll_failures, self._worker_id,
                self._poll_failures,
            )
            return
        logger.exception(
            "[agentswarm][worker] poll tick failed exc=%s tick=%d worker_id=%s",
            type(exc).__name__, self._poll_failures, self._worker_id,
        )

    async def _heartbeat_loop(self) -> None:
        # Lifecycle keeper for the drain contract (12.2): it lives as long as
        # there is anything to keep alive — running, in-flight slices
        # unwinding, or the poll task holding claimed-but-unstarted dispatches —
        # so a healthy drain does not exit early and strand leases. Actual
        # lease renewal happens on _lease_renewal_loop, off this event loop,
        # so a CPU-bound slice cannot starve it into a reclaim.
        interval = self._config.orchestration.lease_seconds / 3.0
        while self._lease_should_run():
            await asyncio.sleep(interval)

    # ── 4.1/4.2: maintenance reaper (async-run-and-resume) ────────────

    async def _maintenance_loop(self) -> None:
        # Third worker task, alongside the poll loop and the heartbeat.
        # Jittered cadence with the module's existing idiom
        # (``poll + random.uniform(-jitter, jitter)``, reusing the
        # orchestration poll_jitter) so co-deployed pods decorrelate.
        interval = self._config.maintenance.reaper_interval_seconds
        jitter = self._config.orchestration.poll_jitter
        while self._running:
            try:
                acted = await self._sweep_once()
                if acted:
                    logger.info(
                        "[agentswarm][worker] reaper sweep acted on %d run(s)",
                        acted,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[agentswarm][worker] reaper sweep failed")
            delay = interval + random.uniform(-jitter, jitter)
            await asyncio.sleep(max(0.0, delay))

    async def _sweep_once(self) -> int:
        """One maintenance sweep, run by at most one worker per env at a time.

        Every sweep step is idempotent, so the lock only removes duplicate
        work: a busy lock skips this tick, and a cache outage sweeps unlocked
        — the behaviour before the lock existed — rather than leaving
        terminal runs uncleaned until the cache recovers.

        Each tick logs one line saying which of those happened, under the
        lock key, and a sweep that ran logs its start and its end, so the
        log shows that a sweep only ever starts after its lock is held.
        """
        if self._cache is None:
            return await self._sweep_unlocked()
        key = f"{_SWEEP_LOCK_PREFIX}:{get_current_env()}"
        ttl = max(30, int(self._config.maintenance.reaper_interval_seconds))
        try:
            token = await run_blocking(self._cache.acquire_lock_strict, key, ttl)
        except CacheLockInfrastructureError as exc:
            logger.warning(
                "[agentswarm][worker] reaper lock unavailable key=%s, sweeping "
                "unlocked worker_id=%s: %s", key, self._worker_id, exc,
            )
            return await self._logged_sweep(key, locked=False)
        if token is None:
            logger.info(
                "[agentswarm][worker] reaper lock held elsewhere key=%s, "
                "skipping tick worker_id=%s", key, self._worker_id,
            )
            return 0
        logger.info(
            "[agentswarm][worker] reaper lock acquired key=%s ttl=%ss "
            "worker_id=%s", key, ttl, self._worker_id,
        )
        try:
            return await self._logged_sweep(key, locked=True)
        finally:
            try:
                released = await run_blocking(self._cache.release_lock, key, token)
            except Exception:
                logger.warning(
                    "[agentswarm][worker] reaper lock release failed key=%s "
                    "worker_id=%s", key, self._worker_id, exc_info=True,
                )
            else:
                if released:
                    logger.info(
                        "[agentswarm][worker] reaper lock released key=%s "
                        "worker_id=%s", key, self._worker_id,
                    )
                else:
                    # release_lock's bool cannot say why: either the lease
                    # expired mid-sweep (the sweep outran the ttl, and another
                    # worker may have swept alongside, harmless as every step
                    # is idempotent), or the cache failed the release (the
                    # cache logs that itself, and the lock lapses at its ttl).
                    logger.warning(
                        "[agentswarm][worker] reaper lock not released (lease "
                        "expired or cache error) key=%s worker_id=%s",
                        key, self._worker_id,
                    )

    async def _logged_sweep(self, key: str, *, locked: bool) -> int:
        logger.info(
            "[agentswarm][worker] reaper sweep started key=%s locked=%s "
            "worker_id=%s", key, locked, self._worker_id,
        )
        started = time.monotonic()
        acted = await self._sweep_unlocked()
        logger.info(
            "[agentswarm][worker] reaper sweep finished key=%s locked=%s "
            "acted=%d elapsed_ms=%d worker_id=%s",
            key, locked, acted, int((time.monotonic() - started) * 1000),
            self._worker_id,
        )
        return acted

    async def _sweep_unlocked(self) -> int:
        page = 1
        acted = 0
        while True:
            runs = await run_blocking(
                self._run_repo.list_status_page,
                dm.RunStatus.RUNNING, page, _SWEEP_PAGE_SIZE,
            )
            for run in runs.items:
                acted += await self._reap_or_ignore(run)
            if page * runs.page_size >= runs.total:
                break
            page += 1
        if self._attempt_repo is not None:
            acted += await self._reconcile_terminal_cleanup()
            acted += await self._reconcile_live_run_cleanup()
        return acted

    async def _reconcile_terminal_cleanup(self) -> int:
        """Destroy personas of TERMINAL runs the slice paths never reached.

        A run becomes terminal by several routes: the slice's own
        ``_finalize*`` (which destroy inline), the reaper's age-off (which
        destroys here), or a crash between the terminal write and the
        inline destroy. This pass closes the last gap: any terminal run
        whose attempt ledger still holds a non-DESTROYED row gets the
        idempotent ``ensure_run_cleanup``. It converges — once every row
        is DESTROYED the run stops appearing actionable — so the sweep is
        safe to repeat forever across pods.

        The ledger query returns only the actionable runs, so a sweep costs
        one query per page of them — typically one empty query — rather
        than a probe per terminal run, a count that only ever grows.
        """
        acted = 0
        after_id = 0
        while True:
            runs = await run_blocking(
                self._attempt_repo.list_runs_with_undestroyed_bindings,
                _TERMINAL_RUN_STATUSES, after_id, _SWEEP_PAGE_SIZE,
            )
            for run in runs:
                await run_blocking(
                    self._handler.ensure_run_cleanup, run.run_id, run.tenant,
                )
                acted += 1
            if len(runs) < _SWEEP_PAGE_SIZE:
                return acted
            after_id = runs[-1].id

    async def _reconcile_live_run_cleanup(self) -> int:
        """Destroy spent personas of RUNNING runs the slice paths left behind.

        A run stays live for its whole wall clock, but each agent's persona
        lives one attempt (D-J). The attempt's own ``finally`` destroys it;
        when that fails — a platform delete error, or a pod gone between the
        result journal and the teardown — nothing else did, because the only
        other destroyer was the terminal pass. The persona then held its
        device and quota for the rest of the run.

        This pass closes that gap for live runs: the ledger query names runs
        with a settled, non-DESTROYED row (in-flight attempts have no result
        yet, parked ones are excluded by their own ledger spelling), and
        ``reconcile_live_run_cleanup`` destroys only those personas. It
        converges like the terminal pass — once every settled row is
        DESTROYED the run drops out — and the steady state is one indexed
        query per page whose per-run EXISTS probe never leaves the database,
        never a client-side probe per live run.
        """
        acted = 0
        after_id = 0
        while True:
            runs = await run_blocking(
                self._attempt_repo.list_runs_with_settled_undestroyed_bindings,
                after_id, _SWEEP_PAGE_SIZE,
            )
            for run in runs:
                await run_blocking(
                    self._handler.reconcile_live_run_cleanup,
                    run.run_id, run.tenant,
                )
                acted += 1
            if len(runs) < _SWEEP_PAGE_SIZE:
                return acted
            after_id = runs[-1].id

    def _fresh_run(self, run: dm.Run) -> bool:
        """One lease window of submit grace: run.create commits before the
        dispatch enqueue does, so a run inside this window may simply not have
        its dispatch row yet — re-enqueueing against it would race the
        submitter's own enqueue (whose failure compensates by failing the
        run). The grace is also the minimum time a healthy fleet needs to
        surface any dispatch row at all.
        """
        if not run.started_at:
            return False
        elapsed_ms = _now_ms() - int(run.started_at)
        return elapsed_ms < self._config.orchestration.lease_seconds * 1000.0

    def _wall_clock_expired(self, run: dm.Run) -> bool:
        """4.2 deadline source: the run's wall budget runs from
        ``run.started_at`` with the SAME budget the slice's
        TerminationEvaluator enforces
        (``orchestration.wall_clock_seconds``), so the reaper's forced
        TIMED_OUT and a rehydrated slice's own termination can never
        disagree. The dispatch row's ``deadline_at`` is deliberately NOT
        consulted: it mirrors the submit-sync wait budget
        (``max(slice_max_seconds, 1)`` computed at enqueue), not the
        run's wall clock — using it would kill healthy long runs
        because today it defaults to one slice budget from enqueue.
        """
        if not run.started_at:
            return False
        elapsed_ms = _now_ms() - int(run.started_at)
        return elapsed_ms >= self._config.orchestration.wall_clock_seconds * 1000.0

    async def _reap_or_ignore(self, run: dm.Run) -> int:
        try:
            if self._fresh_run(run):
                return 0
            dispatch = await run_blocking(
                self._dispatch_repo.get_run_dispatch, run.run_id, run.tenant,
            )
            if dispatch is not None and dispatch["status"] not in _DEAD_DISPATCH_STATUSES:
                # Claimable, interpreted exactly like the claim
                # predicates: READY claims once ready_at is due; LEASED
                # is held by a live owner or reclaimable on lease expiry
                # (the D40 breaker owns crash loops). The queue will act
                # without the reaper — stay silent.
                return 0
            if self._wall_clock_expired(run):
                return await self._expire_deadline_orphan(run, dispatch)
            return await self._requeue_orphan(run)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Retention-sweeper idiom: one bad run never wedges the sweep.
            logger.exception(
                "[agentswarm][worker] reaper probe failed for run=%s", run.run_id,
            )
            return 0

    async def _requeue_orphan(self, run: dm.Run) -> int:
        acted = await run_blocking(
            self._dispatch_repo.requeue_orphan, run.run_id, run.tenant,
            self._submit_deadline_seconds(run),
        )
        if acted:
            await self._emit_orphan_guard_event(run)
            logger.info(
                "[agentswarm][worker] reaper re-enqueued queue orphan run=%s",
                run.run_id,
            )
        return 1 if acted else 0

    async def _expire_deadline_orphan(self, run: dm.Run, dispatch: dict | None) -> int:
        """4.2 deadline leg: past-wall-clock orphans go terminal TIMED_OUT
        through the fenced ``update_status`` path (the same write
        force_stuck/force_fail use), freeing the tenant admission slot
        and the active idempotency key via the terminal-status handling.
        A no-row orphan gets the guarded requeue FIRST: the D28 fence
        only matches a dispatch row at the caller's epoch, so the reaper
        provisions its own fence. A claiming worker racing us bumps the
        epoch and our write matches nothing — the claimant's slice
        fires and owns the same TIMED_OUT through 4.4's
        past-deadline-still-claimable path. Bot teardown and message
        retention stay with the slice's terminal paths: the orphaned
        dispatch row is (re)marked terminal by a claim's already-terminal
        fast path, never re-runs.
        """
        if dispatch is None:
            await run_blocking(
                self._dispatch_repo.requeue_orphan, run.run_id, run.tenant,
                self._submit_deadline_seconds(run),
            )
            dispatch = await run_blocking(
                self._dispatch_repo.get_run_dispatch, run.run_id, run.tenant,
            )
            if dispatch is None:
                return 0
        ok = await run_blocking(
            self._run_repo.update_status,
            run.run_id, run.tenant, dm.RunStatus.TIMED_OUT,
            termination_reason=dm.TerminationReason.WALL_CLOCK,
            error="orphan reaper: wall-clock deadline expired",
            claim_epoch=dispatch["claim_epoch"],
        )
        if not ok:
            logger.info(
                "[agentswarm][worker] reaper age-off fenced out run=%s (a "
                "newer claim owns the outcome)",
                run.run_id,
            )
            return 0
        # The run is now terminal and will never be claimed again, so its
        # personas must be torn down HERE — the slice's terminal paths never
        # run for a run aged off by the reaper.
        # Repo-only teardown: see the note in the terminal-sweep loop above —
        # this must not build a per-run runtime for a run being reaped.
        await run_blocking(
            self._handler.ensure_run_cleanup, run.run_id, run.tenant,
        )
        await self._emit_orphan_guard_event(run)
        logger.info(
            "[agentswarm][worker] reaper aged off past-deadline orphan run=%s",
            run.run_id,
        )
        return 1

    def _submit_deadline_seconds(self, run) -> float:
        # The service's own enqueue semantics (service/impl.py):
        # max(slice_max_seconds, 1) — mirrored so a re-enqueued orphan
        # carries the same deadline_at contract as a fresh submit.
        slice_max = self._config.orchestration.slice_max_seconds
        budget = max(float(slice_max or 3600.0), 1.0)
        opts = getattr(run, "run_options", None)
        if opts is not None:
            budget = opts.resolved_slice_max(budget)
        return budget

    async def _emit_orphan_guard_event(self, run: dm.Run) -> None:
        await run_blocking(
            self._guard_repo.create,
            dm.GuardEvent(
                id=dm.EventId(uuid.uuid4().hex),
                run_id=run.run_id,
                tenant=run.tenant,
                agent_id=None,
                kind=dm.GuardKind.STUCK,
                details={"reason": "orphan"},
                created_at=dm.EpochMillis(_now_ms()),
            ),
        )
