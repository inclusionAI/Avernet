"""Bot editor notification copy preserves target and viewer perspective."""
import json
from types import SimpleNamespace

import pytest

from agentclaw.community.adapters.http.openapi_v1.work_orders.converter import bot_editor_summary
from agentclaw.community.core.work_orders.models import WorkOrderStatus


@pytest.mark.parametrize("actor,fragment", [("alice", "等待 Owner 审批"), ("owner", "晓喻")])
def test_pending_copy_has_target_and_correct_viewer(actor, fragment):
    order = SimpleNamespace(
        biz_type="BOT_COLLABORATOR", biz_id="bot-1", applicant_user_id="alice",
        status=WorkOrderStatus.PENDING,
        biz_data=json.dumps({"bot_name": "测试Bot", "applicant_name": "晓喻"}),
    )
    summary = bot_editor_summary(order, actor)
    if actor == "owner":
        assert summary is None  # retain the existing nickname-refreshed approver copy
        return
    assert "测试Bot" in summary
    assert fragment in summary
    assert ("请审批" in summary) == (actor == "owner")


def test_legacy_copy_uses_bot_id_without_extra_lookups():
    order = SimpleNamespace(
        biz_type="BOT_COLLABORATOR", biz_id="bot-1", applicant_user_id="alice",
        status=WorkOrderStatus.APPROVED, biz_data=None,
    )
    assert bot_editor_summary(order, "alice") == "你提交的 Bot「bot-1」的编辑权限申请已通过。"


def test_rejected_copy_preserves_existing_summary_and_reason():
    from agentclaw.community.adapters.http.openapi_v1.work_orders.converter import display_summary
    original = "你共同编辑 Bot「测试Bot」的申请未通过。拒绝原因：仅限项目成员。"
    order = SimpleNamespace(
        biz_type="BOT_COLLABORATOR", biz_id="bot-1", applicant_user_id="alice",
        status=WorkOrderStatus.REJECTED, biz_data=json.dumps({"bot_name": "测试Bot"}),
    )
    override = bot_editor_summary(order, "alice")
    assert override is None
    assert (override or display_summary(None, original, biz_type=order.biz_type, status=order.status)) == original
