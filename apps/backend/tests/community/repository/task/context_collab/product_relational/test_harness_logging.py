"""Observability contract for the G2 harness supervision loop.

Every reserved action and every recorded outcome must emit one stable
``CONTEXT_COLLAB_HARNESS {kind} {event} ... action_id=...`` INFO line. The
action id is the ledger anchor (claimed ``event_id`` / result ``parent_event``);
provider messages and exception text never reach these lines.
"""

import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessAction,
    HarnessActionKind,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    SessionRoute,
)

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
ACTION_ID = "product-harness-v1:0123456789abcdef"


def route():
    return SessionRoute(
        provider="openapi_bot",
        session_id="session-1",
        bot_id="worker",
        owner_id="creator",
        lifecycle_stage="online",
        run_id="run-1",
    )


def action(kind=HarnessActionKind.LONG_RUN_INTERVENTION):
    return HarnessAction(
        ACTION_ID,
        7,
        8,
        9,
        kind,
        "z_design",
        route() if kind is HarnessActionKind.ASK_PROGRESS else None,
    )


class FakeRepository:
    def __init__(self, reserved, *, current=True):
        self.reserved = reserved
        self.current = current
        self.finished = []
        self.claim_stale_calls = 0

    def scan(self, after_id, limit, now):
        return [self.reserved.collet_id]

    def history_candidate(self, collet_id, now):
        return None

    def claim(self, collet_id, now, *, expected=None):
        return self.reserved

    def claim_stale(self, collet_id, now, *, expected, last_message_at):
        self.claim_stale_calls += 1
        return self.reserved

    def is_current(self, reserved, now):
        return self.current

    def finish(self, reserved, outcome, detail):
        self.finished.append((reserved.action_id, outcome, detail))


def products():
    return SimpleNamespace(
        interactive=AsyncMock(
            return_value=SimpleNamespace(type=SimpleNamespace(value="DO_NOTHING"))
        )
    )


def delivery():
    return SimpleNamespace(
        get_session_messages=AsyncMock(return_value=[{"created_at": NOW.isoformat()}]),
        send_message=AsyncMock(
            return_value=SimpleNamespace(run_id="run-1", session_id="session-1")
        ),
    )


def harness_lines(caplog):
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("CONTEXT_COLLAB_HARNESS ")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(HarnessActionKind))
async def test_claimed_and_sent_use_kind_and_ledger_action_id(kind, caplog):
    reserved = action(kind)
    repo = FakeRepository(reserved)
    harness = ColletHarness(repo, products(), delivery(), clock=lambda: NOW)

    with caplog.at_level(logging.INFO, logger="start"):
        assert await harness.run_once() == {
            "scanned": 1,
            "sent": 1,
            "skipped": 0,
            "errors": 0,
        }

    lines = harness_lines(caplog)
    prefix = f"CONTEXT_COLLAB_HARNESS {kind.value} "
    assert lines[0] == (
        prefix + "claimed collet_id=7 rollout_id=8 stage_id=9 action_id=" + ACTION_ID
    )
    assert lines[1] == (
        prefix + "sent collet_id=7 rollout_id=8 stage_id=9 action_id=" + ACTION_ID
    )
    assert repo.finished[0][:2] == (ACTION_ID, "sent")


@pytest.mark.asyncio
async def test_skipped_outcome_is_logged_with_the_claimed_action(caplog):
    reserved = action()
    repo = FakeRepository(reserved, current=False)
    harness = ColletHarness(repo, products(), None, clock=lambda: NOW)

    with caplog.at_level(logging.INFO, logger="start"):
        assert await harness.run_once() == {
            "scanned": 1,
            "sent": 0,
            "skipped": 1,
            "errors": 0,
        }

    lines = harness_lines(caplog)
    assert lines == [
        "CONTEXT_COLLAB_HARNESS long_run_intervention claimed "
        "collet_id=7 rollout_id=8 stage_id=9 action_id=" + ACTION_ID,
        "CONTEXT_COLLAB_HARNESS long_run_intervention skipped "
        "collet_id=7 rollout_id=8 stage_id=9 action_id=" + ACTION_ID,
    ]
    assert repo.finished == [(ACTION_ID, "skipped", "stale_before_delivery")]


@pytest.mark.asyncio
async def test_unknown_outcome_is_logged_without_provider_exception_text(caplog):
    reserved = action()
    repo = FakeRepository(reserved)
    failing = SimpleNamespace(
        interactive=AsyncMock(side_effect=RuntimeError("private provider detail"))
    )
    harness = ColletHarness(repo, failing, None, clock=lambda: NOW)

    with caplog.at_level(logging.INFO, logger="start"):
        assert await harness.run_once() == {
            "scanned": 1,
            "sent": 0,
            "skipped": 0,
            "errors": 1,
        }

    lines = harness_lines(caplog)
    assert lines[-1] == (
        "CONTEXT_COLLAB_HARNESS long_run_intervention unknown "
        "collet_id=7 rollout_id=8 stage_id=9 action_id=" + ACTION_ID
    )
    assert repo.finished == [(ACTION_ID, "unknown", "RuntimeError")]
    assert "private provider detail" not in caplog.text


@pytest.mark.asyncio
async def test_stale_claim_is_logged_after_claim_stale_returns(caplog):
    probe = action(HarnessActionKind.STALE_WORK_INTERVENTION)
    probe = HarnessAction(
        probe.action_id,
        probe.collet_id,
        probe.rollout_id,
        probe.stage_id,
        probe.kind,
        probe.stage_name,
        route(),
    )

    class StaleRepository(FakeRepository):
        def history_candidate(self, collet_id, now):
            return probe

    harness = ColletHarness(
        StaleRepository(probe), products(), delivery(), clock=lambda: NOW
    )

    with caplog.at_level(logging.INFO, logger="start"):
        assert await harness._next_action(probe.collet_id) is probe

    assert harness_lines(caplog) == [
        "CONTEXT_COLLAB_HARNESS stale_work_intervention claimed "
        "collet_id=7 rollout_id=8 stage_id=9 action_id=" + ACTION_ID
    ]
