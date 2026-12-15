"""Adapter from Todo notification facts to the existing work-order inbox."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated
from urllib.parse import quote

from injector import inject

from agentclaw.community.core.repository.protocols.work_orders import (
    WorkOrderRepositoryProtocol,
)
from agentclaw.community.core.task.task_discovery.frontend_url import (
    ConfigFrontendUrlProvider,
)
from agentclaw.community.core.task.todos.notification_models import (
    TodoNotificationEvent,
    TodoNotificationPublishResult,
    TodoNotificationPublishStatus,
    TodoNotificationType,
)
from agentclaw.community.core.task.todos.notification_publisher_protocol import (
    TodoNotificationPublisherProtocol,
)
from agentclaw.community.core.work_orders.models import (
    WorkOrderBizType,
    WorkOrderEventType,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.notify_sender import (
    NotifyMessage,
    NotifySenderPlugin,
    QUALIFIER_BBS_DIGEST,
)
from agentclaw.community.utils.env_utils import get_current_env

_LOG = get_logger()


_EVENT_TYPES: dict[TodoNotificationType, WorkOrderEventType] = {
    TodoNotificationType.HUMAN_ACTION_REQUIRED: (
        WorkOrderEventType.TODO_HUMAN_ACTION_REQUIRED
    ),
    TodoNotificationType.BOT_INFORMATION_REQUIRED: (
        WorkOrderEventType.TODO_BOT_INFORMATION_REQUIRED
    ),
    TodoNotificationType.EXECUTION_INTERRUPTED: (
        WorkOrderEventType.TODO_EXECUTION_INTERRUPTED
    ),
    TodoNotificationType.VERIFICATION_REQUIRED: (
        WorkOrderEventType.TODO_VERIFICATION_REQUIRED
    ),
    TodoNotificationType.TODO_COMPLETED: WorkOrderEventType.TODO_COMPLETED,
}

_EXTERNAL_ACTIONS: dict[TodoNotificationType, str] = {
    TodoNotificationType.HUMAN_ACTION_REQUIRED: "请进入待办确认并处理当前阶段。",
    TodoNotificationType.BOT_INFORMATION_REQUIRED: "请进入待办补充执行所需信息。",
    TodoNotificationType.EXECUTION_INTERRUPTED: "请进入待办查看中断原因并恢复执行。",
    TodoNotificationType.VERIFICATION_REQUIRED: "请进入待办检查并验收当前结果。",
    TodoNotificationType.TODO_COMPLETED: "请进入待办查看完成结果。",
}

_EXTERNAL_TITLES: dict[TodoNotificationType, str] = {
    TodoNotificationType.HUMAN_ACTION_REQUIRED: "待办需要人工介入",
    TodoNotificationType.BOT_INFORMATION_REQUIRED: "待办需要补充信息",
    TodoNotificationType.EXECUTION_INTERRUPTED: "待办执行中断",
    TodoNotificationType.VERIFICATION_REQUIRED: "待办需要验收",
    TodoNotificationType.TODO_COMPLETED: "待办已完成",
}


class TodoNotificationPublisher(TodoNotificationPublisherProtocol):
    """Write the inbox fact first, then make an external-channel attempt.

    DingTalk is an outbound Plugin attempt and never substitutes for the
    authoritative inbox write. Its failure does not change the Todo publish
    result; the sender logs the channel-specific reason. One delivery key
    makes at most one DingTalk attempt, independent of Inbox read state or
    retries of the same Todo fact.
    """

    @inject
    def __init__(
        self,
        *,
        work_orders: WorkOrderRepositoryProtocol,
        external_sender: Annotated[NotifySenderPlugin, QUALIFIER_BBS_DIGEST],
        frontend_url_provider: ConfigFrontendUrlProvider,
    ) -> None:
        self._work_orders = work_orders
        self._external_sender = external_sender
        self._frontend_url_provider = frontend_url_provider

    def publish(self, event: TodoNotificationEvent) -> TodoNotificationPublishResult:
        recipient = event.recipient_id.strip() if event.recipient_id else ""
        if not recipient:
            return TodoNotificationPublishResult(
                TodoNotificationPublishStatus.SKIPPED, "recipient_missing"
            )
        try:
            next_content = _content(event)
            external_fresh: bool = False
            saw_existing_content = False

            def stable_content_factory(
                current: dict[str, object] | None,
            ) -> dict[str, object]:
                nonlocal external_fresh
                nonlocal saw_existing_content
                if current is None and not saw_existing_content:
                    external_fresh = True
                if current is not None:
                    saw_existing_content = True
                return next_content

            notification_id = self._work_orders.merge_notice(
                recipient_user_id=recipient,
                event_type=_EVENT_TYPES[event.notification_type].value,
                group_id=hashlib.sha256(event.delivery_key.encode("utf-8")).hexdigest(),
                biz_type=WorkOrderBizType.TODO.value,
                biz_id=event.todo_id[:128],
                title=event.title,
                content_factory=stable_content_factory,
                env=get_current_env(),
            )
        except Exception as exc:  # noqa: BLE001 - publish results own the error.
            _LOG.warning(
                "[todo][notification] inbox write failed todo_id=%s "
                "recipient_id=%s event_type=%s error_type=%s",
                event.todo_id,
                recipient,
                _EVENT_TYPES[event.notification_type].value,
                type(exc).__name__,
            )
            return TodoNotificationPublishResult(
                TodoNotificationPublishStatus.FAILED,
                "work_order_notification_unavailable",
            )

        if not external_fresh:
            _LOG.info(
                "[todo][notification] external skipped already_sent todo_id=%s "
                "recipient_id=%s",
                event.todo_id,
                recipient,
            )
            return TodoNotificationPublishResult(
                TodoNotificationPublishStatus.ALREADY_PUBLISHED, None
            )

        external_result = self._external_sender.send(
            self._external_message(event, recipient, notification_id),
            channel="tc_card",
        )
        _LOG.info(
            "[todo][notification] external attempt todo_id=%s "
            "recipient_id=%s result=%s",
            event.todo_id,
            recipient,
            external_result or "failed",
        )
        return TodoNotificationPublishResult(
            TodoNotificationPublishStatus.PUBLISHED, None
        )

    def _external_message(
        self,
        event: TodoNotificationEvent,
        recipient: str,
        notification_id: int,
    ) -> NotifyMessage:
        deep_link = self._detail_url(event, notification_id)
        card_biz_id = (
            "todo_" + hashlib.sha256(event.delivery_key.encode("utf-8")).hexdigest()
        )
        return NotifyMessage(
            title=_EXTERNAL_TITLES[event.notification_type],
            body=_external_body(event),
            recipient=recipient,
            deep_link=deep_link,
            extra={
                "channel": "tc_card",
                "card_biz_id": card_biz_id,
                "card_data": json.dumps(
                    {
                        "click": "",
                        "card_name": "待办状态提醒",
                        "workitem_name": event.title,
                        "workitem_bg": _external_body(event),
                        "session_url": deep_link,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "session_url": deep_link,
            },
        )

    def _detail_url(
        self, event: TodoNotificationEvent, notification_id: int
    ) -> str:
        base = self._frontend_url_provider.get().strip().rstrip("/")
        if not base:
            return ""
        return (
            f"{base}/lab/todos/{quote(event.todo_id, safe='')}?focus=interaction"
            f"&from=todo_notification&notification_id={notification_id}"
            f"&source=dingtalk_card"
        )


def _external_body(event: TodoNotificationEvent) -> str:
    """Render the bounded event facts as one Human-readable message."""

    lines = [
        f"待办标题：{event.title}",
        f"通知类型：{_EXTERNAL_TITLES[event.notification_type]}",
        f"当前阶段：{event.stage_code or '未记录'}",
        f"状态说明：{event.summary}",
        f"处理动作：{_EXTERNAL_ACTIONS[event.notification_type]}",
        "",
        f"待办 ID：{event.todo_id}",
        f"Space ID：{event.space_id}",
    ]
    if event.rollout_revision is not None:
        lines.append(f"执行轮次：{event.rollout_revision}")
    if event.stage_rollout_id is not None:
        lines.append(f"阶段执行 ID：{event.stage_rollout_id}")
    return "\n".join(lines)


def _content(event: TodoNotificationEvent) -> dict[str, object]:
    return {
        "text": _external_body(event),
        "todo_id": event.todo_id,
        "space_id": event.space_id,
        "notification_type": event.notification_type.value,
        "stage_code": event.stage_code,
        "stage_rollout_id": event.stage_rollout_id,
        "rollout_revision": event.rollout_revision,
        "action_version": event.action_version,
        "target": {
            "todoId": event.todo_id,
            "focus": "interaction",
        },
    }


__all__ = ["TodoNotificationPublisher"]
