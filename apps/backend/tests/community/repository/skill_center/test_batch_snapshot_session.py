"""Snapshots stay inside the fenced mutation, including all-conflict batches."""

from contextlib import contextmanager

import pytest
from sqlalchemy import event

from agentclaw.community.core.repository.implementations.skill_center.capability_desired_state import (
    CapabilityDesiredStateRepository,
    DesiredStateMutation,
)

from .capability_desired_state_support import _Database


class _GuardedDatabase(_Database):
    """Fail immediately if a read opens another session inside a transaction."""

    depth = 0
    read_sessions = 0

    @contextmanager
    def transactional_orm_session(self):
        self.depth += 1
        try:
            with super().transactional_orm_session() as session:
                yield session
        finally:
            self.depth -= 1

    @contextmanager
    def orm_session(self):
        assert self.depth == 0, "snapshot opened a second session inside a mutation"
        self.read_sessions += 1
        with super().orm_session() as session:
            yield session


@pytest.mark.parametrize("fenced", [False, True])
def test_snapshot_reuses_batch_session_and_resets_after_batch(fenced):
    db = _GuardedDatabase()
    repo = CapabilityDesiredStateRepository(db)
    observed = []

    def record(execution):
        observed.append(execution.session)

    event.listen(db.sessions, "do_orm_execute", record)

    def mutation():
        observed.clear()
        state = repo.snapshot_desired_state(bot_id="bot", owner_id="owner")
        assert observed
        assert all(session is repo._batch_session.get() for session in observed)
        assert db.read_sessions == 0
        return DesiredStateMutation(item={}, changed=False, previous_state=state)

    if fenced:
        repo.commit_capability_mutation(
            bot_id="bot", entity_id="owner", mutation=mutation, require_bot=True
        )
    else:
        with repo.skill_batch(bot_id="bot", owner_id="owner"):
            mutation()
    fenced_session = observed[0]
    observed.clear()
    repo.snapshot_desired_state(bot_id="bot", owner_id="owner")
    assert db.read_sessions == 1
    assert observed and all(session is not fenced_session for session in observed)
    assert repo._batch_session.get() is None
