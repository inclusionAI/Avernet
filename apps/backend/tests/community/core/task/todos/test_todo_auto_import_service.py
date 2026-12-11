from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.spaces.models import SpaceRecord, SpaceRole, SpaceType
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportCheckpoint,
    TodoAutoImportProgressRecord,
    TodoAutoImportProgressStatus,
    TodoAutoImportRuleRecord,
    TodoAutoImportRuleStatus,
    TodoAutoImportScheduleType,
)
from agentclaw.community.core.task.todos.bot_team_models import BotTeamStatus
from agentclaw.community.core.task.todos.errors import (
    TodoAutoImportRuleDisabledError,
    TodoAutoImportRuleNotFoundError,
    TodoBotAmbiguousError,
    TodoBotScopeError,
    TodoTemplateStateConflictError,
    TodoTemplateValidationError,
    TodoSourceAlreadyImportedError,
)
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoExecutorKind,
    TodoExecutorSelection,
    TodoOwnerInput,
)
from agentclaw.community.core.task.todos.services.todo_auto_import_service import (
    TodoAutoImportService,
)
from agentclaw.community.core.task.todos.source_models import TodoSourceInput

NOW = datetime(2026, 11, 25, 8, 0, tzinfo=timezone.utc)


def _space(space_id: int = 7) -> SpaceRecord:
    return SpaceRecord(
        id=space_id,
        space_code=f"space-{space_id}",
        space_type=SpaceType.TEAM,
        name="Team Space",
        personal_owner_id=None,
        env="test",
        created_by="user_1",
        updated_by="user_1",
        gmt_created=NOW,
        gmt_modified=NOW,
    )


class _Access:
    def __init__(self) -> None:
        self.roles = {7: SpaceRole.MEMBER, 8: None}
        self.member_roles = {
            (7, "user_1"): SpaceRole.MEMBER,
            (7, "user_3"): SpaceRole.MEMBER,
        }

    def require_space_member(self, *, space_id: int, user_id: str):
        if self.roles.get(space_id) is None:
            raise ValidationError("not a member")
        return _space(space_id), SimpleNamespace(user_id=user_id)

    def get_space_role(self, *, space_id: int, user_id: str):
        if self.roles.get(space_id) is None:
            return None
        return self.member_roles.get((space_id, user_id))


class _SpaceMembers:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.failure = False

    def add_member(self, **kwargs: Any):
        self.calls.append(kwargs)
        if self.failure:
            raise RuntimeError("space member provider unavailable")
        return SimpleNamespace(user_id=kwargs["user_id"])


class _Bots:
    def list_live_by_bot_id(self, bot_id: str):
        if bot_id == "scheduler_bot":
            return [
                {
                    "bot_id": bot_id,
                    "owner_id": "user_2",
                    "space_id": 7,
                }
            ]
        if bot_id == "ambiguous_scheduler":
            return [
                {"bot_id": bot_id, "owner_id": "user_2", "space_id": 7},
                {"bot_id": bot_id, "owner_id": "user_3", "space_id": 7},
            ]
        if bot_id == "other_space_scheduler":
            return [{"bot_id": bot_id, "owner_id": "user_2", "space_id": 8}]
        return []


class _BotTeams:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def get_bot_team(self, *, bot_team_id: str, actor_id: str):
        self.calls.append({"bot_team_id": bot_team_id, "actor_id": actor_id})
        values = {
            "team_1": (7, BotTeamStatus.ACTIVE, "team_rev_1"),
            "team_other_space": (8, BotTeamStatus.ACTIVE, "team_rev_2"),
            "team_archived": (7, BotTeamStatus.ARCHIVED, "team_rev_3"),
            "team_unpublished": (7, BotTeamStatus.ACTIVE, None),
        }
        if bot_team_id not in values:
            raise TodoTemplateValidationError("Bot team not found")
        space_id, status, revision_id = values[bot_team_id]
        return SimpleNamespace(
            bot_team=SimpleNamespace(
                bot_team_id=bot_team_id,
                space_id=space_id,
                status=status,
                published_revision_id=revision_id,
            ),
            revisions=(),
        )


class _Repository:
    def __init__(self) -> None:
        self.rules: dict[str, TodoAutoImportRuleRecord] = {}
        self.progress: list[TodoAutoImportProgressRecord] = []
        self.checkpoint_calls: list[TodoAutoImportCheckpoint] = []
        self.complete_scan_calls: list[dict[str, Any]] = []
        self.checkpoint_failure = False

    def create_rule(self, **kwargs: Any) -> TodoAutoImportRuleRecord:
        rule = TodoAutoImportRuleRecord(
            rule_id=f"rule_{len(self.rules) + 1}",
            space_id=kwargs["space_id"],
            name=kwargs["name"],
            source_container_ids=kwargs["source_container_ids"],
            filter_text=kwargs["filter_text"],
            bot_id=kwargs["bot_id"],
            scheduler_bot_id=kwargs["scheduler_bot_id"],
            trigger_interval_seconds=kwargs["trigger_interval_seconds"],
            schedule_type=kwargs["schedule_type"],
            cron_expression=kwargs["cron_expression"],
            timeout_secs=kwargs["timeout_secs"],
            status=TodoAutoImportRuleStatus.ENABLED,
            cursor_updated_at=None,
            created_by=kwargs["created_by"],
            created_at=NOW,
            updated_at=NOW,
        )
        self.rules[rule.rule_id] = rule
        return rule

    def get_rule(self, *, rule_id: str) -> TodoAutoImportRuleRecord:
        return self.rules[rule_id]

    def get_owned_rule(
        self, *, rule_id: str, created_by: str
    ) -> TodoAutoImportRuleRecord:
        rule = self.rules[rule_id]
        if rule.created_by != created_by:
            raise TodoAutoImportRuleNotFoundError("automatic import rule not found")
        return rule

    def list_rules(self, **kwargs: Any) -> tuple[TodoAutoImportRuleRecord, ...]:
        return tuple(
            rule
            for rule in self.rules.values()
            if (kwargs["space_id"] is None or rule.space_id == kwargs["space_id"])
            and (kwargs["status"] is None or rule.status is kwargs["status"])
        )

    def list_active_rules(self, **kwargs: Any) -> tuple[TodoAutoImportRuleRecord, ...]:
        return tuple(
            rule
            for rule in self.rules.values()
            if rule.status is TodoAutoImportRuleStatus.ENABLED
            and (kwargs["space_id"] is None or rule.space_id == kwargs["space_id"])
        )

    def update_rule(self, **kwargs: Any) -> TodoAutoImportRuleRecord:
        rule = self.get_owned_rule(
            rule_id=kwargs["rule_id"],
            created_by=kwargs["created_by"],
        )
        updated = replace(
            rule,
            name=kwargs["name"] or rule.name,
            source_container_ids=kwargs["source_container_ids"]
            or rule.source_container_ids,
            filter_text=kwargs["filter_text"] or rule.filter_text,
            bot_id=kwargs["bot_id"] or rule.bot_id,
            scheduler_bot_id=kwargs["scheduler_bot_id"] or rule.scheduler_bot_id,
            trigger_interval_seconds=(
                kwargs["trigger_interval_seconds"] or rule.trigger_interval_seconds
            ),
            cron_expression=kwargs["cron_expression"] or rule.cron_expression,
            schedule_type=kwargs["schedule_type"] or rule.schedule_type,
            timeout_secs=kwargs["timeout_secs"] or rule.timeout_secs,
            status=kwargs["status"] or rule.status,
        )
        self.rules[rule.rule_id] = updated
        return updated

    def record_checkpoint(self, **kwargs: Any) -> TodoAutoImportProgressRecord:
        if self.checkpoint_failure:
            raise RuntimeError("checkpoint store unavailable")
        checkpoint = kwargs["checkpoint"]
        self.checkpoint_calls.append(checkpoint)
        progress = TodoAutoImportProgressRecord(
            progress_id="progress_1",
            rule_id=kwargs["rule_id"],
            source_container_id=checkpoint.source_container_id,
            source_item_id=checkpoint.source_item_id,
            source_updated_at=checkpoint.source_updated_at,
            status=checkpoint.status,
            todo_id=checkpoint.todo_id,
            detail=checkpoint.detail,
            created_at=NOW,
            updated_at=NOW,
        )
        self.progress.append(progress)
        return progress

    def complete_scan(self, **kwargs: Any) -> TodoAutoImportRuleRecord:
        rule = self.get_rule(rule_id=kwargs["rule_id"])
        self.complete_scan_calls.append(kwargs)
        updated = replace(rule, cursor_updated_at=kwargs["cursor_updated_at"])
        self.rules[rule.rule_id] = updated
        return updated

    def list_progress(self, **kwargs: Any) -> tuple[TodoAutoImportProgressRecord, ...]:
        return tuple(self.progress[: kwargs["limit"]])


class _ProductCreation:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.duplicate = False
        self.failure = False

    def create_todo(self, **kwargs: Any) -> TodoRecord:
        self.calls.append(kwargs)
        if self.duplicate:
            raise TodoSourceAlreadyImportedError("existing_todo")
        if self.failure:
            raise RuntimeError("provider unavailable")
        executor = kwargs["executor"]
        owner = kwargs["owner"]
        return TodoRecord(
            todo_id="todo_1",
            space_id=kwargs["space_id"],
            title=kwargs["title"],
            description=kwargs["description"],
            bot_id="",
            bot_name="",
            status=TodoStatus.NOT_STARTED,
            collab_context_id=None,
            created_by=kwargs["actor_id"],
            created_at=NOW,
            updated_at=NOW,
            template_id=executor.id,
            template_version_id=executor.revision_id,
            owner_id=owner.user_id,
            owner_name=owner.user_name,
        )


def _service() -> tuple[TodoAutoImportService, _Repository, _Access, _ProductCreation]:
    service, repository, access, todos, _members = _service_with_members()
    return service, repository, access, todos


def _service_with_members() -> tuple[
    TodoAutoImportService, _Repository, _Access, _ProductCreation, _SpaceMembers
]:
    repository = _Repository()
    access = _Access()
    members = _SpaceMembers()
    todos = _ProductCreation()
    return (
        TodoAutoImportService(
            repository,
            access,
            members,
            _Bots(),
            _BotTeams(),
            todos,
        ),
        repository,
        access,
        todos,
        members,
    )


def _checkpoint(**overrides: Any) -> TodoAutoImportCheckpoint:
    values = {
        "source_container_id": "W1",
        "source_item_id": "item_1",
        "source_updated_at": NOW,
        "status": TodoAutoImportProgressStatus.IMPORTED,
        "todo_id": "todo_1",
        "detail": "created",
    }
    values.update(overrides)
    return TodoAutoImportCheckpoint(**values)


def _source(**overrides: Any) -> TodoSourceInput:
    values = {
        "source_type": "dima",
        "container_id": "W1",
        "item_id": "item_1",
        "url": None,
        "updated_at": NOW.isoformat(),
        "metadata": {
            "processor_id": "user_2",
            "processor_name": "Dima 负责人",
        },
    }
    values.update(overrides)
    return TodoSourceInput(**values)


def test_create_update_and_active_list_validate_space_and_bot_scope() -> None:
    service, repository, _, _ = _service()

    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1", "W1", "P1"),
        filter_text=" 只导入高优任务 ",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )
    assert rule.source_container_ids == ("W1", "P1")
    assert rule.filter_text == "只导入高优任务"
    assert rule.trigger_interval_seconds == 1800
    assert rule.schedule_type is TodoAutoImportScheduleType.INTERVAL
    assert rule.cron_expression == "*/30 * * * *"
    assert rule.timeout_secs == 1800
    assert service.list_active_rules() == (rule,)

    renamed = service.update_rule(
        rule_id=rule.rule_id,
        actor_id="user_1",
        name="重命名自动导入",
    )
    assert renamed.name == "重命名自动导入"

    updated = service.update_rule(
        rule_id=rule.rule_id,
        actor_id="user_1",
        trigger_interval_seconds=3600,
        schedule_type=TodoAutoImportScheduleType.CRON,
        cron_expression="0 9 * * 1-5",
        timeout_secs=3600,
        status="disabled",
    )
    assert updated.status is TodoAutoImportRuleStatus.DISABLED
    assert updated.trigger_interval_seconds == 3600
    assert updated.schedule_type is TodoAutoImportScheduleType.CRON
    assert updated.cron_expression == "0 9 * * 1-5"
    assert updated.timeout_secs == 3600
    assert service.list_active_rules() == ()

    with pytest.raises(TodoTemplateValidationError):
        service.update_rule(
            rule_id=rule.rule_id,
            actor_id="user_1",
            bot_id="other_bot",
        )
    assert repository.rules[rule.rule_id].bot_id == "team_1"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("trigger_interval_seconds", 0, "trigger_interval_seconds"),
        ("trigger_interval_seconds", 86_401, "trigger_interval_seconds"),
        ("cron_expression", "not-a-cron", "cron_expression"),
    ],
)
def test_rule_schedule_validation(field: str, value: object, message: str) -> None:
    service, _, _, _ = _service()
    kwargs = {
        "space_id": 7,
        "actor_id": "user_1",
        "name": "自动导入",
        "source_container_ids": ("W1",),
        "filter_text": "all",
        "bot_id": "team_1",
        "scheduler_bot_id": "scheduler_bot",
        field: value,
    }

    with pytest.raises(ValidationError, match=message):
        service.create_rule(**kwargs)


@pytest.mark.parametrize(
    ("scheduler_bot_id", "error_type"),
    [
        ("other_space_scheduler", TodoBotScopeError),
        ("ambiguous_scheduler", TodoBotAmbiguousError),
    ],
)
def test_rule_scheduler_must_be_uniquely_available_in_space(
    scheduler_bot_id: str,
    error_type: type[Exception],
) -> None:
    service, _, _, _ = _service()

    with pytest.raises(error_type):
        service.create_rule(
            name="自动导入",
            space_id=7,
            actor_id="user_1",
            source_container_ids=("W1",),
            filter_text="all",
            bot_id="team_1",
            scheduler_bot_id=scheduler_bot_id,
        )


def test_cross_space_member_list_hides_rules_after_membership_is_lost() -> None:
    service, repository, access, _ = _service()
    visible = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )
    repository.rules["rule_hidden"] = replace(
        visible, rule_id="rule_hidden", space_id=8
    )

    assert service.list_rules(actor_id="user_1") == (visible,)
    access.roles[7] = None
    assert service.list_rules(actor_id="user_1") == ()


def test_member_sees_all_space_rules_but_edits_stay_creator_owned() -> None:
    service, repository, access, _ = _service()
    own = service.create_rule(
        name="我的自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )
    other = service.create_rule(
        name="同事的自动导入",
        space_id=7,
        actor_id="user_2",
        source_container_ids=("W2",),
        filter_text="bugs",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )
    repository.rules["rule_other_space"] = replace(
        other, rule_id="rule_other_space", space_id=8
    )

    assert service.list_rules(actor_id="user_3", space_id=7) == (own, other)
    assert set(service.list_rules(actor_id="user_3")) == {own, other}

    renamed = service.update_rule(
        rule_id=own.rule_id,
        actor_id="user_1",
        name="更新后的自动导入",
    )
    assert renamed.name == "更新后的自动导入"
    with pytest.raises(TodoAutoImportRuleNotFoundError):
        service.update_rule(
            rule_id=other.rule_id,
            actor_id="user_3",
            name="越权更新",
        )

    access.roles[7] = None
    with pytest.raises(ValidationError):
        service.list_rules(actor_id="user_3", space_id=7)


def test_checkpoint_and_progress_do_not_require_rule_owner() -> None:
    service, repository, _, _ = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.record_checkpoint(
        rule_id=rule.rule_id,
        checkpoint=_checkpoint(),
    )
    assert result.status is TodoAutoImportProgressStatus.IMPORTED
    assert service.list_progress(rule_id=rule.rule_id) == (result,)
    assert repository.checkpoint_calls == [_checkpoint()]


def test_checkpoint_validates_outcome_container_and_aware_times() -> None:
    service, _, _, _ = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    invalid = [
        _checkpoint(source_container_id="P9"),
        _checkpoint(status=TodoAutoImportProgressStatus.IMPORTED, todo_id=None),
        _checkpoint(source_updated_at=NOW.replace(tzinfo=None)),
        _checkpoint(status="unknown"),
    ]
    for checkpoint in invalid:
        with pytest.raises(ValidationError):
            service.record_checkpoint(rule_id=rule.rule_id, checkpoint=checkpoint)


def test_failed_checkpoint_may_omit_todo() -> None:
    service, repository, _, _ = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    service.record_checkpoint(
        rule_id=rule.rule_id,
        checkpoint=_checkpoint(
            status=TodoAutoImportProgressStatus.FAILED,
            todo_id=None,
        ),
    )

    assert repository.checkpoint_calls[-1].todo_id is None


def test_progress_filter_rejects_naive_source_time() -> None:
    service, _, _, _ = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    with pytest.raises(ValidationError, match="timezone"):
        service.list_progress(
            rule_id=rule.rule_id,
            source_updated_at=NOW.replace(tzinfo=None),
        )


def test_any_rule_reader_can_create_with_rule_owned_scope() -> None:
    service, _, _, todos = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.create_todo_from_rule(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Created by an external Agent",
        source=_source(),
    )

    assert result.todo_id == "todo_1"
    assert todos.calls == [
        {
            "space_id": 7,
            "actor_id": "user_1",
            "title": "Imported task",
            "description": "Created by an external Agent",
            "executor": TodoExecutorSelection(
                type=TodoExecutorKind.BOT_TEAM,
                id="team_1",
                revision_id="team_rev_1",
            ),
            "owner": TodoOwnerInput(
                user_id="user_2",
                user_name="Dima 负责人",
            ),
            "source": _source(import_mode="automatic"),
        }
    ]


def test_auto_import_adds_dima_processor_as_plain_space_member() -> None:
    service, _, _, _, members = _service_with_members()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Created by an external Agent",
        source=_source(),
    )

    assert result.status is TodoAutoImportProgressStatus.IMPORTED
    assert members.calls == [
        {
            "space_id": 7,
            "actor_id": "user_1",
            "user_id": "user_2",
            "role": SpaceRole.MEMBER,
        }
    ]


def test_auto_import_does_not_readd_existing_space_member() -> None:
    service, _, access, _, members = _service_with_members()
    access.member_roles[(7, "user_2")] = SpaceRole.MEMBER
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Created by an external Agent",
        source=_source(),
    )

    assert result.status is TodoAutoImportProgressStatus.IMPORTED
    assert members.calls == []


def test_auto_import_adds_only_processor_and_never_participants() -> None:
    service, _, _, _, members = _service_with_members()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Created by an external Agent",
        source=_source(
            metadata={
                "processor_id": "user_2",
                "processor_name": "Dima 负责人",
                "participants_json": '[{"user_id":"user_3","user_name":"参与者"}]',
            }
        ),
    )

    assert result.status is TodoAutoImportProgressStatus.IMPORTED
    assert members.calls == [
        {
            "space_id": 7,
            "actor_id": "user_1",
            "user_id": "user_2",
            "role": SpaceRole.MEMBER,
        }
    ]


def test_auto_import_member_failure_does_not_block_process_item() -> None:
    service, _, _, todos, members = _service_with_members()
    members.failure = True
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Created by an external Agent",
        source=_source(
            metadata={
                "processor_id": "external_owner",
                "processor_name": "空间外负责人",
            }
        ),
    )

    assert result.status is TodoAutoImportProgressStatus.IMPORTED
    assert result.todo_id == "todo_1"
    assert len(todos.calls) == 1
    assert members.calls == [
        {
            "space_id": 7,
            "actor_id": "user_1",
            "user_id": "external_owner",
            "role": SpaceRole.MEMBER,
        }
    ]


def test_public_rule_todo_creation_does_not_provision_space_membership() -> None:
    service, _, _, todos, members = _service_with_members()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    service.create_todo_from_rule(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Created by an external Agent",
        source=_source(
            metadata={
                "processor_id": "external_owner",
                "processor_name": "空间外负责人",
            }
        ),
    )

    assert len(todos.calls) == 1
    assert members.calls == []


def test_process_item_duplicate_does_not_provision_space_membership() -> None:
    service, _, _, todos, members = _service_with_members()
    todos.duplicate = True
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Created by an external Agent",
        source=_source(),
    )

    assert result.status is TodoAutoImportProgressStatus.DUPLICATE
    assert members.calls == []


def test_process_item_provisions_membership_before_checkpoint_failure() -> None:
    service, repository, _, todos, members = _service_with_members()
    repository.checkpoint_failure = True
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    with pytest.raises(RuntimeError, match="checkpoint store unavailable"):
        service.process_item(
            rule_id=rule.rule_id,
            title="Imported task",
            description="Created by an external Agent",
            source=_source(),
        )

    assert len(todos.calls) == 1
    assert members.calls == [
        {
            "space_id": 7,
            "actor_id": "user_1",
            "user_id": "user_2",
            "role": SpaceRole.MEMBER,
        }
    ]

    # Documented retry: source uniqueness returns the Todo already created by
    # the failed checkpoints attempt; membership is not provisioned twice.
    repository.checkpoint_failure = False
    todos.duplicate = True
    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Created by an external Agent",
        source=_source(),
    )

    assert result.status is TodoAutoImportProgressStatus.DUPLICATE
    assert len(members.calls) == 1


def test_process_item_member_failure_still_records_import_checkpoint() -> None:
    service, repository, _, todos, members = _service_with_members()
    members.failure = True
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Prepared by the scheduler Bot",
        source=_source(),
    )

    assert result.status is TodoAutoImportProgressStatus.IMPORTED
    assert result.todo_id == "todo_1"
    assert len(todos.calls) == 1
    assert repository.checkpoint_calls == [_checkpoint()]
    assert members.calls == [
        {
            "space_id": 7,
            "actor_id": "user_1",
            "user_id": "user_2",
            "role": SpaceRole.MEMBER,
        }
    ]


@pytest.mark.parametrize("missing_field", ["processor_id", "processor_name"])
def test_create_from_rule_requires_dima_processor_identity(
    missing_field: str,
) -> None:
    service, _, _, todos = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )
    metadata = dict(_source().metadata)
    metadata.pop(missing_field)

    with pytest.raises(ValidationError, match=missing_field):
        service.create_todo_from_rule(
            rule_id=rule.rule_id,
            title="Imported task",
            description="Created by an external Agent",
            source=_source(metadata=metadata),
        )

    assert todos.calls == []


def test_create_from_rule_keeps_non_member_dima_processor_as_owner() -> None:
    service, _, _, todos = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    service.create_todo_from_rule(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Created by an external Agent",
        source=_source(
            metadata={
                "processor_id": "external_owner",
                "processor_name": "空间外负责人",
            }
        ),
    )

    assert todos.calls[-1]["owner"] == TodoOwnerInput(
        user_id="external_owner",
        user_name="空间外负责人",
    )


@pytest.mark.parametrize(
    ("raw_name", "display_name"),
    [
        ("郭科(持续)", "持续"),
        ("郭科（持续）", "持续"),
        ("空间外负责人", "空间外负责人"),
    ],
)
def test_create_from_rule_falls_back_to_processor_display_name(
    raw_name: str,
    display_name: str,
) -> None:
    service, _, _, todos = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    service.create_todo_from_rule(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Created by an external Agent",
        source=_source(
            metadata={
                "processor_id": "external_owner",
                "processor_name": raw_name,
            }
        ),
    )

    assert todos.calls[-1]["owner"] == TodoOwnerInput(
        user_id="external_owner",
        user_name=display_name,
    )
    assert todos.calls[-1]["source"].metadata["processor_name"] == raw_name


def test_create_from_rule_preserves_skill_supplied_participants() -> None:
    service, _, _, todos = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )
    participants_json = json.dumps(
        [{"user_id": "149848", "user_name": "王五"}],
        ensure_ascii=False,
        separators=(",", ":"),
    )

    service.create_todo_from_rule(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Clean Dima work-item content",
        source=_source(
            metadata={
                "processor_id": "user_2",
                "processor_name": "Dima 负责人",
                "participants_json": participants_json,
            }
        ),
    )

    assert todos.calls[-1]["source"].metadata == {
        "processor_id": "user_2",
        "processor_name": "Dima 负责人",
        "participants_json": participants_json,
    }


def test_process_item_creates_todo_and_checkpoint_in_one_service_call() -> None:
    service, repository, _, _ = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Prepared by the scheduler Bot",
        source=_source(),
    )

    assert result.status is TodoAutoImportProgressStatus.IMPORTED
    assert result.todo_id == "todo_1"
    assert repository.checkpoint_calls == [_checkpoint()]


def test_complete_scan_sets_rule_watermark_and_rejects_disabled_rules() -> None:
    service, repository, _, _ = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.complete_scan(
        rule_id=rule.rule_id,
        cursor_updated_at=NOW,
    )
    assert result.cursor_updated_at == NOW
    assert repository.complete_scan_calls == [
        {"rule_id": rule.rule_id, "cursor_updated_at": NOW}
    ]

    with pytest.raises(ValidationError):
        service.complete_scan(
            rule_id=rule.rule_id,
            cursor_updated_at=NOW.replace(tzinfo=None),
        )

    service.update_rule(
        rule_id=rule.rule_id,
        actor_id="user_1",
        status="disabled",
    )
    with pytest.raises(TodoAutoImportRuleDisabledError):
        service.complete_scan(
            rule_id=rule.rule_id,
            cursor_updated_at=NOW,
        )


def test_process_item_retry_after_duplicate_records_existing_todo() -> None:
    service, repository, _, todos = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )
    todos.duplicate = True

    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Prepared by the scheduler Bot",
        source=_source(),
    )

    assert result.status is TodoAutoImportProgressStatus.DUPLICATE
    assert result.todo_id == "existing_todo"
    assert repository.checkpoint_calls == [
        _checkpoint(
            status=TodoAutoImportProgressStatus.DUPLICATE,
            todo_id="existing_todo",
            detail="Dima item already imported",
        )
    ]


def test_process_item_failure_creates_failed_checkpoint() -> None:
    service, repository, _, todos = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )
    todos.failure = True

    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Prepared by the scheduler Bot",
        source=_source(),
    )

    assert result.status is TodoAutoImportProgressStatus.FAILED
    assert result.todo_id is None
    assert repository.checkpoint_calls[-1].detail.startswith(
        "RuntimeError: provider unavailable"
    )


def test_process_item_missing_dima_processor_creates_failed_checkpoint() -> None:
    service, repository, _, todos = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    result = service.process_item(
        rule_id=rule.rule_id,
        title="Imported task",
        description="Prepared by the scheduler Bot",
        source=_source(metadata={"processor_id": "user_2"}),
    )

    assert result.status is TodoAutoImportProgressStatus.FAILED
    assert result.todo_id is None
    assert "processor_name" in repository.checkpoint_calls[-1].detail
    assert todos.calls == []


def test_create_from_rule_rejects_disabled_or_unconfigured_source() -> None:
    service, repository, _, _ = _service()
    rule = service.create_rule(
        name="自动导入",
        space_id=7,
        actor_id="user_1",
        source_container_ids=("W1",),
        filter_text="all",
        bot_id="team_1",
        scheduler_bot_id="scheduler_bot",
    )

    with pytest.raises(ValidationError, match="not configured"):
        service.create_todo_from_rule(
            rule_id=rule.rule_id,
            title="Imported task",
            description="",
            source=_source(container_id="P9"),
        )

    repository.rules[rule.rule_id] = replace(
        rule, status=TodoAutoImportRuleStatus.DISABLED
    )
    with pytest.raises(TodoAutoImportRuleDisabledError):
        service.create_todo_from_rule(
            rule_id=rule.rule_id,
            title="Imported task",
            description="",
            source=_source(),
        )


@pytest.mark.parametrize(
    ("bot_id", "error_type"),
    [
        ("team_other_space", TodoTemplateValidationError),
        ("team_archived", TodoTemplateStateConflictError),
        ("team_unpublished", TodoTemplateStateConflictError),
    ],
)
def test_rule_executor_must_be_active_published_bot_team(
    bot_id: str,
    error_type: type[Exception],
) -> None:
    service, _, _, _ = _service()

    with pytest.raises(error_type):
        service.create_rule(
            name="自动导入",
            space_id=7,
            actor_id="user_1",
            source_container_ids=("W1",),
            filter_text="all",
            bot_id=bot_id,
            scheduler_bot_id="scheduler_bot",
        )
