"""R7C2/R7C5: a real Routine runs twice, retains one effect and is disarmed."""

from datetime import UTC, datetime, timedelta

from avernet_e2e.golden import unique_marker
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-COLLAB-001",
    suite="backend-collab-golden",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/routines",
        "GET /openapi/v1/bots/{bot_id}/routines",
        "GET /openapi/v1/bots/{bot_id}/routines/{routine_id}",
        "PATCH /openapi/v1/bots/{bot_id}/routines/{routine_id}",
        "POST /openapi/v1/bots/{bot_id}/routines/{routine_id}/run",
        "GET /openapi/v1/bots/{bot_id}/routines/{routine_id}/runs",
        "DELETE /openapi/v1/bots/{bot_id}/routines/{routine_id}",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
        "GET /openapi/v1/bots/{bot_id}/resources/stat",
        "DELETE /openapi/v1/bots/{bot_id}/resources",
    ],
    summary="Execute a disposable Routine into real history and a file, repeat its effect, disarm twice and delete with 404 readback",
)
def test_routine_execution_replay(
    golden_bot_path, api, sim_api, resource_registry, e2e_recorder
):
    bot_path = golden_bot_path
    root = bot_path + "/routines"
    resources = bot_path + "/resources"
    marker = unique_marker()
    receipt = "routine-" + sim_api.run_id + ".txt"
    scheduled = datetime.now(UTC) + timedelta(hours=12)
    cron = f"{scheduled.minute} {scheduled.hour} * * *"
    command = (
        f"Use file tools to overwrite workspace file {receipt} with exactly {marker} "
        "without a newline. Overwrite the same file on every execution; never append. "
        "Then reply with the receipt code."
    )
    routine = api(
        "POST",
        root,
        201,
        body={
            "name": "golden-" + sim_api.run_id,
            "command": command,
            "trigger": {"type": "schedule", "cron": cron},
            "timezone": "UTC",
            "timeout_secs": 120,
            "enabled": True,
        },
    )
    rid = routine["routine_id"]
    path = root + "/" + rid
    deleted = False

    def remove_routine():
        nonlocal deleted
        if not deleted:
            api("PATCH", path, body={"enabled": False})
            api("DELETE", path)
            deleted = True
        api("GET", path, 404)

    resource_registry.register("Golden Routine", rid, remove_routine)

    def remove_receipt():
        status, _ = sim_api.request(
            "DELETE", resources, query={"user_id": sim_api.staff_id, "path": receipt}
        )
        assert status in (200, 404), f"receipt deletion: HTTP {status}"
        api("GET", resources + "/stat", 404, path=receipt)

    # Register the asynchronously created file before sending either trigger.
    resource_registry.register("Golden Routine receipt", receipt, remove_receipt)
    row = api("GET", path)
    e2e_recorder.expect(
        "persisted schedule and instruction",
        (row["routine_id"], row["command"], row["trigger"]["cron"], row["enabled"]),
        (rid, command, cron, True),
    )
    listing = [r for r in api("GET", root)["items"] if r["routine_id"] == rid]
    # Routine.runtime_stage is null for personal Bots; stages belong to service Bots.
    e2e_recorder.expect(
        "runtime linked to addressed personal Bot",
        [(r["bot_id"], r["owner_id"], r["runtime_stage"]) for r in listing],
        [(bot_path.rsplit("/", 1)[1], sim_api.staff_id, None)],
    )

    def history():
        page = api("GET", path + "/runs")
        assert page["failed_targets"] == []
        return page["items"]

    e2e_recorder.expect("new Routine has no historical execution", history(), [])

    def execute(previous):
        accepted = api("POST", path + "/run")
        settled = False

        def finished():
            nonlocal settled
            rows = history()
            own = [
                r for r in rows if r["started_at"] not in previous and r["finished_at"]
            ]
            settled = bool(own)
            return settled, own

        def settle():
            if not settled:
                sim_api.wait_until(finished, timeout=180, desc="Routine run cleanup")

        resource_registry.register("Golden Routine firing", accepted["run_id"], settle)
        e2e_recorder.expect(
            "trigger acknowledgement",
            (accepted["routine_id"], accepted["status"]),
            (rid, "completed"),
        )
        rows = sim_api.wait_until(
            finished, timeout=180, desc="Routine execution history"
        )
        e2e_recorder.expect(
            "one completed execution",
            [(r["routine_id"], r["status"]) for r in rows],
            [(rid, "ok")],
        )
        e2e_recorder.expect(
            "timed execution",
            bool(rows[0]["started_at"] and rows[0]["finished_at"]),
            True,
        )
        e2e_recorder.expect(
            "downstream file bytes",
            api("GET", resources + "/preview", path=receipt)["content"],
            marker,
        )

    execute(set())
    first = history()
    # A replay must regenerate the receipt; stale bytes from the first firing
    # must not stand in for the second firing's downstream work.
    remove_receipt()
    execute({r["started_at"] for r in first})
    e2e_recorder.expect("two real firings", len(history()), 2)
    # Manual /run is force=True and has no idempotency-key contract. Assert the
    # repeated business effect and repeated disable, not deduplicated triggers.
    for attempt in range(2):
        api("PATCH", path, body={"enabled": False})
        row = api("GET", path)
        e2e_recorder.expect(
            f"disarm replay {attempt}",
            (row["enabled"], row["command"]),
            (False, command),
        )
    e2e_recorder.expect("disarm does not create a firing", len(history()), 2)
    remove_routine()
    e2e_recorder.expect(
        "deleted Routine not listed",
        rid in [r["routine_id"] for r in api("GET", root)["items"]],
        False,
    )
