"""Version-freshness guard for failed → draft resets (OpenSpec
add-reset-draft-newer-version-guard, design D1).

The guard is a wide criterion: only the ``max(version, id)`` record of the same
publication chain may fall back to draft. It must agree with the action
availability (facade ``_actions``) and the API-level rejections, so the pure
function itself is the single place the semantics live.
"""
from types import SimpleNamespace

import pytest

from agentclaw.community.core.service_bot.types import can_reset_to_draft_from_records


def _record(record_id, version, status="failed"):
    return SimpleNamespace(id=record_id, version=version, status=status)


def test_latest_failed_record_is_resettable():
    records = [_record(1, 1, "success"), _record(2, 2, "failed")]
    allowed, reason = can_reset_to_draft_from_records(_record(2, 2), records)
    assert allowed is True
    assert reason == ""


def test_older_failed_blocked_by_newer_draft():
    records = [_record(1, 2, "failed"), _record(2, 3, "draft")]
    allowed, reason = can_reset_to_draft_from_records(_record(1, 2), records)
    assert allowed is False
    assert "v3" in reason


@pytest.mark.parametrize("status", ["building", "validate_pub", "validating",
                                    "online_pub", "success", "failed", "released"])
def test_older_failed_blocked_by_any_newer_record_status(status):
    """Wide criterion: the blocker's status is irrelevant — any newer record
    means the version chain has moved on."""
    records = [_record(1, 2), _record(2, 3, status)]
    allowed, reason = can_reset_to_draft_from_records(_record(1, 2), records)
    assert allowed is False
    assert "v3" in reason


def test_multiple_failed_only_latest_resettable():
    records = [_record(1, 2), _record(2, 3)]
    allowed, _ = can_reset_to_draft_from_records(_record(2, 3), records)
    assert allowed is True
    blocked, reason = can_reset_to_draft_from_records(_record(1, 2), records)
    assert blocked is False
    assert "v3" in reason


def test_non_failed_record_never_resettable():
    allowed, reason = can_reset_to_draft_from_records(
        _record(1, 1, "success"), [_record(1, 1, "success")]
    )
    assert allowed is False
    assert "failed" in reason


def test_empty_record_set_is_fail_closed():
    allowed, reason = can_reset_to_draft_from_records(_record(1, 1), [])
    assert allowed is False
    assert reason  # 缺记录失败关闭，不静默放行
