"""Time the DEFAULT_ONLY repository entry point on a local disposable SQLite fixture."""

from collections import defaultdict
from contextlib import contextmanager
import sqlite3
from statistics import median
from time import perf_counter_ns

from sqlalchemy import event

from agentclaw.community.core.repository.implementations.skill_center.capability_desired_state import (
    CapabilityDesiredStateRepository,
)

from .capability_desired_state_support import _Database
from .test_default_sync_member_batches import (
    SYNC_SCOPE,
    _expected_plan,
    _reset_installations,
    _seed,
)


class TimedDatabase(_Database):
    def __init__(self):
        super().__init__()
        self.timings = {}

    @contextmanager
    def orm_session(self):
        start = perf_counter_ns()
        with super().transactional_orm_session() as session:
            yield session
        self.timings["read_ms"] = (perf_counter_ns() - start) / 1e6

    @contextmanager
    def transactional_orm_session(self):
        start = perf_counter_ns()
        with super().transactional_orm_session() as session:
            yield session
        self.timings["write_ms"] = (perf_counter_ns() - start) / 1e6


class CountedRepository(CapabilityDesiredStateRepository):
    def __init__(self, db):
        super().__init__(db)
        self.sql_count = 0
        self.plan_counts = []
        event.listen(db.engine, "before_cursor_execute", self.count_sql)

    def count_sql(self, *args):
        self.sql_count += 1

    def _resolve_default_sync_plan(self, session, **kwargs):
        start_count = self.sql_count
        plan = super()._resolve_default_sync_plan(session, **kwargs)
        self.plan_counts.append(self.sql_count - start_count)
        return plan


def measure(set_count, *, drift):
    db = TimedDatabase()
    _seed(db, set_count)
    repo = CountedRepository(db)
    samples = defaultdict(list)
    for iteration in range(35):
        _reset_installations(db, set_count, drift=drift)
        db.timings.clear()
        repo.plan_counts.clear()
        repo.sql_count = 0
        start = perf_counter_ns()
        plan = repo.sync_default_installations(**SYNC_SCOPE)
        total_ms = (perf_counter_ns() - start) / 1e6
        assert ("write_ms" in db.timings) == drift
        if set_count:
            assert plan == _expected_plan(set_count, drift=drift)
        if iteration >= 5:
            samples["total_ms"].append(total_ms)
            for key, elapsed_ms in db.timings.items():
                samples[key].append(elapsed_ms)
            samples["total_sql"].append(repo.sql_count)
            samples["plan_sql_each"].append(tuple(repo.plan_counts))
    db.engine.dispose()
    assert len(set(samples["plan_sql_each"])) == len(set(samples["total_sql"])) == 1
    print(f"{set_count=}, {drift=}, plan SQL {samples['plan_sql_each'][0]}, "
          f"total SQL {samples['total_sql'][0]}, "
          + ", ".join(f"{key}={median(vals):.3f}" for key, vals in samples.items()
                      if key.endswith("_ms")))


def test_benchmark_default_sync_members():
    print(f"SQLite {sqlite3.sqlite_version}, 5 warmups + 30 measured calls per cell")
    measure(0, drift=False)
    for count in (1, 4, 16):
        for has_drift in (False, True):
            measure(count, drift=has_drift)
