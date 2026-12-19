"""Production CollaborationHost: real transport and conservative recovery."""

import asyncio
from copy import deepcopy
from ...collaboration import CandidateScope, CollaborationHostNotReady
from ...l4_context_primitives.product_values import positive_id, stage_message_limit
from ...errors import ContextCollabValidationError as Invalid
from ...l6_products.collaboration_runtime.program import digest, canonical
from ..collaboration_runtime.worker_skills import (
    repository_allowed,
    repository_instruction,
)
from agentclaw.community.core.workspace.skill_layout import (
    OpenClawPoolPaths,
    runtime_layout_engine_for_bot,
)
from .decisions import BotDecisions
from .evidence import HostEvidence
from .configuration import HostSettings
from ...runtime_logging import (
    new_runtime_active,
    runtime_logged,
    runtime_span,
    runtime_event,
    runtime_failure,
)

CAPABILITIES = {
    "select",
    "recruit",
    "plan",
    "plan_next",
    "group",
    "dispatch",
    "skills",
    "verify",
    "schedule",
    "task_commands",
    "cancel",
    "reconcile",
    "messages",
}


class ProductionCollaborationHost:
    def __init__(
        self,
        delivery,
        candidates,
        journal,
        groups,
        readiness,
        settings_provider,
    ):
        self.delivery, self.candidates, self.journal, self.groups = (
            delivery,
            candidates,
            journal,
            groups,
        )
        self.readiness, self.settings_provider = readiness, settings_provider
        self.decisions = BotDecisions(delivery, candidates, journal)
        self.evidence = HostEvidence(journal)

    @runtime_logged
    def settings(self):
        return HostSettings.parse(self.settings_provider())

    @runtime_logged
    def require(self, capabilities, skills, roster, context, *, candidate_scope):
        del context
        requested = set(capabilities)
        if requested - CAPABILITIES:
            raise Invalid("unsupported DSL Host capability")
        if not requested - {"cancel", "reconcile", "messages", "verify"}:
            return  # Revoked eligibility/config cannot prevent recorded-route cleanup.
        settings = self.settings()
        if "schedule" in requested:
            self.journal.check_schema()
        if "schedule" in requested and not self.readiness.running:
            runtime_failure("dsl.host.unavailable", reason="scheduler_not_running")
            raise Invalid("DSL scheduler is not running")
        if candidate_scope is None:
            raise Invalid("new DSL work requires an explicit candidate scope")
        self.candidates.ensure_scope(candidate_scope, roster)
        for reference in roster:
            identity = (
                self.candidates.resolve(reference)
                if new_runtime_active()
                else self.candidates.check_skills(reference, skills)
            )
            if (
                identity.bot_pk
                == self.candidates.resolve(settings.group_sender_bot).bot_pk
            ):
                runtime_failure(
                    "dsl.candidate.rejected",
                    bot_id=reference,
                    reason="platform_sender_is_worker",
                )
                raise Invalid("platform observer/sender cannot be an execution worker")
        if "plan" in requested:
            for reference in settings.planner_bots:
                self.candidates.resolve(reference)
        if "group" in requested:
            if self.groups is None:
                raise Invalid("BCS shared group capability is unavailable")
            self.groups.token(self.candidates.bcs_identity(settings.group_sender_bot))

    @staticmethod
    def scope(payload):
        raw = payload.get("candidate_scope")
        if (
            type(raw) is not dict
            or set(raw) != {"kind", "bot_ids"}
            or type(raw["bot_ids"]) is not list
        ):
            raise Invalid("missing explicit Host candidate scope")
        try:
            return CandidateScope(raw["kind"], tuple(raw["bot_ids"]))
        except ValueError as error:
            raise Invalid("invalid Host candidate scope") from error

    @runtime_logged
    async def execute(self, kind, operation_id, payload, context):
        del context
        if kind != "messages":
            positive_id(payload.get("collet_id"))
        if kind == "reconcile":
            return await self.reconcile(operation_id, payload)
        if kind == "messages":
            route = payload["route"]
            limit = payload["limit"]
            stage_message_limit(limit)
            if route["provider"] == "bcs":
                if self.groups is None:
                    raise Invalid("BCS read capability is unavailable")
                return await self.groups.messages(route, limit)
            self.route(route)
            result = await self.delivery.get_session_messages(
                route["session_id"],
                limit=limit,
                bot_id=route["address"],
                lifecycle_stage="online",
            )
            return {"messages": result, "complete": len(result) < limit}
        if kind == "cancel":
            return await self.cancel(operation_id, payload)
        if kind == "verify":
            return await self.evidence.verify(payload)
        # Replay completed pure/provider results before consulting mutable discovery.
        # Unfinished reservations may only be recovered, never sent again.
        if kind in {"select", "recruit", "group", "dispatch", "plan"}:
            record = await asyncio.to_thread(
                self.journal.get, operation_id, payload["collet_id"]
            )
            if record is not None:
                if (
                    record["kind"] != kind
                    or kind != "plan"
                    and record["fingerprint"] != digest([kind, payload])
                ):
                    raise Invalid("Host operation identity/input mismatch")
                if record["result"] is not None:
                    runtime_event("dsl.host.replayed")
                    return record["result"]
                recovered = await self.reconcile(operation_id, payload)
                if recovered.get("resolved") is True:
                    return recovered["result"]
                raise Invalid("original provider operation is still unresolved")
        scope = self.scope(payload)
        bindings = payload.get("handoff_skills", [])
        if kind in {"select", "recruit", "plan"}:
            ranked = kind in {"select", "recruit"} and "delegator" in payload
            try:
                with runtime_span("dsl.host.prepare", phase="candidate_preparation"):
                    def prepare():
                        selection = scope
                        if kind == "recruit" and "target_bot" in payload:
                            target = payload["target_bot"]
                            self.candidates.ensure_scope(scope, [target])
                            selection = CandidateScope("allowlist", (target,))
                        elif ranked:
                            selection = self.candidates.ranked_scope(scope, payload)
                            if not selection.bot_ids:
                                return []
                            return self.candidates.eligible(
                                selection, payload["objective"], bindings, allow_empty=True
                            )
                        return self.candidates.eligible(
                            selection, payload["objective"], bindings
                        )

                    eligible = await asyncio.wait_for(asyncio.to_thread(prepare), timeout=30)
                    sender = await asyncio.to_thread(
                        self.candidates.resolve, self.settings().group_sender_bot
                    )
                    workers = []
                    for reference in eligible:
                        identity = await asyncio.to_thread(
                            self.candidates.resolve, reference
                        )
                        if identity.bot_pk != sender.bot_pk:
                            workers.append(reference)
                        else:
                            runtime_event(
                                "dsl.candidate.sender_excluded",
                                bot_id=reference,
                                reason="platform_sender_is_worker",
                            )
                    runtime_event(
                        "dsl.candidates.workers_ready",
                        candidate_count=len(eligible),
                        eligible_count=len(workers),
                        excluded_count=len(eligible) - len(workers),
                    )
                    eligible = workers
                    if not eligible and not ranked:
                        runtime_failure(
                            "dsl.candidates.unavailable",
                            reason="no_worker_distinct_from_sender",
                        )
                        raise Invalid(
                            "no execution worker distinct from platform sender"
                        )
            except Exception as error:
                # Only read-only preparation has run; no decision/send is reserved yet.
                raise CollaborationHostNotReady(
                    "target Bot is not eligible for recruitment"
                    if "target_bot" in payload
                    else "candidate preparation is unavailable"
                ) from error
            if kind == "recruit" and "target_bot" in payload:
                target = payload["target_bot"]
                if (
                    payload["min_participants"] != 1
                    or payload["max_participants"] != 1
                    or target not in eligible
                ):
                    raise CollaborationHostNotReady(
                        "target Bot is not eligible for recruitment"
                    )
                eligible = [target]
            elif ranked:
                if len(eligible) < payload.get("min_participants", 1):
                    runtime_event("dsl.candidates.no_match", eligible_count=len(eligible))
                    return await self._selection_receipt(
                        operation_id, kind, payload,
                        {"status": "FAILED", "confirmed": True, "reason": "no_matching_candidate"},
                    )
            else:
                # Deterministically rotate scoped candidates across independent roots.
                offset = int(digest(operation_id)[:8], 16) % len(eligible)
                eligible = eligible[offset:] + eligible[:offset]
            if kind == "plan":
                modes = payload["stage_mode"]
                data = {
                    "objective": payload["objective"],
                    "previous_results": payload["previous_results"],
                    "artifacts": await asyncio.to_thread(
                        self.evidence.prior_artifacts,
                        payload["previous_results"],
                        payload["collet_id"],
                    ),
                    "allowed_modes": [modes] if type(modes) is str else modes,
                    "allowed_bots": eligible,
                }
                return await self.decisions.decide(
                    operation_id,
                    "plan",
                    data,
                    self.settings().planner_bots,
                    collet_id=payload["collet_id"],
                )
            if kind == "select":
                candidates = payload.get("candidates")
                selected = [b for b in eligible if not candidates or b in candidates][
                    :1
                ]
            else:
                selected = eligible[: payload["max_participants"]]
                if len(selected) < payload["min_participants"]:
                    runtime_failure(
                        "dsl.candidates.unavailable",
                        reason="insufficient_eligible_bots",
                        eligible_count=len(selected),
                        required_count=payload["min_participants"],
                    )
                    raise CollaborationHostNotReady(
                        "insufficient eligible Bots for recruitment"
                    )
            if not selected:
                runtime_failure(
                    "dsl.candidates.unavailable", reason="no_eligible_frozen_candidate"
                )
                raise CollaborationHostNotReady("no eligible Bot in frozen candidates")
            runtime_event("dsl.candidates.selected", participant_count=len(selected))
            return await self._selection_receipt(
                operation_id, kind, payload, {"participants": selected}
            )
        if kind == "group":
            if self.groups is None:
                raise Invalid("BCS shared group capability is unavailable")
            await asyncio.to_thread(
                self.candidates.ensure_scope, scope, payload["participants"]
            )
            return await self.groups.create(operation_id, payload, self.settings())
        if kind != "dispatch":
            raise Invalid("unknown Host execution operation")
        handoff = payload["handoff"]
        roster = handoff["execution_context"]["roster"]
        try:
            with runtime_span(
                "dsl.host.prepare", phase="dispatch_preparation", bot_id=payload["bot"]
            ):
                await asyncio.to_thread(self.candidates.ensure_scope, scope, roster)
                if not new_runtime_active():
                    for reference in roster:
                        await asyncio.to_thread(
                            self.candidates.check_skills,
                            reference,
                            handoff["operations"],
                        )
                address = ""
                repository = False
                if not payload.get("group"):
                    identity = await asyncio.to_thread(
                        self.candidates.resolve, payload["bot"]
                    )
                    address = f"{identity.bot_id}:{identity.entity_id}"
                    repository = (
                        repository_allowed(handoff["operations"])
                        and runtime_layout_engine_for_bot(identity.bot) == "openclaw"
                    )
                instruction = payload["instruction"] + self.bridge_instruction(
                    handoff,
                    payload.get("overall_objective", handoff["task"]["objective"]),
                    repository=repository,
                )
        except Exception as error:
            raise CollaborationHostNotReady(
                "dispatch preparation is unavailable"
            ) from error
        original = deepcopy(payload)
        if not await asyncio.to_thread(
            self.journal.reserve,
            operation_id,
            "dispatch",
            original,
            collet_id=payload["collet_id"],
        ):
            record = await asyncio.to_thread(
                self.journal.get, operation_id, payload["collet_id"]
            )
            if record["result"] is not None:
                return record["result"]
            raise Invalid(
                "delivery already attempted; reconcile original provider operation"
            )
        if address:
            await asyncio.to_thread(
                self.journal.update,
                operation_id,
                payload["collet_id"],
                progress={"address": address},
            )
        if payload.get("group"):
            if self.groups is None:
                raise Invalid("BCS shared group capability is unavailable")
            result = await self.groups.dispatch(operation_id, payload, instruction)
        else:
            with runtime_span(
                "dsl.host.dispatch", bot_id=payload["bot"], provider="openapi_bot"
            ):
                sent = await self.delivery.send_message(
                    bot_id=address,
                    message=instruction,
                    message_id=operation_id,
                    metadata={
                        "lifecycle_stage": "online",
                        "product_capability": "context-collab/task-commands@1",
                        "task_id": handoff["task_id"],
                        "attempt_id": handoff["attempt_id"],
                    },
                )
            if not sent.session_id or not sent.run_id:
                raise Invalid("dispatch returned no real provider run/session")
            result = {
                "route": {
                    "provider": "openapi_bot",
                    "session_id": sent.session_id,
                    "run_id": sent.run_id,
                    "address": address,
                    "bot": payload["bot"],
                }
            }
        await asyncio.to_thread(
            self.journal.update,
            operation_id,
            payload["collet_id"],
            progress={"route": result["route"]},
        )
        await asyncio.to_thread(
            self.journal.update, operation_id, payload["collet_id"], result=result
        )
        return result

    @staticmethod
    def route(route):
        if (
            route.get("provider") != "openapi_bot"
            or not route.get("run_id")
            or not route.get("session_id")
        ):
            raise Invalid("invalid persisted provider route")

    @runtime_logged
    async def cancel(self, key, payload):
        route = payload["route"]
        if not await asyncio.to_thread(
            self.journal.reserve, key, "cancel", payload, collet_id=payload["collet_id"]
        ):
            return (await self.reconcile(key, payload)).get(
                "result", {"confirmed": False}
            )
        if route["provider"] == "bcs":
            if self.groups is None:
                raise Invalid("BCS cancellation capability unavailable")
            result = await self.groups.cancel(route, key)
            if result.get("confirmed") is True:
                await asyncio.to_thread(
                    self.journal.update, key, payload["collet_id"], result=result
                )
            return result
        self.route(route)
        await self.delivery.cancel_run(route["run_id"])
        run = await self.delivery.get_run(route["run_id"])
        confirmed = str(run.get("status", "")).upper() in {
            "CANCELLED",
            "ABORTED",
            "COMPLETED",
            "FAILED",
        }
        result = {"confirmed": confirmed}
        if confirmed:
            await asyncio.to_thread(
                self.journal.update, key, payload["collet_id"], result=result
            )
        return result

    async def _selection_receipt(self, operation_id, kind, payload, result):
        await asyncio.to_thread(
            self.journal.reserve,
            operation_id,
            kind,
            payload,
            collet_id=payload["collet_id"],
            result=result,
        )
        return (
            await asyncio.to_thread(
                self.journal.get, operation_id, payload["collet_id"]
            )
        )["result"]

    @runtime_logged
    async def reconcile(self, key, payload):
        record = await asyncio.to_thread(self.journal.get, key, payload["collet_id"])
        if record is None:
            return {"resolved": False}
        result = record["result"]
        if (
            result is None
            and record["kind"] == "dispatch"
            and record["progress"].get("route")
        ):
            result = {"route": record["progress"]["route"]}
            await asyncio.to_thread(
                self.journal.update, key, payload["collet_id"], result=result
            )
        if result is None and record["kind"] in {"select", "recruit"}:
            # Pure selections are committed atomically with their reservation.
            # An incomplete/corrupt historical receipt is not a license to guess.
            return {"resolved": False}
        if result is None and record["kind"] == "group" and self.groups is not None:
            result = await self.groups.recover(key, record)
        if result is None and record["kind"] in {"plan", "review"}:
            try:
                result = await self.decisions.recover(key, record)
            except Invalid:
                return {"resolved": False}
        if (
            result is None
            and record["kind"] == "dispatch"
            and not record["request"].get("group")
        ):
            run = await self.delivery.get_run(key)
            session = run.get("session_id")
            address = record["progress"].get("address")
            if session and address:
                result = {
                    "route": {
                        "provider": "openapi_bot",
                        "run_id": key,
                        "session_id": session,
                        "address": address,
                        "bot": record["request"]["bot"],
                    }
                }
                await asyncio.to_thread(
                    self.journal.update, key, payload["collet_id"], result=result
                )
        if (
            result is None
            and record["kind"] == "cancel"
            and record["request"]["route"]["provider"] == "openapi_bot"
        ):
            run = await self.delivery.get_run(record["request"]["route"]["run_id"])
            if str(run.get("status", "")).upper() in {
                "COMPLETED",
                "FAILED",
                "CANCELLED",
                "ABORTED",
            }:
                result = {"confirmed": True}
                await asyncio.to_thread(
                    self.journal.update, key, payload["collet_id"], result=result
                )
        if (
            result is None
            and record["kind"] == "cancel"
            and record["request"]["route"]["provider"] == "bcs"
        ):
            if self.groups is not None:
                observation = await self.groups.reconcile_cancel(
                    record["request"]["route"]
                )
                if observation.get("confirmed") is True:
                    result = observation
                    await asyncio.to_thread(
                        self.journal.update, key, payload["collet_id"], result=result
                    )
        if result is None:
            return {"resolved": False}
        return {"resolved": True, "result": result, **result}

    @staticmethod
    def bridge_instruction(handoff, overall_objective="", *, repository=False):
        grant = handoff.get("relay_grant")
        if (
            type(grant) is dict
            and type(grant.get("relay_stage")) is int
            and type(grant.get("max_relay_stages")) is int
        ):
            relay_instruction = (
                f"本棒是第 {grant['relay_stage']}/{grant['max_relay_stages']} 棒，"
                "若已达总体目标请提交 propose_finish。"
            )
            if grant["relay_stage"] == grant["max_relay_stages"]:
                relay_instruction += (
                    "本棒已到达最后一棒；不得提交 propose_next。"
                    "总体证据不足时请真实 report_error，不得伪造证据。"
                )
            relay_instruction += "\n"
        else:
            relay_instruction = ""
        if type(grant) is dict:
            relay_instruction += (
                "接力收尾顺序：先登记本 Task/attempt 的真实产物，"
                "再提交 propose_next 或 propose_finish 并确认 accepted=true，"
                "最后提交 report_final；不得颠倒顺序。"
                "propose_finish.evidence_refs 只能使用本棒服务端返回的裸 artifact_id，"
                "不得添加 artifact: 前缀、自由文本或前棒产物 ID。\n"
            )
        skill_rule = "只按宿主激活的 operation/skill_name 调用技能。"
        if repository and grant and repository_allowed(handoff["operations"]):
            skill_rule = repository_instruction(OpenClawPoolPaths()) + "\n"
        return (
            f"\n任务总体背景信息：{canonical(overall_objective)}\n"
            f"{skill_rule}任务命令和产物登记由技能协议"
            "使用宿主受信能力完成；没有宿主能力回执时不得声称上报成功。\n"
            f"{relay_instruction}"
        )
