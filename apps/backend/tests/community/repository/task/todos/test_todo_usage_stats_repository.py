from __future__ import annotations

from datetime import date

from agentclaw.community.core.repository.implementations.task.todos.todo_usage_stats_repository import (
    TodoUsageStatsRepository,
)
from agentclaw.community.core.task.todos.usage_stats_models import (
    TodoUsageAction,
    TodoUsageDimension,
    TodoUsageEventWrite,
    TodoUsageQuery,
)

DAY = date(2026, 12, 21)
NEXT_DAY = date(2026, 12, 22)


def _event(
    *,
    event_id: str,
    action: TodoUsageAction,
    user_id: str,
    space_id: int = 7,
    todo_id: str | None = None,
    event_date: date = DAY,
    client_event_id: str | None = None,
) -> TodoUsageEventWrite:
    return TodoUsageEventWrite(
        event_id=event_id,
        action=action,
        space_id=space_id,
        user_id=user_id,
        event_date=event_date,
        todo_id=todo_id,
        client_event_id=client_event_id,
    )


def test_add_event_is_idempotent_by_client_event_id(db):
    repo = TodoUsageStatsRepository(db)
    first = repo.add_event(
        event=_event(
            event_id="todouse_first",
            action=TodoUsageAction.LIST_VIEW,
            user_id="user_1",
            client_event_id="client_list_1",
        )
    )
    retry = repo.add_event(
        event=_event(
            event_id="todouse_retry",
            action=TodoUsageAction.LIST_VIEW,
            user_id="user_1",
            client_event_id="client_list_1",
        )
    )

    assert retry.event_id == first.event_id

    result = repo.aggregate(
        query=TodoUsageQuery(
            date_from=DAY,
            date_to=DAY,
            dimensions=(TodoUsageDimension.ACTION,),
        )
    )
    assert result.total_pv == 1
    assert result.total_uv == 1


def test_aggregate_pv_uv_by_all_supported_dimensions(db):
    repo = TodoUsageStatsRepository(db)
    for event in (
        _event(event_id="e1", action=TodoUsageAction.LIST_VIEW, user_id="user_1"),
        _event(event_id="e2", action=TodoUsageAction.LIST_VIEW, user_id="user_1"),
        _event(event_id="e3", action=TodoUsageAction.LIST_VIEW, user_id="user_2"),
        _event(
            event_id="e4",
            action=TodoUsageAction.DETAIL_VIEW,
            user_id="user_1",
            todo_id="todo_a",
        ),
        _event(
            event_id="e5",
            action=TodoUsageAction.DETAIL_VIEW,
            user_id="user_2",
            space_id=8,
            todo_id="todo_b",
        ),
        _event(
            event_id="e6",
            action=TodoUsageAction.SEARCH,
            user_id="user_2",
            event_date=NEXT_DAY,
        ),
    ):
        repo.add_event(event=event)

    by_action = repo.aggregate(
        query=TodoUsageQuery(
            date_from=DAY,
            date_to=NEXT_DAY,
            dimensions=(TodoUsageDimension.ACTION,),
        )
    )
    buckets = {(bucket.action, bucket.pv, bucket.uv) for bucket in by_action.buckets}
    assert buckets == {
        (TodoUsageAction.LIST_VIEW, 3, 2),
        (TodoUsageAction.DETAIL_VIEW, 2, 2),
        (TodoUsageAction.SEARCH, 1, 1),
    }
    assert by_action.total_pv == 6
    assert by_action.total_uv == 2

    by_space_and_date = repo.aggregate(
        query=TodoUsageQuery(
            date_from=DAY,
            date_to=NEXT_DAY,
            dimensions=(TodoUsageDimension.DATE, TodoUsageDimension.SPACE),
        )
    )
    assert {
        (bucket.event_date, bucket.space_id, bucket.pv, bucket.uv)
        for bucket in by_space_and_date.buckets
    } == {
        (DAY, 7, 4, 2),
        (DAY, 8, 1, 1),
        (NEXT_DAY, 7, 1, 1),
    }

    by_todo = repo.aggregate(
        query=TodoUsageQuery(
            date_from=DAY,
            date_to=NEXT_DAY,
            dimensions=(TodoUsageDimension.TODO,),
            action=TodoUsageAction.DETAIL_VIEW,
        )
    )
    assert {
        (bucket.todo_id, bucket.pv, bucket.uv) for bucket in by_todo.buckets
    } == {("todo_a", 1, 1), ("todo_b", 1, 1)}


def test_aggregate_supports_filters_and_module_summary(db):
    repo = TodoUsageStatsRepository(db)
    repo.add_event(
        event=_event(
            event_id="e1",
            action=TodoUsageAction.CREATE,
            user_id="user_1",
            space_id=7,
        )
    )
    repo.add_event(
        event=_event(
            event_id="e2",
            action=TodoUsageAction.CREATE,
            user_id="user_2",
            space_id=7,
        )
    )
    repo.add_event(
        event=_event(
            event_id="e3",
            action=TodoUsageAction.DIMA_IMPORT,
            user_id="user_1",
            space_id=7,
        )
    )
    repo.add_event(
        event=_event(
            event_id="e4",
            action=TodoUsageAction.CREATE,
            user_id="user_3",
            space_id=8,
        )
    )

    filtered = repo.aggregate(
        query=TodoUsageQuery(
            date_from=DAY,
            date_to=DAY,
            dimensions=(),
            action=TodoUsageAction.CREATE,
            space_id=7,
        )
    )
    assert filtered.total_pv == 2
    assert filtered.total_uv == 2
    assert len(filtered.buckets) == 1
    assert filtered.buckets[0].pv == 2
    assert filtered.buckets[0].uv == 2
    assert filtered.buckets[0].action is None
    assert filtered.buckets[0].space_id is None
    assert filtered.buckets[0].event_date is None

    module = repo.aggregate(
        query=TodoUsageQuery(
            date_from=DAY,
            date_to=DAY,
            dimensions=(),
        )
    )
    assert module.total_pv == 4
    assert module.total_uv == 3


def test_aggregate_decodes_out_of_order_dimensions_correctly(db):
    repo = TodoUsageStatsRepository(db)
    repo.add_event(
        event=_event(
            event_id="e1",
            action=TodoUsageAction.LIST_VIEW,
            user_id="user_1",
            space_id=7,
        )
    )
    repo.add_event(
        event=_event(
            event_id="e2",
            action=TodoUsageAction.DETAIL_VIEW,
            user_id="user_2",
            space_id=8,
            todo_id="todo_b",
        )
    )

    action_then_date = repo.aggregate(
        query=TodoUsageQuery(
            date_from=DAY,
            date_to=DAY,
            dimensions=(TodoUsageDimension.ACTION, TodoUsageDimension.DATE),
        )
    )
    assert {
        (bucket.event_date, bucket.action, bucket.pv, bucket.uv)
        for bucket in action_then_date.buckets
    } == {
        (DAY, TodoUsageAction.LIST_VIEW, 1, 1),
        (DAY, TodoUsageAction.DETAIL_VIEW, 1, 1),
    }

    space_then_date = repo.aggregate(
        query=TodoUsageQuery(
            date_from=DAY,
            date_to=DAY,
            dimensions=(TodoUsageDimension.SPACE, TodoUsageDimension.DATE),
        )
    )
    assert {
        (bucket.event_date, bucket.space_id, bucket.pv, bucket.uv)
        for bucket in space_then_date.buckets
    } == {
        (DAY, 7, 1, 1),
        (DAY, 8, 1, 1),
    }
