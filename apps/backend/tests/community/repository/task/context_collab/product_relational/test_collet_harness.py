"""Sidecar policy, SQL concurrency, input activity and real Product DI (offline)."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from injector import Injector

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.harness.contracts import (
    HARNESS_ACTOR,
    HarnessActionKind as K,
    MESSAGES,
)
from agentclaw.community.core.task.context_collab.harness.scheduler import (
    ColletHarnessScheduler,
)
from agentclaw.community.core.task.context_collab.harness.service import ColletHarness
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
    BotSendResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
    AdjustTypeEnum as A,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RolloutRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collet_harness import (
    SqlColletHarnessRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
    ColletRolloutRow,
    StageRolloutRow,
    EventRow,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
    InteractiveResult,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)
from agentclaw.community.kernel.lifecycle import discover_lifecycle_participants
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from tests.community.repository.task.context_collab.product_runtime_fakes import (
    FakeBot,
    LiveBots,
    FakeSender,
)

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


class HarnessBot(FakeBot):
    async def _send_message(self, *, bot_id, message, metadata, message_id=None):
        if metadata.get("product_capability") == "context-collab-harness@1":
            assert message_id
            return BotSendResult(str(uuid4()), metadata["session_id"])
        return await super()._send_message(
            bot_id=bot_id, message=message, metadata=metadata, message_id=message_id
        )


@pytest_asyncio.fixture
async def supervised(business, replanning_configs):
    h = business
    h.bot = HarnessBot("z_design", ("z_design", "a_build"), action="DO_NOTHING")
    h.injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    for port, value in (
        (NotifyMessagesProvider, FakeSender()),
        (DatabasePlugin, h.db),
        (BotRepository, LiveBots()),
        (TaskConfigRepositoryProtocol, replanning_configs),
        (OpenApiBotDeliveryPort, h.bot),
    ):
        h.injector.binder.bind(port, to=value)
    h.products = h.injector.get(ProductProfileServiceProtocol)
    h.adapter = h.injector.get(RolloutRepository)
    with actor_context_scope(h.owner):
        profile = await h.products.create_product_profile("harness-test", h.stages)
        h.collet = await h.products.create_product_collet(profile.id, "test task")
        h.rollout = h.adapter.get_collet(h.collet.id).current()
    h.profile = profile
    h.store = SqlColletHarnessRepository(h.repo)
    h.calls = []

    async def interactive(*args):
        h.calls.append((args, current_actor_context()))
        return await h.products.interactive(*args)

    h.interactive = AsyncMock(side_effect=interactive)
    h.harness = ColletHarness(
        h.store, SimpleNamespace(interactive=h.interactive), h.bot, clock=lambda: NOW
    )
    h.bot.send_message.reset_mock()
    return h


def age_state(h, age):
    """Advance time without guessing SQL TIMESTAMP timezone defaults."""
    with h.db.orm_session() as session:
        for row in session.query(EventRow).filter(
            EventRow.collab_context_id == f"product-v2:{h.collet.id}",
            EventRow.event_kind.in_(
                (
                    "product_runtime.collet.created",
                    "product_runtime.stage.successor_created",
                    "product_runtime.stage.dispatched",
                )
            ),
        ):
            row.gmt_create = NOW - age
            row.occurred_at = NOW - age


def age_creation(h, age):
    """Only the original Collet creation sets its 12-hour eligibility window."""
    with h.db.orm_session() as session:
        row = (
            session.query(EventRow)
            .filter_by(
                collab_context_id=f"product-v2:{h.collet.id}",
                event_kind="product_runtime.collet.created",
            )
            .one()
        )
        row.gmt_create = NOW - age
        row.occurred_at = NOW - age


def set_status(h, status, *, active=None):
    with h.db.orm_session() as session:
        session.get(ColletRow, h.collet.id).status = status.value
        session.get(ColletRolloutRow, h.rollout.rollout_id).status = status.value
        rows = (
            session.query(StageRolloutRow)
            .filter_by(collet_rollout_id=h.rollout.rollout_id)
            .order_by(StageRolloutRow.id)
            .all()
        )
        if status is S.CREATE:
            for row in rows:
                row.status = S.CREATE.value
                row.session_id = row.assignee_type = row.assignee_uuid = ""
            session.query(EventRow).filter_by(
                event_kind="product_runtime.stage.dispatched"
            ).delete()
        else:
            rows[0].status = (active or status).value


def audit(h, kind):
    with h.db.orm_session() as session:
        return [
            (row.event_id, row.payload, row.gmt_create)
            for row in session.query(EventRow).filter_by(event_kind=kind)
        ]


def age_activity(h, received_age, receipt_age=None):
    with h.db.orm_session() as session:
        for row in session.query(EventRow):
            if row.event_kind == "product_runtime.interaction.received":
                row.gmt_create = NOW - received_age
            elif (
                row.event_kind == "product_runtime.receipt" and receipt_age is not None
            ):
                row.gmt_create = NOW - receipt_age


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "seconds", "expected"),
    [
        (S.CREATE, 900, None),
        (S.CREATE, 901, K.START_INTERVENTION),
        (S.RUNNING, 7200, None),
        (S.RUNNING, 7201, K.ASK_PROGRESS),
        (S.RUNNING, 21600, K.ASK_PROGRESS),
        (S.RUNNING, 21601, K.LONG_RUN_INTERVENTION),
    ],
)
async def test_strict_thresholds_and_six_hour_priority(
    supervised, status, seconds, expected
):
    h = supervised
    if status is S.CREATE:
        set_status(h, status)
    age_state(h, timedelta(seconds=seconds))
    result = await h.harness.run_once()
    assert result == {
        "scanned": 1,
        "sent": int(expected is not None),
        "skipped": int(expected is None),
        "errors": 0,
    }
    if expected is K.ASK_PROGRESS:
        h.interactive.assert_not_awaited()
        call = h.bot.send_message.await_args.kwargs
        assert call["message"] == MESSAGES[expected]
        assert call["bot_id"] == "worker:creator"
        assert call["metadata"]["session_id"] == h.rollout.stages[0].session_id
        assert call["metadata"]["sender_options"] == {"from": "creator"}
        assert call["metadata"]["lifecycle_stage"] == "online"
        assert call["message_id"].startswith("product-harness-v1:")
        assert h.rollout.stages[-1].status is S.CREATE
        with actor_context_scope(h.owner):
            current = h.adapter.get_collet(h.collet.id)
        assert current.current().stages[0].session_id == h.rollout.stages[0].session_id
        assert current.records[0].route.run_id == h.rollout.stages[
            0
        ].session_id.removeprefix("session-")
    elif expected is not None:
        assert h.interactive.await_count == 1
        args, actor = h.calls[0]
        assert args[0] == h.rollout.rollout_id
        assert args[2] == MESSAGES[expected]
        assert actor == HARNESS_ACTOR
        assert not audit(h, "product_runtime.interaction.received")
    else:
        h.interactive.assert_not_awaited()
        h.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "idle", "expected"),
    [
        (S.CREATE, timedelta(minutes=30), K.START_INTERVENTION),
        (S.RUNNING, timedelta(hours=3), K.ASK_PROGRESS),
        (S.RUNNING, timedelta(hours=7), K.LONG_RUN_INTERVENTION),
    ],
)
@pytest.mark.parametrize(
    ("created_age", "eligible"),
    [
        (timedelta(hours=12) - timedelta(seconds=1), True),
        (timedelta(hours=12), True),
        (timedelta(hours=12, seconds=1), False),
    ],
)
async def test_all_actions_require_creation_within_inclusive_twelve_hour_window(
    supervised, status, idle, expected, created_age, eligible
):
    h = supervised
    if status is S.CREATE:
        set_status(h, status)
    age_state(h, idle)
    age_creation(h, created_age)
    result = await h.harness.run_once()
    assert result == {
        "scanned": int(eligible),
        "sent": int(eligible),
        "skipped": 0,
        "errors": 0,
    }
    claims = audit(h, "product_runtime.harness.claimed")
    assert len(claims) == int(eligible)
    if eligible:
        assert json.loads(claims[0][1])["action"]["kind"] == expected.value
    else:
        h.interactive.assert_not_awaited()
        h.bot.send_message.assert_not_awaited()
        # Direct claims must not bypass scan's creation-window filter.
        with actor_context_scope(HARNESS_ACTOR):
            assert h.store.claim(h.collet.id, NOW) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("creation", ["future", "missing"])
async def test_future_or_missing_original_creation_is_excluded(supervised, creation):
    h = supervised
    age_state(h, timedelta(hours=7))
    if creation == "future":
        age_creation(h, -timedelta(seconds=1))
    else:
        with h.db.orm_session() as session:
            session.query(EventRow).filter_by(
                event_kind="product_runtime.collet.created"
            ).delete()
    assert (await h.harness.run_once())["scanned"] == 0
    with actor_context_scope(HARNESS_ACTOR):
        assert h.store.claim(h.collet.id, NOW) is None
    h.interactive.assert_not_awaited()
    h.bot.send_message.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
@pytest.mark.parametrize("expire_before_delivery", [False, True])
async def test_creation_window_is_rechecked_after_scan_and_before_delivery(
    supervised, expire_before_delivery
):
    h = supervised
    age_state(h, timedelta(hours=7))
    age_creation(h, timedelta(hours=12) - timedelta(seconds=1))
    times = (
        [NOW, NOW, NOW + timedelta(seconds=2)]
        if expire_before_delivery
        else [NOW, NOW + timedelta(seconds=2)]
    )
    clock = iter(times)
    harness = ColletHarness(
        h.store,
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=lambda: next(clock),
    )
    assert await harness.run_once() == {
        "scanned": 1,
        "sent": 0,
        "skipped": 1,
        "errors": 0,
    }
    h.interactive.assert_not_awaited()
    h.bot.send_message.assert_not_awaited()
    claims = audit(h, "product_runtime.harness.claimed")
    outcomes = audit(h, "product_runtime.harness.result")
    assert len(claims) == int(expire_before_delivery)
    assert len(outcomes) == int(expire_before_delivery)
    if expire_before_delivery:
        assert json.loads(outcomes[0][1])["outcome"] == "skipped"


@pytest.mark.asyncio
async def test_human_interaction_does_not_renew_creation_window(supervised):
    h = supervised
    age_state(h, timedelta(hours=7))
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "human-input", "progress?")
    age_activity(h, timedelta(hours=3), timedelta(hours=3))
    age_creation(h, timedelta(hours=13))
    h.bot.send_message.reset_mock()
    assert (await h.harness.run_once())["scanned"] == 0
    with actor_context_scope(HARNESS_ACTOR):
        assert h.store.claim(h.collet.id, NOW) is None
    h.interactive.assert_not_awaited()
    h.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_creation_filter_applies_before_keyset_page_limit(online):
    h = online
    histories = [h.repo.create_collet(h.profile.id, "task", h.owner) for _ in range(3)]
    with h.db.orm_session() as session:
        for row in session.query(EventRow):
            row.gmt_create = NOW - timedelta(hours=1)
            if row.event_kind == "product_runtime.collet.created" and (
                row.collab_context_id != f"product-v2:{histories[-1].collet.id}"
            ):
                row.gmt_create = NOW - timedelta(hours=13)
    calls = AsyncMock(return_value=InteractiveResult(A.DO_NOTHING, "ack"))
    harness = ColletHarness(
        SqlColletHarnessRepository(h.repo),
        SimpleNamespace(interactive=calls),
        None,
        clock=lambda: NOW,
    )
    assert await harness.run_once(limit=1) == {
        "scanned": 1,
        "sent": 1,
        "skipped": 0,
        "errors": 0,
    }
    assert calls.await_args.args[0] == histories[-1].current_rollout_id
    assert (await harness.run_once(limit=1))["scanned"] == 0


@pytest.mark.asyncio
async def test_restart_and_concurrent_replicas_do_not_duplicate(supervised):
    h = supervised
    age_state(h, timedelta(hours=7))
    replica = ColletHarness(
        SqlColletHarnessRepository(h.repo),
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=lambda: NOW,
    )
    results = await asyncio.gather(h.harness.run_once(), replica.run_once())
    assert sum(result["sent"] for result in results) == 1
    assert h.interactive.await_count == 1
    assert len(audit(h, "product_runtime.harness.claimed")) == 1
    assert len(audit(h, "product_runtime.harness.result")) == 1
    assert (await replica.run_once())["sent"] == 0
    assert not audit(h, "product_runtime.interaction.received")


@pytest.mark.asyncio
async def test_progress_nudge_does_not_postpone_later_six_hour_intervention(supervised):
    h = supervised
    age_state(h, timedelta(hours=3))
    assert (await h.harness.run_once())["sent"] == 1
    assert (await h.harness.run_once())["sent"] == 0
    age_state(h, timedelta(hours=7))
    assert (await h.harness.run_once())["sent"] == 1
    assert h.interactive.await_args.args[2] == MESSAGES[K.LONG_RUN_INTERVENTION]
    assert (await h.harness.run_once())["sent"] == 0
    assert len(audit(h, "product_runtime.harness.claimed")) == 2


@pytest.mark.asyncio
async def test_input_counts_before_failed_planning_and_retry_does_not_refresh_it(
    supervised,
):
    h = supervised
    age_state(h, timedelta(hours=7))
    h.bot.get_run.side_effect = RuntimeError("private provider diagnostic")
    with actor_context_scope(h.owner):
        with pytest.raises(RuntimeError):
            await h.products.interactive(
                h.rollout.rollout_id, "human-input", "what is happening?"
            )
    age_activity(h, timedelta(minutes=5))
    before = audit(h, "product_runtime.interaction.received")
    with actor_context_scope(h.owner):
        with pytest.raises(RuntimeError):
            await h.products.interactive(
                h.rollout.rollout_id, "human-input", "what is happening?"
            )
    assert audit(h, "product_runtime.interaction.received") == before
    assert (await h.harness.run_once())["sent"] == 0
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_successful_receipt_does_not_count_same_human_message_twice(supervised):
    h = supervised
    age_state(h, timedelta(hours=7))
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "human-input", "progress?")
    age_activity(h, timedelta(hours=3), timedelta(minutes=1))
    assert (await h.harness.run_once())["sent"] == 1
    assert h.bot.send_message.await_args.kwargs["message"] == MESSAGES[K.ASK_PROGRESS]
    assert h.interactive.await_count == 0


@pytest.mark.asyncio
async def test_new_human_message_opens_new_idle_epoch(supervised):
    h = supervised
    age_state(h, timedelta(hours=7))
    assert (await h.harness.run_once())["sent"] == 1
    with actor_context_scope(h.owner):
        await h.products.interactive(
            h.rollout.rollout_id, "another-human-input", "please check the blocker"
        )
    age_activity(h, timedelta(minutes=10))
    assert (await h.harness.run_once())["sent"] == 0
    age_activity(h, timedelta(hours=7))
    assert (await h.harness.run_once())["sent"] == 1
    assert len(audit(h, "product_runtime.harness.claimed")) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "active"),
    [
        (S.RUN_FINISHED, S.RUN_FINISHED),
        (S.REVIEWING, S.REVIEWING),
        (S.RUN_FAILED, S.RUN_FAILED),
        (S.ACCEPTANCE_SUCCEED, S.ACCEPTANCE_SUCCEED),
        (S.RUNNING, S.RUN_FINISHED),
    ],
)
async def test_manual_review_terminal_and_nonrunning_frontier_are_not_nudged(
    supervised, status, active
):
    h = supervised
    set_status(h, status, active=active)
    age_state(h, timedelta(hours=7))
    assert (await h.harness.run_once())["sent"] == 0
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_stopped_running_task_is_excluded(supervised):
    h = supervised
    with actor_context_scope(h.owner):
        result = await h.products.interactive(
            h.rollout.rollout_id, "stop", "请停止任务"
        )
    assert result.type is A.SHUTDOWN
    age_state(h, timedelta(hours=7))
    age_activity(h, timedelta(hours=7))
    assert (await h.harness.run_once())["sent"] == 0


@pytest.mark.asyncio
async def test_human_input_between_claim_and_delivery_invalidates_action(supervised):
    h = supervised
    age_state(h, timedelta(hours=7))
    with actor_context_scope(HARNESS_ACTOR):
        action = h.store.claim(h.collet.id, NOW)
    assert action is not None
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "fresh-human", "progress?")
    age_activity(h, timedelta(seconds=1))
    with actor_context_scope(HARNESS_ACTOR):
        assert not h.store.is_current(action, NOW)
    assert (await h.harness.run_once())["sent"] == 0


@pytest.mark.asyncio
async def test_crashed_claim_and_failed_delivery_are_not_automatically_resent(
    supervised,
):
    h = supervised
    age_state(h, timedelta(hours=3))
    h.bot.send_message.side_effect = TimeoutError("private payload")
    result = await h.harness.run_once()
    assert result["errors"] == 1
    assert '"outcome":"unknown"' in audit(h, "product_runtime.harness.result")[0][1]
    assert "private payload" not in audit(h, "product_runtime.harness.result")[0][1]
    assert (await h.harness.run_once())["sent"] == 0
    age_state(h, timedelta(hours=7))
    with actor_context_scope(HARNESS_ACTOR):
        assert h.store.claim(h.collet.id, NOW) is not None
    replica = ColletHarness(
        SqlColletHarnessRepository(h.repo),
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=lambda: NOW,
    )
    assert (await replica.run_once())["sent"] == 0
    assert h.interactive.await_count == 0


@pytest.mark.asyncio
async def test_invalid_provider_route_fails_closed_without_random_candidate(supervised):
    h = supervised
    age_state(h, timedelta(hours=3))
    with h.db.orm_session() as session:
        session.query(EventRow).filter_by(
            event_kind="product_runtime.stage.dispatched"
        ).delete()
    result = await h.harness.run_once()
    assert result["errors"] == 1
    h.bot.send_message.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_scope_isolation_and_default_scheduler_discovery(supervised, monkeypatch):
    h = supervised
    age_state(h, timedelta(hours=7))
    participants = discover_lifecycle_participants(h.injector)
    assert h.injector.get(ColletHarnessScheduler) in participants
    assert sum(isinstance(p, ColletHarnessScheduler) for p in participants) == 1
    with avernet_tenant_scope("other-tenant"):
        assert (await h.harness.run_once())["scanned"] == 0
    monkeypatch.setenv("SERVER_ENV", "prod")
    assert (await h.harness.run_once())["scanned"] == 0
    monkeypatch.setenv("SERVER_ENV", "dev")
    assert (await h.harness.run_once())["sent"] == 1
    with pytest.raises(Forbidden, match="actor scope"):
        current_actor_context()


@pytest.mark.asyncio
async def test_keyset_scan_does_not_starve_newer_collets(online):
    h = online
    histories = [h.repo.create_collet(h.profile.id, "task", h.owner) for _ in range(3)]
    with h.db.orm_session() as session:
        for row in session.query(EventRow):
            row.gmt_create = NOW - timedelta(hours=1)
    calls = AsyncMock(return_value=InteractiveResult(A.DO_NOTHING, "ack"))
    harness = ColletHarness(
        SqlColletHarnessRepository(h.repo),
        SimpleNamespace(interactive=calls),
        None,
        clock=lambda: NOW,
    )
    assert (await harness.run_once(limit=2))["sent"] == 2
    assert (await harness.run_once(limit=2))["sent"] == 1
    assert calls.await_args.args[0] == histories[-1].current_rollout_id
    assert (await harness.run_once(limit=2))["sent"] == 0


@pytest.mark.asyncio
async def test_new_stage_gets_full_grace_period_and_legacy_human_receipt_counts(
    supervised,
):
    h = supervised
    age_state(h, timedelta(hours=7))
    with h.db.orm_session() as session:
        row = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.dispatched")
            .one()
        )
        row.gmt_create = NOW - timedelta(minutes=1)
    assert (await h.harness.run_once())["sent"] == 0
    age_state(h, timedelta(hours=7))
    with actor_context_scope(h.owner):
        await h.products.interactive(
            h.rollout.rollout_id, "legacy-message", "progress?"
        )
    age_activity(h, timedelta(hours=7), timedelta(minutes=1))
    with h.db.orm_session() as session:
        session.query(EventRow).filter_by(
            event_kind="product_runtime.interaction.received"
        ).delete()
    assert (await h.harness.run_once())["sent"] == 0


@pytest.mark.asyncio
async def test_progress_question_uses_persisted_cross_owner_route(supervised):
    h = supervised
    age_state(h, timedelta(hours=3))
    with h.db.orm_session() as session:
        row = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.dispatched")
            .one()
        )
        payload = json.loads(row.payload)
        payload["route"]["owner_id"] = "actual-execution-owner"
        row.payload = json.dumps(payload)
    assert (await h.harness.run_once())["sent"] == 1
    call = h.bot.send_message.await_args.kwargs
    assert call["bot_id"] == "worker:actual-execution-owner"
    assert call["metadata"]["sender_options"] == {"from": "actual-execution-owner"}


@pytest.mark.asyncio
async def test_successor_fences_old_claim_and_old_stall_does_not_leak(supervised):
    h = supervised
    age_state(h, timedelta(hours=7))
    with actor_context_scope(HARNESS_ACTOR):
        old_action = h.store.claim(h.collet.id, NOW)
    proposal = json.loads(h.bot.get_run.return_value["result"]["content"])
    proposal["action"] = "RE_DO"
    proposal["adjustment"] = "retry first stage"
    proposal["stages"][0].update(action="RE_DO", adjustment="retry")
    h.bot.get_run.return_value["result"]["content"] = json.dumps(proposal)
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "redo", "retry the task")
        new_rollout = h.adapter.get_collet(h.collet.id).current()
    assert new_rollout.rollout_id != h.rollout.rollout_id
    age_activity(h, timedelta(hours=7))
    with h.db.orm_session() as session:
        for row in session.query(EventRow).filter_by(
            collet_rollout_id=new_rollout.rollout_id
        ):
            if row.event_kind in {
                "product_runtime.stage.successor_created",
                "product_runtime.stage.dispatched",
            }:
                row.gmt_create = NOW - timedelta(minutes=1)
    with actor_context_scope(HARNESS_ACTOR):
        assert not h.store.is_current(old_action, NOW)
    assert (await h.harness.run_once())["sent"] == 0


@pytest.mark.asyncio
async def test_successor_rollout_does_not_renew_creation_window(supervised):
    h = supervised
    proposal = json.loads(h.bot.get_run.return_value["result"]["content"])
    proposal["action"] = "RE_DO"
    proposal["adjustment"] = "retry first stage"
    proposal["stages"][0].update(action="RE_DO", adjustment="retry")
    h.bot.get_run.return_value["result"]["content"] = json.dumps(proposal)
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "redo", "retry the task")
        successor = h.adapter.get_collet(h.collet.id).current()
    assert successor.rollout_id != h.rollout.rollout_id
    # Both successor state and input are recent enough for a progress question,
    # but the original Collet is too old for any harness action.
    age_state(h, timedelta(hours=3))
    age_activity(h, timedelta(hours=3), timedelta(hours=3))
    age_creation(h, timedelta(hours=13))
    h.bot.send_message.reset_mock()
    assert (await h.harness.run_once())["scanned"] == 0
    with actor_context_scope(HARNESS_ACTOR):
        assert h.store.claim(h.collet.id, NOW) is None
    h.interactive.assert_not_awaited()
    h.bot.send_message.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_one_failed_collet_does_not_block_the_rest(online):
    h = online
    for _ in range(2):
        h.repo.create_collet(h.profile.id, "task", h.owner)
    with h.db.orm_session() as session:
        for row in session.query(EventRow):
            row.gmt_create = NOW - timedelta(hours=1)
    calls = AsyncMock(
        side_effect=[RuntimeError("private"), InteractiveResult(A.DO_NOTHING, "ack")]
    )
    harness = ColletHarness(
        SqlColletHarnessRepository(h.repo),
        SimpleNamespace(interactive=calls),
        None,
        clock=lambda: NOW,
    )
    assert await harness.run_once() == {
        "scanned": 2,
        "sent": 1,
        "skipped": 0,
        "errors": 1,
    }
    assert calls.await_count == 2
    assert (await harness.run_once())["sent"] == 0


@pytest.mark.asyncio
async def test_scheduler_is_idempotent_survives_bad_tick_and_cleans_up(monkeypatch):
    from agentclaw.community.core.task.context_collab.harness import scheduler as module

    invoked = asyncio.Event()
    never = asyncio.Event()
    real_sleep = asyncio.sleep
    count = 0

    async def sleep(seconds):
        nonlocal count
        assert seconds == 60
        count += 1
        if count > 2:
            await never.wait()
        await real_sleep(0)

    async def tick():
        if count == 1:
            raise RuntimeError("temporary failure")
        invoked.set()
        return {"sent": 0}

    monkeypatch.setattr(
        module,
        "asyncio",
        SimpleNamespace(
            sleep=sleep,
            create_task=asyncio.create_task,
            gather=asyncio.gather,
        ),
    )
    worker = SimpleNamespace(run_once=AsyncMock(side_effect=tick))
    scheduler = ColletHarnessScheduler(worker)
    await scheduler.startup()
    task = scheduler._task
    await scheduler.startup()
    assert scheduler._task is task
    await asyncio.wait_for(invoked.wait(), timeout=1)
    await scheduler.shutdown()
    await scheduler.shutdown()
    assert task.done()
    assert scheduler._task is None
    assert worker.run_once.await_count == 2
