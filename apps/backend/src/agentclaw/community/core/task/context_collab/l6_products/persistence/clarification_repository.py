"""Transactional persistence for requirement-clarification Runtime facts."""

from dataclasses import asdict

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabNotFoundError as Missing,
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.models import (
    ContextCollabEventModel,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    positive_id,
    shape,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ClarificationRecord,
    SessionRoute,
)
from ..product_profile_service.snapshot_codec import load
from .product_relational_models import ColletRolloutRow, ColletRow, StageRolloutRow
from .runtime_event_writer import (
    append_clarification_event,
    append_receipt_event,
    append_stage_event,
    clarification_event_id,
)

_REQUIRED_KIND = "product_runtime.clarification.required"
_RESULT_KIND = "product_runtime.clarification.result"
_CLOSED_KIND = "product_runtime.clarification.closed"


def _required_record(required, result=None, closed=None) -> ClarificationRecord:
    data = load(required.payload)
    shape(
        data,
        {
            "schema",
            "event_ref",
            "request_id",
            "stage_rollout_id",
            "todo_id",
            "question",
            "context",
            "route",
        },
    )
    if data["schema"] != "product-runtime-clarification-required@1":
        raise Invalid("unsupported clarification required fact")
    shape(
        data["route"],
        {
            "provider",
            "session_id",
            "bot_id",
            "owner_id",
            "lifecycle_stage",
            "run_id",
        },
    )
    result_data = None
    if result is not None:
        result_data = load(result.payload)
        shape(
            result_data,
            {
                "schema",
                "clarification_ref",
                "stage_rollout_id",
                "result",
                "conclusion",
                "participants",
                "confirmed_at",
            },
        )
        if result_data["schema"] != "product-runtime-clarification-result@1":
            raise Invalid("unsupported clarification result fact")
    return ClarificationRecord(
        event_ref=data["event_ref"],
        stage_rollout_id=data["stage_rollout_id"],
        todo_id=data["todo_id"],
        question=data["question"],
        context=data["context"],
        route=SessionRoute(**data["route"]),
        result=result_data["result"] if result_data else None,
        conclusion=result_data["conclusion"] if result_data else None,
        participants=tuple(result_data["participants"]) if result_data else (),
        confirmed_at=result_data["confirmed_at"] if result_data else None,
        closed=closed is not None,
        required_at=required.occurred_at.isoformat(),
        result_at=result.occurred_at.isoformat() if result is not None else None,
    )


class ProductClarificationRepositoryMixin:
    @staticmethod
    def _clarification_event(session, axes, event_ref, kind):
        row = (
            session.query(ContextCollabEventModel)
            .filter_by(
                **axes,
                event_id=clarification_event_id(kind, event_ref),
                event_kind=f"product_runtime.clarification.{kind}",
            )
            .one_or_none()
        )
        return row

    def _clarification_by_ref(self, session, axes, event_ref):
        required = self._clarification_event(session, axes, event_ref, "required")
        if required is None:
            raise Missing("clarification not found in this scope")
        result = self._clarification_event(session, axes, event_ref, "result")
        closed = self._clarification_event(session, axes, event_ref, "closed")
        record = _required_record(required, result, closed)
        if (
            required.collet_stage_rollout_id != record.stage_rollout_id
            or (result and result.collet_stage_rollout_id != record.stage_rollout_id)
            or (closed and closed.collet_stage_rollout_id != record.stage_rollout_id)
        ):
            raise Invalid("clarification facts have inconsistent Stage identity")
        return record, required, result, closed

    def get_open_clarification(self, stage_rollout_id: int):
        positive_id(stage_rollout_id)
        axes = self._axes()
        with self._transaction() as session:
            required = (
                self._query(session, ContextCollabEventModel, axes)
                .filter_by(
                    collet_stage_rollout_id=stage_rollout_id,
                    event_kind=_REQUIRED_KIND,
                )
                .order_by(ContextCollabEventModel.id.desc())
                .first()
            )
            if required is None:
                return None
            data = load(required.payload)
            event_ref = data.get("event_ref") if type(data) is dict else None
            if type(event_ref) is not str:
                raise Invalid("clarification required fact is malformed")
            record, _required, _result, closed = self._clarification_by_ref(
                session, axes, event_ref
            )
            return None if closed is not None else record

    def list_clarifications(
        self, stage_rollout_ids: tuple[int, ...]
    ) -> tuple[ClarificationRecord, ...]:
        if not stage_rollout_ids:
            return ()
        if any(
            type(stage_id) is not int or stage_id <= 0 for stage_id in stage_rollout_ids
        ):
            raise Invalid("stage_rollout_ids must contain positive integers")
        axes = self._axes()
        with self._transaction() as session:
            required_rows = (
                self._query(session, ContextCollabEventModel, axes)
                .filter(
                    ContextCollabEventModel.collet_stage_rollout_id.in_(
                        tuple(dict.fromkeys(stage_rollout_ids))
                    ),
                    ContextCollabEventModel.event_kind == _REQUIRED_KIND,
                )
                .order_by(ContextCollabEventModel.id.asc())
                .all()
            )
            records: list[ClarificationRecord] = []
            for required in required_rows:
                data = load(required.payload)
                event_ref = data.get("event_ref") if type(data) is dict else None
                if type(event_ref) is not str:
                    raise Invalid("clarification required fact is malformed")
                record, _required, _result, _closed = self._clarification_by_ref(
                    session, axes, event_ref
                )
                records.append(record)
            return tuple(records)

    def open_clarification(
        self,
        snapshot,
        revision,
        *,
        request_id,
        payload,
        context,
        result,
        route,
    ):
        axes = self._axes()
        with self._transaction(write=True) as session:
            root = (
                self._query(session, ColletRow, axes)
                .filter_by(id=snapshot.collet.id)
                .with_for_update()
                .one_or_none()
            )
            if root is None:
                raise Missing("product Collet not found in this scope")
            replay = self._find_receipt(
                session, axes, request_id, "clarification_required", payload, context
            )
            if replay is not None:
                return replay
            if (
                root.current_rollout_id != snapshot.current_rollout_id
                or int(root.context_version) != revision
            ):
                raise Conflict("clarification belongs to stale Runtime state")
            rollout = (
                self._query(session, ColletRolloutRow, axes)
                .filter_by(id=root.current_rollout_id)
                .with_for_update()
                .one()
            )
            stage_id = result["stage_rollout_id"]
            stage = (
                self._query(session, StageRolloutRow, axes)
                .filter_by(id=stage_id, collet_rollout_id=rollout.id)
                .with_for_update()
                .one_or_none()
            )
            if stage is None:
                raise Missing("product stage not found in this rollout")
            if stage.status != S.RUNNING.value:
                raise Conflict("stage is not running")
            if (
                not stage.session_id
                or stage.session_id != route.session_id
                or stage.assignee_type != "bot"
                or stage.assignee_uuid != route.bot_id
            ):
                raise Conflict("stage has no matching bound Session route")
            existing = (
                self._query(session, ContextCollabEventModel, axes)
                .filter_by(
                    collet_stage_rollout_id=stage.id,
                    event_kind=_REQUIRED_KIND,
                )
                .order_by(ContextCollabEventModel.id.desc())
                .first()
            )
            if existing is not None:
                existing_ref = load(existing.payload).get("event_ref")
                if type(existing_ref) is not str:
                    raise Invalid("clarification required fact is malformed")
                _record, _required, _result, closed = self._clarification_by_ref(
                    session, axes, existing_ref
                )
                if closed is None:
                    raise Conflict("stage already has an open clarification")
            new_revision = revision + 1
            stage.status = S.REVIEWING.value
            rollout.status = S.REVIEWING.value
            root.status = S.REVIEWING.value
            root.context_version = new_revision
            event_ref = result["event_ref"]
            append_clarification_event(
                session,
                axes,
                root,
                rollout,
                stage,
                context,
                kind="required",
                clarification_ref=event_ref,
                payload={
                    "schema": "product-runtime-clarification-required@1",
                    "event_ref": event_ref,
                    "request_id": request_id,
                    "stage_rollout_id": stage.id,
                    "todo_id": payload["event"]["todo_id"],
                    "question": payload["event"]["question"],
                    "context": payload["event"]["context"],
                    "route": asdict(route),
                },
                revision=new_revision,
            )
            committed = {**result, "revision": new_revision}
            append_receipt_event(
                session,
                axes,
                root,
                context,
                request_id,
                "clarification_required",
                payload,
                committed,
                new_revision,
            )
            session.flush()
            return committed

    def record_clarification_result(
        self,
        *,
        stage_rollout_id,
        clarification_ref,
        payload,
        context,
    ):
        axes = self._axes()
        with self._transaction(write=True) as session:
            record, required, stored_result, closed = self._clarification_by_ref(
                session, axes, clarification_ref
            )
            if record.stage_rollout_id != stage_rollout_id:
                raise Conflict("clarification belongs to a different Stage")
            if closed is not None:
                raise Conflict("clarification is already closed")
            stage = (
                self._query(session, StageRolloutRow, axes)
                .filter_by(id=stage_rollout_id)
                .with_for_update()
                .one_or_none()
            )
            if stage is None or stage.status != S.REVIEWING.value:
                raise Conflict("stage is not waiting for clarification")
            rollout = (
                self._query(session, ColletRolloutRow, axes)
                .filter_by(id=stage.collet_rollout_id)
                .with_for_update()
                .one()
            )
            root = (
                self._query(session, ColletRow, axes)
                .filter_by(id=rollout.collet_id)
                .with_for_update()
                .one()
            )
            owner = PrincipalRef.from_dict(load(root.actor_ref))
            self.authorization.check("report", context, owner)
            expected = {
                "schema": "product-runtime-clarification-result@1",
                "clarification_ref": clarification_ref,
                "stage_rollout_id": stage_rollout_id,
                "result": payload["event"]["result"],
                "conclusion": payload["event"]["conclusion"],
                "participants": payload["event"]["participants"],
                "confirmed_at": payload["event"]["confirmed_at"],
            }
            if stored_result is not None:
                if load(stored_result.payload) != expected:
                    raise Conflict("clarification already has a different result")
                return _required_record(required, stored_result, None)
            revision = int(root.context_version) + 1
            root.context_version = revision
            append_clarification_event(
                session,
                axes,
                root,
                rollout,
                stage,
                context,
                kind="result",
                clarification_ref=clarification_ref,
                payload=expected,
                revision=revision,
            )
            session.flush()
            return ClarificationRecord(
                **{
                    **record.__dict__,
                    "result": expected["result"],
                    "conclusion": expected["conclusion"],
                    "participants": tuple(expected["participants"]),
                    "confirmed_at": expected["confirmed_at"],
                }
            )

    def close_clarification(
        self,
        snapshot,
        revision,
        *,
        clarification_ref,
        message_id,
        route,
        request_id,
        payload,
        context,
        result,
    ):
        axes = self._axes()
        with self._transaction(write=True) as session:
            root = (
                self._query(session, ColletRow, axes)
                .filter_by(id=snapshot.collet.id)
                .with_for_update()
                .one_or_none()
            )
            if root is None:
                raise Missing("product Collet not found in this scope")
            replay = self._find_receipt(
                session, axes, request_id, "clarification_result", payload, context
            )
            if replay is not None:
                return replay
            if (
                root.current_rollout_id != snapshot.current_rollout_id
                or int(root.context_version) != revision
            ):
                raise Conflict("clarification close belongs to stale Runtime state")
            record, _required, stored_result, closed = self._clarification_by_ref(
                session, axes, clarification_ref
            )
            if closed is not None:
                raise Conflict("clarification is already closed")
            if stored_result is None:
                raise Conflict("clarification result is not persisted")
            rollout = (
                self._query(session, ColletRolloutRow, axes)
                .filter_by(id=root.current_rollout_id)
                .with_for_update()
                .one()
            )
            stage_rows = (
                self._query(session, StageRolloutRow, axes)
                .filter_by(collet_rollout_id=rollout.id)
                .with_for_update()
                .all()
            )
            stage = next(
                (row for row in stage_rows if row.id == record.stage_rollout_id), None
            )
            if stage is None or stage.status != S.REVIEWING.value:
                raise Conflict("stage is not waiting for clarification")
            original_route = record.route
            if (
                type(route) is not SessionRoute
                or any(
                    type(value) is not str or not value.strip()
                    for value in asdict(route).values()
                )
                or route.run_id == original_route.run_id
                or (
                    route.provider,
                    route.session_id,
                    route.bot_id,
                    route.owner_id,
                    route.lifecycle_stage,
                )
                != (
                    original_route.provider,
                    original_route.session_id,
                    original_route.bot_id,
                    original_route.owner_id,
                    original_route.lifecycle_stage,
                )
            ):
                raise Conflict(
                    "clarification resume returned a different Session route"
                )
            new_revision = revision + 1
            stage.status = S.RUNNING.value
            states = {S(row.status) for row in stage_rows}
            aggregate = self._aggregate_status(states)
            if aggregate is not None:
                rollout.status = aggregate.value
                root.status = aggregate.value
            root.context_version = new_revision
            append_stage_event(
                session,
                axes,
                root,
                rollout,
                stage,
                "resumed",
                {
                    "revision": new_revision,
                    "status": stage.status,
                    "assignee_type": stage.assignee_type,
                    "assignee_uuid": stage.assignee_uuid,
                    "session_id": route.session_id,
                    "run_id": route.run_id,
                    "route": asdict(route),
                    "schema": "product-runtime-stage-audit@2",
                },
            )
            append_clarification_event(
                session,
                axes,
                root,
                rollout,
                stage,
                context,
                kind="closed",
                clarification_ref=clarification_ref,
                payload={
                    "schema": "product-runtime-clarification-closed@1",
                    "clarification_ref": clarification_ref,
                    "stage_rollout_id": stage.id,
                    "message_id": message_id,
                },
                revision=new_revision,
            )
            committed = {**result, "revision": new_revision}
            append_receipt_event(
                session,
                axes,
                root,
                context,
                request_id,
                "clarification_result",
                payload,
                committed,
                new_revision,
            )
            session.flush()
            return committed
