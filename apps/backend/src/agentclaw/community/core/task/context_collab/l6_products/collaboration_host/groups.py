"""Real BCS shared-session delivery, with a non-executing platform sender.

The sender is a provider caller, not a recruited worker. Exact executor roster
is frozen separately; it must never be selected as a worker or report a result.
"""

import asyncio
from agentclaw.community.core.task.task_runner.client.bcs_http_adapter import (
    BcsCreateGroupRequest,
)
from ...collaboration import CollaborationHostNotReady
from ...runtime_logging import runtime_span, runtime_logged, runtime_failure
from ...errors import ContextCollabValidationError as Invalid


class HostGroups:
    def __init__(self, bcs, tokens, candidates, journal):
        self.bcs, self.tokens, self.candidates, self.journal = (
            bcs,
            tokens,
            candidates,
            journal,
        )

    @runtime_logged
    def token(self, sender):
        token = self.tokens.get_token(sender)
        if not token:
            runtime_failure(
                "dsl.group.unavailable", reason="bcs_credential_unavailable"
            )
            raise Invalid("BCS participant credential is unavailable")
        return token

    async def create(self, key, payload, settings):
        with runtime_span(
            "dsl.group.create",
            operation_id=key,
            collet_id=payload.get("collet_id"),
            provider="bcs",
        ):
            references = payload["participants"]
            try:
                with runtime_span("dsl.group.prepare", phase="group_preparation"):
                    identities = {}
                    for ref in references:
                        identities[ref] = await asyncio.to_thread(
                            self.candidates.bcs_identity, ref
                        )
                    sender = await asyncio.to_thread(
                        self.candidates.bcs_identity, settings.group_sender_bot
                    )
                    if sender in identities.values() or len(
                        set(identities.values())
                    ) != len(references):
                        runtime_failure(
                            "dsl.group.unavailable",
                            reason="invalid_group_worker_identities",
                            participant_count=len(references),
                        )
                        raise Invalid(
                            "group requires unique workers distinct from the platform sender"
                        )
                    token = await asyncio.to_thread(self.token, sender)
            except Exception as error:
                raise CollaborationHostNotReady(
                    "group preparation is unavailable"
                ) from error
            if not await asyncio.to_thread(
                self.journal.reserve,
                key,
                "group",
                payload,
                collet_id=payload["collet_id"],
            ):
                record = await asyncio.to_thread(
                    self.journal.get, key, payload["collet_id"]
                )
                if record["result"] is not None:
                    return record["result"]
                raise Invalid(
                    "group creation outcome unknown; reconcile original operation"
                )
            await asyncio.to_thread(
                self.journal.update,
                key,
                payload["collet_id"],
                progress={"identities": identities, "sender": sender},
            )
            with runtime_span("dsl.group.provider_create"):
                created = await self.bcs.create_group(
                    BcsCreateGroupRequest(
                        driver_bot=identities[references[0]],
                        originator=sender,
                        participants=[{"bot_uuid": sender, "role": "observer"}]
                        + [
                            {
                                "bot_uuid": identity,
                                "role": "driver" if index == 0 else "consultant",
                            }
                            for index, identity in enumerate(identities.values())
                        ],
                        routing_policy={
                            "default_bot_final_delivery": "inject_observers"
                        },
                        group_strategy="chat",
                        caller_bot_token=token,
                        visibility="private",
                        idempotency_key=key,
                        context="平台 DSL 任务共享会话。平台发送者仅投递，不执行或上报任务。由任务指定的执行协调者汇总。",
                    )
                )
            # Record each returned identity before a possible later operation fails.
            await asyncio.to_thread(
                self.journal.update,
                key,
                payload["collet_id"],
                progress={
                    "group_id": created.group_id,
                    **(
                        {"session_id": created.session_id} if created.session_id else {}
                    ),
                },
            )
            session_id = created.session_id
            if not session_id:
                session_id = await self.bcs.create_session(
                    created.group_id, idempotency_key=key + ":session"
                )
            if not session_id:
                raise Invalid("BCS did not return an actual shared session")
            await asyncio.to_thread(
                self.journal.update,
                key,
                payload["collet_id"],
                progress={"session_id": session_id},
            )
            await self.check_members(
                created.group_id, set(identities.values()) | {sender}
            )
            result = {
                "group_id": created.group_id,
                "session_id": session_id,
                "participants": references,
                "identities": identities,
                "sender": sender,
                "provider": "bcs",
            }
            await asyncio.to_thread(
                self.journal.update, key, payload["collet_id"], result=result
            )
            return result

    @runtime_logged
    async def recover(self, key, record):
        """Read back known provider IDs; recovery never creates another group/session."""
        progress = record["progress"]
        required = {"identities", "sender", "group_id", "session_id"}
        if not required <= set(progress):
            return None
        # Both IDs are persisted only from create_group/create_session responses,
        # never from model replies. Read back membership; do not recreate either.
        await self.check_members(
            progress["group_id"],
            set(progress["identities"].values()) | {progress["sender"]},
        )
        result = {
            "provider": "bcs",
            "group_id": progress["group_id"],
            "session_id": progress["session_id"],
            "identities": progress["identities"],
            "sender": progress["sender"],
            "participants": record["request"]["participants"],
        }
        await asyncio.to_thread(
            self.journal.update, key, record["collet_id"], result=result
        )
        return result

    @runtime_logged
    async def check_members(self, group_id, expected):
        group = await self.bcs.get_group(group_id)
        members = group.get("participants")
        if (
            type(members) is not list
            or len(members) != len(expected)
            or {m.get("bot_uuid") for m in members if type(m) is dict} != expected
        ):
            raise Invalid(
                "BCS group membership differs from frozen workers and platform sender"
            )

    async def dispatch(self, key, payload, instruction):
        with runtime_span(
            "dsl.group.dispatch",
            operation_id=key,
            collet_id=payload.get("collet_id"),
            bot_id=payload.get("bot"),
            provider="bcs",
        ):
            group, bot = payload["group"], payload["bot"]
            target = group["identities"][bot]
            token = await asyncio.to_thread(self.token, group["sender"])
            await self.check_members(
                group["group_id"], set(group["identities"].values()) | {group["sender"]}
            )
            # One targeted SEND per member. Other members receive context injections,
            # not N duplicate broadcast runs. No arbitrary bot names from task text.
            response = await self.bcs.send_session_chat(
                group["session_id"],
                message=f"@{target} \n" + instruction.replace("@", "＠"),
                caller_bearer=token,
                idempotency_key=key,
            )
            if response.get("session_id") != group["session_id"]:
                raise Invalid("BCS member delivery session differs from original group")
            queue = response.get("queue_admission")
            if type(queue) is dict and type(queue.get("message_id")) is str:
                matches = [
                    d
                    for d in queue.get("deliveries", [])
                    if type(d) is dict
                    and d.get("target_bot_id") == target
                    and d.get("kind") == "send"
                    and d.get("status")
                    in {"queued", "dispatching", "running", "completed"}
                ]
                if len(matches) != 1 or not matches[0].get("delivery_id"):
                    raise Invalid(
                        "BCS has not admitted the exact managed member delivery"
                    )
                return {
                    "route": {
                        "provider": "bcs",
                        "session_id": group["session_id"],
                        "group_id": group["group_id"],
                        "bot": bot,
                        "sender": group["sender"],
                        "target": target,
                        "message_id": queue["message_id"],
                        "delivery_id": matches[0]["delivery_id"],
                        "operation_id": key,
                    }
                }
            delivered = response.get("delivery_results")
            if (
                response.get("session_id") != group["session_id"]
                or type(delivered) is not list
                or not any(
                    d.get("bot_uuid") == target
                    and d.get("success") is True
                    and d.get("delivery_type") == "send"
                    for d in delivered
                    if type(d) is dict
                )
            ):
                raise Invalid("BCS has not confirmed targeted member delivery")
            return {
                "route": {
                    "provider": "bcs",
                    "session_id": group["session_id"],
                    "group_id": group["group_id"],
                    "bot": bot,
                    "sender": group["sender"],
                    "operation_id": key,
                    "delivery": response,
                }
            }

    @runtime_logged
    async def messages(self, route, limit):
        token = await asyncio.to_thread(self.token, route["sender"])
        messages = await self.bcs.get_session_messages(
            route["session_id"], limit=limit, caller_bearer=token
        )
        return {"messages": messages, "complete": len(messages) < limit}

    @runtime_logged
    async def cancel(self, route, key):
        token = await asyncio.to_thread(self.token, route["sender"])
        if route.get("message_id") and route.get("delivery_id"):
            await self.bcs.cancel_message_delivery(
                route["session_id"],
                message_id=route["message_id"],
                delivery_id=route["delivery_id"],
                caller_bearer=token,
            )
            return await self.reconcile_cancel(route)
        # Older unmanaged BCS has no durable cancellation control. A stop message
        # is NOT termination evidence; retain CANCEL_PENDING, never fake success.
        await self.bcs.send_session_chat(
            route["session_id"],
            message="@all 本 task/attempt 已被平台撤销。停止执行，不再上报，不自行重派发。",
            caller_bearer=token,
            idempotency_key=key,
        )
        return {"confirmed": False}

    @runtime_logged
    async def reconcile_cancel(self, route):
        if not route.get("message_id") or not route.get("delivery_id"):
            return {"confirmed": False}
        token = await asyncio.to_thread(self.token, route["sender"])
        rows = await self.bcs.query_message_deliveries(
            route["session_id"], message_ids=[route["message_id"]], caller_bearer=token
        )
        matched = [
            d
            for d in rows
            if d.get("message_id") == route["message_id"]
            and d.get("delivery_id") == route["delivery_id"]
            and d.get("target_bot_id") == route["target"]
            and d.get("kind") == "send"
        ]
        return {
            "confirmed": len(matched) == 1
            and matched[0].get("status")
            in {"completed", "failed", "cancelled", "expired", "rejected_capacity"}
        }
