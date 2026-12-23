"""Product-side Bot-team review notifications for manual review waits."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime
import json
from typing import Any
from urllib.parse import quote

from injector import inject

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todo_bot_team_review_notifications import (
    TodoBotTeamReviewNotificationRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.domain.identity import compose_bot_identity
from agentclaw.community.core.task.task_discovery.frontend_url import (
    ConfigFrontendUrlProvider,
)
from agentclaw.community.core.task.task_runner.client.ports import OpenApiBotPort
from agentclaw.community.core.task.todos.bot_team_models import (
    BotTeamRevisionRecord,
)
from agentclaw.community.core.task.todos.bot_team_review_notification_models import (
    build_bot_team_review_notification_id,
)
from agentclaw.community.core.task.todos.bot_team_review_notify_protocol import (
    TodoBotTeamReviewNotifyServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_service_protocol import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_scope import (
    require_todo_bot_owner_id,
    resolve_todo_bot,
)
from agentclaw.community.core.task.todos.models import TodoMode, TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
    parse_product_rollouts,
)
from agentclaw.community.log import get_logger

_NOTIFY_STATUSES = (TodoStatus.IN_PROGRESS, TodoStatus.PENDING_ACTION)
_LOG_PREFIX = "[todo][bot-team-review-notify]"


@dataclass(frozen=True)
class _NotifyOutcome:
    candidate: bool = False
    sent: bool = False
    reason: str | None = None


class UnavailableTodoBotTeamReviewNotifyService(TodoBotTeamReviewNotifyServiceProtocol):
    """Fail-closed no-op used when no Bot transport is configured."""

    def __init__(self, reason: str = "OpenApiBotPort is not configured") -> None:
        self._reason = reason

    async def execute_once(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> dict[str, int | list[str]]:
        return {
            "inspected": 0,
            "candidates": 0,
            "sent": 0,
            "skipped": 0,
            "failed": 0,
            "failures": [],
            "reason": self._reason,
        }


class TodoBotTeamReviewNotifyService(TodoBotTeamReviewNotifyServiceProtocol):
    """Notify one configured Space Bot when a Bot-team node waits for review."""

    @inject
    def __init__(
        self,
        *,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        bot_teams: TodoBotTeamServiceProtocol,
        spaces: SpaceAccessServiceProtocol,
        bots: BotRepository,
        frontend_url: ConfigFrontendUrlProvider,
        bot_port: OpenApiBotPort,
        notifications: TodoBotTeamReviewNotificationRepositoryProtocol,
    ) -> None:
        self._todos = todos
        self._product_profiles = product_profiles
        self._bot_teams = bot_teams
        self._spaces = spaces
        self._bots = bots
        self._frontend_url = frontend_url
        self._bot_port = bot_port
        self._notifications = notifications
        self._logger = get_logger()

    async def execute_once(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> dict[str, int | list[str]]:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if batch_size < 1:
            raise ValueError("batch_size must be positive")

        inspected = 0
        candidates = 0
        sent = 0
        skipped = 0
        failed = 0
        failures: list[str] = []
        excluded_todo_ids: list[str] = []

        while True:
            todos = await asyncio.to_thread(
                self._todos.list_product_todos_by_statuses,
                statuses=_NOTIFY_STATUSES,
                limit=batch_size,
                excluded_todo_ids=tuple(excluded_todo_ids),
            )
            if not todos:
                break
            for todo in todos:
                excluded_todo_ids.append(todo.todo_id)
                inspected += 1
                try:
                    outcome = await self._notify_todo(todo, now=now)
                except Exception as exc:  # noqa: BLE001 - isolate one Todo
                    failed += 1
                    failures.append(todo.todo_id)
                    self._logger.warning(
                        "%s todo failed todo_id=%s error_type=%s",
                        _LOG_PREFIX,
                        todo.todo_id,
                        type(exc).__name__,
                    )
                    continue
                if not outcome.candidate:
                    skipped += 1
                    continue
                candidates += 1
                if outcome.sent:
                    sent += 1
                else:
                    failed += 1
                    failures.append(todo.todo_id)

        return {
            "inspected": inspected,
            "candidates": candidates,
            "sent": sent,
            "skipped": skipped,
            "failed": failed,
            "failures": failures,
        }

    async def _notify_todo(
        self,
        todo: TodoRecord,
        *,
        now: datetime,
    ) -> _NotifyOutcome:
        if (
            todo.mode is not TodoMode.MANUAL
            or todo.product_collet_id is None
            or not todo.template_id
            or not todo.template_version_id
        ):
            return _NotifyOutcome()

        revision = await asyncio.to_thread(
            self._bot_teams.get_pinned_bot_team_revision,
            bot_team_id=todo.template_id,
            bot_team_revision_id=todo.template_version_id,
        )
        runtime = await self._query_runtime(todo)
        matches = [
            (node, stage)
            for node in revision.nodes
            if node.approval_required and node.review_notify_bot_id
            for stage in runtime.current.stages
            if stage.name == node.code and stage.status is StatusEnum.RUN_FINISHED
        ]
        if not matches:
            return _NotifyOutcome()
        node, stage = matches[0]

        todo = await self._project_todo_source(todo)
        review_bot_id = (node.review_notify_bot_id or "").strip()
        if not review_bot_id:
            return _NotifyOutcome()
        actor_id = todo.owner_id or todo.created_by
        space = await asyncio.to_thread(
            self._spaces.require_space,
            space_id=todo.space_id,
        )
        review_bot = await asyncio.to_thread(
            resolve_todo_bot,
            bot_repository=self._bots,
            space=space,
            actor_id=actor_id,
            bot_id=review_bot_id,
        )
        owner_id = require_todo_bot_owner_id(review_bot)
        event = _event(
            todo=todo,
            revision=revision,
            stage_code=node.code,
            stage_name=node.name,
            stage=stage,
            rollout_revision=runtime.revision,
            review_bot_id=review_bot_id,
            owner_id=owner_id,
            review_url=_review_url(todo.todo_id, self._frontend_url.get()),
            triggered_at=now,
        )
        message_id = build_bot_team_review_notification_id(
            todo_id=todo.todo_id,
            stage_rollout_id=stage.stage_rollout_id,
            review_bot_id=review_bot_id,
        )
        claim = await asyncio.to_thread(
            self._notifications.claim_notification,
            message_id,
            todo.todo_id,
            stage.stage_rollout_id,
            review_bot_id,
            now,
        )
        if not claim.claimed:
            return _NotifyOutcome(candidate=False, reason="notification_state_sent")
        try:
            result = await self._bot_port.send_message(
                bot_id=compose_bot_identity(review_bot_id, owner_id),
                message=json.dumps(event, ensure_ascii=False, sort_keys=True),
                metadata={
                    # Match the Product Stage dispatch envelope. BaaS renders the
                    # sender identity in the Bot session and still starts the run.
                    "sender_options": {"from": owner_id},
                    "lifecycle_stage": "online",
                    "bot_team_review_required": {
                        "message_id": message_id,
                        "todo_id": todo.todo_id,
                        "bot_team_id": revision.bot_team_id,
                        "bot_team_revision_id": revision.bot_team_revision_id,
                        "stage_code": node.code,
                        "stage_rollout_id": stage.stage_rollout_id,
                    }
                },
                message_id=message_id,
            )
        except Exception as exc:
            await asyncio.to_thread(
                self._notifications.mark_failed,
                message_id,
                type(exc).__name__,
                now,
            )
            raise
        if not str(result.run_id or "").strip():
            await asyncio.to_thread(
                self._notifications.mark_failed,
                message_id,
                "empty_run_id",
                now,
            )
            raise ValueError("review notify Bot dispatch returned no run id")
        await asyncio.to_thread(
            self._notifications.mark_sent,
            message_id,
            now,
        )
        self._logger.info(
            "%s sent todo_id=%s stage_rollout_id=%s bot_id=%s",
            _LOG_PREFIX,
            todo.todo_id,
            stage.stage_rollout_id,
            review_bot_id,
        )
        return _NotifyOutcome(candidate=True, sent=True)

    async def _project_todo_source(self, todo: TodoRecord) -> TodoRecord:
        """Project the persisted source binding into the notification input.

        Product scheduler scans return raw Todo rows. Source type and URL are
        display/runtime projections backed by ac_todo_source_binding, so this
        notification must read that binding before sending the Dima facts.
        """
        source = await asyncio.to_thread(
            self._todos.get_source_binding,
            todo_id=todo.todo_id,
        )
        if source is None:
            return todo
        return replace(
            todo,
            source_type=source.source_type,
            source_url=source.url or None,
        )

    async def _query_runtime(self, todo: TodoRecord):
        actor_id = todo.owner_id or todo.created_by
        context = ActorContext(
            actor=PrincipalRef("human", actor_id),
            source="todo_bot_team_review_notify",
        )
        with actor_context_scope(context):
            rollouts = await self._product_profiles.query_collet_rollout(
                int(todo.product_collet_id),
                False,
            )
        return parse_product_rollouts(rollouts)


def _review_url(todo_id: str, frontend_base_url: str) -> str:
    base = frontend_base_url.strip().rstrip("/")
    if not base:
        return ""
    return (
        f"{base}/lab/todos/{quote(todo_id, safe='')}"
        "?focus=interaction&source=bot_team_review"
    )


def _event(
    *,
    todo: TodoRecord,
    revision: BotTeamRevisionRecord,
    stage_code: str,
    stage_name: str,
    stage: StageRollout,
    rollout_revision: int,
    review_bot_id: str,
    owner_id: str,
    review_url: str,
    triggered_at: datetime,
) -> dict[str, Any]:
    return {
        "event_type": "bot_team_review_required",
        "todo": {
            "todo_id": todo.todo_id,
            "space_id": todo.space_id,
            "title": todo.title,
            "content": todo.description,
            "source_type": todo.source_type,
            "source_url": todo.source_url,
        },
        "team": {
            "bot_team_id": revision.bot_team_id,
            "bot_team_revision_id": revision.bot_team_revision_id,
            "revision_no": revision.revision_no,
        },
        "stage": {
            "code": stage_code,
            "name": stage_name,
            "stage_instance_id": None,
            "stage_rollout_id": stage.stage_rollout_id,
            "rollout_revision": rollout_revision,
            "artifacts": [artifact.to_dict() for artifact in stage.artifacts],
        },
        "review": {
            "url": review_url,
            "bot_id": review_bot_id,
            "bot_owner_id": owner_id,
            "triggered_at": triggered_at.isoformat(),
        },
    }


__all__ = [
    "TodoBotTeamReviewNotifyService",
    "UnavailableTodoBotTeamReviewNotifyService",
]
