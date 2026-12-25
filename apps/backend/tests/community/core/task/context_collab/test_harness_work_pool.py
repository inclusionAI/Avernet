"""Bounded scanner/worker split: queue discipline, timeouts and lifecycle order."""

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationSchedulerReadiness,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness import (
    service as harness_service,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HARNESS_ACTOR,
    HarnessAction,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessActionKind as K,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.scheduler import (
    ColletHarnessScheduler,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.settings import (
    HarnessWorkPoolSettings,
)
from agentclaw.community.utils.avernet_tenant import (
    avernet_tenant_scope,
    get_current_avernet_tenant,
)

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


def action(collet_id: int, kind: K = K.ASK_PROGRESS, *, route: bool = False):
    return HarnessAction(
        action_id=f"product-harness-v1:{collet_id}:{kind.value}",
        collet_id=collet_id,
        rollout_id=100 + collet_id,
        stage_id=1,
        kind=kind,
        stage_name="z_design",
        route=(
            SimpleNamespace(
                provider="openapi_bot",
                session_id="session-1",
                bot_id="worker",
                owner_id="creator",
                lifecycle_stage="online",
            )
            if route
            else None
        ),
    )


class FakeRepo:
    """In-memory repository recording scope, claims and outcomes."""

    def __init__(self, actions=None, probes=None, ids=None, *, finish_delay=0.0):
        self.actions = actions or {}
        self.probes = probes or {}
        self.ids = ids or {}
        self.finish_delay = finish_delay
        self.scan_after: list[int] = []
        self.claims: list[tuple[int, str, object]] = []
        self.claim_expected: list[object] = []
        self.finished: list[tuple[str, str, str]] = []
        self.is_current_calls = 0
        self._claimed: set[int] = set()

    def scan(self, after_id: int, limit: int, now: datetime) -> list[int]:
        self.scan_after.append(after_id)
        tenant = get_current_avernet_tenant()
        candidates = [value for value in self.ids.get(tenant, ()) if value > after_id]
        return candidates[:limit]

    def history_candidate(self, collet_id: int, now: datetime):
        return self.probes.get(collet_id)

    def claim(self, collet_id: int, now: datetime, *, expected=None):
        self.claims.append(
            (collet_id, get_current_avernet_tenant(), current_actor_context())
        )
        self.claim_expected.append(expected)
        if collet_id in self._claimed:
            raise AssertionError("a claimed action must never be re-claimed")
        candidate = self.actions.get(collet_id)
        if candidate is None:
            return None
        self._claimed.add(collet_id)
        return candidate

    def claim_stale(self, collet_id, now, *, expected, last_message_at):
        return None

    def is_current(self, action, now) -> bool:
        self.is_current_calls += 1
        return True

    def finish(self, action, outcome, detail) -> None:
        if self.finish_delay:
            time.sleep(self.finish_delay)
        self.finished.append((action.action_id, outcome, detail))


class FakeDelivery:
    def __init__(self, *, messages=None, observe_delay=0.0, events=None, gate=None):
        self.messages = messages or []
        self.observe_delay = observe_delay
        self.events = events if events is not None else []
        self.gate = gate
        self.observe_calls = 0
        self.send_calls = 0

    async def get_session_messages(self, *args, **kwargs):
        self.observe_calls += 1
        self.events.append("observe_start")
        if self.gate is not None:
            await self.gate.wait()
        if self.observe_delay:
            await asyncio.sleep(self.observe_delay)
        self.events.append("observe_end")
        return self.messages

    async def send_message(self, **kwargs):
        self.send_calls += 1
        self.events.append("send")
        return SimpleNamespace(run_id="run-1", session_id=kwargs["metadata"]["session_id"])


class FakeProducts:
    def __init__(self, *, delay=0.0, events=None):
        self.delay = delay
        self.events = events if events is not None else []
        self.calls = 0

    async def interactive(self, rollout_id, action_id, message):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        self.events.append("interactive")
        return SimpleNamespace(type=SimpleNamespace(value="DO_NOTHING"))


def settings(**overrides) -> HarnessWorkPoolSettings:
    values = {
        "workers": 2,
        "queue_capacity": 8,
        "observe_timeout_seconds": 2.0,
        "claim_timeout_seconds": 2.0,
        "send_timeout_seconds": 2.0,
        "scan_timeout_seconds": 2.0,
        "scan_budget_seconds": 5.0,
        "drain_timeout_seconds": 5.0,
    }
    values.update(overrides)
    return HarnessWorkPoolSettings(**values)


async def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition did not become true in time")


# -- capacity configuration ------------------------------------------------


def test_settings_are_bounded_by_db_and_external_api_capacity():
    with pytest.raises(ContextCollabValidationError):
        HarnessWorkPoolSettings(workers=9, db_pool_limit=8)
    with pytest.raises(ContextCollabValidationError):
        HarnessWorkPoolSettings(workers=5, external_api_concurrency_limit=4)
    with pytest.raises(ContextCollabValidationError):
        HarnessWorkPoolSettings(queue_capacity=2048, external_api_queue_limit=1024)
    with pytest.raises(ContextCollabValidationError):
        HarnessWorkPoolSettings(workers=0)
    with pytest.raises(ContextCollabValidationError):
        HarnessWorkPoolSettings(scan_timeout_seconds=2.0, scan_budget_seconds=1.0)
    with pytest.raises(ContextCollabValidationError):
        HarnessWorkPoolSettings(observe_timeout_seconds=0)


def test_settings_read_environment_overrides_and_reject_malformed_values():
    assert HarnessWorkPoolSettings.from_env({}).workers == 4
    parsed = HarnessWorkPoolSettings.from_env(
        {
            "CONTEXT_COLLAB_HARNESS_WORKERS": "2",
            "CONTEXT_COLLAB_HARNESS_QUEUE_CAPACITY": "32",
            "CONTEXT_COLLAB_HARNESS_OBSERVE_TIMEOUT_SECONDS": "1.5",
        }
    )
    assert (parsed.workers, parsed.queue_capacity) == (2, 32)
    assert parsed.observe_timeout_seconds == 1.5
    with pytest.raises(ContextCollabValidationError):
        HarnessWorkPoolSettings.from_env({"CONTEXT_COLLAB_HARNESS_WORKERS": "two"})
    with pytest.raises(ContextCollabValidationError):
        HarnessWorkPoolSettings.from_env(
            {"CONTEXT_COLLAB_HARNESS_QUEUE_CAPACITY": "4.5"}
        )


# -- slow requests do not block other workers ------------------------------


@pytest.mark.asyncio
async def test_slow_history_read_does_not_block_another_worker():
    gate = asyncio.Event()
    events: list[str] = []
    repo = FakeRepo(
        actions={1: action(1, K.LONG_RUN_INTERVENTION), 2: action(2, K.LONG_RUN_INTERVENTION)},
        probes={1: action(1, K.MISSING_WORK_INTERVENTION, route=True)},
        ids={"teamclaw": [1, 2]},
    )
    delivery = FakeDelivery(messages=[], events=events, gate=gate)
    products = FakeProducts(events=events)
    harness = ColletHarness(
        repo,
        products,
        delivery,
        clock=lambda: NOW,
        settings=settings(workers=2, observe_timeout_seconds=5.0),
    )
    result = await harness.scan_once()
    assert result["enqueued"] == 2
    # The ordinary candidate must be sent while the other one is still waiting.
    await wait_for(lambda: "interactive" in events)
    assert "observe_end" not in events
    gate.set()
    await wait_for(lambda: harness.metrics_snapshot()["harness.job.sent"] == 2)
    assert events.index("interactive") < events.index("observe_end")
    await harness.shutdown()


# -- queue admission and cursor discipline ---------------------------------


@pytest.mark.asyncio
async def test_full_queue_stops_scanning_without_advancing_past_candidates():
    repo = FakeRepo(
        actions={
            1: action(1, K.LONG_RUN_INTERVENTION),
            2: action(2, K.LONG_RUN_INTERVENTION),
            3: action(3, K.LONG_RUN_INTERVENTION),
        },
        ids={"teamclaw": [1, 2, 3]},
    )
    harness = ColletHarness(
        repo,
        FakeProducts(),
        None,
        clock=lambda: NOW,
        settings=settings(workers=1, queue_capacity=1),
    )
    first = await harness.scan_once(limit=3)
    assert first["enqueued"] == 1
    assert first["stopped"] == "queue_full"
    assert repo.scan_after == [0]
    # Only accepted candidates move the cursor: candidate 2 was never arranged.
    assert harness._after_ids[("teamclaw", "dev")] == 1
    await wait_for(lambda: not harness._scheduled_keys)

    second = await harness.scan_once(limit=3)
    assert repo.scan_after == [0, 1]
    assert second["enqueued"] == 1
    await harness.shutdown()


@pytest.mark.asyncio
async def test_scan_budget_exhaustion_keeps_the_cursor(monkeypatch):
    repo = FakeRepo(actions={1: action(1, K.LONG_RUN_INTERVENTION)}, ids={"teamclaw": [1]})
    harness = ColletHarness(
        repo,
        FakeProducts(),
        None,
        clock=lambda: NOW,
        settings=settings(workers=1, queue_capacity=8, scan_timeout_seconds=0.01,
                          scan_budget_seconds=0.01),
    )
    ticks = iter([0.0, 0.0, 100.0])
    monkeypatch.setattr(harness_service.time, "perf_counter", lambda: next(ticks))
    result = await harness.scan_once()
    assert result["stopped"] == "scan_budget"
    assert result["enqueued"] == 0
    assert ("teamclaw", "dev") not in harness._after_ids
    await harness.shutdown()


@pytest.mark.asyncio
async def test_same_tenant_env_collet_is_deduplicated_in_one_process():
    repo = FakeRepo(actions={1: action(1, K.LONG_RUN_INTERVENTION)}, ids={"teamclaw": [1, 1]})
    harness = ColletHarness(
        repo, FakeProducts(), None, clock=lambda: NOW,
        settings=settings(workers=1, queue_capacity=8),
    )
    await harness.scan_once()
    assert harness.metrics_snapshot()["harness.queue.deduplicated"] == 1
    await wait_for(lambda: not harness._scheduled_keys)
    assert [claim[0] for claim in repo.claims] == [1]
    await harness.shutdown()


# -- distinct timeout semantics -------------------------------------------


@pytest.mark.asyncio
async def test_observation_timeout_is_not_an_empty_session(monkeypatch):
    monkeypatch.setattr(harness_service, "_HISTORY_RETRY_DELAY", 0)
    repo = FakeRepo(
        probes={1: action(1, K.MISSING_WORK_INTERVENTION, route=True)},
        ids={"teamclaw": [1]},
    )
    delivery = FakeDelivery(observe_delay=0.05)
    products = FakeProducts()
    harness = ColletHarness(
        repo, products, delivery, clock=lambda: NOW,
        settings=settings(workers=1, observe_timeout_seconds=0.01),
    )
    result = await harness.run_once()
    assert result == {"scanned": 1, "sent": 0, "skipped": 1, "errors": 0}
    assert delivery.observe_calls == 4
    # The fall-through ordinary claim never carried the pre-read probe: an
    # untrusted observation cannot authorize the history-derived action.
    assert repo.claim_expected == [None]
    assert products.calls == 0
    metrics = harness.metrics_snapshot()
    assert metrics["harness.observe.timeouts"] == 4
    assert metrics.get("harness.unknown_delivery", 0) == 0


@pytest.mark.asyncio
async def test_send_timeout_persists_unknown_and_never_resends():
    repo = FakeRepo(actions={1: action(1, K.LONG_RUN_INTERVENTION)}, ids={"teamclaw": [1]})
    products = FakeProducts(delay=0.05)
    harness = ColletHarness(
        repo, products, None, clock=lambda: NOW,
        settings=settings(workers=1, send_timeout_seconds=0.01),
    )
    result = await harness.run_once()
    assert result["errors"] == 1
    assert repo.finished == [
        (action(1, K.LONG_RUN_INTERVENTION).action_id, "unknown", "send_timeout")
    ]
    metrics = harness.metrics_snapshot()
    assert metrics["harness.send.timeouts"] == 1
    assert metrics["harness.unknown_delivery"] == 1
    # The durable claim fences the interrupted action: no second send attempt.
    assert (await harness.run_once())["sent"] == 0
    assert products.calls == 1
    assert len(repo.finished) == 1


@pytest.mark.asyncio
async def test_successful_send_records_send_latency_metrics():
    repo = FakeRepo(actions={1: action(1, K.LONG_RUN_INTERVENTION)}, ids={"teamclaw": [1]})
    products = FakeProducts(delay=0.002)
    harness = ColletHarness(
        repo, products, None, clock=lambda: NOW,
        settings=settings(workers=1, send_timeout_seconds=1.0),
    )
    assert (await harness.run_once())["sent"] == 1
    metrics = harness.metrics_snapshot()
    assert metrics["harness.send.count"] == 1
    assert metrics["harness.send.ms"] >= 0
    assert metrics["harness.send.max_ms"] >= 0
    assert metrics.get("harness.send.timeouts", 0) == 0


@pytest.mark.asyncio
async def test_provider_timeout_counts_as_send_timeout():
    class TimingOutProducts(FakeProducts):
        async def interactive(self, rollout_id, action_id, message):
            self.calls += 1
            raise TimeoutError("private provider timeout")

    repo = FakeRepo(actions={1: action(1, K.LONG_RUN_INTERVENTION)}, ids={"teamclaw": [1]})
    products = TimingOutProducts()
    harness = ColletHarness(
        repo, products, None, clock=lambda: NOW,
        settings=settings(workers=1, send_timeout_seconds=1.0),
    )
    result = await harness.run_once()
    assert result["errors"] == 1
    metrics = harness.metrics_snapshot()
    assert metrics["harness.send.timeouts"] == 1
    assert metrics["harness.unknown_delivery"] == 1
    assert metrics["harness.send.count"] == 1
    assert repo.finished == [
        (action(1, K.LONG_RUN_INTERVENTION).action_id, "unknown", "send_timeout")
    ]


@pytest.mark.asyncio
async def test_slow_result_write_after_successful_send_is_not_unknown():
    # The external send returns immediately; the ledger write outlives the
    # send timeout but stays inside the claim timeout. It must be recorded as
    # "sent", never rewritten as unknown/send_timeout.
    repo = FakeRepo(
        actions={1: action(1, K.LONG_RUN_INTERVENTION)},
        ids={"teamclaw": [1]},
        finish_delay=0.05,
    )
    products = FakeProducts()
    harness = ColletHarness(
        repo, products, None, clock=lambda: NOW,
        settings=settings(
            workers=1,
            send_timeout_seconds=0.01,
            claim_timeout_seconds=1.0,
        ),
    )
    assert (await harness.run_once())["sent"] == 1
    assert repo.finished == [
        (action(1, K.LONG_RUN_INTERVENTION).action_id, "sent", "DO_NOTHING")
    ]
    metrics = harness.metrics_snapshot()
    assert metrics["harness.send.count"] == 1
    assert metrics.get("harness.send.timeouts", 0) == 0
    assert metrics.get("harness.unknown_delivery", 0) == 0


# -- worker reuse never leaks tenant/actor ---------------------------------


@pytest.mark.asyncio
async def test_worker_reuse_restores_each_items_tenant_and_actor():
    repo = FakeRepo(
        actions={1: action(1, K.LONG_RUN_INTERVENTION), 2: action(2, K.LONG_RUN_INTERVENTION)},
        ids={"tenant-a": [1], "tenant-b": [2]},
    )
    harness = ColletHarness(
        repo, FakeProducts(), None, clock=lambda: NOW,
        settings=settings(workers=1, queue_capacity=8),
    )
    await harness.start()
    with avernet_tenant_scope("tenant-a"):
        assert (await harness.scan_once())["enqueued"] == 1
    await wait_for(lambda: len(repo.claims) == 1)
    with avernet_tenant_scope("tenant-b"):
        assert (await harness.scan_once())["enqueued"] == 1
    await wait_for(lambda: len(repo.claims) == 2)
    assert [claim[1] for claim in repo.claims] == ["tenant-a", "tenant-b"]
    assert all(claim[2] == HARNESS_ACTOR for claim in repo.claims)
    # The scanner's tenant does not leak back out of a worker.
    assert get_current_avernet_tenant() == "teamclaw"
    await harness.shutdown()


# -- lifecycle ordering and independent recovery capacity ------------------


@pytest.mark.asyncio
async def test_shutdown_withdraws_readiness_before_stopping_reception():
    readiness = CollaborationSchedulerReadiness()
    observed: list[bool] = []

    class Harness:
        async def scan_once(self):
            await asyncio.sleep(3600)

        async def shutdown(self):
            observed.append(readiness.running)

    scheduler = ColletHarnessScheduler(Harness(), readiness)
    await scheduler.startup()
    assert readiness.running is True
    await scheduler.shutdown()
    assert observed == [False]
    assert readiness.running is False


@pytest.mark.asyncio
async def test_mode_recovery_uses_its_own_capacity_not_the_worker_pool():
    release = asyncio.Event()

    class Recovery:
        def __init__(self):
            self.calls = 0
            self.started = asyncio.Event()

        async def recover_due(self, now, limit):
            self.calls += 1
            self.started.set()
            await release.wait()

    recovery = Recovery()
    repo = FakeRepo(actions={1: action(1, K.LONG_RUN_INTERVENTION)}, ids={"teamclaw": [1]})
    products = FakeProducts()
    harness = ColletHarness(
        repo, products, None, mode_recovery=recovery, clock=lambda: NOW,
        settings=settings(workers=1, queue_capacity=8),
    )
    started = time.monotonic()
    result = await harness.scan_once()
    assert time.monotonic() - started < 0.5
    assert result["enqueued"] == 1
    # A blocked recovery cannot starve a normal worker.
    await wait_for(lambda: products.calls == 1)
    await recovery.started.wait()
    assert harness.metrics_snapshot()["harness.mode_recovery.inflight"] == 1
    release.set()
    await harness.shutdown()
    assert harness.metrics_snapshot()["harness.mode_recovery.inflight"] == 0


# -- in-contract capacity smoke test ---------------------------------------


@pytest.mark.asyncio
async def test_capacity_bounds_hold_and_metrics_are_collected_under_load():
    """Forty candidates at the configured bounds: bounded depth, full delivery."""
    total = 40
    repo = FakeRepo(
        actions={i: action(i, K.LONG_RUN_INTERVENTION) for i in range(1, total + 1)},
        ids={"teamclaw": list(range(1, total + 1))},
    )
    products = FakeProducts(delay=0.002)
    harness = ColletHarness(
        repo,
        products,
        None,
        clock=lambda: NOW,
        settings=settings(workers=4, queue_capacity=8, send_timeout_seconds=5.0),
    )
    started = time.monotonic()
    scan_latencies: list[float] = []
    try:
        while products.calls < total:
            assert time.monotonic() - started < 5.0
            tick_started = time.perf_counter()
            await harness.scan_once(limit=50)
            scan_latencies.append((time.perf_counter() - tick_started) * 1000)
            await wait_for(lambda: not harness._scheduled_keys, timeout=3.0)
    finally:
        await harness.shutdown()
    elapsed = time.monotonic() - started

    metrics = harness.metrics_snapshot()
    print(
        "CAPACITY_EVIDENCE "
        f"jobs={total} workers=4 queue_capacity=8 "
        f"elapsed_s={elapsed:.3f} throughput_jobs_per_s={total / elapsed:.1f} "
        f"scan_ticks={len(scan_latencies)} "
        f"scan_max_ms={max(scan_latencies):.2f} "
        f"scan_total_ms={sum(scan_latencies):.2f} "
        f"queue_depth_max={metrics['harness.queue.depth_max']:.0f} "
        f"queue_wait_max_ms={metrics['harness.queue.wait.max_ms']:.2f} "
        f"send_max_ms={metrics.get('harness.send.max_ms', 0):.2f} "
        f"send_timeouts={metrics.get('harness.send.timeouts', 0):.0f} "
        f"unknown_delivery={metrics.get('harness.unknown_delivery', 0):.0f}"
    )
    assert products.calls == total
    assert metrics["harness.job.sent"] == total
    assert metrics["harness.queue.depth_max"] <= 8
    assert metrics["harness.queue.wait.count"] == total
    assert metrics["harness.queue.enqueued"] == total
    assert metrics.get("harness.claim.timeouts", 0) == 0
    assert metrics.get("harness.unknown_delivery", 0) == 0
    # The scan tick itself stays far below the worker processing time even when
    # the queue is saturated: the scanner never awaits provider IO.
    assert max(scan_latencies) < 100
    # A bounded pool completes this page far inside its budget; the exact value
    # is environment dependent, so only guard against an unbounded stall.
    assert elapsed < 5.0
