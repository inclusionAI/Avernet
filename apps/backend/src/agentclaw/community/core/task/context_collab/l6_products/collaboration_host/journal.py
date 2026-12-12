"""Append-only provider receipts in the existing collaboration Event journal.

Each operation belongs to a real DSL Collet. Lock that Collet before appending;
never UPDATE an Event and never hold the lock over provider I/O.
"""

import json
from datetime import datetime, timezone
from sqlalchemy.exc import IntegrityError
from ...errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from ...l2_agent_network.network_refs import PrincipalRef
from ...l4_context_primitives.product_values import positive_id
from ...g1_secure_govern.actor_context import ActorContext
from ..collaboration_runtime.program import ENGINE, canonical, digest
from ..collaboration_runtime.storage import CollaborationStorage
from ..persistence.product_relational_models import EventRow, ColletRow
from .artifacts import HostArtifacts

_PREFIX = "collaboration_dsl.host_operation."
_ACTOR = ActorContext(
    PrincipalRef("system", "collaboration-dsl-worker"), "host_journal"
)


class HostJournal:
    def __init__(self, storage: CollaborationStorage):
        self.storage = storage
        self.artifacts = HostArtifacts(storage)

    def check_schema(self):
        try:
            with self.storage.transaction() as session:
                self.storage.query(session, EventRow).limit(0).all()
                self.artifacts.check_schema(session)
        except Exception as error:
            raise Invalid(
                "DSL host requires existing collaboration Event/task_artifact schema"
            ) from error

    def _root(self, session, collet_id, *, lock=False):
        positive_id(collet_id)
        query = self.storage.query(session, ColletRow).filter_by(id=collet_id)
        row = (query.with_for_update() if lock else query).one_or_none()
        if row is None or row.execution_engine != ENGINE:
            raise Invalid("Host operation requires a DSL Collet in this scope")
        return row

    @staticmethod
    def _key(operation_id):
        if type(operation_id) is not str or not 0 < len(operation_id) <= 128:
            raise Invalid("invalid Host operation identity")
        return "dsl_host_" + digest(operation_id) + "_"

    def _events(self, session, root, operation_id):
        events = (
            self.storage.query(session, EventRow)
            .filter(
                EventRow.collab_context_id == root.collab_context_id,
                EventRow.event_id.startswith(self._key(operation_id)),
                EventRow.event_kind.startswith(_PREFIX),
            )
            .order_by(EventRow.id)
            .limit(1025)
            .all()
        )
        if (
            len(events) > 1024
            or sum(len(e.payload.encode()) for e in events) > 4 * 1024 * 1024
        ):
            raise Invalid("Host operation journal budget exceeded")
        return events

    def _read(self, session, root, operation_id):
        events = self._events(session, root, operation_id)
        if not events:
            return None, 0
        record = None
        for index, event in enumerate(events):
            if event.event_id != self._key(operation_id) + str(index):
                raise Invalid("broken Host operation event lineage")
            body = json.loads(event.payload)
            if body.get("operation_id") != operation_id:
                raise Invalid("Host operation event identity mismatch")
            if index == 0:
                if event.event_kind != _PREFIX + "reserved":
                    raise Invalid("Host operation reservation is missing")
                record = body["record"]
                if record["fingerprint"] != digest([record["kind"], record["request"]]):
                    raise Invalid("Host operation fingerprint mismatch")
                record["collet_id"] = root.id
            else:
                if event.event_kind != _PREFIX + "observed":
                    raise Invalid("invalid Host operation observation")
                self._merge(record, body["progress"], body["result"])
        return record, len(events)

    @staticmethod
    def _merge(record, progress, result):
        if any(
            k in record["progress"] and record["progress"][k] != v
            for k, v in progress.items()
        ):
            raise Conflict("provider progress is immutable")
        record["progress"].update(progress)
        if result is not None:
            if record["result"] is not None and record["result"] != result:
                raise Conflict("provider result is immutable")
            record["status"], record["result"] = "COMPLETED", result

    def _append(self, session, root, operation_id, index, kind, body):
        session.add(
            EventRow(
                **self.storage.axes(),
                collab_context_id=root.collab_context_id,
                event_id=self._key(operation_id) + str(index),
                event_kind=_PREFIX + kind,
                primitive_type="Collaboration",
                actor_ref=canonical(_ACTOR.actor.to_dict()),
                visibility="private",
                payload=canonical({"operation_id": operation_id, **body}),
                context_version_after=root.context_version,
                occurred_at=datetime.now(timezone.utc),
            )
        )

    def get(self, operation_id, collet_id):
        with self.storage.transaction() as session:
            root = self._root(session, collet_id)
            return self._read(session, root, operation_id)[0]

    def reserve(self, operation_id, kind, payload, *, collet_id, result=None):
        fingerprint = digest([kind, payload])
        try:
            with self.storage.transaction(write=True) as session:
                root = self._root(session, collet_id, lock=True)
                record, _ = self._read(session, root, operation_id)
                if record:
                    if record["fingerprint"] != fingerprint:
                        raise Conflict(
                            "provider operation identity reused with different input"
                        )
                    return False
                self._append(
                    session,
                    root,
                    operation_id,
                    0,
                    "reserved",
                    {
                        "record": {
                            "kind": kind,
                            "fingerprint": fingerprint,
                            "status": "COMPLETED" if result is not None else "STARTED",
                            "request": payload,
                            "progress": {},
                            "result": result,
                        }
                    },
                )
            return True
        except IntegrityError:
            record = self.get(operation_id, collet_id)
            if record is None or record["fingerprint"] != fingerprint:
                raise Conflict("provider operation reservation conflict") from None
            return False

    def update(self, operation_id, collet_id, *, progress=None, result=None):
        with self.storage.transaction(write=True) as session:
            root = self._root(session, collet_id, lock=True)
            record, index = self._read(session, root, operation_id)
            if record is None:
                raise Invalid("Host operation reservation is missing")
            previous = canonical(record)
            self._merge(record, progress or {}, result)
            if canonical(record) != previous:
                self._append(
                    session,
                    root,
                    operation_id,
                    index,
                    "observed",
                    {
                        "progress": progress or {},
                        "result": result,
                    },
                )

    def put_artifact(
        self, collet_id, task_id, attempt_id, bot, request_id, name, content
    ):
        return self.artifacts.put(
            collet_id, task_id, attempt_id, bot, request_id, name, content
        )

    def task_artifacts(self, collet_id, task_id, attempt_id):
        return self.artifacts.list(collet_id, task_id, attempt_id)

    def artifact(self, artifact_id, collet_id):
        return self.artifacts.get(artifact_id, collet_id)
