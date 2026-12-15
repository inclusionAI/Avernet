"""Unit tests for PublishOperationRunner against the real ledger repo (SQLite).

Covers open/resume, adopt-by-query (landed / already-terminal / no-match /
pre-ledger fence / type fence / ambiguous), the creation path, and crash-resume
(by interrupting the real ``record_workflow`` seam).
"""
import asyncio
from unittest.mock import Mock

import httpx
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.service_bot.repository.models import (  # noqa: F401
    PublishOperationKind,
    PublishOperationModel,
    PublishOperationState,
)
from agentclaw.community.core.repository.implementations.publishing.publish_operation import OrmPublishOperationRepository as PublishOperationRepository
from agentclaw.community.core.service_bot.services.publish_flow.operation_runner import (
    OperationAlreadyInFlightError,
    PublishOperationError,
    PublishOperationRunner,
    TargetBotGoneError,
    acquire_deploy_workflow,
    open_publish_operation,
)
from agentclaw.community.core.service_bot.types import PublishStage


class InMemorySqliteDB:
    def __init__(self, engine):
        self._f = sessionmaker(bind=engine, autoflush=False)

    @contextmanager
    def orm_session(self):
        db = self._f()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


class FakeBaas:
    """Minimal BaaS stand-in: a per-bot workflow list that ``issue`` appends to."""

    def __init__(self):
        self.workflows = {}
        self._next = 1000

    def list_bot_publishes(self, bot_uuid):
        return [dict(w) for w in self.workflows.get(bot_uuid, [])]

    def issue(self, bot_uuid, publish_type="UPDATE", status="ACTIVE"):
        self._next += 1
        wid = self._next
        self.workflows.setdefault(bot_uuid, []).append(
            {"id": wid, "publish_type": publish_type, "status": status, "gmt_create": "t"}
        )
        return wid

    def seed(self, bot_uuid, wid, publish_type="UPDATE", status="SUCCESS"):
        self.workflows.setdefault(bot_uuid, []).append(
            {"id": wid, "publish_type": publish_type, "status": status, "gmt_create": "t"}
        )


@pytest.fixture
def database():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    from agentclaw.community.core.base import Base

    Base.metadata.create_all(engine)
    return InMemorySqliteDB(engine)


@pytest.fixture
def ledger(database):
    return PublishOperationRepository(database)


@pytest.fixture
def baas():
    return FakeBaas()


def _runner(ledger, baas):
    return PublishOperationRunner(
        ledger=ledger,
        baas_service=baas,
    )


UPGRADE = PublishOperationKind.UPGRADE.value
CREATE = PublishOperationKind.FIRST_RELEASE.value


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize(
    ('status', 'payload', 'already_absent'),
    [
        (404, {'detail': {'error_code': 'BOT_NOT_FOUND'}}, True),
        (404, {'detail': {'error_code': 'ROUTE_NOT_FOUND'}}, False),
        (404, {'detail': {'error_code': 'DEVICE_NOT_FOUND'}}, False),
        (403, {'detail': {'error_code': 'BOT_NOT_FOUND'}}, False),
        (503, {'detail': {'error_code': 'BOT_NOT_FOUND'}}, False),
        (400, {'detail': {'error_code': 'INVALID_REQUEST'}}, False),
        (404, ['BOT_NOT_FOUND'], False),
        (404, {'detail': 'BOT_NOT_FOUND'}, False),
        (404, '<html>BOT_NOT_FOUND</html>', False),
    ],
)
def test_eval_teardown_completes_only_structurally_absent_bot(
    ledger, baas, status, payload, already_absent
):
    from agentclaw.community.core.service_bot.baas_service_errors import BaasServiceError
    from agentclaw.community.core.service_bot.services.baas_service import BaasService
    from agentclaw.community.core.service_bot.services.publish_flow.eval_publish_mixin import EvalPublishMixin

    # Exercise the real HTTP error wrapper, operation runner and SQL ledger.
    service = object.__new__(BaasService)
    service._tenant = 'tenant'
    service._http = Mock()
    body = {'content': payload} if isinstance(payload, str) else {'json': payload}
    service._http.post.return_value = httpx.Response(
        status, **body, request=httpx.Request('POST', 'https://baas.test/bots/b/destroy')
    )
    flow = EvalPublishMixin()
    flow._baas_service = service
    flow._operation_runner = _runner(ledger, baas)
    if already_absent:
        result = run(flow.execute_eval_teardown(publish_id=17, bot_uuid='b'))
        assert result['success'] is True
        assert result['baas_publish_id'] is None
    else:
        with pytest.raises(BaasServiceError) as raised:
            run(flow.execute_eval_teardown(publish_id=17, bot_uuid='b'))
        assert raised.value.__cause__.response.status_code == status
    op = ledger.get_latest_by_kind(17, PublishOperationKind.EVAL_TEARDOWN.value, PublishStage.EVAL.value)
    assert (op.state == PublishOperationState.COMPLETED.value) is already_absent
    service._http.post.assert_called_once()


def test_eval_teardown_does_not_complete_on_transport_failure(ledger, baas):
    from agentclaw.community.core.service_bot.baas_service_errors import BaasServiceError
    from agentclaw.community.core.service_bot.services.baas_service import BaasService
    from agentclaw.community.core.service_bot.services.publish_flow.eval_publish_mixin import EvalPublishMixin

    service = object.__new__(BaasService)
    service._tenant = 'tenant'
    service._http = Mock()
    service._http.post.side_effect = httpx.ConnectError('unavailable')
    flow = EvalPublishMixin()
    flow._baas_service = service
    flow._operation_runner = _runner(ledger, baas)
    with pytest.raises(BaasServiceError):
        run(flow.execute_eval_teardown(publish_id=17, bot_uuid='b'))
    op = ledger.get_latest_by_kind(17, PublishOperationKind.EVAL_TEARDOWN.value, PublishStage.EVAL.value)
    assert op.state == PublishOperationState.PENDING.value


@pytest.mark.parametrize("zone", ["eval", "default", ""])  # includes pre-zone timers
@pytest.mark.parametrize("ttl_already_due", [False, True])
def test_eval_destroy_uses_operator_of_winning_teardown(database, ledger, baas, zone, ttl_already_due):
    from sqlalchemy import func

    from agentclaw.community.core.repository.implementations.platform.task_queue import TaskQueueRepository
    from agentclaw.community.core.service_bot.services.publish_flow import tasks
    from agentclaw.community.core.service_bot.services.publish_flow.eval_publish_mixin import EvalPublishMixin
    from agentclaw.community.core.task_queue.repository.models import TaskQueueModel
    from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
    from agentclaw.community.core.task_queue.services.task_queue_service import TaskQueueService
    from agentclaw.community.core.task_queue.services.wakeup import WorkerWakeup
    from agentclaw.community.core.task_queue.types import Complete, TaskStatus
    from agentclaw.community.di.config import TaskQueueConfig
    from agentclaw.community.plugins.local.tracer import NoopTracer
    from agentclaw.community.utils.env_utils import get_current_env

    config = TaskQueueConfig()
    repo = TaskQueueRepository(database)
    queue = TaskQueueService(repo, HandlerRegistry(), WorkerWakeup(), config, NoopTracer())
    flow = EvalPublishMixin()
    flow._task_queue_service = queue
    flow._operation_runner = _runner(ledger, baas)
    flow._baas_service = baas
    baas.get_bot = Mock(return_value={"bot_uuid": "b"})
    baas.destroy_bot = Mock(return_value={"publish_id": 1001})

    scope = dict(env=get_current_env(), app=config.app)
    tasks.enqueue_eval_teardown(
        queue, publish_id=17, bot_uuid="b", operator="creator", delay_seconds=3600, default_tag=zone,
    )
    [timer] = repo.list_by_status(status=TaskStatus.PENDING, **scope)
    if ttl_already_due:
        with database.orm_session() as db:
            db.query(TaskQueueModel).filter_by(id=timer.id).update({TaskQueueModel.run_at: func.now()})

    flow.eval_teardown("b", publish_id=17, operator="releaser")
    flow.eval_teardown("b", publish_id=17, operator="late-duplicate")
    [claimed] = repo.claim_batch(worker_id="worker", limit=10, lease_seconds=60, **scope)
    assert claimed.id == timer.id
    handler = tasks.PublishEvalTeardownHandler(flow=flow, task_queue_service=queue)
    assert isinstance(handler.handle(claimed.payload), Complete)

    expected = "creator" if ttl_already_due else "releaser"
    [op] = ledger.list_by_publish_id(17)
    baas.destroy_bot.assert_called_once_with(bot_uuid="b", operator=expected, request_id=op.request_id)
    assert claimed.payload == {**timer.payload, "operator": expected}


@pytest.mark.parametrize("publish_id", [42, 0])
def test_overlapping_eval_teardowns_destroy_each_target_once(ledger, baas, publish_id):
    from agentclaw.community.core.service_bot.services.publish_flow.eval_publish_mixin import EvalPublishMixin

    runner = _runner(ledger, baas)
    flow = EvalPublishMixin()
    flow._operation_runner = runner
    flow._baas_service = baas

    def destroy(*, bot_uuid, **_):
        return {"publish_id": baas.issue(bot_uuid, "DESTROY")}

    baas.destroy_bot = destroy
    # Pause A after BaaS accepted its destroy and the ledger recorded its ID.
    op_a = runner.open_operation(
        publish_id=publish_id, kind=PublishOperationKind.EVAL_TEARDOWN,
        stage=PublishStage.EVAL, bot_uuid="A",
    )

    async def destroy_a():
        return destroy(bot_uuid="A")

    run(runner.acquire_workflow(op_a, destroy_a))
    result_b = run(flow.execute_eval_teardown(publish_id=publish_id, bot_uuid="B"))
    assert [w["id"] for w in baas.list_bot_publishes("B")] == [1002]
    assert result_b["baas_publish_id"] == 1002
    assert ledger.get_by_id(op_a.id).state == PublishOperationState.ID_RECORDED

    # A must still resume its older row, even though B is now the latest attempt.
    result_a = run(flow.execute_eval_teardown(publish_id=publish_id, bot_uuid="A"))
    assert [w["id"] for w in baas.list_bot_publishes("A")] == [1001]
    assert result_a["baas_publish_id"] == 1001
    assert ledger.get_by_id(op_a.id).state == PublishOperationState.COMPLETED
    assert len(ledger.list_by_publish_id(publish_id)) == 2


@pytest.mark.parametrize("winner_bot", ["A", "B"])
def test_eval_teardown_insert_race_only_joins_own_target(ledger, baas, monkeypatch, winner_bot):
    runner = _runner(ledger, baas)
    args = dict(publish_id=42, kind=PublishOperationKind.EVAL_TEARDOWN, stage=PublishStage.EVAL)
    insert = ledger.insert

    def insert_after_competitor(data):
        # Commit the other worker's row between our lookup and our SQL INSERT.
        monkeypatch.setattr(ledger, "insert", insert)
        runner.open_operation(**args, bot_uuid=winner_bot)
        return insert(data)

    monkeypatch.setattr(ledger, "insert", insert_after_competitor)
    op = runner.open_operation(**args, bot_uuid="B")
    assert op.bot_uuid == "B"
    rows = ledger.list_by_publish_id(42)
    assert [row.bot_uuid for row in rows] == (["A", "B"] if winner_bot == "A" else ["B"])
    assert len({row.request_id for row in rows}) == len(rows)


# ── open / resume ─────────────────────────────────────────────────────────────
def test_open_creates_pending_then_resumes(ledger, baas):
    r = _runner(ledger, baas)
    op1 = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    assert op1.state == PublishOperationState.PENDING.value
    assert op1.attempt == 1
    op2 = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    assert op2.id == op1.id  # resumed the in-flight op


def test_open_after_terminal_opens_next_attempt(ledger, baas):
    r = _runner(ledger, baas)
    op1 = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    ledger.abandon(op1.id, "superseded")
    op2 = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    assert op2.id != op1.id
    assert op2.attempt == 2


def test_open_rejects_existing_in_flight_operation(ledger):
    op = open_publish_operation(
        ledger,
        publish_id=1,
        kind=PublishOperationKind.DRAFT_RESTORE,
        stage=PublishStage.DRAFT,
        bot_uuid="b",
    )

    with pytest.raises(OperationAlreadyInFlightError):
        open_publish_operation(
            ledger,
            publish_id=1,
            kind=PublishOperationKind.DRAFT_RESTORE,
            stage=PublishStage.DRAFT,
            bot_uuid="b",
            reject_if_in_flight=True,
        )

    latest = ledger.get_latest_by_kind(
        1,
        PublishOperationKind.DRAFT_RESTORE,
        PublishStage.DRAFT.value,
    )
    assert latest.id == op.id


# ── acquire: already recorded ───────────────────────────────────────────────
def test_acquire_noop_when_already_recorded(ledger, baas):
    r = _runner(ledger, baas)
    op = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    ledger.record_workflow(op.id, baas_publish_id=777, bot_uuid="b")
    op = ledger.get_by_id(op.id)
    calls = []

    async def issue():
        calls.append(1)
        return {"publish_id": 1}

    out = run(r.acquire_workflow(op, issue))
    assert out.baas_publish_id == 777
    assert calls == []  # never issued


# ── acquire: creation path ──────────────────────────────────────────────────
def test_acquire_creation_issues_and_records_bot_uuid(ledger, baas):
    r = _runner(ledger, baas)
    op = r.open_operation(publish_id=1, kind=CREATE, stage=PublishStage.ONLINE)  # no bot_uuid
    assert op.bot_uuid is None  # creation kind: no target bot yet → NULL, not ""

    async def issue():
        wid = baas.issue("new-bot", publish_type="CREATE")
        return {"publish_id": wid, "bot_uuid": "new-bot"}

    out = run(r.acquire_workflow(op, issue))
    assert out.state == PublishOperationState.ID_RECORDED.value
    assert out.bot_uuid == "new-bot"
    assert out.baas_publish_id is not None


# ── acquire: existing-bot first time issues ─────────────────────────────────
def test_acquire_existing_bot_first_issue(ledger, baas):
    r = _runner(ledger, baas)
    baas.seed("b", 500, publish_type="UPDATE", status="SUCCESS")  # pre-existing history
    op = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    issued = []

    async def issue():
        wid = baas.issue("b", publish_type="UPDATE")
        issued.append(wid)
        return {"publish_id": wid}

    out = run(r.acquire_workflow(op, issue))
    assert len(issued) == 1
    assert out.baas_publish_id == issued[0]


# ── crash after issue, before record → resume adopts (not re-issue) ─────────
def test_crash_after_issue_resume_adopts(ledger, baas):
    r = _runner(ledger, baas)
    op = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")

    issue_count = []

    async def issue():
        wid = baas.issue("b", publish_type="UPDATE")
        issue_count.append(wid)
        return {"publish_id": wid}

    # Crash right after the BaaS call landed but before the ledger records the id:
    # record_workflow raises on its first call, then behaves normally on resume.
    real_record = ledger.record_workflow
    crashed = []

    def record_once_then_crash(*a, **k):
        if not crashed:
            crashed.append(1)
            raise RuntimeError("pod died after issue")
        return real_record(*a, **k)

    ledger.record_workflow = record_once_then_crash

    with pytest.raises(RuntimeError):
        run(r.acquire_workflow(op, issue))

    # Resume: fresh runner (no crash), reload op from ledger.
    r2 = _runner(ledger, baas)
    reopened = r2.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    out = run(r2.acquire_workflow(reopened, issue))

    assert len(issue_count) == 1  # issued exactly once across both runs
    assert out.baas_publish_id == issue_count[0]  # adopted the in-doubt workflow


def test_adopt_already_terminal_workflow(ledger, baas):
    # baseline persisted, then a SUCCESS workflow appears above it (unclaimed).
    r = _runner(ledger, baas)
    op = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    # simulate first-acquire baseline snapshot (max=0), then a landed terminal wf.
    op = r._persist_baseline(op, 0)
    baas.seed("b", 900, publish_type="UPDATE", status="SUCCESS")

    async def issue():
        raise AssertionError("must not issue — should adopt")

    out = run(r.acquire_workflow(op, issue))
    assert out.baas_publish_id == 900


def test_no_match_issues(ledger, baas):
    r = _runner(ledger, baas)
    op = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    op = r._persist_baseline(op, 900)  # nothing above baseline
    baas.seed("b", 900, status="SUCCESS")  # equal to baseline, excluded
    issued = []

    async def issue():
        wid = baas.issue("b", publish_type="UPDATE")
        issued.append(wid)
        return {"publish_id": wid}

    out = run(r.acquire_workflow(op, issue))
    assert len(issued) == 1
    assert out.baas_publish_id == issued[0]


def test_pre_ledger_fence_excludes_old_workflow(ledger, baas):
    r = _runner(ledger, baas)
    op = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    # A pre-ledger workflow (id 50) below the baseline snapshot; our landed one above.
    baas.seed("b", 50, publish_type="UPDATE", status="SUCCESS")
    op = r._persist_baseline(op, 50)
    baas.seed("b", 120, publish_type="UPDATE", status="ACTIVE")

    async def issue():
        raise AssertionError("must not issue")

    out = run(r.acquire_workflow(op, issue))
    assert out.baas_publish_id == 120  # only the post-baseline one adopted


def test_type_fence_ignores_wrong_type(ledger, baas):
    r = _runner(ledger, baas)
    op = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    op = r._persist_baseline(op, 0)
    baas.seed("b", 130, publish_type="SCALE_UP", status="ACTIVE")  # wrong type
    issued = []

    async def issue():
        wid = baas.issue("b", publish_type="UPDATE")
        issued.append(wid)
        return {"publish_id": wid}

    out = run(r.acquire_workflow(op, issue))
    assert len(issued) == 1  # scale workflow ignored → issued our own


def test_ambiguous_multiple_matches_fail_loudly(ledger, baas):
    r = _runner(ledger, baas)
    op = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    op = r._persist_baseline(op, 0)
    baas.seed("b", 140, publish_type="UPDATE", status="ACTIVE")
    baas.seed("b", 141, publish_type="UPDATE", status="ACTIVE")

    async def issue():
        raise AssertionError("must not issue")

    with pytest.raises(PublishOperationError):
        run(r.acquire_workflow(op, issue))
    assert ledger.get_by_id(op.id).state == PublishOperationState.FAILED.value


def test_known_ids_excluded_from_adoption(ledger, baas):
    # A prior op recorded workflow 200 for bot b; a new op must not re-adopt it.
    r = _runner(ledger, baas)
    prior = r.open_operation(publish_id=1, kind="restart", stage=PublishStage.ONLINE, bot_uuid="b")
    ledger.record_workflow(prior.id, baas_publish_id=200)
    baas.seed("b", 200, publish_type="UPDATE", status="SUCCESS")

    op = r.open_operation(publish_id=2, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    op = r._persist_baseline(op, 0)
    issued = []

    async def issue():
        wid = baas.issue("b", publish_type="UPDATE")
        issued.append(wid)
        return {"publish_id": wid}

    out = run(r.acquire_workflow(op, issue))
    assert len(issued) == 1  # 200 is claimed → not adopted → issued fresh
    assert out.baas_publish_id != 200


# ── finalize ────────────────────────────────────────────────────────────────
def test_finalize_transitions(ledger, baas):
    r = _runner(ledger, baas)
    op = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    ledger.record_workflow(op.id, baas_publish_id=1)
    assert r.complete_operation(op).state == PublishOperationState.COMPLETED.value

    op2 = r.open_operation(publish_id=2, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    assert r.fail_operation(op2, "err").state == PublishOperationState.FAILED.value

    op3 = r.open_operation(publish_id=3, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    assert r.abandon_operation(op3, "sup").state == PublishOperationState.ABANDONED.value


def test_record_step_result_merges(ledger, baas):
    r = _runner(ledger, baas)
    op = r.open_operation(publish_id=1, kind=UPGRADE, stage=PublishStage.ONLINE, bot_uuid="b")
    op = r.record_step_result(op, {"binding_id": 5})
    op = r.record_step_result(op, {"draft_id": 9})
    assert op.result["binding_id"] == 5
    assert op.result["draft_id"] == 9


# ── acquire_deploy_workflow (the deploy atom) ─────────────────────────────────
def test_atom_happy_path_records_workflow(ledger, baas):
    r = _runner(ledger, baas)

    async def issue():
        wid = baas.issue("BOT-live", "UPDATE")
        return {"publish_id": wid, "success": True}

    op = run(acquire_deploy_workflow(
        r, publish_id=1, kind=PublishOperationKind.UPGRADE,
        stage=PublishStage.ONLINE, operator="op", issue=issue, bot_uuid="BOT-live",
    ))
    assert op.baas_publish_id == 1001
    # Returned un-completed: follow-up steps + complete stay with the caller.
    assert op.state == PublishOperationState.ID_RECORDED.value


def test_atom_bot_not_found_abandons_with_reason_and_raises(ledger, baas):
    r = _runner(ledger, baas)

    async def issue():
        return {"success": False, "error_code": "BOT_NOT_FOUND"}

    with pytest.raises(TargetBotGoneError) as exc_info:
        run(acquire_deploy_workflow(
            r, publish_id=1, kind=PublishOperationKind.UPGRADE,
            stage=PublishStage.ONLINE, operator="op", issue=issue,
            bot_uuid="BOT-gone", bot_gone_reason="BOT_NOT_FOUND -> first release",
        ))
    # The specific classified code is carried so the caller's fallback can decide
    # whether to retire a lingering record (see the supersede-cleanup fallback).
    assert exc_info.value.error_code == "BOT_NOT_FOUND"
    op = ledger.get_latest_by_kind(1, UPGRADE, "online")
    assert op.state == PublishOperationState.ABANDONED.value
    assert op.last_error == "BOT_NOT_FOUND -> first release"


def test_atom_device_not_found_abandons_with_reason_and_raises(ledger, baas):
    """Regression (#435): BaaS reports a destroyed TeClaw device as
    ``DEVICE_NOT_FOUND`` (not ``BOT_NOT_FOUND``). The deploy atom must classify
    it the same way so the caller self-heals with a fresh first release instead
    of failing the publish permanently."""
    r = _runner(ledger, baas)

    async def issue():
        return {"success": False, "error_code": "DEVICE_NOT_FOUND"}

    with pytest.raises(TargetBotGoneError) as exc_info:
        run(acquire_deploy_workflow(
            r, publish_id=1, kind=PublishOperationKind.UPGRADE,
            stage=PublishStage.ONLINE, operator="op", issue=issue,
            bot_uuid="BOT-gone", bot_gone_reason="DEVICE_NOT_FOUND -> first release",
        ))
    assert exc_info.value.error_code == "DEVICE_NOT_FOUND"
    op = ledger.get_latest_by_kind(1, UPGRADE, "online")
    assert op.state == PublishOperationState.ABANDONED.value
    assert op.last_error == "DEVICE_NOT_FOUND -> first release"


def test_atom_creation_requires_bot_uuid(ledger, baas):
    r = _runner(ledger, baas)

    async def issue():
        # Creation that "succeeds" but fails to return the new bot's uuid.
        return {"publish_id": 999}

    with pytest.raises(PublishOperationError):
        run(acquire_deploy_workflow(
            r, publish_id=1, kind=PublishOperationKind.FIRST_RELEASE,
            stage=PublishStage.ONLINE, operator="op", issue=issue,
        ))


def test_atom_never_skips_issue_for_current_deployment(ledger, baas):
    """The point-2 guard: the atom has no skip-if-current-deployment logic —
    a deploy on a bot whose release is live and current still reaches issue
    (a restart must always re-deploy via BaaS)."""
    r = _runner(ledger, baas)

    async def land(kind):
        async def issue():
            wid = baas.issue("BOT-live", "UPDATE")
            return {"publish_id": wid, "success": True}
        op = await acquire_deploy_workflow(
            r, publish_id=1, kind=kind,
            stage=PublishStage.ONLINE, operator="op", issue=issue,
            bot_uuid="BOT-live",
        )
        r.complete_operation(op)
        return op

    run(land(PublishOperationKind.UPGRADE))       # the live, current release
    op2 = run(land(PublishOperationKind.RESTART))  # restart still issues
    assert op2.baas_publish_id == 1002
    assert len(baas.list_bot_publishes("BOT-live")) == 2


def test_atom_crash_before_record_resumes_via_adopt(ledger, baas):
    """Existing-bot crash window: issue landed, record_workflow died. The re-run
    resumes the SAME op and adopts the in-doubt workflow (no second issue)."""
    r = _runner(ledger, baas)
    issued = []

    async def issue():
        wid = baas.issue("BOT-live", "UPDATE")
        issued.append(wid)
        return {"publish_id": wid, "success": True}

    real = ledger.record_workflow
    state = {"crashed": False}

    def crash_once(*a, **kw):
        if not state["crashed"]:
            state["crashed"] = True
            raise RuntimeError("pod died after issue, before record")
        return real(*a, **kw)

    ledger.record_workflow = crash_once

    kwargs = dict(
        publish_id=1, kind=PublishOperationKind.UPGRADE,
        stage=PublishStage.ONLINE, operator="op", issue=issue, bot_uuid="BOT-live",
    )
    # First call establishes the baseline fence and issues, then crashes on record.
    with pytest.raises(RuntimeError):
        run(acquire_deploy_workflow(r, **kwargs))
    assert len(issued) == 1

    op = run(acquire_deploy_workflow(r, **kwargs))
    assert len(issued) == 1                      # adopted, not re-issued
    assert op.baas_publish_id == issued[0]


def test_atom_crash_before_record_reissues_for_creation(ledger, baas):
    """Creation crash window: no bot to adopt from → the re-run re-issues
    (the accepted Option-C orphan), and the op records the second workflow."""
    r = _runner(ledger, baas)
    issued = []

    async def issue():
        wid = baas.issue("BOT-new", "CREATE")
        issued.append(wid)
        return {"publish_id": wid, "bot_uuid": "BOT-new", "success": True}

    real = ledger.record_workflow
    state = {"crashed": False}

    def crash_once(*a, **kw):
        if not state["crashed"]:
            state["crashed"] = True
            raise RuntimeError("pod died after issue, before record")
        return real(*a, **kw)

    ledger.record_workflow = crash_once

    kwargs = dict(
        publish_id=1, kind=PublishOperationKind.FIRST_RELEASE,
        stage=PublishStage.ONLINE, operator="op", issue=issue,
    )
    with pytest.raises(RuntimeError):
        run(acquire_deploy_workflow(r, **kwargs))
    op = run(acquire_deploy_workflow(r, **kwargs))
    assert len(issued) == 2
    assert op.baas_publish_id == issued[1]
    assert op.bot_uuid == "BOT-new"
