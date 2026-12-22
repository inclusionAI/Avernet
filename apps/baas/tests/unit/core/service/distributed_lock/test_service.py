"""Tests for DistributedLockService."""

import threading
import time
from unittest.mock import MagicMock

import pytest

from secbaas.community.core.service.distributed_lock import DistributedLockService
from secbaas.community.core.service.distributed_lock._service import LockContext


@pytest.fixture
def repository():
    return MagicMock()


@pytest.fixture
def lock_service(repository):
    return DistributedLockService(
        repository,
        default_expire_seconds=30,
        renew_interval_seconds=10,
    )


@pytest.fixture
def lock_service_no_renew(repository):
    return DistributedLockService(
        repository,
        default_expire_seconds=5,
        renew_interval_seconds=0,
    )


@pytest.fixture
def lock_service_short_renew(repository):
    return DistributedLockService(
        repository,
        default_expire_seconds=5,
        renew_interval_seconds=0.05,
    )


@pytest.fixture(autouse=True)
def reset_service_state(lock_service):
    """Reset service-level state before each test to ensure test isolation."""
    with lock_service._local_lock:
        lock_service._lock_contexts.clear()
    yield
    with lock_service._local_lock:
        for ctx in list(lock_service._lock_contexts.values()):
            if ctx.renew_thread and ctx.renew_thread.is_alive():
                ctx.stop_renew.set()
                ctx.renew_thread.join(timeout=2.0)
        lock_service._lock_contexts.clear()


# ── LockContext tests ────────────────────────────────────────────


class TestLockContext:
    def test_default_values(self):
        ctx = LockContext(lock_name="test", lock_holder="h1", expire_time=MagicMock())
        assert ctx.lock_name == "test"
        assert ctx.lock_holder == "h1"
        assert ctx.reentrant_count == 1
        assert ctx.renew_thread is None
        assert not ctx.stop_renew.is_set()
        assert ctx.acquired is False

    def test_explicit_values(self):
        import datetime

        ts = datetime.datetime(2024, 1, 1, 12, 0, 0)
        thread = threading.Thread(target=lambda: None)
        ctx = LockContext(
            lock_name="test",
            lock_holder="h1",
            expire_time=ts,
            reentrant_count=3,
            renew_thread=thread,
            acquired=True,
        )
        assert ctx.expire_time == ts
        assert ctx.reentrant_count == 3
        assert ctx.renew_thread is thread
        assert ctx.acquired is True

    def test_state_transitions(self):
        ctx = LockContext(lock_name="test", lock_holder="h1", expire_time=MagicMock())
        assert ctx.acquired is False
        ctx.acquired = True
        assert ctx.acquired is True
        ctx.acquired = False
        assert ctx.acquired is False


# ── acquire_lock tests ───────────────────────────────────────────


class TestAcquireLock:
    def test_acquire_success(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True

        ctx = lock_service.acquire_lock("mylock", lock_holder="holder1")

        assert ctx.acquired is True
        assert ctx.lock_name == "mylock"
        assert ctx.lock_holder == "holder1"
        assert ctx.reentrant_count == 1
        repository.try_acquire_lock.assert_called_once()

    def test_acquire_auto_generates_holder(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True

        ctx = lock_service.acquire_lock("mylock")

        assert ctx.acquired is True
        assert ctx.lock_holder is not None
        assert "_" in ctx.lock_holder

    def test_acquire_default_expire(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True

        ctx = lock_service.acquire_lock("mylock", lock_holder="h1")

        assert ctx.acquired is True
        import datetime

        delta = ctx.expire_time - datetime.datetime.now()
        assert 28 <= delta.total_seconds() <= 32

    def test_acquire_custom_expire(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True

        ctx = lock_service.acquire_lock("mylock", lock_holder="h1", expire_seconds=60)

        assert ctx.acquired is True
        import datetime

        delta = ctx.expire_time - datetime.datetime.now()
        assert 58 <= delta.total_seconds() <= 62

    def test_acquire_fails_when_already_held_by_other(self, lock_service, repository):
        repository.try_acquire_lock.return_value = False

        ctx = lock_service.acquire_lock("mylock", lock_holder="holder1")

        assert ctx.acquired is False
        assert ctx.lock_name == "mylock"
        assert ctx.lock_holder == "holder1"

    def test_acquire_reentrant_same_holder(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True

        ctx1 = lock_service.acquire_lock("mylock", lock_holder="h1")
        assert ctx1.reentrant_count == 1

        ctx2 = lock_service.acquire_lock("mylock", lock_holder="h1")
        assert ctx2 is ctx1
        assert ctx2.reentrant_count == 2

        ctx3 = lock_service.acquire_lock("mylock", lock_holder="h1")
        assert ctx3.reentrant_count == 3

    def test_acquire_expired_lock_taken_over(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True

        ctx = lock_service.acquire_lock("mylock", lock_holder="new_holder")

        assert ctx.acquired is True
        assert ctx.lock_holder == "new_holder"

    def test_acquire_try_acquire_returns_false(self, lock_service, repository):
        repository.try_acquire_lock.return_value = False

        ctx = lock_service.acquire_lock("mylock", lock_holder="new_holder")

        assert ctx.acquired is False

    def test_acquire_when_holder_already_owns_in_db(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True

        ctx = lock_service.acquire_lock("mylock", lock_holder="holder1")

        assert ctx.acquired is True
        assert ctx.lock_holder == "holder1"

    def test_acquire_try_acquire_raises_exception(self, lock_service, repository):
        repository.try_acquire_lock.side_effect = Exception("db error")

        ctx = lock_service.acquire_lock("mylock", lock_holder="h1")

        assert ctx.acquired is False

    def test_acquire_general_exception(self, lock_service, repository):
        repository.try_acquire_lock.side_effect = Exception("db error")

        ctx = lock_service.acquire_lock("mylock", lock_holder="h1")

        assert ctx.acquired is False

    def test_acquire_blocking_success_after_retry(self, lock_service, repository):
        call_count = [0]

        def side_effect(*, lock_name, lock_holder, expire_time):
            call_count[0] += 1
            if call_count[0] <= 1:
                return False
            return True

        repository.try_acquire_lock.side_effect = side_effect

        ctx = lock_service.acquire_lock(
            "mylock", lock_holder="h1", block=True, block_timeout=5.0
        )

        assert ctx.acquired is True
        assert call_count[0] >= 2

    def test_acquire_blocking_timeout(self, lock_service, repository):
        repository.try_acquire_lock.return_value = False

        ctx = lock_service.acquire_lock(
            "mylock", lock_holder="h1", block=True, block_timeout=0.05
        )

        assert ctx.acquired is False

    def test_acquire_lock_name_in_context_different_holder(
        self, lock_service, repository
    ):
        """Lock name in context but with different holder — falls through to DB."""
        import datetime

        with lock_service._local_lock:
            existing_ctx = LockContext(
                lock_name="mylock",
                lock_holder="other_holder",
                expire_time=datetime.datetime.now(),
            )
            lock_service._lock_contexts["mylock"] = existing_ctx

        repository.try_acquire_lock.return_value = True

        ctx = lock_service.acquire_lock("mylock", lock_holder="h1")

        assert ctx.acquired is True
        assert ctx.lock_holder == "h1"


# ── release_lock tests ───────────────────────────────────────────


class TestReleaseLock:
    def test_release_not_in_context(self, lock_service):
        result = lock_service.release_lock("nonexistent", lock_holder="h1")
        assert result is False

    def test_release_holder_mismatch(self, lock_service):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        result = lock_service.release_lock("mylock", lock_holder="h2")
        assert result is False

    def test_release_holder_in_context_uses_context_holder_when_none(
        self, lock_service, repository
    ):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.delete_lock.return_value = True

        result = lock_service.release_lock("mylock")

        assert result is True
        # R2（本修复）：释放按 expected_holder 守卫，只删除本持有者名下的行。
        repository.delete_lock.assert_called_once_with("mylock", expected_holder="h1")

    def test_release_reentrant_decrements(self, lock_service, repository):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
            reentrant_count=3,
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        result = lock_service.release_lock("mylock", lock_holder="h1")
        assert result is True
        assert ctx.reentrant_count == 2
        assert "mylock" in lock_service._lock_contexts

    def test_release_final_decrements_to_zero_then_deletes(
        self, lock_service, repository
    ):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
            reentrant_count=1,
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.delete_lock.return_value = True

        result = lock_service.release_lock("mylock", lock_holder="h1")

        assert result is True
        assert "mylock" not in lock_service._lock_contexts
        repository.delete_lock.assert_called_once_with("mylock", expected_holder="h1")

    def test_release_lock_delete_lock_returns_false(self, lock_service, repository):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
            reentrant_count=1,
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.delete_lock.return_value = False

        result = lock_service.release_lock("mylock", lock_holder="h1")

        assert result is False
        assert "mylock" not in lock_service._lock_contexts

    def test_release_lock_exception(self, lock_service, repository):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
            reentrant_count=1,
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.delete_lock.side_effect = Exception("db error")

        result = lock_service.release_lock("mylock", lock_holder="h1")

        # S1 (Issue 2-A): DB 删除抛异常时本地簿记保留，便于上层重试或 watchdog 回收，
        # 避免出现"本地簿记已删但 DB 锁行残留"的孤儿锁。
        assert result is False
        assert "mylock" in lock_service._lock_contexts

    def test_release_lock_db_delete_success_removes_bookkeeping(
        self, lock_service, repository
    ):
        """S1: DB 删除成功 → 本地簿记同步删除。"""
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
            reentrant_count=1,
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.delete_lock.return_value = True

        result = lock_service.release_lock("mylock", lock_holder="h1")

        assert result is True
        assert "mylock" not in lock_service._lock_contexts

    def test_release_lock_db_delete_false_removes_bookkeeping(
        self, lock_service, repository
    ):
        """S1: DB 行不存在（delete_lock=False）→ 清理簿记避免误判持有。"""
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
            reentrant_count=1,
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.delete_lock.return_value = False

        result = lock_service.release_lock("mylock", lock_holder="h1")

        assert result is False
        assert "mylock" not in lock_service._lock_contexts


# ── release path 1205 contention tests (CDO: bot_run_timeout_scan_lock) ──


def _make_lock_wait_timeout():
    """Fabricate a genuine SQLAlchemy DatabaseError wrapping MySQL errno 1205."""
    from sqlalchemy.exc import DatabaseError as SADatabaseError

    orig = MagicMock()
    orig.errno = 1205
    orig.__str__.return_value = (
        "1205 (HY000): Lock wait timeout exceeded; try restarting transaction"
    )
    return SADatabaseError("DELETE ...", {}, orig)


class TestReleaseLockWaitContention:
    """本修复：释放路径撞上 OceanBase/MySQL 1205 行锁竞争的行为。"""

    def _ctx_in_context(self, lock_service):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
            reentrant_count=1,
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx
        return ctx

    def test_release_retries_lock_wait_timeout_then_succeeds(
        self, lock_service, repository
    ):
        """R3：1205 视为瞬时竞争 → 有界重试，第二次成功即正常释放。"""
        lock_service.RELEASE_LOCK_WAIT_RETRY_BACKOFF_SECONDS = 0
        self._ctx_in_context(lock_service)

        repository.delete_lock.side_effect = [
            _make_lock_wait_timeout(),
            True,
        ]

        result = lock_service.release_lock("mylock", lock_holder="h1")

        assert result is True
        assert "mylock" not in lock_service._lock_contexts
        assert repository.delete_lock.call_count == 2
        repository.delete_lock.assert_called_with("mylock", expected_holder="h1")

    def test_release_lock_wait_timeout_exhausted_keeps_bookkeeping(
        self, lock_service, repository, caplog
    ):
        """R3：1205 重试耗尽 → 行由 expire_time TTL 自愈；簿记保留供
        watchdog 回收；以 WARNING 结束，不以 ERROR 放大（CDO 观察的
        `_release_lock_internal` 1205 即此类瞬时竞争）。"""
        import logging

        lock_service.RELEASE_LOCK_WAIT_RETRY_BACKOFF_SECONDS = 0
        self._ctx_in_context(lock_service)

        repository.delete_lock.side_effect = _make_lock_wait_timeout()

        with caplog.at_level(logging.WARNING):
            result = lock_service.release_lock("mylock", lock_holder="h1")

        assert result is False
        assert "mylock" in lock_service._lock_contexts
        assert repository.delete_lock.call_count == (
            lock_service.RELEASE_LOCK_WAIT_RETRY_ATTEMPTS
        )
        assert any("release deferred" in r.message for r in caplog.records), caplog.text
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    def test_release_non_timeout_db_error_keeps_error_semantics(
        self, lock_service, repository, caplog
    ):
        """R3：非 1205 的 DB 异常不走重试，维持既有 ERROR + 保留簿记。"""
        import logging

        lock_service.RELEASE_LOCK_WAIT_RETRY_BACKOFF_SECONDS = 0
        self._ctx_in_context(lock_service)

        repository.delete_lock.side_effect = Exception("db error")

        with caplog.at_level(logging.WARNING):
            result = lock_service.release_lock("mylock", lock_holder="h1")

        assert result is False
        assert "mylock" in lock_service._lock_contexts
        assert repository.delete_lock.call_count == 1
        assert [r for r in caplog.records if r.levelname == "ERROR"], (
            "non-1205 DB errors must stay error-level"
        )

    def test_release_retry_backoff_outside_local_lock(self, lock_service, repository):
        """R5（QR P2 修复）：释放路径的守卫删除与 1205 退避重试移出
        ``_local_lock`` 临界区 —— 重试回退期间，同进程其它锁操作不被一次
        释放竞争阻塞（此前退避 sleep 与每次 delete_lock 的行锁等待都在
        临界区内，最坏阻塞约 3×DB 锁等待超时）。"""
        import threading

        lock_service.RELEASE_LOCK_WAIT_RETRY_BACKOFF_SECONDS = 0.5
        self._ctx_in_context(lock_service)

        first_delete_dispatched = threading.Event()

        def _delete_raise_1205(*args, **kwargs):
            first_delete_dispatched.set()
            raise _make_lock_wait_timeout()

        repository.delete_lock.side_effect = _delete_raise_1205

        results = []
        release_thread = threading.Thread(
            target=lambda: results.append(
                lock_service.release_lock("mylock", lock_holder="h1")
            )
        )
        release_thread.start()

        try:
            # 第一次 delete_lock 已发出：此后的退避/重试窗口内，
            # _local_lock 必须立即可得（不存在长临界区持锁）。
            assert first_delete_dispatched.wait(timeout=5.0)
            assert lock_service._local_lock.acquire(timeout=0.1), (
                "1205 retry backoff must not hold the _local_lock critical section"
            )
        finally:
            lock_service._local_lock.release()
            release_thread.join(timeout=10.0)

        assert not release_thread.is_alive()
        assert results == [False]
        assert repository.delete_lock.call_count == (
            lock_service.RELEASE_LOCK_WAIT_RETRY_ATTEMPTS
        )


# ── try_lock context manager tests ───────────────────────────────


class TestTryLock:
    def test_acquired_then_releases(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True
        repository.delete_lock.return_value = True

        with lock_service.try_lock("mylock", lock_holder="h1") as ctx:
            assert ctx.acquired is True
            assert ctx.lock_name == "mylock"

        assert "mylock" not in lock_service._lock_contexts

    def test_not_acquired_does_not_release(self, lock_service, repository):
        repository.try_acquire_lock.return_value = False

        with lock_service.try_lock("mylock", lock_holder="h1") as ctx:
            assert ctx.acquired is False

        assert "mylock" not in lock_service._lock_contexts

    def test_try_lock_with_blocking(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True
        repository.delete_lock.return_value = True

        with lock_service.try_lock(
            "mylock", lock_holder="h1", block=True, block_timeout=2.0
        ) as ctx:
            assert ctx.acquired is True

    def test_try_lock_reentrant_with_cm(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True
        repository.delete_lock.return_value = True

        with lock_service.try_lock("mylock", lock_holder="h1") as ctx1:
            assert ctx1.acquired is True
            assert ctx1.reentrant_count == 1

            with lock_service.try_lock("mylock", lock_holder="h1") as ctx2:
                assert ctx2 is ctx1
                assert ctx2.reentrant_count == 2

        assert "mylock" not in lock_service._lock_contexts


# ── Auto-renew thread tests ──────────────────────────────────────


class TestAutoRenew:
    def test_start_renew_starts_daemon_thread(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True

        ctx = lock_service.acquire_lock("mylock", lock_holder="h1")

        assert ctx.renew_thread is not None
        assert ctx.renew_thread.is_alive()
        assert ctx.renew_thread.daemon is True

        _stop_thread(ctx)

    def test_renew_disabled_when_interval_zero(self, lock_service_no_renew, repository):
        repository.try_acquire_lock.return_value = True

        ctx = lock_service_no_renew.acquire_lock("mylock", lock_holder="h1")

        assert ctx.renew_thread is None

    def test_renew_updates_expire_time(self, lock_service_short_renew, repository):
        repository.try_acquire_lock.return_value = True

        call_counter = [0]

        def delayed_update_expire_time(*, lock_name, expire_time):
            call_counter[0] += 1
            return 1

        repository.update_expire_time.side_effect = delayed_update_expire_time

        ctx = lock_service_short_renew.acquire_lock("mylock", lock_holder="h1")
        assert ctx.renew_thread is not None

        time.sleep(0.3)

        _stop_thread(ctx)

        assert call_counter[0] >= 1

    def test_renew_thread_stops_on_release(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True
        repository.delete_lock.return_value = True

        ctx = lock_service.acquire_lock("mylock", lock_holder="h1")
        assert ctx.renew_thread is not None
        assert ctx.renew_thread.is_alive()

        lock_service.release_lock("mylock", lock_holder="h1")

        ctx.renew_thread.join(timeout=2.0)
        assert ctx.renew_thread.is_alive() is False

    def test_renew_thread_breaks_on_failure(self, lock_service_short_renew, repository):
        repository.try_acquire_lock.return_value = True
        repository.update_expire_time.return_value = 0

        ctx = lock_service_short_renew.acquire_lock("mylock", lock_holder="h1")
        assert ctx.renew_thread is not None

        ctx.renew_thread.join(timeout=2.0)
        assert ctx.renew_thread.is_alive() is False

    def test_renew_thread_breaks_on_exception(
        self, lock_service_short_renew, repository
    ):
        repository.try_acquire_lock.return_value = True
        repository.update_expire_time.side_effect = Exception("renew error")

        ctx = lock_service_short_renew.acquire_lock("mylock", lock_holder="h1")
        assert ctx.renew_thread is not None

        ctx.renew_thread.join(timeout=2.0)
        assert ctx.renew_thread.is_alive() is False

    def test_stop_renew_no_thread(self, lock_service):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
        )
        lock_service._stop_renew_thread(ctx)

    def test_renew_worker_stops_when_event_set(self, lock_service, repository):
        repository.try_acquire_lock.return_value = True

        ctx = lock_service.acquire_lock("mylock", lock_holder="h1")
        assert ctx.renew_thread is not None

        ctx.stop_renew.set()
        ctx.renew_thread.join(timeout=2.0)
        assert ctx.renew_thread.is_alive() is False


# ── is_lock_held tests ───────────────────────────────────────────


class TestIsLockHeld:
    def test_held_in_local_context(self, lock_service, repository):
        import datetime

        repository.get_by_lock_name.return_value = None

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        assert lock_service.is_lock_held("mylock") is True
        assert lock_service.is_lock_held("mylock", lock_holder="h1") is True
        assert lock_service.is_lock_held("mylock", lock_holder="h2") is False

    def test_not_held_local_or_db(self, lock_service, repository):
        repository.get_by_lock_name.return_value = None

        assert lock_service.is_lock_held("mylock") is False

    def test_held_in_db_not_expired(self, lock_service, repository):
        import datetime

        record = MagicMock()
        record.expire_time = datetime.datetime.now() + datetime.timedelta(seconds=30)
        record.lock_holder = "h1"
        repository.get_by_lock_name.return_value = record

        assert lock_service.is_lock_held("mylock") is True
        assert lock_service.is_lock_held("mylock", lock_holder="h1") is True
        assert lock_service.is_lock_held("mylock", lock_holder="h2") is False

    def test_held_in_db_expired(self, lock_service, repository):
        import datetime

        record = MagicMock()
        record.expire_time = datetime.datetime.now() - datetime.timedelta(seconds=30)
        record.lock_holder = "h1"
        repository.get_by_lock_name.return_value = record

        assert lock_service.is_lock_held("mylock") is False


# ── renew_lock tests ─────────────────────────────────────────────


class TestRenewLock:
    def test_renew_not_in_context(self, lock_service):
        result = lock_service.renew_lock("mylock", "h1")
        assert result is False

    def test_renew_holder_mismatch(self, lock_service):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        result = lock_service.renew_lock("mylock", "h2")
        assert result is False

    def test_renew_success(self, lock_service, repository):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.update_expire_time.return_value = 1

        result = lock_service.renew_lock("mylock", "h1", additional_seconds=60)

        assert result is True
        repository.update_expire_time.assert_called_once()

    def test_renew_default_seconds(self, lock_service, repository):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.update_expire_time.return_value = 1

        result = lock_service.renew_lock("mylock", "h1")

        assert result is True

    def test_renew_update_fails(self, lock_service, repository):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.update_expire_time.return_value = 0

        result = lock_service.renew_lock("mylock", "h1")
        assert result is False

    def test_renew_exception(self, lock_service, repository):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.update_expire_time.side_effect = Exception("error")

        result = lock_service.renew_lock("mylock", "h1")
        assert result is False


# ── force_unlock tests ───────────────────────────────────────────


class TestForceUnlock:
    def test_not_in_context(self, lock_service, repository):
        repository.delete_lock.return_value = True

        result = lock_service.force_unlock("mylock")

        assert result is True
        repository.delete_lock.assert_called_once_with("mylock")

    def test_in_context_stops_thread(self, lock_service, repository):
        import datetime

        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=datetime.datetime.now(),
            acquired=True,
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        repository.delete_lock.return_value = True

        result = lock_service.force_unlock("mylock")

        assert result is True
        assert "mylock" not in lock_service._lock_contexts
        repository.delete_lock.assert_called_once_with("mylock")

    def test_delete_lock_returns_false(self, lock_service, repository):
        repository.delete_lock.return_value = False

        result = lock_service.force_unlock("mylock")

        assert result is False


# ── get_lock_info tests ──────────────────────────────────────────


class TestGetLockInfo:
    def test_in_local_context(self, lock_service):
        import datetime

        ts = datetime.datetime(2024, 1, 1, 12, 0, 0)
        ctx = LockContext(
            lock_name="mylock",
            lock_holder="h1",
            expire_time=ts,
            reentrant_count=2,
            acquired=True,
        )
        with lock_service._local_lock:
            lock_service._lock_contexts["mylock"] = ctx

        info = lock_service.get_lock_info("mylock")

        assert info is not None
        assert info["lock_name"] == "mylock"
        assert info["lock_holder"] == "h1"
        assert info["reentrant_count"] == 2
        assert info["acquired"] is True
        assert info["source"] == "local_context"

    def test_in_database(self, lock_service, repository):
        import datetime

        record = MagicMock()
        record.lock_name = "db_lock"
        record.lock_holder = "db_holder"
        record.expire_time = datetime.datetime(2024, 6, 1, 12, 0, 0)
        record.gmt_create = datetime.datetime(2024, 1, 1, 0, 0, 0)
        record.gmt_modified = datetime.datetime(2024, 1, 2, 0, 0, 0)
        repository.get_by_lock_name.return_value = record

        info = lock_service.get_lock_info("db_lock")

        assert info is not None
        assert info["lock_name"] == "db_lock"
        assert info["lock_holder"] == "db_holder"
        assert info["source"] == "database"

    def test_not_found(self, lock_service, repository):
        repository.get_by_lock_name.return_value = None

        info = lock_service.get_lock_info("nonexistent")
        assert info is None


# ── Helpers ──────────────────────────────────────────────────────


def _stop_thread(ctx: LockContext) -> None:
    """Stop a renew thread and wait for it to finish."""
    ctx.stop_renew.set()
    if ctx.renew_thread and ctx.renew_thread.is_alive():
        ctx.renew_thread.join(timeout=2.0)
