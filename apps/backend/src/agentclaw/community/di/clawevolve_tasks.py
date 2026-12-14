"""ClawWeb manual full tasks, migrated from simulator ClawWebTasks."""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable

from agentclaw.community.core.evolution_runs.protocols import RunJournal

TASKS = "/api/evolve/teamclaw/tasks"
Request = Callable[[dict, str, str, dict, dict | None], Awaitable[dict]]


def native_result(row: dict) -> dict:
    steps = [
        step
        for step in row.get("steps", [])
        if step.get("taskId") == row["task_id"]
        and step.get("stepType") == "optimize"
        and step.get("roundNo") == 1
        and step.get("status") == "succeeded"
    ]
    if row["status"] != "completed" or len(steps) != 1:
        raise ValueError("incomplete_optimize")
    report = steps[0].get("output") or {}
    decision = report.get("benchDecision")
    if (
        decision == "passed"
        and report.get("accepted") is True
        and report.get("promotionStatus") == "succeeded"
    ):
        effect = "保留本轮改动"
    elif decision == "not_improved" and report.get("accepted") is False:
        effect = "沿用基线"
    elif (
        decision == "bench_failed"
        and report.get("accepted") is False
        and report.get("promotionStatus") == "not_started"
    ):
        effect = "评测未完成，沿用基线"
    else:
        raise ValueError("unconfirmed_bench")
    return {"step_id": steps[0]["stepId"], "bench_decision": decision, "effect": effect}


async def ensure(request: Request, row: dict, *, create: bool) -> dict:
    p = row["payload"]
    bot, goal = p["bot"], p["goal"]
    name = "RSI run_" + row["id"]
    query = {"space_id": p["space"]}
    task_id = p["native_task"].get("task_id")

    def matches(item):
        return (
            isinstance(item, dict)
            and item.get("task_name") == name
            and item.get("created_by") == p["operator"]
            and item.get("bot_id") == bot["bot_id"]
            and item.get("user_id") == bot["owner_id"]
            and item.get("task_type") == "full"
            and isinstance(item.get("task_id"), str)
            and re.fullmatch(r"[a-zA-Z0-9_-]+", item["task_id"])
        )

    if not task_id and not create:
        result = await request(
            row,
            "GET",
            TASKS,
            {**query, "query": name, "category": "full", "pageSize": 50},
            None,
        )
        found = [item for item in result["tasks"] if matches(item)]
        if len(found) != 1 or result.get("totalPages") not in (0, 1):
            raise ValueError("needs_reconciliation")
        task_id = found[0]["task_id"]
    if task_id:
        task = await request(row, "GET", f"{TASKS}/{task_id}", query, None)
    else:
        task = await request(
            row,
            "POST",
            TASKS,
            query,
            {
                "taskName": name,
                "userId": bot["owner_id"],
                "botId": bot["bot_id"],
                "botEnv": "dev",
                "taskType": "full",
                "inputMode": "direct_goal",
                "goal": goal,
                "maxRounds": 1,
            },
        )
    config = task.get("config") or {}
    if (
        not matches(task)
        or (task_id and task["task_id"] != task_id)
        or config.get("goal") != " ".join(goal.split())
        or config.get("maxRounds") != 1
    ):
        raise ValueError("native_task_mismatch")
    return task


async def stop(request: Request, row: dict, task: dict) -> str:
    task_id = task["task_id"]
    if task["status"] in {"completed", "failed"}:
        return "native_" + task["status"]
    for step in reversed(task.get("steps") or []):
        if step.get("taskId") != task_id:
            continue
        audit = (step.get("botResponse") or {}).get("evolve_cancel") or {}
        if step["status"] in {"created", "running", "dispatched", "waiting_context"}:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", step["stepId"]):
                raise ValueError("invalid_step")
            reply = await request(
                row,
                "POST",
                f"{TASKS}/{task_id}/steps/{step['stepId']}/cancel",
                {"space_id": row["payload"]["space"]},
                {"reason": "RSI Run ended"},
            )
            audit = reply.get("cancellation") or {}
        if (
            audit.get("status") == "remote_stopped"
            and audit.get("transport") == "baas_execute_command"
        ):
            return "runner_stop_acknowledged"
        if audit or step["status"] != "succeeded":
            break
    return "stop_unconfirmed"


async def advance(
    journal: RunJournal, request: Request, row: dict, authorize: Callable[[], None]
) -> None:
    """Fence before POST. After a crash or ambiguous reply only reconcile by lookup."""
    p = row["payload"].copy()
    native = p["native_task"].copy()
    state = row["state"]
    stopping = state != "running"
    create = not stopping and not p.get("dispatched")
    if not stopping:
        try:
            await asyncio.to_thread(authorize)
        except Exception:
            if create:
                await asyncio.to_thread(
                    journal.move, row, "failed", p | {"reason": "assignment_refused"}
                )
                return
            state, stopping = "failed", True
            p["reason"] = "authorization_changed"
    if not stopping and time.time() >= row["deadline"]:
        return
    if create:
        native["status"] = "dispatching"
        p.update(
            dispatched=True,
            next_check=int(time.time()) + 30,
            stage="dispatching",
            native_task=native.copy(),
        )
        row = await asyncio.to_thread(journal.move, row, state, p.copy())
    try:
        async with asyncio.timeout(20):
            task = await ensure(request, row, create=create)
            status = task["status"]
            if status in {"pending", "accepted", "dispatched"}:
                status = "queued"
            elif status.startswith("waiting_"):
                status = "waiting"
            native.update(task_id=task["task_id"], status=status)
            steps = task.get("steps") or []
            if steps:
                native["stage"] = steps[-1].get("stepType")
            native.pop("warning", None)
            if stopping:
                native["stop_status"] = await stop(request, row, task)
                p["settled"] = native["stop_status"] != "stop_unconfirmed"
            elif status == "completed":
                try:
                    native.update(native_result(task))
                    state = "completed"
                except (KeyError, ValueError, TypeError, AttributeError):
                    state, p["reason"] = "failed", "unconfirmed_native_report"
                p["settled"] = True
            elif status in {"failed", "cancelled", "canceled"}:
                state, p["reason"], p["settled"] = "failed", "native_" + status, True
    except Exception:
        native["warning"] = (
            "needs_reconciliation"
            if not native.get("task_id")
            else "native_query_failed"
        )
        if stopping:
            native["stop_status"] = "stop_unconfirmed"
    p.update(
        native_task=native,
        stage=native.get("stage") or native["status"],
        next_check=int(time.time()) + 15,
    )
    if row["state"] == "running":
        await asyncio.to_thread(journal.move, row, state, p)
    else:
        await asyncio.to_thread(journal.record_stop, row, p)
