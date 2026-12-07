"""Unit coverage for historical Todo interaction display-name enrichment."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import Request

from agentclaw.community.adapters.http.openapi_v1.task.todos import interaction_names
from agentclaw.community.core.task.todos.models import TodoEventRecord
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
    TodoProductInteractionPage,
    TodoProductInteractionSession,
    TodoProductInteractionSessionSpeaker,
    TodoProductInteractionTimeline,
)


class _Staff:
    def __init__(self, names: dict[str, str] | None = None, *, fail: bool = False) -> None:
        self._names = names or {}
        self._fail = fail
        self.lookups: list[str] = []

    def get_profile_by_work_no(self, *, work_no: str):
        self.lookups.append(work_no)
        if self._fail:
            raise RuntimeError("directory down")
        return SimpleNamespace(work_no=work_no, nick_name=self._names.get(work_no))


class _Injector:
    def __init__(self, staff: object, *, fail: bool = False) -> None:
        self._staff = staff
        self._fail = fail

    def get(self, key):
        if self._fail:
            raise RuntimeError("not wired")
        return self._staff


def _request(injector: object | None = None) -> Request:
    request = Request(scope={"type": "http", "method": "GET", "path": "/x"})
    if injector is not None:
        request.scope["app"] = SimpleNamespace(
            state=SimpleNamespace(injector=injector)
        )
    return request


def test_staff_dept_reader_returns_none_without_injector():
    assert interaction_names.staff_dept_reader(_request()) is None


def test_staff_dept_reader_returns_none_when_resolution_fails():
    assert interaction_names.staff_dept_reader(_request(_Injector(None, fail=True))) is None


def test_resolve_nickname_degrades_on_missing_input_and_lookup_failure():
    assert interaction_names.resolve_nickname(None, "u") is None
    assert interaction_names.resolve_nickname(_Staff(), "") is None
    assert interaction_names.resolve_nickname(_Staff(fail=True), "35983") is None


def test_is_identity_like_name_without_actor_id_is_not_identity():
    assert interaction_names.is_identity_like_name("持续", "") is False


def _event(
    *,
    event_id: str = "e1",
    actor_type: str = "human",
    actor_id: str = "149844",
    author_name: object = "149844",
) -> TodoEventRecord:
    return TodoEventRecord(
        event_id=event_id,
        event_seq=1,
        event_type="user_interaction.posted",
        actor_id=actor_id,
        actor_type=actor_type,
        content="x",
        execution_id="exec",
        context_version=1,
        status=None,
        artifacts=(),
        created_at="2026-01-01T00:00:00",
        payload={"content": "x", "author_name": author_name},
    )


def test_enrich_legacy_events_backfills_work_number_and_keeps_snapshot():
    staff = _Staff({"149844": "持续"})
    work_number = _event(author_name="149844")
    snapshot = _event(event_id="e2", author_name="旧花名")
    bot = _event(event_id="e3", actor_type="bot", actor_id="bot_1", author_name="")

    result = interaction_names.enrich_legacy_interaction_events(
        (work_number, snapshot, bot), staff
    )

    assert result[0].payload["author_name"] == "持续"
    assert result[1].payload["author_name"] == "旧花名"
    assert result[2].payload["author_name"] == ""


def test_enrich_legacy_events_without_reader_returns_original():
    event = _event(author_name="")
    assert interaction_names.enrich_legacy_interaction_events((event,), None) == (event,)


def _page(actor_id: str, actor_name: str) -> TodoProductInteractionPage:
    interaction = TodoProductInteraction(
        interaction_id="int_1",
        client_request_id="client-1",
        todo_id="todo_1",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id=actor_id,
        actor_name=actor_name,
        request_message="hi",
        delivery_state=TodoProductInteractionDeliveryState.SUCCEEDED,
        product_collet_id=1,
        collet_rollout_id=2,
        expected_revision=1,
        target_interaction_id=None,
        response=None,
        failure_code=None,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:01",
    )
    session = TodoProductInteractionSession(
        session_id="session_1",
        speaker=TodoProductInteractionSessionSpeaker.HUMAN,
        started_at="2026-01-01T00:00:00",
        actor_id=actor_id,
        actor_name=actor_name,
        interaction_ids=("int_1",),
    )
    return TodoProductInteractionPage(
        (interaction,),
        can_send=True,
        blocking_interaction_id=None,
        timeline=TodoProductInteractionTimeline(sessions=(session,)),
    )


def test_enrich_product_page_without_reader_returns_original():
    page = _page("149844", "149844")
    assert interaction_names.enrich_product_interaction_page(page, None) is page


def test_enrich_product_page_handles_empty_actor_and_work_number():
    staff = _Staff({"149844": "持续"})
    empty_actor = interaction_names.enrich_product_interaction_page(
        _page("", ""), staff
    )
    assert empty_actor.items[0].actor_name == ""
    assert empty_actor.timeline.sessions[0].actor_name == ""

    work_number = interaction_names.enrich_product_interaction_page(
        _page("149844", "149844"), staff
    )
    assert work_number.items[0].actor_name == "持续"
    assert work_number.timeline.sessions[0].actor_name == "持续"
