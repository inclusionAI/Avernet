"""Persistence workflows for creating generic work-order records."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.spaces.repository.models import (
    SpaceMemberModel,
    SpaceModel,
)
from agentclaw.community.core.repository.protocols.skill_center import (
    SkillEditorRequestRepositoryProtocol,
)
from agentclaw.community.core.work_orders.errors import (
    WorkOrderAlreadyPendingError,
    WorkOrderInvalidEventError,
    WorkOrderNoReviewerError,
    WorkOrderNotFoundError,
)
from agentclaw.community.core.work_orders.models import (
    NotificationCategory,
    WorkOrderApproverStatus,
    WorkOrderBizType,
    WorkOrderEventCreatedResult,
    WorkOrderEventStatus,
    WorkOrderStatus,
    WorkOrderEventType,
    WorkOrderApprovalMode,
    WorkOrderMessageContent,
    notification_title_for,
    reviewed_event_type_for,
)
from agentclaw.community.core.work_orders.repository.models import (
    WorkOrderApproverModel,
    WorkOrderModel,
    WorkOrderNotificationModel,
)
from agentclaw.community.plugin_api.database import DatabasePlugin


class _WorkOrderCreationRepository:
    """Own generic work-order and space-join creation workflows."""

    _ADMINISTRATOR_ROLES = ("ADMIN", "ADMINISTRATOR")

    def __init__(
        self,
        db: DatabasePlugin,
        skill_editor_requests: SkillEditorRequestRepositoryProtocol,
    ) -> None:
        self._db = db
        self._skill_editor_requests = skill_editor_requests
        self._WorkOrder = WorkOrderModel
        self._Notification = WorkOrderNotificationModel
        self._Approver = WorkOrderApproverModel
        self._Space = SpaceModel
        self._Member = SpaceMemberModel

    @staticmethod
    def _new_no() -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        return f"WO{stamp}{uuid4().hex[:10].upper()}"

    @staticmethod
    def _target_bot_id_from_biz_data(biz_data: str | None) -> str | None:
        if not biz_data:
            return None
        try:
            payload = json.loads(biz_data)
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        value = payload.get("target_bot_id")
        return value if isinstance(value, str) and value else None

    @staticmethod
    def _friend_approval_dedup_key(
        *,
        event_type: str,
        biz_type: str,
        biz_id: str,
        approver_user_ids: list[str],
    ) -> str | None:
        """Stable digest for (event_type, biz_type, biz_id, recipient set).

        Friend-connect retries after a lost HTTP response replay the exact same
        event. Hashing (rather than storing the concatenation) keeps the key
        inside the 128-char column for any approver list without truncation
        collisions.
        """
        if biz_type != WorkOrderBizType.BOT_FRIEND.value:
            return None
        recipients = sorted(
            {user.strip() for user in approver_user_ids if user and user.strip()}
        )
        if not recipients:
            return None
        material = "\x1f".join(
            (event_type, biz_type, biz_id, ",".join(recipients))
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    @staticmethod
    def _event_status_for_existing(status: str) -> WorkOrderEventStatus:
        if status == WorkOrderStatus.PENDING.value:
            return WorkOrderEventStatus.PENDING
        if status == WorkOrderStatus.PROCESSING.value:
            return WorkOrderEventStatus.PROCESSING
        if status == WorkOrderStatus.APPROVED.value:
            return WorkOrderEventStatus.APPROVED
        # REJECTED (and FAILED) are terminal without an approval.
        return WorkOrderEventStatus.FAILED

    def _find_existing_friend_approval(
        self,
        db,
        *,
        dedup_key: str,
        biz_id: str,
        event_type: str,
        approver_user_ids: list[str],
        env: str,
    ) -> WorkOrderEventCreatedResult | None:
        row = (
            db.query(self._WorkOrder)
            .filter(
                self._WorkOrder.dedup_key == dedup_key,
                self._WorkOrder.env == env,
            )
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            # Rollout compatibility: pending friend work orders created before
            # the migration have no digest yet. Reuse the oldest matching row
            # instead of minting a duplicate during the deploy window. The
            # notification identifies the source event type; the overlapping
            # approver keeps this scoped to the same owner-facing item.
            row = (
                db.query(self._WorkOrder)
                .join(
                    self._Notification,
                    self._Notification.work_order_id == self._WorkOrder.id,
                )
                .filter(
                    self._WorkOrder.biz_type == WorkOrderBizType.BOT_FRIEND.value,
                    self._WorkOrder.biz_id == biz_id,
                    self._WorkOrder.dedup_key.is_(None),
                    self._WorkOrder.env == env,
                    self._Notification.event_type == event_type,
                    self._Notification.recipient_user_id.in_(approver_user_ids),
                    self._Notification.env == env,
                )
                .order_by(self._WorkOrder.id.asc())
                .with_for_update()
                .first()
            )
        if row is None:
            return None
        notification_ids = [
            notification_id
            for (notification_id,) in db.query(self._Notification.id)
            .filter(
                self._Notification.work_order_id == row.id,
                self._Notification.recipient_user_id.in_(approver_user_ids),
                self._Notification.env == env,
            )
            .order_by(self._Notification.id)
            .all()
        ]
        return WorkOrderEventCreatedResult(
            event_category=NotificationCategory.APPROVAL,
            work_order_id=row.id,
            work_order_no=row.work_order_no,
            notification_ids=notification_ids,
            status=self._event_status_for_existing(row.status),
        )

    def create_work_order_event(
        self,
        *,
        event_category: NotificationCategory,
        approval_mode: WorkOrderApprovalMode = WorkOrderApprovalMode.MANUAL,
        biz_type: str,
        biz_id: str,
        event_type: str,
        applicant_user_id: str | None,
        approver_user_ids: list[str],
        recipient_user_ids: list[str],
        title: str,
        content: str | None,
        apply_reason: str | None,
        biz_data: str | None,
        env: str,
        callback_source_event_type: str | None = None,
    ) -> WorkOrderEventCreatedResult:
        approval_mode = approval_mode or WorkOrderApprovalMode.MANUAL
        recipients = (
            approver_user_ids
            if event_category is NotificationCategory.APPROVAL
            and approval_mode is WorkOrderApprovalMode.MANUAL
            else recipient_user_ids
        )
        if not recipients:
            raise WorkOrderNoReviewerError("no work-order recipient")

        with self._db.transactional_orm_session() as db:
            if event_category is NotificationCategory.APPROVAL and biz_type in {
                "BOT_COLLABORATOR",
                "BOT_FRIEND",
            }:
                from agentclaw.community.plugin_api.models import BotModel
                from agentclaw.community.core.bot_management.owner_handoff.guard import (
                    assert_bot_mutable,
                )

                query = db.query(BotModel).filter(
                    BotModel.env == env, BotModel.is_delete == 0
                )
                if biz_type == "BOT_COLLABORATOR":
                    query = query.filter(BotModel.bot_id == biz_id)
                else:
                    # The target Bot is the serialization token for friend
                    # applications: concurrent replays of the same request
                    # queue on this row before the dedup read below.
                    target_bot_id = self._target_bot_id_from_biz_data(biz_data)
                    if target_bot_id:
                        query = query.filter(BotModel.bot_id == target_bot_id)
                    else:
                        query = query.filter(
                            BotModel.owner_id.in_(
                                set(approver_user_ids + recipient_user_ids)
                            )
                        )
                for bot in query.with_for_update().all():
                    assert_bot_mutable({"ext": bot.ext})
            if (
                event_category is NotificationCategory.APPROVAL
                and approval_mode is WorkOrderApprovalMode.AUTO
                and biz_type == WorkOrderBizType.SKILL_COLLABORATOR.value
            ):
                if applicant_user_id is None:
                    raise WorkOrderInvalidEventError(
                        "AUTO approval requires applicant_user_id"
                    )
                self._skill_editor_requests.admit_auto_skill_editor_request(
                    session=db,
                    biz_id=biz_id,
                    biz_data=biz_data,
                    applicant_user_id=applicant_user_id,
                    env=env,
                )
            dedup_key = None
            if (
                event_category is NotificationCategory.APPROVAL
                and approval_mode is WorkOrderApprovalMode.MANUAL
                and biz_type == WorkOrderBizType.BOT_FRIEND.value
            ):
                dedup_key = self._friend_approval_dedup_key(
                    event_type=event_type,
                    biz_type=biz_type,
                    biz_id=biz_id,
                    approver_user_ids=approver_user_ids,
                )
                if dedup_key is not None:
                    existing = self._find_existing_friend_approval(
                        db,
                        dedup_key=dedup_key,
                        biz_id=biz_id,
                        event_type=event_type,
                        approver_user_ids=approver_user_ids,
                        env=env,
                    )
                    if existing is not None:
                        # Retry of an event that already landed: reuse the same
                        # work order and notification instead of creating a
                        # second actionable item. Terminal rows are returned
                        # too, so a decided request is never reopened.
                        return existing

            work_order_id: int | None = None
            work_order_no: str | None = None
            result_status = WorkOrderEventStatus.CREATED
            if event_category is NotificationCategory.APPROVAL:
                is_auto = approval_mode is WorkOrderApprovalMode.AUTO
                # AUTO is claimed in this creation transaction. Its business
                # effect and result notice are completed by the service later.
                result_status = (
                    WorkOrderEventStatus.PROCESSING
                    if is_auto
                    else WorkOrderEventStatus.PENDING
                )
                row = self._WorkOrder(
                    work_order_no=self._new_no(),
                    biz_type=biz_type,
                    biz_id=biz_id,
                    biz_data=biz_data,
                    dedup_key=dedup_key,
                    applicant_user_id=applicant_user_id,
                    apply_reason=apply_reason,
                    status=(
                        WorkOrderStatus.PROCESSING.value
                        if is_auto
                        else WorkOrderStatus.PENDING.value
                    ),
                    approval_mode=approval_mode.value,
                    reviewer_user_id=None,
                    reviewed_at=None,
                    env=env,
                )
                # The unique (tenant, dedup_key, env) index is the final
                # backstop: if two transactions raced past the locking read,
                # the loser rolls back its own insert and returns the winner.
                savepoint = db.begin_nested() if dedup_key is not None else None
                try:
                    db.add(row)
                    db.flush()
                except IntegrityError:
                    if savepoint is None:
                        raise
                    savepoint.rollback()
                    existing = self._find_existing_friend_approval(
                        db,
                        dedup_key=dedup_key,
                        biz_id=biz_id,
                        event_type=event_type,
                        approver_user_ids=approver_user_ids,
                        env=env,
                    )
                    if existing is None:
                        raise
                    return existing
                else:
                    if savepoint is not None:
                        savepoint.commit()
                work_order_id, work_order_no = row.id, row.work_order_no
                if not is_auto:
                    for user_id in approver_user_ids:
                        approver = self._Approver(
                            work_order_id=row.id,
                            approver_user_id=user_id,
                            status=WorkOrderApproverStatus.PENDING.value,
                            reviewed_at=None,
                            env=env,
                        )
                        db.add(approver)

                # AUTO effects are executed by the service after this
                # transaction commits.

            notifications = []
            if (
                event_category is not NotificationCategory.APPROVAL
                or approval_mode is not WorkOrderApprovalMode.AUTO
            ):
                for user_id in recipients:
                    notification_event_type = (
                        reviewed_event_type_for(
                            source_event_type=callback_source_event_type or event_type,
                            biz_type=biz_type,
                        )
                        if approval_mode is WorkOrderApprovalMode.AUTO
                        else event_type
                    )
                    notification = self._Notification(
                        work_order_id=work_order_id,
                        recipient_user_id=user_id,
                        notification_category=(
                            NotificationCategory.NOTICE.value
                            if approval_mode is WorkOrderApprovalMode.AUTO
                            else event_category.value
                        ),
                        event_type=notification_event_type,
                        biz_type=biz_type,
                        biz_id=biz_id,
                        title=notification_title_for(notification_event_type, title),
                        content=content,
                        env=env,
                    )
                    db.add(notification)
                    notifications.append(notification)
            db.flush()
            return WorkOrderEventCreatedResult(
                event_category=event_category,
                work_order_id=work_order_id,
                work_order_no=work_order_no,
                notification_ids=[notification.id for notification in notifications],
                status=result_status,
            )

    def create_work_order(
        self,
        *,
        biz_type: str,
        biz_id: str,
        applicant_user_id: str,
        apply_reason: str | None,
        biz_data: str | None,
        approver_user_ids: list[str],
        notification_recipient_user_ids: list[str],
        env: str,
    ):
        approver_user_ids = list(dict.fromkeys(approver_user_ids))
        notification_recipient_user_ids = list(
            dict.fromkeys(notification_recipient_user_ids)
        )
        with self._db.transactional_orm_session() as db:
            row = self._WorkOrder(
                work_order_no=self._new_no(),
                biz_type=biz_type,
                biz_id=biz_id,
                biz_data=biz_data,
                applicant_user_id=applicant_user_id,
                apply_reason=apply_reason,
                status=WorkOrderStatus.PENDING.value,
                env=env,
            )
            db.add(row)
            db.flush()
            category = (
                NotificationCategory.APPROVAL
                if approver_user_ids
                else NotificationCategory.NOTICE
            )
            recipients = approver_user_ids or notification_recipient_user_ids
            if not recipients:
                raise WorkOrderNoReviewerError("no work-order recipient")
            for user_id in recipients:
                if approver_user_ids:
                    db.add(
                        self._Approver(
                            work_order_id=row.id,
                            approver_user_id=user_id,
                            status=WorkOrderApproverStatus.PENDING.value,
                            env=env,
                        )
                    )
                db.add(
                    self._Notification(
                        work_order_id=row.id,
                        recipient_user_id=user_id,
                        notification_category=category.value,
                        event_type=biz_type,
                        biz_type=biz_type,
                        biz_id=biz_id,
                        title=biz_type,
                        content=apply_reason,
                        env=env,
                    )
                )
            db.flush()
            db.refresh(row)
            return row.to_record()

    def create_space_join_request(
        self,
        *,
        space_id: int,
        applicant_user_id: str,
        applicant_name: str,
        apply_reason: str | None,
        env: str,
    ):
        with self._db.transactional_orm_session() as db:
            # The DDL cannot express a partial unique key for status=PENDING.
            # Locking the Space serializes competing applications for it.
            space = (
                db.query(self._Space)
                .filter(self._Space.id == space_id, self._Space.env == env)
                .with_for_update()
                .one_or_none()
            )
            if space is None:
                raise WorkOrderNotFoundError("space not found during request creation")

            pending = (
                db.query(self._WorkOrder.id)
                .filter(
                    self._WorkOrder.biz_id == str(space_id),
                    self._WorkOrder.applicant_user_id == applicant_user_id,
                    self._WorkOrder.status == WorkOrderStatus.PENDING.value,
                    self._WorkOrder.env == env,
                )
                .first()
            )
            if pending is not None:
                raise WorkOrderAlreadyPendingError("pending request already exists")

            owners = (
                db.query(self._Member.user_id)
                .filter(
                    self._Member.space_id == space_id,
                    self._Member.role.in_(self._ADMINISTRATOR_ROLES),
                    self._Member.env == env,
                    self._Member.status == "ACTIVE",
                )
                .all()
            )
            if not owners:
                raise WorkOrderNoReviewerError("space has no owner")

            row = self._WorkOrder(
                work_order_no=self._new_no(),
                biz_type=WorkOrderBizType.SPACE_JOIN.value,
                biz_id=str(space_id),
                biz_data=None,
                applicant_user_id=applicant_user_id,
                apply_reason=apply_reason,
                status=WorkOrderStatus.PENDING.value,
                env=env,
            )
            db.add(row)
            db.flush()
            title = "空间加入申请待审批"
            content = json.dumps(
                {
                    "text": WorkOrderMessageContent.SPACE_JOIN_PENDING.value.format(
                        applicant_name=applicant_name, space_name=space.name
                    )
                },
                ensure_ascii=False,
            )
            for (owner_id,) in owners:
                db.add(
                    self._Approver(
                        work_order_id=row.id,
                        approver_user_id=owner_id,
                        status=WorkOrderApproverStatus.PENDING.value,
                        env=env,
                    )
                )
                db.add(
                    self._Notification(
                        work_order_id=row.id,
                        recipient_user_id=owner_id,
                        notification_category=NotificationCategory.APPROVAL.value,
                        event_type=WorkOrderEventType.SPACE_JOIN_APPLIED.value,
                        biz_type=WorkOrderBizType.SPACE_JOIN.value,
                        biz_id=str(space_id),
                        title=notification_title_for(
                            WorkOrderEventType.SPACE_JOIN_APPLIED.value, title
                        ),
                        content=content,
                        env=env,
                    )
                )
            db.flush()
            db.refresh(row)
            return row.to_record()
