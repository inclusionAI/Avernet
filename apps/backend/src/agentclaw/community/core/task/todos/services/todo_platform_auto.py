"""Todo-to-Product deferred collaboration handoff; no network work on creation."""

import asyncio

from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScopeBinding,
)
from ..candidate_scope import TODO_CANDIDATE_HOOK

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.options import (
    CollaborationOptions,
)
from agentclaw.community.core.task.todos.product_creation_models import (
    EnsureProductColletResult,
    TodoProductColletStatus,
    build_product_collet_content,
)
from agentclaw.community.core.task.todos.errors import TodoStateConflictError


async def ensure_platform_auto_collet(products, repository, todo):
    # The base definition establishes the Todo namespace, not an execution choice.
    # Every activation explicitly selects an installed system template afterwards.
    # The persisted mode is the creator's explicit delegation. All scheduler/manual
    # callers continue that same authorization, so their races share one receipt.
    context = ActorContext(PrincipalRef("human", todo.created_by), "todo_platform_auto")
    try:
        with actor_context_scope(context):
            profile = await products.create_product_profile(
                f"todo_platform_auto:{todo.todo_id}",
                "",
                collaboration=CollaborationOptions(
                    {
                        "kind": "dsl",
                        "language": "context-collab-dsl",
                        "language_version": 1,
                        "source": 'swarm(planner="agent", stage_mode="single")',
                    },
                    "todo",
                    {},
                ),
            )
            collet = await products.create_product_collet(
                profile.id,
                build_product_collet_content(todo=todo),
                mode="platform_auto",
                candidate_scope_binding=CandidateScopeBinding(
                    TODO_CANDIDATE_HOOK, todo.todo_id
                ),
                collaboration=CollaborationOptions(request_id=todo.todo_id),
            )
    except Exception:
        return EnsureProductColletResult(
            TodoProductColletStatus.RETRYABLE_FAILURE,
            todo,
            "product_runtime_unavailable",
        )
    try:
        bound = await asyncio.to_thread(
            repository.bind_product_collet,
            todo_id=todo.todo_id,
            product_collet_id=collet.id,
        )
    except TodoStateConflictError:
        return EnsureProductColletResult(
            TodoProductColletStatus.BINDING_CONFLICT,
            await asyncio.to_thread(repository.get_todo, todo_id=todo.todo_id),
            "product_collet_conflict",
        )
    return EnsureProductColletResult(TodoProductColletStatus.READY, bound)
