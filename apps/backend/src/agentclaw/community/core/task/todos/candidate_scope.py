"""Todo-owned candidate hook: translate a trusted Todo binding into eligible Bots."""

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.collaboration import CandidateScope
from agentclaw.community.utils.env_utils import get_current_env
from .bot_scope import todo_bot_in_scope
from .models import TodoMode

TODO_CANDIDATE_HOOK = "todo_available_bots"


class TodoCandidateScopeHook:
    def __init__(
        self,
        todos: TodoRepositoryProtocol,
        bots: BotRepository,
        access: SpaceAccessServiceProtocol,
    ):
        self.todos, self.bots, self.access = todos, bots, access

    def resolve(
        self, reference: str, *, initiator_type: str, initiator_id: str
    ) -> CandidateScope:
        # The reference comes from the server-side binding, not a Profile name,
        # task-body convention, browser Space or assistant-generated parameters.
        todo = self.todos.get_todo(todo_id=reference)
        if (
            todo.mode != TodoMode.PLATFORM_AUTO
            or initiator_type != "human"
            or todo.created_by != initiator_id
        ):
            raise Invalid("candidate hook requires the original delegated Todo creator")
        space, _ = self.access.require_space_member(
            space_id=todo.space_id, user_id=todo.created_by, env=get_current_env()
        )
        eligible, seen, page, fetched = [], set(), 1, 0
        while True:
            total, rows = self.bots.list_by_conditions(
                space_id=str(todo.space_id), status="ACTIVE", page=page, page_size=200
            )
            if not rows and fetched < total:
                raise Invalid("incomplete Todo Bot candidate listing")
            for row in rows:
                if row["id"] in seen:
                    raise Invalid("unstable Todo Bot candidate listing")
                seen.add(row["id"])
                bot_id, owner_id = row["bot_id"], row.get("owner_id")
                if not todo_bot_in_scope(
                    bot=row, space=space, actor_id=todo.created_by
                ):
                    continue
                if not isinstance(owner_id, str) or not owner_id.strip():
                    continue
                # Dispatch uses bare Bot IDs: ambiguity anywhere in the current
                # tenant/env must not route to another owner or another Space.
                live = self.bots.list_live_by_bot_id(bot_id)
                if len(live) != 1 or live[0]["id"] != row["id"]:
                    continue
                if (
                    str(live[0].get("space_id")) != str(todo.space_id)
                    or live[0].get("status") != "ACTIVE"
                ):
                    continue
                eligible.append(bot_id)
            fetched += len(rows)
            if fetched >= total:
                break
            page += 1
        # Empty is an intentional deny-all, never the public pool. Runtime/skill
        # readiness is still checked by the Host for each actual recipient.
        return CandidateScope("allowlist", tuple(sorted(set(eligible))))
