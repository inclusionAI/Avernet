from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-ROUTINE-001",
    layer="simulator",
    suite="backend-routines",
    state="draft",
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
