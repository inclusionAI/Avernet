"""Contract tests for the authenticated HTTP work-order event mirror."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from unittest.mock import MagicMock

import jwt

import pytest
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, Module
from starlette.exceptions import HTTPException as StarletteHTTPException

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.adapters.http.work_orders.router import router
from agentclaw.community.api.work_order_service import WorkOrderServiceProtocol
from agentclaw.community.core.work_orders.work_order_service_protocol import (
    WorkOrderNotificationServiceProtocol,
)
from agentclaw.community.core.errors import (
    DomainError,
)
from agentclaw.community.core.work_orders.errors import (
    WorkOrderAccessDeniedError,
    WorkOrderAlreadyPendingError,
    WorkOrderInvalidEventError,
)
from agentclaw.community.core.work_orders.models import (
    NotificationCategory,
    WorkOrderBizType,
    WorkOrderEventCreatedResult,
    WorkOrderEventStatus,
    WorkOrderNotificationDetail,
    WorkOrderNotificationLink,
    WorkOrderNotificationOpenRecord,
    WorkOrderNotificationRecord,
)
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
    reset_principal_verifier_config_cache,
)

_PATH = "/api/v1/work-orders/events"
_USER_ID = "staff-1"
_SIGNING_KEY = "work-order-router-signing-key-at-least-32-bytes"


class _Secret:
    secret_user = "test"
    secret_value = _SIGNING_KEY


class _Resolver:
    def get_secret(self, _secret_name: str) -> _Secret:
        return _Secret()


def _principal_token(*, user: bool = True, app: bool = False) -> str:
    now = int(time.time())
    principals: list[dict[str, object]] = []
    if user:
        principals.append(
            {
                "type": "user",
                "subject": {
                    "id": _USER_ID,
                    "username": "operator-1@example.test",
                },
            }
        )
    if app:
        principals.append(
            {
                "type": "app",
                "tenant": "teamclaw",
                "app": {
                    "app_id": 7,
                    "app_name": "work-order-client",
                    "owners": "platform",
                    "tenant": "teamclaw",
                },
            }
        )
    return jwt.encode(
        {
            "iss": "gateway",
            "aud": "backend",
            "iat": now,
            "exp": now + 3600,
            "principals": principals,
        },
        _SIGNING_KEY,
        algorithm="HS256",
    )


def _principal_headers(*, user: bool = True, app: bool = False) -> dict[str, str]:
    return {PRINCIPAL_HEADER: _principal_token(user=user, app=app)}


def _result(
    category: NotificationCategory = NotificationCategory.APPROVAL,
) -> WorkOrderEventCreatedResult:
    return WorkOrderEventCreatedResult(
        event_category=category,
        work_order_id=11 if category == NotificationCategory.APPROVAL else None,
        work_order_no="WO-11" if category == NotificationCategory.APPROVAL else None,
        notification_ids=[21],
        status=(
            WorkOrderEventStatus.PENDING
            if category == NotificationCategory.APPROVAL
            else WorkOrderEventStatus.CREATED
        ),
    )


def _approval_payload() -> dict[str, object]:
    return {
        "event_category": "APPROVAL",
        "biz_type": "SPACE_JOIN",
        "biz_id": "7",
        "event_type": "SPACE_JOIN_APPLIED",
        "applicant_user_id": "staff-1",
        "approver_user_ids": ["approver-1"],
        "recipient_user_ids": [],
        "title": "Join request",
        "content": {"text": "apply", "items": [1, True]},
        "apply_reason": "please approve",
        "biz_data": {"space_id": 7, "meta": {"source": "web"}},
    }


@pytest.fixture
def service() -> MagicMock:
    return MagicMock()


@pytest.fixture
def notification_service() -> MagicMock:
    return MagicMock()


@pytest.fixture
def app(service: MagicMock, notification_service: MagicMock) -> FastAPI:
    class _Bindings(Module):
        def configure(self, binder) -> None:
            binder.bind(WorkOrderServiceProtocol, to=service)
            binder.bind(WorkOrderNotificationServiceProtocol, to=notification_service)

    test_app = FastAPI()
    test_app.include_router(router)
    attach_injector(test_app, Injector([_Bindings()]))

    # Use the assembled application's handlers instead of duplicating their
    # behavior. Importing here avoids building the full application at module
    # collection time.
    from agentclaw.community.adapters.http.app import (
        _domain_error_handler,
        _http_exception_handler,
        _principal_error_handler,
        _unhandled_exception_handler,
        _validation_error_handler,
    )

    test_app.add_exception_handler(DomainError, _domain_error_handler)
    test_app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    test_app.add_exception_handler(RequestValidationError, _validation_error_handler)
    test_app.add_exception_handler(Exception, _unhandled_exception_handler)
    from agentclaw.community.adapters.http.openapi_v1.errors import (
        MissingPrincipalError,
    )

    test_app.add_exception_handler(MissingPrincipalError, _principal_error_handler)

    @test_app.middleware("http")
    async def _trace(request: Request, call_next):
        request.state.trace_id = "trace-work-order"
        return await call_next(request)

    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    yield test_app
    reset_principal_verifier_config_cache()


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    client = TestClient(app, raise_server_exceptions=False)
    client.headers.update(_principal_headers())
    return client


def test_create_approval_event_uses_authenticated_actor_and_shared_contract(
    client: TestClient,
    service: MagicMock,
) -> None:
    service.create_work_order_event.return_value = _result()

    response = client.post(_PATH, json=_approval_payload())

    assert response.status_code == 201
    assert response.json() == {
        "code": 201000,
        "message": "Created",
        "data": {
            "event_category": "APPROVAL",
            "work_order_id": 11,
            "work_order_no": "WO-11",
            "notification_ids": [21],
            "status": "PENDING",
        },
        "request_id": "trace-work-order",
    }
    service.create_work_order_event.assert_called_once_with(
        event_category=NotificationCategory.APPROVAL,
        biz_type="SPACE_JOIN",
        biz_id="7",
        event_type="SPACE_JOIN_APPLIED",
        applicant_user_id="staff-1",
        approver_user_ids=["approver-1"],
        recipient_user_ids=[],
        title="Join request",
        content={"text": "apply", "items": [1, True]},
        apply_reason="please approve",
        biz_data={"space_id": 7, "meta": {"source": "web"}},
        actor_id="staff-1",
    )


def test_create_notice_event_returns_created_status(
    client: TestClient,
    service: MagicMock,
) -> None:
    service.create_work_order_event.return_value = _result(NotificationCategory.NOTICE)
    payload = _approval_payload() | {
        "event_category": "NOTICE",
        "applicant_user_id": None,
        "approver_user_ids": [],
        "recipient_user_ids": ["recipient-1"],
    }

    response = client.post(_PATH, json=payload)

    assert response.status_code == 201
    assert response.json()["data"] == {
        "event_category": "NOTICE",
        "work_order_id": None,
        "work_order_no": None,
        "notification_ids": [21],
        "status": "CREATED",
    }


def test_authenticated_user_can_submit_auto_approval(
    client: TestClient, service: MagicMock
) -> None:
    payload = _approval_payload() | {
        "approval_mode": "AUTO",
        "biz_type": "SPACE_JOIN",
        "biz_id": "7",
        "event_type": "SPACE_JOIN_APPLIED",
        "approver_user_ids": [],
        "recipient_user_ids": [_USER_ID],
    }

    service.create_work_order_event.return_value = _result().model_copy(
        update={"status": WorkOrderEventStatus.APPROVED}
    )
    response = client.post(_PATH, json=payload)

    assert response.status_code == 201
    assert response.json()["data"]["status"] == "APPROVED"
    kwargs = service.create_work_order_event.call_args.kwargs
    assert kwargs["approval_mode"].value == "AUTO"
    assert kwargs["approver_user_ids"] == []
    assert kwargs["recipient_user_ids"] == [_USER_ID]
    assert kwargs["actor_id"] == _USER_ID
    assert kwargs["callback_auth"].headers[PRINCIPAL_HEADER.lower()]


@pytest.mark.parametrize(
    ("biz_type", "event_type"),
    [
        ("SKILL_COLLABORATOR", "SKILL_COLLABORATOR_APPLIED"),
        ("SKILL_COLLABORATOR", "SPACE_JOIN_APPLIED"),
        ("SPACE_JOIN", "SKILL_COLLABORATOR_APPLIED"),
        (" SKILL_COLLABORATOR ", "SPACE_JOIN_APPLIED"),
        ("SPACE_JOIN", "\tSKILL_COLLABORATOR_APPLIED\n"),
    ],
)
@pytest.mark.parametrize("approval_mode", ["MANUAL", "AUTO"])
def test_authenticated_user_cannot_create_skill_approval_via_generic_events(
    client: TestClient,
    service: MagicMock,
    biz_type: str,
    event_type: str,
    approval_mode: str,
) -> None:
    payload = _approval_payload() | {
        "biz_type": biz_type,
        "event_type": event_type,
        "approval_mode": approval_mode,
        "biz_id": "91",
        "biz_data": {"space_id": 7, "skill_id": 91},
        "approver_user_ids": ["real-skill-owner"],
    }

    response = client.post(_PATH, json=payload)

    assert response.status_code == 400
    assert response.json()["code"] == 400201
    service.create_work_order_event.assert_not_called()


def test_skill_review_notice_remains_available_via_generic_events(
    client: TestClient, service: MagicMock
) -> None:
    service.create_work_order_event.return_value = _result(NotificationCategory.NOTICE)
    payload = _approval_payload() | {
        "event_category": "NOTICE",
        "biz_type": "SKILL_COLLABORATOR",
        "event_type": "SKILL_COLLABORATOR_REVIEWED",
        "applicant_user_id": None,
        "approver_user_ids": [],
        "recipient_user_ids": [_USER_ID],
    }

    response = client.post(_PATH, json=payload)

    assert response.status_code == 201
    service.create_work_order_event.assert_called_once()


@pytest.mark.parametrize(
    ("exc", "status", "code", "message"),
    [
        (
            WorkOrderInvalidEventError("internal validation detail"),
            400,
            400201,
            "Invalid work-order event",
        ),
        (
            WorkOrderAccessDeniedError("internal actor detail"),
            403,
            403201,
            "Forbidden",
        ),
        (
            WorkOrderAlreadyPendingError("internal pending detail"),
            409,
            409201,
            "A pending application already exists",
        ),
    ],
)
def test_mapped_business_errors_use_existing_envelope_codes(
    client: TestClient,
    service: MagicMock,
    exc: Exception,
    status: int,
    code: int,
    message: str,
) -> None:
    service.create_work_order_event.side_effect = exc

    response = client.post(_PATH, json=_approval_payload())

    assert response.status_code == status
    assert response.json() == {
        "code": code,
        "message": message,
        "data": None,
        "request_id": "trace-work-order",
    }


@pytest.mark.parametrize(
    "payload",
    [
        {},
        _approval_payload() | {"biz_data": "not-an-object"},
    ],
)
def test_validation_errors_are_enveloped(
    client: TestClient,
    service: MagicMock,
    payload: dict[str, object],
) -> None:
    response = client.post(_PATH, json=payload)

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == 422000
    assert body["message"] == "Invalid request"
    assert body["data"] is None
    assert "detail" not in body
    service.create_work_order_event.assert_not_called()


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {PRINCIPAL_HEADER: "not-a-jwt"},
        _principal_headers(user=False, app=True),
    ],
)
@pytest.mark.parametrize("approval_mode", ["MANUAL", "AUTO"])
def test_request_without_a_verified_user_is_enveloped(
    app: FastAPI,
    service: MagicMock,
    headers: dict[str, str],
    approval_mode: str,
) -> None:
    response = TestClient(app, raise_server_exceptions=False).post(
        _PATH,
        json=_approval_payload() | {"approval_mode": approval_mode},
        headers=headers,
    )

    assert response.status_code == 401
    assert response.json() == {
        "code": 401000,
        "message": "Unauthorized",
        "data": None,
        "request_id": "trace-work-order",
    }
    service.create_work_order_event.assert_not_called()


_TODO_PATH = "/api/v1/work-orders/notifications/{notification_id}/todo"
_NOW = datetime(2026, 12, 15, 10, 30, tzinfo=timezone.utc)


def _notification_detail(*, biz_type: WorkOrderBizType) -> WorkOrderNotificationDetail:
    return WorkOrderNotificationDetail(
        notification=WorkOrderNotificationRecord(
            id=21,
            work_order_id=None,
            recipient_user_id=_USER_ID,
            notification_category=NotificationCategory.NOTICE,
            event_type="TODO_HUMAN_ACTION_REQUIRED",
            biz_type=biz_type.value,
            biz_id="todo_9" if biz_type is WorkOrderBizType.TODO else "topic-9",
            title="Todo needs your help",
            content="Please approve the Todo.",
            is_read=False,
            read_at=None,
            env="pre",
            gmt_created=_NOW,
            gmt_modified=_NOW,
        ),
        work_order_status=None,
        approval_mode=None,
        can_approve=False,
    )


def test_agent_gets_todo_id_from_notification_without_a_browser_cookie(
    client: TestClient,
    notification_service: MagicMock,
) -> None:
    notification_service.get_todo_notification.return_value = _notification_detail(
        biz_type=WorkOrderBizType.TODO
    )

    response = client.get(_TODO_PATH.format(notification_id=21))

    assert response.status_code == 200
    assert response.json()["data"] == {
        "notification_id": 21,
        "todo_id": "todo_9",
        "title": "Todo needs your help",
        "content": "Please approve the Todo.",
        "is_read": False,
        "read_at": None,
    }
    kwargs = notification_service.get_todo_notification.call_args.kwargs
    assert kwargs == {"notification_id": 21, "actor_id": _USER_ID}


def test_agent_todo_resolution_rejects_non_todo_notifications(
    client: TestClient,
    notification_service: MagicMock,
) -> None:
    notification_service.get_todo_notification.return_value = _notification_detail(
        biz_type=WorkOrderBizType.BBS
    )

    response = client.get(_TODO_PATH.format(notification_id=21))

    assert response.status_code == 404
    assert response.json()["code"] == 404202


def _notification_link(
    *,
    biz_type: WorkOrderBizType = WorkOrderBizType.TODO,
    opened_from_inbox: bool = False,
    opened_from_dingtalk: bool = False,
) -> WorkOrderNotificationLink:
    detail = _notification_detail(biz_type=biz_type)
    opens: list[WorkOrderNotificationOpenRecord] = []
    if opened_from_inbox:
        opens.append(
            WorkOrderNotificationOpenRecord(
                id=1,
                notification_id=21,
                recipient_user_id=_USER_ID,
                source="inbox",
                biz_type=WorkOrderBizType.TODO.value,
                biz_id="todo_9",
                first_opened_at=_NOW,
                last_opened_at=_NOW,
                open_count=1,
                env="pre",
                gmt_created=_NOW,
                gmt_modified=_NOW,
            )
        )
    if opened_from_dingtalk:
        opens.append(
            WorkOrderNotificationOpenRecord(
                id=2,
                notification_id=21,
                recipient_user_id=_USER_ID,
                source="dingtalk_card",
                biz_type=WorkOrderBizType.TODO.value,
                biz_id="todo_9",
                first_opened_at=_NOW,
                last_opened_at=_NOW,
                open_count=2,
                env="pre",
                gmt_created=_NOW,
                gmt_modified=_NOW,
            )
        )
    return WorkOrderNotificationLink(
        notification=detail.notification,
        opens=opens,
    )


def test_agent_todo_resolution_requires_a_verified_user_principal(
    app: FastAPI,
    notification_service: MagicMock,
) -> None:
    response = TestClient(app, raise_server_exceptions=False).get(
        _TODO_PATH.format(notification_id=21)
    )

    assert response.status_code == 401
    notification_service.get_todo_notification.assert_not_called()


_LIST_PATH = "/api/v1/work-orders/todos/{todo_id}/notifications"


def test_agent_lists_todo_notifications_and_open_sources_without_a_browser_cookie(
    client: TestClient,
    notification_service: MagicMock,
) -> None:
    notification_service.list_notification_links.return_value = [
        _notification_link(
            opened_from_inbox=True,
            opened_from_dingtalk=True,
        )
    ]

    response = client.get(_LIST_PATH.format(todo_id="todo_9"))

    assert response.status_code == 200
    data = response.json()["data"]
    assert len(data) == 1
    assert data[0]["notification_id"] == 21
    assert data[0]["event_type"] == "TODO_HUMAN_ACTION_REQUIRED"
    assert data[0]["title"] == "Todo needs your help"
    assert data[0]["is_read"] is False
    assert [open_["source"] for open_ in data[0]["opens"]] == [
        "inbox",
        "dingtalk_card",
    ]
    assert [open_["open_count"] for open_ in data[0]["opens"]] == [1, 2]
    kwargs = notification_service.list_notification_links.call_args.kwargs
    assert kwargs == {
        "actor_id": _USER_ID,
        "biz_type": WorkOrderBizType.TODO.value,
        "biz_id": "todo_9",
    }


def test_agent_todo_notification_list_requires_a_verified_user_principal(
    app: FastAPI,
    notification_service: MagicMock,
) -> None:
    response = TestClient(app, raise_server_exceptions=False).get(
        _LIST_PATH.format(todo_id="todo_9")
    )

    assert response.status_code == 401
    notification_service.list_notification_links.assert_not_called()


def test_user_and_app_principal_still_uses_the_user_as_actor(
    app: FastAPI,
    service: MagicMock,
) -> None:
    service.create_work_order_event.return_value = _result()
    response = TestClient(app, raise_server_exceptions=False).post(
        _PATH, json=_approval_payload(), headers=_principal_headers(app=True)
    )

    assert response.status_code == 201
    assert service.create_work_order_event.call_args.kwargs["actor_id"] == _USER_ID


def test_unexpected_error_is_enveloped_without_leaking_details(
    client: TestClient,
    service: MagicMock,
) -> None:
    service.create_work_order_event.side_effect = RuntimeError("secret database URL")

    response = client.post(_PATH, json=_approval_payload())

    assert response.status_code == 500
    assert response.json() == {
        "code": 500000,
        "message": "Internal Server Error",
        "data": None,
        "request_id": "trace-work-order",
    }
    assert "secret database URL" not in response.text


def test_wrong_method_uses_envelope_and_preserves_allow_header(
    client: TestClient,
) -> None:
    response = client.get(_PATH)

    assert response.status_code == 405
    assert response.headers["allow"] == "POST"
    assert response.json()["code"] == 405000
    assert response.json()["message"] == "Method Not Allowed"
    assert response.json()["data"] is None


def test_published_event_schema_matches_current_request_contract():
    from pathlib import Path
    import json
    from agentclaw.community.adapters.http.openapi_v1.work_orders.schemas import (
        CreateWorkOrderEventRequest,
    )

    roots = [
        parent
        for parent in Path(__file__).parents
        if (parent / "apps/gateway").is_dir()
    ]
    if not roots:
        pytest.skip("Gateway artifact is absent in a standalone backend checkout")
    root = roots[0]
    published = json.loads(
        (root / "apps/gateway/configs/schemas/bots.openapi.json").read_text()
    )
    properties = published["components"]["schemas"]["CreateWorkOrderEventRequest"][
        "properties"
    ]
    current = CreateWorkOrderEventRequest.model_json_schema()["properties"]
    for field in ("approval_mode", "approver_user_ids", "recipient_user_ids"):
        assert properties[field]["description"] == current[field]["description"]
