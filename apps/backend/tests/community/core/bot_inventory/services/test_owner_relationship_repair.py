"""Unit tests for idempotent owner authorization relationship repair."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from agentclaw.community.core.bot_inventory.services.owner_relationship_repair import (
    MAX_REPAIR_ATTEMPTS,
    STATE_DEGRADED,
    STATE_READY,
    OwnerRelationshipRepairer,
)


class _StateStore:
    """In-memory stand-in for the Bot ext repair marker."""

    def __init__(self) -> None:
        self.state: dict | None = None

    def read_owner_relationship_repair_state(self, *, bot_id, user_id):
        assert bot_id == "l1"
        assert user_id == "u1"
        return dict(self.state) if self.state is not None else None

    def write_owner_relationship_repair_state(self, *, bot_id, user_id, state):
        assert bot_id == "l1"
        assert user_id == "u1"
        self.state = dict(state)


def _repairer(store: _StateStore, auth_rel: MagicMock) -> OwnerRelationshipRepairer:
    return OwnerRelationshipRepairer(
        desktop_service=store,
        auth_relationship_plugin=auth_rel,
        retry_delays=(0.0, 0.0),
    )


@pytest.mark.unit
def test_repair_pending_retries_relationship_without_recreating_bot() -> None:
    store = _StateStore()
    auth_rel = MagicMock()
    auth_rel.query_relationships.return_value = []
    auth_rel.create_relationship.side_effect = [
        RuntimeError("temporary"),
        RuntimeError("temporary"),
        {"auth_id": 7},
    ]
    repairer = _repairer(store, auth_rel)

    first = repairer.attempt(owner_id="u1", bot_id="l1", agent_code="ac-1")
    assert first.pending is True

    outcome = repairer.repair_pending(owner_id="u1", bot_id="l1")

    assert outcome.pending is False
    assert outcome.degraded is False
    assert outcome.attempts == MAX_REPAIR_ATTEMPTS
    assert auth_rel.create_relationship.call_count == MAX_REPAIR_ATTEMPTS
    assert store.state is not None
    assert store.state["status"] == STATE_READY


@pytest.mark.unit
def test_repair_skips_create_when_relationship_already_exists() -> None:
    store = _StateStore()
    auth_rel = MagicMock()
    auth_rel.query_relationships.return_value = [
        {"work_no": "u1", "agent_code": "ac-1", "auth_id": 9}
    ]
    repairer = _repairer(store, auth_rel)

    outcome = repairer.attempt(owner_id="u1", bot_id="l1", agent_code="ac-1")

    assert outcome.pending is False
    assert outcome.degraded is False
    assert store.state is not None
    assert store.state["status"] == STATE_READY
    auth_rel.create_relationship.assert_not_called()


@pytest.mark.unit
def test_repair_marks_degraded_after_max_attempts() -> None:
    store = _StateStore()
    auth_rel = MagicMock()
    auth_rel.query_relationships.return_value = []
    auth_rel.create_relationship.side_effect = RuntimeError("permanently unavailable")
    repairer = _repairer(store, auth_rel)

    first = repairer.attempt(owner_id="u1", bot_id="l1", agent_code="ac-1")
    assert first.pending is True

    outcome = repairer.repair_pending(owner_id="u1", bot_id="l1")

    assert outcome.pending is False
    assert outcome.degraded is True
    assert outcome.degraded_reason
    assert auth_rel.create_relationship.call_count == MAX_REPAIR_ATTEMPTS
    assert store.state is not None
    assert store.state["status"] == STATE_DEGRADED
