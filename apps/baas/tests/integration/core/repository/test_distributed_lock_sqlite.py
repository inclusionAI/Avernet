from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from secbaas.community.bootstrap import get_container
from secbaas.community.core.repository.distributed_lock import (
    DistributedLockRepository,
    LockRecord,
)

pytestmark = pytest.mark.integration


def _generate_uuid() -> str:
    return uuid4().hex


class TestDistributedLockSqliteOrmEquivalence:
    def test_try_acquire_and_get_roundtrip(self):
        repo: DistributedLockRepository = (
            get_container().repository.distributed_lock_repository()
        )
        lock_name = f"sqlite_lock_{_generate_uuid()[:12]}"
        lock_holder = _generate_uuid()
        expire_time = datetime.now() + timedelta(minutes=5)

        acquired = repo.try_acquire_lock(
            lock_name=lock_name,
            lock_holder=lock_holder,
            expire_time=expire_time,
        )
        assert acquired is True

        record = repo.get_by_lock_name(lock_name)
        assert isinstance(record, LockRecord)
        assert record.lock_name == lock_name
        assert record.lock_holder == lock_holder
        assert record.expire_time is not None

    def test_get_nonexistent(self):
        repo = get_container().repository.distributed_lock_repository()
        assert repo.get_by_lock_name(f"nonexistent_{_generate_uuid()}") is None

    def test_try_acquire_fails_when_held_by_other(self):
        repo = get_container().repository.distributed_lock_repository()
        lock_name = f"held_lock_{_generate_uuid()[:12]}"
        holder_a = _generate_uuid()
        holder_b = _generate_uuid()
        expire_time = datetime.now() + timedelta(minutes=5)

        acquired_a = repo.try_acquire_lock(
            lock_name=lock_name, lock_holder=holder_a, expire_time=expire_time
        )
        assert acquired_a is True

        acquired_b = repo.try_acquire_lock(
            lock_name=lock_name, lock_holder=holder_b, expire_time=expire_time
        )
        assert acquired_b is False

    def test_try_acquire_reentrant_renew(self):
        repo = get_container().repository.distributed_lock_repository()
        lock_name = f"reentrant_{_generate_uuid()[:12]}"
        holder = _generate_uuid()
        expire_time = datetime.now() + timedelta(minutes=5)

        acquired_1 = repo.try_acquire_lock(
            lock_name=lock_name, lock_holder=holder, expire_time=expire_time
        )
        assert acquired_1 is True

        acquired_2 = repo.try_acquire_lock(
            lock_name=lock_name,
            lock_holder=holder,
            expire_time=datetime.now() + timedelta(minutes=10),
        )
        assert acquired_2 is True

    def test_try_acquire_takes_over_expired(self):
        repo = get_container().repository.distributed_lock_repository()
        lock_name = f"expired_{_generate_uuid()[:12]}"
        old_holder = _generate_uuid()
        new_holder = _generate_uuid()

        acquired_old = repo.try_acquire_lock(
            lock_name=lock_name,
            lock_holder=old_holder,
            expire_time=datetime.now() - timedelta(minutes=10),
        )
        assert acquired_old is True

        acquired_new = repo.try_acquire_lock(
            lock_name=lock_name,
            lock_holder=new_holder,
            expire_time=datetime.now() + timedelta(minutes=5),
        )
        assert acquired_new is True

        record = repo.get_by_lock_name(lock_name)
        assert record is not None
        assert record.lock_holder == new_holder

    def test_update_expire_time(self):
        repo = get_container().repository.distributed_lock_repository()
        lock_name = f"expire_{_generate_uuid()[:12]}"
        holder = _generate_uuid()
        new_expire = datetime.now() + timedelta(minutes=15)

        repo.try_acquire_lock(
            lock_name=lock_name,
            lock_holder=holder,
            expire_time=datetime.now() + timedelta(minutes=5),
        )
        repo.update_expire_time(
            lock_name=lock_name,
            expire_time=new_expire,
        )

        record = repo.get_by_lock_name(lock_name)
        assert record is not None
        assert record.lock_holder == holder

    def test_delete_lock(self):
        repo = get_container().repository.distributed_lock_repository()
        lock_name = f"delete_{_generate_uuid()[:12]}"

        repo.try_acquire_lock(
            lock_name=lock_name,
            lock_holder=_generate_uuid(),
            expire_time=datetime.now() + timedelta(minutes=5),
        )
        deleted = repo.delete_lock(lock_name)
        assert deleted is True

        result = repo.get_by_lock_name(lock_name)
        assert result is None

    def test_delete_nonexistent_lock(self):
        repo = get_container().repository.distributed_lock_repository()
        assert repo.delete_lock(f"nonexistent_{_generate_uuid()}") is False

    def test_delete_lock_holder_guard_deletes_own_row(self):
        """R2（本修复）：expected_holder 命中时删除自己的行。"""
        repo = get_container().repository.distributed_lock_repository()
        lock_name = f"guard_{_generate_uuid()[:12]}"
        holder = _generate_uuid()

        repo.try_acquire_lock(
            lock_name=lock_name,
            lock_holder=holder,
            expire_time=datetime.now() + timedelta(minutes=5),
        )

        deleted = repo.delete_lock(lock_name, expected_holder=holder)

        assert deleted is True
        assert repo.get_by_lock_name(lock_name) is None

    def test_delete_lock_holder_guard_noop_on_taken_over_row(self):
        """R2（本修复）：行已被其他持有者 takeover 时，守卫删除为 no-op ——
        旧持有者的释放不得偷删新持有者的锁行。"""
        repo = get_container().repository.distributed_lock_repository()
        lock_name = f"takeover_{_generate_uuid()[:12]}"
        old_holder = _generate_uuid()
        new_holder = _generate_uuid()

        # old_holder 先持锁；行过期后被 new_holder takeover。
        repo.try_acquire_lock(
            lock_name=lock_name,
            lock_holder=old_holder,
            expire_time=datetime.now() - timedelta(minutes=1),
        )
        acquired_new = repo.try_acquire_lock(
            lock_name=lock_name,
            lock_holder=new_holder,
            expire_time=datetime.now() + timedelta(minutes=5),
        )
        assert acquired_new is True

        # old_holder 迟到的释放：守卫命不中 → no-op，new_holder 的行保留。
        deleted = repo.delete_lock(lock_name, expected_holder=old_holder)

        assert deleted is False
        record = repo.get_by_lock_name(lock_name)
        assert record is not None
        assert record.lock_holder == new_holder

        # holder-blind 删除（force_unlock 语义）保持既有行为：按名删除。
        deleted_blind = repo.delete_lock(lock_name)
        assert deleted_blind is True
        assert repo.get_by_lock_name(lock_name) is None

    def test_try_acquire_failfast_leaves_holder_untouched_when_held_unexpired(self):
        """A second caller against an unexpired held lock returns False; the
        fail-fast precheck short-circuits before the upsert so the existing
        holder row is left untouched (no ``gmt_modified`` bump, no 1205 path).
        """
        repo = get_container().repository.distributed_lock_repository()
        lock_name = f"failfast_{_generate_uuid()[:12]}"
        holder_a = _generate_uuid()
        holder_b = _generate_uuid()
        expire_time = datetime.now() + timedelta(minutes=5)

        acquired_a = repo.try_acquire_lock(
            lock_name=lock_name, lock_holder=holder_a, expire_time=expire_time
        )
        assert acquired_a is True

        before = repo.get_by_lock_name(lock_name)
        assert before is not None

        acquired_b = repo.try_acquire_lock(
            lock_name=lock_name, lock_holder=holder_b, expire_time=expire_time
        )
        assert acquired_b is False

        after = repo.get_by_lock_name(lock_name)
        assert after is not None
        assert after.lock_holder == holder_a
        assert after.gmt_modified == before.gmt_modified

    def test_concurrent_acquire_same_new_lock_no_conflict_raised(self):
        """Two holders racing for the same brand-new lock must not raise and
        must serialize via the upsert: exactly one acquires, the other gets
        ``False``, and no IntegrityError escapes the repository (the upsert
        path replaces the former three-step INSERT that produced 1062).
        """
        from concurrent.futures import ThreadPoolExecutor

        repo = get_container().repository.distributed_lock_repository()
        lock_name = f"race_{_generate_uuid()[:12]}"
        expire_time = datetime.now() + timedelta(minutes=5)
        holders = [f"holder-{_generate_uuid()[:6]}", f"holder-{_generate_uuid()[:6]}"]

        def _bid(holder):
            # Each thread uses its own holder; the repository yields bool and
            # must never propagate a unique-constraint IntegrityError.
            return repo.try_acquire_lock(
                lock_name=lock_name, lock_holder=holder, expire_time=expire_time
            )

        with ThreadPoolExecutor(max_workers=2) as ex:
            results = list(ex.map(_bid, holders))

        assert all(isinstance(r, bool) for r in results)
        assert sum(1 for r in results if r is True) == 1, results
        assert sum(1 for r in results if r is False) == 1, results

        record = repo.get_by_lock_name(lock_name)
        assert record is not None
        assert record.lock_holder in holders

    def test_delete_lock_1205_classified_as_conflict_not_error(self):
        """R4（QR P2 / codex inline 4931972424 修复）：真实 ORM 路径上的
        release 1205 在 ORM 装饰器层记为 WARNING(CONFLICT)，不打 ERROR。

        此前 ``_is_expected_distributed_lock_conflict`` 只豁免
        ``try_acquire_lock`` 的 IntegrityError，``delete_lock`` 的 1205 仍会
        经 ``with_orm_session`` 打 ``orm,delete_lock,FAILED`` ERROR ——
        服务层的重试让 1205 最多出现 3 条 ERROR，反而比修复前更多，"锁
        竞争不放大为告警"只在服务层成立。本用例经真实装饰仓储 + DBAPI
        边界注入 OceanBase 1205，断言 ORM 层同样降级。
        """
        import logging

        from sqlalchemy import event
        from sqlalchemy.exc import OperationalError

        repo = get_container().repository.distributed_lock_repository()
        engine = repo._database._plugin._sync_engine
        lock_name = f"lwt_{_generate_uuid()[:12]}"
        holder = _generate_uuid()
        trigger = {"fired": False}

        def _raise_1205(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("DELETE"):
                trigger["fired"] = True
                raise OperationalError(
                    statement,
                    parameters,
                    Exception(
                        "(1205, 'Lock wait timeout exceeded; "
                        "try restarting transaction')"
                    ),
                )

        orm_logger = logging.getLogger("orm")
        captured: list[logging.LogRecord] = []

        class _Capture(logging.Handler):
            def emit(self, record):
                captured.append(record)

        probe = _Capture(level=logging.WARNING)
        orm_logger.addHandler(probe)
        event.listen(engine, "before_cursor_execute", _raise_1205)
        try:
            with pytest.raises(OperationalError):
                repo.delete_lock(lock_name, expected_holder=holder)
        finally:
            event.remove(engine, "before_cursor_execute", _raise_1205)
            orm_logger.removeHandler(probe)

        assert trigger["fired"], "fault injection must hit the real DELETE path"
        messages = [record.getMessage() for record in captured]
        assert any("CONFLICT" in m for m in messages), messages
        assert not any("FAILED" in m for m in messages), (
            "release-path 1205 must not be ERROR-logged by the ORM decorator"
        )
