"""Endpoint coverage for work orders and recipient notifications.

One seed powers the owner-side cases: the acting user creates a team Space
(Space id 1 in the fresh per-case database) and another user files a join
request through the real service, which writes work order 1 and — one row
per Space owner — notification 1 for the acting user. The join-request case
inverts the roles: someone else owns the Space and the acting user applies.
The uniform error path is the principal seam's 403 on a ``user_id`` naming
someone other than the verified caller.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import jwt

from agentclaw.community.api.space_service import SpaceServiceProtocol
from agentclaw.community.api.work_order_service import WorkOrderServiceProtocol
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.work_orders import (
    WorkOrderRepositoryProtocol,
)
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    bind_overrides,
    endpoint_test,
)

_USER_ID = "work-orders-endpoint-user"
_APPLICANT_ID = "work-orders-endpoint-applicant"
_OTHER_OWNER_ID = "work-orders-endpoint-owner"
_BOT_ID = "work-orders-endpoint-bot"
_SIGNING_KEY = "work-orders-endpoint-secret-at-least-32-bytes"


class _Secret:
    secret_user = "test"
    secret_value = _SIGNING_KEY


class _Resolver:
    def get_secret(self, _secret_name: str) -> _Secret:
        return _Secret()


def _principal_headers() -> dict[str, str]:
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": "gateway",
            "aud": "backend",
            "iat": now,
            "exp": now + 60 * 60,
            "principals": [
                {
                    "type": "user",
                    "tenant": "work-orders-endpoint-test",
                    "subject": {
                        "id": _USER_ID,
                        "username": "work-orders-endpoint-user@example.com",
                    },
                }
            ],
        },
        _SIGNING_KEY,
        algorithm="HS256",
    )
    return {"X-Avernet-Principal": token}


def _enable_public_auth(_world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)


def _seed_pending_request_for_me(world) -> None:
    """The acting user owns Space 1; someone else's join request is pending.

    Writes work order 1 and notification 1 (recipient: the acting user).
    """
    _enable_public_auth(world)
    world.get(SpaceServiceProtocol).create_team(
        name="Work Order Team", creator_id=_USER_ID
    )
    world.get(WorkOrderServiceProtocol).create_space_join_request(
        space_id=1,
        applicant_user_id=_APPLICANT_ID,
        reason="please let me join",
    )


def _seed_joinable_space(world) -> None:
    """A team Space owned by someone else, for the acting user to apply to."""
    _enable_public_auth(world)
    world.get(SpaceServiceProtocol).create_team(
        name="Joinable Team", creator_id=_OTHER_OWNER_ID
    )


def _seed_personal_space(world) -> None:
    """Personal Space id 1 rejects join requests by domain policy."""
    _enable_public_auth(world)
    world.get(SpaceServiceProtocol).initialize_personal(user_id=_USER_ID)


def _seed_bot_editor_request(world) -> None:
    _enable_public_auth(world)

    def _create_bot_editor_request(_self, **_kwargs):
        return SimpleNamespace(
            id=1,
            work_order_no="WO-BOT-EDITOR-1",
            status="PENDING",
        )

    bind_overrides(
        world,
        WorkOrderServiceProtocol,
        {"create_bot_editor_request": _create_bot_editor_request},
    )


def _seed_editor_policy(world, *, owner_id: str = _USER_ID) -> None:
    _enable_public_auth(world)
    space = world.get(SpaceServiceProtocol).create_team(
        name="Editor Policy Team", creator_id=owner_id
    )
    world.get(BotRepository).insert(
        {
            "bot_id": _BOT_ID,
            "bot_name": "Editor Policy Bot",
            "owner_id": owner_id,
            "entity_id": owner_id,
            "entity_type": "user",
            "creator_id": owner_id,
            "space_id": space.id,
            "ext": {"preserved": "value"},
        }
    )


def _seed_todo_notification(world) -> None:
    """Create the first Todo notification for the acting user."""
    _enable_public_auth(world)
    world.get(WorkOrderRepositoryProtocol).merge_notice(
        recipient_user_id=_USER_ID,
        event_type="TODO_HUMAN_ACTION_REQUIRED",
        group_id="todo-notification-open-endpoint",
        biz_type="TODO",
        biz_id="todo-open-endpoint-1",
        title="Todo needs Human input",
        content_factory=lambda _current: {"text": "Open the linked Todo."},
        env="dev",
    )


def _assert_editor_policy_enabled(_response, world) -> None:
    service = world.get(WorkOrderServiceProtocol)
    assert (
        service.get_bot_editor_request_policy(
            bot_id=_BOT_ID, owner_id=_USER_ID, actor_id=_USER_ID
        )
        is True
    )
    bot = world.get(BotRepository).get_by_id_and_owner(_BOT_ID, _USER_ID)
    assert bot["ext"]["preserved"] == "value"


def _assert_other_owner_policy_unchanged(_response, world) -> None:
    assert (
        world.get(WorkOrderServiceProtocol).get_bot_editor_request_policy(
            bot_id=_BOT_ID, owner_id=_OTHER_OWNER_ID, actor_id=_OTHER_OWNER_ID
        )
        is False
    )


def _mismatched_user(path_params: dict | None = None, json_body: dict | None = None):
    """The uniform error case: naming someone other than the caller is a 403."""
    return CaseInput(
        path_params=path_params or {},
        query_params={"user_id": "someone-else"},
        json_body=json_body,
        headers=_principal_headers(),
    )


# ── POST /openapi/v1/bots/work-orders/events ─────────────────────────────────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-orders/events",
    scenario="happy",
    seed=_enable_public_auth,
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        json_body={
            "event_category": "NOTICE",
            "biz_type": "SPACE",
            "biz_id": "space-1",
            "event_type": "SPACE_MEMBER_ADDED",
            "recipient_user_ids": [_USER_ID],
            "title": "Member added",
            "content": {"message": "A member was added to the Space."},
        },
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "code": 201000,
            "data": {"event_category": "NOTICE", "status": "CREATED"},
        },
    ),
)
def create_work_order_event_happy():
    """The unified event endpoint creates a recipient notice."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-orders/events",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(
        json_body={
            "event_category": "NOTICE",
            "biz_type": "SPACE",
            "biz_id": "space-1",
            "event_type": "SPACE_MEMBER_ADDED",
            "recipient_user_ids": [_USER_ID],
            "title": "Member added",
        }
    ),
    expect=ExpectError(status=403),
)
def create_work_order_event_wrong_user():
    """The unified event endpoint rejects a mismatched acting user."""


# ── POST /openapi/v1/bots/spaces/{space_id}/join-requests ─────────────────────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/spaces/{space_id}/join-requests",
    scenario="happy",
    seed=_seed_joinable_space,
    input=CaseInput(
        path_params={"space_id": 1},
        json_body={"reason": "please let me join"},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "code": 201000,
            "data": {"work_order_id": 1, "status": "PENDING"},
        },
    ),
)
def create_space_join_request_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/spaces/{space_id}/join-requests",
    scenario="forged_query_is_ignored",
    seed=_seed_joinable_space,
    input=CaseInput(
        path_params={"space_id": 1},
        query_params={"user_id": "someone-else", "user_name": "forged"},
        json_body={"reason": "please let me join"},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(status=201),
)
def create_space_join_request_ignores_forged_query():
    """The framework owns invocation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/spaces/{space_id}/join-requests",
    scenario="personal_space_rejected",
    seed=_seed_personal_space,
    input=CaseInput(
        path_params={"space_id": 1},
        json_body={"reason": "please let me join"},
        headers=_principal_headers(),
    ),
    expect=ExpectError(status=409),
)
def create_space_join_request_rejects_personal_space():
    """The framework owns invocation."""


# ── POST /openapi/v1/bots/{bot_id}/editor-requests ───────────────────────────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/editor-requests",
    scenario="happy",
    seed=_seed_bot_editor_request,
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params={"user_id": _USER_ID, "owner_id": _OTHER_OWNER_ID},
        json_body={"reason": "please let me edit"},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "code": 201000,
            "data": {"work_order_id": 1, "status": "PENDING"},
        },
    ),
)
def create_bot_editor_request_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/editor-requests",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(
        path_params={"bot_id": _BOT_ID},
        json_body={"reason": "please let me edit"},
    ),
    expect=ExpectError(status=403),
)
def create_bot_editor_request_wrong_user():
    """The framework owns invocation."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/editor-request-policy",
    scenario="owner_reads_default",
    seed=_seed_editor_policy,
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200, json_contains={"code": 200000, "data": {"auto_approve": False}}
    ),
)
def get_editor_policy_owner():
    """An Owner reads the disabled default through the real service."""


@endpoint_test(
    method="PATCH",
    path="/openapi/v1/bots/{bot_id}/editor-request-policy",
    scenario="owner_enables",
    seed=_seed_editor_policy,
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params={"user_id": _USER_ID},
        json_body={"auto_approve": True},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200, json_contains={"code": 200000, "data": {"auto_approve": True}}
    ),
    extra_assertions=(_assert_editor_policy_enabled,),
)
def update_editor_policy_owner():
    """The policy persists while unrelated Bot metadata is preserved."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/editor-request-policy",
    scenario="non_owner_forbidden",
    seed=lambda world: _seed_editor_policy(world, owner_id=_OTHER_OWNER_ID),
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params={"user_id": _USER_ID, "entity_id": _OTHER_OWNER_ID},
        headers=_principal_headers(),
    ),
    expect=ExpectError(status=403, json_contains={"code": 403201}),
)
def get_editor_policy_non_owner():
    """Naming another Owner does not grant access to their policy."""


@endpoint_test(
    method="PATCH",
    path="/openapi/v1/bots/{bot_id}/editor-request-policy",
    scenario="non_owner_forbidden",
    seed=lambda world: _seed_editor_policy(world, owner_id=_OTHER_OWNER_ID),
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params={"user_id": _USER_ID, "entity_id": _OTHER_OWNER_ID},
        json_body={"auto_approve": True},
        headers=_principal_headers(),
    ),
    expect=ExpectError(status=403, json_contains={"code": 403201}),
    extra_assertions=(_assert_other_owner_policy_unchanged,),
)
def update_editor_policy_non_owner():
    """A non-Owner cannot enable automatic grants."""


# ── GET /openapi/v1/bots/work-orders ──────────────────────────────────────────────


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/work-orders",
    scenario="happy",
    seed=_seed_pending_request_for_me,
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200, json_contains={"code": 200000, "data": {"total": 1}}
    ),
)
def list_work_orders_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/work-orders",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(),
    expect=ExpectError(status=403),
)
def list_work_orders_wrong_user():
    """The framework owns invocation."""


# ── GET /openapi/v1/bots/work-orders/{work_order_id} ──────────────────────────────


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/work-orders/{work_order_id}",
    scenario="happy",
    seed=_seed_pending_request_for_me,
    input=CaseInput(
        path_params={"work_order_id": 1},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"work_order_id": 1, "status": "PENDING", "can_approve": True},
        },
    ),
)
def get_work_order_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/work-orders/{work_order_id}",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(path_params={"work_order_id": 1}),
    expect=ExpectError(status=403),
)
def get_work_order_wrong_user():
    """The framework owns invocation."""


# ── POST /openapi/v1/bots/work-orders/friend-requests/{request_id}/cancel ────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-orders/friend-requests/{request_id}/cancel",
    scenario="happy",
    seed=_enable_public_auth,
    input=CaseInput(
        path_params={"request_id": "missing-request"},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={"code": 200000, "data": {"withdrawn": False}},
    ),
)
def withdraw_friend_request_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-orders/friend-requests/{request_id}/cancel",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(path_params={"request_id": "request-1"}),
    expect=ExpectError(status=403),
)
def withdraw_friend_request_wrong_user():
    """The framework owns invocation."""


# ── POST /openapi/v1/bots/work-orders/{work_order_id}/approval ───────────────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-orders/{work_order_id}/approval",
    scenario="happy",
    seed=_seed_pending_request_for_me,
    input=CaseInput(
        path_params={"work_order_id": 1},
        query_params={"user_id": _USER_ID},
        json_body={"decision": "APPROVED", "review_remark": "welcome aboard"},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"work_order_id": 1, "status": "APPROVED", "decision": "APPROVED"},
        },
    ),
)
def process_work_order_approval_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-orders/{work_order_id}/approval",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(
        path_params={"work_order_id": 1},
        json_body={"decision": "APPROVED", "review_remark": "welcome"},
    ),
    expect=ExpectError(status=403),
)
def process_work_order_approval_wrong_user():
    """The framework owns invocation."""


# ── POST /openapi/v1/bots/work-orders/{work_order_id}/approve ─────────────────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-orders/{work_order_id}/approve",
    scenario="happy",
    seed=_seed_pending_request_for_me,
    input=CaseInput(
        path_params={"work_order_id": 1},
        query_params={"user_id": _USER_ID},
        json_body={"review_remark": "welcome aboard"},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"work_order_id": 1, "status": "APPROVED"},
        },
    ),
)
def approve_work_order_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-orders/{work_order_id}/approve",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(
        path_params={"work_order_id": 1}, json_body={"review_remark": "welcome"}
    ),
    expect=ExpectError(status=403),
)
def approve_work_order_wrong_user():
    """The framework owns invocation."""


# ── POST /openapi/v1/bots/work-orders/{work_order_id}/reject ──────────────────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-orders/{work_order_id}/reject",
    scenario="happy",
    seed=_seed_pending_request_for_me,
    input=CaseInput(
        path_params={"work_order_id": 1},
        query_params={"user_id": _USER_ID},
        json_body={"review_remark": "not this time"},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"work_order_id": 1, "status": "REJECTED"},
        },
    ),
)
def reject_work_order_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-orders/{work_order_id}/reject",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(
        path_params={"work_order_id": 1}, json_body={"review_remark": "no"}
    ),
    expect=ExpectError(status=403),
)
def reject_work_order_wrong_user():
    """The framework owns invocation."""


# ── GET /openapi/v1/bots/work-order-notifications/unread-count ────────────────────


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/work-order-notifications/unread-count",
    scenario="happy",
    seed=_seed_pending_request_for_me,
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "unread_count": 1,
                "pending_approval_count": 1,
                "unread_notice_count": 0,
                "badge_count": 1,
            },
        },
    ),
)
def unread_notification_count_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/work-order-notifications/unread-count",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(),
    expect=ExpectError(status=403),
)
def unread_notification_count_wrong_user():
    """The framework owns invocation."""


# ── POST /openapi/v1/bots/work-order-notifications/read-all ───────────────────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-order-notifications/read-all",
    scenario="happy",
    seed=_seed_pending_request_for_me,
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200, json_contains={"code": 200000, "data": {"updated_count": 1}}
    ),
)
def mark_all_notifications_read_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-order-notifications/read-all",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(),
    expect=ExpectError(status=403),
)
def mark_all_notifications_read_wrong_user():
    """The framework owns invocation."""


# ── GET /openapi/v1/bots/work-order-notifications/{notification_id} ───────────────


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/work-order-notifications/{notification_id}",
    scenario="happy",
    seed=_seed_pending_request_for_me,
    input=CaseInput(
        path_params={"notification_id": 1},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            # Fetching the detail marks the notification read — asserted so a
            # regression in that side effect is visible here.
            "data": {"notification_id": 1, "work_order_id": 1, "is_read": True},
        },
    ),
)
def get_notification_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/work-order-notifications/{notification_id}",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(path_params={"notification_id": 1}),
    expect=ExpectError(status=403),
)
def get_notification_wrong_user():
    """The framework owns invocation."""


# ── POST /openapi/v1/bots/work-order-notifications/{notification_id}/read ─────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-order-notifications/{notification_id}/read",
    scenario="happy",
    seed=_seed_pending_request_for_me,
    input=CaseInput(
        path_params={"notification_id": 1},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={"code": 200000, "data": {"notification_id": 1, "is_read": True}},
    ),
)
def mark_notification_read_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-order-notifications/{notification_id}/read",
    scenario="wrong_user",
    seed=_enable_public_auth,
    input=_mismatched_user(path_params={"notification_id": 1}),
    expect=ExpectError(status=403),
)
def mark_notification_read_wrong_user():
    """The framework owns invocation."""


# ── POST /openapi/v1/bots/work-order-notifications/{notification_id}/open ────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-order-notifications/{notification_id}/open",
    scenario="happy",
    seed=_seed_todo_notification,
    input=CaseInput(
        path_params={"notification_id": 1},
        query_params={"user_id": _USER_ID},
        json_body={"source": "dingtalk_card", "target_id": "todo-open-endpoint-1"},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "notification_id": 1,
                "source": "dingtalk_card",
                "target_id": "todo-open-endpoint-1",
                "open_count": 1,
                "is_read": True,
            },
        },
    ),
)
def open_notification_happy():
    """The framework owns invocation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/work-order-notifications/{notification_id}/open",
    scenario="target_mismatch",
    seed=_seed_todo_notification,
    input=CaseInput(
        path_params={"notification_id": 1},
        query_params={"user_id": _USER_ID},
        json_body={"source": "inbox", "target_id": "todo-other"},
        headers=_principal_headers(),
    ),
    expect=ExpectError(status=403),
)
def open_notification_target_mismatch():
    """The framework owns invocation."""


# ── POST /api/v1/work-orders/events ─────────────────────────────────────────────


@endpoint_test(
    method="POST",
    path="/api/v1/work-orders/events",
    scenario="happy",
    seed=_enable_public_auth,
    input=CaseInput(
        json_body={
            "event_category": "NOTICE",
            "biz_type": "SPACE",
            "biz_id": "space-1",
            "event_type": "SPACE_MEMBER_ADDED",
            "recipient_user_ids": [_USER_ID],
            "title": "Member added",
            "content": {"message": "A member was added to the Space."},
        },
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "code": 201000,
            "data": {"event_category": "NOTICE", "status": "CREATED"},
        },
    ),
)
def create_work_order_event_http_happy():
    """The authenticated HTTP mirror creates a recipient notice."""


@endpoint_test(
    method="POST",
    path="/api/v1/work-orders/events",
    scenario="unauthenticated",
    seed=_enable_public_auth,
    input=CaseInput(
        json_body={
            "event_category": "NOTICE",
            "biz_type": "SPACE",
            "biz_id": "space-1",
            "event_type": "SPACE_MEMBER_ADDED",
            "recipient_user_ids": [_USER_ID],
            "title": "Member added",
        }
    ),
    expect=ExpectError(status=401),
)
def create_work_order_event_http_unauthenticated():
    """The authenticated HTTP mirror rejects requests without identity."""


# ── GET /api/v1/work-orders/notifications/{notification_id}/todo ────────────────


@endpoint_test(
    method="GET",
    path="/api/v1/work-orders/notifications/{notification_id}/todo",
    scenario="happy",
    seed=_seed_todo_notification,
    input=CaseInput(
        path_params={"notification_id": 1},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "notification_id": 1,
                "todo_id": "todo-open-endpoint-1",
            },
        },
    ),
)
def get_todo_notification_http_happy():
    """The internal Agent surface resolves a Todo notification to its Todo id."""


@endpoint_test(
    method="GET",
    path="/api/v1/work-orders/notifications/{notification_id}/todo",
    scenario="unauthenticated",
    seed=_seed_todo_notification,
    input=CaseInput(
        path_params={"notification_id": 1},
    ),
    expect=ExpectError(status=401),
)
def get_todo_notification_http_unauthenticated():
    """The internal Agent surface still requires a verified user principal."""


# ── GET /api/v1/work-orders/todos/{todo_id}/notifications ──────────────────────


@endpoint_test(
    method="GET",
    path="/api/v1/work-orders/todos/{todo_id}/notifications",
    scenario="happy",
    seed=_seed_todo_notification,
    input=CaseInput(
        path_params={"todo_id": "todo-open-endpoint-1"},
        headers=_principal_headers(),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={"code": 200000},
    ),
)
def list_todo_notification_links_http_happy():
    """The internal Agent surface lists Todo-linked notification id and open facts."""


@endpoint_test(
    method="GET",
    path="/api/v1/work-orders/todos/{todo_id}/notifications",
    scenario="unauthenticated",
    seed=_seed_todo_notification,
    input=CaseInput(
        path_params={"todo_id": "todo-open-endpoint-1"},
    ),
    expect=ExpectError(status=401),
)
def list_todo_notification_links_http_unauthenticated():
    """The internal Agent surface requires a verified user principal."""
