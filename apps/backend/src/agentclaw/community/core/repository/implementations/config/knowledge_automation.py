"""Per-library switches only; execution state stays in the existing task queue."""

import hashlib
import json

from sqlalchemy import func, text

from agentclaw.community.core.knowledge_management.automation.types import POLICY_TASK
from agentclaw.community.core.repository.protocols.knowledge_automation import (
    KnowledgeAutomationRepository,
)
from agentclaw.community.core.spaces.repository.models import SpaceModel
from agentclaw.community.core.task_queue.repository.models import TaskQueueModel
from agentclaw.community.core.task_queue.types import TaskStatus
from agentclaw.community.kernel.knowledge_management import KnowledgeManagementError
from agentclaw.community.plugin_api.models import BotModel, CommonConfig
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


class SqlKnowledgeAutomationRepository(KnowledgeAutomationRepository):
    def __init__(self, database, *, env: str, app: str):
        self.database, self.env, self.app = database, env, app

    @property
    def scope(self):
        return [self.env, self.app, get_current_avernet_tenant()]

    def _business(self, space_id):
        return "knowledge_auto." + digest([self.scope, space_id])[:48]

    def _decode(self, row, space_id):
        value = json.loads(row.param_value)
        if value["scope"] != self.scope or value["space_id"] != space_id:
            raise KnowledgeManagementError("KNOWLEDGE_AUTOMATION_STATE_INVALID")
        return value

    def policy(self, space_id: int, kb_id: str) -> dict:
        with self.database.orm_session() as session:
            row = (
                session.query(CommonConfig)
                .filter_by(
                    business_code=self._business(space_id),
                    param_code=digest(kb_id),
                    env=self.env,
                )
                .one_or_none()
            )
            if row is None:
                return {
                    "enabled": False,
                    "revision": 0,
                    "operation_id": None,
                    "task_id": None,
                    "execution_status": "idle",
                }
            value = self._decode(row, space_id)
            if value["kb_id"] != kb_id:
                raise KnowledgeManagementError("KNOWLEDGE_AUTOMATION_STATE_INVALID")
            return value

    def set_policy(
        self, space_id, kb_id, *, enabled, expected_revision, operation_id, actor_id
    ):
        with self.database.transactional_orm_session() as session:
            # Existing Space lock also serializes concurrent first policy inserts.
            space = (
                session.query(SpaceModel)
                .filter(
                    SpaceModel.id == space_id,
                    SpaceModel.env == self.env,
                    SpaceModel.deleted_at.is_(None),
                )
                .with_for_update()
                .one_or_none()
            )
            if space is None:
                raise KnowledgeManagementError("SPACE_MEMBER_REQUIRED")
            business = self._business(space_id)
            row = (
                session.query(CommonConfig)
                .filter_by(
                    business_code=business,
                    param_code=digest(kb_id),
                    env=self.env,
                )
                .with_for_update()
                .one_or_none()
            )
            current = self._decode(row, space_id) if row else {}
            if current.get("operation_id") == operation_id:
                if current["enabled"] != enabled or current["updated_by"] != actor_id:
                    raise KnowledgeManagementError("KNOWLEDGE_POLICY_CONFLICT")
                return current
            revision = current.get("revision", 0)
            if revision != expected_revision:
                raise KnowledgeManagementError("KNOWLEDGE_POLICY_CONFLICT")
            if current and current["enabled"] == enabled:
                return current
            task_id = current.get("task_id")
            if enabled:
                payload = {
                    "version": 1,
                    "space_id": space_id,
                    "kb_id": kb_id,
                    "policy_revision": revision + 1,
                    "environment": self.env,
                    "app": self.app,
                    "avernet_tenant": self.scope[2],
                }
                deadline = (
                    func.datetime(func.now(), text("'+86400 seconds'"))
                    if session.get_bind().dialect.name == "sqlite"
                    else func.date_add(func.now(), text("INTERVAL 86400 SECOND"))
                )
                task = TaskQueueModel(
                    task_type=POLICY_TASK,
                    payload=json.dumps(payload),
                    status=TaskStatus.PENDING.value,
                    run_at=func.now(),
                    deadline_at=deadline,
                    attempts=0,
                    env=self.env,
                    app=self.app,
                )
                session.add(task)
                session.flush()
                task_id = task.id
                task.payload = json.dumps({**payload, "task_id": task_id})
            value = {
                "scope": self.scope,
                "space_id": space_id,
                "kb_id": kb_id,
                "enabled": enabled,
                "revision": revision + 1,
                "operation_id": operation_id,
                "updated_by": actor_id,
                "task_id": task_id,
                "execution_status": "pending" if enabled else "idle",
            }
            if row is None:
                row = CommonConfig(
                    business_code=business,
                    param_code=digest(kb_id),
                    param_name="knowledge auto authorization",
                    env=self.env,
                    enable="1",
                )
                session.add(row)
            row.param_value = json.dumps(value, ensure_ascii=False)
            session.flush()
            return value

    def policies(self, space_id: int, *, cursor: str, limit: int) -> dict:
        with self.database.orm_session() as session:
            rows = (
                session.query(CommonConfig)
                .filter(
                    CommonConfig.business_code == self._business(space_id),
                    CommonConfig.env == self.env,
                    CommonConfig.param_code > cursor,
                )
                .order_by(CommonConfig.param_code)
                .limit(limit + 1)
                .all()
            )
            values = [self._decode(row, space_id) for row in rows[:limit]]
            return {
                "items": [{"kb_id": v["kb_id"]} for v in values if v["enabled"]],
                "next_cursor": rows[limit - 1].param_code
                if len(rows) > limit
                else None,
            }

    def execution_status(self, task_id: int) -> str:
        with self.database.orm_session() as session:
            task = (
                session.query(TaskQueueModel)
                .filter_by(
                    id=task_id,
                    env=self.env,
                    app=self.app,
                )
                .one_or_none()
            )
            if task is None:
                return "unresolved"
            if task.status in {"FAILED", "TIMED_OUT"}:
                return "failed"
            return "completed" if task.status == "SUCCEEDED" else "pending"

    def current_bot(self, bot_pk: int) -> dict:
        with self.database.orm_session() as session:
            row = (
                session.query(BotModel)
                .filter(
                    BotModel.id == bot_pk,
                    BotModel.env == self.env,
                    BotModel.avernet_tenant == self.scope[2],
                    BotModel.is_delete == 0,
                )
                .one_or_none()
            )
            return (
                {
                    "bot_id": row.bot_id,
                    "owner_id": row.owner_id,
                    "entity_id": row.entity_id,
                    "space_id": row.space_id,
                }
                if row
                else {}
            )

    def resolve_personal_space(self, owner_id: str) -> int:
        with self.database.orm_session() as session:
            row = (
                session.query(SpaceModel.id)
                .filter(
                    SpaceModel.env == self.env,
                    SpaceModel.space_type == "PERSONAL",
                    SpaceModel.personal_owner_id == owner_id,
                    SpaceModel.deleted_at.is_(None),
                )
                .one_or_none()
            )
            if row is None:
                raise KnowledgeManagementError("SPACE_MEMBER_REQUIRED")
            return row.id
