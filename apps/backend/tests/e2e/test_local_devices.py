import os

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-DEVICE-001",
    suite="backend-local-device",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/restart",
        "GET /openapi/v1/bots/local/devices",
        "GET /openapi/v1/bots/local/devices/{machine_id}/files",
        "POST /openapi/v1/bots/{bot_id}/local/open-folder",
        "GET /openapi/v1/bots/{bot_id}/local/start-progress",
        "POST /openapi/v1/bots/local",
        "GET /openapi/v1/bots/local",
        "GET /openapi/v1/bots/{bot_id}/local",
        "GET /openapi/v1/bots/{bot_id}/local/auth-status",
        "POST /openapi/v1/bots/{bot_id}/local/restart",
        "DELETE /openapi/v1/bots/{bot_id}/local",
    ],
    summary="Provision a desktop bot on a designated test device and reconcile its host through restart",
)
def test_local_bot_host(api, sim_api, resource_registry, e2e_recorder):
    machine = os.environ.get("SIM_TEST_MACHINE_ID")
    if not machine:
        reason = "SIM_TEST_MACHINE_ID must identify a disposable Simulator device"
        e2e_recorder.mark_blocked(reason)
        raise RuntimeError(reason)
    root = "/openapi/v1/bots"
    devices = api("GET", root + "/local/devices")["items"]
    e2e_recorder.expect(
        "designated host available", machine in [d["machine_id"] for d in devices], True
    )
    directory = api("GET", f"{root}/local/devices/{machine}/files", dir="~/Desktop")
    e2e_recorder.expect("selected directory", directory["name"], "Desktop")
    name = "desktop-" + sim_api.run_id
    status, envelope = sim_api.request(
        "POST",
        root + "/local",
        query={"user_id": sim_api.staff_id},
        body={"bot_name": name, "machine_id": machine},
    )
    e2e_recorder.expect("creation accepted", status in (201, 202), True)
    bot_id = envelope["data"]["bot_id"]
    path = f"{root}/{bot_id}/local"

    def cleanup():
        api("DELETE", path)
        api("GET", path, 404)

    resource_registry.register("local bot", bot_id, cleanup)
    if status == 202:

        def authorized():
            result = api(
                "GET", path + "/auth-status", bot_name=name, machine_id=machine
            )
            return result["bot"] is not None, result["bot"]

        assigned = sim_api.wait_until(authorized, desc="desktop authorization")
        e2e_recorder.expect("authorized machine", assigned["machine_id"], machine)
    rows = api("GET", root + "/local", keyword=name)["items"]
    e2e_recorder.expect(
        "local host listing",
        [(r["bot_id"], r["machine_id"]) for r in rows if r["bot_name"] == name],
        [(bot_id, machine)],
    )
    opened = api("POST", path + "/open-folder", body={})
    e2e_recorder.expect("opened disposable workspace", opened["bot_id"], bot_id)
    api("POST", f"{root}/{bot_id}/restart", 409)
    restarted = api("POST", path + "/restart")
    e2e_recorder.expect("restarted bot", restarted["bot_id"], bot_id)
    progress = api("GET", path + "/start-progress")
    e2e_recorder.expect(
        "startup state reported", isinstance(progress["progress"], str), True
    )

    def active():
        bot = api("GET", path)
        return bot["status"] == "ACTIVE", bot

    bot = sim_api.wait_until(active, desc="desktop bot active after restart")
    e2e_recorder.expect(
        "host retained",
        (bot["machine_id"], bot["owner_entity_id"]),
        (machine, sim_api.staff_id),
    )
