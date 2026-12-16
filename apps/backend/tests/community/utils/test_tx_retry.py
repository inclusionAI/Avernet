"""Tests for the transaction-conflict retry used by swarm repositories.

Scope: prove the decorator retries exactly the transient MySQL/MariaDB
serialization conflicts and nothing else, and that repository writes actually
carry it. A retry that fires on a real error would turn a crash into a silent
wrong answer, so the negative cases matter as much as the positive ones.
"""
from __future__ import annotations

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError

from agentclaw.community.utils.tx_retry import (
    DEFAULT_ATTEMPTS,
    is_transient_conflict,
    retry_on_conflict,
)


def _dbapi_error(errno: int) -> DBAPIError:
    """A DBAPIError shaped like the driver's, carrying a MySQL errno."""
    orig = OperationalError(
        f"({errno}) fake",
        {"fake": None},
        Exception(f"({errno}, 'fake')"),
    )
    orig.orig = _Orig(errno)
    return orig


class _Orig(Exception):
    """Stands in for the driver's exception, which carries ``args[0]``."""

    def __init__(self, errno: int) -> None:
        super().__init__(errno, "fake")


class TestClassification:
    @pytest.mark.parametrize("errno", [1020, 1205, 1213])
    def test_transient_errnos_are_recognised(self, errno):
        assert is_transient_conflict(_dbapi_error(errno))

    @pytest.mark.parametrize("errno", [1062, 1146, 1045])
    def test_real_errors_are_not_retried(self, errno):
        """Duplicate key, missing table and bad credentials are permanent."""
        assert not is_transient_conflict(_dbapi_error(errno))

    def test_plain_exception_is_not_retried(self):
        assert not is_transient_conflict(RuntimeError("boom"))


class TestRetry:
    def test_conflict_is_retried_until_success(self):
        calls = []

        @retry_on_conflict(base_delay=0.0)
        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise _dbapi_error(1020)
            return "ok"

        assert flaky() == "ok"
        assert len(calls) == 3, "the whole call is re-run, not just a statement"

    def test_gives_up_after_the_attempt_budget(self):
        calls = []

        @retry_on_conflict(attempts=3, base_delay=0.0)
        def always_conflicts():
            calls.append(1)
            raise _dbapi_error(1213)

        with pytest.raises(DBAPIError):
            always_conflicts()
        assert len(calls) == 3

    def test_permanent_error_propagates_on_the_first_attempt(self):
        calls = []

        @retry_on_conflict(base_delay=0.0)
        def broken():
            calls.append(1)
            raise _dbapi_error(1146)

        with pytest.raises(DBAPIError):
            broken()
        assert len(calls) == 1, "a missing table must not be retried"

    def test_successful_call_is_untouched(self):
        @retry_on_conflict()
        def fine():
            return 42

        assert fine() == 42

    def test_wrapper_preserves_metadata(self):
        @retry_on_conflict()
        def documented() -> int:
            """Keep me."""
            return 1

        assert documented.__name__ == "documented"
        assert documented.__doc__ == "Keep me."

    def test_default_budget_is_bounded(self):
        assert 1 < DEFAULT_ATTEMPTS <= 10


class TestRepositoryWiring:
    """The writes that collided in the simulator must carry the decorator."""

    def test_run_repository_writes_are_guarded(self):
        from agentclaw.community.core.agentswarm.repository.run.impl import (
            RunRepository,
        )

        for name in ("create", "update_status", "fail_unclaimed"):
            assert hasattr(getattr(RunRepository, name), "__wrapped__"), (
                f"RunRepository.{name} lost its retry guard")

    def test_dispatch_repository_writes_are_guarded(self):
        from agentclaw.community.core.agentswarm.repository.run_dispatch.impl import (
            RunDispatchRepository,
        )

        for name in ("enqueue", "claim_batch", "reclaim_batch", "renew_lease",
                     "reschedule", "complete", "fail"):
            assert hasattr(getattr(RunDispatchRepository, name), "__wrapped__"), (
                f"RunDispatchRepository.{name} lost its retry guard")
