"""Leased, host-scheduled effect pump; never re-send an unknown delivery."""

import asyncio
from copy import deepcopy
import time
from uuid import uuid4

from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationHost,
    CollaborationHostNotReady,
)
from ...errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from .interpreter import tick, _roster, append_plan, failed, FINAL
from ...runtime_logging import runtime_logged, runtime_span, runtime_event
from .runtime_context import new_runtime_logging_for_snapshot
from .worker_skills import worker_skill_scope

from ...g1_secure_govern.actor_context import ActorContext
from ...g1_secure_govern.candidate_scope import CandidateScopePolicy, snapshot_binding
from ...l2_agent_network.network_refs import PrincipalRef


class CollaborationWorker:
    def __init__(
        self,
        store,
        host: CollaborationHost,
        *,
        candidate_scopes: CandidateScopePolicy | None = None,
    ):
        self.store, self.host = store, host
        self.candidate_scopes = candidate_scopes or CandidateScopePolicy({})
        self.worker_id = uuid4().hex
        self.can_schedule = None

    async def _admitted(self):
        return self.can_schedule is None or await asyncio.to_thread(self.can_schedule)

    @runtime_logged
    async def run_once(self, limit=20):
        """Explicit scheduler entry point; no hidden threads or owner impersonation."""
        if not await self._admitted():
            return 0
        identities = await asyncio.to_thread(self.store.pending, limit)
        actor = ActorContext(
            PrincipalRef("system", "collaboration-dsl-worker"), "collaboration_worker"
        )
        processed = 0
        for identity in identities:
            processed += await self.drive(identity, actor, limit=limit)
        return processed

    @runtime_logged
    async def drive(self, collet_id, actor, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise Invalid("invalid collaboration worker batch limit")
        if not await self._admitted():
            return 0
        await self.recover_unknown(collet_id, actor, limit)
        processed = 0
        for _ in range(limit):
            work = await asyncio.to_thread(
                self.store.mutate, collet_id, actor, "claim", self._claim_scoped
            )
            if work is None:
                break
            # Persisted SENDING is durable; identify the in-process owner so a
            # lost background task can be traced to its worker instance.
            runtime_event(
                "dsl.worker.operation_claimed",
                collet_id=collet_id,
                kind=work["kind"],
                operation_id=work["operation_id"],
                worker_id=self.worker_id,
            )
            with (
                worker_skill_scope(work["scope_snapshot"].get("task_recruitment")),
                runtime_span(
                    "dsl.worker.operation",
                    kind=work["kind"],
                    operation_id=work["operation_id"],
                    attempt_id=work.get("attempt_id"),
                    bot_id=work.get("bot"),
                    task_id=work["payload"].get("handoff", {}).get("task_id"),
                ),
            ):
                host = self.candidate_scopes.host(
                    self.host, work["scope_snapshot"], work["scope_owner"]
                )
                try:
                    with new_runtime_logging_for_snapshot(work["scope_snapshot"]):
                        with runtime_span("dsl.worker.preflight", phase="preflight"):
                            await asyncio.to_thread(
                                host.require,
                                tuple(work["capabilities"]),
                                work["skills"],
                                work["roster"],
                                actor,
                            )
                            if work["kind"] in {
                                "plan",
                                "select",
                                "recruit",
                                "group",
                                "dispatch",
                            }:
                                await asyncio.to_thread(
                                    host.check_selection,
                                    work["payload"],
                                    refresh=False,
                                )
                except asyncio.CancelledError:
                    await asyncio.to_thread(
                        self.store.mutate,
                        collet_id,
                        actor,
                        "dispatch",
                        lambda s: self._unknown(s, work),
                    )
                    raise
                except Exception:
                    # Preflight is side-effect free: no provider call has occurred.
                    await asyncio.to_thread(
                        self.store.mutate,
                        collet_id,
                        actor,
                        "dispatch",
                        lambda s: self._release(s, work),
                    )
                    raise
                try:
                    with runtime_span("dsl.worker.execute", phase="execute"):
                        result = await asyncio.wait_for(
                            host.execute(
                                work["kind"],
                                work["operation_id"],
                                work["payload"],
                                actor,
                            ),
                            timeout=60,
                        )
                except CollaborationHostNotReady:
                    await asyncio.to_thread(
                        self.store.mutate,
                        collet_id,
                        actor,
                        "dispatch",
                        lambda s: self._release(s, work),
                    )
                    raise
                except asyncio.CancelledError:
                    await asyncio.to_thread(
                        self.store.mutate,
                        collet_id,
                        actor,
                        "dispatch",
                        lambda s: self._unknown(s, work),
                    )
                    raise
                except Exception:
                    # An exception after a claim cannot establish that a provider did
                    # not receive the request. Preserve UNKNOWN, not an automatic retry.
                    await asyncio.to_thread(
                        self.store.mutate,
                        collet_id,
                        actor,
                        "dispatch",
                        lambda s: self._unknown(s, work),
                    )
                    raise
                try:
                    with runtime_span("dsl.worker.commit", phase="commit"):
                        await asyncio.to_thread(
                            self.store.mutate,
                            collet_id,
                            actor,
                            "dispatch",
                            lambda s: self._finish(s, work, result),
                        )
                except Invalid:
                    # Invalid provider data rolls back the business transition. Persist
                    # uncertainty in a separate UoW, then propagate the validation error.
                    await asyncio.to_thread(
                        self.store.mutate,
                        collet_id,
                        actor,
                        "dispatch",
                        lambda s: self._unknown(s, work, result),
                    )
                    raise
                runtime_event("dsl.worker.operation_committed")
                processed += 1
        return processed

    @runtime_logged
    async def recover_unknown(self, collet_id, actor, limit):
        """Read original provider facts after restart; never resend an UNKNOWN.

        No proof leaves the operation UNKNOWN. Errors propagate to the harness's
        per-Collet isolation boundary; in particular, failed persistence writes
        must never be swallowed or misreported as a successful reconciliation.
        """
        state = await asyncio.to_thread(self.store.read, collet_id, actor)
        remaining = limit
        for dispatch in state.dispatches.values():
            for bot, member in dispatch["members"].items():
                if remaining <= 0:
                    return
                if member.get("cancel_status") == "UNKNOWN":
                    remaining -= 1
                    await self.reconcile_cancel(
                        collet_id, dispatch["dispatch_id"], bot, actor
                    )
                elif member["status"] == "UNKNOWN":
                    remaining -= 1
                    await self.reconcile_delivery(
                        collet_id, dispatch["dispatch_id"], bot, actor
                    )
        for name, invocation in state.invocations.items():
            if remaining <= 0:
                break
            if invocation.get("op") and invocation["op"]["status"] == "UNKNOWN":
                remaining -= 1
                await self.reconcile_operation(collet_id, name, actor)

    def _release(self, state, work):
        if work["kind"] == "dispatch":
            dispatch = state.dispatches[work["attempt_id"]]
            member = dispatch["members"][work["bot"]]
            if member["fence"] == work["fence"] and member["status"] == "SENDING":
                member["status"] = "RESERVED"
                if dispatch["status"] == "SENDING":
                    dispatch["status"] = "RESERVED"
        elif work["kind"] == "cancel":
            member = state.dispatches[work["attempt_id"]]["members"][work["bot"]]
            if member.get("cancel_operation_id") == work["operation_id"]:
                member["cancel_status"] = None
        else:
            op = state.invocations[work["invocation"]]["op"]
            if op["id"] == work["operation_id"] and op["fence"] == work["fence"]:
                op["status"] = "RESERVED"
        state.journal.append(
            {"kind": "preflight_unavailable", "operation_id": work["operation_id"]}
        )

    def _unknown(self, state, work, result=None):
        if work["kind"] == "cancel":
            member = state.dispatches[work["attempt_id"]]["members"][work["bot"]]
            if member.get("cancel_operation_id") == work["operation_id"]:
                member["cancel_status"] = "UNKNOWN"
        elif work["kind"] == "dispatch":
            dispatch = state.dispatches[work["attempt_id"]]
            member = dispatch["members"][work["bot"]]
            if (
                member["operation_id"] != work["operation_id"]
                or member["fence"] != work["fence"]
            ):
                raise Conflict("stale delivery fence")
            member["status"] = "UNKNOWN"
            route = result.get("route") if type(result) is dict else None
            if (
                type(route) is dict
                and route.get("provider")
                and route.get("session_id")
            ):
                member["route"] = deepcopy(route)
            if dispatch["status"] != "CANCEL_PENDING":
                dispatch["status"] = "DELIVERY_UNKNOWN"
        else:
            op = state.invocations[work["invocation"]]["op"]
            if op["id"] != work["operation_id"] or op["fence"] != work["fence"]:
                raise Conflict("stale operation fence")
            op["status"] = "UNKNOWN"
        state.collet["status"] = "CANCELLED" if state.collet["stopped"] else "BLOCKED"
        state.journal.append(
            {"kind": "operation_unknown", "operation_id": work["operation_id"]}
        )

    def _claim_scoped(self, state):
        binding = snapshot_binding(state.snapshot)
        work = self._claim(state)
        if work is not None:
            work["payload"]["collet_id"] = state.collet["id"]
            if (
                state.snapshot.get("task_recruitment")
                and work["kind"] in {"select", "recruit"}
                and "target_bot" not in work["payload"]
            ):
                # The ordered dependencies end with the accepted proposing task.
                # Never trust caller-supplied identities or exclude the entire history.
                frame = state.invocations[work["invocation"]]["frame"]
                dependencies = frame["dependencies"]
                work["payload"]["delegator"] = (
                    state.tasks[dependencies[-1]["task_id"]]["spec"]["roster"][0]
                    if dependencies else binding.reference
                )
            work["scope_snapshot"] = state.snapshot
            work["scope_owner"] = state.collet["owner"]
            if work["kind"] in {"plan", "select", "recruit", "group", "dispatch"}:
                work["payload"]["handoff_skills"] = deepcopy(state.snapshot["skills"])
            if work["kind"] == "dispatch":
                work["payload"]["overall_objective"] = state.collet["content"]
        return work

    def _claim(self, state):
        now = time.time()
        # Expiry is observed even after stop/supersession, without resending.
        for dispatch in state.dispatches.values():
            for member in dispatch["members"].values():
                if member["status"] == "SENDING" and now - member["started"] > 90:
                    member["status"] = "UNKNOWN"
                    if dispatch["status"] != "CANCEL_PENDING":
                        dispatch["status"] = "DELIVERY_UNKNOWN"
                if (
                    member.get("cancel_status") == "SENDING"
                    and now - member.get("cancel_started", now) > 90
                ):
                    member["cancel_status"] = "UNKNOWN"
        for record in state.invocations.values():
            op = record.get("op")
            if op and op["status"] == "SENDING" and now - op["started"] > 90:
                op["status"] = "UNKNOWN"
        tick(state)
        # Cancellation is still pumped after aggregate stop/supersession.
        for dispatch in state.dispatches.values():
            if dispatch["status"] != "CANCEL_PENDING":
                continue
            for bot, member in dispatch["members"].items():
                if member["route"] and member.get("cancel_status") is None:
                    member["cancel_status"] = "SENDING"
                    member["cancel_started"] = now
                    member["cancel_operation_id"] = uuid4().hex
                    return {
                        "kind": "cancel",
                        "operation_id": member["cancel_operation_id"],
                        "attempt_id": dispatch["dispatch_id"],
                        "bot": bot,
                        "fence": member["fence"],
                        "payload": {"route": member["route"]},
                        "capabilities": ["cancel"],
                        "skills": [],
                        "roster": [bot],
                    }
                if member["status"] == "RESERVED":
                    member["status"] = "CANCELLED"
            if all(v["status"] == "CANCELLED" for v in dispatch["members"].values()):
                dispatch["status"] = "CANCELLED"
        if (
            state.collet["stopped"]
            or state.collet["status"] in FINAL
            or now > state.snapshot["deadline"]
        ):
            return None
        inflight = sum(
            d["status"] in {"SENDING", "RUNNING", "DELIVERY_UNKNOWN", "AWAITING_REVIEW"}
            for d in state.dispatches.values()
        )
        for dispatch in state.dispatches.values():
            task = state.tasks[dispatch["task_id"]]
            stage = next(s for s in state.stages if s["id"] == task["stage_id"])
            if task["status"] in FINAL or task["task_id"] != stage["active_task_id"]:
                continue
            if (
                dispatch["status"] == "RESERVED"
                and inflight >= state.snapshot["limits"]["max_concurrency"]
            ):
                continue
            if dispatch["status"] not in {"RESERVED", "SENDING"}:
                continue
            if any(
                previous["task_id"] == dispatch["task_id"]
                and previous["status"] == "CANCEL_PENDING"
                for previous in state.dispatches.values()
            ):
                continue
            for bot, member in dispatch["members"].items():
                if member["status"] != "RESERVED":
                    continue
                member["status"], member["started"] = "SENDING", now
                dispatch["fence"] += 1
                member["fence"] = dispatch["fence"]
                member["lease_owner"] = self.worker_id
                dispatch["status"] = "SENDING"
                return {
                    "kind": "dispatch",
                    "operation_id": member["operation_id"],
                    "attempt_id": dispatch["dispatch_id"],
                    "bot": bot,
                    "fence": member["fence"],
                    "payload": {
                        "bot": bot,
                        "instruction": dispatch["instruction"],
                        "handoff": dispatch["payload"],
                        "group": task["spec"]["group"],
                    },
                    "capabilities": ["dispatch", "skills"],
                    "skills": dispatch["payload"]["operations"],
                    "roster": task["spec"]["roster"],
                }
        active_prefixes = tuple(str(r["id"]) + ":" for r in state.heads())
        for key, invocation in state.invocations.items():
            if (
                not key.startswith(active_prefixes)
                or invocation.get("status") == "SUPERSEDED"
            ):
                continue
            op = invocation.get("op")
            if not op:
                continue
            if op["status"] == "SENDING" and now - op["started"] > 90:
                op["status"] = "UNKNOWN"
            if op["status"] != "RESERVED":
                continue
            op["status"], op["started"] = "SENDING", now
            op["fence"] += 1
            op["lease_owner"] = self.worker_id
            return {
                "kind": op["kind"],
                "operation_id": op["id"],
                "payload": deepcopy(op["payload"]),
                "invocation": key,
                "fence": op["fence"],
                "capabilities": [op["kind"]],
                "skills": state.snapshot["skills"],
                "roster": op["payload"].get("participants", []),
            }
        tick(state)
        return None

    def _finish(self, state, work, result):
        if work["kind"] == "cancel":
            dispatch = state.dispatches[work["attempt_id"]]
            member = dispatch["members"][work["bot"]]
            if member.get("cancel_operation_id") != work["operation_id"]:
                raise Conflict("stale cancel identity")
            if type(result) is dict and result.get("confirmed") is True:
                member["status"], member["cancel_status"] = "CANCELLED", "CONFIRMED"
                if all(
                    v["status"] == "CANCELLED" for v in dispatch["members"].values()
                ):
                    dispatch["status"] = "CANCELLED"
            else:
                member["cancel_status"] = "UNKNOWN"
            return
        if work["kind"] == "dispatch":
            dispatch = state.dispatches[work["attempt_id"]]
            member = dispatch["members"][work["bot"]]
            if (
                member["fence"] != work["fence"]
                or member["operation_id"] != work["operation_id"]
            ):
                raise Conflict("stale delivery fence")
            if result is None:
                member["status"], dispatch["status"] = "UNKNOWN", "DELIVERY_UNKNOWN"
                return
            route = result.get("route") if type(result) is dict else None
            if type(route) is not dict or any(
                type(route.get(k)) is not str or not route[k].strip()
                for k in ("provider", "session_id")
            ):
                member["status"], dispatch["status"] = "UNKNOWN", "DELIVERY_UNKNOWN"
                raise Invalid("dispatch must return a real provider/session route")
            task = state.tasks[dispatch["task_id"]]
            group = task["spec"]["group"]
            if group is not None and route["session_id"] != group["session_id"]:
                raise Invalid("group delivery must use the actual shared session")
            member["route"], member["status"] = route, "RUNNING"
            stage = next(s for s in state.stages if s["id"] == dispatch["stage_id"])
            stage["session_id"] = route["session_id"]
            if all(m["status"] == "RUNNING" for m in dispatch["members"].values()):
                dispatch["status"] = "RUNNING"
            task = state.tasks[dispatch["task_id"]]
            if task["status"] in {"SUPERSEDED", "CANCELLED"}:
                dispatch["status"] = "CANCEL_PENDING"
                state.journal.append(
                    {
                        "kind": "late_route",
                        "attempt_id": dispatch["dispatch_id"],
                        "route": route,
                    }
                )
        else:
            record = state.invocations[work["invocation"]]
            op = record["op"]
            if (
                op is None
                or op["fence"] != work["fence"]
                or op["id"] != work["operation_id"]
            ):
                raise Conflict("stale operation fence")
            if result is None:
                op["status"] = "UNKNOWN"
                return
            if type(result) is not dict:
                raise Invalid("host result must be a typed object")
            if result.get("status") == "FAILED" and result.get("confirmed") is True:
                if (
                    op["kind"] in {"select", "recruit"}
                    and result.get("reason") == "no_matching_candidate"
                ):
                    failed(record, "no_matching_candidate")
                    op["status"] = "FAILED"
                    tick(state)
                    return
                swarm_key = record["frame"].get("swarm_key")
                budget_record = state.invocations[swarm_key] if swarm_key else record
                count = budget_record.get("failure_retries", 0)
                maximum = (
                    state.snapshot["limits"]["swarm_method_max_attempt"]
                    if swarm_key or record["node"]["method"] == "swarm"
                    else 3
                )
                if count >= maximum:
                    failed(record, "host_operation_retry_exhausted")
                    op["status"] = "FAILED"
                else:
                    budget_record["failure_retries"] = count + 1
                    record["op"] = {
                        **op,
                        "id": uuid4().hex,
                        "status": "RESERVED",
                        "fence": 0,
                        "started": 0,
                    }
                return
            if op["kind"] == "plan" and result.get("kind") == "finish":
                if not result.get("evidence_refs") or not op["payload"].get(
                    "previous_results"
                ):
                    raise Invalid(
                        "planner finish requires prior accepted work and evidence"
                    )
                record["pending_finish"] = result
            elif op["kind"] == "verify":
                if (
                    not record.get("pending_finish")
                    or result.get("accepted") is not True
                ):
                    raise Invalid("overall finish evidence was not accepted")
                record["pending_finish"] = None
                record["finished"] = True
            elif op["kind"] in {"select", "recruit"}:
                participants = _roster(result.get("participants"))
                if op["kind"] == "select":
                    candidates = op["payload"].get("candidates", [])
                    if (
                        len(participants) != 1
                        or candidates
                        and not set(participants) <= set(candidates)
                    ):
                        raise Invalid("selected Bot violates candidate constraints")
                elif (
                    not op["payload"]["min_participants"]
                    <= len(participants)
                    <= op["payload"]["max_participants"]
                ):
                    raise Invalid("recruitment count violates frozen constraints")
                elif "target_bot" in op["payload"] and participants != [
                    op["payload"]["target_bot"]
                ]:
                    raise Invalid("recruitment result violates frozen target")
                record["participants"] = participants
            elif op["kind"] == "plan":
                append_plan(
                    record,
                    result,
                    work["invocation"],
                    dependencies=op["payload"]["previous_results"],
                )
            elif op["kind"] == "group":
                if (
                    not result.get("session_id")
                    or result.get("participants") != op["payload"]["participants"]
                ):
                    raise Invalid(
                        "group requires an actual shared session and exact roster"
                    )
                record["group"] = result
            else:
                raise Invalid("unsupported execution operation")
            record["op"] = None
        tick(state)

    @runtime_logged
    async def reconcile_delivery(self, collet_id, attempt_id, bot, actor):
        state = await asyncio.to_thread(self.store.read, collet_id, actor)
        dispatch = state.dispatches.get(attempt_id)
        if dispatch is None or bot not in dispatch["members"]:
            raise Invalid("unknown delivery reconciliation target")
        member = dispatch["members"][bot]
        if member["status"] not in {"UNKNOWN", "SENDING"}:
            raise Conflict("delivery does not require reconciliation")
        if not await self._admitted():
            return {"resolved": False}
        result = await self.host.execute(
            "reconcile",
            member["operation_id"],
            {
                "collet_id": collet_id,
                "attempt_id": attempt_id,
                "bot": bot,
                "operation_id": member["operation_id"],
            },
            actor,
        )
        if type(result) is not dict or not result.get("route"):
            # No proof: keep the original UNKNOWN, do not dispatch again.
            return {"resolved": False}
        work = {
            "kind": "dispatch",
            "operation_id": member["operation_id"],
            "attempt_id": attempt_id,
            "bot": bot,
            "fence": member["fence"],
        }
        await asyncio.to_thread(
            self.store.mutate,
            collet_id,
            actor,
            "dispatch",
            lambda s: self._finish(s, work, result),
        )
        return {"resolved": True}

    @runtime_logged
    async def reconcile_operation(self, collet_id, invocation_key, actor):
        """Recover a planner/recruit/group result by its original operation key."""
        state = await asyncio.to_thread(self.store.read, collet_id, actor)
        record = state.invocations.get(invocation_key)
        op = record.get("op") if record else None
        if op is None or op["status"] not in {"UNKNOWN", "SENDING"}:
            raise Conflict("operation does not require reconciliation")
        if not await self._admitted():
            return {"resolved": False}
        host = self.candidate_scopes.host(
            self.host, state.snapshot, state.collet["owner"]
        )
        await asyncio.to_thread(host.require, ("reconcile",), [], [], actor)
        result = await host.execute(
            "reconcile",
            op["id"],
            {"collet_id": collet_id, "kind": op["kind"], "operation_id": op["id"]},
            actor,
        )
        if (
            type(result) is not dict
            or result.get("resolved") is not True
            or type(result.get("result")) is not dict
        ):
            return {"resolved": False}
        if op["kind"] in {"plan", "select", "recruit", "group"}:
            await asyncio.to_thread(host.check_selection, result["result"])
        work = {
            "kind": op["kind"],
            "operation_id": op["id"],
            "invocation": invocation_key,
            "fence": op["fence"],
        }
        await asyncio.to_thread(
            self.store.mutate,
            collet_id,
            actor,
            "dispatch",
            lambda s: self._finish(s, work, result["result"]),
        )
        return {"resolved": True}

    @runtime_logged
    async def reconcile_cancel(self, collet_id, attempt_id, bot, actor):
        state = await asyncio.to_thread(self.store.read, collet_id, actor)
        dispatch = state.dispatches.get(attempt_id)
        member = dispatch["members"].get(bot) if dispatch else None
        if member is None or member.get("cancel_status") not in {"UNKNOWN", "SENDING"}:
            raise Conflict("cancel does not require reconciliation")
        if not await self._admitted():
            return {"resolved": False}
        host = self.candidate_scopes.host(
            self.host, state.snapshot, state.collet["owner"]
        )
        await asyncio.to_thread(host.require, ("reconcile",), [], [], actor)
        result = await host.execute(
            "reconcile",
            member["cancel_operation_id"],
            {
                "collet_id": collet_id,
                "kind": "cancel",
                "route": member["route"],
                "operation_id": member["cancel_operation_id"],
            },
            actor,
        )
        if type(result) is not dict or result.get("confirmed") is not True:
            return {"resolved": False}
        work = {
            "kind": "cancel",
            "operation_id": member["cancel_operation_id"],
            "attempt_id": attempt_id,
            "bot": bot,
        }
        await asyncio.to_thread(
            self.store.mutate,
            collet_id,
            actor,
            "dispatch",
            lambda s: self._finish(s, work, result),
        )
        return {"resolved": True}
