"""Service API contracts for work orders and recipient notifications."""

from __future__ import annotations

from abc import abstractmethod
from typing import Protocol, TYPE_CHECKING, runtime_checkable


if TYPE_CHECKING:
    from agentclaw.community.core.work_orders.callbacks import (
        WorkOrderCallbackCredential,
    )
    from agentclaw.community.core.work_orders.models import (
        WorkOrderDetail,
        WorkOrderItemType,
        WorkOrderListItem,
        WorkOrderNotificationDetail,
        WorkOrderNotificationBadgeSummary,
        WorkOrderNotificationLink,
        WorkOrderNotificationOpenedResult,
        WorkOrderNotificationOpenSource,
        WorkOrderNotificationRecord,
        WorkOrderQueryType,
        WorkOrderRecord,
        WorkOrderReviewResult,
        WorkOrderDecision,
        WorkOrderEventCreatedResult,
        NotificationCategory,
        WorkOrderApprovalMode,
    )


@runtime_checkable
class WorkOrderServiceProtocol(Protocol):
    @abstractmethod
    def create_work_order_event(
        self,
        *,
        event_category: NotificationCategory,
        approval_mode: WorkOrderApprovalMode | None = None,
        biz_type: str,
        biz_id: str,
        event_type: str,
        applicant_user_id: str | None,
        approver_user_ids: list[str],
        recipient_user_ids: list[str],
        title: str,
        content: dict[str, object] | None,
        apply_reason: str | None,
        biz_data: dict[str, object] | None,
        actor_id: str,
        callback_auth: WorkOrderCallbackCredential | None = None,
    ) -> WorkOrderEventCreatedResult:
        """Create an event; business callers own eligibility for AUTO.

        AUTO requires nonblank recipient_user_ids (normalized/deduplicated), used
        exclusively for success/failure result notices, not human approval rights.
        approver_user_ids is ignored for AUTO; send an empty list. No fallback.
        MANUAL requires approvers and no recipients; NOTICE requires recipients.
        After confirmed remote success, local write failure raises
        WorkOrderLocalFinalizeError, not a false FAILED result. This API does not
        provide automatic reconciliation or remote exactly-once execution.
        """
        ...

    @abstractmethod
    def create_work_order(
        self,
        *,
        biz_type: str,
        biz_id: str,
        applicant_user_id: str,
        apply_reason: str | None,
        biz_data: str | None,
        approver_user_ids: list[str],
        notification_recipient_user_ids: list[str] | None = None,
    ) -> WorkOrderRecord: ...

    @abstractmethod
    def process_approval(
        self,
        *,
        work_order_id: int,
        actor_id: str,
        decision: WorkOrderDecision,
        review_remark: str | None,
        callback_credential: WorkOrderCallbackCredential,
    ) -> WorkOrderReviewResult:
        """Persist a manual decision and its result notice atomically.

        Raises WorkOrderLocalFinalizeError when a remote decision succeeded but
        local finalization failed; reconcile before retrying. Bot post-commit
        synchronization is best-effort and cannot undo the committed decision.
        """
        ...

    @abstractmethod
    def withdraw_friend_request(self, *, request_id: str, actor_id: str) -> bool:
        """Idempotently close the caller's pending friend-request work order."""
        ...

    @abstractmethod
    def create_space_join_request(
        self, *, space_id: int, applicant_user_id: str, reason: str | None
    ) -> WorkOrderRecord: ...

    @abstractmethod
    def get_bot_editor_request_policy(
        self,
        *,
        bot_id: str,
        owner_id: str,
        actor_id: str,
    ) -> bool:
        """Read the auto-approval switch as the Bot Owner (default false)."""
        ...

    @abstractmethod
    def update_bot_editor_request_policy(
        self,
        *,
        bot_id: str,
        owner_id: str,
        actor_id: str,
        auto_approve: bool,
    ) -> bool:
        """Owner-only policy change applying to new requests, not pending orders."""
        ...

    @abstractmethod
    def create_bot_editor_request(
        self,
        *,
        bot_id: str,
        owner_id: str,
        applicant_user_id: str,
        reason: str,
    ) -> WorkOrderRecord: ...

    @abstractmethod
    def list_items(
        self,
        *,
        actor_id: str,
        query_type: WorkOrderQueryType,
        item_type: WorkOrderItemType,
        biz_type: str | None = None,
        biz_id: str | None = None,
        page_no: int,
        page_size: int,
    ) -> tuple[int, list[WorkOrderListItem]]:
        """List inbox entries or unique initiated orders.

        Terminal order notices are processed regardless of read state. Initiated
        ALL/APPROVAL returns orders without notifications; NOTICE stays a
        recipient-scoped notification view. Badge counts remain read-sensitive.
        """
        ...

    @abstractmethod
    def get_detail(self, *, work_order_id: int, actor_id: str) -> WorkOrderDetail: ...

    @abstractmethod
    def approve(
        self, *, work_order_id: int, actor_id: str, review_remark: str | None
    ) -> WorkOrderReviewResult: ...

    @abstractmethod
    def reject(
        self, *, work_order_id: int, actor_id: str, review_remark: str | None
    ) -> WorkOrderReviewResult: ...


@runtime_checkable
class WorkOrderNotificationServiceProtocol(Protocol):
    @abstractmethod
    def get_detail(
        self, *, notification_id: int, actor_id: str
    ) -> WorkOrderNotificationDetail: ...

    @abstractmethod
    def get_todo_notification(
        self, *, notification_id: int, actor_id: str
    ) -> WorkOrderNotificationDetail: ...

    @abstractmethod
    def unread_count(self, *, actor_id: str) -> int: ...

    @abstractmethod
    def badge_summary(self, *, actor_id: str) -> WorkOrderNotificationBadgeSummary: ...

    @abstractmethod
    def list_notification_links(
        self, *, actor_id: str, biz_type: str, biz_id: str
    ) -> list[WorkOrderNotificationLink]: ...

    @abstractmethod
    def mark_read(
        self, *, notification_id: int, actor_id: str
    ) -> WorkOrderNotificationRecord: ...

    @abstractmethod
    def open_notification(
        self,
        *,
        notification_id: int,
        actor_id: str,
        source: WorkOrderNotificationOpenSource,
        target_id: str,
    ) -> WorkOrderNotificationOpenedResult: ...

    @abstractmethod
    def mark_all_read(self, *, actor_id: str) -> int: ...
