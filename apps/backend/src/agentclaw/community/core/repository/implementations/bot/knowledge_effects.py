"""Capture a bounded immutable transition using the source's own transaction."""

import json
from uuid import uuid4

from sqlalchemy import func, text

from agentclaw.community.core.repository.protocols.bot_knowledge_effects import (
    BotKnowledgePersistenceEffects,
)
from agentclaw.community.core.task_queue.repository.models import TaskQueueModel
from agentclaw.community.core.task_queue.types import TaskStatus
from agentclaw.community.core.ports.bot_knowledge_lifecycle import (
    TASK_TYPE,
    BotKnowledgeSubject,
    BotKnowledgeTransition,
)

DEADLINE_SECONDS = 86400
MAX_PAYLOAD_BYTES = 16 * 1024


def subject_of(bot) -> BotKnowledgeSubject:
    """Read only persisted source columns, never engine/runtime readiness."""
    return BotKnowledgeSubject(
        bot_id=bot.bot_id,
        owner_id=bot.owner_id,
        entity_id=bot.entity_id,
        space_id=bot.space_id,
    )


def _encode_payload(payload: dict) -> str:
    encoded = json.dumps(payload, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValueError("bot knowledge lifecycle payload too large")
    return encoded


class NoBotKnowledgePersistenceEffects(BotKnowledgePersistenceEffects):
    def transaction(self, database):
        return database.orm_session()

    def record(self, session, **change):
        pass


class QueuedBotKnowledgePersistenceEffects(BotKnowledgePersistenceEffects):
    def __init__(self, *, app: str) -> None:
        self._app = app

    def transaction(self, database):
        # orm_session alone is AUTOCOMMIT in some deployed providers.
        return database.transactional_orm_session()

    def record(self, session, *, bot_pk, environment, avernet_tenant, before, after):
        if before == after:
            return
        # Validate and size-check before the single task INSERT.
        change = BotKnowledgeTransition.from_payload(
            BotKnowledgeTransition(
                operation_id=uuid4().hex,
                bot_pk=bot_pk,
                environment=environment,
                app=self._app,
                avernet_tenant=avernet_tenant,
                before=before,
                after=after,
            ).to_payload()
        )
        payload = change.to_payload()
        encoded = _encode_payload(payload)
        deadline = (
            func.datetime(func.now(), text(f"'+{DEADLINE_SECONDS} seconds'"))
            if session.get_bind().dialect.name == "sqlite"
            else func.date_add(func.now(), text(f"INTERVAL {DEADLINE_SECONDS} SECOND"))
        )
        task = TaskQueueModel(
            task_type=TASK_TYPE,
            payload=encoded,
            status=TaskStatus.PENDING.value,
            run_at=func.now(),
            deadline_at=deadline,
            attempts=0,
            env=environment,
            app=self._app,
            # Distinct transitions must never coalesce, particularly A->B->A.
            idempotency_key=None,
            active_idempotency_key=None,
        )
        session.add(task)
        session.flush()
