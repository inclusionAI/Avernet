"""Todo-owned candidate hook: translate a trusted Todo binding into eligible Bots."""

from collections import Counter

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ProductActivationCancelledError,
)
from agentclaw.community.core.task.context_collab.collaboration import CandidateScope
from agentclaw.community.core.task.context_collab.runtime_logging import (
    runtime_span,
    runtime_event,
    runtime_failure,
)
from agentclaw.community.utils.env_utils import get_current_env
from .bot_scope import todo_bot_in_scope
from .models import TodoMode, TodoStatus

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
        with runtime_span("todo.candidates.resolve", todo_id=reference):
            # The reference comes from the server-side binding, not a Profile name,
            # task-body convention, browser Space or assistant-generated parameters.
            todo = self.todos.get_todo(todo_id=reference)
            if todo.status is TodoStatus.CANCELLED:
                raise ProductActivationCancelledError(
                    "Todo is cancelled; refusing to activate or dispatch "
                    "its collaboration runtime"
                )
            if (
                todo.mode != TodoMode.PLATFORM_AUTO
                or initiator_type != "human"
                or todo.created_by != initiator_id
            ):
                raise Invalid(
                    "candidate hook requires the original delegated Todo creator"
                )
            with runtime_span("todo.candidates.space_access"):
                space, _ = self.access.require_space_member(
                    space_id=todo.space_id,
                    user_id=todo.created_by,
                    env=get_current_env(),
                )
            eligible, seen, page, fetched = [], set(), 1, 0
            rejected = Counter()
            while True:
                with runtime_span("todo.candidates.list"):
                    total, rows = self.bots.list_by_conditions(
                        space_id=str(todo.space_id),
                        status="ACTIVE",
                        page=page,
                        page_size=200,
                    )
                if not rows and fetched < total:
                    runtime_failure(
                        "todo.candidates.unavailable",
                        reason="incomplete_candidate_listing",
                    )
                    raise Invalid("incomplete Todo Bot candidate listing")
                for row in rows:
                    if row["id"] in seen:
                        runtime_failure(
                            "todo.candidates.unavailable",
                            reason="unstable_candidate_listing",
                        )
                        raise Invalid("unstable Todo Bot candidate listing")
                    seen.add(row["id"])
                    bot_id, owner_id = row["bot_id"], row.get("owner_id")
                    if not todo_bot_in_scope(
                        bot=row, space=space, actor_id=todo.created_by
                    ):
                        rejected["bot_outside_todo_scope"] += 1
                        continue
                    if not isinstance(owner_id, str) or not owner_id.strip():
                        rejected["bot_owner_unavailable"] += 1
                        continue
                    # Dispatch uses bare Bot IDs: ambiguity anywhere in the current
                    # tenant/env must not route to another owner or another Space.
                    live = self.bots.list_live_by_bot_id(bot_id)
                    if len(live) != 1 or live[0]["id"] != row["id"]:
                        rejected["bot_id_ambiguous_or_unavailable"] += 1
                        continue
                    if (
                        str(live[0].get("space_id")) != str(todo.space_id)
                        or live[0].get("status") != "ACTIVE"
                    ):
                        rejected["bot_no_longer_eligible"] += 1
                        continue
                    eligible.append(bot_id)
                fetched += len(rows)
                if fetched >= total:
                    break
                page += 1
            # Empty is an intentional deny-all, never the public pool. Runtime/skill
            # readiness is still checked by the Host for each actual recipient.
            scope = CandidateScope("allowlist", tuple(sorted(set(eligible))))
            for reason, count in sorted(rejected.items()):
                runtime_event(
                    "todo.candidates.excluded", reason=reason, rejected_count=count
                )
            runtime_event(
                "todo.candidates.summary",
                candidate_count=fetched,
                eligible_count=len(scope.bot_ids),
                rejected_count=sum(rejected.values()),
            )
            return scope
