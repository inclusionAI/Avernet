from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

import pytest

from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    RolloutList,
    StageRolloutDetails,
)
from agentclaw.community.core.task.todos.bot_team_models import (
    BotTeamDetail,
    BotTeamRecord,
    BotTeamRevisionRecord,
    BotTeamStatus,
)
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgressStageStatus,
    TodoProgressStep,
)
from agentclaw.community.core.task.todos.progress_projection_models import (
    TodoProgressCursorRecord,
    TodoProgressProjectionStepRecord,
)
from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
    TodoProductProgressService,
)
from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
    parse_product_rollouts,
    map_product_stage_status,
)
from agentclaw.community.core.task.todos.stage_models import (
    TodoStageRecord,
    TodoStageStatus,
)

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)


def _todo(**overrides: object) -> TodoRecord:
    values: dict[str, object] = {
        "todo_id": "todo_1",
        "space_id": 7,
        "title": "Implement feature",
        "description": "Implement Progress",
        "bot_id": "bot_team_1",
        "bot_name": "Coding team",
        "status": TodoStatus.IN_PROGRESS,
        "collab_context_id": None,
        "created_by": "creator_1",
        "created_at": NOW,
        "updated_at": NOW,
        "template_id": "todo_tpl_1",
        "template_version_id": "todo_tplv_1",
        "template_name_snapshot": "Coding delivery",
        "product_collet_id": 22,
    }
    values.update(overrides)
    return TodoRecord(**values)  # type: ignore[arg-type]


def _stage(
    order: int,
    *,
    status: TodoStageStatus = TodoStageStatus.IN_PROGRESS,
) -> TodoStageRecord:
    return TodoStageRecord(
        stage_instance_id=f"stage_{order}",
        todo_id="todo_1",
        template_version_id="todo_tplv_1",
        stage_key=f"stage_{order}",
        stage_order=order,
        stage_name=f"Stage {order}",
        purpose=f"Purpose {order}",
        stage_kind="bot" if order == 0 else "human",
        executor_binding_key="executor",
        executor_subject_type="bot" if order == 0 else "human",
        executor_subject_id="bot_1" if order == 0 else "owner_1",
        executor_subject_name="Coding Bot" if order == 0 else "Owner One",
        owner_binding_key="owner",
        owner_user_id="owner_1",
        owner_user_name="Owner One",
        completion_gate_json='{"required_artifacts":[]}',
        status=status,
        collab_context_id=None,
        pending_action_kind=None,
        state_reason=None,
        requested_action=None,
        started_at=NOW,
        completed_at=None,
        created_at=NOW,
        updated_at=NOW,
    )


def _runtime_stage(
    order: int,
    *,
    status: StatusEnum = StatusEnum.RUNNING,
    stage_rollout_id: int | None = None,
) -> StageRollout:
    return StageRollout(
        name=f"stage_{order}",
        stage_rollout_id=stage_rollout_id or 1000 + order,
        status=status,
        assignee_type="bot" if order == 0 else "human",
        assignee_uuid="bot_1" if order == 0 else "owner_1",
        input="Execute stage",
        session_id=f"session_{order}",
        artifacts=[],
        acceptances=[],
        error_msg="",
    )


def _rollout(*, rollout_id: int = 501) -> ColletRollout:
    return ColletRollout(
        collet_id=22,
        rollout_id=rollout_id,
        stages=[
            _runtime_stage(0, status=StatusEnum.ACCEPTANCE_SUCCEED),
            _runtime_stage(1, status=StatusEnum.RUNNING),
        ],
        content="todo snapshot",
        status=StatusEnum.RUNNING,
    )


@dataclass
class _Detail:
    status: StatusEnum = StatusEnum.RUNNING


class RecordingEvents:
    calls: list[dict[str, Any]] = []

    def list_stages(self, **kwargs: Any) -> tuple[TodoStageRecord, ...]:
        self.calls.append({"op": "list_stages", **kwargs})
        return (_stage(1), _stage(2, status=TodoStageStatus.NOT_STARTED))


class _Todos:
    def __init__(self, todo: TodoRecord) -> None:
        self.todo = todo
        self.calls: list[dict[str, Any]] = []

    def get_todo(self, **kwargs: Any) -> TodoRecord:
        self.calls.append({"op": "get_todo", **kwargs})
        return self.todo

    def list_stages(self, **kwargs: Any) -> tuple[TodoStageRecord, ...]:
        self.calls.append({"op": "list_stages", **kwargs})
        return (_stage(1), _stage(2, status=TodoStageStatus.NOT_STARTED))


class _BotTeams:
    def __init__(self, profile_id: int | None = 55) -> None:
        self.profile_id = profile_id

    def get_bot_team(self, **kwargs: Any) -> BotTeamDetail:
        team = BotTeamRecord(
            bot_team_id="todo_tpl_1",
            space_id=7,
            name="Coding delivery",
            description="",
            status=BotTeamStatus.ACTIVE,
            published_revision_id="todo_tplv_1",
            created_by="creator_1",
            updated_by="creator_1",
            created_at=NOW,
            updated_at=NOW,
        )
        revision = BotTeamRevisionRecord(
            bot_team_revision_id="todo_tplv_1",
            bot_team_id=team.bot_team_id,
            revision_no=1,
            name=team.name,
            description="",
            nodes=(),
            definition_hash="a" * 64,
            created_by="creator_1",
            published_by="creator_1",
            published_at=NOW,
            created_at=NOW,
            updated_at=NOW,
            product_profile_id=self.profile_id,
        )
        return BotTeamDetail(bot_team=team, revisions=(revision,))


class RecordingProjection:
    def __init__(
        self,
        steps: tuple[Any, ...] = (),
        cursor: TodoProgressCursorRecord | None = None,
    ) -> None:
        self.steps = steps
        self.cursor = cursor
        self.calls: list[dict[str, Any]] = []

    def list_steps(self, *, todo_id: str, stage_rollout_id: int) -> tuple[Any, ...]:
        self.calls.append(
            {
                "op": "list_steps",
                "todo_id": todo_id,
                "stage_rollout_id": stage_rollout_id,
            }
        )
        return self.steps

    def get_cursor(
        self, *, todo_id: str, stage_rollout_id: int
    ) -> TodoProgressCursorRecord | None:
        self.calls.append(
            {
                "op": "get_cursor",
                "todo_id": todo_id,
                "stage_rollout_id": stage_rollout_id,
            }
        )
        return self.cursor


class RecordingProductProfiles:
    def __init__(
        self,
        *,
        rollouts: list[ColletRollout] | None = None,
        metadata: object = "present",
        details: StageRolloutDetails | None = None,
        failure: Exception | None = None,
    ) -> None:
        self.rollouts = rollouts or [_rollout(rollout_id=500), _rollout(rollout_id=501)]
        self.metadata = metadata
        self.details = details or StageRolloutDetails(
            stage_rollout_id=1001,
            session_id="session_1",
            messages=[
                {"message_id": "m1", "text": "开始执行"},
                "not-a-message",
                {"message_id": "m2", "text": "执行失败", "error_code": "timeout"},
            ],
            bound=True,
            limit=50,
            complete=False,
        )
        self.failure = failure
        self.calls: list[dict[str, Any]] = []

    async def query_collet_rollout(
        self, collet_id: int, all_rollout: bool = True
    ) -> list[ColletRollout]:
        self.calls.append(
            {
                "op": "query_collet_rollout",
                "collet_id": collet_id,
                "all_rollout": all_rollout,
            }
        )
        if self.failure is not None:
            raise self.failure
        values = list(self.rollouts)
        current_rollout_id = values[-1].rollout_id
        if not all_rollout:
            values = [values[-1]]
        if self.metadata == "present":
            return RolloutList(values, 4, current_rollout_id, False)
        return values

    async def query_stage_rollout_details(
        self, stage_rollout_id: int, *, limit: int = 50
    ) -> StageRolloutDetails:
        self.calls.append(
            {
                "op": "query_stage_rollout_details",
                "stage_rollout_id": stage_rollout_id,
                "limit": limit,
            }
        )
        if self.failure is not None:
            raise self.failure
        return self.details


def _service(
    *,
    todo: TodoRecord = _todo(),
    profile_id: int | None = 55,
    products: RecordingProductProfiles | None = None,
) -> tuple[
    TodoProductProgressService,
    _Todos,
    _BotTeams,
    RecordingProductProfiles,
]:
    todos = _Todos(todo)
    teams = _BotTeams(profile_id)
    profiles = products or RecordingProductProfiles()
    return (
        TodoProductProgressService(
            todos=todos,
            bot_teams=teams,
            product_profiles=profiles,
            projection=RecordingProjection(),
        ),
        todos,
        teams,
        profiles,
    )


def test_product_stage_status_mapping_is_exhaustive_and_fail_closed() -> None:
    expected = {
        StatusEnum.CREATE: TodoProgressStageStatus.NOT_STARTED,
        StatusEnum.RUNNING: TodoProgressStageStatus.IN_PROGRESS,
        StatusEnum.RUN_FINISHED: TodoProgressStageStatus.PENDING_ACTION,
        StatusEnum.REVIEWING: TodoProgressStageStatus.REVIEWING,
        StatusEnum.RUN_BLOCKED: TodoProgressStageStatus.PENDING_ACTION,
        StatusEnum.RUN_FAILED: TodoProgressStageStatus.INTERRUPTED,
        StatusEnum.ACCEPTANCE_SUCCEED: TodoProgressStageStatus.COMPLETED,
        StatusEnum.ACCEPTANCE_FAILED: TodoProgressStageStatus.PENDING_ACTION,
    }
    assert {
        status: map_product_stage_status(status) for status in StatusEnum
    } == expected
    with pytest.raises(ValueError, match="unknown Product runtime stage status"):
        map_product_stage_status("UNEXPECTED")  # type: ignore[arg-type]


def test_rollout_parser_uses_metadata_and_current_id_not_order() -> None:
    older, current = _rollout(rollout_id=500), _rollout(rollout_id=501)
    value = RolloutList([older, current], 7, current.rollout_id, False)

    parsed = parse_product_rollouts(value)

    assert parsed.revision == 7
    assert parsed.current_rollout_id == 501
    assert parsed.stopped is False
    assert parsed.current.rollout_id == 501


def test_rollout_parser_rejects_missing_metadata() -> None:
    with pytest.raises(ValueError, match="Product rollout metadata is unavailable"):
        parse_product_rollouts([_rollout()])


def test_runtime_assignee_drives_session_navigation_identity() -> None:
    class _StaticBotTodos(_Todos):
        def list_stages(self, **kwargs: Any) -> tuple[TodoStageRecord, ...]:
            self.calls.append({"op": "list_stages", **kwargs})
            return (_stage(0),)

    products = RecordingProductProfiles(
        rollouts=[
            ColletRollout(
                collet_id=22,
                rollout_id=501,
                stages=[
                    replace(
                        _runtime_stage(0),
                        assignee_uuid="bot_3:owner_3",
                        session_id="session_3",
                    ),
                ],
                content="todo snapshot",
                status=StatusEnum.RUNNING,
            ),
        ]
    )
    service = TodoProductProgressService(
        todos=_StaticBotTodos(_todo()),
        bot_teams=_BotTeams(),
        product_profiles=products,
        projection=RecordingProjection(),
    )

    progress = asyncio_run(
        service.get_progress(todo_id="todo_1", actor_id="human_1", limit=25)
    )

    assert progress.stages[0].executor_subject_id == "bot_1"
    assert progress.stages[0].session_assignee_id == "bot_3:owner_3"
    assert progress.stages[0].session_id == "session_3"

def test_service_queries_current_rollout_and_reads_persisted_projection() -> None:
    products = RecordingProductProfiles()
    projection = RecordingProjection()
    service = TodoProductProgressService(
        todos=_Todos(_todo()),
        bot_teams=_BotTeams(),
        product_profiles=products,
        projection=projection,
    )

    progress = asyncio_run(
        service.get_progress(todo_id="todo_1", actor_id="human_1", limit=25)
    )

    assert progress.runtime_kind.value == "product_collet"
    assert progress.runtime_unavailable is False
    assert progress.rollout_revision == 4
    assert progress.stopped is False
    assert progress.current_stage_code == "stage_1"
    assert [stage.code for stage in progress.stages] == ["stage_1", "stage_2"]
    assert progress.stages[0].status is TodoProgressStageStatus.IN_PROGRESS
    assert progress.stages[0].attempt_count == 0
    assert progress.stages[0].session_id == "session_1"
    assert [
        (call["op"], call["collet_id"], call["all_rollout"]) for call in products.calls
    ] == [("query_collet_rollout", 22, False)]
    assert {
        (call["op"], call["todo_id"], call["stage_rollout_id"])
        for call in projection.calls
    } == {
        ("list_steps", "todo_1", 1001),
        ("get_cursor", "todo_1", 1001),
    }
    assert progress.stages[0].steps == ()


def test_expanding_historical_stage_keeps_actual_current_stage() -> None:
    class _HistoricalTodos(_Todos):
        def list_stages(self, **kwargs: Any) -> tuple[TodoStageRecord, ...]:
            self.calls.append({"op": "list_stages", **kwargs})
            return (
                _stage(0, status=TodoStageStatus.COMPLETED),
                _stage(1),
            )

    service = TodoProductProgressService(
        todos=_HistoricalTodos(_todo()),
        bot_teams=_BotTeams(),
        product_profiles=RecordingProductProfiles(),
        projection=RecordingProjection(),
    )

    progress = asyncio_run(
        service.get_progress(
            todo_id="todo_1",
            actor_id="human_1",
            expanded_stage_code="stage_0",
            limit=200,
        )
    )

    assert progress.current_stage_code == "stage_1"
    assert progress.stages[0].details_loaded is True
    assert progress.stages[1].details_loaded is False


def test_progress_projection_failure_does_not_hide_runtime_facts() -> None:
    class BrokenProjection:
        def list_steps(self, *, todo_id: str, stage_rollout_id: int) -> tuple[Any, ...]:
            raise RuntimeError("projection read failed")

        def get_cursor(
            self, *, todo_id: str, stage_rollout_id: int
        ) -> TodoProgressCursorRecord | None:
            return None

    service = TodoProductProgressService(
        todos=_Todos(_todo()),
        bot_teams=_BotTeams(),
        product_profiles=RecordingProductProfiles(),
        projection=BrokenProjection(),
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert progress.runtime_unavailable is False
    assert progress.runtime_error_code == "product_stage_details_unavailable"
    assert progress.stages[0].status is TodoProgressStageStatus.IN_PROGRESS
    assert progress.stages[0].details_loaded is False


def test_progress_reports_current_rollout_stage_time() -> None:
    runtime_updated_at = "2026-11-29T12:34:56+00:00"
    rollout = _rollout()
    rollout.stages[1] = replace(
        _runtime_stage(1),
        created_at=runtime_updated_at,
        updated_at=runtime_updated_at,
    )
    service, _todos, _teams, _products = _service(
        products=RecordingProductProfiles(rollouts=[rollout]),
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert progress.stages[0].stage_rollout_id == 1001
    assert progress.stages[0].updated_at == runtime_updated_at


def test_progress_uses_only_persisted_summary_steps() -> None:
    first_step = TodoProgressProjectionStepRecord(
        progress_step_id="summary_1",
        todo_id="todo_1",
        stage_rollout_id=1001,
        stage_code="stage_1",
        status=TodoProgressStageStatus.IN_PROGRESS,
        title="完成环境配置",
        detail="完成环境配置\n当前正在进行：代码实现",
        occurred_at="2026-11-27T10:00:00Z",
        model_version="test-model",
        created_at=NOW,
        updated_at=NOW,
    )
    latest_step = replace(
        first_step,
        progress_step_id="summary_2",
        title="完成核心代码编写",
        detail="完成核心代码编写",
        occurred_at="2026-11-27T10:30:00Z",
    )
    cursor = TodoProgressCursorRecord(
        todo_id="todo_1",
        stage_rollout_id=1001,
        stage_code="stage_1",
        last_message_id="m3",
        last_message_digest="a" * 64,
        previous_summary="完成核心代码编写",
        previous_ongoing="正在运行测试",
        last_seen_at=NOW,
        updated_at=NOW,
    )
    todos = _Todos(_todo())
    service = TodoProductProgressService(
        todos=todos,
        bot_teams=_BotTeams(),
        product_profiles=RecordingProductProfiles(),
        projection=RecordingProjection(
            steps=(first_step, latest_step),
            cursor=cursor,
        ),
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert progress.stages[0].steps == (
        TodoProgressStep(
            step_id="summary_1",
            name="完成环境配置",
            detail="",
            occurred_at="2026-11-27T10:00:00Z",
        ),
        TodoProgressStep(
            step_id="summary_2",
            name="完成核心代码编写",
            detail="",
            occurred_at="2026-11-27T10:30:00Z",
        ),
    )
    assert progress.stages[0].summary == "完成核心代码编写"
    assert progress.stages[0].current_step == "正在运行测试"
    assert all("执行失败" not in step.detail for step in progress.stages[0].steps)


def test_progress_prefers_phase_steps_over_legacy_runtime_logs() -> None:
    legacy_step = TodoProgressProjectionStepRecord(
        progress_step_id="legacy_1",
        todo_id="todo_1",
        stage_rollout_id=1001,
        stage_code="stage_1",
        status=TodoProgressStageStatus.COMPLETED,
        title="已读取配置并定位调用链",
        detail="",
        occurred_at="2026-11-27T10:00:00Z",
        model_version="todo-progress-diff-v2",
        created_at=NOW,
        updated_at=NOW,
    )
    phase_step = replace(
        legacy_step,
        progress_step_id="phase_analysis",
        status=TodoProgressStageStatus.IN_PROGRESS,
        title="已定位时间显示错误的根因",
        model_version="todo-progress-phase-v1:analysis",
    )
    service = TodoProductProgressService(
        todos=_Todos(_todo()),
        bot_teams=_BotTeams(),
        product_profiles=RecordingProductProfiles(),
        projection=RecordingProjection(steps=(legacy_step, phase_step)),
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert [step.step_id for step in progress.stages[0].steps] == ["phase_analysis"]
    assert progress.stages[0].summary == "已定位时间显示错误的根因"


def test_progress_preserves_meaningful_step_detail() -> None:
    step = TodoProgressProjectionStepRecord(
        progress_step_id="summary_1",
        todo_id="todo_1",
        stage_rollout_id=1001,
        stage_code="stage_1",
        status=TodoProgressStageStatus.IN_PROGRESS,
        title="完成环境配置",
        detail="完成环境配置：已验证 Python 3.12 与依赖版本兼容",
        occurred_at="2026-11-27T10:00:00Z",
        model_version="test-model",
        created_at=NOW,
        updated_at=NOW,
    )
    service = TodoProductProgressService(
        todos=_Todos(_todo()),
        bot_teams=_BotTeams(),
        product_profiles=RecordingProductProfiles(),
        projection=RecordingProjection(steps=(step,)),
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert (
        progress.stages[0].steps[0].detail
        == "完成环境配置：已验证 Python 3.12 与依赖版本兼容"
    )


def test_progress_reads_latest_ongoing_from_cursor_without_new_summary_step() -> None:
    cursor = TodoProgressCursorRecord(
        todo_id="todo_1",
        stage_rollout_id=1001,
        stage_code="stage_1",
        last_message_id="m3",
        last_message_digest="a" * 64,
        previous_summary="",
        previous_ongoing="正在运行测试",
        last_seen_at=NOW,
        updated_at=NOW,
    )
    details = StageRolloutDetails(
        stage_rollout_id=1001,
        session_id="session_1",
        messages=[],
        bound=True,
        limit=50,
        complete=None,
    )
    todos = _Todos(_todo())
    service = TodoProductProgressService(
        todos=todos,
        bot_teams=_BotTeams(),
        product_profiles=RecordingProductProfiles(details=details),
        projection=RecordingProjection(cursor=cursor),
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert progress.stages[0].steps == ()
    assert progress.stages[0].current_step == "正在运行测试"
    assert progress.stages[0].updated_at == NOW.isoformat()
    assert progress.stages[0].details_loaded is True
    assert progress.stages[0].messages_complete is None
    assert progress.stages[0].ignored_message_count == 0


def test_progress_hides_stale_ongoing_after_stage_completion() -> None:
    terminal_rollout = replace(
        _rollout(),
        stages=[
            _runtime_stage(0, status=StatusEnum.ACCEPTANCE_SUCCEED),
            _runtime_stage(
                1,
                status=StatusEnum.ACCEPTANCE_SUCCEED,
                stage_rollout_id=1001,
            ),
        ],
    )
    cursor = TodoProgressCursorRecord(
        todo_id="todo_1",
        stage_rollout_id=1001,
        stage_code="stage_1",
        last_message_id="m3",
        last_message_digest="a" * 64,
        previous_summary="已完成核心代码编写",
        previous_ongoing="正在运行测试",
        last_seen_at=NOW,
        updated_at=NOW,
    )
    service = TodoProductProgressService(
        todos=_Todos(_todo()),
        bot_teams=_BotTeams(),
        product_profiles=RecordingProductProfiles(rollouts=[terminal_rollout]),
        projection=RecordingProjection(cursor=cursor),
    )

    progress = asyncio_run(
        service.get_progress(
            todo_id="todo_1",
            actor_id="human_1",
            expanded_stage_code="stage_1",
        )
    )

    assert progress.stages[0].status is TodoProgressStageStatus.COMPLETED
    assert progress.stages[0].current_step is None


def test_progress_skeleton_matches_only_bot_team_nodes() -> None:
    requirement = replace(
        _stage(1),
        stage_key="stage_1",
        stage_name="需求分析",
        stage_kind="bot",
        executor_subject_type="bot",
        executor_subject_id="bot_requirement",
        executor_subject_name="Requirement Bot",
    )
    development = replace(
        _stage(2, status=TodoStageStatus.NOT_STARTED),
        stage_key="stage_2",
        stage_name="代码开发",
        stage_kind="bot",
        executor_subject_type="bot",
        executor_subject_id="bot_developer",
        executor_subject_name="Developer Bot",
    )
    approval = replace(
        _stage(3, status=TodoStageStatus.NOT_STARTED),
        stage_key="stage_1__approval",
        stage_name="需求分析审批",
        stage_kind="human",
        executor_subject_type="human",
        executor_subject_id="owner_1",
        executor_subject_name="Owner One",
    )

    class _NodeTodos(_Todos):
        def list_stages(self, **kwargs: Any) -> tuple[TodoStageRecord, ...]:
            self.calls.append({"op": "list_stages", **kwargs})
            return (requirement, approval, development)

    todos = _NodeTodos(_todo())
    service = TodoProductProgressService(
        todos=todos,
        bot_teams=_BotTeams(),
        product_profiles=RecordingProductProfiles(),
        projection=RecordingProjection(),
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert [stage.name for stage in progress.stages] == ["需求分析", "代码开发"]
    assert [stage.code for stage in progress.stages] == ["stage_1", "stage_2"]
    assert all("审批" not in stage.name for stage in progress.stages)


def test_service_keeps_skeleton_when_runtime_is_unavailable() -> None:
    products = RecordingProductProfiles(failure=TimeoutError("timeout"))
    service, _todos, _teams, product_profiles = _service(products=products)

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert progress.runtime_unavailable is True
    assert progress.runtime_error_code == "product_progress_unavailable"
    assert [stage.code for stage in progress.stages] == ["stage_1", "stage_2"]
    assert all(
        stage.status is TodoProgressStageStatus.UNKNOWN for stage in progress.stages
    )


def test_legacy_todo_never_calls_product_runtime() -> None:
    products = RecordingProductProfiles()
    service, _todos, _teams, product_profiles = _service(
        todo=_todo(
            template_id="",
            template_version_id="",
            product_collet_id=None,
            collab_context_id="context_1",
        ),
        products=products,
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert progress.runtime_kind.value == "legacy_context"
    assert product_profiles.calls == []
    assert progress.runtime_unavailable is False
    assert progress.stages[0].status is TodoProgressStageStatus.IN_PROGRESS


def test_product_pending_reports_provisioning_without_runtime_query() -> None:
    products = RecordingProductProfiles()
    service, _todos, _teams, product_profiles = _service(
        todo=_todo(product_collet_id=None), products=products
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert progress.runtime_kind.value == "product_runtime_pending"
    assert product_profiles.calls == []
    assert progress.current_stage_code == "stage_1"
    assert all(
        stage.status is TodoProgressStageStatus.NOT_STARTED for stage in progress.stages
    )


def asyncio_run(coroutine: Any):
    import asyncio

    return asyncio.run(coroutine)


def test_progress_describes_failed_acceptance_gate() -> None:
    stage = replace(
        _runtime_stage(1, status=StatusEnum.ACCEPTANCE_FAILED),
        acceptances=[
            AcceptanceResult(
                condition="单元测试全部通过",
                passed=False,
                reason="2 个用例失败：test_demo.py::test_case",
            )
        ],
    )
    rollout = replace(_rollout(), stages=[stage])
    service, _todos, _teams, _products = _service(
        products=RecordingProductProfiles(rollouts=[rollout])
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    blocker = progress.stages[0].blocker
    assert blocker is not None
    assert blocker.reason == (
        "门禁未通过：\n- 单元测试全部通过：2 个用例失败：test_demo.py::test_case"
    )
    assert blocker.requested_action == "请根据门禁反馈调整执行方案"
    assert blocker.error_code == "ACCEPTANCE_FAILED"


def test_progress_exposes_hidden_review_stage_after_run_finished() -> None:
    requirement = replace(
        _stage(1),
        stage_key="stage_1",
        stage_name="需求分析",
        stage_kind="bot",
        executor_subject_type="bot",
        executor_subject_id="bot_requirement",
        executor_subject_name="Requirement Bot",
    )
    development = replace(
        _stage(2, status=TodoStageStatus.NOT_STARTED),
        stage_key="stage_2",
        stage_name="代码开发",
        stage_kind="bot",
        executor_subject_type="bot",
        executor_subject_id="bot_developer",
        executor_subject_name="Developer Bot",
    )
    approval = replace(
        _stage(3, status=TodoStageStatus.NOT_STARTED),
        stage_key="stage_1__approval",
        stage_name="需求分析审批",
        stage_kind="human",
        executor_subject_type="human",
        executor_subject_id="owner_1",
        executor_subject_name="Owner One",
    )

    class _ReviewTodos(_Todos):
        def list_stages(self, **kwargs: Any) -> tuple[TodoStageRecord, ...]:
            self.calls.append({"op": "list_stages", **kwargs})
            return (requirement, approval, development)

    rollout = _rollout(
        rollout_id=501,
    )
    rollout.stages[1] = _runtime_stage(1, status=StatusEnum.RUN_FINISHED)
    products = RecordingProductProfiles(rollouts=[rollout])
    todos = _ReviewTodos(_todo())
    service = TodoProductProgressService(
        todos=todos,
        bot_teams=_BotTeams(),
        product_profiles=products,
        projection=RecordingProjection(),
    )

    progress = asyncio_run(service.get_progress(todo_id="todo_1", actor_id="human_1"))

    assert progress.stages[0].status is TodoProgressStageStatus.PENDING_ACTION
    assert progress.stages[1].status is TodoProgressStageStatus.UNKNOWN
    assert progress.stages[0].review_required is True
    assert progress.stages[0].review_stage_instance_id == approval.stage_instance_id
    assert all(
        stage.stage_instance_id != approval.stage_instance_id
        for stage in progress.stages
    )
