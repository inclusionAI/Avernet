"""Build Todo Product Runtime interaction timeline projections."""

from __future__ import annotations

from dataclasses import dataclass, replace

from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    ArtifactContentFile,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
)
from agentclaw.community.core.task.todos.models import TodoRecord
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionKind,
    TodoProductInteractionSession,
    TodoProductInteractionSessionSpeaker,
    TodoProductInteractionTimelineEvent,
    TodoProductInteractionTimelineEventType,
)
from agentclaw.community.core.task.todos.services.todo_automatic_replan_timeline import (
    AutomaticAdjustment,
)
from agentclaw.community.core.task.todos.stage_models import (
    TodoStageRecord,
    TodoStageStatus,
)

_MAX_TIMELINE_TEXT_LENGTH = 200
_EXECUTION_INTERACTION_TYPES = frozenset(
    {AdjustTypeEnum.OPTIMIZE.value, AdjustTypeEnum.RE_DO.value}
)
_EVENT_SORT_ORDER = {
    TodoProductInteractionTimelineEventType.TODO_STARTED: 0,
    TodoProductInteractionTimelineEventType.AUTOMATIC_ADJUSTMENT: 0,
    TodoProductInteractionTimelineEventType.STAGE_STARTED: 1,
    TodoProductInteractionTimelineEventType.PROGRESS: 2,
    TodoProductInteractionTimelineEventType.ARTIFACT: 3,
    TodoProductInteractionTimelineEventType.CLARIFICATION_REQUIRED: 2,
    TodoProductInteractionTimelineEventType.CLARIFICATION_RESULT: 2,
}


def _clarification_events(
    todo_id: str,
    records: tuple[object, ...],
    stage_context: dict[int, tuple[str, str, int]],
) -> tuple[TodoProductInteractionTimelineEvent, ...]:
    events: list[TodoProductInteractionTimelineEvent] = []
    for record in records:
        context = stage_context.get(record.stage_rollout_id)
        if context is None or not record.required_at:
            continue
        stage_code, stage_name, rollout_id = context
        events.append(
            TodoProductInteractionTimelineEvent(
                event_id=f"timeline_clarification_required_{record.event_ref}",
                todo_id=todo_id,
                event_type=(
                    TodoProductInteractionTimelineEventType.CLARIFICATION_REQUIRED
                ),
                occurred_at=record.required_at,
                title="需要确认需求",
                stage_code=stage_code,
                stage_name=stage_name,
                rollout_id=rollout_id,
                clarification_ref=record.event_ref,
                clarification_question=record.question,
                clarification_context=record.context,
            )
        )
        if record.result is None or not record.result_at:
            continue
        events.append(
            TodoProductInteractionTimelineEvent(
                event_id=f"timeline_clarification_result_{record.event_ref}",
                todo_id=todo_id,
                event_type=TodoProductInteractionTimelineEventType.CLARIFICATION_RESULT,
                occurred_at=record.result_at,
                title="需求确认完成",
                stage_code=stage_code,
                stage_name=stage_name,
                rollout_id=rollout_id,
                clarification_ref=record.event_ref,
                clarification_result=record.result,
                clarification_conclusion=record.conclusion,
                clarification_participants=record.participants,
                confirmed_at=record.confirmed_at,
            )
        )
    return tuple(events)


def _visible_stage_by_code(
    stages: tuple[TodoStageRecord, ...],
) -> dict[str, TodoStageRecord]:
    return {
        stage.stage_key: stage
        for stage in stages
        if not stage.stage_key.endswith("__approval")
    }


def _local_events(
    todo: TodoRecord,
    stages: tuple[TodoStageRecord, ...],
) -> tuple[TodoProductInteractionTimelineEvent, ...]:
    events = [
        TodoProductInteractionTimelineEvent(
            event_id=f"timeline_todo_{todo.todo_id}",
            todo_id=todo.todo_id,
            event_type=TodoProductInteractionTimelineEventType.TODO_STARTED,
            occurred_at=todo.created_at.isoformat(),
            title="待办开始",
            description=todo.title,
        )
    ]
    for stage in _visible_stage_by_code(stages).values():
        if stage.status is TodoStageStatus.NOT_STARTED:
            continue
        events.append(
            TodoProductInteractionTimelineEvent(
                event_id=f"timeline_stage_{stage.stage_instance_id}",
                todo_id=todo.todo_id,
                event_type=TodoProductInteractionTimelineEventType.STAGE_STARTED,
                occurred_at=_stage_occurred_at(stage),
                title="阶段开始",
                stage_code=stage.stage_key,
                stage_name=stage.stage_name,
                description=stage.purpose or None,
            )
        )
    return tuple(events)


def _progress_event(
    todo_id: str,
    stage: TodoStageRecord,
    rollout_id: int,
    row: object,
) -> TodoProductInteractionTimelineEvent:
    return TodoProductInteractionTimelineEvent(
        event_id=f"timeline_progress_{row.progress_step_id}",
        todo_id=todo_id,
        event_type=TodoProductInteractionTimelineEventType.PROGRESS,
        occurred_at=row.occurred_at,
        title=row.title,
        stage_code=row.stage_code,
        stage_name=stage.stage_name,
        description=row.detail or None,
        rollout_id=rollout_id,
    )


def _stage_event(
    todo_id: str,
    stage: TodoStageRecord,
    rollout_id: int,
    runtime_stage: object,
    occurred_at: str,
) -> TodoProductInteractionTimelineEvent:
    return TodoProductInteractionTimelineEvent(
        event_id=f"timeline_stage_{rollout_id}_{runtime_stage.stage_rollout_id}",
        todo_id=todo_id,
        event_type=TodoProductInteractionTimelineEventType.STAGE_STARTED,
        occurred_at=occurred_at,
        title="阶段开始",
        stage_code=runtime_stage.name,
        stage_name=stage.stage_name,
        description=stage.purpose or None,
        rollout_id=rollout_id,
    )


def _artifact_event(
    todo_id: str,
    runtime_stage: object,
    stage: TodoStageRecord,
    artifact: object,
    index: int,
    occurred_at: str,
    rollout_id: int,
) -> TodoProductInteractionTimelineEvent | None:
    name = _safe_text(getattr(artifact, "name", ""))
    if not name:
        return None
    content = getattr(artifact, "content", None)
    artifact_id = (
        content.artifact_id
        if isinstance(content, ArtifactContentFile) and content.artifact_id
        else f"todoartifact_product_{runtime_stage.stage_rollout_id}_{index}"
    )
    return TodoProductInteractionTimelineEvent(
        event_id=(
            f"timeline_artifact_{rollout_id}_{runtime_stage.stage_rollout_id}_{index}"
        ),
        todo_id=todo_id,
        event_type=TodoProductInteractionTimelineEventType.ARTIFACT,
        occurred_at=occurred_at,
        title=name,
        stage_code=runtime_stage.name,
        stage_name=stage.stage_name,
        artifact_id=artifact_id,
        rollout_id=rollout_id,
    )


@dataclass
class _InteractionSessionDraft:
    """Internal draft while assigning product dialog interactions to cards."""

    session_id: str
    started_at: str
    actor_id: str | None
    actor_name: str | None
    interactions: list[TodoProductInteraction]
    target_rollout_id: int | None


def _interaction_sessions(
    interactions: tuple[TodoProductInteraction, ...],
) -> tuple[_InteractionSessionDraft, ...]:
    by_id = {interaction.interaction_id: interaction for interaction in interactions}
    session_by_root: dict[str, _InteractionSessionDraft] = {}

    def _root(interaction: TodoProductInteraction) -> str:
        visited: set[str] = set()
        current = interaction
        while current.target_interaction_id:
            if current.interaction_id in visited:
                return current.interaction_id
            visited.add(current.interaction_id)
            target = by_id.get(current.target_interaction_id)
            if target is None:
                return current.interaction_id
            current = target
        return current.interaction_id

    for interaction in interactions:
        if interaction.kind is TodoProductInteractionKind.GATE_FAILURE:
            continue
        root_id = _root(interaction)
        session = session_by_root.get(root_id)
        if session is None:
            session = _InteractionSessionDraft(
                session_id=f"timeline_session_{root_id}",
                started_at=interaction.created_at,
                actor_id=interaction.actor_id,
                actor_name=interaction.actor_name,
                interactions=[],
                target_rollout_id=interaction.collet_rollout_id
                if interaction.kind is TodoProductInteractionKind.HUMAN_MESSAGE
                else None,
            )
            session_by_root[root_id] = session
        session.interactions.append(interaction)

    return tuple(session_by_root.values())


def _session_event_ids(
    events: tuple[TodoProductInteractionTimelineEvent, ...],
    rollouts: tuple[object, ...],
    interaction_sessions: tuple[_InteractionSessionDraft, ...],
    automatic: tuple[AutomaticAdjustment, ...],
) -> tuple[tuple[tuple[str, ...], ...], tuple[tuple[str, ...], ...]]:
    rollout_positions = {
        rollout.rollout_id: position for position, rollout in enumerate(rollouts)
    }
    session_positions: list[int | None] = []
    for session in interaction_sessions:
        session_positions.append(
            rollout_positions.get(session.target_rollout_id)
            if session.target_rollout_id is not None
            else None
        )
    session_event_ids: list[list[str]] = [
        [] for _ in range(len(interaction_sessions) + 1)
    ]
    automatic_event_ids: list[list[str]] = [[] for _ in automatic]
    automatic_index_by_rollout = {
        adjustment.target_rollout_id: index
        for index, adjustment in enumerate(automatic)
        if adjustment.target_rollout_id is not None
    }
    automatic_index_by_event_id = {
        f"timeline_automatic_adjustment_{adjustment.adjustment_id}": index
        for index, adjustment in enumerate(automatic)
    }
    session_index_by_interaction_id = {
        interaction.interaction_id: session_index + 1
        for session_index, session in enumerate(interaction_sessions)
        for interaction in session.interactions
    }
    for event in events:
        automatic_index = automatic_index_by_event_id.get(event.event_id)
        if automatic_index is None:
            automatic_index = automatic_index_by_rollout.get(event.rollout_id)
        if automatic_index is not None:
            automatic_event_ids[automatic_index].append(event.event_id)
            continue
        trigger_session_index = session_index_by_interaction_id.get(
            event.trigger_interaction_id or ""
        )
        if trigger_session_index is not None:
            session_event_ids[trigger_session_index].append(event.event_id)
            continue
        position = (
            rollout_positions.get(event.rollout_id)
            if event.rollout_id is not None
            else -1
        )
        index = 0
        if position is not None:
            for session_index, boundary in enumerate(session_positions):
                if boundary is None or position <= boundary:
                    continue
                index = session_index + 1
        session_event_ids[index].append(event.event_id)
    return (
        tuple(tuple(event_ids) for event_ids in session_event_ids),
        tuple(tuple(event_ids) for event_ids in automatic_event_ids),
    )


def _with_trigger_interaction_ids(
    events: tuple[TodoProductInteractionTimelineEvent, ...],
    rollouts: tuple[object, ...],
    interactions: tuple[TodoProductInteraction, ...],
    automatic_target_rollout_ids: frozenset[int] = frozenset(),
) -> tuple[TodoProductInteractionTimelineEvent, ...]:
    rollout_positions = {
        rollout.rollout_id: position for position, rollout in enumerate(rollouts)
    }
    execution_interactions: list[tuple[int, TodoProductInteraction]] = []
    for interaction in interactions:
        if (
            interaction.kind is TodoProductInteractionKind.GATE_FAILURE
            or interaction.response is None
            or interaction.response.type not in _EXECUTION_INTERACTION_TYPES
            or interaction.collet_rollout_id is None
        ):
            continue
        rollout_position = rollout_positions.get(interaction.collet_rollout_id)
        if rollout_position is not None:
            execution_interactions.append((rollout_position, interaction))

    attributed: list[TodoProductInteractionTimelineEvent] = []
    for event in events:
        event_position = (
            rollout_positions.get(event.rollout_id)
            if event.rollout_id is not None
            else None
        )
        trigger_interaction_id: str | None = None
        if (
            event_position is not None
            and event.rollout_id not in automatic_target_rollout_ids
        ):
            for boundary_position, interaction in execution_interactions:
                if event_position > boundary_position:
                    trigger_interaction_id = interaction.interaction_id
        attributed.append(
            replace(event, trigger_interaction_id=trigger_interaction_id)
            if trigger_interaction_id is not None
            else event
        )
    return tuple(attributed)


def _timeline_sessions(
    *,
    todo: TodoRecord,
    interactions: tuple[TodoProductInteraction, ...],
    events: tuple[TodoProductInteractionTimelineEvent, ...],
    rollouts: tuple[object, ...],
    automatic: tuple[AutomaticAdjustment, ...] = (),
) -> tuple[TodoProductInteractionSession, ...]:
    interaction_sessions = _interaction_sessions(interactions)
    event_id_groups, automatic_event_id_groups = _session_event_ids(
        events, rollouts, interaction_sessions, automatic
    )
    sessions = [
        TodoProductInteractionSession(
            session_id=f"timeline_session_{todo.todo_id}_todo_assistant",
            speaker=TodoProductInteractionSessionSpeaker.TODO_ASSISTANT,
            started_at=todo.created_at.isoformat(),
            event_ids=event_id_groups[0],
        )
    ]
    history_sessions = [
        TodoProductInteractionSession(
            session_id=session.session_id,
            speaker=TodoProductInteractionSessionSpeaker.HUMAN,
            started_at=session.started_at,
            actor_id=session.actor_id,
            actor_name=session.actor_name,
            interaction_ids=tuple(
                interaction.interaction_id for interaction in session.interactions
            ),
            event_ids=event_id_groups[index + 1],
        )
        for index, session in enumerate(interaction_sessions)
    ]
    history_sessions.extend(
        TodoProductInteractionSession(
            session_id=(f"timeline_session_automatic_{adjustment.adjustment_id}"),
            speaker=TodoProductInteractionSessionSpeaker.TODO_ASSISTANT,
            started_at=adjustment.occurred_at,
            interaction_ids=(adjustment.adjustment_id,),
            event_ids=automatic_event_id_groups[index],
        )
        for index, adjustment in enumerate(automatic)
    )
    history_sessions.sort(key=lambda session: (session.started_at, session.session_id))
    sessions.extend(history_sessions)
    return tuple(sessions)


def _timeline_sort_key(
    event: TodoProductInteractionTimelineEvent,
    stages_by_code: dict[str, TodoStageRecord],
) -> tuple[str, int, int, str]:
    stage = stages_by_code.get(event.stage_code or "")
    return (
        event.occurred_at,
        stage.stage_order if stage is not None else 0,
        _EVENT_SORT_ORDER[event.event_type],
        event.event_id,
    )


def _stage_occurred_at(stage: TodoStageRecord) -> str:
    value = stage.started_at or stage.updated_at or stage.created_at
    return value.isoformat()


def _stage_completion_occurred_at(stage: TodoStageRecord) -> str | None:
    if stage.completed_at is None:
        return None
    return stage.completed_at.isoformat()


def _safe_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:_MAX_TIMELINE_TEXT_LENGTH]
