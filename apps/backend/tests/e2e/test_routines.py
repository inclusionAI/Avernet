from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-ROUTINE-001",
    layer="simulator",
    suite="backend-routines",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/routines",
        "PATCH /openapi/v1/bots/{bot_id}/routines/{routine_id}",
        "GET /openapi/v1/bots/{bot_id}/routines/{routine_id}",
        "DELETE /openapi/v1/bots/{bot_id}/routines/{routine_id}",
    ],
    summary="Disable a scheduled routine and verify its command and owner survive",
)
def test_disable_schedule(bot_path, api, track, sim_api, e2e_recorder):
    command = "Summarize today's notes"
    body = {
        "name": "Daily notes",
        "trigger": {"type": "schedule", "cron": "0 9 * * *"},
        "command": command,
    }
    routine = api("POST", bot_path + "/routines", 201, body=body)
    path = bot_path + "/routines/" + routine["routine_id"]
    track("routine", path)
    api("PATCH", path, body={"enabled": False})
    row = api("GET", path)
    e2e_recorder.expect(
        "disabled schedule",
        (row["enabled"], row["command"], row["owner_id"]),
        (False, command, sim_api.staff_id),
    )


@e2e_case(
    id="BACKEND-ROUTINE-002",
    suite="backend-routine-execution",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/routines",
        "GET /openapi/v1/bots/routines",
        "GET /openapi/v1/bots/routines/all",
        "GET /openapi/v1/bots/routines/{routine_id}",
        "PATCH /openapi/v1/bots/routines/{routine_id}",
        "DELETE /openapi/v1/bots/routines/{routine_id}",
        "GET /openapi/v1/bots/routines/{routine_id}/runs",
        "GET /openapi/v1/bots/{bot_id}/routines",
        "GET /openapi/v1/bots/{bot_id}/routines/{routine_id}/runs",
        "POST /openapi/v1/bots/routines/{routine_id}/run",
        "POST /openapi/v1/bots/{bot_id}/routines/{routine_id}/run",
    ],
    summary="Create a scheduled routine through the compatibility endpoint and correlate manual runs in its history",
)
def test_run_history(bot_path, api, sim_api, track, e2e_recorder):
    from datetime import datetime, timedelta, timezone

    modern = bot_path + "/routines"
    legacy = "/openapi/v1/bots/routines"
    address = {"bot_id": bot_path.rsplit("/", 1)[1]}
    scheduled = datetime.now(timezone.utc) + timedelta(hours=12)
    body = {
        **address,
        "name": "execution-" + sim_api.run_id,
        "trigger": {
            "type": "schedule",
            "cron": f"{scheduled.minute} {scheduled.hour} * * *",
        },
        "timezone": "UTC",
        "command": "Reply OK",
    }
    routine = api("POST", legacy, 201, body=body)
    rid = routine["routine_id"]
    old = legacy + "/" + rid
    new = modern + "/" + rid
    track("routine", old, read_path=new, **address)
    name = "renamed-" + sim_api.run_id
    api("PATCH", old, body={"name": name}, **address)
    e2e_recorder.expect("saved name", api("GET", old, **address)["name"], name)
    for root, query in ((legacy, address), (modern, {}), (legacy + "/all", {})):
        rows = api("GET", root, **query)["items"]
        e2e_recorder.expect(
            "renamed routine listed",
            [r["name"] for r in rows if r["routine_id"] == rid],
            [name],
        )
    for actor, query, reader, params in (
        (new, {}, old, address),
        (old, address, new, {}),
    ):
        history = reader + "/runs"
        before = api("GET", history, **params)
        previous_starts = {row["started_at"] for row in before["items"]}
        run = api("POST", actor + "/run", **query)
        e2e_recorder.expect(
            "trigger accepted", (run["routine_id"], run["status"]), (rid, "completed")
        )

        def observed():
            status, result = sim_api.request(
                "GET", history, query={"user_id": sim_api.staff_id, **params}
            )
            # The trigger only enqueues work. OpenClaw can be busy when the
            # first history request arrives, so continue polling on a 504.
            if status == 504:
                return False, "history returned HTTP 504"
            assert status == 200, f"GET {history}: expected 200, got {status}"
            page = result["data"]
            finished = [
                row
                for row in page["items"]
                if row["started_at"]
                and row["started_at"] not in previous_starts
                and row["finished_at"]
            ]
            return page["total"] > before["total"] and bool(finished), finished

        rows = sim_api.wait_until(
            observed, timeout=120, interval=5, desc="manual run in history"
        )
        e2e_recorder.expect(
            "one successful new run",
            [(row["routine_id"], row["status"]) for row in rows],
            [(rid, "ok")],
        )


@e2e_case(
    id="BACKEND-CHANNEL-001",
    suite="backend-channel-configuration",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/channels",
        "POST /openapi/v1/bots/{bot_id}/channels",
        "GET /openapi/v1/bots/{bot_id}/channels/{channel_id}",
        "PATCH /openapi/v1/bots/{bot_id}/channels/{channel_id}",
        "DELETE /openapi/v1/bots/{bot_id}/channels/{channel_id}",
        "PUT /openapi/v1/bots/{bot_id}/channels/{channel_id}/status",
    ],
    summary="Update an inactive draft channel and verify its credentials stay masked and its binding stays stable",
)
def test_inactive_channel(bot_path, api, sim_api, track, e2e_recorder):
    import secrets

    channels = bot_path + "/channels"
    client = "channel-" + sim_api.run_id
    token = secrets.token_urlsafe(24)
    row = api(
        "POST",
        channels,
        201,
        body={
            "type": "dingding",
            "config": {"client_id": client, "client_secret": token},
        },
    )
    path = f"{channels}/{row['id']}"
    track("channel", path)
    api("PATCH", path, body={"description": "Reviewed channel"})
    api("PUT", path + "/status", body={"status": "inactive"})
    detail = api("GET", path)
    e2e_recorder.expect(
        "inactive configuration",
        (detail["status"], detail["description"], detail["config"]["client_id"]),
        ("inactive", "Reviewed channel", client),
    )
    e2e_recorder.expect(
        "credential masked",
        ("client_secret" in detail["config"], detail["config"]["has_client_secret"]),
        (False, True),
    )
    e2e_recorder.expect(
        "same binding",
        [r["id"] for r in api("GET", channels) if r["id"] == row["id"]],
        [row["id"]],
    )


@e2e_case(
    id="BACKEND-HOSTING-001",
    suite="backend-hosting-eligibility",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/dws-hosting",
        "GET /openapi/v1/bots/{bot_id}/dws-hosting/settings",
        "GET /openapi/v1/bots/{bot_id}/dws-hosting/eligibility",
        "GET /openapi/v1/bots/{bot_id}/dws-hosting/conversations",
        "POST /openapi/v1/bots/{bot_id}/dws-hosting/authorization",
        "POST /openapi/v1/bots/{bot_id}/dws-hosting/authorization/check",
        "PUT /openapi/v1/bots/{bot_id}/dws-hosting/enabled",
        "PUT /openapi/v1/bots/{bot_id}/dws-hosting/settings",
        "PUT /openapi/v1/bots/{bot_id}/dws-hosting/takeover",
    ],
    summary="A service bot cannot start personal hosting, change rules or take over conversations",
)
def test_service_bot_hosting_guard(service_bot, api, sim_api, e2e_recorder):
    path = service_bot + "/dws-hosting"
    versions = api("GET", service_bot + "/lifecycle")["items"]
    for op in ("", "/eligibility", "/settings", "/conversations"):
        api("GET", path + op, 409)
    for op in ("/authorization", "/authorization/check"):
        api("POST", path + op, 409)
    for op, body in (
        ("enabled", {"enabled": True, "expected_version": 0}),
        (
            "settings",
            {"settings": {"rules": "Reply only to the owner"}, "expected_version": 0},
        ),
        ("takeover", {"conversation_id": sim_api.run_id, "taken_over": True}),
    ):
        denied = api("PUT", path + "/" + op, 409, body=body)
        e2e_recorder.expect("no hosting binding returned " + op, denied, None)
    after = api("GET", service_bot + "/lifecycle")["items"]
    e2e_recorder.expect(
        "unchanged service publication",
        [(r["publication_id"], r["status"]) for r in after],
        [(r["publication_id"], r["status"]) for r in versions],
    )


@e2e_case(
    id="BACKEND-CODING-001",
    suite="backend-coding-work-items",
    layer="simulator",
    state="ready",
    covers=["GET /openapi/v1/bots/aicoding/work-items"],
    summary="Reject invalid scan filters and reconcile the echoed filter and per-bot scan budget",
)
def test_work_item_filters(api, sim_api, e2e_recorder):
    path = "/openapi/v1/bots/aicoding/work-items"
    api("GET", path, 400, source="invalid-source")
    data = api("GET", path, source="mine", run_status="running", limit=1)
    e2e_recorder.expect(
        "requested scan window",
        (data["filters"]["source"], data["filters"]["run_status"], data["scan_limit"]),
        (["mine"], ["running"], 1),
    )
    e2e_recorder.expect(
        "no idle work", all(r["run_status"] == "running" for r in data["items"]), True
    )
