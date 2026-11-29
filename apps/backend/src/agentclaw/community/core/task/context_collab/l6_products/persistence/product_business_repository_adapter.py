"""Adapt five-table business storage to the current product service seam.

Creation, reads and synchronous first-stage dispatch are backed by the five
`ac_context_collab_*` tables. Runtime control columns and separate outbox
control tables remain excluded; provider identity is reconstructed from the
immutable business IDs and committed assignee/session/owner fields.
"""

import time
from datetime import datetime, timezone

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_binding import (
    BindingState,
    MethodBinding,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_composition import (
    CompositionEdgeState,
    MethodCompositionEdge,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RuntimeSnapshot,
    SessionRoute,
    StageRecord,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile import (
    ProductProfile,
    ProductProfileStatus,
)
from agentclaw.community.core.task.context_collab.l6_products.profile_record import (
    ProductProfileRecord,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
    compile_configuration,
    encode_composition,
)
from .product_relational_repository import SqlProductBusinessRepository
from ..product_profile_service.snapshot_codec import canonical


class ProductBusinessRepositoryAdapter:
    """Current service/repository adapter over the business five-table UoW."""

    # The five-table product path deliberately dispatches its first ready stage
    # during Collet admission; the legacy v2 runtime keeps host-worker scheduling.
    dispatches_on_create = True
    dispatches_on_progress = True
    dispatches_on_successor = True
    reconciles_unknown_delivery = True

    def __init__(self, business: SqlProductBusinessRepository) -> None:
        self.business = business

    def create_profile(
        self, name, composition, stages, context, request_id
    ) -> ProductProfile:
        del request_id
        return self.business.create_profile(
            name, composition, stages, context
        ).definition

    def update_profile(
        self,
        profile_id,
        composition,
        context,
        *,
        name=None,
        description=None,
        stages=None,
        status: ProductProfileStatus | None = None,
    ) -> ProductProfileRecord:
        return self.business.update_profile(
            profile_id,
            composition,
            context,
            name=name,
            description=description,
            stages=stages,
            status=status,
        )

    def get_profile(self, profile_id: int) -> tuple[ProductProfile, PrincipalRef]:
        record = self.business.get_profile(profile_id)
        if not record.creator:
            raise Invalid("ProductProfile creator is missing")
        principal_type, principal_id = record.creator.split(":", 1)
        return record.definition, PrincipalRef(principal_type, principal_id)

    def get_profile_by_name(self, name: str) -> ProductProfile | None:
        record = self.business.get_profile_by_name(name)
        return record.definition if record is not None else None

    def create_collet(self, profile, content, context, request_id, *, multi_setup=None):
        del request_id, multi_setup
        history = self.business.create_collet(profile.id, content, context)
        return self._snapshot(profile, history)

    def get_collet(self, collet_id: int) -> RuntimeSnapshot:
        context = current_actor_context()
        history = self.business.get_collet(collet_id, context)
        profile = self.business.get_profile(history.collet.profile_id).definition
        return self._snapshot(profile, history)

    def locate(self, identity: int, kind: str) -> RuntimeSnapshot:
        context = current_actor_context()
        history = self.business.locate(identity, kind, context)
        profile = self.business.get_profile(history.collet.profile_id).definition
        return self._snapshot(profile, history)

    @staticmethod
    def _stage_record(stage, owner) -> StageRecord:
        stage_id = stage.stage_rollout_id
        execution_key = f"stage-execution:{stage_id}"
        complete_assignee = bool(stage.assignee_type) and bool(stage.assignee_uuid)
        if not complete_assignee and (stage.assignee_type or stage.assignee_uuid):
            raise Invalid("stored stage has an incomplete assignee")
        if stage.session_id:
            if not complete_assignee:
                raise Invalid("stored session has no complete assignee")
            return StageRecord(
                stage_id,
                execution_key,
                int(time.time()) + 900,
                SessionRoute(
                    "openapi_bot",
                    stage.session_id,
                    stage.assignee_uuid,
                    owner.principal_id,
                    "online",
                    execution_key,
                ),
                dispatch_state="delivered",
            )
        return StageRecord(
            stage_id,
            execution_key,
            int(time.time()) + (900 if complete_assignee else 0),
            None,
            dispatch_state="unknown" if complete_assignee else "pending",
        )

    def _snapshot(self, profile: ProductProfile, history) -> RuntimeSnapshot:
        specs, policy = compile_configuration(profile.composition, profile.stages)
        now = datetime.now(timezone.utc).isoformat()
        encoded = encode_composition(profile.composition)
        bindings = tuple(
            MethodBinding(
                method_binding_id=f"product-v2:{history.collet.id}:{declaration.profile.method_kind}",
                collab_context_id=f"product-v2:{history.collet.id}",
                method_kind=declaration.profile.method_kind,
                method_names=(declaration.profile.method_kind,),
                profile_versions={
                    declaration.profile.method_kind: declaration.profile.profile_version
                },
                config={"policy": encoded["required_methods"][index]["policy"]},
                state=BindingState.ACTIVE,
                bind_reason="product profile instantiation",
                transitioned_from="BOUND",
                transition_reason="authorized product creation",
                transitioned_by=canonical(history.owner.to_dict()),
                transitioned_at=now,
            )
            for index, declaration in enumerate(profile.composition.required_methods)
        )
        by_kind = {
            binding.method_kind: binding.method_binding_id for binding in bindings
        }
        relations = tuple(
            MethodCompositionEdge(
                f"product-v2:{history.collet.id}:edge:{index}",
                f"product-v2:{history.collet.id}",
                by_kind[relation.source_method],
                by_kind[relation.target_method],
                relation.relation,
                CompositionEdgeState.ACTIVE,
                "",
                "profile composition",
                canonical(history.owner.to_dict()),
                now,
            )
            for index, relation in enumerate(profile.composition.relations)
        )
        parents = {
            str(rollout_id): predecessor
            for rollout_id, predecessor in history.predecessors.items()
        }
        records = [
            self._stage_record(stage, history.owner)
            for rollout in history.rollouts
            for stage in rollout.stages
        ]
        return RuntimeSnapshot(
            history.collet,
            history.owner,
            history.revision,
            history.current_rollout_id,
            list(history.rollouts),
            records,
            specs,
            bindings,
            relations,
            policy.execution_ref,
            policy.acceptance_ref,
            policy.overall_acceptance,
            stopped=history.stopped,
            parents=parents,
        )

    def replay(self, request_id, operation, payload, context):
        return self.business.replay(request_id, operation, payload, context)

    def save(self, snapshot, revision, **kwargs):
        receipt = kwargs.get("receipt")
        return self.business.save_runtime(
            snapshot,
            revision,
            receipt=receipt,
            intents=kwargs.get("intents", ()),
            successor=kwargs.get("successor"),
        )

    def late_delivery(self, collet_id, stage_id, attempt, route: SessionRoute):
        self.business.record_late_delivery(collet_id, stage_id, attempt, route)

    def pending_intents(self, limit: int = 20) -> list[dict]:
        return self.business.pending_intents(limit)

    def claim_intent(self, identity: int) -> str:
        return self.business.claim_intent(identity)

    def finish_intent(self, identity: int, state: str, fence: str = ""):
        self.business.finish_intent(identity, state, fence)

    def record_cancellation(
        self, stage_id: int, state: str, revision: int | None = None
    ) -> None:
        self.business.record_cancellation(stage_id, state, revision)
