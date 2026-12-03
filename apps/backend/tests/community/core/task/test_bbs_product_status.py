"""BBS 产品状态只读投影契约测试。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from agentclaw.community.adapters.http.task.schemas import (
    bbs_task_overview_to_dto,
)
from agentclaw.community.core.task.bbs_product_status import (
    BbsProductStatus,
    BbsStatusGroup,
    BbsTaskAction,
    allowed_actions,
    is_terminal,
    project_bbs_product_status,
    status_group,
    transition_target,
)
from agentclaw.community.core.task.domain.models import Status
from agentclaw.community.core.task.repository.types import BbsTaskOverviewRecord


@pytest.mark.parametrize(
    ("runtime", "expected"),
    [
        (Status.PENDING, BbsProductStatus.OPEN),
        (Status.PLANNING, BbsProductStatus.ASSIGNED),
        (Status.RUNNING, BbsProductStatus.IN_PROGRESS),
        (Status.DONE, BbsProductStatus.IN_REVIEW),
        (Status.SUCCESS, BbsProductStatus.COMPLETED),
        (Status.HUNG, BbsProductStatus.OPEN),
        (Status.CANCELLED, BbsProductStatus.CANCELLED),
    ],
)
def test_runtime_status_projects_to_product_status(runtime, expected):
    projection = project_bbs_product_status(runtime)
    assert projection is not None
    assert projection.status is expected
    assert projection.source == "runtime"


def test_failed_projects_to_rejected_when_acceptance_failed():
    projection = project_bbs_product_status(
        Status.FAILED, acceptance_result={"verdict": "FAILED"}
    )
    assert projection is not None
    assert projection.status is BbsProductStatus.REJECTED
    assert projection.is_terminal is True


def test_failed_projects_to_blocked_without_acceptance_rejection():
    projection = project_bbs_product_status(
        Status.FAILED, acceptance_result={"verdict": "PASS"}
    )
    assert projection is not None
    assert projection.status is BbsProductStatus.BLOCKED
    assert projection.is_terminal is False


@pytest.mark.parametrize("explicit", [status.value for status in BbsProductStatus])
def test_explicit_product_status_wins_for_all_twelve_states(explicit):
    projection = project_bbs_product_status(
        Status.RUNNING, extend_props={"bbs_product_status": explicit}
    )
    assert projection is not None
    assert projection.status.value == explicit
    assert projection.source == "explicit"


@pytest.mark.parametrize(
    ("props", "expected"),
    [
        ({"bbs_duplicate_of": "task-origin"}, BbsProductStatus.DUPLICATE),
        ({"bbs_defer_until": "2026-12-10"}, BbsProductStatus.DEFERRED),
        ({"bbs_suspended": True}, BbsProductStatus.SUSPENDED),
        ({"bbs_wait_target": "task-dependency"}, BbsProductStatus.WAITING),
        ({"bbs_waiting_reason": "等待数据"}, BbsProductStatus.WAITING),
        ({"bbs_block_reason": "依赖未就绪"}, BbsProductStatus.BLOCKED),
    ],
)
def test_explicit_markers_project_to_extended_states(props, expected):
    projection = project_bbs_product_status(Status.RUNNING, extend_props=props)
    assert projection is not None
    assert projection.status is expected
    assert projection.source == "explicit"


def test_stale_non_terminal_marker_does_not_reopen_hard_terminal_runtime():
    for runtime in (Status.SUCCESS, Status.CANCELLED):
        projection = project_bbs_product_status(
            runtime,
            extend_props={
                "bbs_product_status": "WAITING",
                "bbs_suspended": True,
                "bbs_defer_until": "2026-12-10",
            },
        )
        assert projection is not None
        assert projection.source == "runtime"
        assert projection.status is (
            BbsProductStatus.COMPLETED
            if runtime is Status.SUCCESS
            else BbsProductStatus.CANCELLED
        )


def test_unknown_or_missing_runtime_status_returns_none():
    assert project_bbs_product_status(None) is None
    assert project_bbs_product_status("") is None
    assert project_bbs_product_status("NOT_A_STATUS") is None


def test_groups_and_terminal_flags():
    assert status_group(BbsProductStatus.OPEN) is BbsStatusGroup.ACTIVE
    assert status_group(BbsProductStatus.WAITING) is BbsStatusGroup.ACTIVE
    assert status_group(BbsProductStatus.SUSPENDED) is BbsStatusGroup.SUSPENDED
    assert status_group(BbsProductStatus.DEFERRED) is BbsStatusGroup.SUSPENDED
    assert status_group(BbsProductStatus.COMPLETED) is BbsStatusGroup.TERMINAL
    assert status_group(BbsProductStatus.REJECTED) is BbsStatusGroup.TERMINAL
    assert is_terminal(BbsProductStatus.COMPLETED) is True
    assert is_terminal(BbsProductStatus.REJECTED) is True
    assert is_terminal(BbsProductStatus.IN_PROGRESS) is False


def test_allowed_actions_follow_transition_matrix():
    assert allowed_actions(BbsProductStatus.OPEN) == (
        BbsTaskAction.ASSIGN,
        BbsTaskAction.CLAIM,
        BbsTaskAction.CANCEL,
        BbsTaskAction.MARK_DUPLICATE,
    )
    assert BbsTaskAction.SUBMIT_REVIEW in allowed_actions(
        BbsProductStatus.IN_PROGRESS
    )
    assert BbsTaskAction.APPROVE in allowed_actions(BbsProductStatus.IN_REVIEW)
    assert BbsTaskAction.RESUBMIT in allowed_actions(BbsProductStatus.REJECTED)
    assert allowed_actions(BbsProductStatus.COMPLETED) == ()
    assert allowed_actions(BbsProductStatus.CANCELLED) == ()
    assert allowed_actions(BbsProductStatus.DUPLICATE) == ()


@pytest.mark.parametrize(
    ("status", "expected_actions"),
    [
        ("OPEN", {"assign", "claim", "cancel", "mark_duplicate"}),
        ("ASSIGNED", {"start", "defer", "cancel", "mark_duplicate"}),
        (
            "IN_PROGRESS",
            {
                "submit_review",
                "complete",
                "mark_waiting",
                "mark_blocked",
                "suspend",
                "defer",
                "cancel",
                "mark_duplicate",
            },
        ),
        ("WAITING", {"resolve_waiting", "cancel", "mark_duplicate"}),
        ("BLOCKED", {"resolve_blocked", "cancel", "mark_duplicate"}),
        ("IN_REVIEW", {"approve", "reject", "cancel", "mark_duplicate"}),
        ("SUSPENDED", {"resume", "cancel", "mark_duplicate"}),
        ("DEFERRED", {"resume", "cancel", "mark_duplicate"}),
        ("REJECTED", {"resubmit"}),
        ("COMPLETED", set()),
        ("CANCELLED", set()),
        ("DUPLICATE", set()),
    ],
)
def test_full_transition_matrix_matches_requirement(status, expected_actions):
    product_status = BbsProductStatus(status)
    assert {action.value for action in allowed_actions(product_status)} == expected_actions


def test_transition_target_enforces_legal_and_illegal_moves():
    assert (
        transition_target(BbsProductStatus.OPEN, BbsTaskAction.CLAIM)
        is BbsProductStatus.ASSIGNED
    )
    assert (
        transition_target(BbsProductStatus.IN_REVIEW, BbsTaskAction.REJECT)
        is BbsProductStatus.REJECTED
    )
    assert (
        transition_target(BbsProductStatus.REJECTED, BbsTaskAction.RESUBMIT)
        is BbsProductStatus.IN_PROGRESS
    )
    assert (
        transition_target(BbsProductStatus.DEFERRED, BbsTaskAction.RESUME)
        is BbsProductStatus.ASSIGNED
    )
    assert transition_target(BbsProductStatus.COMPLETED, BbsTaskAction.REJECT) is None
    assert transition_target(BbsProductStatus.OPEN, BbsTaskAction.START) is None
    assert transition_target(BbsProductStatus.IN_REVIEW, BbsTaskAction.MARK_WAITING) is None
    assert transition_target(BbsProductStatus.OPEN, "not_an_action") is None


def _record(status: Status, extend_props=None, acceptance_result=None):
    now = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)
    return BbsTaskOverviewRecord(
        task_id="task-1",
        node_id="node-1",
        run_mode="bbs",
        retry=0,
        assignee_id="bot-1",
        status=status,
        acceptance_result=acceptance_result,
        extend_props=extend_props or {},
        relay_create_time=now,
        relay_begin_time=now,
        relay_end_time=now,
        task_spec={
            "context": {"title": "状态重设计"},
            "goal": {"objective": "验证只读投影", "acceptances": []},
        },
        publisher="pub-1",
    )


def test_bbs_dto_exposes_product_status_fields():
    dto = bbs_task_overview_to_dto(_record(Status.DONE))
    assert dto.status == "DONE"
    assert dto.display_status == "IN_REVIEW"
    assert dto.status_group == "ACTIVE"
    assert dto.is_terminal is False
    assert set(dto.allowed_actions) == {"approve", "reject", "cancel", "mark_duplicate"}


def test_bbs_dto_exposes_explicit_extended_state_and_terminal_flag():
    dto = bbs_task_overview_to_dto(
        _record(Status.RUNNING, extend_props={"bbs_suspended": True})
    )
    assert dto.display_status == "SUSPENDED"
    assert dto.status_group == "SUSPENDED"
    assert dto.is_terminal is False
    assert set(dto.allowed_actions) == {"resume", "cancel", "mark_duplicate"}


def test_bbs_dto_keeps_unknown_runtime_status_undisplayed():
    dto = bbs_task_overview_to_dto(_record("NOT_A_STATUS"))
    assert dto.display_status is None
    assert dto.status_group is None
    assert dto.is_terminal is False
    assert dto.allowed_actions == []


def test_bbs_dto_projects_failed_to_rejected_or_blocked():
    rejected = bbs_task_overview_to_dto(
        _record(Status.FAILED, acceptance_result={"verdict": "FAILED"})
    )
    assert rejected.display_status == "REJECTED"
    assert rejected.status_group == "TERMINAL"
    assert rejected.is_terminal is True
    assert rejected.allowed_actions == ["resubmit"]

    blocked = bbs_task_overview_to_dto(
        _record(Status.FAILED, acceptance_result={"verdict": "PASS"})
    )
    assert blocked.display_status == "BLOCKED"
    assert blocked.status_group == "ACTIVE"
    assert blocked.is_terminal is False


def test_bbs_dto_projects_cancelled_terminal():
    dto = bbs_task_overview_to_dto(_record(Status.CANCELLED))
    assert dto.display_status == "CANCELLED"
    assert dto.status_group == "TERMINAL"
    assert dto.is_terminal is True
    assert dto.allowed_actions == []
