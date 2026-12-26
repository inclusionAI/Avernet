"""G2 harness engine/rule INFO lines at the claim and finish call sites."""

import json
import logging
import re
from datetime import timedelta
from pathlib import Path

import pytest

from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessActionKind as K,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
)
from tests.community.repository.task.context_collab.collet_harness_support import (
    NOW,
    age_state,
    audit,
    set_status,
)

HARNESS_LOG = re.compile(
    r"^CONTEXT_COLLAB_HARNESS (?P<kind>[a-z_]+) "
    r"(?P<event>claimed|sent|skipped|unknown) "
    r"collet_id=(?P<collet_id>\d+) rollout_id=(?P<rollout_id>\d+) "
    r"stage_id=(?P<stage_id>\d+) "
    r"action_id=(?P<action_id>product-harness-v1:[0-9a-f]{64})$"
)
_COLLAB = (
    Path(__file__).resolve().parents[6]
    / "src/agentclaw/community/core/task/context_collab"
)


def harness_lines(caplog):
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("CONTEXT_COLLAB_HARNESS")
    ]


def claim_action(h):
    return json.loads(audit(h, "product_runtime.harness.claimed")[0][1])["action"]


def result_event(h):
    return json.loads(audit(h, "product_runtime.harness.result")[0][1])


@pytest.mark.asyncio
async def test_claimed_and_sent_logs_reconcile_with_ledger(supervised, caplog):
    caplog.set_level(logging.INFO)
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = []

    assert await h.harness.run_once() == {
        "scanned": 1,
        "sent": 1,
        "skipped": 0,
        "errors": 0,
    }

    lines = harness_lines(caplog)
    assert [line.split()[2] for line in lines] == ["claimed", "sent"]
    claimed, sent = (HARNESS_LOG.match(line) for line in lines)
    assert claimed and sent
    claimed_event_id = audit(h, "product_runtime.harness.claimed")[0][0]
    action = claim_action(h)
    assert claimed["action_id"] == claimed_event_id
    assert sent["action_id"] == claimed_event_id
    assert claimed["kind"] == K.MISSING_WORK_INTERVENTION.value
    assert sent["kind"] == claimed["kind"]
    assert int(claimed["collet_id"]) == action["collet_id"]
    assert int(claimed["rollout_id"]) == action["rollout_id"]
    assert int(claimed["stage_id"]) == action["stage_id"]
    assert result_event(h)["outcome"] == "sent"
    # The legacy bare harness.sent line is replaced, not duplicated.
    assert "CONTEXT_COLLAB harness.sent" not in caplog.text
    # Process-observation logs keep their old prefix and are not migrated.
    assert "CONTEXT_COLLAB harness.history_checked" in caplog.text


@pytest.mark.asyncio
async def test_claimed_logs_ordinary_idle_rule(supervised, caplog):
    caplog.set_level(logging.INFO)
    h = supervised
    set_status(h, S.CREATE)
    age_state(h, timedelta(seconds=901))

    assert (await h.harness.run_once())["sent"] == 1

    claimed = HARNESS_LOG.match(harness_lines(caplog)[0])
    assert claimed and claimed["event"] == "claimed"
    assert claimed["kind"] == K.START_INTERVENTION.value


@pytest.mark.asyncio
async def test_claimed_logs_stale_work_rule(supervised, caplog):
    caplog.set_level(logging.INFO)
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = [
        {
            "role": "assistant",
            "content": "working",
            "created_at": (NOW - timedelta(minutes=11)).isoformat(),
        }
    ]

    assert (await h.harness.run_once())["sent"] == 1

    events = [HARNESS_LOG.match(line) for line in harness_lines(caplog)]
    assert [event["event"] for event in events] == ["claimed", "sent"]
    assert all(
        event["kind"] == K.STALE_WORK_INTERVENTION.value for event in events
    )


@pytest.mark.asyncio
async def test_skipped_logs_after_stale_recheck(supervised, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = []
    monkeypatch.setattr(h.store, "is_current", lambda action, now: False)

    assert await h.harness.run_once() == {
        "scanned": 1,
        "sent": 0,
        "skipped": 1,
        "errors": 0,
    }

    lines = harness_lines(caplog)
    assert [line.split()[2] for line in lines] == ["claimed", "skipped"]
    claimed_event_id = audit(h, "product_runtime.harness.claimed")[0][0]
    assert {HARNESS_LOG.match(line)["action_id"] for line in lines} == {
        claimed_event_id
    }
    assert result_event(h) == {
        "schema": "product-harness@1",
        "outcome": "skipped",
        "detail": "stale_before_delivery",
    }


@pytest.mark.asyncio
async def test_unknown_logs_failure_outcome_without_provider_text(supervised, caplog):
    caplog.set_level(logging.INFO)
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = []
    h.interactive.side_effect = RuntimeError("provider secret-text")

    assert await h.harness.run_once() == {
        "scanned": 1,
        "sent": 0,
        "skipped": 0,
        "errors": 1,
    }

    lines = harness_lines(caplog)
    assert [line.split()[2] for line in lines] == ["claimed", "unknown"]
    unknown = HARNESS_LOG.match(lines[1])
    assert unknown and unknown["kind"] == K.MISSING_WORK_INTERVENTION.value
    assert "provider secret-text" not in caplog.text
    assert result_event(h)["outcome"] == "unknown"


@pytest.mark.asyncio
async def test_no_harness_info_on_rule_miss(supervised, caplog):
    caplog.set_level(logging.INFO)
    h = supervised
    age_state(h, timedelta(minutes=1))

    assert await h.harness.run_once() == {
        "scanned": 1,
        "sent": 0,
        "skipped": 1,
        "errors": 0,
    }

    assert harness_lines(caplog) == []
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_claimed_info_is_deduped_by_the_claim_ledger(supervised, caplog):
    caplog.set_level(logging.INFO)
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = []

    assert (await h.harness.run_once())["sent"] == 1
    assert len(harness_lines(caplog)) == 2

    caplog.clear()
    assert (await h.harness.run_once())["sent"] == 0
    assert harness_lines(caplog) == []


def test_l6_adapter_stays_log_free():
    source = (_COLLAB / "l6_products/persistence/collet_harness.py").read_text()
    assert "logger" not in source
    assert "import logging" not in source


def test_error_and_process_observation_prefixes_are_unchanged():
    service = (_COLLAB / "g2_keep_reliable_live/harness/service.py").read_text()
    scheduler = (_COLLAB / "g2_keep_reliable_live/harness/scheduler.py").read_text()
    assert "CONTEXT_COLLAB_ERROR, harness.history_query_failed" in service
    assert "CONTEXT_COLLAB_ERROR, harness.failed" in service
    assert "CONTEXT_COLLAB_ERROR, harness.tick_failed" in scheduler
    assert '"CONTEXT_COLLAB harness.history_checked' in service
    assert '"CONTEXT_COLLAB harness.tick' in scheduler
    assert "CONTEXT_COLLAB_HARNESS" not in scheduler
