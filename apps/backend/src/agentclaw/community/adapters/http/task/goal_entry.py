"""Resolve and verify internal Task Entry calls on network-admitted /api/v1 ingress."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace

from fastapi import HTTPException, Request

from agentclaw.community.api.expert_chat_service import ExpertChatServiceProtocol
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabNotFoundError,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_scope import (
    TASK_BUSINESS_CANDIDATE_HOOK,
)
from agentclaw.community.core.task.domain.errors import TaskStateError
from agentclaw.community.core.task.domain.identity import parse_scoped_bot_identity
from agentclaw.community.core.task.domain.models import TaskSourceType
from agentclaw.community.core.task.domain.requests import TaskInfoRequest
from agentclaw.community.core.task.task_center import collab_entry
from agentclaw.community.core.task.task_center.collab_sync import CollaborationSync
from agentclaw.community.core.task.task_context.collab_projection import MODE, owns


def formal(key):
    # Reserve only Entry's generated UUID namespace, not arbitrary ordinary "goal-*" IDs.
    return (
        isinstance(key, str)
        and re.fullmatch(
            r"goal-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
            key,
        )
        is not None
    )


def _parse_bot_identity(bot_uuid: str | None) -> tuple[str, str]:
    parsed = parse_scoped_bot_identity(bot_uuid or "")
    if parsed is None:
        raise HTTPException(403, "Entry identity mismatch")
    return parsed


async def verify_session(request, sync, entry):
    bot_id, owner_id = _parse_bot_identity(entry.owner_bot_id)
    sid = entry.execution_config.get("main_session_id")
    visitor = entry.owner_user_id
    if not isinstance(sid, str) or not re.fullmatch(
        r"agent:[^:\s]+:session:[^:\s]+:user:" + re.escape(visitor), sid
    ):
        raise HTTPException(403, "Entry session mismatch")
    if visitor == owner_id:
        runtime = await sync.bot.get_session_runtime_status(
            sid, bot_id=entry.owner_bot_id
        )
        valid = runtime.found is True and runtime.session_id == sid
    else:
        chat = request.app.state.injector.get(ExpertChatServiceProtocol)
        session = await chat.get_owned_chat_session(
            user_id=visitor,
            bot_id=bot_id,
            owner_id=owner_id,
            session_key=sid,
        )
        valid = session.get("id") == sid
    if not valid:
        raise HTTPException(403, "Entry session not owned")
    return entry.owner_bot_id


async def register_goal_entry(request, entry):
    config = entry.execution_config
    key = config.get("request_id")
    if (
        entry.source_type != TaskSourceType.BOT
        or config.get("task_type") != "dynamic"
        or not formal(key)
        or ("task_id" in config and not isinstance(config["task_id"], str))
    ):
        raise TaskStateError("expected dynamic Bot Goal and stable goal- request_id")
    sync = request.app.state.injector.get(CollaborationSync)
    bot = await verify_session(request, sync, entry)
    if config.get("task_id"):
        graph = await asyncio.to_thread(
            sync.graph.query_task_dashboard, config["task_id"]
        )
        original = owner_entry(graph)
        if (
            original.owner_bot_id != bot
            or original.owner_user_id != entry.owner_user_id
            or original.execution_config["main_session_id"] != config["main_session_id"]
            or original.task_spec.goal.objective != entry.task_spec.goal.objective
        ):
            raise HTTPException(403, "Goal does not belong to this session")
        # Later delegations may change the remaining work, not the original acceptance contract.
        entry = replace(entry, task_spec=original.task_spec)
    submission = collab_entry._submission(sync.storage, entry, key, bot)
    return await collab_entry._register(sync, submission)


async def create_registered(request, service, body, options, binding):
    if not binding or body.profile_id is not None:
        raise TaskStateError(
            "formal execution requires a scoped initiator and explicit mode"
        )
    if (
        body.collaboration.mode == "CollabModeHandOff"
        and body.candidate_scope_hook != TASK_BUSINESS_CANDIDATE_HOOK
    ):
        raise TaskStateError(
            "formal HandOff requires the registered business candidate policy"
        )
    _parse_bot_identity(body.initiator_bot_uuid)
    sync = request.app.state.injector.get(CollaborationSync)
    return await collab_entry._create_registered(
        sync,
        body.initiator_bot_uuid,
        service,
        body.content,
        options,
        binding["candidate_scope_binding"],
    )


def owner_entry(graph):
    if not owns(graph):
        raise TaskStateError("not a context collaboration Goal")
    props = graph.extend_props
    root = next(n for n in graph.tasks if n.node_id == graph.task_id)
    return TaskInfoRequest(
        root.task_spec,
        TaskSourceType.BOT,
        props["owner_user_id"],
        props["owner_bot_id"],
        dict(props["execution_config"], task_id=graph.task_id),
    )


async def control(request, graph, *, stopping=False):
    if not owns(graph):
        if request.query_params.get("orchestration_mode") == MODE:
            raise TaskStateError("cannot control a historical task from Entry")
        return None
    sync = request.app.state.injector.get(CollaborationSync)
    entry = owner_entry(graph)
    config = entry.execution_config
    q = request.query_params
    if stopping and not q.get("main_session_id"):
        # The existing panel stops the current Goal, not a specific execution attempt.
        from agentclaw.community.adapters.http.auth.dependencies import get_current_user
        from agentclaw.community.plugin_api.auth import AuthPlugin

        user = await get_current_user(
            request, request.app.state.injector.get(AuthPlugin)
        )
        if user.staffId != entry.owner_user_id:
            raise HTTPException(403, "not the Goal owner")
        config.update(
            {k: graph.extend_props.get(k) for k in ("collet_id", "collet_revision")}
        )
        if config["collet_id"] is None:
            config["owner_stop_round"] = graph.extend_props.get("collab_round", 1)
        return entry
    if q.get("main_session_id") != config["main_session_id"]:
        raise HTTPException(403, "not the original session")
    await verify_session(request, sync, entry)
    if stopping and formal(q.get("request_id")):
        config["request_id"] = q["request_id"]
    else:
        for name in ("collet_id", "collet_revision"):
            if not re.fullmatch(r"[1-9][0-9]{0,18}", q.get(name, "")):
                raise TaskStateError("missing or invalid execution version")
            config[name] = int(q[name])
    config["user_replied"] = q.get("user_replied") == "true"
    return entry


def _bound_task_id(storage, cid: int) -> str | None:
    with storage.transaction() as session:
        bound = collab_entry.bindings(storage, session).filter_by(collet_id=cid).one_or_none()
        return bound.task_id if bound is not None else None


async def authorize_product_access(
    request: Request,
    *,
    collet_id: int | None = None,
    rollout_id: int | None = None,
    stage_rollout_id: int | None = None,
) -> None:
    injector = getattr(getattr(request.app, "state", None), "injector", None)
    if injector is None or not injector.binder.has_explicit_binding_for(CollaborationSync):
        return
    sync = injector.get(CollaborationSync)
    cid = collet_id
    if cid is None:
        kind, identity = (
            ("rollout", rollout_id) if rollout_id is not None else ("stage", stage_rollout_id)
        )
        try:
            cid = await asyncio.to_thread(sync.storage.locate, kind, identity)
        except ContextCollabNotFoundError:
            return
    task_id = await asyncio.to_thread(_bound_task_id, sync.storage, cid)
    if task_id is None:
        return
    entry = owner_entry(await asyncio.to_thread(sync.graph.query_task_dashboard, task_id))
    actor = current_actor_context()
    if actor.source == "api" and actor.actor.principal_type == "human":
        if actor.actor.principal_id != entry.owner_user_id:
            raise HTTPException(403, "not the Goal owner")
        return
    if request.query_params.get("main_session_id") != entry.execution_config["main_session_id"]:
        raise HTTPException(403, "not the original session")
    await verify_session(request, sync, entry)
