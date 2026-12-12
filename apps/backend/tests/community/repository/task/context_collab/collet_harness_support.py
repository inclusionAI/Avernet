"""Shared SQL audit setup for ordinary idle and missing-work supervision tests."""

from datetime import datetime, timezone
from uuid import uuid4

from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    BotSendResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRolloutRow,
    ColletRow,
    EventRow,
    StageRolloutRow,
)
from tests.community.repository.task.context_collab.product_runtime_fakes import FakeBot

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


class HarnessBot(FakeBot):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Ordinary timeout tests model an existing working conversation.
        self.get_session_messages.return_value = [
            {"role": "assistant", "content": "working"}
        ]

    async def _send_message(self, *, bot_id, message, metadata, message_id=None):
        if metadata.get("product_capability") == "context-collab-harness@1":
            assert message_id
            return BotSendResult(str(uuid4()), metadata["session_id"])
        return await super()._send_message(
            bot_id=bot_id, message=message, metadata=metadata, message_id=message_id
        )


def age_state(h, age):
    """Advance time without guessing SQL TIMESTAMP timezone defaults."""
    with h.db.orm_session() as session:
        for row in session.query(EventRow).filter(
            EventRow.collab_context_id == f"product-v2:{h.collet.id}",
            EventRow.event_kind.in_(
                (
                    "product_runtime.collet.created",
                    "product_runtime.stage.successor_created",
                    "product_runtime.stage.dispatched",
                )
            ),
        ):
            row.gmt_create = NOW - age
            row.occurred_at = NOW - age


def age_creation(h, age):
    """Only the original Collet creation sets its 12-hour eligibility window."""
    with h.db.orm_session() as session:
        row = (
            session.query(EventRow)
            .filter_by(
                collab_context_id=f"product-v2:{h.collet.id}",
                event_kind="product_runtime.collet.created",
            )
            .one()
        )
        row.gmt_create = NOW - age
        row.occurred_at = NOW - age


def set_status(h, status, *, active=None):
    with h.db.orm_session() as session:
        session.get(ColletRow, h.collet.id).status = status.value
        session.get(ColletRolloutRow, h.rollout.rollout_id).status = status.value
        rows = (
            session.query(StageRolloutRow)
            .filter_by(collet_rollout_id=h.rollout.rollout_id)
            .order_by(StageRolloutRow.id)
            .all()
        )
        if status is S.CREATE:
            for row in rows:
                row.status = S.CREATE.value
                row.session_id = row.assignee_type = row.assignee_uuid = ""
            session.query(EventRow).filter_by(
                event_kind="product_runtime.stage.dispatched"
            ).delete()
        else:
            rows[0].status = (active or status).value


def audit(h, kind):
    with h.db.orm_session() as session:
        return [
            (row.event_id, row.payload, row.gmt_create)
            for row in session.query(EventRow).filter_by(event_kind=kind)
        ]


def age_activity(h, received_age, receipt_age=None):
    with h.db.orm_session() as session:
        for row in session.query(EventRow):
            if row.event_kind == "product_runtime.interaction.received":
                row.gmt_create = NOW - received_age
            elif (
                row.event_kind == "product_runtime.receipt" and receipt_age is not None
            ):
                row.gmt_create = NOW - receipt_age
