from dataclasses import fields

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ClarificationRequiredEvent,
    ClarificationResultEvent,
    ProgressEvent,
    parse_rollout_event,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    EventTypeEnum,
)


def test_clarification_event_shapes_are_additive_and_legacy_shape_is_exact():
    assert [field.name for field in fields(ProgressEvent)] == [
        "type",
        "stage_rollout_id",
        "artifacts",
        "acceptances",
        "error_msg",
    ]
    assert {value.value for value in EventTypeEnum} == {
        "RUN_FINISHED",
        "RUN_FAILED",
        "ACCEPTANCE_SUCCEED",
        "ACCEPTANCE_FAILED",
        "CLARIFICATION_REQUIRED",
    }
    assert [field.name for field in fields(ClarificationRequiredEvent)] == [
        "type",
        "stage_rollout_id",
        "todo_id",
        "question",
        "context",
    ]
    assert [field.name for field in fields(ClarificationResultEvent)] == [
        "type",
        "stage_rollout_id",
        "clarification_ref",
        "result",
        "conclusion",
        "participants",
        "confirmed_at",
    ]


def test_parse_clarification_required_roundtrip():
    data = {
        "type": "CLARIFICATION_REQUIRED",
        "stage_rollout_id": 42,
        "todo_id": "todo_123",
        "question": "Should the flow reject or retry?",
        "context": "The requirement is ambiguous at the clarification stage.",
    }
    event = parse_rollout_event(data)
    assert isinstance(event, ClarificationRequiredEvent)
    assert event.to_dict() == data
    assert parse_rollout_event(event.to_dict()) == event


def test_progress_event_accepts_clarification_required_and_roundtrips():
    event = ProgressEvent.from_dict(
        {
            "type": "CLARIFICATION_REQUIRED",
            "stage_rollout_id": 42,
            "artifacts": [],
            "acceptances": [],
            "error_msg": "",
        }
    )
    assert event.type is EventTypeEnum.CLARIFICATION_REQUIRED
    assert ProgressEvent.from_dict(event.to_dict()) == event


def test_parse_clarification_result_roundtrip():
    data = {
        "type": "CLARIFICATION_RESULT",
        "stage_rollout_id": 42,
        "clarification_ref": "evt_0123456789abcdef0123456789abcdef",
        "result": "confirmed",
        "conclusion": "Use retry semantics.",
        "participants": ["149844", "165754"],
        "confirmed_at": "2026-12-09T12:30:00+08:00",
    }
    event = parse_rollout_event(data)
    assert isinstance(event, ClarificationResultEvent)
    assert event.to_dict() == data
    assert parse_rollout_event(event.to_dict()) == event


@pytest.mark.parametrize("result", ["approved", "", 1, None])
def test_clarification_result_rejects_unknown_or_non_text_result(result):
    with pytest.raises(Invalid):
        parse_rollout_event(
            {
                "type": "CLARIFICATION_RESULT",
                "stage_rollout_id": 42,
                "clarification_ref": "evt_0123456789abcdef0123456789abcdef",
                "result": result,
                "conclusion": "done",
                "participants": [],
                "confirmed_at": "2026-12-09T12:30:00+08:00",
            }
        )


def test_parse_rollout_event_preserves_legacy_and_rejects_unknown_types():
    legacy = {
        "type": "RUN_FINISHED",
        "stage_rollout_id": 42,
        "artifacts": [],
        "acceptances": [],
        "error_msg": "",
    }
    parsed = parse_rollout_event(legacy)
    assert isinstance(parsed, ProgressEvent)
    assert parsed.to_dict() == legacy
    with pytest.raises(Invalid):
        parse_rollout_event(
            {
                "type": "PRIVATE_UNKNOWN_EVENT",
                "stage_rollout_id": 42,
            }
        )


@pytest.mark.parametrize(
    "data",
    [
        {
            "type": "CLARIFICATION_REQUIRED",
            "stage_rollout_id": 42,
            "todo_id": "todo_123",
            "question": "question",
            "context": "context",
            "extra": "forbidden",
        },
        {
            "type": "CLARIFICATION_RESULT",
            "stage_rollout_id": 42,
            "clarification_ref": "evt_0123456789abcdef0123456789abcdef",
            "result": "confirmed",
            "conclusion": "done",
            "participants": [],
            "confirmed_at": "not-a-time",
        },
    ],
)
def test_clarification_events_are_strict(data):
    with pytest.raises(Invalid):
        parse_rollout_event(data)


@pytest.mark.parametrize(
    "data",
    [
        {
            "type": "CLARIFICATION_REQUIRED",
            "stage_rollout_id": 42,
            "todo_id": 123,
            "question": "question",
            "context": "context",
        },
        {
            "type": "CLARIFICATION_REQUIRED",
            "stage_rollout_id": 42,
            "todo_id": "todo_123",
            "question": "q" * 5000,
            "context": "context",
        },
        {
            "type": "CLARIFICATION_RESULT",
            "stage_rollout_id": 42,
            "clarification_ref": "evt_0123456789abcdef0123456789abcXXX",
            "result": "confirmed",
            "conclusion": "done",
            "participants": [],
            "confirmed_at": "2026-12-09T12:30:00+08:00",
        },
        {
            "type": "CLARIFICATION_RESULT",
            "stage_rollout_id": 42,
            "clarification_ref": "evt_0123456789abcdef0123456789abcdef",
            "result": "confirmed",
            "conclusion": "done",
            "participants": "[]",
            "confirmed_at": "2026-12-09T12:30:00+08:00",
        },
        {
            "type": "CLARIFICATION_RESULT",
            "stage_rollout_id": 42,
            "clarification_ref": "evt_0123456789abcdef0123456789abcdef",
            "result": "confirmed",
            "conclusion": "done",
            "participants": ["149844", "149844"],
            "confirmed_at": "2026-12-09T12:30:00+08:00",
        },
        {
            "type": "CLARIFICATION_RESULT",
            "stage_rollout_id": 42,
            "clarification_ref": "evt_0123456789abcdef0123456789abcdef",
            "result": "confirmed",
            "conclusion": "done",
            "participants": [],
            "confirmed_at": "2026-12-09T12:30:00",
        },
        {
            "type": "CLARIFICATION_RESULT",
            "stage_rollout_id": 42,
            "clarification_ref": "evt_0123456789abcdef0123456789abcdef",
            "result": "confirmed",
            "conclusion": "d" * 20_000,
            "participants": [],
            "confirmed_at": "2026-12-09T12:30:00+08:00",
        },
    ],
)
def test_clarification_events_reject_malformed_payloads(data):
    with pytest.raises(Invalid):
        parse_rollout_event(data)


@pytest.mark.parametrize("data", [None, [], "RUN_FINISHED"])
def test_parse_rollout_event_requires_a_mapping(data):
    with pytest.raises(Invalid):
        parse_rollout_event(data)


def test_clarification_required_rejects_wrong_type_directly():
    with pytest.raises(Invalid):
        ClarificationRequiredEvent(
            type="CLARIFICATION_RESULT",
            stage_rollout_id=42,
            todo_id="todo_123",
            question="Is this required?",
            context="Clarification context.",
        )


def test_clarification_result_rejects_wrong_type_directly():
    with pytest.raises(Invalid):
        ClarificationResultEvent(
            type="CLARIFICATION_REQUIRED",
            stage_rollout_id=42,
            clarification_ref="evt_0123456789abcdef0123456789abcdef",
            result="confirmed",
            conclusion="done",
            participants=[],
            confirmed_at="2026-12-09T12:30:00+08:00",
        )
