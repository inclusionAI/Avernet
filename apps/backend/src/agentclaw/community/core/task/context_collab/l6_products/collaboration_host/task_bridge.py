"""Bot-only internal task bridge; no trust in body identity or artifact claims."""

import asyncio
from agentclaw.community.core.errors import Forbidden
from ...errors import (
    ContextCollabVersionConflict as Conflict,
    ContextCollabValidationError as Invalid,
)
from ...g1_secure_govern.actor_context import ActorContext, actor_context_scope
from ...l2_agent_network.network_refs import PrincipalRef
from ...l6_products.collaboration_runtime.commands import _active
from ...l4_context_primitives.product_values import positive_id
from .evidence import HostEvidence, read_prior_artifacts


class TaskBridge:
    def __init__(self, runtime, candidates, journal):
        self.runtime, self.candidates, self.journal = runtime, candidates, journal

    async def invoke(self, bot_uuid, owner_id, command):
        positive_id(command["collet_id"])
        # Read with the verified Bot principal, NOT its owner. Membership matching
        # below resolves aliases only through authoritative stable Bot identity.
        actor = ActorContext(PrincipalRef("bot", bot_uuid), "dsl_bot_bridge")
        state = await asyncio.to_thread(
            self.runtime.storage.read, command["collet_id"], actor
        )
        dispatch = state.dispatches.get(command["attempt_id"])
        if dispatch is None or dispatch["task_id"] != command["task_id"]:
            raise Invalid("unknown task/attempt")
        matches = []
        for reference in dispatch["members"]:
            identity = await asyncio.to_thread(self.candidates.resolve, reference)
            # Never strip an opaque signed UUID. Compare exact registered BCS
            # identity (or the exact bare product ID) AND the signed current owner.
            registered = await asyncio.to_thread(
                self.candidates.bcs_identity, reference
            )
            if (
                bot_uuid in {identity.bot_id, registered}
                and owner_id == identity.current_owner_id
            ):
                matches.append(reference)
        if len(matches) != 1:
            raise Forbidden("authenticated Bot is not the assigned task member")
        actor = ActorContext(PrincipalRef("bot", matches[0]), "dsl_bot_bridge")
        task, _, _, active = _active(
            state, command["task_id"], command["attempt_id"], actor
        )
        kind = command["kind"]
        if kind == "artifact":
            if not active or task["status"] != "RUNNING":
                raise Conflict("artifact upload requires an active task attempt")
            return await asyncio.to_thread(
                self.journal.put_artifact,
                command["collet_id"],
                command["task_id"],
                command["attempt_id"],
                matches[0],
                command["request_id"],
                command["name"],
                command["content"],
            )
        with actor_context_scope(actor):
            result = await self.runtime.task_command(
                command["collet_id"],
                command["request_id"],
                command["task_id"],
                command["attempt_id"],
                command["event"],
                command["payload"],
            )
        if command["event"] == "read_dependencies":
            if type(result) is not list:
                return result
            member_artifacts = []
            if task["spec"]["stage_mode"] == "group":
                member_artifacts = await asyncio.to_thread(
                    self.journal.task_artifacts,
                    command["collet_id"],
                    command["task_id"],
                    command["attempt_id"],
                )
                if any(
                    a["creator_bot"] not in dispatch["members"]
                    for a in member_artifacts
                ):
                    raise Invalid("group artifact creator is outside the frozen roster")
                HostEvidence.bounded(member_artifacts)
            return {
                "member_artifacts": member_artifacts,
                "dependencies": result,
                "artifacts": await asyncio.to_thread(
                    read_prior_artifacts, self.journal, result, command["collet_id"]
                ),
            }
        # The pump owns further work, not this HTTP response. Never hold the Bot
        # command connection open for the next planner, worker or verifier.
        return result
