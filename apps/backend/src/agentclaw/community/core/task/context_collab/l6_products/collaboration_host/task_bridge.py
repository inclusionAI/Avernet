"""Trusted-network task bridge with member attribution, not authentication."""

import asyncio
from copy import deepcopy
from agentclaw.community.core.errors import Forbidden
from ...runtime_logging import runtime_logged
from ...errors import (
    ContextCollabVersionConflict as Conflict,
    ContextCollabValidationError as Invalid,
)
from ...g1_secure_govern.actor_context import ActorContext, actor_context_scope
from ...l2_agent_network.network_refs import PrincipalRef
from ...l6_products.collaboration_runtime.commands import _active
from ...l4_context_primitives.product_values import positive_id
from .evidence import HostEvidence, read_prior_artifacts


def _stage_view(state, stage_id):
    stage = next(
        (value for value in state.stages if value["id"] == stage_id),
        None,
    )
    if stage is None:
        raise Invalid("task context refers to an unknown Stage rollout")
    return deepcopy(stage)


def _rollout_view(state, rollout_id):
    rollout = next(
        (value for value in state.rollouts if value["id"] == rollout_id),
        None,
    )
    if rollout is None:
        raise Invalid("task context refers to an unknown Collet rollout")
    return deepcopy(rollout)


def _task_context(state, stage, dispatch, dependencies):
    rollout = _rollout_view(state, stage["rollout_id"])
    root = _rollout_view(state, dispatch["payload"]["trace"]["root_rollout_id"])
    return {
        "handoff": deepcopy(dispatch["payload"]),
        "stage_rollout": deepcopy(stage),
        "predecessor_stage_rollouts": [
            _stage_view(state, value["stage_rollout_id"]) for value in dependencies
        ],
        "collet_rollout": rollout,
        "root_collet_rollout": root,
    }


class TaskBridge:
    def __init__(self, runtime, journal):
        self.runtime, self.journal = runtime, journal

    @runtime_logged
    async def invoke(self, command):
        bot_id = command["bot_id"]
        if type(bot_id) is not str or not bot_id.strip() or len(bot_id) > 256:
            raise Invalid("task bridge requires a bounded bot_id")
        # This is deliberate deployment-network delegation, not authenticated
        # caller identity. Never borrow the Collet owner or accept tenant claims.
        ingress = ActorContext(
            PrincipalRef("system", "dsl-task-ingress"), "dsl_task_ingress"
        )
        collet_id = command.get("collet_id")
        if collet_id is None:
            collet_id = await asyncio.to_thread(
                self.runtime.storage.locate_task,
                command["task_id"],
                command["attempt_id"],
            )
        else:
            positive_id(collet_id)
        state = await asyncio.to_thread(self.runtime.storage.read, collet_id, ingress)
        dispatch = state.dispatches.get(command["attempt_id"])
        if dispatch is None or dispatch["task_id"] != command["task_id"]:
            raise Invalid("unknown task/attempt")
        if bot_id not in dispatch["members"]:
            raise Forbidden("bot_id is not an assigned task member")
        actor = ActorContext(PrincipalRef("bot", bot_id), "dsl_task_ingress")
        task, dispatch, stage, active = _active(
            state, command["task_id"], command["attempt_id"], actor
        )
        kind = command["kind"]
        if kind == "artifact":
            if not active or task["status"] != "RUNNING":
                raise Conflict("artifact upload requires an active task attempt")
            return await asyncio.to_thread(
                self.journal.put_artifact,
                collet_id,
                command["task_id"],
                command["attempt_id"],
                bot_id,
                command["request_id"],
                command["name"],
                command["content"],
            )
        with actor_context_scope(actor):
            result = await self.runtime.task_command(
                collet_id,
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
                    collet_id,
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
                    read_prior_artifacts, self.journal, result, collet_id
                ),
                "task_context": _task_context(state, stage, dispatch, result),
            }
        # The pump owns further work, not this HTTP response. Never hold the Bot
        # command connection open for the next planner, worker or verifier.
        return result
