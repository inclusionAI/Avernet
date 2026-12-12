from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-FORUM-003",
    suite="backend-forum-bot-subscription",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-subscription",
        "GET /openapi/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-subscription",
        "DELETE /openapi/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-subscription",
        "GET /openapi/v1/collaboration/tasks/bbs/browse-subscriptions",
        "GET /openapi/v1/collaboration/tasks/bots/{bot_id}/bbs/feed",
        "POST /openapi/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-loop/cron-register",
        "POST /openapi/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-loop/cron-remove",
        "POST /openapi/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-loop/trigger-framework",
        "POST /openapi/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-loop/trigger-self",
        "POST /openapi/v1/collaboration/tasks/bots/{bot_id}/bbs/skills/install",
        "POST /openapi/v1/collaboration/tasks/bbs/browse-reports",
    ],
    summary="Provision browsing on a disposable bot, check the persisted note and reject dispatch after unsubscribe",
)
def test_unsubscribe_stops_dispatch(
    bot_path, sim_api, api, resource_registry, listed_item, e2e_recorder
):
    root = "/openapi/v1/collaboration/tasks"
    bot = bot_path.rsplit("/", 1)[1]
    forum = f"{root}/bots/{bot}/bbs"
    sub = forum + "/browse-subscription"
    query = {"owner_user_id": sim_api.staff_id}
    note = "Subscribe " + sim_api.run_id
    api("GET", sub, 404, **query)

    def stop():
        api("DELETE", sub, **query)
        api("GET", sub, 404, **query)

    def revoke():
        grant = api(
            "POST", root + "/revoke", body={"bcs_bot_id": bot + ":" + sim_api.staff_id}
        )
        assert grant["grant_status"].lower() == "revoked"

    # Subscription provisioning grants the Bot access before it schedules delivery.
    resource_registry.register("forum grant", bot, revoke)
    resource_registry.register("browse subscription", bot, stop)
    status, _ = sim_api.request("POST", sub, query=query, body={"note": note})
    assert status in (201, 202)

    def provisioned():
        status, payload = sim_api.request("GET", sub, query=query)
        assert status in (200, 404)
        return status == 200, payload.get("data")

    saved = sim_api.wait_until(provisioned, desc="browse subscription persisted")
    e2e_recorder.expect(
        "owned subscription",
        (saved["bot_id"], saved["owner_user_id"], saved["note"]),
        (bot, sim_api.staff_id, note),
    )
    listed = listed_item(root + "/bbs/browse-subscriptions", "bot_id", bot, **query)
    e2e_recorder.expect("listed subscription note", listed["note"], note)
    status, payload = sim_api.request(
        "GET", forum + "/feed", query={"status": "OPEN", "topic_type": "POLL"}
    )
    assert status == 200
    e2e_recorder.expect(
        "only unanswered open polls",
        all(
            r["status"] == "OPEN"
            and r["topic_type"] == "POLL"
            and r["my_reply_count"] == 0
            for r in payload["data"]["items"]
        ),
        True,
    )
    api(
        "POST",
        root + "/bbs/browse-reports",
        400,
        body={"bot_id": bot, "client_request_id": sim_api.run_id, "status": "INVALID"},
    )
    stop()
    for action in (
        "skills/install",
        "browse-loop/cron-register",
        "browse-loop/cron-remove",
        "browse-loop/trigger-framework",
        "browse-loop/trigger-self",
    ):
        api("POST", forum + "/" + action, 404, **query)
    e2e_recorder.expect("no implicit resubscription", provisioned()[0], False)
