from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.collet import (
    Collet,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile import (
    ProductProfile,
    ProductProfileStatus,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
    default_composition,
)
from agentclaw.community.core.task.todos.product_creation_models import (
    build_product_collet_content,
    resolve_todo_runtime_kind,
    TodoProductColletStatus,
    TodoRuntimeKind,
)
from agentclaw.community.core.task.todos.errors import TodoStateConflictError
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.source_models import TodoSourceInput
from agentclaw.community.core.task.todos.stage_models import (
    TodoStageRecord,
    TodoStageStatus,
)

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)


def _todo(**overrides: object) -> TodoRecord:
    values: dict[str, object] = {
        "todo_id": "todo_1",
        "space_id": 7,
        "title": "Implement Todo",
        "description": "Implement and verify",
        "bot_id": "bot_1",
        "bot_name": "Coding Bot",
        "status": TodoStatus.NOT_STARTED,
        "collab_context_id": None,
        "created_by": "creator_1",
        "created_at": NOW,
        "updated_at": NOW,
        "template_id": "todo_tpl_1",
        "template_version_id": "todo_tplv_1",
        "template_name_snapshot": "Coding delivery",
        "product_collet_id": None,
    }
    values.update(overrides)
    return TodoRecord(**values)  # type: ignore[arg-type]


def _stage(order: int = 0) -> TodoStageRecord:
    return TodoStageRecord(
        stage_instance_id=f"stage_{order}",
        todo_id="todo_1",
        template_version_id="todo_tplv_1",
        stage_key=f"stage_{order}",
        stage_order=order,
        stage_name=f"Stage {order}",
        purpose=f"Purpose {order}",
        stage_kind="bot",
        executor_binding_key="executor",
        executor_subject_type="bot",
        executor_subject_id="bot_1",
        executor_subject_name="Coding Bot",
        owner_binding_key="owner",
        owner_user_id="owner_1",
        owner_user_name="Owner One",
        completion_gate_json='{"required_artifacts":[]}',
        status=TodoStageStatus.NOT_STARTED,
        collab_context_id=None,
        pending_action_kind=None,
        state_reason=None,
        requested_action=None,
        started_at=None,
        completed_at=None,
        created_at=NOW,
        updated_at=NOW,
    )


@pytest.mark.parametrize(
    ("profile_id", "collet_id", "context_id", "expected"),
    [
        (1, 1, "context_1", TodoRuntimeKind.PRODUCT_COLLET),
        (1, None, None, TodoRuntimeKind.PRODUCT_RUNTIME_PENDING),
        (None, None, "context_1", TodoRuntimeKind.LEGACY_CONTEXT),
        (None, None, None, TodoRuntimeKind.PRODUCT_RUNTIME_PENDING),
        (None, 1, None, TodoRuntimeKind.PRODUCT_COLLET),
        (1, None, "context_1", TodoRuntimeKind.INVALID_BINDING),
    ],
)
def test_runtime_kind_resolver_is_the_complete_truth_table(
    profile_id: int | None,
    collet_id: int | None,
    context_id: str | None,
    expected: TodoRuntimeKind,
) -> None:
    assert (
        resolve_todo_runtime_kind(
            _todo(product_collet_id=collet_id, collab_context_id=context_id),
            product_profile_id=profile_id,
        )
        is expected
    )


def test_product_collet_content_includes_dima_url_when_present() -> None:
    first = build_product_collet_content(todo=_todo())
    second = build_product_collet_content(todo=_todo())

    assert first == second
    assert first == "标题：Implement Todo\n正文：Implement and verify"

    with_source = _todo(
        source_type="dima",
        source_url="https://dima.example/workitem/DIM-1",
    )
    content = build_product_collet_content(todo=with_source)
    assert content == (
        "标题：Implement Todo\n"
        "正文：Implement and verify\n"
        "Dima URL：https://dima.example/workitem/DIM-1"
    )


class TestEnsureProductCollet:
    def test_protocol_result_models_correctly(self) -> None:
        from agentclaw.community.core.task.todos.product_creation_models import (
            EnsureProductColletResult,
        )

        result = EnsureProductColletResult(
            status=TodoProductColletStatus.READY,
            todo=replace(_todo(product_collet_id=22)),
        )

        assert result.todo.product_collet_id == 22
        assert result.status is TodoProductColletStatus.READY


class RecordingProductProfiles:
    def __init__(self, *, failure: Exception | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.failure = failure

    async def create_product_profile(self, name, stages):
        self.calls.append(
            {
                "operation": "create_profile",
                "name": name,
                "stages": stages,
                "context": current_actor_context(),
            }
        )
        if self.failure is not None:
            raise self.failure
        return ProductProfile(101, name, default_composition(), stages)

    async def update_product_profile(self, profile_id, **kwargs):
        self.calls.append(
            {
                "operation": "update_profile",
                "profile_id": profile_id,
                "context": current_actor_context(),
                **kwargs,
            }
        )
        return None

    async def create_product_collet(
        self,
        profile_id: int,
        content: str,
    ) -> Collet:
        self.calls.append(
            {
                "profile_id": profile_id,
                "content": content,
                "context": current_actor_context(),
            }
        )
        if self.failure is not None:
            raise self.failure
        return Collet(
            id=22,
            profile_id=profile_id,
            content=content,
            status=StatusEnum.CREATE,
        )


def _pending_runtime_repository(*, binding_conflict: bool = False):
    class Repository:
        def __init__(self) -> None:
            self.calls: list[object] = []
            self.binding_conflict = binding_conflict

        def get_todo(self, **kwargs: object) -> TodoRecord:
            return _todo(product_collet_id=None)

        def list_stages(self, **kwargs: object) -> tuple[TodoStageRecord, ...]:
            return (_stage(0),)

        def get_source_binding(self, **kwargs: object) -> TodoSourceInput | None:
            return TodoSourceInput(
                source_type="dima",
                container_id="P1",
                item_id="DIM-1",
                url="https://dima.example/workitem/DIM-1",
            )

        def bind_product_collet(self, **kwargs: object) -> TodoRecord:
            self.calls.append(kwargs)
            if self.binding_conflict:
                raise TodoStateConflictError("different Product Collet")
            return _todo(product_collet_id=kwargs["product_collet_id"])

    return Repository()


def _service_for_pending_todo(profiles: RecordingProductProfiles, repository: object):
    from agentclaw.community.core.task.todos.bot_team_models import (
        BotTeamRecord,
        BotTeamRevisionRecord,
        BotTeamStatus,
    )
    from agentclaw.community.core.task.todos.services.todo_product_creation_service import (
        TodoProductCreationService,
    )

    bot_team = BotTeamRecord(
        bot_team_id="todo_tpl_1",
        space_id=7,
        name="Coding delivery",
        description="Analyze, implement, verify",
        status=BotTeamStatus.ACTIVE,
        published_revision_id="todo_tplv_1",
        created_by="admin_1",
        updated_by="admin_1",
        created_at=NOW,
        updated_at=NOW,
    )
    revision = BotTeamRevisionRecord(
        bot_team_revision_id="todo_tplv_1",
        bot_team_id="todo_tpl_1",
        revision_no=1,
        name=bot_team.name,
        description=bot_team.description,
        nodes=(),
        definition_hash="1" * 64,
        created_by="admin_1",
        published_by="admin_1",
        published_at=NOW,
        created_at=NOW,
        updated_at=NOW,
        product_profile_id=11,
    )

    class BotTeams:
        def get_pinned_bot_team_revision(
            self, **kwargs: object
        ) -> BotTeamRevisionRecord:
            assert kwargs["bot_team_id"] == "todo_tpl_1"
            assert kwargs["bot_team_revision_id"] == "todo_tplv_1"
            return revision

    class Templates:
        def create_todo_from_template(self, **kwargs: object) -> TodoRecord:
            return _todo()

    class Todos:
        pass

    return TodoProductCreationService(
        todos=Todos(),
        bot_teams=BotTeams(),
        template_creation=Templates(),
        product_profiles=profiles,
        repository=repository,
        followers=Mock(),
    )


@pytest.mark.asyncio
async def test_authenticated_actor_context_and_protocol_result_are_used_by_ensure() -> (
    None
):
    from agentclaw.community.core.task.todos.bot_team_models import (
        BotTeamRecord,
        BotTeamRevisionRecord,
        BotTeamStatus,
    )
    from agentclaw.community.core.task.todos.services.todo_product_creation_service import (
        TodoProductCreationService,
    )

    profiles = RecordingProductProfiles()
    bot_team = BotTeamRecord(
        bot_team_id="todo_tpl_1",
        space_id=7,
        name="Coding delivery",
        description="Analyze, implement, verify",
        status=BotTeamStatus.ACTIVE,
        published_revision_id="todo_tplv_1",
        created_by="admin_1",
        updated_by="admin_1",
        created_at=NOW,
        updated_at=NOW,
    )
    revision = BotTeamRevisionRecord(
        bot_team_revision_id="todo_tplv_1",
        bot_team_id="todo_tpl_1",
        revision_no=1,
        name=bot_team.name,
        description=bot_team.description,
        nodes=(),
        definition_hash="1" * 64,
        created_by="admin_1",
        published_by="admin_1",
        published_at=NOW,
        created_at=NOW,
        updated_at=NOW,
        product_profile_id=11,
    )

    class BotTeams:
        def get_pinned_bot_team_revision(
            self, **kwargs: object
        ) -> BotTeamRevisionRecord:
            assert kwargs["bot_team_id"] == "todo_tpl_1"
            assert kwargs["bot_team_revision_id"] == "todo_tplv_1"
            return revision

    class Templates:
        def create_todo_from_template(self, **kwargs: object) -> TodoRecord:
            return _todo()

    class Repository:
        def __init__(self, *, binding_conflict: bool = False) -> None:
            self.calls: list[object] = []
            self.binding_conflict = binding_conflict

        def get_todo(self, **kwargs: object) -> TodoRecord:
            return _todo(product_collet_id=None)

        def list_stages(self, **kwargs: object) -> tuple[TodoStageRecord, ...]:
            return (_stage(0),)

        def get_source_binding(self, **kwargs: object) -> TodoSourceInput | None:
            return TodoSourceInput(
                source_type="dima",
                container_id="P1",
                item_id="DIM-1",
                url="https://dima.example/workitem/DIM-1",
            )

        def bind_product_collet(self, **kwargs: object) -> TodoRecord:
            self.calls.append(kwargs)
            if self.binding_conflict:
                raise TodoStateConflictError("different Product Collet")
            return _todo(product_collet_id=kwargs["product_collet_id"])

    repository = Repository()

    class Todos:
        pass

    service = TodoProductCreationService(
        todos=Todos(),
        bot_teams=BotTeams(),
        template_creation=Templates(),
        product_profiles=profiles,
        repository=repository,
        followers=Mock(),
    )

    result = await service.ensure_product_collet(todo_id="todo_1", actor_id="creator_1")

    assert result.status is TodoProductColletStatus.READY
    assert result.todo.product_collet_id == 22
    assert len(profiles.calls) == 1
    call = profiles.calls[0]
    assert call["profile_id"] == 11
    assert call["content"] == (
        "标题：Implement Todo\n"
        "正文：Implement and verify\n"
        "Dima URL：https://dima.example/workitem/DIM-1"
    )
    context = call["context"]
    assert isinstance(context, ActorContext)
    assert context.actor == PrincipalRef("human", "creator_1")
    assert context.source == "todo_product"


@pytest.mark.asyncio
async def test_product_collet_failure_is_retryable_and_retries_protocol_call() -> None:
    profiles = RecordingProductProfiles(failure=RuntimeError("protocol unavailable"))
    repository = _pending_runtime_repository()
    service = _service_for_pending_todo(profiles, repository)

    first = await service.ensure_product_collet(todo_id="todo_1", actor_id="creator_1")
    second = await service.ensure_product_collet(todo_id="todo_1", actor_id="creator_1")

    assert first.status is TodoProductColletStatus.RETRYABLE_FAILURE
    assert first.error_code == "product_runtime_unavailable"
    assert first.todo.product_collet_id is None
    assert second.status is TodoProductColletStatus.RETRYABLE_FAILURE
    assert len(profiles.calls) == 2
    assert all(
        call["context"]
        == ActorContext(
            PrincipalRef("human", "creator_1"),
            "todo_product",
        )
        for call in profiles.calls
    )
    assert not repository.calls


@pytest.mark.asyncio
async def test_cas_conflict_does_not_overwrite_another_product_collet() -> None:
    profiles = RecordingProductProfiles()
    repository = _pending_runtime_repository(binding_conflict=True)
    service = _service_for_pending_todo(profiles, repository)

    result = await service.ensure_product_collet(todo_id="todo_1", actor_id="creator_1")

    assert result.status is TodoProductColletStatus.BINDING_CONFLICT
    assert result.error_code == "product_collet_conflict"
    assert result.todo.product_collet_id is None
    assert len(repository.calls) == 1


@pytest.mark.asyncio
async def test_single_bot_todo_creates_a_stable_one_stage_product_runtime() -> None:
    from agentclaw.community.core.task.todos.services.todo_product_creation_service import (
        TodoProductCreationService,
    )

    profiles = RecordingProductProfiles()

    class BotTeams:
        pass

    class Templates:
        pass

    class Todos:
        pass

    class Repository:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []
            self.bound: TodoRecord | None = None

        def get_todo(self, **kwargs: object) -> TodoRecord:
            if self.bound is not None:
                return self.bound
            return _todo(
                product_collet_id=None,
                template_id="",
                template_version_id="",
            )

        def get_source_binding(self, **kwargs: object) -> TodoSourceInput | None:
            self.calls.append(kwargs)
            return TodoSourceInput(
                source_type="dima",
                container_id="P1",
                item_id="DIM-1",
                url="https://dima.example/workitem/DIM-1",
            )

        def bind_product_collet(self, **kwargs: object) -> TodoRecord:
            self.calls.append(kwargs)
            self.bound = _todo(product_collet_id=kwargs["product_collet_id"])
            return self.bound

        def transition_status(self, **kwargs: object) -> TodoRecord:
            self.calls.append(kwargs)
            assert self.bound is not None
            return replace(self.bound, status=TodoStatus.IN_PROGRESS)

    repository = Repository()
    service = TodoProductCreationService(
        todos=Todos(),
        bot_teams=BotTeams(),
        template_creation=Templates(),
        product_profiles=profiles,
        repository=repository,
        followers=Mock(),
    )

    started = await service.start_product_todo(
        todo_id="todo_1",
        actor_id="creator_1",
    )

    assert started.status is TodoStatus.IN_PROGRESS
    assert started.product_collet_id == 22
    assert profiles.calls[0]["operation"] == "create_profile"
    assert profiles.calls[1]["operation"] == "update_profile"
    assert profiles.calls[1]["profile_id"] == 101
    assert profiles.calls[2]["profile_id"] == 101
    assert profiles.calls[2]["content"] == (
        "标题：Implement Todo\n"
        "正文：Implement and verify\n"
        "Dima URL：https://dima.example/workitem/DIM-1"
    )
    assert profiles.calls[0]["name"] == "todo_single_bot:todo_1"
    assert profiles.calls[1]["status"] is ProductProfileStatus.ONLINE
    assert profiles.calls[0]["context"] == ActorContext(
        PrincipalRef("human", "creator_1"),
        "todo_product",
    )
    assert profiles.calls[1]["context"] == ActorContext(
        PrincipalRef("human", "creator_1"),
        "todo_product",
    )
    assert profiles.calls[2]["context"] == ActorContext(
        PrincipalRef("human", "creator_1"),
        "todo_product",
    )
    assert repository.calls[1] == {
        "todo_id": "todo_1",
        "product_collet_id": 22,
    }
    assert repository.calls[2] == {
        "todo_id": "todo_1",
        "expected_status": TodoStatus.NOT_STARTED,
        "new_status": TodoStatus.IN_PROGRESS,
    }
