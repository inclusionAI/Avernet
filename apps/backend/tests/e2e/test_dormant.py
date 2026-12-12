from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-DORMANT-001",
    layer="simulator",
    suite="backend-dormant",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/recycle",
        "POST /openapi/v1/bots/{bot_id}/activate",
        "GET /openapi/v1/bots/{bot_id}",
        "GET /openapi/v1/bots/{bot_id}/recycle-operations/{operation_id}",
    ],
    summary="Recycle a personal bot, retry idempotently, and reactivate the same bot",
)
def test_recycle_and_reactivate(bot_path, api, sim_api, e2e_recorder):
    recycled = api("POST", bot_path + "/recycle")
    e2e_recorder.expect(
        "recycled", (recycled["status"], recycled["changed"]), ("RECYCLED", True)
    )
    e2e_recorder.expect(
        "synchronous recycle has no operation", recycled["operation_id"], None
    )
    api("GET", bot_path + "/recycle-operations/" + sim_api.run_id, 404)
    repeated = api("POST", bot_path + "/recycle")
    e2e_recorder.expect(
        "repeat recycle", (repeated["status"], repeated["changed"]), ("RECYCLED", False)
    )
    activated = api("POST", bot_path + "/activate", 202)
    e2e_recorder.expect("reactivation admitted", activated["status"], "REACTIVATING")

    def read_terminal():
        detail = api("GET", bot_path)
        status = detail["status"]
        return status in {"ACTIVE", "FAILED"}, (detail["bot_id"], status)

    terminal = sim_api.wait_until(read_terminal, desc="reactivated Bot terminal state")
    e2e_recorder.expect(
        "same active bot", terminal, (bot_path.rsplit("/", 1)[1], "ACTIVE")
    )
    repeat = api("POST", bot_path + "/activate")
    e2e_recorder.expect(
        "repeat activation", (repeat["status"], repeat["changed"]), ("ACTIVE", False)
    )
