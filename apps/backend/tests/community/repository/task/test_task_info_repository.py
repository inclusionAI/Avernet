from dataclasses import replace
from datetime import datetime

import pytest
from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.task.domain.models import Status
from agentclaw.community.core.task.repository.types import TaskInfoRecord
from agentclaw.community.core.repository.implementations.task.task_info_repository import (
    TaskInfoRepository,
)


def _record(task_id: str = "T-1", status: Status = Status.PENDING) -> TaskInfoRecord:
    return TaskInfoRecord(
        id=0,
        task_id=task_id,
        source_type="bot",
        owner_user_id="U-1",
        owner_bot_id="B-1",
        execution_config={"max_depth": 3},
        task_spec={"metadata": {"task_id": task_id, "title": "t", "instruction": "do"}},
        status=status,
    )


def test_insert_then_get_roundtrips(db):
    repo = TaskInfoRepository(db)
    stored = repo.insert(_record())
    assert stored.id > 0
    assert stored.task_id == "T-1"
    assert stored.status is Status.PENDING
    assert stored.task_spec["metadata"]["title"] == "t"
    assert stored.gmt_create is not None

    again = repo.get("T-1")
    assert again == stored


def test_duplicate_task_id_raises(db):
    repo = TaskInfoRepository(db)
    repo.insert(_record("T-1"))
    with pytest.raises(IntegrityError):
        repo.insert(_record("T-1"))


def test_update_status_returns_rowcount_truth(db):
    repo = TaskInfoRepository(db)
    repo.insert(_record("T-1", Status.PENDING))
    assert repo.update_status("T-1", Status.RUNNING) is True
    assert repo.get("T-1").status is Status.RUNNING
    assert repo.update_status("missing", Status.RUNNING) is False


def test_list_by_status(db):
    repo = TaskInfoRepository(db)
    repo.insert(_record("T-1", Status.PENDING))
    repo.insert(_record("T-2", Status.RUNNING))
    repo.insert(_record("T-3", Status.PENDING))
    pending = repo.list_by_status(Status.PENDING)
    assert {r.task_id for r in pending} == {"T-1", "T-3"}
    assert repo.list_by_status(Status.DONE) == []


def test_list_records_returns_full_records_and_filters(db):
    repo = TaskInfoRepository(db)
    repo.insert(_record("T-1", Status.PENDING))
    repo.insert(_record("T-2", Status.RUNNING))

    all_records = repo.list_records()
    assert [record.task_id for record in all_records] == ["T-2", "T-1"]
    assert all_records[0].task_spec["metadata"]["instruction"] == "do"

    running = repo.list_records([Status.RUNNING])
    assert [record.task_id for record in running] == ["T-2"]

    # 多值 status 集合(运行时态 IN 过滤):PENDING + RUNNING 全命中。
    two = repo.list_records([Status.PENDING, Status.RUNNING])
    assert {record.task_id for record in two} == {"T-1", "T-2"}


def test_list_records_filters_exact_task_ids(db):
    repo = TaskInfoRepository(db)
    repo.insert(_record("T-1"))
    repo.insert(_record("T-2"))
    repo.insert(_record("T-3", status=Status.RUNNING))
    repo.insert(
        TaskInfoRecord(
            id=0,
            task_id="other-owner-T-2",
            source_type="bot",
            owner_user_id="U-2",
            owner_bot_id="B-1",
            execution_config={},
            task_spec={},
            status=Status.PENDING,
        )
    )

    records = repo.list_records(owner_user_id="U-1", task_ids=["T-3", "missing", "T-1"])

    assert [record.task_id for record in records] == ["T-3", "T-1"]
    assert repo.list_records(owner_user_id="U-1", task_ids=[]) == repo.list_records(owner_user_id="U-1")
    records, total = repo.list_records_page(
        owner_user_id="U-1", task_ids=["T-1", "T-2"], page=1, page_size=10
    )

    assert total == 2
    assert {record.task_id for record in records} == {"T-1", "T-2"}


def test_list_records_keyword_filters_search_fields(db):
    repo = TaskInfoRepository(db)
    repo.insert(
        replace(
            _record("T-1"),
            task_spec={
                "context": {"title": "security report"},
                "goal": {"objective": "keep objective"},
            },
        )
    )
    repo.insert(
        replace(
            _record("T-2"),
            task_spec={
                "context": {"title": "finance report"},
                "goal": {"objective": "security guide"},
            },
        )
    )
    repo.insert(
        replace(
            _record("T-3"),
            source_type="api",
            task_spec={
                "context": {"title": "finance report"},
                "goal": {"objective": "finance audit"},
            },
        )
    )

    assert [record.task_id for record in repo.list_records(keyword="SECURITY")] == ["T-2", "T-1"]
    assert [record.task_id for record in repo.list_records(keyword="FINANCE")] == ["T-3", "T-2"]
    assert [record.task_id for record in repo.list_records(keyword="keep")] == ["T-1"]
    assert [record.task_id for record in repo.list_records(keyword="audit")] == ["T-3"]
    assert repo.list_records(keyword="missing") == []
    assert [record.task_id for record in repo.list_records(keyword="T-3")] == ["T-3"]
    assert {record.task_id for record in repo.list_records(keyword="B-1")} == {"T-3", "T-2", "T-1"}
    assert repo.list_records(keyword="api") == []
    assert [record.task_id for record in repo.list_records(keyword="  ")] == ["T-3", "T-2", "T-1"]


def test_list_records_keyword_matches_unescaped_json_text(db):
    repo = TaskInfoRepository(db)
    repo.insert(
        replace(
            _record("T-1"),
            task_spec={
                "context": {"title": "特征计算NPE报错排查"},
                "goal": {"objective": "排查 SimpleEL 脚本 1216130231 特征计算 NPE 报错的根因"},
            },
        )
    )

    assert [record.task_id for record in repo.list_records(keyword="特征计算")] == ["T-1"]
    assert [record.task_id for record in repo.list_records(keyword="SimpleEL")] == ["T-1"]
    assert [record.task_id for record in repo.list_records(keyword="处理建议")] == []


def test_list_records_page_keyword_filters_before_pagination(db):
    repo = TaskInfoRepository(db)
    repo.insert(
        replace(
            _record("T-1"),
            task_spec={"context": {"title": "primary report"}, "goal": {"objective": "x"}},
        )
    )
    repo.insert(
        replace(
            _record("T-2"),
            task_spec={"context": {"title": "x"}, "goal": {"objective": "primary guide"}},
        )
    )
    repo.insert(
        replace(
            _record("T-3"),
            task_spec={"context": {"title": "finance report"}, "goal": {"objective": "x"}},
        )
    )

    records, total = repo.list_records_page(page=1, page_size=1, keyword="primary")

    assert total == 2
    assert [record.task_id for record in records] == ["T-2"]


def test_list_records_filters_owner(db):
    repo = TaskInfoRepository(db)
    repo.insert(_record("T-1"))
    other = _record("T-2")
    repo.insert(TaskInfoRecord(
        id=other.id,
        task_id=other.task_id,
        source_type=other.source_type,
        owner_user_id="U-2",
        owner_bot_id=other.owner_bot_id,
        execution_config=other.execution_config,
        task_spec=other.task_spec,
        status=other.status,
    ))

    records = repo.list_records(owner_user_id="U-1")

    assert [record.task_id for record in records] == ["T-1"]


def test_list_records_page_filters_and_returns_total(db):
    repo = TaskInfoRepository(db)
    repo.insert(_record("T-1", Status.PENDING))
    repo.insert(_record("T-2", Status.RUNNING))
    third = _record("T-3", Status.RUNNING)
    repo.insert(TaskInfoRecord(
        id=third.id,
        task_id=third.task_id,
        source_type=third.source_type,
        owner_user_id="U-2",
        owner_bot_id=third.owner_bot_id,
        execution_config=third.execution_config,
        task_spec=third.task_spec,
        status=third.status,
    ))

    records, total = repo.list_records_page(
        [Status.RUNNING],
        owner_user_id="U-1",
        page=1,
        page_size=1,
    )

    assert total == 1
    assert [record.task_id for record in records] == ["T-2"]


def test_list_running_relay_filters_scope_and_creation_window(
    db, monkeypatch
) -> None:
    from datetime import datetime, timedelta

    from agentclaw.community.core.repository.implementations.task import task_info_repository
    from agentclaw.community.core.task.repository.models import TaskInfoModel

    monkeypatch.setattr(task_info_repository, "get_current_env", lambda: "pre")
    monkeypatch.setattr(
        task_info_repository, "get_current_executor_app", lambda: "agentclawengine"
    )
    repo = TaskInfoRepository(db)
    now = datetime.now()

    repo.insert(replace(
        _record("T-RELAY-OLD", Status.RUNNING),
        execution_config={"orchestration_mode": "relay"},
        env="pre",
        executor_app="agentclawengine",
    ))
    repo.insert(replace(
        _record("T-RELAY-NEW", Status.RUNNING),
        execution_config={"orchestration_mode": "relay"},
        env="pre",
        executor_app="agentclawengine",
    ))
    repo.insert(replace(
        _record("T-CENTRALIZED", Status.RUNNING),
        execution_config={"orchestration_mode": "centralized"},
        env="pre",
        executor_app="agentclawengine",
    ))
    repo.insert(replace(
        _record("T-PENDING-RELAY", Status.PENDING),
        execution_config={"orchestration_mode": "relay"},
        env="pre",
        executor_app="agentclawengine",
    ))
    repo.insert(replace(
        _record("T-OTHER-ENV", Status.RUNNING),
        execution_config={"orchestration_mode": "relay"},
        env="prod",
        executor_app="agentclawengine",
    ))
    repo.insert(replace(
        _record("T-OTHER-APP", Status.RUNNING),
        execution_config={"orchestration_mode": "relay"},
        env="pre",
        executor_app="agentclaw",
    ))

    with db.orm_session() as session:
        old = session.query(TaskInfoModel).filter_by(task_id="T-RELAY-OLD").one()
        old.gmt_create = now - timedelta(days=31)
    records = repo.list_running_relay(created_since=now - timedelta(days=30))

    assert [record.task_id for record in records] == ["T-RELAY-NEW"]


def _set_task_times(db, task_id: str, *, created: datetime, modified: datetime) -> None:
    from agentclaw.community.core.task.repository.models import TaskInfoModel

    with db.orm_session() as session:
        row = session.query(TaskInfoModel).filter_by(task_id=task_id).one()
        row.gmt_create = created
        row.gmt_modified = modified


def test_list_records_orders_by_create_time_by_default(db):
    from datetime import datetime

    repo = TaskInfoRepository(db)
    for tid in ("T-NEW", "T-OLD"):
        repo.insert(_record(tid, Status.PENDING))
    base = datetime(2026, 8, 22, 10, 0, 0)
    _set_task_times(db, "T-OLD", created=base, modified=base)
    _set_task_times(db, "T-NEW", created=base.replace(hour=11), modified=base.replace(hour=11))

    assert [record.task_id for record in repo.list_records()] == ["T-NEW", "T-OLD"]
    page, total = repo.list_records_page(page=1, page_size=1)
    assert total == 2
    assert [record.task_id for record in page] == ["T-NEW"]


def test_list_records_orders_by_finish_time_and_puts_unfinished_last(db):
    from datetime import datetime

    repo = TaskInfoRepository(db)
    repo.insert(_record("T-DONE-OLD", Status.DONE))
    repo.insert(_record("T-SUCCESS-NEW", Status.SUCCESS))
    repo.insert(_record("T-RUNNING", Status.RUNNING))
    repo.insert(_record("T-PENDING", Status.PENDING))
    base = datetime(2026, 8, 22, 9, 0, 0)
    _set_task_times(db, "T-DONE-OLD", created=base, modified=base.replace(hour=10))
    _set_task_times(db, "T-SUCCESS-NEW", created=base, modified=base.replace(hour=12))
    _set_task_times(db, "T-RUNNING", created=base.replace(hour=11), modified=base.replace(hour=11))
    _set_task_times(db, "T-PENDING", created=base.replace(hour=8), modified=base.replace(hour=8))

    records = repo.list_records(sort_by="finish_time")
    assert [record.task_id for record in records][:2] == ["T-SUCCESS-NEW", "T-DONE-OLD"]
    assert {record.task_id for record in records[2:]} == {"T-RUNNING", "T-PENDING"}

    page, total = repo.list_records_page(sort_by="finish_time", page=2, page_size=2)
    assert total == 4
    assert {record.task_id for record in page} == {"T-RUNNING", "T-PENDING"}


def test_list_records_combines_keyword_status_and_finish_time_sort(db):
    from datetime import datetime

    repo = TaskInfoRepository(db)
    repo.insert(replace(
        _record("T-DONE-MATCH-OLD", Status.DONE),
        task_spec={"context": {"title": "monthly report"}},
    ))
    repo.insert(replace(
        _record("T-DONE-MATCH-NEW", Status.SUCCESS),
        task_spec={"context": {"title": "Monthly Report"}},
    ))
    repo.insert(replace(
        _record("T-DONE-OTHER", Status.DONE),
        task_spec={"context": {"title": "unrelated"}},
    ))
    repo.insert(replace(
        _record("T-RUNNING-MATCH", Status.RUNNING),
        task_spec={"context": {"title": "monthly report"}},
    ))
    base = datetime(2026, 8, 22, 9, 0, 0)
    _set_task_times(db, "T-DONE-MATCH-OLD", created=base, modified=base.replace(hour=10))
    _set_task_times(db, "T-DONE-MATCH-NEW", created=base, modified=base.replace(hour=12))
    _set_task_times(db, "T-DONE-OTHER", created=base, modified=base.replace(hour=11))
    _set_task_times(db, "T-RUNNING-MATCH", created=base, modified=base.replace(hour=13))

    records = repo.list_records(
        [Status.DONE, Status.SUCCESS],
        keyword="REPORT",
        sort_by="finish_time",
    )

    assert [record.task_id for record in records] == ["T-DONE-MATCH-NEW", "T-DONE-MATCH-OLD"]
