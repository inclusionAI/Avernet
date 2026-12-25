"""Scope-checked SQL UoW for the independent DSL engine.

Business rows are authorities; append-only per-invocation journal events retain
control facts. A process-local aggregate is only a transaction workset.
"""

from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import json
from uuid import uuid4

from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from ...collaboration import CandidateScope, CandidateScopeBinding
from ...errors import (
    ContextCollabNotFoundError as Missing,
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from ...l2_agent_network.network_refs import PrincipalRef
from ...l4_context_primitives.persistence.models import (
    ContextCollabTaskModel as TaskRow,
)
from .program import (
    ENGINE,
    Program,
    canonical,
    digest,
)
from ...l4_context_primitives.task_handoff import (
    TaskHandoffPayload,
    HandoffSkillBindings,
    SkillBinding,
)
from .candidate_scope import PRODUCT_COLLET_CANDIDATE_HOOK
from ...g1_secure_govern.candidate_scope import snapshot_binding
from .settings import CollaborationSettings
from .state import RuntimeState
from .observation import observe
from ..persistence.product_relational_models import (
    ProductProfileRow,
    ColletRow,
    ColletRolloutRow,
    StageRolloutRow,
    EventRow,
)
from ..persistence.collaboration_models import CollaborationDispatchRow


def _json_list(value, field):
    try:
        result = json.loads(value)
    except (TypeError, ValueError):
        raise Invalid(f"DSL Stage {field} is corrupt") from None
    if type(result) is not list:
        raise Invalid(f"DSL Stage {field} is corrupt")
    return result


class _ClaimDenied(Exception):
    """Roll back a tentative reservation without publishing a commit signal."""


class CollaborationStorage:
    def __init__(self, db: DatabasePlugin, authorization):
        self.db, self.authorization = db, authorization
        self.on_commit = None
        self.can_claim = None

    @staticmethod
    def axes():
        return {
            "avernet_tenant": get_current_avernet_tenant(),
            "env": get_current_env(),
        }

    def query(self, session, model):
        return session.query(model).filter_by(**self.axes())

    @contextmanager
    def transaction(self, write=False):
        with self.db.transactional_orm_session() as session:
            dialect = session.get_bind().dialect.name
            connection = (
                session.connection(
                    execution_options={"isolation_level": "REPEATABLE READ"}
                )
                if dialect == "mysql"
                else session.connection()
            )
            if connection.dialect.name == "sqlite":
                if not connection.connection.driver_connection.in_transaction:
                    connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
            elif connection.dialect.name != "mysql":
                raise Invalid(
                    "DSL storage requires validated SQLite/MySQL transactions"
                )
            yield session

    def engine_for(self, kind, identity=None, name=None):
        models = {
            "profile": ProductProfileRow,
            "collet": ColletRow,
            "rollout": ColletRolloutRow,
            "stage": StageRolloutRow,
        }
        model = models[kind]
        with self.transaction() as session:
            row = (
                self.query(session, model)
                .filter_by(**({"name": name} if name is not None else {"id": identity}))
                .one_or_none()
            )
            if row is None:
                return None
            if kind == "rollout":
                row = (
                    self.query(session, ColletRow)
                    .filter_by(id=row.collet_id)
                    .one_or_none()
                )
            elif kind == "stage":
                rollout = (
                    self.query(session, ColletRolloutRow)
                    .filter_by(id=row.collet_rollout_id)
                    .one_or_none()
                )
                row = (
                    self.query(session, ColletRow)
                    .filter_by(id=rollout.collet_id)
                    .one_or_none()
                    if rollout
                    else None
                )
            if row is None:
                raise Invalid("broken DSL entity parent chain")
            if row.execution_engine not in {None, ENGINE, "collaboration_pending_v1"}:
                raise Invalid("unsupported collaboration execution engine")
            return row.execution_engine

    def locate(self, kind, identity):
        with self.transaction() as session:
            if kind == "stage":
                stage = (
                    self.query(session, StageRolloutRow)
                    .filter_by(id=identity)
                    .one_or_none()
                )
                if stage is None:
                    raise Missing("Stage not found")
                identity = stage.collet_rollout_id
            rollout = (
                self.query(session, ColletRolloutRow)
                .filter_by(id=identity)
                .one_or_none()
            )
            if rollout is None:
                raise Missing("rollout not found")
            return rollout.collet_id

    def locate_task(self, task_id, attempt_id):
        """Resolve the Collet scope from an exact frozen task attempt."""

        with self.transaction() as session:
            dispatch = (
                self.query(session, CollaborationDispatchRow)
                .filter_by(dispatch_id=attempt_id)
                .one_or_none()
            )
            if (
                dispatch is None
                or dispatch.task_id != task_id
                or dispatch.execution_engine != ENGINE
            ):
                raise Missing("Task attempt not found in this scope")
            return dispatch.collet_id

    def _root(self, session, collet_id, actor, action, *, lock=False):
        query = self.query(session, ColletRow).filter_by(id=collet_id)
        row = (query.with_for_update() if lock else query).one_or_none()
        if row is None:
            raise Missing("Collet not found in this scope")
        if (
            row.execution_engine != ENGINE
            or row.current_rollout_id is not None
            or row.execution_snapshot is None
        ):
            raise Invalid("not a valid DSL Collet")
        owner = PrincipalRef.from_dict(json.loads(row.actor_ref))
        self.authorization.check(action, actor, owner)
        return row

    def read(self, collet_id, actor):
        with self.transaction() as session:
            row = self._root(session, collet_id, actor, "read")
            return self._load(session, row)

    def candidate_scope(self, reference, actor):
        """Return the explicit allowlist frozen on one product Collet.

        The reference is the row's collab-context token from the original
        server-side binding. Authorization remains owner-scoped and the complete
        snapshot digest is checked before any participant ID is returned.
        """

        with self.transaction() as session:
            row = (
                self.query(session, ColletRow)
                .filter_by(collab_context_id="collet_" + reference)
                .one_or_none()
            )
            if row is None:
                raise Missing("candidate scope Collet not found")
            if row.execution_engine != ENGINE or row.execution_snapshot is None:
                raise Invalid("invalid product candidate scope Collet")
            owner = PrincipalRef.from_dict(json.loads(row.actor_ref))
            self.authorization.check("read", actor, owner)
            try:
                snapshot = json.loads(row.execution_snapshot)
            except (TypeError, ValueError):
                raise Invalid("invalid product candidate scope snapshot") from None
            if type(snapshot) is not dict or digest(
                {k: v for k, v in snapshot.items() if k != "snapshot_digest"}
            ) != snapshot.get("snapshot_digest"):
                raise Invalid("product candidate scope snapshot integrity failure")
            if snapshot_binding(snapshot) != CandidateScopeBinding(
                PRODUCT_COLLET_CANDIDATE_HOOK, reference
            ):
                raise Invalid("candidate scope hook does not own this Collet")
            value = snapshot.get("explicit_candidate_scope")
            if type(value) is not dict or set(value) - {"kind", "bot_ids"}:
                raise Invalid("missing/invalid explicit candidate scope")
            bot_ids = value.get("bot_ids")
            if type(bot_ids) is not list or any(
                type(identity) is not str for identity in bot_ids
            ):
                raise Invalid("invalid explicit candidate scope")
            try:
                scope = CandidateScope(value.get("kind"), tuple(bot_ids))
            except (ValueError, TypeError):
                raise Invalid("invalid explicit candidate scope") from None
            if scope.kind != "allowlist" or not scope.bot_ids:
                raise Invalid("explicit candidate scope contains no eligible Bots")
            return scope

    def mutate(self, collet_id, actor, action, operation):
        with suppress(_ClaimDenied), self.transaction(write=True) as session:
            claiming = action == "claim"
            row = self._root(
                session, collet_id, actor, "dispatch" if claiming else action, lock=True
            )
            state = self._load(session, row)
            before = self._fingerprint(state)
            result = operation(state)
            if self._fingerprint(state) != before or state.journal:
                self.save(session, row, state, actor)
                # Check last: never lock shared configuration while replaying
                # history. A rejected claim rolls back the entire tick, including
                # any Stage allocations. Prior fences can still settle.
                if (
                    claiming
                    and self.can_claim is not None
                    and not self.can_claim(session)
                ):
                    raise _ClaimDenied
            return result

    @staticmethod
    def _fingerprint(state):
        return canonical(
            [
                state.collet,
                state.rollouts,
                state.stages,
                state.tasks,
                state.dispatches,
                state.invocations,
                state.receipts,
            ]
        )

    def _load(self, session, row):
        snapshot = json.loads(row.execution_snapshot)
        if snapshot.get("execution_engine") != ENGINE or digest(
            {k: v for k, v in snapshot.items() if k != "snapshot_digest"}
        ) != snapshot.get("snapshot_digest"):
            raise Invalid("DSL execution snapshot integrity failure")
        limits = snapshot["limits"]
        CollaborationSettings(
            HandoffSkillBindings(
                tuple(SkillBinding.from_dict(s) for s in snapshot["skills"])
            ),
            limits,
        )
        Program.from_dict(snapshot["definition"]["resolved_definition"]["program"])
        rollouts = [
            {
                "id": r.id,
                "ordinal": r.ordinal,
                "root_rollout_id": r.root_rollout_id,
                "generation": r.generation,
                "predecessor_id": r.predecessor_id,
                "content": r.content,
                "status": r.status,
            }
            for r in self.query(session, ColletRolloutRow)
            .filter_by(collet_id=row.id)
            .order_by(ColletRolloutRow.ordinal)
            .limit(limits["max_total_rollout_revisions"] + 1)
            .all()
        ]
        if (
            not rollouts
            or len(rollouts) > snapshot["limits"]["max_total_rollout_revisions"]
        ):
            raise Invalid("missing/unbounded DSL rollout history")
        validate_lineage(rollouts)
        ids = [r["id"] for r in rollouts]
        stage_rows = (
            self.query(session, StageRolloutRow)
            .filter(StageRolloutRow.collet_rollout_id.in_(ids))
            .order_by(StageRolloutRow.id)
            .limit(limits["max_stage_count"] + 1)
            .all()
        )
        stages = [
            {
                "id": s.id,
                "node_key": s.node_key,
                "rollout_id": s.collet_rollout_id,
                "name": s.name,
                "status": s.status,
                "active_task_id": s.active_task_id,
                "assignee_type": s.assignee_type,
                "assignee_uuid": s.assignee_uuid,
                "session_id": s.session_id,
                "input": s.input,
                "acceptances": _json_list(s.acceptances, "acceptances"),
                "artifacts": _json_list(s.artifacts, "artifacts"),
                "error_msg": s.error_msg,
            }
            for s in stage_rows
        ]
        tasks = {}
        for t in (
            self.query(session, TaskRow)
            .filter_by(collet_id=row.id)
            .limit(
                limits["max_stage_count"] * limits["max_task_revisions_per_stage"] + 1
            )
            .all()
        ):
            data = json.loads(t.task_data)
            if (
                t.execution_engine != ENGINE
                or data.get("schema") != "context-collab/task@2"
                or data.get("task_id") != t.task_id
                or data.get("revision") != t.task_version
                or data.get("predecessor_task_id") != t.predecessor_task_id
                or data.get("rollout_id") != t.collet_rollout_id
                or data.get("stage_id") != t.stage_rollout_id
                or t.collab_context_id != row.collab_context_id
                or data.get("spec_digest") != digest(data["spec"])
            ):
                raise Invalid("DSL Task row identity/spec mismatch")
            tasks[t.task_id] = data
        dispatches = {}
        for d in (
            self.query(session, CollaborationDispatchRow)
            .filter_by(collet_id=row.id)
            .limit(snapshot["limits"]["max_total_dispatches"] + 1)
            .all()
        ):
            data = json.loads(d.delivery_state)
            payload = json.loads(d.handoff_payload)
            check = {k: v for k, v in payload.items() if k != "payload_digest"}
            if (
                d.execution_engine != ENGINE
                or data.get("dispatch_id") != d.dispatch_id
                or data.get("status") != d.status
                or data.get("attempt_no") != d.attempt_no
                or data.get("fence") != d.fence
                or data.get("task_id") != d.task_id
                or data.get("stage_id") != d.stage_rollout_id
                or data.get("rollout_id") != d.collet_rollout_id
                or payload.get("payload_digest") != digest(check)
                or d.payload_digest != payload["payload_digest"]
            ):
                raise Invalid("DSL dispatch identity/payload mismatch")
            handoff = TaskHandoffPayload.from_dict(payload)
            if (
                handoff.task_id != d.task_id
                or handoff.attempt_id != d.dispatch_id
                or payload["trace"].get("collet_id") != row.id
                or payload["trace"].get("stage_rollout_id") != d.stage_rollout_id
            ):
                raise Invalid("DSL handoff identity mismatch")
            data["payload"], data["instruction"] = payload, d.rendered_instruction
            dispatches[d.dispatch_id] = data
        if (
            len(stages) > snapshot["limits"]["max_stage_count"]
            or len(tasks)
            > snapshot["limits"]["max_stage_count"]
            * snapshot["limits"]["max_task_revisions_per_stage"]
            or len(dispatches) > snapshot["limits"]["max_total_dispatches"]
        ):
            raise Invalid("DSL aggregate exceeds persisted execution budgets")
        stage_ids = {s["id"] for s in stages}
        if len(stage_ids) != len(stages) or len({s["node_key"] for s in stages}) != len(
            stages
        ):
            raise Invalid("duplicate DSL Stage identity/node")
        for s in stages:
            task = tasks.get(s["active_task_id"])
            if (
                not s["node_key"]
                or task is None
                or task["stage_id"] != s["id"]
                or task["rollout_id"] != s["rollout_id"]
            ):
                raise Invalid("invalid active Stage Task")
        for t in tasks.values():
            if t["stage_id"] not in stage_ids or t["rollout_id"] not in ids:
                raise Invalid("orphan DSL Task")
            predecessor = t["predecessor_task_id"]
            seen = {t["task_id"]}
            while predecessor:
                previous = tasks.get(predecessor)
                if (
                    predecessor in seen
                    or previous is None
                    or previous["stage_id"] != t["stage_id"]
                ):
                    raise Invalid("invalid Task predecessor chain")
                seen.add(predecessor)
                predecessor = previous["predecessor_task_id"]
        for d in dispatches.values():
            t = tasks.get(d["task_id"])
            if t is None or (t["stage_id"], t["rollout_id"]) != (
                d["stage_id"],
                d["rollout_id"],
            ):
                raise Invalid("orphan DSL dispatch")
        invocations, receipts = {}, {}
        events = (
            self.query(session, EventRow)
            .filter_by(collab_context_id=row.collab_context_id)
            .order_by(EventRow.id)
            .limit(100001)
            .all()
        )
        if (
            len(events) > 100000
            or sum(len(e.payload.encode()) for e in events) > 64 * 1024 * 1024
        ):
            raise Invalid("DSL journal read budget exceeded")
        for event in events:
            if not event.event_kind.startswith("collaboration_dsl."):
                raise Invalid("mixed-engine event history")
            payload = json.loads(event.payload)
            if event.event_kind == "collaboration_dsl.invocation":
                invocations[payload["key"]] = payload["value"]
            elif event.event_kind == "collaboration_dsl.receipt":
                receipts[payload["key"]] = payload["value"]
        for rollout in rollouts:
            rollout["error_msg"] = invocations.get(f"{rollout['id']}:root", {}).get(
                "error_msg", ""
            )
        state = RuntimeState(
            {
                "id": row.id,
                "content": row.content,
                "status": row.status,
                "revision": row.context_version,
                "stopped": any(v.get("stopped") for v in invocations.values()),
                "owner": json.loads(row.actor_ref),
            },
            snapshot,
            rollouts,
            stages,
            tasks,
            dispatches,
            invocations,
            receipts,
            lambda value: self._allocate_stage(session, value),
            lambda value: self._allocate_rollout(session, row.id, value),
        )
        return state

    def _allocate_stage(self, session, value):
        row = StageRolloutRow(
            **self.axes(),
            collet_rollout_id=value["rollout_id"],
            node_key=value["node_key"],
            active_task_id=None,
            name=value["name"],
            status="CREATED",
            input=value.get("input", ""),
            acceptances=canonical(value.get("acceptances", [])),
            error_msg=value.get("error_msg", ""),
            artifacts=canonical(value.get("artifacts", [])),
        )
        session.add(row)
        session.flush()
        return row.id

    def _allocate_rollout(self, session, collet_id, value):
        row = ColletRolloutRow(
            **self.axes(),
            collet_id=collet_id,
            **{
                k: value[k]
                for k in (
                    "ordinal",
                    "predecessor_id",
                    "root_rollout_id",
                    "generation",
                    "content",
                    "status",
                )
            },
        )
        session.add(row)
        session.flush()
        return row.id

    def event(self, session, row, kind, payload, actor, revision):
        session.add(
            EventRow(
                **self.axes(),
                collab_context_id=row.collab_context_id,
                event_id="dsl_" + uuid4().hex,
                event_kind="collaboration_dsl." + kind,
                primitive_type="Collaboration",
                actor_ref=canonical(actor.actor.to_dict()),
                visibility="private",
                payload=canonical(payload),
                context_version_after=revision,
                occurred_at=datetime.now(timezone.utc),
            )
        )

    def save(self, session, row, state, actor):
        expected = row.context_version
        revision = expected + 1
        # Parent lock and SQL CAS cover databases where SELECT FOR UPDATE is not effective.
        changed = (
            self.query(session, ColletRow)
            .filter_by(id=row.id, context_version=expected, execution_engine=ENGINE)
            .update(
                {"context_version": revision, "status": state.collet["status"]},
                synchronize_session=False,
            )
        )
        if changed != 1:
            raise Conflict("DSL Collet revision conflict")
        if state.collet["stopped"]:
            state.invocations["control"] = {"stopped": True}
        old_invocations, old_receipts = {}, {}
        for e in (
            self.query(session, EventRow)
            .filter_by(collab_context_id=row.collab_context_id)
            .order_by(EventRow.id)
            .all()
        ):
            if e.event_kind in {
                "collaboration_dsl.invocation",
                "collaboration_dsl.receipt",
            }:
                value = json.loads(e.payload)
                (
                    old_invocations
                    if e.event_kind.endswith("invocation")
                    else old_receipts
                )[value["key"]] = value["value"]
        for kind, values, old in (
            ("invocation", state.invocations, old_invocations),
            ("receipt", state.receipts, old_receipts),
        ):
            for key, value in values.items():
                if old.get(key) != value:
                    self.event(
                        session,
                        row,
                        kind,
                        {"key": key, "value": value},
                        actor,
                        revision,
                    )
        for value in state.journal:
            self.event(session, row, value["kind"], value, actor, revision)
        for r in state.rollouts:
            if (
                self.query(session, ColletRolloutRow)
                .filter_by(id=r["id"], collet_id=row.id)
                .update({"status": r["status"]}, synchronize_session=False)
                != 1
            ):
                raise Conflict("DSL rollout write conflict")
        for stage in state.stages:
            if (
                self.query(session, StageRolloutRow)
                .filter_by(id=stage["id"], collet_rollout_id=stage["rollout_id"])
                .update(
                    {
                        "status": stage["status"],
                        "active_task_id": stage["active_task_id"],
                        "assignee_type": stage["assignee_type"],
                        "assignee_uuid": stage["assignee_uuid"],
                        "session_id": stage["session_id"],
                        "input": stage["input"],
                        "acceptances": canonical(stage["acceptances"]),
                        "error_msg": stage["error_msg"],
                        "artifacts": canonical(stage["artifacts"]),
                    },
                    synchronize_session=False,
                )
                != 1
            ):
                raise Conflict("DSL Stage write conflict")
        existing_tasks = {
            t.task_id: t
            for t in self.query(session, TaskRow).filter_by(collet_id=row.id).all()
        }
        for identity, value in state.tasks.items():
            t = existing_tasks.get(identity)
            if t is None:
                t = TaskRow(
                    **self.axes(),
                    task_id=identity,
                    collab_context_id=row.collab_context_id,
                    parent_task_ref=None,
                    execution_engine=ENGINE,
                    collet_id=row.id,
                    collet_rollout_id=value["rollout_id"],
                    stage_rollout_id=value["stage_id"],
                    predecessor_task_id=value["predecessor_task_id"],
                )
                session.add(t)
            t.task_data, t.task_version = canonical(value), value["revision"]
        existing_dispatches = {
            d.dispatch_id: d
            for d in self.query(session, CollaborationDispatchRow)
            .filter_by(collet_id=row.id)
            .all()
        }
        for identity, value in state.dispatches.items():
            d = existing_dispatches.get(identity)
            if d is None:
                d = CollaborationDispatchRow(
                    **self.axes(),
                    dispatch_id=identity,
                    execution_engine=ENGINE,
                    collet_id=row.id,
                    collet_rollout_id=value["rollout_id"],
                    stage_rollout_id=value["stage_id"],
                    task_id=value["task_id"],
                    attempt_no=value["attempt_no"],
                    handoff_payload=canonical(value["payload"]),
                    rendered_instruction=value["instruction"],
                    payload_digest=value["payload"]["payload_digest"],
                )
                session.add(d)
            d.status, d.fence, d.error_info = (
                value["status"],
                value["fence"],
                value["error"],
            )
            sending = [m for m in value["members"].values() if m["status"] == "SENDING"]
            d.lease_owner = sending[-1].get("lease_owner") if sending else None
            d.lease_until = (
                datetime.fromtimestamp(
                    max(m["started"] for m in sending) + 90, timezone.utc
                ).replace(tzinfo=None)
                if sending
                else None
            )
            d.delivery_state = canonical(
                {k: v for k, v in value.items() if k not in {"payload", "instruction"}}
            )
        session.flush()
        state.collet["revision"] = revision
        observe(session, state, expected == 1, self.on_commit)

    def pending(self, limit, *, after_id=0):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise Invalid("invalid DSL worker batch limit")
        if type(after_id) is not int or after_id < 0:
            raise Invalid("invalid DSL worker cursor")
        with self.transaction() as session:
            from sqlalchemy import or_

            cancellations = (
                self.query(session, CollaborationDispatchRow)
                .filter(
                    CollaborationDispatchRow.collet_id == ColletRow.id,
                    CollaborationDispatchRow.status == "CANCEL_PENDING",
                )
                .exists()
            )
            return [
                r.id
                for r in self.query(session, ColletRow)
                .filter(
                    ColletRow.execution_engine == ENGINE,
                    ColletRow.id > after_id,
                    or_(
                        ColletRow.status.in_(
                            ["CREATED", "RUNNING", "BLOCKED", "AWAITING_REVIEW"]
                        ),
                        cancellations,
                    ),
                )
                .order_by(ColletRow.id)
                .limit(limit)
                .all()
            ]


def validate_lineage(rollouts):
    values = {r["id"]: r for r in rollouts}
    successors = set()
    roots = set()
    for r in rollouts:
        predecessor = r["predecessor_id"]
        if predecessor is None:
            if r["root_rollout_id"] != r["id"] or r["generation"] != 0:
                raise Invalid("invalid initial rollout root")
            roots.add(r["id"])
        else:
            previous = values.get(predecessor)
            if (
                previous is None
                or predecessor in successors
                or previous["root_rollout_id"] != r["root_rollout_id"]
                or previous["generation"] + 1 != r["generation"]
            ):
                raise Invalid("broken/forked/cyclic rollout lineage")
            successors.add(predecessor)
    if any(r["root_rollout_id"] not in roots for r in rollouts):
        raise Invalid("rollout refers to a missing initial root")
