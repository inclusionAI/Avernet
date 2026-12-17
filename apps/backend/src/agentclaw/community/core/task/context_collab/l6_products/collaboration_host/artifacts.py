"""Shared task_artifact manifests with scoped, attributed Event provenance.

The shared table has no tenant/env/Collet columns. Its row is NOT authority:
require a same-scope provenance Event and match every field on every read.
Manifest + provenance commit atomically under the real Collet lock, using the
same direct transactional INSERT precedent as TaskGraph.save_graph.
"""

import json
from datetime import datetime, timezone
from ...runtime_logging import runtime_logged
from ...errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from ...g1_secure_govern.actor_context import ActorContext
from ...l2_agent_network.network_refs import PrincipalRef
from ...l4_context_primitives.product_values import positive_id
from ..collaboration_runtime.program import ENGINE, canonical, digest
from ..collaboration_runtime.commands import _active
from ..collaboration_runtime.task_validation import (
    validate_artifact_id,
    validate_task_transition,
)
from ...errors import ContextCollabTaskValidationError, TaskRejectionReason as Reason
from ..persistence.product_relational_models import EventRow, ColletRow
from agentclaw.community.core.task.repository.models import TaskArtifactModel
from agentclaw.community.core.task.task_context.task_artifact.models import (
    TextContent,
    content_to_json,
    content_from_json,
    artifact_content_hash,
)

_KIND = "collaboration_dsl.artifact_registered"


class HostArtifacts:
    def __init__(self, storage):
        self.storage = storage

    @staticmethod
    def check_schema(session):
        session.query(TaskArtifactModel).limit(0).all()

    def _root(self, session, collet_id, *, lock=False):
        positive_id(collet_id)
        query = self.storage.query(session, ColletRow).filter_by(id=collet_id)
        row = (query.with_for_update() if lock else query).one_or_none()
        if row is None or row.execution_engine != ENGINE:
            raise Invalid("artifact requires a DSL Collet in this scope")
        return row

    def _event(self, session, root, artifact_id):
        return (
            self.storage.query(session, EventRow)
            .filter_by(
                collab_context_id=root.collab_context_id,
                event_kind=_KIND,
                event_id="dsl_artifact_" + artifact_id,
            )
            .one_or_none()
        )

    @runtime_logged
    def put(self, collet_id, task_id, attempt_id, bot, request_id, name, content):
        if (
            type(content) is not str
            or not content.strip()
            or len(content.encode()) > 32768
            or type(name) is not str
            or not name.strip()
            or len(name) > 255
            or type(request_id) is not str
            or not 0 < len(request_id) <= 128
        ):
            raise Invalid(
                "artifact requires a bounded request, name and nonempty UTF-8 content (32KiB)"
            )
        axes = self.storage.axes()
        artifact_id = digest([axes, collet_id, task_id, attempt_id, bot, request_id])[
            :32
        ]
        value = TextContent(content)
        fingerprint = artifact_content_hash(value)
        with self.storage.transaction(write=True) as session:
            root = self._root(session, collet_id, lock=True)
            existing = self._event(session, root, artifact_id)
            if existing:
                record = self._get(session, root, artifact_id)
                if record["content_hash"] != fingerprint or record["name"] != name:
                    raise Conflict("artifact request identity conflict")
                return {"artifact_id": artifact_id, "content_hash": fingerprint}
            actor = ActorContext(PrincipalRef("bot", bot), "dsl_bot_bridge")
            state = self.storage._load(session, root)
            task, dispatch, stage, active = _active(state, task_id, attempt_id, actor)
            if active:
                validate_task_transition(state, task, stage, "artifact")
            if (
                not active
                or task["status"] != "RUNNING"
                or dispatch["members"][bot]["status"] != "RUNNING"
            ):
                raise Conflict(
                    "artifact upload requires an active delivered task attempt"
                )
            session_id = dispatch["members"][bot]["route"]["session_id"]
            if type(session_id) is not str or not 0 < len(session_id) <= 512:
                raise Invalid("artifact requires its original provider session")
            creator = "dsl_bot_" + digest(bot)
            # Match the shared repository's local-naive datetime/epoch round-trip.
            moment = datetime.now()
            # Shared table stores canonical domain content/hash, not a second format.
            session.add(
                TaskArtifactModel(
                    artifact_id=artifact_id,
                    artifact_name=name,
                    task_id=task_id,
                    node_id=str(task["stage_id"]),
                    attempt=dispatch["attempt_no"],
                    scope_session_id=session_id,
                    kind="text",
                    storage="inline",
                    content=content_to_json(value),
                    content_hash=fingerprint,
                    creator=creator,
                    modifier=creator,
                    gmt_create=moment,
                    gmt_modify=moment,
                )
            )
            session.add(
                EventRow(
                    **axes,
                    collab_context_id=root.collab_context_id,
                    event_id="dsl_artifact_" + artifact_id,
                    event_kind=_KIND,
                    primitive_type="Artifact",
                    actor_ref=canonical(actor.actor.to_dict()),
                    visibility="private",
                    context_version_after=root.context_version,
                    occurred_at=datetime.now(timezone.utc),
                    payload=canonical(
                        {
                            "artifact_id": artifact_id,
                            "collet_id": collet_id,
                            "task_id": task_id,
                            "attempt_id": attempt_id,
                            "node_id": str(task["stage_id"]),
                            "attempt": dispatch["attempt_no"],
                            "creator_bot": bot,
                            "creator": creator,
                            "scope_session_id": session_id,
                            "name": name,
                            "content_hash": fingerprint,
                        }
                    ),
                )
            )
            session.flush()
        return {"artifact_id": artifact_id, "content_hash": fingerprint}

    def _get(self, session, root, artifact_id):
        event = self._event(session, root, artifact_id)
        if event is None:
            raise ContextCollabTaskValidationError(Reason.ARTIFACT_NOT_FOUND)
        body = json.loads(event.payload)
        if (
            body["collet_id"] != root.id
            or body["artifact_id"] != artifact_id
            or json.loads(event.actor_ref)
            != PrincipalRef("bot", body["creator_bot"]).to_dict()
        ):
            raise Invalid("artifact creator/Collet provenance mismatch")
        rows = (
            session.query(TaskArtifactModel)
            .filter_by(artifact_id=artifact_id)
            .limit(2)
            .all()
        )
        if len(rows) != 1:
            raise Invalid("missing or ambiguous task artifact manifest")
        row = rows[0]
        try:
            content = content_from_json(row.content)
        except (ValueError, TypeError) as error:
            raise Invalid("corrupt task artifact content") from error
        expected = {
            "task_id": body["task_id"],
            "node_id": body["node_id"],
            "attempt": body["attempt"],
            "scope_session_id": body["scope_session_id"],
            "artifact_name": body["name"],
            "creator": body["creator"],
            "content_hash": body["content_hash"],
            "kind": "text",
            "storage": "inline",
        }
        if (
            not isinstance(content, TextContent)
            or any(getattr(row, key) != val for key, val in expected.items())
            or row.content_hash != artifact_content_hash(content)
        ):
            raise Invalid("missing or corrupt task artifact")
        return {
            **{
                k: body[k]
                for k in (
                    "artifact_id",
                    "collet_id",
                    "task_id",
                    "attempt_id",
                    "creator_bot",
                    "name",
                    "content_hash",
                )
            },
            "content": content.text,
        }

    @runtime_logged
    def get(self, artifact_id, collet_id):
        validate_artifact_id(artifact_id)
        with self.storage.transaction() as session:
            root = self._root(session, collet_id)
            return self._get(session, root, artifact_id)

    @runtime_logged
    def list(self, collet_id, task_id, attempt_id):
        with self.storage.transaction() as session:
            root = self._root(session, collet_id)
            # Index starts with tenant/env/context; no unscoped manifest enumeration.
            rows = (
                self.storage.query(session, EventRow)
                .filter_by(
                    collab_context_id=root.collab_context_id,
                    event_kind=_KIND,
                )
                .order_by(EventRow.id)
                .limit(10001)
                .all()
            )
            if len(rows) > 10000:
                raise Invalid("artifact provenance read budget exceeded")
            records = [json.loads(row.payload) for row in rows]
            ids = [
                r["artifact_id"]
                for r in records
                if r["task_id"] == task_id and r["attempt_id"] == attempt_id
            ]
            if len(ids) > 100:
                raise Invalid("group artifact read budget exceeded")
            return [self._get(session, root, identity) for identity in ids]
