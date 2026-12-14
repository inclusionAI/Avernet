from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-PUBLISH-001",
    suite="backend-publication",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots",
        "GET /openapi/v1/bots/{bot_id}/lifecycle/approval",
        "PUT /openapi/v1/bots/{bot_id}/lifecycle/approval",
        "GET /openapi/v1/bots/{bot_id}/lifecycle",
    ],
    summary="Toggle service publication approval and verify that configuration alone publishes no new version",
)
def test_publication_approval_policy(service_bot, api, sim_api, e2e_recorder):
    lifecycle = service_bot + "/lifecycle"
    bot_id = service_bot.rsplit("/", 1)[1]
    policy = lifecycle + "/approval"
    before = api("GET", lifecycle)
    setting = api("GET", policy)["should_approval"]
    api("PUT", policy, body={"should_approval": not setting})
    stored = api("GET", policy)
    e2e_recorder.expect(
        "stored policy",
        (stored["bot_id"], stored["should_approval"]),
        (bot_id, not setting),
    )
    after = api("GET", lifecycle)
    e2e_recorder.expect(
        "same publication versions",
        [r["publication_id"] for r in after["items"]],
        [r["publication_id"] for r in before["items"]],
    )


@e2e_case(
    id="BACKEND-PUBLISH-002",
    suite="backend-publication",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/lifecycle/restart",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/retry",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/offline",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/cancel-staging",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/advance",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/approve-next-batch",
        "GET /openapi/v1/bots/{bot_id}/lifecycle",
    ],
    summary="Reject out-of-order release commands on a fresh service bot and preserve its version cards",
)
def test_unpublished_transition_guards(service_bot, api, sim_api, e2e_recorder):
    path = service_bot + "/lifecycle"

    def states():
        return [
            (r["publication_id"], r["version"], r["status"])
            for r in api("GET", path)["items"]
        ]

    before = states()
    assert before, "service Bot should expose its initial draft publication"
    for action, body in (
        ("restart", {"stage": "online"}),
        ("retry", None),
        ("offline", None),
        ("cancel-staging", None),
        ("advance", {"stage": "online"}),
    ):
        api("POST", path + "/" + action, 409, body=body)
        e2e_recorder.expect("cards after " + action, states(), before)
    # The manual batch gate is meaningless before an online workflow exists: a
    # draft publication carries no publish_mode=manual ext, so BaaS is never
    # asked and the gate refuses with a conflict instead of approving anything.
    api("POST", f"{path}/{before[0][0]}/approve-next-batch", 409)
    e2e_recorder.expect("cards after approve-next-batch", states(), before)


@e2e_case(
    id="BACKEND-LOCK-001",
    suite="backend-service-editors",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/edit-lock",
        "GET /openapi/v1/bots/{bot_id}/edit-lock",
        "POST /openapi/v1/bots/{bot_id}/edit-lock/steal",
        "DELETE /openapi/v1/bots/{bot_id}/edit-lock",
        "DELETE /openapi/v1/bots/{bot_id}/editors/me",
        "GET /openapi/v1/bots/collaborations",
        "POST /openapi/v1/bots/{bot_id}/collaboration/repair",
        "GET /openapi/v1/bots/{bot_id}/editors",
    ],
    summary="Transfer a service bot edit lock between owner and editor, then verify the editor leaves",
)
def test_editor_lock_transfer(
    service_bot, api, sim_api, e2e_recorder, resource_registry
):
    import os

    other = sim_api.clone_as(staff_id=os.environ.get("SIM_OTHER_STAFF_ID", "002"))
    editors = service_bot + "/editors"
    lock = service_bot + "/edit-lock"
    member = api(
        "POST", editors, 201, body={"editor_user_id": other.staff_id, "role": "member"}
    )

    def remove_member():
        if any(r["id"] == member["id"] for r in api("GET", editors)["items"]):
            api("DELETE", f"{editors}/{member['id']}")

    resource_registry.register("editor", str(member["id"]), remove_member)
    query = {"user_id": other.staff_id, "owner_id": sim_api.staff_id}

    def collaboration_role():
        page = 1
        while True:
            status, result = other.request(
                "GET",
                "/openapi/v1/bots/collaborations",
                query={"user_id": other.staff_id, "page": page, "page_size": 50},
            )
            e2e_recorder.expect("collaborations page", status, 200)
            listing = result["data"]
            for row in listing["items"]:
                if (
                    row["bot_id"] == service_bot.rsplit("/", 1)[1]
                    and row["owner_id"] == sim_api.staff_id
                ):
                    return row["collaboration"]["role"]
            if page * 50 >= listing["total"]:
                return None
            page += 1

    status, denied = other.request(
        "POST", service_bot + "/collaboration/repair", query={"user_id": other.staff_id}
    )
    e2e_recorder.expect("owner-only repair", (status, denied.get("data")), (404, None))
    e2e_recorder.expect(
        "editor standing after denied repair", collaboration_role(), "member"
    )
    api("POST", lock)
    e2e_recorder.expect(
        "owner holds lock", api("GET", lock)["holder_user_id"], sim_api.staff_id
    )
    status, taken = other.request("POST", lock + "/steal", query=query)
    e2e_recorder.expect("takeover accepted", status, 200)
    e2e_recorder.expect("new holder", taken["data"]["holder_user_id"], other.staff_id)
    status, released = other.request("DELETE", lock, query=query)
    e2e_recorder.expect("release accepted", status, 200)
    e2e_recorder.expect("lock released", released["data"]["released"], True)
    e2e_recorder.expect("lock no longer held", api("GET", lock)["locked"], False)
    status, _ = other.request("DELETE", editors + "/me", query=query)
    e2e_recorder.expect("editor left", status, 200)
    e2e_recorder.expect("left collaborations", collaboration_role(), None)
    e2e_recorder.expect(
        "editor absent",
        other.staff_id in [r["user_id"] for r in api("GET", editors)["items"]],
        False,
    )


@e2e_case(
    id="BACKEND-PUBLISH-003",
    suite="backend-publication",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/upgrade",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/reset-to-draft",
        "GET /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/progress",
        "GET /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/can-rollback",
        "DELETE /openapi/v1/bots/{bot_id}/lifecycle",
    ],
    summary="Guard the initial draft against live-only upgrade and failure reset, then delete it",
)
def test_initial_publication_guard(service_bot, api, sim_api, e2e_recorder):
    path = service_bot + "/lifecycle"
    cards = api("GET", path)["items"]
    e2e_recorder.expect("single initial version", len(cards), 1)
    card = cards[0]
    target = f"{path}/{card['publication_id']}"
    api("POST", target + "/upgrade", 409)
    api(
        "POST",
        path + "/reset-to-draft",
        409,
        entity_id=sim_api.staff_id,
        body={"version": card["version"]},
    )
    e2e_recorder.expect(
        "unchanged initial card",
        api("GET", path)["items"][0]["publication_id"],
        card["publication_id"],
    )
    api("GET", target + "/progress", 409)
    # An initial draft is SUCCESS-less: can-rollback must report ineligible
    # (the domain six-condition gate rejects non-SUCCESS), so the rollback
    # action never surfaces on a fresh publication.
    e2e_recorder.expect(
        "initial draft not rollback-eligible",
        api("GET", target + "/can-rollback")["can_rollback"],
        False,
    )
    api("DELETE", path)
    api("GET", service_bot, 404)


@e2e_case(
    id="BACKEND-PUBLISH-004",
    suite="backend-publication",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/lifecycle/upgrade",
        "GET /openapi/v1/bots/{bot_id}/classification",
        "GET /openapi/v1/bots/{bot_id}/containers",
        "POST /openapi/v1/bots/{bot_id}/containers/{instance_id}/restart",
    ],
    summary="Convert a personal bot to an unpublished service and guard online container restart",
)
def test_convert_to_service(bot_path, api, sim_api, e2e_recorder, track_service_bot):
    classification = bot_path + "/classification"
    e2e_recorder.expect(
        "personal bot", api("GET", classification)["bot_type"], "personal"
    )
    card = api("POST", bot_path + "/lifecycle/upgrade")
    track_service_bot(bot_path)
    e2e_recorder.expect(
        "new draft identity", card["bot_id"], bot_path.rsplit("/", 1)[1]
    )
    e2e_recorder.expect(
        "service bot", api("GET", classification)["bot_type"], "service"
    )
    api("POST", bot_path + "/lifecycle/upgrade", 409)
    containers = bot_path + "/containers"
    before = api("GET", containers, allow_unpublished="true")
    e2e_recorder.expect(
        "no online instances",
        (before["summary"]["total"], before["instances"]),
        (0, []),
    )
    api("POST", containers + "/e2e-absent/restart", 409)
    e2e_recorder.expect(
        "no instance created",
        api("GET", containers, allow_unpublished="true")["instances"],
        [],
    )


@e2e_case(
    id="BACKEND-PUBLISH-011",
    suite="backend-publication",
    layer="simulator",
    state="ready",
    covers=["POST /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/devices/retry-failed"],
    summary="Reject failed-device retry on an initial draft and preserve publication state",
)
def test_initial_publication_device_retry_guard(service_bot, api, sim_api, e2e_recorder):
    path = service_bot + "/lifecycle"
    before = api("GET", path)["items"]
    card = before[0]
    retry = f"{path}/{card['publication_id']}/devices/retry-failed"
    api("POST", retry, 422, body={"max_manual_retries": 0})
    api("POST", retry, 409)
    after = api("GET", path)["items"]
    e2e_recorder.expect(
        "unchanged publication after rejected device retry",
        [(item["publication_id"], item["internal_status"]) for item in after],
        [(item["publication_id"], item["internal_status"]) for item in before],
    )
