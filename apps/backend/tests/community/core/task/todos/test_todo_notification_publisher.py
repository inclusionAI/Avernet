from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timezone

from agentclaw.community.core.task.todos.notification_models import (
    TodoNotificationEvent,
    TodoNotificationPublishStatus,
    TodoNotificationType,
    build_todo_notification_delivery_key,
)
from agentclaw.community.core.task.todos.services.todo_notification_publisher import (
    TodoNotificationPublisher,
)


class RecordingWorkOrders:
    def __init__(self, failure: Exception | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.failure = failure
        self.pointer: dict[tuple[str, str], int] = {}
        self.notices: dict[int, dict[str, object]] = {}
        self.read_ids: set[int] = set()
        self.next_notice_id = 0

    def merge_notice(self, **kwargs):
        self.calls.append(kwargs)
        if self.failure is not None:
            raise self.failure
        key = (kwargs["recipient_user_id"], kwargs["group_id"])
        current_id = self.pointer.get(key)
        current = self.notices.get(current_id) if current_id is not None else None
        next_content = kwargs["content_factory"](current)
        if current_id is not None and next_content == current:
            return current_id
        self.next_notice_id += 1
        notice_id = self.next_notice_id
        self.notices[notice_id] = next_content
        self.pointer[key] = notice_id
        return notice_id

    def mark_group_read(self, *, recipient_id: str, group_id: str) -> None:
        notice_id = self.pointer.get((recipient_id, group_id))
        if notice_id is not None:
            self.read_ids.add(notice_id)


class RecordingSender:
    def __init__(self, result: str | None = "card-1") -> None:
        self.result = result
        self.calls: list[tuple[object, str]] = []

    def send(self, message, *, channel: str):
        self.calls.append((message, channel))
        return self.result


class StaticFrontendUrlProvider:
    def __init__(self, url: str = "https://frontend.example/") -> None:
        self._url = url

    def get(self) -> str:
        return self._url


def _event(
    recipient_id: str | None = "owner_1",
    action_version: str = "stage_1:pending_action:1",
) -> TodoNotificationEvent:
    return TodoNotificationEvent(
        delivery_key=build_todo_notification_delivery_key(
            todo_id="todo_1",
            notification_type=TodoNotificationType.HUMAN_ACTION_REQUIRED,
            rollout_revision=7,
            stage_rollout_id=1001,
            action_version=action_version,
        ),
        notification_type=TodoNotificationType.HUMAN_ACTION_REQUIRED,
        todo_id="todo_1",
        space_id="7",
        recipient_id=recipient_id,
        title="待办需要人工处理",
        summary="请进入待办处理当前阶段",
        stage_code="stage_1",
        stage_rollout_id=1001,
        rollout_revision=7,
        action_version=action_version,
        occurred_at=datetime.now(timezone.utc),
    )


def _inbox_group_id(delivery_key: str) -> str:
    return hashlib.sha256(delivery_key.encode("utf-8")).hexdigest()


def _publisher(
    work_orders: RecordingWorkOrders,
    external_result: str | None = "card-1",
) -> tuple[TodoNotificationPublisher, RecordingSender]:
    sender = RecordingSender(external_result)
    publisher = TodoNotificationPublisher(
        work_orders=work_orders,  # type: ignore[arg-type]
        external_sender=sender,  # type: ignore[arg-type]
        frontend_url_provider=StaticFrontendUrlProvider(),  # type: ignore[arg-type]
    )
    return publisher, sender


def test_publisher_uses_delivered_key_as_inbox_group() -> None:
    work_orders = RecordingWorkOrders()
    publisher, sender = _publisher(work_orders)
    event = _event()

    result = publisher.publish(event)

    assert result.status is TodoNotificationPublishStatus.PUBLISHED
    assert len(work_orders.calls) == 1
    kwargs = work_orders.calls[0]
    assert kwargs["recipient_user_id"] == "owner_1"
    assert kwargs["event_type"] == "TODO_HUMAN_ACTION_REQUIRED"
    assert kwargs["biz_type"] == "TODO"
    assert kwargs["biz_id"] == "todo_1"
    assert kwargs["title"] == "待办需要人工处理"
    content_factory = kwargs["content_factory"]
    content = content_factory(None)
    assert content["text"] == (
        "待办标题：待办需要人工处理\n"
        "通知类型：待办需要人工介入\n"
        "当前阶段：stage_1\n"
        "状态说明：请进入待办处理当前阶段\n"
        "处理动作：请进入待办确认并处理当前阶段。\n\n"
        "待办 ID：todo_1\n"
        "Space ID：7\n"
        "执行轮次：7\n"
        "阶段执行 ID：1001"
    )
    assert content["target"] == {"todoId": "todo_1", "focus": "interaction"}

    assert len(sender.calls) == 1
    message, channel = sender.calls[0]
    assert channel == "tc_card"
    assert message.recipient == "owner_1"
    assert message.title == "待办需要人工介入"
    assert message.deep_link == (
        "https://frontend.example/lab/todos/todo_1?focus=interaction"
        "&from=todo_notification&notification_id=1&source=dingtalk_card"
    )
    assert message.extra["card_biz_id"].startswith("todo_")
    card_data = message.extra["card_data"]
    assert '"workitem_name": "待办需要人工处理"' in card_data
    assert "待办 ID：todo_1" in card_data
    assert "当前阶段：stage_1" in card_data


def test_identical_event_only_attempts_external_card_once() -> None:
    work_orders = RecordingWorkOrders()
    publisher, sender = _publisher(work_orders)
    event = _event()

    first = publisher.publish(event)
    second = publisher.publish(event)

    assert first.status is TodoNotificationPublishStatus.PUBLISHED
    assert second.status is TodoNotificationPublishStatus.ALREADY_PUBLISHED
    assert len(work_orders.calls) == 2
    assert len(sender.calls) == 1


def test_changed_event_fact_attempts_another_external_card() -> None:
    work_orders = RecordingWorkOrders()
    publisher, sender = _publisher(work_orders)

    publisher.publish(_event())
    publisher.publish(_event(action_version="stage_1:pending_action:2"))

    assert len(work_orders.calls) == 2
    assert len(sender.calls) == 2


def test_read_inbox_retry_does_not_resend_external_card() -> None:
    work_orders = RecordingWorkOrders()
    publisher, sender = _publisher(work_orders)
    event = _event()

    first = publisher.publish(event)
    work_orders.mark_group_read(
        recipient_id="owner_1",
        group_id=_inbox_group_id(event.delivery_key),
    )
    second = publisher.publish(event)

    assert first.status is TodoNotificationPublishStatus.PUBLISHED
    assert second.status is TodoNotificationPublishStatus.ALREADY_PUBLISHED
    assert len(work_orders.calls) == 2
    assert len(work_orders.notices) == 1
    assert len(sender.calls) == 1


def test_same_delivery_key_never_resends_external_card_even_after_content_change() -> None:
    work_orders = RecordingWorkOrders()
    publisher, sender = _publisher(work_orders)
    event = _event()

    first = publisher.publish(event)
    work_orders.mark_group_read(
        recipient_id="owner_1",
        group_id=_inbox_group_id(event.delivery_key),
    )
    second = publisher.publish(
        replace(event, summary="状态说明已更新，但仍属于同一通知事实")
    )

    assert first.status is TodoNotificationPublishStatus.PUBLISHED
    assert second.status is TodoNotificationPublishStatus.ALREADY_PUBLISHED
    assert len(work_orders.calls) == 2
    assert len(work_orders.notices) == 2
    assert len(sender.calls) == 1


def test_missing_recipient_is_skipped_and_does_not_touch_inbox() -> None:
    work_orders = RecordingWorkOrders()
    publisher, sender = _publisher(work_orders)

    result = publisher.publish(_event(recipient_id=None))

    assert result is not None
    assert result.status is TodoNotificationPublishStatus.SKIPPED
    assert result.reason == "recipient_missing"
    assert work_orders.calls == []
    assert sender.calls == []


def test_inbox_failure_is_returned_without_raising() -> None:
    work_orders = RecordingWorkOrders(RuntimeError("inbox unavailable"))
    publisher, sender = _publisher(work_orders)

    result = publisher.publish(_event())

    assert result.status is TodoNotificationPublishStatus.FAILED
    assert result.reason == "work_order_notification_unavailable"
    assert sender.calls == []


def test_external_failure_does_not_fail_the_inbox_publish() -> None:
    work_orders = RecordingWorkOrders()
    publisher, sender = _publisher(work_orders, external_result=None)

    result = publisher.publish(_event())

    assert result.status is TodoNotificationPublishStatus.PUBLISHED
    assert len(work_orders.calls) == 1
    assert len(sender.calls) == 1


def test_delivery_key_is_stable_for_the_same_action_fact() -> None:
    args = {
        "todo_id": "todo_1",
        "notification_type": TodoNotificationType.VERIFICATION_REQUIRED,
        "rollout_revision": 7,
        "stage_rollout_id": 1001,
        "action_version": "stage_1:pending_action:1",
    }
    assert build_todo_notification_delivery_key(**args) == (
        build_todo_notification_delivery_key(
            **{**args, "action_version": "stage_1:pending_action:1"}
        )
    )
    assert build_todo_notification_delivery_key(
        **{**args, "action_version": "stage_1:pending_action:2"}
    ) != build_todo_notification_delivery_key(**args)
