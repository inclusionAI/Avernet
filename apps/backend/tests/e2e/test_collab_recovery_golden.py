"""R7C5: real collaboration exit and recovery across Product Todo and Routine runtimes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from avernet_e2e.golden import unique_marker
from avernet_e2e.marker import e2e_case
from avernet_e2e.sim_client import ensure_owner_baseline_bot

_TODOS = "/openapi/v1/collaboration/tasks/todos"
_EXPLICIT_STOP_COMMAND = "请停止当前待办任务的执行。"


@e2e_case(
    id="BACKEND-GOLDEN-COLLAB-RECOVERY-001",
    suite="backend-collab-recovery-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/tasks/todos",
        "GET /openapi/v1/collaboration/tasks/todos",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/run",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/progress",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/cancel",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/resume",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/product-state/sync",
    ],
    summary="Start a real Product Todo, cancel it explicitly via shutdown consent, verify Product runtime stopped without retry storm, and seal late mutations",
)
def test_product_todo_explicit_cancel_shutdown(
    api, sim_api, simulator_space, resource_registry, e2e_recorder
):
    ensure_owner_baseline_bot(sim_api, e2e_recorder)
    space_id, _ = simulator_space
    status, _, bot_id = sim_api.create_bot_with_manifest(
        name_prefix="collab-rec", space_id=str(space_id)
    )
    e2e_recorder.expect("todo bot manifest accepted", status, 202)
    e2e_recorder.expect(
        "todo bot provisioned", sim_api.wait_bot_terminal(bot_id), "READY"
    )

    title = "collab-recovery-" + sim_api.run_id
    created = api(
        "POST",
        _TODOS,
        201,
        body={
            "space_id": space_id,
            "title": title,
            "description": (
                "Perform a multi-section architecture audit of the workspace and "
                "prepare a detailed review draft. Wait for human review before finalizing."
            ),
            "executor": {"type": "bot", "id": bot_id},
            "owner": {"user_id": sim_api.staff_id, "user_name": sim_api.nick_name},
        },
    )
    todo_id = created["todo_id"]
    path = f"{_TODOS}/{todo_id}"
    stop_id = f"todo_cancel:{todo_id}:v1"
    cancelled = False

    def ensure_cancelled():
        nonlocal cancelled
        if cancelled:
            return
        cancel_status, _ = sim_api.request(
            "POST",
            path + "/cancel",
            query={"user_id": sim_api.staff_id},
            body={"reason": "E2E teardown safety cancel"},
        )
        assert cancel_status in (200, 404, 409), (
            f"todo cleanup cancel: HTTP {cancel_status}"
        )
        cancelled = True

    resource_registry.register("Golden Product Todo", todo_id, ensure_cancelled)
    e2e_recorder.expect(
        "created not-started Product Todo",
        (created["space_id"], created["bot_id"], created["status"]),
        (space_id, bot_id, "not_started"),
    )

    started = api("POST", path + "/run")
    e2e_recorder.expect("Product Todo started", started["status"], "in_progress")
    detail_before = api("GET", path)
    e2e_recorder.expect(
        "live Todo is cancellable",
        (detail_before["status"], detail_before["can_cancel"]),
        ("in_progress", True),
    )

    live_progress = api("GET", path + "/progress")
    e2e_recorder.expect(
        "Product runtime active before cancel",
        (
            live_progress["todo_id"],
            live_progress["status"],
            live_progress["runtime_kind"],
            live_progress["runtime_unavailable"],
            live_progress["stopped"],
        ),
        (todo_id, "in_progress", "product_collet", False, False),
    )

    reason = "R7C5 explicit stop " + sim_api.run_id
    cancel_result = api("POST", path + "/cancel", body={"reason": reason})
    cancelled = True
    e2e_recorder.expect("cancel accepted", cancel_result["status"], "cancelled")
    detail_after = api("GET", path)
    e2e_recorder.expect(
        "cancelled Todo detail sealed",
        (detail_after["status"], detail_after["can_cancel"]),
        ("cancelled", False),
    )
    listed = api("GET", _TODOS, space_id=space_id, keyword=title)["items"]
    e2e_recorder.expect(
        "space worklist projects cancelled state",
        [
            (row["todo_id"], row["status"])
            for row in listed
            if row["todo_id"] == todo_id
        ],
        [(todo_id, "cancelled")],
    )

    def runtime_stopped():
        progress = api("GET", path + "/progress")
        interactions = api("GET", path + "/product-interactions")
        rows = {row["interaction_id"]: row for row in interactions["items"]}
        stop_row = rows.get(stop_id)
        done = (
            progress["runtime_unavailable"] is False
            and progress["status"] == "cancelled"
            and progress["stopped"] is True
            and stop_row is not None
            and stop_row["delivery_state"] == "cancelled"
        )
        return done, (progress, interactions, stop_row)

    progress_after, interactions_after, stop_row = sim_api.wait_until(
        runtime_stopped,
        timeout=120,
        interval=2,
        desc="Product runtime shutdown consent",
    )
    e2e_recorder.expect(
        "downstream Product runtime stopped",
        (
            progress_after["runtime_kind"],
            progress_after["runtime_unavailable"],
            progress_after["status"],
            progress_after["stopped"],
        ),
        ("product_collet", False, "cancelled", True),
    )
    e2e_recorder.expect(
        "explicit shutdown consent delivered without failure",
        (
            stop_row["interaction_id"],
            stop_row["kind"],
            stop_row["request_message"],
            stop_row["delivery_state"],
            stop_row["failure_code"],
        ),
        (stop_id, "stop_request", _EXPLICIT_STOP_COMMAND, "cancelled", None),
    )

    synced = api("POST", path + "/product-state/sync")
    e2e_recorder.expect(
        "state sync preserves terminal cancellation",
        (synced["todo_id"], synced["transitioned"]),
        (todo_id, False),
    )

    api(
        "POST",
        path + "/product-interactions",
        409,
        body={
            "client_request_id": "late-" + sim_api.run_id,
            "message": "Late instruction after shutdown",
        },
    )
    api("POST", path + "/resume", 409)
    api("POST", path + "/cancel", 409, body={"reason": "Repeat cancel"})

    interactions_final = api("GET", path + "/product-interactions")
    e2e_recorder.expect(
        "no new interaction recorded after exit",
        (
            [row["interaction_id"] for row in interactions_final["items"]],
            interactions_final["can_send"],
            interactions_final["blocking_interaction_id"],
        ),
        (
            [row["interaction_id"] for row in interactions_after["items"]],
            True,
            None,
        ),
    )
    e2e_recorder.expect(
        "downstream Product runtime remains stopped",
        api("GET", path + "/progress")["stopped"],
        True,
    )


@e2e_case(
    id="BACKEND-GOLDEN-COLLAB-RECOVERY-002",
    suite="backend-collab-recovery-golden",
    layer="simulator",
    state="ready",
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
    summary="Run a disposable Routine to produce a real workspace receipt, disarm and delete it, then verify engine 404 absence and post-exit silence",
)
def test_routine_disarm_and_delete_exit(
    golden_bot_path, api, sim_api, resource_registry, e2e_recorder
):
    bot_path = golden_bot_path
    root = bot_path + "/routines"
    resources = bot_path + "/resources"
    marker = unique_marker()
    receipt = "routine-recovery-" + sim_api.run_id + ".txt"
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
            "name": "recovery-" + sim_api.run_id,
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

    resource_registry.register("Golden Recovery Routine", rid, remove_routine)

    def remove_receipt():
        status, _ = sim_api.request(
            "DELETE", resources, query={"user_id": sim_api.staff_id, "path": receipt}
        )
        assert status in (200, 404), f"receipt deletion: HTTP {status}"
        api("GET", resources + "/stat", 404, path=receipt)

    resource_registry.register(
        "Golden Recovery Routine receipt", receipt, remove_receipt
    )

    def poll_history():
        status, envelope = sim_api.request(
            "GET", path + "/runs", query={"user_id": sim_api.staff_id}
        )
        if status == 504:
            return None
        assert status == 200, f"GET {path}/runs: expected 200, got {status}"
        page = envelope["data"]
        assert page["failed_targets"] == []
        return page["items"]

    accepted = api("POST", path + "/run")
    settled = False

    def finished():
        nonlocal settled
        rows = poll_history()
        if rows is None:
            return False, "history returned HTTP 504"
        own = [r for r in rows if r["started_at"] and r["finished_at"]]
        settled = bool(own)
        return settled, own

    def settle():
        if not settled:
            sim_api.wait_until(finished, timeout=180, interval=5, desc="Routine settle")

    resource_registry.register(
        "Golden Recovery Routine firing", accepted["run_id"], settle
    )
    e2e_recorder.expect(
        "manual trigger accepted",
        (accepted["routine_id"], accepted["status"]),
        (rid, "completed"),
    )
    rows = sim_api.wait_until(
        finished, timeout=180, interval=5, desc="Routine execution history"
    )
    e2e_recorder.expect(
        "one completed execution before exit",
        [(r["routine_id"], r["status"]) for r in rows],
        [(rid, "ok")],
    )
    e2e_recorder.expect(
        "physical workspace receipt written",
        api("GET", resources + "/preview", path=receipt)["content"],
        marker,
    )

    # Clear the physical receipt before disarming and deleting so any stray
    # post-exit execution would visibly recreate the file.
    remove_receipt()

    for attempt in range(2):
        api("PATCH", path, body={"enabled": False})
        row = api("GET", path)
        e2e_recorder.expect(
            f"disarm replay {attempt}",
            (row["enabled"], row["command"]),
            (False, command),
        )
    e2e_recorder.expect(
        "disarm produces no additional firing", len(poll_history() or []), 1
    )

    removed = api("DELETE", path)
    deleted = True
    e2e_recorder.expect("routine deleted from engine", removed["deleted"], True)
    api("GET", path, 404)
    replay_status, _ = sim_api.request(
        "DELETE", path, query={"user_id": sim_api.staff_id}
    )
    e2e_recorder.expect(
        "repeat delete is idempotent and non-5xx",
        replay_status in (200, 404),
        True,
    )
    listing = api("GET", root)
    e2e_recorder.expect(
        "deleted routine absent from engine listing",
        (
            listing["failed_targets"],
            rid in [r["routine_id"] for r in listing["items"]],
        ),
        ([], False),
    )
    api("GET", resources + "/stat", 404, path=receipt)
