"""SQL authority for delegated mode decisions, leases and durable retries."""

import json
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from ...errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
    ContextCollabNotFoundError as Missing,
)
from ...g1_secure_govern.actor_context import ActorContext
from ...g1_secure_govern.candidate_scope import snapshot_binding
from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScopeBinding,
)
from ...g2_keep_reliable_live.harness.policy import mode_decision_due
from ...l2_agent_network.network_refs import PrincipalRef
from .program import ENGINE, canonical, digest
from ..collaboration_dsl.definition import decode_definition
from ..product_profile_service.candidate_scope import PRODUCT_HOOK_GRANTS
from ..persistence.product_relational_models import ColletRow, ProductProfileRow

PENDING_ENGINE = "collaboration_pending_v1"


class PendingModeRepository:
    def __init__(self, runtime):
        self.runtime, self.storage = runtime, runtime.storage

    def create(self, profile_id, content, actor, request_id, candidate_scope_binding):
        if type(candidate_scope_binding) is not CandidateScopeBinding:
            raise Invalid("candidate scope binding is required")
        if candidate_scope_binding.hook in PRODUCT_HOOK_GRANTS:
            raise Invalid("scoped recruitment does not support deferred mode selection")
        key = "auto_" + (
            digest([profile_id, actor.actor.to_dict(), request_id])
            if request_id
            else uuid4().hex
        )
        try:
            return self._create(
                key, profile_id, content, actor, candidate_scope_binding
            )
        except IntegrityError:
            if profile_id is not None or not request_id:
                raise
            # Profile-free callers have no Profile row lock. The scoped context
            # key serializes concurrent creates; only a matching committed row
            # can resolve the losing transaction into an idempotent replay.
            with self.storage.transaction() as session:
                self.storage.authorization.check("create", actor, actor.actor)
                replay = self._replay(
                    session, key, profile_id, content, candidate_scope_binding
                )
                if replay is None:
                    raise
                return replay

    def _replay(self, session, key, profile_id, content, candidate_scope_binding):
        existing = (
            self.storage.query(session, ColletRow)
            .filter_by(collab_context_id=key)
            .one_or_none()
        )
        if existing:
            if (
                snapshot_binding(
                    {
                        **json.loads(existing.execution_snapshot),
                        "platform_auto": True,
                    }
                )
                != candidate_scope_binding
                or existing.content != content
                or existing.product_profile_id != profile_id
            ):
                raise Conflict("platform_auto request_id conflict")
            return existing.id, existing.status
        return None

    def _create(self, key, profile_id, content, actor, candidate_scope_binding):
        with self.storage.transaction(write=True) as session:
            if profile_id is not None:
                profile = (
                    self.storage.query(session, ProductProfileRow)
                    .filter_by(id=profile_id)
                    .with_for_update()
                    .one_or_none()
                )
                if profile is None:
                    raise Missing("Profile not found in scope")
                if profile.execution_engine != ENGINE or profile.status != "ONLINE":
                    raise Invalid("platform_auto requires an ONLINE DSL Profile")
                definition = decode_definition(profile.config)
                if definition["product_key"] != "todo":
                    raise Invalid("platform_auto is restricted to the Todo product")
            self.storage.authorization.check("create", actor, actor.actor)
            replay = self._replay(
                session, key, profile_id, content, candidate_scope_binding
            )
            if replay is not None:
                return replay
            pending = {
                "schema": "context-collab/pending-mode@1",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "actor": actor.actor.to_dict(),
                "candidate_scope_binding": candidate_scope_binding.to_dict(),
                "selection": None,
                "fence": "",
                "lease_until": 0,
            }
            row = ColletRow(
                **self.storage.axes(),
                collab_context_id=key,
                content=content,
                status="PENDING_MODE",
                product_profile_id=profile_id,
                current_rollout_id=None,
                actor_ref=canonical(actor.actor.to_dict()),
                context_spec="{}",
                context_version=1,
                execution_engine=PENDING_ENGINE,
                execution_snapshot=canonical(pending),
            )
            session.add(row)
            session.flush()
            self.storage.event(session, row, "mode_pending", {}, actor, 1)
            return row.id, row.status

    def _row(self, session, identity, *, lock=False):
        query = self.storage.query(session, ColletRow).filter_by(id=identity)
        return (query.with_for_update() if lock else query).one_or_none()

    def pending(self, identity, actor):
        with self.storage.transaction() as session:
            row = self._row(session, identity)
            if row is None or row.execution_engine != PENDING_ENGINE:
                return False
            owner = PrincipalRef.from_dict(json.loads(row.actor_ref))
            self.storage.authorization.check("read", actor, owner)
            return True

    def scan(self, after_id, limit, now):
        with self.storage.transaction() as session:
            return [
                r.id
                for r in self.storage.query(session, ColletRow)
                .filter(
                    ColletRow.id > after_id,
                    ColletRow.execution_engine == PENDING_ENGINE,
                    ColletRow.status == "PENDING_MODE",
                )
                .order_by(ColletRow.id)
                .limit(limit)
                .all()
            ]

    def claim(self, identity, now, *, recovery=False):
        with self.storage.transaction(write=True) as session:
            row = self._row(session, identity, lock=True)
            if (
                row is None
                or row.execution_engine != PENDING_ENGINE
                or row.status != "PENDING_MODE"
            ):
                return None
            pending = json.loads(row.execution_snapshot)
            if recovery and not mode_decision_due(
                now, datetime.fromisoformat(pending["created_at"])
            ):
                return None
            if pending["lease_until"] > now.timestamp():
                return None
            actor = ActorContext(
                PrincipalRef.from_dict(pending["actor"]), "todo_platform_auto"
            )
            self.storage.authorization.check("create", actor, actor.actor)
            if self.storage.can_claim is not None and not self.storage.can_claim(session):
                return None
            pending.update(fence=uuid4().hex, lease_until=now.timestamp() + 240)
            row.execution_snapshot = canonical(pending)
            self.storage.event(
                session,
                row,
                "mode_claimed",
                {"fence": pending["fence"], "recovery": recovery},
                actor,
                row.context_version,
            )
            return row.product_profile_id, row.content, pending, actor

    def decide(self, identity, fence, selection, actor, failure):
        with self.storage.transaction(write=True) as session:
            row = self._row(session, identity, lock=True)
            if row is None or row.execution_engine != PENDING_ENGINE:
                return False
            pending = json.loads(row.execution_snapshot)
            if pending["fence"] != fence:
                return False
            pending["selection"] = selection
            row.execution_snapshot = canonical(pending)
            self.storage.event(
                session,
                row,
                "mode_decided",
                {"selection": selection, "fallback_error": failure},
                actor,
                row.context_version,
            )
            return True

    def failed(self, identity, fence, actor, error):
        with self.storage.transaction(write=True) as session:
            row = self._row(session, identity, lock=True)
            if row is None or row.execution_engine != PENDING_ENGINE:
                return
            pending = json.loads(row.execution_snapshot)
            if pending["fence"] != fence:
                return
            pending["lease_until"] = 0
            row.execution_snapshot = canonical(pending)
            self.storage.event(
                session,
                row,
                "mode_activation_failed",
                {"error_type": error},
                actor,
                row.context_version,
            )
