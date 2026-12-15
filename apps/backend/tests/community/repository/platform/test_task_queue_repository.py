"""Integration tests for TaskQueueRepository against real in-memory SQLite.

The same single ORM body runs on prod OceanBase, so the DB-side claim CAS,
lease reclaim, holder-guarded transitions, and deadline timeout are all
exercised against a real database here. Timing is DB-owned (no injected
``now``), so the few time-sensitive cases use short real sleeps.
"""

import time
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, event, func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Side-effect import: registers TaskQueueModel on Base.metadata so
# create_all() builds the ac_task_queue table.
from agentclaw.community.core.task_queue.repository.models import TaskQueueModel  # noqa: F401
from agentclaw.community.core.task_queue.types import (
    DEFAULT_APP,
    MAX_APP_LEN,
    TaskStatus,
)
from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
from agentclaw.community.core.task_queue.services.task_queue_service import (
    TaskQueueService,
)
from agentclaw.community.core.task_queue.services.wakeup import WorkerWakeup
from agentclaw.community.di.config import TaskQueueConfig
from agentclaw.community.core.repository.implementations.platform.task_queue import (
    _ACTIVE_IDEM_INDEXES,
    _KEYED_INSERT_ATTEMPTS,
    _MAX_IDEMPOTENCY_KEY_LEN,
    _MAX_TASK_TYPE_LEN,
)
from agentclaw.community.core.repository.implementations.platform.task_queue import (
    TaskQueueRepository,
    _is_active_idem_conflict,
)
from agentclaw.community.plugins.local.tracer import NoopTracer

pytestmark = pytest.mark.integration

ENV = "dev"
#: This deployment's app. A second, independently deployed backend shares the
#: table under its own name; ``OTHER_APP`` stands in for it.
APP = DEFAULT_APP
OTHER_APP = "teclaw"


class InMemorySqliteDB:
    """Shared-connection in-memory SQLite (StaticPool). The Session it yields
    exposes ``.bind`` (the engine), which the repository uses to pick the
    dialect for its ``now() + interval`` SQL."""

    def __init__(self, engine):
        self._session_factory = sessionmaker(bind=engine, autoflush=False)

    @contextmanager
    def orm_session(self):
        db = self._session_factory()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


@pytest.fixture
def repo():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    from agentclaw.community.core.base import Base

    Base.metadata.create_all(engine)
    return TaskQueueRepository(InMemorySqliteDB(engine))


def _enqueue_result(
    repo,
    *,
    payload=None,
    delay_seconds=0,
    deadline_seconds=3600,
    env=ENV,
    app=APP,
    task_type="demo",
    idempotency_key=None,
):
    """The full ``EnqueueResult`` — for tests that care about ``created``."""
    return repo.enqueue(
        task_type=task_type,
        payload=payload if payload is not None else {"k": "v"},
        delay_seconds=delay_seconds,
        deadline_seconds=deadline_seconds,
        env=env,
        app=app,
        idempotency_key=idempotency_key,
    )


def _enqueue(repo, **kwargs):
    """Just the ``TaskRecord``. Keeps every pre-existing test that predates the
    idempotency key reading naturally, and makes those tests a regression guard
    for "un-keyed enqueue behaves exactly as before"."""
    return _enqueue_result(repo, **kwargs).record


def _claim(repo, worker, *, limit=10, lease=60, env=ENV, app=APP):
    return repo.claim_batch(
        worker_id=worker, env=env, app=app, limit=limit, lease_seconds=lease
    )


@pytest.fixture
def timer_queue(repo, monkeypatch):
    from agentclaw.community.core.task_queue.services import (
        task_queue_service as queue_module,
    )

    monkeypatch.setattr(queue_module, "get_current_env", lambda: ENV)
    return TaskQueueService(
        repo, HandlerRegistry(), WorkerWakeup(), TaskQueueConfig(app=APP), NoopTracer()
    )


# ── enqueue ─────────────────────────────────────────────────────────────────


def test_enqueue_persists_pending_with_required_fields(repo):
    rec = _enqueue(repo)
    assert rec.id is not None
    assert rec.status == TaskStatus.PENDING
    assert rec.attempts == 0
    assert rec.deadline_at is not None  # always set, DB-side
    assert rec.run_at is not None
    assert rec.gmt_create is not None  # DB-managed


def test_enqueue_payload_round_trips_as_json(repo):
    rec = _enqueue(repo, payload={"publish_id": 42, "nested": [1, 2, 3]})
    assert repo.get_by_id(rec.id).payload == {"publish_id": 42, "nested": [1, 2, 3]}


def test_retime_pending_timer_moves_an_unclaimed_timer_in_place(repo):
    task = _enqueue(
        repo,
        task_type="eval_teardown",
        delay_seconds=3600,
        deadline_seconds=90000,
        idempotency_key="eval_teardown:workflow:99",
    )
    original_run_at = task.run_at

    moved = repo.retime_pending_timer(
        task_type="eval_teardown",
        idempotency_key="eval_teardown:workflow:99",
        env=ENV,
        app=APP,
        delay_seconds=60,
        deadline_seconds=7200,
        matches=lambda row: row.id == task.id,
        business_ext={"eval_ttl_armed": True},
    )

    assert moved is True
    renewed = repo.get_by_id(task.id)
    assert renewed.id == task.id
    assert renewed.run_at < original_run_at
    assert renewed.business_ext == {"eval_ttl_armed": True}


@pytest.mark.parametrize("scope", [{"app": OTHER_APP}, {"env": "pre"}, {"task_type": "other"}])
def test_retime_pending_timer_is_scoped(repo, scope):
    task = _enqueue(
        repo,
        task_type="eval_teardown",
        delay_seconds=3600,
        deadline_seconds=90000,
        idempotency_key="timer",
    )
    target = {
        "task_type": "eval_teardown",
        "idempotency_key": "timer",
        "env": ENV,
        "app": APP,
        **scope,
    }

    assert not repo.retime_pending_timer(
        **target,
        delay_seconds=60,
        deadline_seconds=7200,
        matches=lambda row: row.id == task.id,
    )
    assert repo.get_by_id(task.id) == task


def test_retime_pending_timer_loses_to_a_worker_that_claims_first(repo):
    task = _enqueue(
        repo,
        task_type="eval_teardown",
        delay_seconds=10,
        deadline_seconds=90000,
        idempotency_key="timer",
    )

    def worker_wins(record):
        assert record.id == task.id
        with repo._db.orm_session() as db:
            db.query(TaskQueueModel).filter_by(id=task.id).update(
                {TaskQueueModel.run_at: func.now()}
            )
        assert [t.id for t in _claim(repo, "worker")] == [task.id]
        return True

    assert not repo.retime_pending_timer(
        task_type="eval_teardown",
        idempotency_key="timer",
        env=ENV,
        app=APP,
        delay_seconds=60,
        deadline_seconds=7200,
        matches=worker_wins,
    )
    assert repo.get_by_id(task.id).status == TaskStatus.RUNNING


def test_rearm_eval_teardown_starts_the_ttl_window_once(timer_queue, repo):
    from agentclaw.community.core.service_bot.services.publish_flow import tasks

    tasks.enqueue_eval_teardown(
        timer_queue,
        publish_id=42,
        bot_uuid="bot-uuid",
        operator="tester",
        delay_seconds=7200,
        default_tag="eval",
        ttl_seconds=7200,
        baas_publish_id=99,
    )
    [task] = repo.list_by_status(status=TaskStatus.PENDING, env=ENV, app=APP)
    assert task.idempotency_key == "eval_teardown:workflow:99"
    assert task.payload["ttl_start"] == "ready"
    assert task.payload["ttl_seconds"] == 7200
    original_run_at = task.run_at

    assert tasks.rearm_eval_teardown_after_ready(timer_queue, baas_publish_id=99) is True
    armed = repo.get_by_id(task.id)
    assert armed.run_at < original_run_at
    assert armed.business_ext == {"eval_ttl_armed": True}

    assert tasks.rearm_eval_teardown_after_ready(timer_queue, baas_publish_id=99) is False
    assert repo.get_by_id(task.id).run_at == armed.run_at


def test_rearm_eval_teardown_ignores_default_zone_timer(timer_queue, repo):
    from agentclaw.community.core.service_bot.services.publish_flow import tasks

    tasks.enqueue_eval_teardown(
        timer_queue,
        publish_id=42,
        bot_uuid="bot-uuid",
        operator="tester",
        delay_seconds=7200,
        default_tag="default",
        ttl_seconds=7200,
        baas_publish_id=99,
    )
    [task] = repo.list_by_status(status=TaskStatus.PENDING, env=ENV, app=APP)
    assert task.idempotency_key == "eval_teardown:42:bot-uuid"

    assert tasks.rearm_eval_teardown_after_ready(timer_queue, baas_publish_id=99) is False
    assert repo.get_by_id(task.id) == task


# ── claim: due / not-due / scoping ──────────────────────────────────────────


def test_claim_skips_tasks_not_yet_due(repo):
    _enqueue(repo, delay_seconds=60)  # run_at = now()+60 → not eligible now
    assert _claim(repo, "W") == []


def test_claim_respects_env_scoping(repo):
    _enqueue(repo, env="dev")
    _enqueue(repo, env="pre")
    won = _claim(repo, "W", env="dev")
    assert len(won) == 1 and won[0].env == "dev"


def test_claim_respects_app_scoping(repo):
    """The reason the column exists: two backends share this table, and a worker
    must never claim the other's row — it would run a ``task_type`` its registry
    never saw and fail it."""
    mine = _enqueue(repo, app=APP)
    _enqueue(repo, app=OTHER_APP)

    won = _claim(repo, "W", app=APP)

    assert [t.id for t in won] == [mine.id]
    assert won[0].app == APP


def test_claim_leaves_another_apps_expired_lease_alone(repo):
    """Reclaim is scoped too. An abandoned row of another app looks exactly like
    work waiting to be rescued — it is not ours to rescue, and taking it would
    double-run it the moment that app's own worker comes back."""
    theirs = _enqueue(repo, app=OTHER_APP)
    assert _claim(repo, "T", app=OTHER_APP)  # their worker holds it
    with repo._db.orm_session() as db:
        db.query(TaskQueueModel).filter(TaskQueueModel.id == theirs.id).update(
            {TaskQueueModel.lease_expires_at: func.datetime("now", "-1 minute")},
            synchronize_session=False,
        )

    assert _claim(repo, "W", app=APP) == []
    stored = repo.get_by_id(theirs.id)
    assert stored.claimed_by == "T" and stored.status == TaskStatus.RUNNING


def test_claim_does_not_time_out_another_apps_past_deadline_task(repo):
    """The claim scan's other write. Retiring a past-deadline row is a terminal
    transition, so doing it to another app's row would end work this deployment
    has no business ending — and release a dedup key it does not own."""
    theirs = _enqueue(repo, app=OTHER_APP, deadline_seconds=0)

    assert _claim(repo, "W", app=APP) == []

    assert repo.get_by_id(theirs.id).status == TaskStatus.PENDING


def test_enqueue_stamps_the_owning_app(repo):
    """Written explicitly, not left to the column default — a deployment whose
    app is not the default would otherwise enqueue rows it can never claim."""
    rec = _enqueue(repo, app=OTHER_APP)
    assert rec.app == OTHER_APP
    assert repo.get_by_id(rec.id).app == OTHER_APP


def test_list_by_status_is_app_scoped(repo):
    mine = _enqueue(repo, app=APP)
    _enqueue(repo, app=OTHER_APP)

    listed = repo.list_by_status(status=TaskStatus.PENDING, env=ENV, app=APP)

    assert [t.id for t in listed] == [mine.id]


def test_get_by_id_is_deliberately_not_app_scoped(repo):
    """It is a primary-key read used for diagnosis and for reading back an
    insert; the owner is on the record for a caller that needs to check it."""
    theirs = _enqueue(repo, app=OTHER_APP)
    assert repo.get_by_id(theirs.id).app == OTHER_APP


def test_claim_honors_limit(repo):
    for _ in range(5):
        _enqueue(repo)
    assert len(_claim(repo, "W", limit=2)) == 2


def test_claim_increments_attempts_and_sets_holder(repo):
    rec = _enqueue(repo)
    won = _claim(repo, "W", lease=60)
    assert won[0].attempts == 1
    stored = repo.get_by_id(rec.id)
    assert stored.status == TaskStatus.RUNNING
    assert stored.claimed_by == "W"
    assert stored.lease_expires_at is not None


# ── claim exclusivity (the core idempotency guarantee) ──────────────────────


def test_two_workers_claiming_get_disjoint_tasks(repo):
    # NOTE: single-threaded SQLite runs A's claim to commit before B starts, so
    # this asserts the observable property (no task won twice). The real race
    # safety is the per-row CAS, atomic in one UPDATE on SQLite and OceanBase.
    ids = {_enqueue(repo).id for _ in range(6)}
    a = _claim(repo, "A")
    b = _claim(repo, "B")
    a_ids = {t.id for t in a}
    b_ids = {t.id for t in b}
    assert a_ids.isdisjoint(b_ids)
    assert a_ids | b_ids <= ids


def test_second_worker_gets_nothing_while_leases_live(repo):
    for _ in range(3):
        _enqueue(repo)
    a = _claim(repo, "A", lease=60)
    b = _claim(repo, "B", lease=60)
    assert len(a) == 3 and b == []


# ── lease reclaim (real time) ───────────────────────────────────────────────


def test_lease_reclaim_before_and_after_expiry(repo):
    rec = _enqueue(repo)
    _claim(repo, "A", lease=60)
    # A live lease is not reclaimable.
    assert _claim(repo, "B", lease=60) == []

    # Do not sleep across SQLite's second-granular DB clock. Make the stored
    # lease deterministically stale, then verify the same claim predicate lets
    # a different worker take it over.
    with repo._db.orm_session() as db:
        db.query(TaskQueueModel).filter(TaskQueueModel.id == rec.id).update(
            {TaskQueueModel.lease_expires_at: func.datetime("now", "-1 minute")},
            synchronize_session=False,
        )

    reclaimed = _claim(repo, "B", lease=60)
    assert len(reclaimed) == 1
    stored = repo.get_by_id(rec.id)
    assert stored.claimed_by == "B"
    assert stored.attempts == 2  # claimed twice


# ── the claim scan: one statement, two index-aligned arms, reclaim first ────


def _expire_lease(repo, task_id):
    """Backdate a live lease so the reclaim arm sees it. Mirrors
    ``test_lease_reclaim_before_and_after_expiry``: do not sleep across
    SQLite's second-granular DB clock, make the stored lease stale instead."""
    with repo._db.orm_session() as db:
        db.query(TaskQueueModel).filter(TaskQueueModel.id == task_id).update(
            {TaskQueueModel.lease_expires_at: func.datetime("now", "-1 minute")},
            synchronize_session=False,
        )


def _abandoned(repo, worker="DEAD"):
    """A task held by a worker that died: RUNNING with a lapsed lease."""
    rec = _enqueue(repo)
    _claim(repo, worker, lease=60)
    _expire_lease(repo, rec.id)
    return rec


def _capture_scan(repo):
    """The SELECTs the claim scan actually issues, with SQLite's plan for each.

    Captured off the engine rather than rebuilt from the predicates, so these
    tests cannot drift from the statement ``_read_candidates`` really runs."""
    seen = []

    with repo._db.orm_session() as db:
        engine = db.bind

        def _record(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                seen.append((statement, parameters))

        event.listen(engine, "before_cursor_execute", _record)
        try:
            repo._read_candidates(db, ENV, APP, 10)
        finally:
            event.remove(engine, "before_cursor_execute", _record)

    raw = engine.raw_connection()
    try:
        plans = []
        for statement, parameters in seen:
            cursor = raw.cursor()
            cursor.execute("EXPLAIN QUERY PLAN " + statement, parameters)
            plans.append(" / ".join(str(row[-1]) for row in cursor.fetchall()))
    finally:
        raw.close()
    return seen, plans


def test_the_claim_scan_is_a_single_statement(repo):
    """One round trip per poll, not one per eligibility branch.

    ``TaskWorker`` polls on a sub-second interval and re-polls with no delay on
    a full batch, so a per-branch statement would be a second remote round trip
    on every idle tick -- a cost on the very path this scan exists to cheapen.
    The branches are arms of a UNION ALL for exactly this reason."""
    _abandoned(repo)
    for _ in range(3):
        _enqueue(repo)
    for _ in range(3):  # parked in the future: eligible for neither arm
        _enqueue(repo, delay_seconds=3600)

    seen, _ = _capture_scan(repo)

    assert len(seen) == 1, [statement for statement, _ in seen]


def test_the_claim_scan_rides_both_app_scoped_indexes(repo):
    """Each arm must reach its own index: the due arm the status/run_at one,
    the reclaim arm the lease one. The reclaim arm is the half a combined
    ``OR`` served worst -- see the contrast test below."""
    _, plans = _capture_scan(repo)
    plan = plans[0]

    assert "idx_env_app_status_run_at" in plan
    assert "idx_env_app_lease_expires_at" in plan
    # No arm may fall back to reading the table itself.
    assert "SCAN ac_task_queue" not in plan


def test_the_claim_scan_sorts_only_its_own_bounded_output(repo):
    """The outer ORDER BY does sort -- over at most ``2 * limit`` rows, since
    each arm carries its own LIMIT. That bound is the property worth pinning:
    it does not grow with the table, the backlog, or the number of in-flight
    tasks."""
    _, plans = _capture_scan(repo)
    plan = plans[0]

    # Exactly one sort, and it sits above the union rather than inside an arm.
    assert plan.count("TEMP B-TREE") == 1
    arms, _, outer = plan.rpartition("TEMP B-TREE")
    assert (
        "idx_env_app_status_run_at" in arms and "idx_env_app_lease_expires_at" in arms
    )


def test_the_combined_or_is_why_the_arms_are_read_separately(repo):
    """The contrast that gives the tests above their meaning.

    Issued as one ``OR``, both halves land on ``idx_env_app_status_run_at``:
    the lapsed-lease half never reaches ``idx_env_app_lease_expires_at``,
    because that column is not in the predicate's usable prefix. It degrades to
    ``status = 'RUNNING' AND run_at <= now()``, which every in-flight row
    passes, so all of them are read and ``lease_expires_at`` is tested off the
    row. Two status ranges also leave ``ORDER BY run_at`` satisfiable by
    neither index, so ``LIMIT`` cannot end the scan and the sort input is every
    due row plus every RUNNING row.

    What the ``OR`` did *not* do is read the future backlog: ``run_at <=
    now()`` sat outside it and bounded both ranges. That is visible below as
    the ``run_at<?`` bound on both arms, and it is why a pile of not-yet-due
    PENDING rows is not what this change is about.

    Should an engine learn to merge two ordered ranges and reach the lease
    index here, this fails loudly and the split can be revisited."""
    M = TaskQueueModel
    with repo._db.orm_session() as db:
        query = (
            db.query(M.id)
            .filter(repo._eligible(ENV, APP))
            .order_by(M.run_at.asc())
            .limit(10)
        )
        sql = query.statement.compile(db.bind, compile_kwargs={"literal_binds": True})
        plan = " / ".join(
            str(tuple(row)[-1])
            for row in db.execute(text(f"EXPLAIN QUERY PLAN {sql}")).fetchall()
        )

    assert "TEMP B-TREE" in plan
    assert "idx_env_app_lease_expires_at" not in plan
    assert plan.count("idx_env_app_status_run_at") == 2
    assert "run_at<" in plan  # the future backlog was already excluded


def test_expired_leases_are_not_starved_by_a_saturated_pending_backlog(repo):
    """Reclaim is the first arm, and this is why. The worker loop re-polls with
    no delay whenever a tick fills its batch, so a scan that spent the whole
    budget on due PENDING rows would never reach the reclaim arm for as long as
    work keeps arriving -- and the rows starved that way are the ones a crashed
    worker abandoned, which no other path recovers."""
    dead = _abandoned(repo)
    for _ in range(5):  # more due work than the batch can hold
        _enqueue(repo)

    won = {task.id for task in _claim(repo, "W", limit=3)}

    assert dead.id in won
    assert repo.get_by_id(dead.id).claimed_by == "W"


def test_reclaim_and_pending_draw_on_one_shared_budget(repo):
    """Reading two arms must not quietly double the batch: ``limit`` still
    bounds what one call claims, as the protocol says it does."""
    _abandoned(repo)
    for _ in range(5):
        _enqueue(repo)

    assert len(_claim(repo, "W", limit=3)) == 3


def test_reclaim_takes_the_longest_lapsed_lease_first(repo):
    """The reclaim arm orders by ``lease_expires_at`` -- the index's own order,
    and oldest-abandoned-first on its own merits."""
    older = _enqueue(repo)
    newer = _enqueue(repo)
    _claim(repo, "DEAD", lease=60)
    with repo._db.orm_session() as db:
        for rec, offset in ((older, "-9 minutes"), (newer, "-1 minute")):
            db.query(TaskQueueModel).filter(TaskQueueModel.id == rec.id).update(
                {TaskQueueModel.lease_expires_at: func.datetime("now", offset)},
                synchronize_session=False,
            )

    won = _claim(repo, "W", limit=1)

    assert [task.id for task in won] == [older.id]


def test_a_pending_row_not_yet_due_is_still_never_claimed(repo):
    """The split rewrote the predicate; the range bound it rests on has to
    survive. ``test_claim_skips_tasks_not_yet_due`` covers the single-row case
    -- this one pins it with reclaimable work in the same batch, where the two
    arms share a budget."""
    dead = _abandoned(repo)
    future = _enqueue(repo, delay_seconds=3600)

    won = {task.id for task in _claim(repo, "W", limit=10)}

    assert won == {dead.id}
    assert repo.get_by_id(future.id).status == TaskStatus.PENDING


# ── holder-guarded transitions (CAS) ────────────────────────────────────────


def test_complete_succeeds_for_holder(repo):
    rec = _enqueue(repo)
    _claim(repo, "W")
    assert repo.complete(task_id=rec.id, worker_id="W") is True
    assert repo.get_by_id(rec.id).status == TaskStatus.SUCCEEDED


def test_stale_worker_cannot_mutate(repo):
    rec = _enqueue(repo)
    _claim(repo, "A", lease=1)
    time.sleep(2.1)
    _claim(repo, "B", lease=60)  # B takes over
    assert repo.complete(task_id=rec.id, worker_id="A") is False
    assert repo.reschedule(task_id=rec.id, worker_id="A", delay_seconds=5) is False
    assert repo.fail(task_id=rec.id, worker_id="A", error="x") is False
    stored = repo.get_by_id(rec.id)
    assert stored.status == TaskStatus.RUNNING and stored.claimed_by == "B"


def test_reschedule_returns_to_pending_and_records_error(repo):
    rec = _enqueue(repo, deadline_seconds=3600)
    _claim(repo, "W")
    assert (
        repo.reschedule(
            task_id=rec.id, worker_id="W", delay_seconds=0, error="transient"
        )
        is True
    )
    stored = repo.get_by_id(rec.id)
    assert stored.status == TaskStatus.PENDING
    assert stored.claimed_by is None and stored.lease_expires_at is None
    assert stored.last_error == "transient"


def test_fail_is_terminal(repo):
    rec = _enqueue(repo)
    _claim(repo, "W")
    assert repo.fail(task_id=rec.id, worker_id="W", error="boom") is True
    stored = repo.get_by_id(rec.id)
    assert stored.status == TaskStatus.FAILED and stored.last_error == "boom"


def test_renew_lease_keeps_claim_alive_past_original_lease(repo):
    rec = _enqueue(repo)
    _claim(repo, "W", lease=1)
    assert repo.renew_lease(task_id=rec.id, worker_id="W", lease_seconds=60) is True
    time.sleep(2.1)  # past the original 1s lease
    # Renewed to 60s → another worker still cannot reclaim it.
    assert _claim(repo, "B", lease=60) == []
    stored = repo.get_by_id(rec.id)
    assert stored.status == TaskStatus.RUNNING and stored.claimed_by == "W"


def test_renew_lease_false_for_stale_worker(repo):
    rec = _enqueue(repo)
    _claim(repo, "A", lease=1)
    time.sleep(2.1)
    _claim(repo, "B", lease=60)  # B takes over
    assert repo.renew_lease(task_id=rec.id, worker_id="A", lease_seconds=60) is False
    stored = repo.get_by_id(rec.id)
    assert stored.status == TaskStatus.RUNNING and stored.claimed_by == "B"


# ── deadline / timeout (DB-side) ────────────────────────────────────────────


def test_claim_times_out_past_deadline_task_without_returning_it(repo):
    rec = _enqueue(repo, deadline_seconds=0)  # deadline == now()
    won = _claim(repo, "W")
    assert won == []  # not handed to a worker
    assert repo.get_by_id(rec.id).status == TaskStatus.TIMED_OUT


def test_reschedule_overshooting_deadline_times_out(repo):
    rec = _enqueue(repo, deadline_seconds=5)
    _claim(repo, "W")
    # A 100s retry would land well past the 1s deadline → TIMED_OUT, not PENDING.
    assert (
        repo.reschedule(task_id=rec.id, worker_id="W", delay_seconds=100, error="boom")
        is True
    )
    assert repo.get_by_id(rec.id).status == TaskStatus.TIMED_OUT


@pytest.mark.parametrize(
    "terminal", [TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.TIMED_OUT]
)
def test_terminal_task_is_never_reclaimed(repo, terminal):
    rec = _enqueue(repo)
    _claim(repo, "W")
    if terminal == TaskStatus.SUCCEEDED:
        repo.complete(task_id=rec.id, worker_id="W")
    elif terminal == TaskStatus.FAILED:
        repo.fail(task_id=rec.id, worker_id="W", error="x")
    else:  # TIMED_OUT
        repo.reschedule(task_id=rec.id, worker_id="W", delay_seconds=10_000)
    assert repo.get_by_id(rec.id).status == terminal
    # Far future, well past any lease — a terminal row stays put.
    assert _claim(repo, "W") == []


def test_list_by_status_filters(repo):
    a = _enqueue(repo)
    b = _enqueue(repo)
    _claim(repo, "W", limit=1)
    pending = repo.list_by_status(status=TaskStatus.PENDING, env=ENV, app=APP)
    running = repo.list_by_status(status=TaskStatus.RUNNING, env=ENV, app=APP)
    assert {t.id for t in pending} | {t.id for t in running} == {a.id, b.id}
    assert len(running) == 1


# ── enqueue idempotency: dedup, opt-out, scoping ────────────────────────────
#
# The tests above this line all enqueue *without* a key, so they double as the
# regression guard for "un-keyed enqueue behaves exactly as it always has".


def _all_rows(repo):
    """Every row, read through the model so the enforcement column — which is
    deliberately not projected onto TaskRecord — can be asserted on."""
    with repo._db.orm_session() as db:
        return db.query(TaskQueueModel).all()


def _key_columns(repo, task_id):
    with repo._db.orm_session() as db:
        row = db.query(TaskQueueModel).filter(TaskQueueModel.id == task_id).first()
        return row.idempotency_key, row.active_idempotency_key


def test_unkeyed_enqueue_creates_a_row_with_both_key_columns_null(repo):
    res = _enqueue_result(repo)
    assert res.created is True
    assert res.record.idempotency_key is None
    assert _key_columns(repo, res.record.id) == (None, None)


def test_keyed_enqueue_writes_both_key_columns(repo):
    res = _enqueue_result(repo, idempotency_key="k1")
    assert res.created is True
    assert res.record.idempotency_key == "k1"
    # The enforcement copy mirrors the audit value while the task is live.
    assert _key_columns(repo, res.record.id) == ("k1", "k1")


def test_duplicate_keyed_enqueue_returns_existing_and_inserts_nothing(repo):
    first = _enqueue_result(repo, idempotency_key="k1")
    second = _enqueue_result(repo, idempotency_key="k1")

    assert (first.created, second.created) == (True, False)
    assert second.record.id == first.record.id
    assert len(_all_rows(repo)) == 1  # no second row


def test_multiple_null_keys_coexist(repo):
    """The relied-upon engine property that makes opt-in work: NULLs are
    distinct in a unique index, so un-keyed enqueues never collide."""
    ids = {_enqueue(repo).id for _ in range(3)}

    assert len(ids) == 3
    assert len(_all_rows(repo)) == 3


def test_same_key_under_different_task_type_does_not_collide(repo):
    a = _enqueue_result(repo, task_type="demo", idempotency_key="k1")
    b = _enqueue_result(repo, task_type="other", idempotency_key="k1")

    assert (a.created, b.created) == (True, True)
    assert a.record.id != b.record.id


def test_same_key_under_different_env_does_not_collide(repo):
    a = _enqueue_result(repo, env="dev", idempotency_key="k1")
    b = _enqueue_result(repo, env="prod", idempotency_key="k1")

    assert (a.created, b.created) == (True, True)
    assert a.record.id != b.record.id


def test_same_key_under_different_app_is_rejected_while_the_legacy_index_lives(repo):
    """Not the end state, and asserted as the intermediate one on purpose.

    Dedup is scoped ``(env, app, task_type, key)`` in the code and in the new
    unique index, so two apps using one key ought to be two rows. The deployed
    table still carries the pre-``app`` index, which is unique on ``(env,
    task_type, key)`` and ignores app, so the second app's INSERT is rejected
    even though the key is free in its own scope.

    What matters is that it fails rather than silently doing the wrong thing:
    the other app's live task is never handed back (see the test below), and no
    row is inserted. Dropping that index is the last step of the migration and
    makes this case disappear."""
    first = _enqueue_result(repo, app=APP, idempotency_key="k1")

    with pytest.raises(RuntimeError):
        _enqueue_result(repo, app=OTHER_APP, idempotency_key="k1")

    assert len(_all_rows(repo)) == 1  # nothing inserted for the second app
    assert repo.get_by_id(first.record.id).app == APP


def test_a_foreign_app_key_is_free_again_once_its_holder_goes_terminal(repo):
    """The contrast case: the rejection above is about a *live* holder, not
    about the other app having ever used the key. A terminal row releases it,
    and the second app then enqueues normally."""
    first = _enqueue_result(repo, app=APP, idempotency_key="k1")
    _claim(repo, "W", app=APP)
    assert repo.complete(task_id=first.record.id, worker_id="W") is True

    second = _enqueue_result(repo, app=OTHER_APP, idempotency_key="k1")

    assert second.created is True
    assert second.record.app == OTHER_APP


def test_a_live_key_is_never_joined_across_apps(repo):
    """The silent failure the app-scoped lookup rules out. Returning the other
    app's live task with ``created=False`` would tell this deployment its work
    was already in flight, while the row can only ever be claimed by the app
    that owns it — so the work would simply never run."""
    first = _enqueue_result(repo, app=APP, idempotency_key="k1")

    with pytest.raises(RuntimeError):
        _enqueue_result(repo, app=OTHER_APP, idempotency_key="k1")

    assert repo.get_by_id(first.record.id).app == APP


# ── enqueue idempotency: key release across terminal transitions ────────────


def _drive_to_terminal(repo, task_id, how):
    """Take a task to each of the four terminal states the repository can
    produce. These are exactly the transitions that must release the key."""
    if how == "claim_deadline":
        # Retired at claim time for being past its deadline — never runs.
        assert _claim(repo, "W") == []
        return
    _claim(repo, "W")
    if how == "complete":
        assert repo.complete(task_id=task_id, worker_id="W")
    elif how == "fail":
        assert repo.fail(task_id=task_id, worker_id="W", error="boom")
    else:  # reschedule_overshoot — a retry that would land past the deadline
        assert repo.reschedule(task_id=task_id, worker_id="W", delay_seconds=10_000)


@pytest.mark.parametrize(
    "how, expected",
    [
        ("complete", TaskStatus.SUCCEEDED),
        ("fail", TaskStatus.FAILED),
        ("reschedule_overshoot", TaskStatus.TIMED_OUT),
        ("claim_deadline", TaskStatus.TIMED_OUT),
    ],
)
def test_terminal_transition_releases_key_and_allows_reenqueue(repo, how, expected):
    deadline = 0 if how == "claim_deadline" else 3600
    first = _enqueue_result(repo, idempotency_key="k1", deadline_seconds=deadline)

    _drive_to_terminal(repo, first.record.id, how)
    assert repo.get_by_id(first.record.id).status == expected

    # The enforcement column is cleared; the audit value survives.
    assert _key_columns(repo, first.record.id) == ("k1", None)

    # …so the same key may legitimately be enqueued again. This is the whole
    # point of active-only: retry, re-poll, and repeated restart depend on it.
    second = _enqueue_result(repo, idempotency_key="k1")
    assert second.created is True
    assert second.record.id != first.record.id


def test_live_task_retains_key_while_running(repo):
    first = _enqueue_result(repo, idempotency_key="k1")
    _claim(repo, "W")

    assert repo.get_by_id(first.record.id).status == TaskStatus.RUNNING
    assert _key_columns(repo, first.record.id) == ("k1", "k1")
    assert _enqueue_result(repo, idempotency_key="k1").created is False


def test_reschedule_back_to_pending_retains_key(repo):
    first = _enqueue_result(repo, idempotency_key="k1")
    _claim(repo, "W")
    assert repo.reschedule(task_id=first.record.id, worker_id="W", delay_seconds=1)

    assert repo.get_by_id(first.record.id).status == TaskStatus.PENDING
    # Still live → still holding the key.
    assert _key_columns(repo, first.record.id) == ("k1", "k1")
    assert _enqueue_result(repo, idempotency_key="k1").created is False


def test_past_deadline_task_not_yet_scanned_still_holds_its_key(repo):
    """Documents a known edge: past-deadline is not the same as terminal. Such
    a task still holds its key until a claim scan retires it, so a duplicate
    enqueue joins a task that will never run. It self-heals on the next scan."""
    first = _enqueue_result(repo, idempotency_key="k1", deadline_seconds=0)

    joined = _enqueue_result(repo, idempotency_key="k1")
    assert joined.created is False
    assert joined.record.id == first.record.id

    _claim(repo, "W")  # the scan retires it and frees the key
    assert repo.get_by_id(first.record.id).status == TaskStatus.TIMED_OUT
    assert _enqueue_result(repo, idempotency_key="k1").created is True


# ── enqueue idempotency: conflict scoping and the insert/re-SELECT race ─────


def test_is_active_idem_conflict_recognises_both_engine_message_forms():
    """The one genuinely engine-specific line in an otherwise unified body, so
    it is a pure function over the exception and testable without MySQL."""

    def err(message):
        return IntegrityError("INSERT INTO ac_task_queue ...", {}, Exception(message))

    # MySQL / OceanBase name the index.
    assert _is_active_idem_conflict(
        err(
            "(1062, \"Duplicate entry 'dev-demo-k1' for key "
            "'uk_env_task_type_active_idempotency_key'\")"
        )
    )
    # SQLite names the columns.
    assert _is_active_idem_conflict(
        err(
            "UNIQUE constraint failed: ac_task_queue.env, ac_task_queue.task_type, "
            "ac_task_queue.active_idempotency_key"
        )
    )
    # Anything else must not be read as a duplicate enqueue.
    assert not _is_active_idem_conflict(
        err("UNIQUE constraint failed: ac_task_queue.some_other_column")
    )
    assert not _is_active_idem_conflict(err("NOT NULL constraint failed: x.y"))


def test_unrelated_integrity_error_propagates(repo, monkeypatch):
    """A blanket except would turn someone else's constraint violation into a
    bogus duplicate and hand back the wrong row."""

    def boom(**_kwargs):
        raise IntegrityError(
            "INSERT ...", {}, Exception("UNIQUE constraint failed: ac_task_queue.other")
        )

    monkeypatch.setattr(repo, "_insert", boom)
    with pytest.raises(IntegrityError):
        _enqueue_result(repo, idempotency_key="k1")


def test_repo_is_usable_after_a_caught_integrity_error(repo):
    """The failed INSERT must leave nothing to clean up — orm_session() rolls
    back and closes, so the re-SELECT and every later call get a fresh session."""
    _enqueue_result(repo, idempotency_key="k1")
    assert _enqueue_result(repo, idempotency_key="k1").created is False  # conflict

    # Reads and writes both still work afterwards.
    assert len(repo.list_by_status(status=TaskStatus.PENDING, env=ENV, app=APP)) == 1
    assert _enqueue_result(repo, idempotency_key="k2").created is True
    assert _enqueue(repo).id is not None


def test_holder_going_terminal_between_insert_and_lookup_is_retried(repo):
    """The insert/re-SELECT race: the conflicting row can reach a terminal state
    in that window, releasing the key. The retry then inserts cleanly."""
    first = _enqueue_result(repo, idempotency_key="k1")
    real_find = repo._find_active_by_key

    def free_the_key_then_look(**kwargs):
        # Simulate the holder finishing the instant after our INSERT lost.
        _claim(repo, "W")
        repo.complete(task_id=first.record.id, worker_id="W")
        repo._find_active_by_key = real_find
        return real_find(**kwargs)

    repo._find_active_by_key = free_the_key_then_look

    second = _enqueue_result(repo, idempotency_key="k1")
    assert second.created is True  # second attempt inserted
    assert second.record.id != first.record.id
    assert repo.get_by_id(first.record.id).status == TaskStatus.SUCCEEDED


def test_enqueue_raises_when_it_can_neither_insert_nor_resolve_a_holder(repo):
    """Losing every attempt surfaces rather than looping forever. The holder here
    stays non-terminal, so this is the *contention* path, not the stranded-key
    one — the key looks free on every retry and another caller keeps winning."""
    _enqueue_result(repo, idempotency_key="k1")
    # A holder that is never found: every attempt conflicts, every lookup misses.
    repo._find_active_by_key = lambda **_kwargs: None

    with pytest.raises(RuntimeError, match="taken and released by other callers"):
        _enqueue_result(repo, idempotency_key="k1")


def test_three_consecutive_benign_races_still_enqueue(repo):
    """A caller that loses the insert repeatedly, while the key is genuinely free
    each time, must not be handed an error — nothing is wrong, it is just
    unlucky. Under the old ceiling of 2 a *third* consecutive loss produced a
    ``RuntimeError`` and the caller's task was never enqueued.

    The loss count is a literal 3, deliberately: expressing it as
    ``_KEYED_INSERT_ATTEMPTS - 1`` would track the constant and pass at any
    bound, including the one this is meant to rule out."""
    first = _enqueue_result(repo, idempotency_key="k1")
    _claim(repo, "W")
    repo.complete(task_id=first.record.id, worker_id="W")  # key genuinely free

    real_insert = repo._insert
    losses = {"n": 0}

    def lose_three_times_then_succeed(**kwargs):
        if losses["n"] < 3:
            losses["n"] += 1
            raise IntegrityError(
                "INSERT ...",
                {},
                Exception(f"Duplicate entry 'x' for key '{_ACTIVE_IDEM_INDEXES[0]}'"),
            )
        return real_insert(**kwargs)

    repo._insert = lose_three_times_then_succeed
    result = _enqueue_result(repo, idempotency_key="k1")

    assert losses["n"] == 3  # it really did lose three times
    assert result.created is True
    assert result.record.id != first.record.id


def test_the_attempt_bound_leaves_room_for_repeated_benign_races():
    """Guards the reason the bound was raised. The stranded-key case no longer
    consumes this budget (it raises on its own), so the whole of it is available
    for genuine races — but only if it is actually larger than the old ceiling."""
    assert _KEYED_INSERT_ATTEMPTS > 3


# ── enqueue idempotency: key validation ─────────────────────────────────────
#
# The bound is enforced in Python because the engines disagree and SQLite —
# which every test here runs on — cannot observe the disagreement.


def test_max_key_length_tracks_the_column_width():
    """The constant is read off the column, so schema and check cannot drift."""
    assert (
        _MAX_IDEMPOTENCY_KEY_LEN
        == TaskQueueModel.__table__.c.idempotency_key.type.length
    )
    assert (
        TaskQueueModel.__table__.c.active_idempotency_key.type.length
        == _MAX_IDEMPOTENCY_KEY_LEN
    )


def test_key_at_the_length_limit_is_accepted(repo):
    res = _enqueue_result(repo, idempotency_key="k" * _MAX_IDEMPOTENCY_KEY_LEN)
    assert res.created is True
    assert len(res.record.idempotency_key) == _MAX_IDEMPOTENCY_KEY_LEN


def test_over_length_key_is_rejected_before_any_row_is_inserted(repo):
    """SQLite would happily store the overflow and dedup exactly; a non-strict
    MySQL would truncate and collide two distinct keys, handing the caller
    somebody else's task. Reject in Python so both engines agree."""
    too_long = "k" * (_MAX_IDEMPOTENCY_KEY_LEN + 1)

    with pytest.raises(ValueError, match="exceeds"):
        _enqueue_result(repo, idempotency_key=too_long)

    assert _all_rows(repo) == []  # nothing inserted


def test_keys_differing_only_past_the_limit_cannot_both_be_enqueued(repo):
    """The concrete collision the bound prevents: two keys with a shared
    190-char prefix would truncate to the same stored value under non-strict
    MySQL, so the second caller would silently join the first one's task."""
    prefix = "publish:" + "a" * (_MAX_IDEMPOTENCY_KEY_LEN - 8)
    assert len(prefix) == _MAX_IDEMPOTENCY_KEY_LEN

    for suffix in (":online", ":offline"):
        with pytest.raises(ValueError, match="exceeds"):
            _enqueue_result(repo, idempotency_key=prefix + suffix)


@pytest.mark.parametrize("blank", ["", " ", "\t", "\n  "])
def test_blank_key_is_rejected_rather_than_becoming_a_global_dedup_slot(repo, blank):
    """``None`` is the opt-out. If "" were a valid key it would be one shared
    dedup slot per (env, task_type), collapsing unrelated work onto one row."""
    with pytest.raises(ValueError, match="non-empty"):
        _enqueue_result(repo, idempotency_key=blank)

    assert _all_rows(repo) == []


def test_key_is_stored_verbatim_without_stripping(repo):
    """Validation never rewrites an accepted key — silently mutating it would be
    the same class of bug as truncating it. Internal spacing survives exactly;
    only the *ends* are constrained (see the PAD SPACE test below)."""
    res = _enqueue_result(repo, idempotency_key="publish:a b:poll")
    assert res.record.idempotency_key == "publish:a b:poll"
    assert _key_columns(repo, res.record.id) == ("publish:a b:poll", "publish:a b:poll")


def test_validation_also_applies_through_the_service_facade(repo):
    """Adopters call TaskQueueService, so the guard must hold on that path too;
    it delegates to the repository, which is where the check lives."""
    service = TaskQueueService(
        repo, HandlerRegistry(), WorkerWakeup(), TaskQueueConfig(app=APP), NoopTracer()
    )
    with pytest.raises(ValueError, match="exceeds"):
        service.enqueue(
            "demo", {}, 3600, idempotency_key="k" * (_MAX_IDEMPOTENCY_KEY_LEN + 1)
        )
    with pytest.raises(ValueError, match="non-empty"):
        service.enqueue("demo", {}, 3600, idempotency_key="")
    assert _all_rows(repo) == []


# ── enqueue idempotency: key comparison is byte-for-byte ────────────────────


def test_key_columns_pin_binary_collation_on_mysql():
    """Keys are compared byte-for-byte, but MySQL/OceanBase default to a
    ``utf8mb4_*_ci`` collation under which 'publish:Bot-A:poll' and
    'publish:bot-a:poll' would be the SAME key in the unique index. SQLite
    already compares BINARY, so no behavioural test here can catch a regression
    — assert the rendered MySQL DDL directly instead.

    ``utf8mb4_bin`` closes case folding but *not* PAD SPACE; trailing-space
    collisions are handled by rejecting such keys at validation instead (see
    ``test_keys_with_surrounding_whitespace_are_rejected``)."""
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateTable

    ddl = str(CreateTable(TaskQueueModel.__table__).compile(dialect=mysql.dialect()))
    # task_type is in the same unique index, and an index is only as precise as
    # its least precise column — leaving it _ci would reopen the hole one column
    # over, with 'Job' and 'job' as a single dedup slot.
    for column in ("idempotency_key", "active_idempotency_key", "task_type"):
        line = next(ln for ln in ddl.splitlines() if ln.strip().startswith(column))
        assert "COLLATE utf8mb4_bin" in line, (
            f"{column} lost its binary collation: {line}"
        )


def test_app_column_mirrors_the_deployed_ddl():
    """The two literals that have to agree with the shipped table, and with each
    other: the column default is what an INSERT naming no app lands on, and
    ``TaskQueueConfig``'s default is what an un-configured deployment enqueues
    *and* claims with. Were they to drift, that deployment would stamp one name
    and look for another, and none of its own work would ever run."""
    column = TaskQueueModel.__table__.c.app
    # The literals are spelled out rather than taken from the constants: the
    # deployed table says `app varchar(32) NOT NULL DEFAULT 'agentclaw'`, and a
    # test that echoed the constants back would pass after either had been
    # changed away from it.
    assert column.type.length == 32 == MAX_APP_LEN
    assert column.nullable is False
    assert column.server_default.arg == "agentclaw" == DEFAULT_APP
    assert TaskQueueConfig().app == DEFAULT_APP


def test_app_scoped_indexes_lead_with_the_columns_every_query_filters_on():
    """The claim scan and the reclaim scan both gained an ``app`` term, so the
    indexes have to lead with it — otherwise the busiest statement the component
    runs degrades to a scan. Asserted as column order, which is the part that
    matters and the part an edit can silently break."""
    by_name = {
        index.name: [c.name for c in index.columns]
        for index in TaskQueueModel.__table__.indexes
    }
    assert by_name["idx_env_app_status_run_at"] == ["env", "app", "status", "run_at"]
    assert by_name["idx_env_app_lease_expires_at"] == ["env", "app", "lease_expires_at"]
    assert by_name["uk_env_app_task_type_active_idempotency_key"] == [
        "env",
        "app",
        "task_type",
        "active_idempotency_key",
    ]


def test_app_deliberately_keeps_the_default_collation():
    """Same decision as ``env``, recorded for the same reason. ``app`` is a scope
    column of the new unique index, but it comes from deployment config rather
    than per-call input and the deployed DDL declares no collation for it — so
    the ORM must not pin one either, or the two definitions diverge. The cost is
    that app names differing only by case are one app on MySQL/OceanBase; give
    deployments names that differ by more than that."""
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateTable

    ddl = str(CreateTable(TaskQueueModel.__table__).compile(dialect=mysql.dialect()))
    line = next(ln for ln in ddl.splitlines() if ln.strip().startswith("app "))
    assert "COLLATE" not in line, f"app collation changed deliberately? {line}"


def test_env_deliberately_keeps_the_default_collation():
    """The counterpart to the test above: env is scoped by the same index but is
    intentionally NOT pinned, because it is also compared by the claim/reclaim
    eligibility filter and carries two other indexes, so altering it would
    change pre-existing behaviour. Pinned as a decision, so flipping it is a
    deliberate act rather than a drive-by consistency edit."""
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateTable

    ddl = str(CreateTable(TaskQueueModel.__table__).compile(dialect=mysql.dialect()))
    line = next(ln for ln in ddl.splitlines() if ln.strip().startswith("env "))
    assert "COLLATE" not in line, f"env collation changed deliberately? {line}"


def test_case_variants_are_distinct_keys(repo):
    """What ``utf8mb4_bin`` buys: under the default ``_ci`` collation these two
    would be the same key in the unique index. Asserted on SQLite (BINARY
    natively) so the intent is recorded, even though only the DDL test above
    can catch a MySQL-side regression."""
    a = _enqueue_result(repo, idempotency_key="publish:Bot-A:poll")
    b = _enqueue_result(repo, idempotency_key="publish:bot-a:poll")
    assert (a.created, b.created) == (True, True)
    assert a.record.id != b.record.id


@pytest.mark.parametrize("key", ["k1 ", " k1", " k1 ", "k1\t", "\nk1"])
def test_keys_with_surrounding_whitespace_are_rejected(repo, key):
    """What ``utf8mb4_bin`` does *not* buy: it is PAD SPACE, so 'k1' and 'k1 '
    still compare equal in the unique index on MySQL/OceanBase while staying
    distinct here. The collation alone cannot close this.

    Rejecting keys whose ends could be padded away closes it independently of
    the engine's pad attribute: if no accepted key carries trailing whitespace,
    PAD SPACE can never merge two accepted keys. Asserting *rejection* is the
    point — the distinctness test this replaced passed on SQLite while encoding
    a guarantee production does not honour."""
    _enqueue_result(repo, idempotency_key="k1")  # the bare form is fine

    with pytest.raises(ValueError, match="leading or trailing whitespace"):
        _enqueue_result(repo, idempotency_key=key)

    assert len(_all_rows(repo)) == 1  # nothing extra inserted


# ── mixed-version writers (rollout safety) ──────────────────────────────────


def _terminate_without_releasing_the_key(repo, task_id, status=TaskStatus.SUCCEEDED):
    """Simulate a worker running code from *before* this change: it sets a
    terminal status and knows nothing about ``active_idempotency_key``, so it
    leaves the key populated. Exactly what an un-upgraded pod in a mixed-version
    fleet would write."""
    with repo._db.orm_session() as db:
        db.query(TaskQueueModel).filter(TaskQueueModel.id == task_id).update(
            {TaskQueueModel.status: status.value}, synchronize_session=False
        )


@pytest.mark.parametrize(
    "terminal", [TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.TIMED_OUT]
)
def test_key_stranded_by_a_pre_upgrade_worker_fails_loudly_not_silently(repo, terminal):
    """The whole point of excluding terminal rows in ``_find_active_by_key``.

    A terminal row still holding its active key is unreachable through this
    code — every terminal transition releases it — but a pre-idempotency worker,
    a manual DB edit, or a future transition that forgets the release could
    write one. Without the status predicate the next enqueue is handed that
    *finished* task with ``created=False`` and its work vanishes, permanently,
    since nothing will ever free the key.

    Assert the loud failure instead: no live holder is found, the stranded row
    is identified, and enqueue raises naming the row to clear. An operator sees
    an actionable error; they do not see silence.

    It raises *immediately* rather than after exhausting the retry budget —
    retrying a permanently held key can never succeed, and spending the budget
    on it would report a fixable fault as if it were contention."""
    first = _enqueue_result(repo, idempotency_key="k1")
    _terminate_without_releasing_the_key(repo, first.record.id, terminal)
    assert _key_columns(repo, first.record.id) == ("k1", "k1")  # key still held

    with pytest.raises(RuntimeError, match="is terminal but never released it"):
        _enqueue_result(repo, idempotency_key="k1")

    # And nothing was silently joined to the finished task.
    assert len(_all_rows(repo)) == 1


def test_a_properly_released_key_is_reusable_after_the_same_terminal_state(repo):
    """The contrast case, so the test above is clearly about the *stranded* key
    and not about terminal rows generally. Released properly, the key is free
    and a re-enqueue creates a genuinely new row."""
    first = _enqueue_result(repo, idempotency_key="k1")
    _claim(repo, "W")
    assert repo.complete(task_id=first.record.id, worker_id="W") is True
    assert _key_columns(repo, first.record.id) == ("k1", None)  # audit kept, key freed

    second = _enqueue_result(repo, idempotency_key="k1")
    assert second.created is True
    assert second.record.id != first.record.id


# ── task_type padding at the enqueue boundary ───────────────────────────────


@pytest.mark.parametrize("task_type", ["job ", " job", " job ", "job\t", "\njob"])
def test_keyed_enqueue_rejects_a_padded_task_type(repo, task_type):
    """``HandlerRegistry`` cannot cover this: ``enqueue`` never consults it, and
    the worker tolerates persisted types with no handler, so a row can carry a
    ``task_type`` no registry ever saw.

    The harm runs opposite to intuition. The padded row is the one that cannot
    run — the worker fails an unregistered type — but on MySQL/OceanBase it
    shares a dedup slot with the bare type, so a *live* ``"job "`` row holding
    ``k1`` makes a legitimate ``"job"`` enqueue for ``k1`` join it with
    ``created=False``. The work suppressed is the work that would have run."""
    with pytest.raises(ValueError, match="leading or trailing whitespace"):
        _enqueue_result(repo, task_type=task_type, idempotency_key="k1")

    assert _all_rows(repo) == []


@pytest.mark.parametrize("task_type", ["job ", " job", "job\t"])
def test_unkeyed_enqueue_still_accepts_any_task_type(repo, task_type):
    """The scoping is deliberate, not an oversight. An un-keyed row has a NULL
    ``active_idempotency_key`` and so never enters the unique index — its
    padding cannot collide with anything. Validating it would change behaviour
    for un-keyed callers, whom this change leaves exactly as they were."""
    record = _enqueue(repo, task_type=task_type)
    assert record.task_type == task_type  # stored verbatim, as before
    assert _key_columns(repo, record.id) == (None, None)


def test_padded_task_type_is_rejected_through_the_service_facade(repo):
    """Adopters call the service, so the guard has to hold on that path too."""
    service = TaskQueueService(
        repo, HandlerRegistry(), WorkerWakeup(), TaskQueueConfig(app=APP), NoopTracer()
    )
    with pytest.raises(ValueError, match="leading or trailing whitespace"):
        service.enqueue("job ", {}, 3600, idempotency_key="k1")
    assert _all_rows(repo) == []


def test_max_task_type_length_tracks_the_column_width():
    """Read off the column, like the key bound, so schema and check cannot drift."""
    assert _MAX_TASK_TYPE_LEN == TaskQueueModel.__table__.c.task_type.type.length


def test_keyed_enqueue_accepts_a_task_type_exactly_at_the_limit(repo):
    """The bound is inclusive — the boundary value must not be rejected."""
    res = _enqueue_result(
        repo, task_type="t" * _MAX_TASK_TYPE_LEN, idempotency_key="k1"
    )
    assert res.created is True
    assert res.record.task_type == "t" * _MAX_TASK_TYPE_LEN


def test_keyed_enqueue_rejects_an_over_long_task_type(repo):
    """``task_type`` is a scope column of the dedup index, so a non-strict
    MySQL/OceanBase truncating it files the row under the *truncated* scope
    while ``_find_active_by_key`` searches for the full string. The duplicate
    then conflicts with a row it cannot find, burns the retry budget, and raises
    — where the contract promises the live holder with ``created=False``."""
    with pytest.raises(ValueError, match="task_type exceeds"):
        _enqueue_result(
            repo, task_type="t" * (_MAX_TASK_TYPE_LEN + 1), idempotency_key="k1"
        )

    assert _all_rows(repo) == []


def test_two_task_types_sharing_a_truncation_prefix_are_both_rejected(repo):
    """The concrete collision the bound prevents: two distinct types that a
    truncating server would store as the same 100-char value would otherwise
    share one dedup slot, so one caller's keyed enqueue joins the other's task."""
    base = "t" * _MAX_TASK_TYPE_LEN
    for suffix in ("aaa", "bbb"):
        with pytest.raises(ValueError, match="task_type exceeds"):
            _enqueue_result(repo, task_type=base + suffix, idempotency_key="k1")

    assert _all_rows(repo) == []


def test_unkeyed_enqueue_still_accepts_an_over_long_task_type(repo):
    """Deliberate scoping, matching the padding rule: an un-keyed row has a NULL
    active key, never enters the unique index, and so cannot collide however it
    is stored. Validating it would change un-keyed behaviour."""
    record = _enqueue(repo, task_type="t" * (_MAX_TASK_TYPE_LEN + 50))
    assert len(record.task_type) == _MAX_TASK_TYPE_LEN + 50  # SQLite stores it whole
    assert _key_columns(repo, record.id) == (None, None)
