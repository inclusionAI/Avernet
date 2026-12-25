"""Bounded scanner/worker pool: capacity, dedup, timeouts and metric facts."""

import asyncio
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness import (
    service as harness_service,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HARNESS_ACTOR,
    HarnessAction,
    HarnessActionKind,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.metrics import (
    EXTERNAL_CALL_SECONDS,
    InMemoryHarnessMetrics,
    OLDEST_UNOBSERVED_AGE_SECONDS,
    QUEUE_DEPTH,
    QUEUE_WAIT_SECONDS,
    TIMEOUT_TOTAL,
    UNKNOWN_DELIVERY_TOTAL,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.scheduler import (
    ColletHarnessScheduler,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.settings import (
    HarnessSettings,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    SessionRoute,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    InteractiveResult,
)
from agentclaw.community.utils.avernet_tenant import (
    avernet_tenant_scope,
    get_current_avernet_tenant,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def route(collet_id: int) -> SessionRoute:
    return SessionRoute(
        provider="openapi_bot",
        session_id=f"session-{collet_id}",
        bot_id=f"worker-{collet_id}",
        owner_id="owner",
        lifecycle_stage="online",
        run_id=f"run-{collet_id}",
    )


def action(collet_id: int, *, with_route: bool = False) -> HarnessAction:
    return HarnessAction(
        action_id=f"product-harness-v1:{collet_id}",
        collet_id=collet_id,
        rollout_id=collet_id,
        stage_id=collet_id,
        kind=HarnessActionKind.START_INTERVENTION,
        stage_name="z_design",
        route=route(collet_id) if with_route else None,
    )


class FakeRepository:
    def __init__(self, identities=(), *, probes=None, claims=None):
        self.identities = list(identities)
        self.probes = probes or {}
        self.claims = claims or {}
        self.scan_calls = []
        self.claim_calls = 0
        self.claim_sleep = 0.0
        self.observed_tenants = []
        self.observed_actors = []
        self.finished = []
        self.current_result = True

    def scan(self, after_id, limit, now):
        self.scan_calls.append((after_id, limit))
        return [collet for collet in self.identities if collet > after_id][:limit]

    def history_candidate(self, collet_id, now):
        self.observed_tenants.append(get_current_avernet_tenant())
        self.observed_actors.append(current_actor_context())
        return self.probes.get(collet_id)

    def claim(self, collet_id, now, *, expected=None):
        self.claim_calls += 1
        if self.claim_sleep:
            time.sleep(self.claim_sleep)
        value = self.claims.get(collet_id)
        return value() if callable(value) else value

    def claim_stale(self, collet_id, now, *, expected, last_message_at):
        return self.claim(collet_id, now, expected=expected)

    def is_current(self, action, now):
        return self.current_result

    def finish(self, action, outcome, detail):
        self.finished.append((action.collet_id, outcome, detail))


class FakeProducts:
    def __init__(self, delays=None):
        self.delays = delays or {}
        self.calls = []
        self.active = 0
        self.max_active = 0

    async def interactive(self, rollout_id, action_id, text):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            delay = self.delays.get(rollout_id, 0)
            if isinstance(delay, asyncio.Event):
                await delay.wait()
            elif delay:
                await asyncio.sleep(delay)
            self.calls.append((rollout_id, action_id, text))
            return InteractiveResult(AdjustTypeEnum.DO_NOTHING, "ok")
        finally:
            self.active -= 1


class FakeDelivery:
    def __init__(self, handler):
        self.handler = handler
        self.calls = 0
        self.seen_tenants = []

    async def get_session_messages(self, *args, **kwargs):
        self.calls += 1
        self.seen_tenants.append(get_current_avernet_tenant())
        session_id = args[0] if args else kwargs["session_id"]
        return await self.handler(session_id)


def harness(
    repository,
    *,
    products=None,
    delivery=None,
    settings=None,
    metrics=None,
    clock=lambda: NOW,
):
    return ColletHarness(
        repository,
        products or FakeProducts(),
        delivery,
        settings=settings,
        metrics=metrics or InMemoryHarnessMetrics(),
        clock=clock,
    )


@pytest.mark.asyncio
async def test_slow_history_read_does_not_block_other_candidates(monkeypatch):
    monkeypatch.setattr(harness_service, "_HISTORY_RETRY_DELAY", 0)
    release = asyncio.Event()
    probes = {1: action(1, with_route=True), 2: action(2, with_route=True)}

    async def read(session_id):
        if session_id == "session-1":
            await release.wait()
        return []

    products = FakeProducts()
    repo = FakeRepository(
        [1, 2],
        probes=probes,
        claims={1: action(1), 2: action(2)},
    )
    worker = harness(
        repo,
        products=products,
        delivery=FakeDelivery(read),
        settings=HarnessSettings(workers=2, queue_capacity=10),
    )
    started = asyncio.get_running_loop().time()
    summary = await worker.scan_once(limit=2)
    elapsed = asyncio.get_running_loop().time() - started
    assert summary["enqueued"] == 2
    # The tick only scanned and enqueued; it did not wait for the slow read.
    assert elapsed < 0.5
    for _ in range(100):
        if any(call[0] == 2 for call in products.calls):
            break
        await asyncio.sleep(0.01)
    assert any(call[0] == 2 for call in products.calls)
    assert not any(call[0] == 1 for call in products.calls)
    release.set()
    assert await worker.drain(2)
    await worker.aclose()


@pytest.mark.asyncio
async def test_queue_capacity_is_bounded_and_cursor_does_not_skip_refused_page():
    repo = FakeRepository([1, 2, 3], claims={1: action(1), 2: action(2), 3: action(3)})
    metrics = InMemoryHarnessMetrics()
    worker = harness(
        repo,
        settings=HarnessSettings(workers=1, queue_capacity=2),
        metrics=metrics,
    )
    summary = await worker.scan_once(limit=3)
    assert summary == {
        "scanned": 3,
        "enqueued": 0,
        "duplicates": 0,
        "deferred": 0,
        "queue_full": 3,
    }
    # The keyset cursor is absent (zero), so the refused page is rescanned.
    assert worker._after_ids == {}
    assert len(worker._workers) == 1
    await worker.aclose()

    wide = harness(
        repo,
        settings=HarnessSettings(workers=1, queue_capacity=10),
    )
    second = await wide.scan_once(limit=3)
    assert second["enqueued"] == 3
    assert list(wide._after_ids.values()) == [3]
    await wide.drain(2)
    await wide.aclose()


@pytest.mark.asyncio
async def test_queue_dedups_per_tenant_env_and_collet_while_in_flight():
    release = asyncio.Event()

    async def read(session_id):
        await release.wait()
        return []

    repo = FakeRepository([1], probes={1: action(1, with_route=True)})
    repo.claims[1] = action(1)
    delivery = FakeDelivery(read)
    worker = harness(
        repo,
        delivery=delivery,
        settings=HarnessSettings(workers=1, queue_capacity=10),
    )
    # A short page wraps the keyset cursor, so the same Collet is observed
    # again; the in-flight key must deduplicate it.
    with avernet_tenant_scope("tenant-a"):
        first = await worker.scan_once(limit=2)
    for _ in range(100):
        if delivery.calls:
            break
        await asyncio.sleep(0.01)
    with avernet_tenant_scope("tenant-a"):
        duplicate = await worker.scan_once(limit=2)
    with avernet_tenant_scope("tenant-b"):
        other_tenant = await worker.scan_once(limit=2)
    assert first["enqueued"] == 1
    assert duplicate == {
        "scanned": 1,
        "enqueued": 0,
        "duplicates": 1,
        "deferred": 0,
        "queue_full": 0,
    }
    assert other_tenant["enqueued"] == 1
    release.set()
    assert await worker.drain(2)
    await worker.aclose()


@pytest.mark.asyncio
async def test_scan_never_claims_and_worker_re_reads_facts():
    repo = FakeRepository([1, 2], claims={1: action(1), 2: action(2)})
    worker = harness(repo, settings=HarnessSettings(workers=2, queue_capacity=10))
    await worker.scan_once(limit=2)
    assert repo.claim_calls == 0
    assert repo.observed_actors == []
    assert await worker.drain(2)
    assert repo.claim_calls == 2
    assert repo.observed_actors == [HARNESS_ACTOR, HARNESS_ACTOR]
    await worker.aclose()


@pytest.mark.asyncio
async def test_observation_timeout_defers_instead_of_claiming_missing_work(monkeypatch):
    monkeypatch.setattr(harness_service, "_HISTORY_RETRY_DELAY", 0)

    async def read(session_id):
        raise TimeoutError("private")

    repo = FakeRepository([1], probes={1: action(1, with_route=True)}, claims={1: action(1)})
    metrics = InMemoryHarnessMetrics()
    worker = harness(
        repo,
        delivery=FakeDelivery(read),
        settings=HarnessSettings(workers=1, queue_capacity=10),
        metrics=metrics,
    )
    result = await worker.run_once(limit=1)
    assert result == {"scanned": 1, "sent": 0, "skipped": 1, "errors": 0}
    assert repo.claim_calls == 0
    assert metrics.counter_value(TIMEOUT_TOTAL, stage="observe") == 4
    assert metrics.histogram_values(EXTERNAL_CALL_SECONDS, call="observe")
    await worker.aclose()


@pytest.mark.asyncio
async def test_claim_timeout_is_an_isolated_error_and_does_not_send():
    repo = FakeRepository([1], claims={1: action(1)})
    repo.claim_sleep = 0.2
    products = FakeProducts()
    metrics = InMemoryHarnessMetrics()
    worker = harness(
        repo,
        products=products,
        settings=HarnessSettings(
            workers=1, queue_capacity=10, claim_timeout_seconds=0.05
        ),
        metrics=metrics,
    )
    result = await worker.run_once(limit=1)
    assert result == {"scanned": 1, "sent": 0, "skipped": 0, "errors": 1}
    assert products.calls == []
    assert metrics.counter_value(TIMEOUT_TOTAL, stage="claim") == 1
    await worker.aclose()


@pytest.mark.asyncio
async def test_cancelled_send_records_unknown_and_never_retries():
    repo = FakeRepository([1], claims={1: action(1)})
    started = asyncio.Event()

    class BlockingProducts:
        async def interactive(self, *args):
            started.set()
            await asyncio.Event().wait()

    metrics = InMemoryHarnessMetrics()
    worker = harness(
        repo,
        products=BlockingProducts(),
        settings=HarnessSettings(workers=1, queue_capacity=10),
        metrics=metrics,
    )
    task = asyncio.create_task(worker._send(action(1)))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert repo.finished == [(1, "unknown", "cancelled")]
    assert metrics.counter_value(UNKNOWN_DELIVERY_TOTAL) == 1
    await worker.aclose()


@pytest.mark.asyncio
async def test_worker_restores_each_tenants_trusted_scope(monkeypatch):
    monkeypatch.setattr(harness_service, "_HISTORY_RETRY_DELAY", 0)

    async def read(session_id):
        return []

    repo = FakeRepository([1], probes={1: action(1, with_route=True)})
    repo.claims[1] = action(1)
    worker = harness(
        repo,
        delivery=FakeDelivery(read),
        settings=HarnessSettings(workers=1, queue_capacity=10),
    )
    for tenant in ("tenant-a", "tenant-b"):
        with avernet_tenant_scope(tenant):
            await worker.run_once(limit=1)
    assert repo.observed_tenants == ["tenant-a", "tenant-b"]
    assert repo.observed_actors == [HARNESS_ACTOR, HARNESS_ACTOR]
    assert get_current_avernet_tenant() == "teamclaw"
    await worker.aclose()


@pytest.mark.asyncio
async def test_shutdown_withdraws_readiness_then_drains_within_deadline():
    repo = FakeRepository([1], claims={1: action(1)})
    products = FakeProducts(delays={1: asyncio.Event()})
    metrics = InMemoryHarnessMetrics()
    worker = harness(
        repo,
        products=products,
        settings=HarnessSettings(workers=1, queue_capacity=10),
        metrics=metrics,
    )
    readiness = SimpleNamespace(running=False)
    scheduler = ColletHarnessScheduler(worker, readiness, drain_timeout=0.1)
    await scheduler.startup()
    assert readiness.running is True
    await worker.scan_once(limit=1)
    for _ in range(100):
        if products.active:
            break
        await asyncio.sleep(0.01)
    started = asyncio.get_running_loop().time()
    await scheduler.shutdown()
    elapsed = asyncio.get_running_loop().time() - started
    assert readiness.running is False
    assert elapsed < 1.0
    assert worker._accepting is False
    assert worker._workers == []


@pytest.mark.asyncio
async def test_metrics_expose_all_six_runtime_facts(monkeypatch):
    monkeypatch.setattr(harness_service, "_HISTORY_RETRY_DELAY", 0)

    async def read(session_id):
        raise TimeoutError("private")

    repo = FakeRepository([1], probes={1: action(1, with_route=True)}, claims={1: action(1)})
    metrics = InMemoryHarnessMetrics()
    worker = harness(
        repo,
        delivery=FakeDelivery(read),
        settings=HarnessSettings(workers=1, queue_capacity=10),
        metrics=metrics,
    )
    await worker.run_once(limit=1)
    await worker._record_unknown(action(1), "test")
    await worker.aclose()
    names = {key[0] for key in metrics.gauges} | {
        key[0] for key in metrics.histograms
    } | {key[0] for key in metrics.counters}
    assert {
        QUEUE_WAIT_SECONDS,
        QUEUE_DEPTH,
        OLDEST_UNOBSERVED_AGE_SECONDS,
        EXTERNAL_CALL_SECONDS,
        TIMEOUT_TOTAL,
        UNKNOWN_DELIVERY_TOTAL,
    } <= names


@pytest.mark.asyncio
async def test_stress_keeps_concurrency_and_queue_bounded():
    identities = list(range(1, 101))
    repo = FakeRepository(identities, claims={i: action(i) for i in identities})
    products = FakeProducts(delays={1: 0.2, **{i: 0.01 for i in identities[1:]}})
    worker = harness(
        repo,
        products=products,
        settings=HarnessSettings(workers=4, queue_capacity=200),
    )
    started = asyncio.get_running_loop().time()
    summary = await worker.scan_once(limit=100)
    assert summary["enqueued"] == 100
    assert await worker.drain(5)
    elapsed = asyncio.get_running_loop().time() - started
    assert products.max_active <= 4
    assert products.max_active >= 2
    assert len(products.calls) == 100
    # Serial baseline is at least 0.2 + 99*0.01 = 1.19s; four workers are
    # well under this bound even on a slow CI box.
    assert elapsed < 1.0
    await worker.aclose()


@pytest.mark.asyncio
async def test_changed_facts_while_queued_reject_the_old_claim():
    repo = FakeRepository([1], claims={1: None})
    products = FakeProducts()
    worker = harness(
        repo,
        products=products,
        settings=HarnessSettings(workers=1, queue_capacity=10),
    )
    result = await worker.run_once(limit=1)
    assert result == {"scanned": 1, "sent": 0, "skipped": 1, "errors": 0}
    assert products.calls == []
    await worker.aclose()


@pytest.mark.asyncio
async def test_mode_recovery_keeps_its_own_capacity_while_workers_are_busy():
    class Recovery:
        def __init__(self):
            self.calls = 0

        async def recover_due(self, now, limit):
            self.calls += 1
            return 0

    repo = FakeRepository([1], claims={1: action(1)})
    products = FakeProducts(delays={1: asyncio.Event()})
    recovery = Recovery()
    worker = ColletHarness(
        repo,
        products,
        None,
        mode_recovery=recovery,
        settings=HarnessSettings(workers=1, queue_capacity=10),
        metrics=InMemoryHarnessMetrics(),
        clock=lambda: NOW,
    )
    await worker.scan_once(limit=2)
    for _ in range(100):
        if products.active:
            break
        await asyncio.sleep(0.01)
    # The scanner task is independent of the saturated worker; a second tick
    # still runs pending-mode recovery and only deduplicates the candidate.
    summary = await worker.scan_once(limit=2)
    assert summary["duplicates"] == 1
    assert recovery.calls == 2
    await worker.aclose()


@pytest.mark.asyncio
async def test_pre_send_ownership_check_rejects_stale_action_without_sending():
    repo = FakeRepository([1], claims={1: action(1)})
    repo.current_result = False
    products = FakeProducts()
    worker = harness(
        repo,
        products=products,
        settings=HarnessSettings(workers=1, queue_capacity=10),
    )
    result = await worker.run_once(limit=1)
    assert result == {"scanned": 1, "sent": 0, "skipped": 1, "errors": 0}
    assert repo.finished == [(1, "skipped", "stale_before_delivery")]
    assert products.calls == []
    await worker.aclose()
