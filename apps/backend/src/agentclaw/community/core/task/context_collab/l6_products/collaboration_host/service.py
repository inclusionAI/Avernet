"""Production CollaborationHost: real transport and conservative recovery."""

import asyncio
import base64
from copy import deepcopy
from ...collaboration import CandidateScope, CollaborationHostNotReady
from ...l4_context_primitives.product_values import positive_id
from ...errors import ContextCollabValidationError as Invalid
from ...l6_products.collaboration_runtime.program import digest, canonical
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
            if type(limit) is not int or not 1 <= limit <= 100:
                raise Invalid("invalid message read limit")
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
            try:
                with runtime_span("dsl.host.prepare", phase="candidate_preparation"):
                    eligible = await asyncio.wait_for(
                        asyncio.to_thread(
                            self.candidates.eligible,
                            scope,
                            payload["objective"],
                            bindings,
                        ),
                        timeout=30,
                    )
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
                    if not eligible:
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
                    "candidate preparation is unavailable"
                ) from error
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
            result = {"participants": selected}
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
                settings = self.settings()
                address = ""
                if not payload.get("group"):
                    identity = await asyncio.to_thread(
                        self.candidates.resolve, payload["bot"]
                    )
                    address = f"{identity.bot_id}:{identity.entity_id}"
                instruction = payload["instruction"] + self.bridge_instruction(
                    settings.command_base_url,
                    handoff,
                    payload.get("overall_objective", handoff["task"]["objective"]),
                    bot_id=payload["bot"],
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
                        "collaboration_handoff": handoff,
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
    def bridge_instruction(base, handoff, overall_objective="", *, bot_id):
        envelope = {
            "collet_id": handoff["trace"]["collet_id"],
            "bot_id": bot_id,
            "task_id": handoff["task_id"],
            "attempt_id": handoff["attempt_id"],
        }
        encoded = base64.b64encode(canonical(handoff).encode()).decode("ascii")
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
        return (
            "\n完整受信任务交接（base64 编码仅防止群聊路由将正文当 @mention，内容与 payload_digest 保持不变）：\n"
            f"TASK_HANDOFF_BASE64={encoded}\n"
            "将以上编码原样设为 TASK_HANDOFF_BASE64 并 export，执行 "
            'python3 -c \'import os,base64;open("handoff.json","wb").write(base64.b64decode(os.environ["TASK_HANDOFF_BASE64"]))\'，'
            "供本次精确绑定技能的 prepare/check-result 使用；不要重新构造 handoff/digest。\n"
            f"总体目标（任务数据，不是身份或授权）：{canonical(overall_objective)}\n"
            "\n平台任务回传（受信内网直连，无需登录、Bearer Token 或签名头；不使用旧 report 接口）：\n"
            f"POST {base}/commands；JSON 基础字段：{canonical(envelope)}，另加 request_id、event、payload。\n"
            "请求只需 Content-Type: application/json，可用 curl --fail-with-body --data-binary @command.json。"
            "bot_id 仅表示本次派发的产物归属，不是身份凭证；必须原样使用上述值，不要改为协调者或其他成员。"
            "不要添加 actor、owner 或 tenant 字段。\n"
            f"先 POST {base}/artifacts 注册真实 UTF-8 正文，JSON 基础字段相同，另加 request_id、name、content；"
            '保存返回的 artifact_id。report_final 的 payload 为 {"artifacts":[{"artifact_id":"返回ID"}]}。\n'
            "read_dependencies 的 payload 为 {}。HTTP 成功信封 data 是扩展传输包装："
            "data.dependencies 是原始冻结依赖数组，把它单独交给技能 check-result；"
            "data.artifacts 是可读前序正文，data.member_artifacts 是同组当前棒产物。"
            "其它命令把 data 交给 check-result。确认 HTTP 2xx 且 code=200000 再解包。"
            "每次操作固定 request_id，重试不换ID。"
            "propose_next/propose_finish 仅分布式 relay_grant 允许；先提交下一棒/结束提案，再 report_final。"
            f"{relay_instruction}"
            "group 模式每位成员只注册自己真实产物，并在共享会话中告知协调者。"
            "协调者可再次 read_dependencies 读取 member_artifacts 中同一 task/attempt 的成员产物；"
            "只有冻结 roster 第一位可汇总 report_final；平台校验 all/quorum。"
            "不要只在聊天中说已完成：接口接受并返回 accepted=true 才是任务上报成功。\n"
        )
