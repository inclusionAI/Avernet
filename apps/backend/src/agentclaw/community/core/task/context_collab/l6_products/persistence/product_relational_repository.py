"""Storage-only business UoW; deliberately NOT the snapshot RolloutRepository.

This implements the independently representable creation/read operations. The
legacy engine cannot consume these views: bindings, attempts, leases, routes,
CAS revisions and MultiRollout control facts have no approved durable mapping.
Do not bind this repository to the old runtime Protocol or start its worker.
"""

from contextlib import contextmanager
from hashlib import sha256
from time import time
from dataclasses import asdict
import json
from uuid import uuid4

from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabNotFoundError as Missing,
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.profile_publication import (
    ProductProfilePublicationAuthorizer,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.profile_use import (
    ProductProfileUseAuthorizer,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.collet import (
    Collet,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    positive_id,
    shape,
    text,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.product_business_storage import (
    ProductBusinessHistory,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.context_spec_codec import (
    encode_collet_context_spec,
    parse_collet_context_spec,
    stored_collet_context_spec,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.models import (
    ContextCollabEventModel,
)
from ..product_profile import ProductProfileStatus
from ..profile_record import ProductProfileRecord
from ..product_profile_service.configuration import compile_configuration, multi_policy
from ..product_profile_service.profile_config_yaml import encode_config
from ..product_profile_service.snapshot_codec import canonical, load, MAX_SNAPSHOT_BYTES
from .product_relational_models import (
    ProductProfileRow,
    ColletRow,
    ColletRolloutRow,
    StageRolloutRow,
)
from .runtime_relational_codec import (
    audit_identity,
    encode_evidence,
    profile_from_row,
    stage_from_row,
    status,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    CurrentColletView,
    ProductRuntimeAuthorization,
)
from .product_successor_writer import append_successor
from .runtime_provider_routes import read_provider_routes, validate_provider_route
from .runtime_event_writer import (
    append_creation_event,
    append_receipt_event,
    append_stage_event,
    receipt_event_id,
    product_stopped,
)
from .runtime_intent_ledger import (
    append_intent_claim,
    append_intent_event,
    append_intent_finish,
    intent_claimable,
    pending_event_intents,
)
from .clarification_repository import ProductClarificationRepositoryMixin


class SqlProductBusinessRepository(ProductClarificationRepositoryMixin):
    def __init__(
        self,
        db: DatabasePlugin,
        publisher: ProductProfilePublicationAuthorizer,
        profile_use: ProductProfileUseAuthorizer,
        authorization: ProductRuntimeAuthorization,
    ) -> None:
        self.db, self.publisher, self.profile_use = db, publisher, profile_use
        self.authorization = authorization

    @staticmethod
    def _axes():
        return {
            "avernet_tenant": get_current_avernet_tenant(),
            "env": get_current_env(),
        }

    @staticmethod
    def _query(session, model, axes):
        return session.query(model).filter(
            model.avernet_tenant == axes["avernet_tenant"], model.env == axes["env"]
        )

    @staticmethod
    def _exact(row, axes):
        if any(getattr(row, key) != value for key, value in axes.items()):
            raise Missing("business record not found in this exact scope")
        return row

    @contextmanager
    def _transaction(self, *, write=False):
        with self.db.transactional_orm_session() as session:
            dialect = session.get_bind().dialect.name
            if dialect == "sqlite":
                connection = session.connection()
                # SQLAlchemy's logical transaction may not have issued BEGIN
                # under sqlite3 legacy mode. Explicit BEGIN is needed for reads
                # too, otherwise multi-table SELECTs can observe mixed commits.
                # The real local/community SQLite plugins already issue
                # BEGIN IMMEDIATE for this Protocol. Respect their transaction;
                # only supply BEGIN for adapters using sqlite3 legacy mode.
                if not connection.connection.driver_connection.in_transaction:
                    connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
            elif dialect == "mysql":
                session.connection(
                    execution_options={"isolation_level": "REPEATABLE READ"}
                )
            else:
                raise Invalid(
                    "business storage requires validated SQLite/MySQL transactions"
                )
            yield session

    def create_profile(
        self, name, composition, stages, context: ActorContext, *, description=""
    ) -> ProductProfileRecord:
        """Create an ONLINE Profile, or return the existing scoped name unchanged.

        Name is the creation identity. A duplicate never mutates the stored
        Profile or validates/overwrites its configuration. The locked lookup
        serializes concurrent creators; an older duplicated row, if bypass writes
        created one, is deterministic: return the smallest id.
        """
        text(name, maximum=256)
        if type(description) is not str or len(description) > 2048:
            raise Invalid("description exceeds 2048 characters")
        axes = self._axes()
        with self._transaction(write=True) as session:
            existing = self._profile_by_name(session, name, axes, lock=True)
            if existing is not None:
                return existing
            self.publisher.check_publish(name, 1, context)
            audit = audit_identity(context)
            config = encode_config(composition, stages)
            row = ProductProfileRow(
                **axes,
                name=name,
                description=description,
                config=config,
                status=ProductProfileStatus.ONLINE.value,
                creator=audit,
                modifer=audit,
            )
            session.add(row)
            session.flush()
            return profile_from_row(row)

    def get_profile_by_name(self, name: str) -> ProductProfileRecord | None:
        text(name, maximum=256)
        axes = self._axes()
        with self._transaction() as session:
            return self._profile_by_name(session, name, axes)

    @staticmethod
    def _profile_by_name(session, name, axes, *, lock=False):
        query = (
            session.query(ProductProfileRow)
            .filter(
                ProductProfileRow.avernet_tenant == axes["avernet_tenant"],
                ProductProfileRow.env == axes["env"],
                ProductProfileRow.name == name,
            )
            .order_by(ProductProfileRow.id)
        )
        query = query.with_for_update() if lock else query
        row = query.first()
        if row is None:
            return None
        return profile_from_row(row)

    def _profile(self, session, profile_id, axes, *, lock=False):
        query = self._query(session, ProductProfileRow, axes).filter(
            ProductProfileRow.id == profile_id
        )
        row = (query.with_for_update() if lock else query).one_or_none()
        if row is None:
            raise Missing("ProductProfile not found in this scope")
        self._exact(row, axes)
        return profile_from_row(row)

    def get_profile(self, profile_id: int) -> ProductProfileRecord:
        positive_id(profile_id)
        with self._transaction() as session:
            return self._profile(session, profile_id, self._axes())

    def update_profile(
        self,
        profile_id: int,
        composition,
        context: ActorContext,
        *,
        name: str | None = None,
        description: str | None = None,
        stages: str | None = None,
        status: ProductProfileStatus | None = None,
    ) -> ProductProfileRecord:
        """Apply one guarded Profile metadata/config/lifecycle patch.

        The Profile row lock serializes this write with Collet creation. Once
        a Profile is ONLINE its draft configuration is frozen; only the two
        explicitly supported lifecycle transitions may write the same row.
        """
        positive_id(profile_id)
        if name is not None:
            text(name, maximum=256)
        if description is not None and (
            type(description) is not str or len(description) > 2048
        ):
            raise Invalid("description exceeds 2048 characters")
        if type(status) is not ProductProfileStatus and status is not None:
            raise Invalid("invalid Profile lifecycle status")
        if all(value is None for value in (name, description, stages, status)):
            raise Invalid("a Profile update requires at least one field")
        axes = self._axes()
        with self._transaction(write=True) as session:
            row = (
                self._query(session, ProductProfileRow, axes)
                .filter(ProductProfileRow.id == profile_id)
                .with_for_update()
                .one_or_none()
            )
            if row is None:
                raise Missing("ProductProfile not found in this scope")
            self._exact(row, axes)
            current = profile_from_row(row)
            if name is not None and name != current.definition.name:
                existing = self._profile_by_name(session, name, axes, lock=True)
                if existing is not None and existing.id != current.id:
                    raise Invalid("ProductProfile name already exists in this scope")
            if current.status is not ProductProfileStatus.DRAFT and any(
                value is not None for value in (name, description, stages)
            ):
                raise Invalid("only DRAFT ProductProfiles accept content changes")
            if status is not None:
                if status == current.status and (
                    name is None and description is None and stages is None
                ):
                    raise Invalid("Profile status update has no change")
                if status != current.status and (current.status, status) not in {
                    (ProductProfileStatus.DRAFT, ProductProfileStatus.ONLINE),
                    (ProductProfileStatus.ONLINE, ProductProfileStatus.OFFLINE),
                }:
                    raise Invalid("unsupported Profile lifecycle transition")
            if stages is not None:
                row.config = encode_config(composition, stages)
            if name is not None:
                row.name = name
            if description is not None:
                row.description = description
            if status is not None:
                row.status = status.value
            row.modifer = audit_identity(context)
            session.flush()
            return profile_from_row(row)

    def create_collet(
        self, profile_id: int, content: str, context: ActorContext
    ) -> ProductBusinessHistory:
        """Persist an admitted business graph; this does not dispatch any work.

        No public service/DI cutover is enabled yet. Do not treat this storage
        operation as proof that missing runtime capability gates have passed.
        """
        positive_id(profile_id)
        text(content)
        self.profile_use.check_use(profile_id, context)
        axes = self._axes()
        with self._transaction(write=True) as session:
            # Profile -> root -> rollout -> stages is the creation lock order.
            stored = self._profile(session, profile_id, axes, lock=True)
            profile = stored.definition
            if stored.status is not ProductProfileStatus.ONLINE:
                raise Invalid("only ONLINE ProductProfiles accept new Collets")
            specs, _policy = compile_configuration(profile.composition, profile.stages)
            row = ColletRow(
                **axes,
                collab_context_id=f"pending-product:{uuid4().hex}",
                actor_ref=canonical(context.actor.to_dict()),
                context_spec=encode_collet_context_spec(
                    stored_collet_context_spec(
                        scope=None,
                        collet_metadata=None,
                        resources=(),
                        creation_facts={},
                        root_task_ref=None,
                    )
                ),
                current_snapshot=None,
                content=content,
                status=S.CREATE.value,
                product_profile_id=profile.id,
                current_rollout_id=None,
            )
            session.add(row)
            session.flush()
            positive_id(row.id)
            row.collab_context_id = f"product-v2:{row.id}"
            rollout = ColletRolloutRow(
                **axes,
                collet_id=row.id,
                ordinal=1,
                predecessor_id=None,
                content=content,
                status=S.CREATE.value,
            )
            session.add(rollout)
            session.flush()
            for spec in specs:
                session.add(
                    StageRolloutRow(
                        **axes,
                        collet_rollout_id=rollout.id,
                        name=spec.name,
                        status=S.CREATE.value,
                        input=content,
                        acceptances="[]",
                        artifacts="[]",
                        error_msg="",
                        assignee_type="",
                        assignee_uuid="",
                        session_id="",
                    )
                )
            session.flush()
            row.current_rollout_id = rollout.id
            append_creation_event(session, axes, row, rollout, context)
            session.flush()
            return self._read(session, row, axes)

    def _root(self, session, collet_id, axes):
        row = (
            self._query(session, ColletRow, axes)
            .filter(ColletRow.id == collet_id)
            .one_or_none()
        )
        if row is None or row.product_profile_id is None:
            raise Missing("product Collet not found in this scope")
        self._exact(row, axes)
        if row.execution_engine is not None:
            raise Invalid("legacy runtime cannot operate a DSL Collet")
        if (
            row.content is None
            or row.status is None
            or row.current_rollout_id is None
            or row.actor_ref is None
            or row.collab_context_id != f"product-v2:{row.id}"
            or parse_collet_context_spec(row).root_task_ref is not None
            or row.current_snapshot is not None
        ):
            raise Invalid("incomplete or conflicting product Collet")
        return row

    def _read(self, session, root, axes) -> ProductBusinessHistory:
        self._root(session, root.id, axes)
        profile = self._profile(session, root.product_profile_id, axes).definition
        specs, _policy = compile_configuration(profile.composition, profile.stages)
        selected_multi = multi_policy(profile.composition)
        maximum = selected_multi.limits.max_rollouts if selected_multi else 32
        rolls = (
            self._query(session, ColletRolloutRow, axes)
            .filter(ColletRolloutRow.collet_id == root.id)
            .order_by(ColletRolloutRow.ordinal)
            .limit(maximum + 1)
            .all()
        )
        if not rolls or len(rolls) > maximum:
            raise Invalid("missing or excessive product rollout history")
        ids = {r.id for r in rolls}
        if root.current_rollout_id not in ids:
            raise Invalid("current rollout does not belong to this Collet")
        stages = (
            self._query(session, StageRolloutRow, axes)
            .filter(StageRolloutRow.collet_rollout_id.in_(ids))
            .limit(len(rolls) * len(specs) + 1)
            .all()
        )
        if len(stages) != len(rolls) * len(specs):
            raise Invalid("missing or excessive product stages")
        provider_routes = read_provider_routes(session, axes, root, stages)
        grouped = {rid: {} for rid in ids}
        for stage in stages:
            self._exact(stage, axes)
            by_name = grouped[stage.collet_rollout_id]
            if stage.name in by_name:
                raise Invalid("duplicate stored stage name")
            by_name[stage.name] = stage_from_row(stage, provider_routes)
        history, parents = [], {}
        for index, rollout in enumerate(rolls):
            self._exact(rollout, axes)
            predecessor = rolls[index - 1].id if index else None
            if rollout.ordinal != index + 1 or rollout.predecessor_id != predecessor:
                raise Invalid("invalid rollout order or predecessor chain")
            by_name = grouped[rollout.id]
            if set(by_name) != {s.name for s in specs}:
                raise Invalid("stored stages disagree with immutable Profile YAML")
            history.append(
                ColletRollout(
                    root.id,
                    rollout.id,
                    [by_name[s.name] for s in specs],
                    rollout.content,
                    status(rollout.status),
                )
            )
            if predecessor is not None:
                parents[rollout.id] = predecessor
        raw_owner = load(root.actor_ref)
        shape(raw_owner, {"principal_type", "principal_id"})
        owner = PrincipalRef.from_dict(raw_owner)
        result = ProductBusinessHistory(
            Collet(root.id, profile.id, root.content, status(root.status)),
            owner,
            root.current_rollout_id,
            tuple(history),
            parents,
            revision=int(root.context_version),
            stopped=product_stopped(session, axes, root),
            provider_run_ids={
                key: route.run_id for key, route in provider_routes.items()
            },
            provider_routes=provider_routes,
        )
        self._assert_bounded(asdict(result))
        return result

    def _current(self, session, root, axes) -> CurrentColletView:
        profile = self._profile(session, root.product_profile_id, axes).definition
        specs, _policy = compile_configuration(profile.composition, profile.stages)
        rollout = (
            self._query(session, ColletRolloutRow, axes)
            .filter(
                ColletRolloutRow.collet_id == root.id,
                ColletRolloutRow.id == root.current_rollout_id,
            )
            .one_or_none()
        )
        if rollout is None:
            raise Invalid("current rollout does not belong to this Collet")
        self._exact(rollout, axes)
        rows = (
            self._query(session, StageRolloutRow, axes)
            .filter(StageRolloutRow.collet_rollout_id == rollout.id)
            .all()
        )
        # Only carry provenance is needed for the focused read projection.
        routes = read_provider_routes(
            session,
            axes,
            root,
            [row for row in rows if not row.session_id and not row.assignee_uuid],
        )
        by_name = {}
        for row in rows:
            self._exact(row, axes)
            if row.name in by_name or row.name not in {spec.name for spec in specs}:
                raise Invalid("stored stages disagree with immutable Profile YAML")
            by_name[row.name] = stage_from_row(row, routes)
        if len(by_name) != len(specs):
            raise Invalid("missing or excessive current product stages")
        raw_owner = load(root.actor_ref)
        shape(raw_owner, {"principal_type", "principal_id"})
        current = ColletRollout(
            root.id,
            rollout.id,
            [by_name[spec.name] for spec in specs],
            rollout.content,
            status(rollout.status),
        )
        self._assert_bounded(current.to_dict())
        return CurrentColletView(
            owner=PrincipalRef.from_dict(raw_owner),
            revision=int(root.context_version),
            current_rollout_id=root.current_rollout_id,
            stopped=product_stopped(session, axes, root),
            rollout=current,
        )

    @staticmethod
    def _assert_bounded(value) -> None:
        size = 0
        for chunk in json.JSONEncoder(ensure_ascii=False, allow_nan=False).iterencode(
            value
        ):
            size += len(chunk.encode())
            if size > MAX_SNAPSHOT_BYTES:
                raise Invalid("business aggregate exceeds 12 MiB")

    def get_collet(
        self, collet_id: int, context: ActorContext
    ) -> ProductBusinessHistory:
        positive_id(collet_id)
        with self._transaction() as session:
            axes = self._axes()
            root = self._root(session, collet_id, axes)
            owner = PrincipalRef.from_dict(load(root.actor_ref))
            self.authorization.check("read", context, owner)
            return self._read(session, root, axes)

    def get_current_collet(
        self, collet_id: int, context: ActorContext
    ) -> CurrentColletView:
        positive_id(collet_id)
        with self._transaction() as session:
            axes = self._axes()
            root = self._root(session, collet_id, axes)
            owner = PrincipalRef.from_dict(load(root.actor_ref))
            self.authorization.check("read", context, owner)
            return self._current(session, root, axes)

    def locate(
        self, identity: int, kind: str, context: ActorContext
    ) -> ProductBusinessHistory:
        positive_id(identity)
        if kind not in {"stage", "rollout"}:
            raise Invalid("explicit stage/rollout identity kind is required")
        with self._transaction() as session:
            axes = self._axes()
            rollout_id = identity
            if kind == "stage":
                stage = (
                    self._query(session, StageRolloutRow, axes)
                    .filter(StageRolloutRow.id == identity)
                    .one_or_none()
                )
                if stage is None:
                    raise Missing("stage not found in this scope")
                self._exact(stage, axes)
                rollout_id = stage.collet_rollout_id
            rollout = (
                self._query(session, ColletRolloutRow, axes)
                .filter(ColletRolloutRow.id == rollout_id)
                .one_or_none()
            )
            if rollout is None:
                raise Missing("rollout not found in this scope")
            self._exact(rollout, axes)
            root = self._root(session, rollout.collet_id, axes)
            owner = PrincipalRef.from_dict(load(root.actor_ref))
            self.authorization.check("read", context, owner)
            return self._read(session, root, axes)

    @staticmethod
    def _find_receipt(session, axes, request_id, operation, payload, context):
        key = receipt_event_id(axes, context, request_id, operation, payload)
        row = (
            SqlProductBusinessRepository._query(session, ContextCollabEventModel, axes)
            .filter(ContextCollabEventModel.event_id == key)
            .one_or_none()
        )
        if row is None:
            return None
        SqlProductBusinessRepository._exact(row, axes)
        if row.event_kind != "product_runtime.receipt":
            raise Conflict("product receipt identity belongs to another event type")
        stored = load(row.payload)
        shape(
            stored,
            {
                "schema",
                "request_id",
                "operation",
                "request_digest",
                "actor_key",
                "result",
            },
        )
        expected_digest = sha256(canonical(payload).encode()).hexdigest()
        expected_actor = sha256(canonical(context.actor.to_dict()).encode()).hexdigest()
        if (
            stored["schema"] != "product-runtime-receipt@1"
            or stored["request_id"] != request_id
            or stored["operation"] != operation
            or stored["request_digest"] != expected_digest
            or stored["actor_key"] != expected_actor
            or type(stored["result"]) is not dict
        ):
            raise Conflict("product receipt identity has conflicting content")
        return stored["result"]

    def replay(self, request_id, operation, payload, context) -> dict | None:
        """Replay a result committed as a deterministic product receipt event."""
        axes = self._axes()
        with self._transaction() as session:
            return self._find_receipt(
                session, axes, request_id, operation, payload, context
            )

    @staticmethod
    def _aggregate_status(states: set[S]) -> S | None:
        if not states:
            return None
        if S.RUN_FAILED in states:
            return S.RUN_FAILED
        if S.ACCEPTANCE_FAILED in states:
            return S.ACCEPTANCE_FAILED
        if S.REVIEWING in states:
            return S.REVIEWING
        if states == {S.ACCEPTANCE_SUCCEED}:
            return S.ACCEPTANCE_SUCCEED
        if states <= {S.RUN_FINISHED, S.ACCEPTANCE_SUCCEED}:
            return S.RUN_FINISHED
        if states == {S.CREATE}:
            return S.CREATE
        return S.RUNNING

    def save_runtime(
        self, snapshot, revision: int, *, receipt=None, intents=(), successor=None
    ) -> dict:
        """Persist one CAS-serialized business-stage update and its audit event."""
        positive_id(snapshot.collet.id)
        if type(revision) is not int or revision < 1:
            raise Invalid("runtime revision must be a positive integer")
        axes = self._axes()
        with self._transaction(write=True) as session:
            root = (
                self._query(session, ColletRow, axes)
                .filter(ColletRow.id == snapshot.collet.id)
                .with_for_update()
                .one_or_none()
            )
            if root is None:
                raise Missing("product Collet not found in this scope")
            self._exact(root, axes)
            self._root(session, root.id, axes)
            if root.current_rollout_id != snapshot.current_rollout_id:
                raise Conflict("runtime save belongs to a stale rollout")
            if root.product_profile_id != snapshot.collet.profile_id:
                raise Conflict("runtime Profile does not match the persisted Collet")
            if int(root.context_version) != revision:
                raise Conflict("runtime revision conflict")
            owner = PrincipalRef.from_dict(load(root.actor_ref))
            if owner != snapshot.owner:
                raise Conflict("runtime owner does not match persisted Collet owner")
            if receipt is not None:
                request_id, operation, payload, context, result = receipt
                replay = self._find_receipt(
                    session, axes, request_id, operation, payload, context
                )
                if replay is not None:
                    return replay
                receipt = (
                    request_id,
                    operation,
                    payload,
                    context,
                    result,
                )
            rollout = (
                self._query(session, ColletRolloutRow, axes)
                .filter(ColletRolloutRow.id == root.current_rollout_id)
                .with_for_update()
                .one_or_none()
            )
            if rollout is None:
                raise Missing("product rollout not found in this scope")
            self._exact(rollout, axes)
            if rollout.collet_id != root.id:
                raise Invalid("runtime rollout parent is invalid")
            stage_rows = {
                row.id: row
                for row in (
                    self._query(session, StageRolloutRow, axes)
                    .filter(StageRolloutRow.collet_rollout_id == rollout.id)
                    .with_for_update()
                    .all()
                )
            }
            current = snapshot.current()
            if {stage.stage_rollout_id for stage in current.stages} != set(stage_rows):
                raise Invalid("runtime stages disagree with this rollout")
            records = {record.stage_id: record for record in snapshot.records}
            new_revision = revision + 1
            provider_routes = read_provider_routes(
                session, axes, root, stage_rows.values()
            )
            for stage in current.stages:
                row = stage_rows[stage.stage_rollout_id]
                record = records[stage.stage_rollout_id]
                route = validate_provider_route(stage, record, provider_routes)
                encoded_acceptances, encoded_artifacts, error_msg = encode_evidence(
                    list(stage.acceptances), list(stage.artifacts), stage.error_msg
                )
                old_session_id = row.session_id
                old_status = row.status
                status_value = stage.status.value
                carried = not old_session_id and row.id in provider_routes
                if route is not None and not carried:
                    if old_session_id and old_session_id != route.session_id:
                        raise Conflict(
                            "stage already has a different persisted session"
                        )
                    row.session_id = route.session_id
                    if stage.status is S.CREATE:
                        status_value = S.RUNNING.value
                row.status = status_value
                if not carried:
                    row.assignee_type = stage.assignee_type
                    row.assignee_uuid = stage.assignee_uuid
                row.input = stage.input
                row.acceptances = encoded_acceptances
                row.artifacts = encoded_artifacts
                row.error_msg = error_msg
                if (
                    route is not None
                    and not carried
                    and (not old_session_id or old_status == S.CREATE.value)
                ):
                    append_stage_event(
                        session,
                        axes,
                        root,
                        rollout,
                        row,
                        "dispatched",
                        {
                            "revision": new_revision,
                            "status": status_value,
                            "assignee_type": stage.assignee_type,
                            "assignee_uuid": stage.assignee_uuid,
                            "session_id": route.session_id,
                            "run_id": route.run_id,
                            "route": asdict(route),
                            "schema": "product-runtime-stage-audit@2",
                        },
                    )
            aggregate = self._aggregate_status(
                {S(row.status) for row in stage_rows.values()}
            )
            if snapshot.stopped and aggregate not in {
                S.RUN_FAILED,
                S.ACCEPTANCE_FAILED,
                S.ACCEPTANCE_SUCCEED,
            }:
                aggregate = S.RUN_FAILED
            if aggregate is not None:
                rollout.status = aggregate.value
                root.status = aggregate.value
            root.context_version = new_revision
            if successor is not None:
                self._append_successor(
                    session, axes, root, snapshot, context, successor, new_revision
                )
            if intents:
                context = (
                    receipt[3]
                    if receipt is not None
                    else ActorContext(snapshot.owner, "product_worker")
                )
                for intent in intents:
                    stage_row = stage_rows.get(intent.get("stage_id"))
                    append_intent_event(
                        session,
                        axes,
                        root,
                        rollout,
                        stage_row,
                        context,
                        intent,
                        new_revision,
                        eligible_at=(
                            int(time()) + 300
                            if intent.get("kind") == "reconcile"
                            else 0
                        ),
                    )
            if receipt is not None:
                request_id, operation, payload, context, result = receipt
                append_receipt_event(
                    session,
                    axes,
                    root,
                    context,
                    request_id,
                    operation,
                    payload,
                    result,
                    new_revision,
                )
            session.flush()
            return (
                {**result, "revision": new_revision}
                if receipt is not None
                else {"revision": new_revision}
            )

    def _append_successor(
        self, session, axes, root, snapshot, context, successor, revision
    ):
        append_successor(
            self, session, axes, root, snapshot, context, successor, revision
        )

    def record_cancellation(
        self, stage_id: int, state: str, revision: int | None = None
    ) -> None:
        """Persist a cancellation request/confirmed terminal business fact."""
        positive_id(stage_id)
        if state not in {"requested", "confirmed"}:
            raise Invalid("invalid cancellation state")
        if revision is not None and (type(revision) is not int or revision < 1):
            raise Invalid("cancellation revision must be positive")
        axes = self._axes()
        with self._transaction(write=True) as session:
            stage = (
                self._query(session, StageRolloutRow, axes)
                .filter(StageRolloutRow.id == stage_id)
                .with_for_update()
                .one_or_none()
            )
            if stage is None:
                raise Missing("product stage not found in this scope")
            self._exact(stage, axes)
            rollout = (
                self._query(session, ColletRolloutRow, axes)
                .filter(ColletRolloutRow.id == stage.collet_rollout_id)
                .with_for_update()
                .one_or_none()
            )
            if rollout is None or rollout.collet_id is None:
                raise Invalid("cancellation rollout parent is invalid")
            root = (
                self._query(session, ColletRow, axes)
                .filter(ColletRow.id == rollout.collet_id)
                .with_for_update()
                .one_or_none()
            )
            if root is None or root.current_rollout_id != rollout.id:
                raise Conflict("cancellation belongs to a stale rollout")
            if revision is not None and int(root.context_version) != revision:
                raise Conflict("cancellation belongs to a stale revision")
            if state == "confirmed" and (
                stage.status != S.RUNNING.value or not stage.session_id
            ):
                raise Conflict("cancellation target is no longer running")
            if state == "confirmed":
                stage.status = S.RUN_FAILED.value
                stage.error_msg = "run cancelled"
                rollout.status = S.RUN_FAILED.value
                root.status = S.RUN_FAILED.value
                root.context_version = int(root.context_version) + 1
            append_stage_event(
                session,
                axes,
                root,
                rollout,
                stage,
                f"cancel_{state}",
                {
                    "revision": int(root.context_version),
                    "status": stage.status,
                    "session_id": stage.session_id,
                },
            )
            session.flush()

    def pending_intents(self, limit: int = 20) -> list[dict]:
        axes = self._axes()
        with self._transaction() as session:
            return pending_event_intents(session, axes, limit)

    def claim_intent(self, identity: int) -> str:
        positive_id(identity)
        axes = self._axes()
        with self._transaction(write=True) as session:
            intent = (
                self._query(session, ContextCollabEventModel, axes)
                .filter(ContextCollabEventModel.id == identity)
                .with_for_update()
                .one_or_none()
            )
            if intent is None or intent.event_kind != "product_runtime.intent":
                raise Missing("runtime intent not found in this scope")
            if intent.collet_stage_rollout_id is not None:
                stage = (
                    self._query(session, StageRolloutRow, axes)
                    .filter(StageRolloutRow.id == intent.collet_stage_rollout_id)
                    .with_for_update()
                    .one()
                )
                self._exact(stage, axes)
            if not intent_claimable(session, axes, intent):
                return ""
            return append_intent_claim(session, axes, intent)

    def finish_intent(self, identity: int, state: str, fence: str = "") -> None:
        positive_id(identity)
        text(fence)
        axes = self._axes()
        with self._transaction(write=True) as session:
            intent = (
                self._query(session, ContextCollabEventModel, axes)
                .filter(ContextCollabEventModel.id == identity)
                .one_or_none()
            )
            if intent is None or intent.event_kind != "product_runtime.intent":
                raise Missing("runtime intent not found in this scope")
            claim = (
                self._query(session, ContextCollabEventModel, axes)
                .filter(ContextCollabEventModel.event_id == fence)
                .one_or_none()
            )
            if (
                claim is None
                or claim.event_kind != "product_runtime.intent.claim"
                or claim.parent_event != intent.event_id
            ):
                raise Conflict("intent completion fence is invalid")
            append_intent_finish(session, axes, intent, state, fence)

    def record_late_delivery(
        self, collet_id: int, stage_id: int, attempt: str, route
    ) -> None:
        """Audit a real provider run that could no longer be attached to the stage."""
        positive_id(collet_id)
        positive_id(stage_id)
        text(attempt)
        if attempt != f"stage-execution:{stage_id}":
            raise Conflict("late delivery key does not match this stage")
        axes = self._axes()
        with self._transaction(write=True) as session:
            root = self._root(session, collet_id, axes)
            stage = (
                self._query(session, StageRolloutRow, axes)
                .filter(StageRolloutRow.id == stage_id)
                .with_for_update()
                .one_or_none()
            )
            if stage is None:
                raise Missing("product stage not found in this scope")
            self._exact(stage, axes)
            rollout = (
                self._query(session, ColletRolloutRow, axes)
                .filter(ColletRolloutRow.id == stage.collet_rollout_id)
                .one_or_none()
            )
            if rollout is None or rollout.collet_id != root.id:
                raise Invalid("late delivery parent chain is invalid")
            append_stage_event(
                session,
                axes,
                root,
                rollout,
                stage,
                "late_delivery",
                {
                    "revision": int(root.context_version),
                    "status": stage.status,
                    "session_id": route.session_id,
                    "run_id": route.run_id,
                },
            )
            session.flush()
