"""Coalesce a task in the same DB transaction as the work it will consume."""

import json

from agentclaw.community.core.task_queue.repository.trace_carrier import encode_trace_carrier
from agentclaw.community.core.task_queue.types import TaskStatus


class CoalescingTaskQueueCommands:
    def _pending_task(
        self, session, *, task_type, payload_json, delay_seconds, deadline_seconds,
        env, app, idempotency_key, trace_id, trace_carrier,
    ):
        return self.Model(
            task_type=task_type,
            payload=payload_json,
            status=TaskStatus.PENDING.value,
            run_at=self._now_plus(session, delay_seconds),
            deadline_at=self._now_plus(session, deadline_seconds),
            attempts=0,
            env=env,
            app=app,
            idempotency_key=idempotency_key,
            active_idempotency_key=idempotency_key,
            trace_id=trace_id,
            trace_carrier=encode_trace_carrier(trace_carrier),
        )

    def signal_in_transaction(
        self, *, session, task_type: str, payload: dict, deadline_seconds: int,
        env: str, app: str, idempotency_key: str, trace_id: str | None,
        trace_carrier: dict | None,
    ) -> None:
        """Caller serializes producers of this key in the enclosing transaction."""
        payload_json = json.dumps(payload, ensure_ascii=False)
        holder = session.query(self.Model).filter_by(
            env=env, app=app, task_type=task_type, active_idempotency_key=idempotency_key,
        ).with_for_update().one_or_none()
        if holder is None:
            session.add(self._pending_task(
                session, task_type=task_type, payload_json=payload_json, delay_seconds=0,
                deadline_seconds=deadline_seconds, env=env, app=app,
                idempotency_key=idempotency_key, trace_id=trace_id, trace_carrier=trace_carrier,
            ))
        else:
            holder.payload = payload_json
            holder.deadline_at = self._now_plus(session, deadline_seconds)
            if holder.status == TaskStatus.PENDING:
                holder.run_at = self._now_plus(session, 0)

    def complete_if_current(self, *, task_id: int, worker_id: str, payload: dict) -> bool:
        with self._db.orm_session() as session:
            model = self.Model
            affected = session.query(model).filter(
                self._holder_filter(task_id, worker_id),
                model.payload == json.dumps(payload, ensure_ascii=False),
            ).update({
                model.status: TaskStatus.SUCCEEDED.value,
                model.claimed_by: None,
                model.lease_expires_at: None,
                model.active_idempotency_key: None,
            }, synchronize_session=False)
        return affected == 1
