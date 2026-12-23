"""Approved BCN public OpenAPI V1 contract inventory.

The public contract must expose exactly the approved operations across Authentication, Bot,
Group, GroupParticipant, Session, SessionParticipant, Invitation, Friendship / FriendRequest,
Message Delivery, Channel Binding, and Register, and must not expose session-file,
bot candidate search, message-send, Internal API, or routing-only path aliases.
"""

import sys
from pathlib import Path

BCS_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_ROOT = BCS_ROOT / "api-contracts" / "v1"
sys.path.insert(0, str(BCS_ROOT))

from scripts.validate_openapi_contract import load_contract  # noqa: E402

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}

GROUP_CONTEXT_OPERATIONS = {
    ("post", f"/openapi/v1/collaboration/groupcontext/{operation}")
    for operation in (
        "shared-info",
        "list-preset",
        "manage/list-preset",
        "manage/add-preset",
        "manage/update-preset",
        "manage/delete-preset",
    )
}

EXPECTED_OPERATIONS = GROUP_CONTEXT_OPERATIONS | {
    ("get", "/openapi/v1/collaboration/me"),
    ("get", "/openapi/v1/auth/url"),
    ("get", "/openapi/v1/auth/callback/{provider}"),
    ("get", "/openapi/v1/auth/user"),
    ("post", "/openapi/v1/auth/refresh"),
    ("post", "/openapi/v1/auth/logout"),
    ("get", "/openapi/v1/collaboration/public-groups"),
    ("get", "/openapi/v1/collaboration/register/token"),
    ("post", "/openapi/v1/collaboration/register"),
    ("post", "/openapi/v1/collaboration/invite-codes/claim"),
    ("post", "/openapi/v1/collaboration/bots/query"),
    ("get", "/openapi/v1/collaboration/bots/{bot_id}"),
    ("get", "/openapi/v1/collaboration/bots/{bot_id}/candidates"),
    ("get", "/openapi/v1/collaboration/bots/{bot_id}/eligible-candidates"),
    ("patch", "/openapi/v1/collaboration/bots/{bot_id}"),
    ("get", "/openapi/v1/collaboration/bots/{bot_id}/policy"),
    ("patch", "/openapi/v1/collaboration/bots/{bot_id}/policy"),
    ("get", "/openapi/v1/collaboration/bots/mine"),
    ("get", "/openapi/v1/collaboration/groups"),
    ("post", "/openapi/v1/collaboration/groups"),
    ("get", "/openapi/v1/collaboration/groups/{group_id}"),
    ("patch", "/openapi/v1/collaboration/groups/{group_id}"),
    ("delete", "/openapi/v1/collaboration/groups/{group_id}"),
    ("post", "/openapi/v1/collaboration/groups/{group_id}/participants"),
    ("patch", "/openapi/v1/collaboration/groups/{group_id}/participants/{actor_id}"),
    ("delete", "/openapi/v1/collaboration/groups/{group_id}/participants/{actor_id}"),
    ("post", "/openapi/v1/collaboration/groups/{group_id}/sessions"),
    ("get", "/openapi/v1/collaboration/groups/{group_id}/sessions"),
    ("get", "/openapi/v1/collaboration/sessions/{session_id}"),
    ("patch", "/openapi/v1/collaboration/sessions/{session_id}"),
    ("delete", "/openapi/v1/collaboration/sessions/{session_id}"),
    ("post", "/openapi/v1/collaboration/sessions/{session_id}/collect"),
    ("delete", "/openapi/v1/collaboration/sessions/{session_id}/collect"),
    ("get", "/openapi/v1/collaboration/sessions/{session_id}/messages"),
    ("get", "/openapi/v1/collaboration/messages/{message_id}/deliveries"),
    ("post", "/openapi/v1/collaboration/sessions/{session_id}/message-deliveries/query"),
    ("post", "/openapi/v1/collaboration/messages/{message_id}/deliveries/{delivery_id}/cancel"),
    ("post", "/openapi/v1/collaboration/messages/{message_id}/deliveries/cancel"),
    ("post", "/openapi/v1/collaboration/messages/{message_id}/deliveries/{delivery_id}/resolve"),
    ("post", "/openapi/v1/collaboration/sessions/{session_id}/participants"),
    ("patch", "/openapi/v1/collaboration/sessions/{session_id}/participants/{bot_uuid}"),
    ("delete", "/openapi/v1/collaboration/sessions/{session_id}/participants/{bot_uuid}"),
    ("post", "/openapi/v1/collaboration/groups/{group_id}/invitations"),
    ("post", "/openapi/v1/collaboration/sessions/{session_id}/invitations"),
    ("get", "/openapi/v1/collaboration/invitations/{token}"),
    ("post", "/openapi/v1/collaboration/invitations/{token}/accept"),
    ("post", "/openapi/v1/collaboration/sessions/{session_id}/token"),
    ("get", "/openapi/v1/collaboration/messages/ws"),
    ("post", "/openapi/v1/collaboration/friend-connections/requests"),
    ("get", "/openapi/v1/collaboration/friend-connections/requests"),
    ("post", "/openapi/v1/collaboration/friend-connections/requests/{request_id}/accept"),
    ("post", "/openapi/v1/collaboration/friend-connections/requests/{request_id}/reject"),
    ("post", "/openapi/v1/collaboration/friend-connections/requests/{request_id}/cancel"),
    ("get", "/openapi/v1/collaboration/friend-connections"),
    ("delete", "/openapi/v1/collaboration/friend-connections"),
    ("post", "/openapi/v1/collaboration/channels/bindings"),
    ("get", "/openapi/v1/collaboration/channels/bindings"),
    ("get", "/openapi/v1/collaboration/channels/bindings/by-target"),
    ("get", "/openapi/v1/collaboration/channels/conversations/by-session"),
    ("patch", "/openapi/v1/collaboration/channels/bindings/{id}"),
    ("delete", "/openapi/v1/collaboration/channels/bindings/{id}"),
    ("post", "/openapi/v1/collaboration/event-subscriptions"),
    ("get", "/openapi/v1/collaboration/event-subscriptions"),
    ("get", "/openapi/v1/collaboration/event-subscriptions/{subscription_id}"),
    ("patch", "/openapi/v1/collaboration/event-subscriptions/{subscription_id}"),
    ("delete", "/openapi/v1/collaboration/event-subscriptions/{subscription_id}"),
    ("post", "/openapi/v1/collaboration/event-subscriptions/{subscription_id}:test"),
    ("get", "/openapi/v1/collaboration/event-subscriptions/{subscription_id}/deliveries"),
    ("get", "/openapi/v1/collaboration/event-deliveries/{delivery_id}"),
    ("post", "/openapi/v1/collaboration/event-deliveries/{delivery_id}:replay"),
    ("post", "/openapi/v1/collaboration/event-deliveries/{delivery_id}:skip"),
}


def _actual_operations():
    contract = load_contract(CONTRACT_ROOT)
    return {
        (method, path)
        for path, path_item in contract["paths"].items()
        for method in path_item
        if method.lower() in HTTP_METHODS
    }


def test_retired_friendship_operations_are_not_in_the_contract() -> None:
    """The six superseded V1 friendship operations stay unmounted (spec §2.1)."""
    contract = load_contract(CONTRACT_ROOT)
    paths = contract["paths"]
    prefix = "/openapi/v1/collaboration"
    for suffix in ("/bots/{bot_uuid}/friendships",
                   "/bots/{bot_uuid}/friendships/{friend_bot_uuid}",
                   "/bots/{bot_uuid}/friend-requests",
                   "/friend-requests/{request_id}/accept",
                   "/friend-requests/{request_id}/reject"):
        assert prefix + suffix not in paths


def test_contract_contains_exactly_the_approved_operations() -> None:
    assert _actual_operations() == EXPECTED_OPERATIONS


def test_all_operations_share_the_collaboration_ownership_prefix() -> None:
    assert all(
        path.startswith("/openapi/v1/collaboration/")
        or path.startswith("/openapi/v1/auth/")
        for _, path in _actual_operations()
    )


def test_operations_use_the_approved_gateway_security_boundary() -> None:
    contract = load_contract(CONTRACT_ROOT)
    human_or_owned_bot = {
        ("post", "/openapi/v1/collaboration/groups"),
        ("get", "/openapi/v1/collaboration/groups/{group_id}"),
        ("patch", "/openapi/v1/collaboration/groups/{group_id}"),
        ("delete", "/openapi/v1/collaboration/groups/{group_id}"),
        ("post", "/openapi/v1/collaboration/groups/{group_id}/sessions"),
        ("get", "/openapi/v1/collaboration/sessions/{session_id}"),
        ("get", "/openapi/v1/collaboration/channels/conversations/by-session"),
        ("patch", "/openapi/v1/collaboration/sessions/{session_id}"),
        ("delete", "/openapi/v1/collaboration/sessions/{session_id}"),
    }

    for path, path_item in contract["paths"].items():
        for method, operation in path_item.items():
            if method.lower() not in HTTP_METHODS:
                continue
            if path == "/openapi/v1/collaboration/messages/ws":
                expected = {}
            elif path.startswith("/openapi/v1/auth/") or path in {
                "/openapi/v1/collaboration/register",
                "/openapi/v1/collaboration/invite-codes/claim",
            }:
                expected = {}
            elif (method, path) in GROUP_CONTEXT_OPERATIONS:
                expected = {"user": "required"}
            elif path == "/openapi/v1/collaboration/public-groups":
                expected = {"user": "required"}
            elif path == "/openapi/v1/collaboration/register/token":
                expected = {"user": "required"}
            elif (method, path) in human_or_owned_bot:
                expected = {"user": "optional", "app": "required", "bot": "optional"}
            else:
                expected = {"user": "required", "app": "required"}
            assert operation["x-avernet-security"] == expected, (
                f"{method.upper()} {path} has the wrong Gateway security boundary"
            )


def test_contract_excludes_unapproved_runtime_and_routing_surfaces() -> None:
    actual = _actual_operations()

    assert ("get", "/openapi/v1/collaboration/group/ws") not in actual
    assert (
        "post",
        "/openapi/v1/collaboration/sessions/{session_id}/messages",
    ) not in actual
    assert ("get", "/openapi/v1/collaboration/sessions/{session_id}/files") not in actual
    assert ("post", "/openapi/v1/collaboration/sessions/{session_id}/files") not in actual
    assert ("get", "/openapi/v1/collaboration/bots/{bot_id}/candidates/search") not in actual
    assert ("get", "/openapi/v1/bots") not in actual
    assert ("get", "/openapi/v1/bots/discover") not in actual
    assert ("patch", "/openapi/v1/bots/{bot_id}/descriptor") not in actual
    assert ("get", "/openapi/v1/bots/{bot_id}") not in actual
    assert ("get", "/openapi/v1/bots/mine") not in actual
    assert not any(path.startswith("/openapi/v1/sessions/") for _, path in actual)
    assert not any(path.startswith("/openapi/v1/group-sessions/") for _, path in actual)
    assert not any(
        path.startswith("/openapi/v1/bots/collaboration/") for _, path in actual
    )
    assert (
        "get",
        "/openapi/v1/bots/collaboration/{bot_uuid}/groups",
    ) not in actual
    assert not any(path.startswith("/openapi/v1/bcn/") for _, path in actual)
    assert not any(path.startswith("/openapi/v1/actors/") for _, path in actual)
    assert not any(path.startswith("/openapi/v1/internal/") for _, path in actual)


def test_candidate_deprecation_preserves_inventory_and_identity_requirement() -> None:
    contract = load_contract(CONTRACT_ROOT)
    candidates = contract["paths"][
        "/openapi/v1/collaboration/bots/{bot_id}/candidates"
    ]
    alias = contract["paths"][
        "/openapi/v1/collaboration/bots/{bot_id}/eligible-candidates"
    ]

    assert set(candidates) & HTTP_METHODS == {"get"}
    assert set(alias) & HTTP_METHODS == {"get"}
    # Intentional tripwire: this exact set must change only when the inventory
    # changes deliberately. Do not loosen it to admit a new deprecation.
    deprecated = {
        (method, path)
        for path, path_item in contract["paths"].items()
        for method, operation in path_item.items()
        if method.lower() in HTTP_METHODS and operation.get("deprecated") is True
    }
    assert deprecated == {
        ("get", "/openapi/v1/collaboration/bots/{bot_id}/eligible-candidates")
    }
    for operation in (candidates["get"], alias["get"]):
        assert operation["x-avernet-security"] == {
            "user": "required",
            "app": "required",
        }


def test_friend_connections_filter_and_pagination_contract() -> None:
    contract = load_contract(CONTRACT_ROOT)
    operation = contract["paths"]["/openapi/v1/collaboration/friend-connections"]["get"]
    parameters = {item["name"]: item for item in operation["parameters"]}
    assert set(parameters) == {"actor_type", "actor_id", "target_type", "page", "page_size"}
    assert set(parameters["target_type"]["schema"]["enum"]) == {"human", "bot"}
    assert parameters["target_type"]["required"] is False
    assert parameters["page"]["schema"]["default"] == 1
    assert parameters["page"]["schema"]["minimum"] == 1
    assert parameters["page_size"]["schema"]["default"] == 20
    assert parameters["page_size"]["schema"]["minimum"] == 1
    assert parameters["page_size"]["schema"]["maximum"] == 100
    envelope = operation["responses"]["200"]["content"]["application/json"]["schema"]
    page = envelope["properties"]["data"]
    assert set(page["required"]) == {"items", "total", "page", "page_size"}
