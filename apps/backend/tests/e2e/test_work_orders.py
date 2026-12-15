from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-ORDER-001",
    suite="backend-work-order-inbox",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/work-orders",
        "GET /openapi/v1/bots/work-orders/{work_order_id}",
        "POST /openapi/v1/bots/work-orders/{work_order_id}/approval",
        "POST /openapi/v1/bots/work-orders/{work_order_id}/approve",
        "POST /openapi/v1/bots/work-orders/{work_order_id}/reject",
        "POST /openapi/v1/bots/work-orders/events",
        "POST /openapi/v1/bots/work-orders/friend-requests/{request_id}/cancel",
        "GET /openapi/v1/bots/work-order-notifications/unread-count",
        "GET /openapi/v1/bots/work-order-notifications/{notification_id}",
        "POST /openapi/v1/bots/work-order-notifications/{notification_id}/read",
        "POST /openapi/v1/bots/work-order-notifications/read-all",
    ],
    summary="Reject orphaned review and notification actions and idempotently cancel an absent friend request without changing a fresh user inbox",
)
def test_orphan_review(signed_api, e2e_recorder, resource_registry):
    call, owner = signed_api
    orders = "/openapi/v1/bots/work-orders"
    notices = "/openapi/v1/bots/work-order-notifications"
    missing = "/2147483647"
    before = call("GET", notices + "/unread-count")
    call("GET", orders + missing, 404)
    for operation, body in (
        ("approve", {}),
        ("reject", {"review_remark": "No such review"}),
        ("approval", {"decision": "APPROVED"}),
    ):
        call("POST", orders + missing + "/" + operation, 404, body=body)
    call(
        "POST",
        orders + "/events",
        400,
        body={
            "biz_type": "SPACE_JOIN",
            "biz_id": owner,
            "event_type": "SPACE_JOIN_APPLIED",
            "event_category": "APPROVAL",
            "title": "No eligible approver",
            "applicant_user_id": owner,
        },
    )
    e2e_recorder.expect(
        "absent friend request already withdrawn",
        call("POST", orders + "/friend-requests/missing-request/cancel"),
        {"withdrawn": False},
    )
    call("GET", notices + missing, 404)
    call("POST", notices + missing + "/read", 404)
    e2e_recorder.expect(
        "no notices marked", call("POST", notices + "/read-all")["updated_count"], 0
    )
    e2e_recorder.expect(
        "no pending orders", call("GET", orders), {"total": 0, "items": []}
    )
    e2e_recorder.expect(
        "badge counts preserved", call("GET", notices + "/unread-count"), before
    )


@e2e_case(
    id="BACKEND-ORDER-002",
    suite="backend-editor-requests",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/editor-request-policy",
        "PATCH /openapi/v1/bots/{bot_id}/editor-request-policy",
        "POST /openapi/v1/bots/{bot_id}/editor-requests",
        "GET /openapi/v1/bots/work-orders",
    ],
    summary="Toggle the request policy and reject a redundant owner request without creating a pending review",
)
def test_owner_request(simulator_space, api, sim_api, e2e_recorder):
    space_id, _ = simulator_space
    status, _, bot_id = sim_api.create_bot_with_manifest(
        name_prefix="editor-policy", space_id=str(space_id)
    )
    e2e_recorder.expect("team space bot accepted", status, 202)
    e2e_recorder.expect("team space bot ready", sim_api.wait_bot_terminal(bot_id), "READY")
    bot_path = f"/openapi/v1/bots/{bot_id}"
    policy = bot_path + "/editor-request-policy"
    initial = api("GET", policy)["auto_approve"]
    api("PATCH", policy, body={"auto_approve": not initial})
    api(
        "POST",
        bot_path + "/editor-requests",
        409,
        body={"reason": "Owner already has access"},
    )
    e2e_recorder.expect(
        "configured policy", api("GET", policy)["auto_approve"], not initial
    )
    orders = api(
        "GET",
        "/openapi/v1/bots/work-orders",
        query_type="INITIATED_BY_ME",
        biz_id=bot_id,
    )
    e2e_recorder.expect("no redundant review", orders["items"], [])


@e2e_case(
    id="BACKEND-ORDER-003",
    suite="backend-space-requests",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/spaces/{space_id}/join-requests",
        "GET /openapi/v1/bots/work-orders",
    ],
    summary="A team owner cannot create a join request for their own space",
)
def test_duplicate_space_membership(api, sim_api, track, e2e_recorder):
    base = "/openapi/v1/bots/spaces"
    space = api(
        "POST",
        base + "/create",
        201,
        body={"space_name": "Join-" + sim_api.run_id, "skipSC": True},
    )
    sid = str(space["space_id"])
    path = base + "/" + sid
    track("space", path, read_path=path + "/members")
    api("POST", path + "/join-requests", 409, body={"reason": "Already a member"})
    rows = api(
        "GET",
        "/openapi/v1/bots/work-orders",
        query_type="INITIATED_BY_ME",
        biz_type="SPACE_JOIN",
        biz_id=sid,
    )
    e2e_recorder.expect("no duplicate work order", rows["total"], 0)
    e2e_recorder.expect(
        "owner remains sole member",
        [m["user_id"] for m in api("GET", path + "/members")["items"]],
        [sim_api.staff_id],
    )


@e2e_case(
    id="BACKEND-ORDER-007",
    suite="backend-work-order-inbox",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/v1/work-orders/notifications/{notification_id}/todo",
        "GET /api/v1/work-orders/todos/{todo_id}/notifications",
        "POST /openapi/v1/bots/work-order-notifications/{notification_id}/open",
    ],
    summary="Resolve a Todo notification through the Agent mirror without changing read state, then record the first inbox open",
)
def test_agent_todo_notification_open(signed_api, resource_registry, e2e_recorder):
    call, owner = signed_api
    todo_id = "todo-open-" + owner
    created = call(
        "POST",
        "/openapi/v1/bots/work-orders/events",
        201,
        body={
            "event_category": "NOTICE",
            "biz_type": "TODO",
            "biz_id": todo_id,
            "event_type": "TODO_HUMAN_ACTION_REQUIRED",
            "recipient_user_ids": [owner],
            "title": "Agent Todo open",
            "content": {"text": "Read the Todo through the inbox"},
        },
    )
    notification_id = created["notification_ids"][0]
    e2e_recorder.expect("notification created", isinstance(notification_id, int), True)
    # The service-api app uses a per-case in-memory database; the registry entry
    # makes the temporary notification and its open facts observable in cleanup.
    resource_registry.register("service-api Todo notification", todo_id, lambda: None)

    agent_route = "/api/v1/work-orders/notifications/" + str(notification_id) + "/todo"
    resolved = call("GET", agent_route)

    e2e_recorder.expect(
        "Agent resolves Todo without marking read",
        (resolved["todo_id"], resolved["is_read"], resolved["read_at"]),
        (todo_id, False, None),
    )

    links = call("GET", "/api/v1/work-orders/todos/" + todo_id + "/notifications")
    e2e_recorder.expect(
        "Todo has one unread notification", (len(links), links[0]["opens"]), (1, [])
    )

    opened = call(
        "POST",
        "/openapi/v1/bots/work-order-notifications/" + str(notification_id) + "/open",
        body={"source": "inbox", "target_id": todo_id},
    )
    e2e_recorder.expect(
        "open fact records the inbox source",
        (
            opened["notification_id"],
            opened["source"],
            opened["target_id"],
            opened["open_count"],
            opened["is_read"],
        ),
        (notification_id, "inbox", todo_id, 1, True),
    )

    links = call("GET", "/api/v1/work-orders/todos/" + todo_id + "/notifications")
    e2e_recorder.expect(
        "Agent sees the recorded open",
        ([open_["source"] for open_ in links[0]["opens"]], links[0]["is_read"]),
        (["inbox"], True),
    )


@e2e_case(
    id="BACKEND-ORDER-006",
    suite="backend-work-order-inbox",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/work-order-notifications/unread-count",
        "GET /openapi/v1/bots/all",
    ],
    summary="Resolve the exact badge and Bot inventory for a newly signed-in user",
)
def test_empty_badge_and_inventory(backend_client, signed_api, e2e_recorder):
    call, owner = signed_api
    root = "/openapi/v1/bots"
    badge = root + "/work-order-notifications/unread-count"
    denied = backend_client.get(badge, params={"user_id": owner})
    envelope = denied.json()
    e2e_recorder.expect(
        "unsigned badge request stays private",
        (denied.status_code, envelope["code"], envelope["message"], envelope["data"]),
        (401, 401000, "Unauthorized", None),
    )
    expected_badge = {
        "unread_count": 0,
        "pending_approval_count": 0,
        "unread_notice_count": 0,
        "badge_count": 0,
    }
    e2e_recorder.expect("initial badge", call("GET", badge), expected_badge)
    inventory = call("GET", root + "/all")
    e2e_recorder.expect("empty Bot inventory", (inventory["items"], inventory["total"]), ([], 0))
    e2e_recorder.expect("badge after inventory read", call("GET", badge), expected_badge)
