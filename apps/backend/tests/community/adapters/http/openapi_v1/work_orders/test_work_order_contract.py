"""Contract tests for work-order and notification OpenAPI handlers."""

import json
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi_injector import attach_injector
from injector import Injector, Module

from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.adapters.http.openapi_v1.work_orders.converter import (
    display_summary,
    display_title,
    extract_content_text,
    json_object,
    preserve_content,
)
from agentclaw.community.adapters.http.openapi_v1.work_orders.router import router
from agentclaw.community.api.work_order_service import (
    WorkOrderNotificationServiceProtocol,
    WorkOrderServiceProtocol,
)
from agentclaw.community.core.work_orders.errors import (
    WorkOrderNotFoundError,
)
from agentclaw.community.core.work_orders.models import (
    NotificationCategory,
    WorkOrderApprovalMode,
    WorkOrderBizType,
    WorkOrderDetail,
    WorkOrderEventType,
    WorkOrderListItem,
    WorkOrderNotificationDetail,
    WorkOrderNotificationBadgeSummary,
    WorkOrderNotificationRecord,
    WorkOrderRecord,
    WorkOrderReviewResult,
    WorkOrderStatus,
)
from tests.community.adapters.http.openapi_v1.conftest import (
    mount_public_error_handlers,
    user_scoped_client,
)

CREATED = datetime(2026, 8, 18, 1, 2, 3)
MODIFIED = datetime(2026, 8, 18, 2, 3, 4)
NOTIFICATION_MODIFIED = datetime(2026, 8, 18, 3, 4, 5)


def _work_order(
    status: WorkOrderStatus = WorkOrderStatus.PENDING,
    biz_data: str | None = None,
) -> WorkOrderRecord:
    return WorkOrderRecord(
        id=11,
        work_order_no="WO-11",
        biz_type=WorkOrderBizType.SPACE_JOIN,
        biz_id="7",
        biz_data=biz_data,
        applicant_user_id="applicant-1",
        apply_reason="join",
        status=status,
        reviewer_user_id=None,
        review_remark=None,
        reviewed_at=None,
        env="dev",
        gmt_created=CREATED,
        gmt_modified=MODIFIED,
    )


def _notification(
    category: NotificationCategory = NotificationCategory.NOTICE,
) -> WorkOrderNotificationRecord:
    return WorkOrderNotificationRecord(
        id=21,
        work_order_id=11,
        recipient_user_id="owner-1",
        notification_category=category,
        event_type=WorkOrderEventType.SPACE_JOIN_REVIEWED,
        biz_type=WorkOrderBizType.SPACE_JOIN,
        biz_id="7",
        title="SPACE_JOIN_APPROVED",
        content=json.dumps({"message": "approved"}),
        is_read=False,
        read_at=None,
        env="dev",
        gmt_created=CREATED,
        gmt_modified=NOTIFICATION_MODIFIED,
    )


@pytest.fixture
def work_order_service():
    return MagicMock()


@pytest.fixture
def notification_service():
    return MagicMock()


@pytest.fixture
def client(work_order_service, notification_service):
    class _Bindings(Module):
        def configure(self, binder):
            binder.bind(WorkOrderServiceProtocol, to=work_order_service)
            binder.bind(WorkOrderNotificationServiceProtocol, to=notification_service)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_principal] = lambda: {"user_id": "owner-1"}
    attach_injector(app, Injector([_Bindings()]))
    mount_public_error_handlers(app)
    return user_scoped_client(app, "owner-1")


def test_list_work_orders_allows_notice_without_work_order(client, work_order_service):
    work_order_service.list_items.return_value = (
        1,
        [
            WorkOrderListItem(
                work_order=None,
                notification=_notification().model_copy(update={"work_order_id": None}),
                can_approve=False,
            )
        ],
    )

    response = client.get("/openapi/v1/bots/work-orders")

    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["item_type"] == "NOTICE"
    assert item["work_order_id"] is None
    assert item["work_order_no"] is None
    assert item["notification_id"] == 21


def test_list_work_orders_maps_plain_and_notification_items(client, work_order_service):
    work_order_service.list_items.return_value = (
        2,
        [
            WorkOrderListItem(
                work_order=_work_order(),
                notification=None,
                can_approve=True,
            ),
            WorkOrderListItem(
                work_order=_work_order(WorkOrderStatus.APPROVED),
                notification=_notification(),
                can_approve=False,
            ),
        ],
    )

    response = client.get(
        "/openapi/v1/bots/work-orders",
        params={
            "query_type": "INITIATED_BY_ME",
            "item_type": "ALL",
            "page_no": 2,
            "page_size": 5,
        },
    )

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert items[0]["item_id"] == "WORK_ORDER_11"
    assert items[0]["item_type"] == "APPROVAL"
    assert items[0]["notification_id"] is None
    assert items[0]["title"] == "空间加入申请待审批"
    assert items[0]["summary"] == "有新的空间加入申请，请及时处理。"
    assert items[0]["content"] is None
    assert items[0]["gmt_created"] == "2026-08-18T01:02:03"
    assert items[0]["gmt_modified"] == "2026-08-18T02:03:04"
    assert items[1]["item_id"] == "NOTIFICATION_21"
    assert items[1]["item_type"] == "NOTICE"
    assert items[1]["notification_id"] == 21
    assert items[1]["title"] == "空间加入申请已处理"
    assert items[1]["summary"] == "空间加入申请已有处理结果。"
    assert items[1]["content"] == {"message": "approved"}
    assert items[1]["gmt_created"] == "2026-08-18T01:02:03"
    assert items[1]["gmt_modified"] == "2026-08-18T03:04:05"
    work_order_service.list_items.assert_called_once()
    assert work_order_service.list_items.call_args.kwargs == {
        "actor_id": "owner-1",
        "query_type": "INITIATED_BY_ME",
        "item_type": "ALL",
        "biz_type": None,
        "biz_id": None,
        "page_no": 2,
        "page_size": 5,
    }


@pytest.mark.parametrize(
    ("status", "title"),
    [
        (WorkOrderStatus.PENDING, "空间加入申请待审批"),
        (WorkOrderStatus.APPROVED, "空间加入申请已通过"),
        (WorkOrderStatus.REJECTED, "空间加入申请未通过"),
    ],
)
def test_list_work_orders_derives_space_title_without_notification(
    client, work_order_service, status, title
):
    work_order_service.list_items.return_value = (
        1,
        [
            WorkOrderListItem(
                work_order=_work_order(status),
                notification=None,
                can_approve=False,
            )
        ],
    )

    response = client.get("/openapi/v1/bots/work-orders")

    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["title"] == title
    assert item["content"] is None


@pytest.mark.parametrize(
    ("event_type", "stored_title", "expected"),
    [
        (WorkOrderEventType.SPACE_JOIN_REVIEWED, None, "空间加入申请已处理"),
        (
            WorkOrderEventType.SKILL_COLLABORATOR_APPLIED,
            None,
            "Skill 共同编辑申请待审批",
        ),
        (
            WorkOrderEventType.BOT2BOT_FRIEND_REVIEWED,
            "BOT_FRIEND APPROVED",
            "Bot 好友申请已通过",
        ),
        ("EXTERNAL_EVENT", "custom title", "custom title"),
    ],
)
def test_list_work_orders_uses_event_type_display_contract(
    client, work_order_service, event_type, stored_title, expected
):
    notification = _notification().model_copy(
        update={"event_type": event_type, "title": stored_title}
    )
    work_order_service.list_items.return_value = (
        1,
        [
            WorkOrderListItem(
                work_order=_work_order(WorkOrderStatus.APPROVED),
                notification=notification,
                can_approve=False,
            )
        ],
    )

    response = client.get("/openapi/v1/bots/work-orders")

    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["title"] == expected
    assert item["summary"]


def test_list_work_orders_uses_rejected_friend_status_for_title(
    client, work_order_service
):
    notification = _notification().model_copy(
        update={
            "event_type": WorkOrderEventType.BOT2BOT_FRIEND_REVIEWED,
            "title": "BOT_FRIEND REJECTED",
        }
    )
    work_order_service.list_items.return_value = (
        1,
        [
            WorkOrderListItem(
                work_order=_work_order(WorkOrderStatus.REJECTED),
                notification=notification,
                can_approve=False,
            )
        ],
    )

    response = client.get("/openapi/v1/bots/work-orders")

    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["title"] == "Bot 好友申请已驳回"


@pytest.mark.parametrize(
    ("event_type", "stored_title"),
    [
        (WorkOrderEventType.HUMAN2BOT_FRIEND_REVIEWED, "BOT_FRIEND APPROVED"),
        (WorkOrderEventType.HUMAN2BOT_FRIEND_REVIEWED, "BOT_FRIEND REJECTED"),
        (WorkOrderEventType.BOT2BOT_FRIEND_REVIEWED, "BOT_FRIEND APPROVED"),
        (WorkOrderEventType.BOT2BOT_FRIEND_REVIEWED, "BOT_FRIEND REJECTED"),
    ],
)
def test_friend_reviewed_titles_are_unified_for_both_applicant_kinds(
    client, work_order_service, event_type, stored_title
) -> None:
    rejected = stored_title.endswith("REJECTED")
    notification = _notification().model_copy(
        update={"event_type": event_type, "title": stored_title}
    )
    work_order_service.list_items.return_value = (
        1,
        [
            WorkOrderListItem(
                work_order=_work_order(
                    WorkOrderStatus.REJECTED if rejected else WorkOrderStatus.APPROVED
                ),
                notification=notification,
                can_approve=False,
            )
        ],
    )

    response = client.get("/openapi/v1/bots/work-orders")

    assert response.status_code == 200
    assert response.json()["data"]["items"][0]["title"] == (
        "Bot 好友申请已驳回" if rejected else "Bot 好友申请已通过"
    )


@pytest.mark.parametrize(
    "stored_title",
    ["人机好友申请未通过", "Bot 好友申请未通过", "人机好友申请已通过"],
)
def test_historical_friend_notice_titles_are_not_rewritten(
    client, work_order_service, stored_title
) -> None:
    """Existing rows keep their persisted copy so old/new wording can coexist."""

    rejected = stored_title.endswith("未通过")
    notification = _notification().model_copy(
        update={
            "event_type": WorkOrderEventType.HUMAN2BOT_FRIEND_REVIEWED,
            "title": stored_title,
        }
    )
    work_order_service.list_items.return_value = (
        1,
        [
            WorkOrderListItem(
                work_order=_work_order(
                    WorkOrderStatus.REJECTED if rejected else WorkOrderStatus.APPROVED
                ),
                notification=notification,
                can_approve=False,
            )
        ],
    )

    response = client.get("/openapi/v1/bots/work-orders")

    assert response.status_code == 200
    assert response.json()["data"]["items"][0]["title"] == stored_title


def test_get_work_order_maps_nested_content(client, work_order_service):
    work_order_service.get_detail.return_value = WorkOrderDetail(
        work_order=_work_order(biz_data=json.dumps({"space_id": 7, "tags": ["a"]})),
        event_type=WorkOrderEventType.SPACE_JOIN_APPLIED,
        title="SPACE_JOIN_PENDING",
        content=json.dumps({"message": "pending", "meta": {"priority": 1}}),
        space_id=7,
        space_name="Team",
        applicant_name="Applicant",
        can_approve=True,
    )

    response = client.get("/openapi/v1/bots/work-orders/11")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["work_order_id"] == 11
    assert data["biz_id"] == 7
    assert data["title"] == "空间加入申请待审批"
    assert data["content"] == {"message": "pending", "meta": {"priority": 1}}
    assert data["biz_data"] == {"space_id": 7, "tags": ["a"]}
    assert data["can_approve"] is True
    work_order_service.get_detail.assert_called_once_with(
        work_order_id=11, actor_id="owner-1"
    )


def test_get_work_order_without_notification_uses_business_status_title(
    client, work_order_service
):
    work_order_service.get_detail.return_value = WorkOrderDetail(
        work_order=_work_order(WorkOrderStatus.PENDING),
        event_type=None,
        title=None,
        content=None,
        space_id=7,
        space_name="Team",
        applicant_name="Applicant",
        can_approve=True,
    )

    response = client.get("/openapi/v1/bots/work-orders/11")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["event_type"] is None
    assert data["title"] == "空间加入申请待审批"
    assert data["summary"] == "有新的空间加入申请，请及时处理。"


def test_get_bot_editor_work_order_maps_business_content(client, work_order_service):
    record = _work_order(
        biz_data=json.dumps(
            {
                "bot_id": "bot-7",
                "bot_name": "Data Bot",
                "owner_id": "owner-1",
                "space_id": 7,
                "applicant_name": "Applicant",
                "requested_role": "member",
            }
        )
    )
    record.biz_type = WorkOrderBizType.BOT_COLLABORATOR
    record.biz_id = "bot-7"
    work_order_service.get_detail.return_value = WorkOrderDetail(
        work_order=record,
        event_type=WorkOrderEventType.BOT_COLLABORATOR_APPLIED,
        title="pending",
        content=json.dumps({"message": "raw bot content"}),
        space_id=0,
        space_name="",
        applicant_name="applicant-1",
        can_approve=True,
    )

    response = client.get("/openapi/v1/bots/work-orders/11")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["content"] == {"message": "raw bot content"}
    assert data["biz_data"] == {
        "bot_id": "bot-7",
        "bot_name": "Data Bot",
        "owner_id": "owner-1",
        "space_id": 7,
        "applicant_name": "Applicant",
        "requested_role": "member",
    }


@pytest.mark.parametrize(
    ("operation", "status"),
    [("approve", WorkOrderStatus.APPROVED), ("reject", WorkOrderStatus.REJECTED)],
)
def test_review_endpoints_return_explicit_result(
    client, work_order_service, operation, status
):
    getattr(work_order_service, operation).return_value = WorkOrderReviewResult(
        work_order_id=11,
        status=status,
        reviewer_user_id="owner-1",
        review_remark="done",
        reviewed_at=MODIFIED,
    )

    response = client.post(
        f"/openapi/v1/bots/work-orders/11/{operation}",
        json={"review_remark": "done"},
    )

    assert response.status_code == 200
    assert response.json()["data"] == {
        "work_order_id": 11,
        "status": status.value,
        "reviewer_user_id": "owner-1",
        "review_remark": "done",
        "reviewed_at": "2026-08-18T02:03:04",
    }
    getattr(work_order_service, operation).assert_called_once_with(
        work_order_id=11, actor_id="owner-1", review_remark="done"
    )


@pytest.mark.parametrize(
    ("payload", "remark"), [({}, None), ({"review_remark": ""}, "")]
)
def test_approve_accepts_optional_remark(client, work_order_service, payload, remark):
    work_order_service.approve.return_value = WorkOrderReviewResult(
        work_order_id=11,
        status=WorkOrderStatus.APPROVED,
        reviewer_user_id="owner-1",
        review_remark=None,
        reviewed_at=MODIFIED,
    )

    response = client.post(
        "/openapi/v1/bots/work-orders/11/approve",
        json=payload,
    )

    assert response.status_code == 200
    assert response.json()["data"]["review_remark"] is None
    work_order_service.approve.assert_called_once_with(
        work_order_id=11, actor_id="owner-1", review_remark=remark
    )


def test_notification_count_and_read_all(client, notification_service):
    notification_service.badge_summary.return_value = WorkOrderNotificationBadgeSummary(
        unread_count=4,
        pending_approval_count=2,
        unread_notice_count=3,
        badge_count=5,
    )
    notification_service.mark_all_read.return_value = 3

    unread = client.get("/openapi/v1/bots/work-order-notifications/unread-count")
    read_all = client.post("/openapi/v1/bots/work-order-notifications/read-all")

    assert unread.status_code == 200
    assert unread.json()["data"] == {
        "unread_count": 4,
        "pending_approval_count": 2,
        "unread_notice_count": 3,
        "badge_count": 5,
    }
    assert read_all.status_code == 200
    assert read_all.json()["data"] == {"updated_count": 3}
    notification_service.badge_summary.assert_called_once_with(actor_id="owner-1")
    notification_service.mark_all_read.assert_called_once_with(actor_id="owner-1")


def test_notification_detail_and_mark_read(client, notification_service):
    notification_service.get_detail.return_value = WorkOrderNotificationDetail(
        notification=_notification(NotificationCategory.APPROVAL),
        work_order_status=WorkOrderStatus.PENDING,
        can_approve=True,
    )
    notification_service.mark_read.return_value = _notification().model_copy(
        update={"is_read": True, "read_at": MODIFIED}
    )

    detail = client.get("/openapi/v1/bots/work-order-notifications/21")
    marked = client.post("/openapi/v1/bots/work-order-notifications/21/read")

    assert detail.status_code == 200
    assert detail.json()["data"] == {
        "notification_id": 21,
        "work_order_id": 11,
        "notification_category": "APPROVAL",
        "event_type": "SPACE_JOIN_REVIEWED",
        "title": "空间加入申请已处理",
        "summary": "空间加入申请已有处理结果。",
        "content": {"message": "approved"},
        "is_read": False,
        "work_order_status": "PENDING",
        "can_approve": True,
        "biz_type": "SPACE_JOIN",
        "biz_id": "7",
    }
    assert marked.status_code == 200
    assert marked.json()["data"] == {
        "notification_id": 21,
        "is_read": True,
        "read_at": "2026-08-18T02:03:04",
    }
    notification_service.get_detail.assert_called_once_with(
        notification_id=21, actor_id="owner-1"
    )
    notification_service.mark_read.assert_called_once_with(
        notification_id=21, actor_id="owner-1"
    )


def test_notification_detail_wraps_historical_plain_text(client, notification_service):
    notification_service.get_detail.return_value = WorkOrderNotificationDetail(
        notification=_notification(NotificationCategory.NOTICE).model_copy(
            update={"title": "SPACE_JOIN APPROVED", "content": "approved"}
        ),
        work_order_status=WorkOrderStatus.APPROVED,
        can_approve=False,
    )

    response = client.get("/openapi/v1/bots/work-order-notifications/21")

    assert response.status_code == 200
    assert response.json()["data"]["title"] == "空间加入申请已处理"
    assert response.json()["data"]["summary"] == "approved"
    assert response.json()["data"]["content"] == "approved"


def test_domain_error_is_mapped_to_public_work_order_contract(
    client, work_order_service
):
    work_order_service.get_detail.side_effect = WorkOrderNotFoundError("private id")

    response = client.get("/openapi/v1/bots/work-orders/999")

    assert response.status_code == 404
    body = response.json()
    assert body["code"] == 404201
    assert body["message"] == "Not found"
    assert body["data"] is None
    assert "private id" not in body["message"]


@pytest.mark.parametrize(
    ("path", "method", "payload"),
    [
        ("/openapi/v1/bots/spaces/0/join-requests", "post", {"reason": "join"}),
        ("/openapi/v1/bots/spaces/7/join-requests", "post", {"reason": "x" * 513}),
        ("/openapi/v1/bots/work-orders?page_no=0", "get", None),
        ("/openapi/v1/bots/work-orders/0", "get", None),
    ],
)
def test_request_validation_rejects_invalid_contract(client, path, method, payload):
    response = (
        getattr(client, method)(path, json=payload)
        if payload is not None
        else getattr(client, method)(path)
    )
    assert response.status_code == 422


def test_presentation_helpers_preserve_empty_values() -> None:
    assert display_title(None, biz_type="CUSTOM", status=None) is None
    assert display_title("SPACE_JOIN_PENDING") == "空间加入申请待审批"
    assert display_title("custom title") == "custom title"
    assert json_object(None) is None
    assert json_object("not-json") == {"legacy_value": "not-json"}


def test_display_title_marks_auto_approved_work_orders() -> None:
    assert (
        display_title(
            "Bot 共同编辑申请已处理",
            event_type=WorkOrderEventType.BOT_COLLABORATOR_REVIEWED.value,
            biz_type=WorkOrderBizType.BOT_COLLABORATOR.value,
            status=WorkOrderStatus.APPROVED,
            approval_mode=WorkOrderApprovalMode.AUTO,
        )
        == "Bot 共同编辑申请已通过（自动审批）"
    )


def test_notification_content_text_has_priority_and_is_preserved(
    client, notification_service
):
    notification_service.get_detail.return_value = WorkOrderNotificationDetail(
        notification=_notification().model_copy(
            update={
                "content": json.dumps({"legacy_value": "legacy", "text": "display"}),
            }
        ),
        work_order_status=WorkOrderStatus.APPROVED,
        can_approve=False,
    )

    response = client.get("/openapi/v1/bots/work-order-notifications/21")

    assert response.status_code == 200
    assert response.json()["data"]["content"] == {
        "legacy_value": "legacy",
        "text": "display",
    }
    assert response.json()["data"]["summary"] == "display"


def test_work_order_content_summary_falls_back_to_legacy_value(
    client, work_order_service
):
    work_order_service.get_detail.return_value = WorkOrderDetail(
        work_order=_work_order(),
        event_type=WorkOrderEventType.SPACE_JOIN_APPLIED,
        title="pending",
        content=json.dumps({"legacy_value": "legacy display"}),
        space_id=7,
        space_name="Team",
        applicant_name="Applicant",
        can_approve=True,
    )

    response = client.get("/openapi/v1/bots/work-orders/11")

    assert response.status_code == 200
    assert response.json()["data"]["summary"] == "legacy display"
    assert response.json()["data"]["content"] == {"legacy_value": "legacy display"}


@pytest.mark.parametrize(
    ("biz_type", "expected"),
    [
        (WorkOrderBizType.BOT_COLLABORATOR, "Bot 共同编辑申请待审批"),
        (WorkOrderBizType.SKILL_COLLABORATOR, "Skill 共同编辑申请待审批"),
        (WorkOrderBizType.BOT_FRIEND, "好友申请待审批"),
    ],
)
def test_list_work_orders_derives_collaborator_title_without_notification(
    client, work_order_service, biz_type, expected
):
    work_order = _work_order().model_copy(update={"biz_type": biz_type})
    work_order_service.list_items.return_value = (
        1,
        [WorkOrderListItem(work_order=work_order, notification=None, can_approve=True)],
    )

    response = client.get("/openapi/v1/bots/work-orders")

    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["title"] == expected
    assert item["summary"]
    assert item["content"] is None


def test_content_presentation_supports_all_legacy_shapes():
    assert preserve_content(None) is None
    assert preserve_content("plain text") == "plain text"
    assert preserve_content(json.dumps({"text": "structured"})) == {
        "text": "structured"
    }
    assert preserve_content(json.dumps(["legacy", 1])) == '["legacy", 1]'

    assert extract_content_text("plain text") == "plain text"
    assert (
        extract_content_text(json.dumps({"text": "  ", "legacy_value": "legacy"}))
        == "legacy"
    )
    assert (
        extract_content_text(
            json.dumps(
                {
                    "text": "display",
                    "legacy_value": "legacy",
                    "workitem_name": "workitem",
                }
            )
        )
        == "display"
    )
    assert (
        extract_content_text(
            json.dumps({"legacy_value": "legacy", "workitem_name": "workitem"})
        )
        == "legacy"
    )
    assert extract_content_text(json.dumps({"workitem_name": "workitem"})) == "workitem"
    assert extract_content_text(json.dumps({"other": "value"})) is None
    assert extract_content_text(json.dumps(["not", "an", "object"])) is None
    assert display_summary(None, biz_type="UNKNOWN") == "你有一条新的通知"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (WorkOrderStatus.PENDING, "有新的 Skill 共同编辑申请，请及时处理。"),
        (WorkOrderStatus.APPROVED, "Skill 共同编辑申请已通过。"),
        (WorkOrderStatus.REJECTED, "Skill 共同编辑申请未通过。"),
    ],
)
def test_display_summary_uses_work_order_status_without_notification(status, expected):
    assert (
        display_summary(
            None,
            biz_type=WorkOrderBizType.SKILL_COLLABORATOR.value,
            status=status,
        )
        == expected
    )


def test_display_summary_unknown_event_falls_back_to_business_status():
    assert (
        display_summary(
            "LEGACY_SKILL_EVENT",
            biz_type=WorkOrderBizType.SKILL_COLLABORATOR.value,
            status=WorkOrderStatus.REJECTED,
        )
        == "Skill 共同编辑申请未通过。"
    )


@pytest.mark.parametrize("status", [WorkOrderStatus.PROCESSING, WorkOrderStatus.FAILED])
def test_openapi_work_order_status_accepts_auto_processing_states(status):
    assert WorkOrderStatus(status.value) is status


# --- Wave 2: applicant display contracts at the OpenAPI VO layer (AC-6) ---


def test_get_work_order_exposes_nickname_refreshed_join_content(
    client, work_order_service
):
    """AC-4/AC-6 VO assertion: the service's read-time rebuilt copy surfaces
    through detail content and the derived summary, nickname included."""
    refreshed_text = "用户「张三」申请加入空间「Team」，请及时处理。"
    work_order_service.get_detail.return_value = WorkOrderDetail(
        work_order=_work_order(WorkOrderStatus.PENDING),
        event_type=WorkOrderEventType.SPACE_JOIN_APPLIED,
        title="SPACE_JOIN_PENDING",
        content=json.dumps({"text": refreshed_text}, ensure_ascii=False),
        space_id=7,
        space_name="Team",
        applicant_name="200177",
        can_approve=True,
    )

    response = client.get("/openapi/v1/bots/work-orders/11")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["content"] == {"text": refreshed_text}
    assert data["summary"] == refreshed_text
    assert data["title"] == "空间加入申请待审批"
    assert data["can_approve"] is True
    work_order_service.get_detail.assert_called_once_with(
        work_order_id=11, actor_id="owner-1"
    )


def test_get_work_order_exposes_nickname_refreshed_bot_editor_content(
    client, work_order_service
):
    refreshed_text = "用户「张三」申请共同编辑 Bot「Editor Bot」，请及时处理。"
    work_order_service.get_detail.return_value = WorkOrderDetail(
        work_order=_work_order(WorkOrderStatus.PENDING).model_copy(
            update={
                "biz_type": WorkOrderBizType.BOT_COLLABORATOR,
                "biz_id": "bot-17",
                "applicant_user_id": "200177",
                "biz_data": json.dumps({"bot_name": "Editor Bot"}),
            }
        ),
        event_type=WorkOrderEventType.BOT_COLLABORATOR_APPLIED,
        title="Bot 共同编辑申请待审批",
        content=refreshed_text,
        space_id=0,
        space_name="",
        applicant_name="200177",
        can_approve=True,
    )

    response = client.get("/openapi/v1/bots/work-orders/11")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["content"] == refreshed_text
    assert data["summary"] == refreshed_text
    assert data["title"] == "Bot 共同编辑申请待审批"
    assert data["biz_id"] == "bot-17"


def test_list_work_orders_renders_refreshed_applied_copies(
    client, work_order_service
):
    """The list VO keeps carrying the refreshed copies: summaries and content
    show the nickname text, and the raw applicant id stays the work number."""
    refreshed_join_text = "用户「张三」申请加入空间「Team」，请及时处理。"
    refreshed_bot_text = "用户「张三」申请共同编辑 Bot「Editor Bot」，请及时处理。"
    join_item = WorkOrderListItem(
        work_order=_work_order(WorkOrderStatus.PENDING).model_copy(
            update={"applicant_user_id": "200177"}
        ),
        notification=_notification(NotificationCategory.APPROVAL).model_copy(
            update={
                "event_type": WorkOrderEventType.SPACE_JOIN_APPLIED,
                "content": json.dumps(
                    {"text": refreshed_join_text}, ensure_ascii=False
                ),
            }
        ),
        can_approve=True,
    )
    bot_item = WorkOrderListItem(
        work_order=_work_order(WorkOrderStatus.APPROVED).model_copy(
            update={
                "biz_type": WorkOrderBizType.BOT_COLLABORATOR,
                "biz_id": "bot-17",
                "applicant_user_id": "200177",
                "biz_data": json.dumps({"bot_name": "Editor Bot"}),
            }
        ),
        notification=_notification(NotificationCategory.APPROVAL).model_copy(
            update={
                "event_type": WorkOrderEventType.BOT_COLLABORATOR_APPLIED,
                "biz_type": WorkOrderBizType.BOT_COLLABORATOR,
                "biz_id": "bot-17",
                "content": refreshed_bot_text,
            }
        ),
        can_approve=False,
    )
    work_order_service.list_items.return_value = (2, [join_item, bot_item])

    response = client.get(
        "/openapi/v1/bots/work-orders",
        params={
            "query_type": "PENDING_FOR_ME",
            "item_type": "APPROVAL",
            "page_no": 1,
            "page_size": 10,
        },
    )

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert items[0]["summary"] == refreshed_join_text
    assert items[0]["content"] == {"text": refreshed_join_text}
    assert items[0]["event_type"] == "SPACE_JOIN_APPLIED"
    assert items[0]["applicant_user_id"] == "200177"
    assert items[0]["title"] == "空间加入申请待审批"
    assert items[1]["summary"] == refreshed_bot_text
    assert items[1]["content"] == refreshed_bot_text
    assert items[1]["event_type"] == "BOT_COLLABORATOR_APPLIED"
    assert items[1]["title"] == "Bot 共同编辑申请待审批"
