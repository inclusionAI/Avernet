"""Normalize an engine receipt for an accepted manual trigger."""

import pytest

from agentclaw.community.adapters.http.openapi_v1.routines.converter import map_trigger


@pytest.mark.parametrize(
    ("receipt", "expected"),
    [
        ({"ok": True, "enqueued": True}, "completed"),
        ({"ok": False, "enqueued": True}, "unknown"),
        ({"ok": True, "enqueued": False}, "unknown"),
        ({"ok": True, "enqueued": True, "status": "not_due"}, "failed"),
    ],
)
def test_trigger_maps_enqueue_acknowledgement(receipt, expected):
    run = map_trigger({**receipt, "runId": "manual:routine-1:123:1"}, "routine-1")

    assert run.status == expected
    assert run.run_id == "manual:routine-1:123:1"
