"""Transactional persistence for Bot editor request work orders."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentclaw.community.core.bot_collaborator.models import (
    BotCollaboratorModel,
    CollaboratorRole,
)
from agentclaw.community.core.spaces.repository.models import (
    SpaceMemberModel,
    SpaceModel,
)
from agentclaw.community.core.work_orders.errors import (
    WorkOrderAccessDeniedError,
    WorkOrderAlreadyPendingError,
    WorkOrderAlreadyProcessedError,
    WorkOrderApplicantAlreadyEditorError,
    WorkOrderBotEditorRequestNotAllowedError,
    WorkOrderNotFoundError,
)
from agentclaw.community.core.work_orders.models import (
    NotificationCategory,
    SYSTEM_REVIEWER_USER_ID,
    WorkOrderApprovalMode,
    WorkOrderApproverStatus,
    WorkOrderBizType,
    WorkOrderDecision,
    WorkOrderEventType,
    WorkOrderMessageContent,
    WorkOrderMessageTitle,
    WorkOrderNotificationDraft,
    WorkOrderReviewResult,
    WorkOrderStatus,
    notification_title_for,
)
from agentclaw.community.core.work_orders.repository.models import (
    WorkOrderApproverModel,
    WorkOrderModel,
    WorkOrderNotificationModel,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.models import BotModel


class _BotEditorWorkOrderRepository:
    """Own the atomic create/review workflows specific to Bot editors."""

    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db
        self._WorkOrder = WorkOrderModel
        self._Notification = WorkOrderNotificationModel
        self._Approver = WorkOrderApproverModel
        self._Member = SpaceMemberModel
        self._Bot = BotModel
        self._Collaborator = BotCollaboratorModel

    @staticmethod
    def _new_no() -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        return f"WO{stamp}{uuid4().hex[:10].upper()}"

    @staticmethod
    def _applicant_display_name(biz_data: dict, applicant_user_id: str) -> str:
        """Persist the nickname captured at request creation as the collaborator
        display name, keeping the raw work number only when the profile lookup
        was unavailable or non-string (same fallback contract as the pending
        copy). The truncation keeps the value inside the user_name column width."""
        raw = biz_data.get("applicant_name")
        name = raw.strip()[:100] if isinstance(raw, str) else ""
        return name or applicant_user_id

    def _policy_bot(
        self, db: Session, *, bot_id: str, owner_id: str, actor_id: str, env: str
    ) -> BotModel:
        # COSEC: the addressed owner is not proof of the caller's ownership.
        if actor_id != owner_id:
            raise WorkOrderAccessDeniedError("Bot owner role required")
        bot = (
            db.query(self._Bot)
            .filter(
                self._Bot.bot_id == bot_id,
                self._Bot.owner_id == actor_id,
                self._Bot.env == env,
                self._Bot.is_delete == 0,
            )
            .with_for_update()
            .one_or_none()
        )
        if bot is None:
            raise WorkOrderNotFoundError("Bot not found")
        from agentclaw.community.core.bot_management.owner_handoff.guard import (
            assert_bot_mutable,
        )

        assert_bot_mutable({"ext": bot.ext})
        space = (
            db.query(SpaceModel.id)
            .filter(
                SpaceModel.id == bot.space_id,
                SpaceModel.env == env,
                SpaceModel.space_type == "TEAM",
                SpaceModel.deleted_at.is_(None),
            )
            .first()
        )
        if space is None:
            raise WorkOrderBotEditorRequestNotAllowedError("Team Space Bot required")
        return bot

    def get_bot_editor_request_policy(
        self,
        *,
        bot_id: str,
        owner_id: str,
        actor_id: str,
        env: str,
    ) -> bool:
        with self._db.transactional_orm_session() as db:
            bot = self._policy_bot(
                db, bot_id=bot_id, owner_id=owner_id, actor_id=actor_id, env=env
            )
            return _auto_approve(bot.ext)

    def update_bot_editor_request_policy(
        self,
        *,
        bot_id: str,
        owner_id: str,
        actor_id: str,
        auto_approve: bool,
        env: str,
    ) -> bool:
        with self._db.transactional_orm_session() as db:
            bot = self._policy_bot(
                db, bot_id=bot_id, owner_id=owner_id, actor_id=actor_id, env=env
            )
            # Merge under the same Bot row lock used by request creation.
            ext = json.loads(bot.ext or "{}")
            ext["editor_request_auto_approve"] = auto_approve
            bot.ext = json.dumps(ext, ensure_ascii=False)
            db.flush()
        return auto_approve

    def create_bot_editor_request(
        self,
        *,
        bot_pk: int,
        bot_id: str,
        bot_name: str,
        owner_id: str,
        space_id: int,
        applicant_user_id: str,
        applicant_name: str,
        apply_reason: str,
        env: str,
    ):
        with self._db.transactional_orm_session() as db:
            # Serializing on the Bot prevents concurrent requests from creating
            # more than one pending application for the same applicant.
            bot = (
                db.query(self._Bot)
                .filter(
                    self._Bot.id == bot_pk,
                    self._Bot.bot_id == bot_id,
                    self._Bot.owner_id == owner_id,
                    self._Bot.space_id == space_id,
                    self._Bot.env == env,
                    self._Bot.is_delete == 0,
                )
                .with_for_update()
                .one_or_none()
            )
            if bot is None:
                raise WorkOrderNotFoundError("Bot not found during request creation")

            from agentclaw.community.core.bot_management.owner_handoff.guard import (
                assert_bot_mutable,
            )

            assert_bot_mutable({"ext": bot.ext})
            member = (
                db.query(self._Member.id)
                .filter(
                    self._Member.space_id == space_id,
                    self._Member.user_id == applicant_user_id,
                    self._Member.status == "ACTIVE",
                    self._Member.env == env,
                )
                .first()
            )
            if member is None:
                raise WorkOrderAccessDeniedError(
                    "applicant must be an active Team Space member"
                )

            collaborator = (
                db.query(self._Collaborator.id)
                .filter(
                    self._Collaborator.bot_pk == bot_pk,
                    self._Collaborator.user_id == applicant_user_id,
                    self._Collaborator.env == env,
                )
                .first()
            )
            if collaborator is not None:
                raise WorkOrderApplicantAlreadyEditorError(
                    "applicant already has Bot editor access"
                )

            pending_candidates = (
                db.query(self._WorkOrder.biz_data)
                .filter(
                    self._WorkOrder.biz_type == WorkOrderBizType.BOT_COLLABORATOR.value,
                    self._WorkOrder.biz_id == bot_id,
                    self._WorkOrder.applicant_user_id == applicant_user_id,
                    self._WorkOrder.status == WorkOrderStatus.PENDING.value,
                    self._WorkOrder.env == env,
                )
                .all()
            )
            if any(
                _bot_pk_from_business_data(raw_data) == bot_pk
                for (raw_data,) in pending_candidates
            ):
                raise WorkOrderAlreadyPendingError("pending request already exists")

            title = WorkOrderMessageTitle.BOT_COLLABORATOR_PENDING.value
            content = WorkOrderMessageContent.BOT_COLLABORATOR_PENDING.value.format(
                applicant_name=applicant_name,
                bot_name=bot_name,
            )
            row = self._WorkOrder(
                work_order_no=self._new_no(),
                biz_type=WorkOrderBizType.BOT_COLLABORATOR.value,
                biz_id=bot_id,
                biz_data=json.dumps(
                    {
                        "bot_pk": bot_pk,
                        "bot_id": bot_id,
                        "bot_name": bot_name,
                        "owner_id": owner_id,
                        "space_id": space_id,
                        "applicant_name": applicant_name,
                        "requested_role": CollaboratorRole.ADMIN.value,
                        "display_title": {
                            WorkOrderStatus.PENDING.value: title,
                            WorkOrderStatus.APPROVED.value: WorkOrderMessageTitle.BOT_COLLABORATOR_APPROVED.value,
                            WorkOrderStatus.REJECTED.value: WorkOrderMessageTitle.BOT_COLLABORATOR_REJECTED.value,
                        },
                        "display_content": {
                            WorkOrderStatus.PENDING.value: content,
                            WorkOrderStatus.APPROVED.value: WorkOrderMessageContent.BOT_COLLABORATOR_APPROVED.value.format(
                                bot_name=bot_name
                            ),
                        },
                    },
                    ensure_ascii=False,
                ),
                applicant_user_id=applicant_user_id,
                apply_reason=apply_reason,
                status=WorkOrderStatus.PENDING.value,
                env=env,
            )
            db.add(row)
            db.flush()
            if _auto_approve(bot.ext):
                self._auto_approve_request(db, row, bot, applicant_user_id, env)
                db.flush()
                db.refresh(row)
                return row.to_record()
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
                    event_type=WorkOrderEventType.BOT_COLLABORATOR_APPLIED.value,
                    biz_type=WorkOrderBizType.BOT_COLLABORATOR.value,
                    biz_id=bot_id,
                    title=notification_title_for(
                        WorkOrderEventType.BOT_COLLABORATOR_APPLIED.value, title
                    ),
                    content=content,
                    env=env,
                )
            )
            db.flush()
            db.refresh(row)
            return row.to_record()

    def _auto_approve_request(
        self,
        db: Session,
        row: WorkOrderModel,
        bot: BotModel,
        applicant_user_id: str,
        env: str,
    ) -> None:
        """Persist the policy decision, grant and notice in the creation transaction."""
        reviewed_at = db.execute(select(func.now())).scalar_one()
        data = json.loads(row.biz_data)
        data["approval_mode"] = "auto"
        row.biz_data = json.dumps(data, ensure_ascii=False)
        row.status = WorkOrderStatus.APPROVED.value
        # No human reviewer/approver is fabricated for a policy decision.
        row.review_remark = "Automatically approved by Bot editor request policy"
        row.reviewed_at = reviewed_at
        db.add(
            self._Collaborator(
                bot_pk=bot.id,
                bot_id=bot.bot_id,
                owner_id=bot.owner_id,
                user_id=applicant_user_id,
                user_name=self._applicant_display_name(data, applicant_user_id),
                role=CollaboratorRole.ADMIN.value,
                operator_id=bot.owner_id,
                env=env,
            )
        )
        db.add(
            self._Notification(
                work_order_id=row.id,
                recipient_user_id=applicant_user_id,
                notification_category=NotificationCategory.NOTICE.value,
                event_type=WorkOrderEventType.BOT_COLLABORATOR_REVIEWED.value,
                biz_type=WorkOrderBizType.BOT_COLLABORATOR.value,
                biz_id=bot.bot_id,
                title=notification_title_for(
                    WorkOrderEventType.BOT_COLLABORATOR_REVIEWED.value,
                    WorkOrderMessageTitle.BOT_COLLABORATOR_APPROVED.value,
                ),
                content=json.dumps(
                    {
                        "text": WorkOrderMessageContent.BOT_COLLABORATOR_APPROVED.value.format(
                            bot_name=bot.bot_name
                        ),
                        "approval_mode": "auto",
                    },
                    ensure_ascii=False,
                ),
                env=env,
            )
        )

    def review_bot_editor_request(
        self,
        *,
        work_order_id: int,
        reviewer_user_id: str,
        review_remark: str | None,
        target_status: WorkOrderStatus,
        notification: WorkOrderNotificationDraft,
        env: str,
    ):
        with self._db.transactional_orm_session() as db:
            reviewed_at = db.execute(select(func.now())).scalar_one()
            work_order = (
                db.query(self._WorkOrder)
                .filter(
                    self._WorkOrder.id == work_order_id,
                    self._WorkOrder.biz_type == WorkOrderBizType.BOT_COLLABORATOR.value,
                    self._WorkOrder.status == WorkOrderStatus.PENDING.value,
                    or_(
                        self._WorkOrder.approval_mode.is_(None),
                        self._WorkOrder.approval_mode
                        == WorkOrderApprovalMode.MANUAL.value,
                    ),
                    self._WorkOrder.env == env,
                )
                .with_for_update()
                .one_or_none()
            )
            if work_order is None:
                raise WorkOrderNotFoundError("Bot editor work order not found")
            if (
                work_order.status != WorkOrderStatus.PENDING.value
                or work_order.approval_mode == WorkOrderApprovalMode.AUTO.value
            ):
                raise WorkOrderAlreadyProcessedError("work order already processed")

            try:
                data = json.loads(work_order.biz_data or "{}")
                bot_pk = int(data["bot_pk"])
                bot_id = str(data["bot_id"])
                owner_id = str(data["owner_id"])
                space_id = int(data["space_id"])
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise WorkOrderBotEditorRequestNotAllowedError(
                    "work-order Bot identity is invalid"
                ) from exc
            if reviewer_user_id != owner_id:
                raise WorkOrderAccessDeniedError("Bot owner role required")

            approver = (
                db.query(self._Approver)
                .filter(
                    self._Approver.work_order_id == work_order_id,
                    self._Approver.approver_user_id == reviewer_user_id,
                    self._Approver.status == WorkOrderApproverStatus.PENDING.value,
                    self._Approver.env == env,
                )
                .with_for_update()
                .one_or_none()
            )
            if approver is None:
                raise WorkOrderAccessDeniedError("current user is not an approver")

            bot = (
                db.query(self._Bot)
                .filter(
                    self._Bot.id == bot_pk,
                    self._Bot.bot_id == bot_id,
                    self._Bot.owner_id == owner_id,
                    self._Bot.space_id == space_id,
                    self._Bot.env == env,
                    self._Bot.is_delete == 0,
                )
                .with_for_update()
                .one_or_none()
            )
            if bot is None:
                raise WorkOrderNotFoundError("work-order Bot not found")

            if target_status is WorkOrderStatus.APPROVED:
                active_member = (
                    db.query(self._Member.id)
                    .filter(
                        self._Member.space_id == space_id,
                        self._Member.user_id == work_order.applicant_user_id,
                        self._Member.status == "ACTIVE",
                        self._Member.env == env,
                    )
                    .first()
                )
                if active_member is None:
                    raise WorkOrderBotEditorRequestNotAllowedError(
                        "applicant is no longer an active Team Space member"
                    )
                existing = (
                    db.query(self._Collaborator.id)
                    .filter(
                        self._Collaborator.bot_pk == bot_pk,
                        self._Collaborator.user_id == work_order.applicant_user_id,
                        self._Collaborator.env == env,
                    )
                    .first()
                )
                if existing is None:
                    db.add(
                        self._Collaborator(
                            bot_pk=bot_pk,
                            bot_id=bot_id,
                            owner_id=owner_id,
                            user_id=work_order.applicant_user_id,
                            user_name=self._applicant_display_name(
                                data, work_order.applicant_user_id
                            ),
                            role=CollaboratorRole.ADMIN.value,
                            operator_id=reviewer_user_id,
                            env=env,
                        )
                    )

            work_order.status = target_status.value
            work_order.reviewer_user_id = reviewer_user_id
            work_order.review_remark = review_remark
            work_order.reviewed_at = reviewed_at
            work_order.gmt_modified = reviewed_at
            approver.status = target_status.value
            approver.review_remark = review_remark
            approver.reviewed_at = reviewed_at
            approver.gmt_modified = reviewed_at
            db.add(
                self._Notification(
                    work_order_id=work_order_id,
                    recipient_user_id=notification.recipient_user_id,
                    notification_category=notification.notification_category.value,
                    event_type=getattr(
                        notification.event_type, "value", notification.event_type
                    ),
                    biz_type=getattr(
                        notification.biz_type, "value", notification.biz_type
                    ),
                    biz_id=notification.biz_id,
                    title=notification_title_for(
                        getattr(
                            notification.event_type, "value", notification.event_type
                        ),
                        notification.title,
                    ),
                    content=json.dumps(notification.content, ensure_ascii=False),
                    env=env,
                )
            )
            db.query(self._Notification).filter(
                self._Notification.work_order_id == work_order_id,
                self._Notification.notification_category
                == NotificationCategory.APPROVAL.value,
                self._Notification.env == env,
            ).update(
                {self._Notification.gmt_modified: reviewed_at},
                synchronize_session=False,
            )
            try:
                db.flush()
            except IntegrityError as exc:
                raise WorkOrderApplicantAlreadyEditorError(
                    "unable to create approved Bot editor relation"
                ) from exc
            return WorkOrderReviewResult(
                work_order_id=work_order_id,
                status=target_status,
                decision=WorkOrderDecision(target_status.value),
                reviewer_user_id=reviewer_user_id,
                review_remark=review_remark,
                reviewed_at=reviewed_at,
            )

    def apply_auto_bot_editor_request(
        self, *, session: Session, order: WorkOrderModel, env: str
    ) -> None:
        """Write the Bot grant in WorkOrder's open AUTO transaction."""
        if (
            order.biz_type != WorkOrderBizType.BOT_COLLABORATOR.value
            or order.approval_mode != WorkOrderApprovalMode.AUTO.value
            or order.status != WorkOrderStatus.PROCESSING.value
        ):
            raise WorkOrderAlreadyProcessedError(
                "AUTO Bot work order is not processing"
            )
        try:
            data = json.loads(order.biz_data or "{}")
            bot_pk = int(data["bot_pk"])
            bot_id = str(data["bot_id"])
            owner_id = str(data["owner_id"])
            space_id = int(data["space_id"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise WorkOrderBotEditorRequestNotAllowedError(
                "work-order Bot identity is invalid"
            ) from exc
        if order.biz_id != bot_id:
            raise WorkOrderBotEditorRequestNotAllowedError(
                "work-order Bot identity is inconsistent"
            )
        bot = (
            session.query(self._Bot)
            .filter(
                self._Bot.id == bot_pk,
                self._Bot.bot_id == bot_id,
                self._Bot.owner_id == owner_id,
                self._Bot.space_id == space_id,
                self._Bot.env == env,
                self._Bot.is_delete == 0,
            )
            .with_for_update()
            .one_or_none()
        )
        if bot is None:
            raise WorkOrderNotFoundError("work-order Bot not found")
        if not _auto_approve(bot.ext):
            raise WorkOrderBotEditorRequestNotAllowedError(
                "automatic Bot editor approval is disabled"
            )
        space = (
            session.query(SpaceModel.id)
            .filter(
                SpaceModel.id == space_id,
                SpaceModel.space_type == "TEAM",
                SpaceModel.deleted_at.is_(None),
                SpaceModel.env == env,
            )
            .first()
        )
        if space is None:
            raise WorkOrderBotEditorRequestNotAllowedError("Team Space Bot required")
        member = (
            session.query(self._Member.id)
            .filter(
                self._Member.space_id == space_id,
                self._Member.user_id == order.applicant_user_id,
                self._Member.status == "ACTIVE",
                self._Member.env == env,
            )
            .with_for_update()
            .first()
        )
        if member is None:
            raise WorkOrderBotEditorRequestNotAllowedError(
                "applicant is no longer an active Team Space member"
            )
        collaborator = (
            session.query(self._Collaborator.id)
            .filter(
                self._Collaborator.bot_pk == bot_pk,
                self._Collaborator.user_id == order.applicant_user_id,
                self._Collaborator.env == env,
            )
            .first()
        )
        if collaborator is None:
            session.add(
                self._Collaborator(
                    bot_pk=bot_pk,
                    bot_id=bot_id,
                    owner_id=owner_id,
                    user_id=order.applicant_user_id,
                    user_name=self._applicant_display_name(
                        data, order.applicant_user_id
                    ),
                    role=CollaboratorRole.ADMIN.value,
                    operator_id=SYSTEM_REVIEWER_USER_ID,
                    env=env,
                )
            )
        session.flush()


def _auto_approve(raw: str | None) -> bool:
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return False
    return isinstance(data, dict) and data.get("editor_request_auto_approve") is True


def _bot_pk_from_business_data(raw: str | None) -> int | None:
    try:
        data = json.loads(raw or "{}")
        return int(data["bot_pk"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
