"""Authorized product orchestration. All blocking SQL is offloaded."""

from __future__ import annotations

from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CandidateScopeBinding,
)

from typing import TYPE_CHECKING
import asyncio
from dataclasses import asdict
from copy import deepcopy
import json
from uuid import uuid4
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
    ContextCollabNotFoundError as Missing,
)
from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l5_methods.runtime_logging import (
    runtime_error_site,
    runtime_logged,
)
from agentclaw.community.log import get_logger
from agentclaw.community.core.task.context_collab.l4_context_primitives.collet import (
    Collet,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    positive_id,
    text,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum as A,
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ProductRuntimeAuthorization,
    RolloutExecutionPort,
    RolloutInteractionPort,
    StageSessionMessagesPort,
    Adjustment,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_engine import (
    RolloutEngine,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_lifecycle import (
    affected_stages,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile import (
    ProductProfile,
    ProductProfileStatus,
    YAML,
)
from agentclaw.community.core.task.context_collab.l6_products.profile_record import (
    ProductProfileRecord,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
    InteractiveResult,
    ProductShutdownResult,
    ReviewApprovalResult,
    StageRolloutDetails,
    RolloutList,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
    compile_configuration,
    validate_configuration,
    default_composition,
    multi_policy,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.ports import (
    ProductProfileRepository,
    ProductInteractionActivity,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
    canonical,
)
from .candidate_skills import ProductProfileCandidateSkills
from ..collaboration_dsl.options import CollaborationOptions
from ..collaboration_dsl.definition import DslProductProfile

if TYPE_CHECKING:
    from ..collaboration_runtime.service import DslProductRuntime
from ...l4_context_primitives.collaboration_collet import CollaborationCollet
from ...l6_products.collaboration_runtime.views import (
    CollaborationStageDetails,
)

from ...l5_methods.replanning_context import (
    SCHEMA as ITERATION_SCHEMA,
    compact_previous_context,
)
from ...l5_methods.stage_replanning import validate_stage_adjustments
from ...l5_methods.multi_rollout_projection import control_metadata
from ...l5_methods.multi_rollout_controller import MultiRolloutController

logger = get_logger()


def _payload_size(value) -> int:
    try:
        return len(value.encode("utf-8"))
    except Exception:
        return 0


class ProductProfileService(ProductProfileServiceProtocol):
    def __init__(
        self,
        repository: ProductProfileRepository,
        authorization: ProductRuntimeAuthorization,
        execution: RolloutExecutionPort,
        interaction: RolloutInteractionPort,
        messages: StageSessionMessagesPort,
        multi_rollout: MultiRolloutController | None = None,
        *,
        candidate_skills: ProductProfileCandidateSkills,
        activity: ProductInteractionActivity | None = None,
        collaboration_runtime: DslProductRuntime | None = None,
        platform_auto=None,
    ) -> None:
        self._collaboration = collaboration_runtime
        self._platform_auto = platform_auto
        self._repository = repository
        self._authorization = authorization
        self._execution = execution
        self._interaction = interaction
        self._messages = messages
        self._multi_rollout = multi_rollout
        self._candidate_skills = candidate_skills
        self._activity = activity
        self._engine = RolloutEngine(repository, execution, authorization)

    async def create_product_profile(
        self,
        name: str,
        stages: YAML,
        *,
        collaboration: CollaborationOptions | None = None,
    ) -> ProductProfile | DslProductProfile:
        if collaboration is not None and self._collaboration is None:
            raise Invalid("DSL runtime is not installed")
        if self._collaboration is not None and (
            collaboration is not None
            or await self._collaboration.handles("profile", name=name)
        ):
            return await self._collaboration.create_profile(name, stages, collaboration)
        context = current_actor_context()
        operation_id = uuid4().hex
        logger.info(
            "CONTEXT_COLLAB， product_profile.create.start operation_id=%s name=%r stage_bytes=%d actor=%r/%r",
            operation_id,
            name,
            _payload_size(stages),
            context.actor.principal_type,
            context.actor.principal_id,
        )
        step = "input-validation"
        try:
            text(name, maximum=256)
            step = "repository-profile-deduplication"
            logger.info(
                "CONTEXT_COLLAB， product_profile.create.step.start operation_id=%s step=%s",
                operation_id,
                step,
            )
            existing_profile = await asyncio.to_thread(
                self._repository.get_profile_by_name, name
            )
            logger.info(
                "CONTEXT_COLLAB， product_profile.create.step.complete operation_id=%s step=%s found=%s",
                operation_id,
                step,
                existing_profile is not None,
            )
            if existing_profile is not None:
                step = "candidate-skill-instructions"
                await self._candidate_skills.notify(existing_profile, context)
                logger.info(
                    "CONTEXT_COLLAB， product_profile.create.complete operation_id=%s profile_id=%d existing=true",
                    operation_id,
                    existing_profile.id,
                )
                return existing_profile
            step = "configuration-validation"
            logger.info(
                "CONTEXT_COLLAB， product_profile.create.step.start operation_id=%s step=%s",
                operation_id,
                step,
            )
            composition = default_composition()
            specs, execution_policy = await asyncio.to_thread(
                compile_configuration, composition, stages
            )
            logger.info(
                "CONTEXT_COLLAB， product_profile.create.step.complete operation_id=%s step=%s stage_count=%d execution_ref=%s acceptance_ref=%s",
                operation_id,
                step,
                len(specs),
                execution_policy.execution_ref,
                execution_policy.acceptance_ref,
            )
            step = "repository-persistence"
            logger.info(
                "CONTEXT_COLLAB， product_profile.create.step.start operation_id=%s step=%s",
                operation_id,
                step,
            )
            profile = await asyncio.to_thread(
                self._repository.create_profile,
                name,
                composition,
                stages,
                context,
                operation_id,
            )
            step = "candidate-skill-instructions"
            await self._candidate_skills.notify(profile, context)
            logger.info(
                "CONTEXT_COLLAB， product_profile.create.complete operation_id=%s profile_id=%d stage_count=%d",
                operation_id,
                profile.id,
                len(specs),
            )
            return profile
        except Exception as exc:
            self._log_operation_failure(
                "product_profile.create", operation_id, step, exc
            )
            raise

    async def update_product_profile(
        self,
        profile_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        stages: YAML | None = None,
        status: ProductProfileStatus | None = None,
    ) -> ProductProfileRecord | DslProductProfile:
        if self._collaboration is not None and await self._collaboration.handles(
            "profile", profile_id
        ):
            return await self._collaboration.update_profile(
                profile_id,
                name=name,
                description=description,
                stages=stages,
                status=status,
            )
        context = current_actor_context()
        operation_id = uuid4().hex
        logger.info(
            "CONTEXT_COLLAB， product_profile.update.start operation_id=%s profile_id=%d name=%s description=%s stage_bytes=%s status=%s actor=%r/%r",
            operation_id,
            profile_id,
            "change" if name is not None else "unchanged",
            "change" if description is not None else "unchanged",
            _payload_size(stages) if stages is not None else "unchanged",
            status.value if type(status) is ProductProfileStatus else None,
            context.actor.principal_type,
            context.actor.principal_id,
        )
        step = "input-validation"
        try:
            positive_id(profile_id)
            if name is not None:
                text(name, maximum=256)
            if description is not None and (
                type(description) is not str or len(description) > 2048
            ):
                raise Invalid("description exceeds 2048 characters")
            if status is not None and type(status) is not ProductProfileStatus:
                raise Invalid("invalid Profile lifecycle status")
            if all(value is None for value in (name, description, stages, status)):
                raise Invalid("a Profile update requires at least one field")

            step = "repository-load-profile"
            logger.info(
                "CONTEXT_COLLAB， product_profile.update.step.start operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile_id,
                step,
            )
            profile, owner = await asyncio.to_thread(
                self._repository.get_profile, profile_id
            )
            logger.info(
                "CONTEXT_COLLAB， product_profile.update.step.complete operation_id=%s profile_id=%d step=%s owner=%r/%r status=%s",
                operation_id,
                profile.id,
                step,
                owner.principal_type,
                owner.principal_id,
                status.value if status is not None else "unchanged",
            )
            step = "profile-authorization"
            logger.info(
                "CONTEXT_COLLAB， product_profile.update.step.start operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile.id,
                step,
            )
            self._authorization.check("update", context, owner)
            logger.info(
                "CONTEXT_COLLAB， product_profile.update.step.complete operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile.id,
                step,
            )
            if stages is not None:
                step = "configuration-validation"
                logger.info(
                    "CONTEXT_COLLAB， product_profile.update.step.start operation_id=%s profile_id=%d step=%s",
                    operation_id,
                    profile.id,
                    step,
                )
                specs, execution_policy = await asyncio.to_thread(
                    compile_configuration, default_composition(), stages
                )
                logger.info(
                    "CONTEXT_COLLAB， product_profile.update.step.complete operation_id=%s profile_id=%d step=%s stage_count=%d execution_ref=%s acceptance_ref=%s",
                    operation_id,
                    profile.id,
                    step,
                    len(specs),
                    execution_policy.execution_ref,
                    execution_policy.acceptance_ref,
                )
            step = "repository-persistence"
            logger.info(
                "CONTEXT_COLLAB， product_profile.update.step.start operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile.id,
                step,
            )
            record = await asyncio.to_thread(
                self._repository.update_profile,
                profile.id,
                default_composition(),
                context,
                name=name,
                description=description,
                stages=stages,
                status=status,
            )
            logger.info(
                "CONTEXT_COLLAB， product_profile.update.complete operation_id=%s profile_id=%d status=%s",
                operation_id,
                record.id,
                record.status.value,
            )
            return record
        except Exception as exc:
            self._log_operation_failure(
                "product_profile.update", operation_id, step, exc
            )
            raise

    async def create_product_collet(
        self,
        profile_id: int | None,
        content: str,
        *,
        collaboration: CollaborationOptions | None = None,
        mode: str = "manual",
        candidate_scope_binding: CandidateScopeBinding | None = None,
        candidate_scope: CandidateScope | None = None,
    ) -> Collet | CollaborationCollet:
        if type(mode) is not str or mode not in {"manual", "platform_auto"}:
            raise Invalid("unsupported Collet mode")
        explicit_mode = (
            type(collaboration) is CollaborationOptions
            and collaboration.selection is not None
            and collaboration.selection["kind"] == "standard_mode"
        )
        if profile_id is None and not explicit_mode and mode != "platform_auto":
            raise Invalid("profile_id, an explicit mode or platform_auto is required")
        if candidate_scope is not None:
            if type(candidate_scope) is not CandidateScope:
                raise Invalid("candidate scope is invalid")
            if candidate_scope.kind != "allowlist" or not candidate_scope.bot_ids:
                raise Invalid("candidate scope contains no eligible Bots")
            if candidate_scope_binding is not None:
                raise Invalid("candidate scope and hook binding are mutually exclusive")
            if mode == "platform_auto":
                raise Invalid("platform_auto requires a named candidate scope hook")
        if mode == "platform_auto":
            if type(candidate_scope_binding) is not CandidateScopeBinding:
                raise Invalid("candidate scope binding is required")
            if not explicit_mode:
                if self._platform_auto is None:
                    raise Invalid("platform_auto runtime is not installed")
                return await self._platform_auto.create(
                    profile_id,
                    content,
                    collaboration,
                    candidate_scope_binding=candidate_scope_binding,
                )
        if (candidate_scope_binding is not None or candidate_scope is not None) and (
            self._collaboration is None
        ):
            raise Invalid("candidate scope requires the DSL runtime")
        if collaboration is not None and self._collaboration is None:
            raise Invalid("DSL runtime is not installed")
        if self._collaboration is not None and (
            collaboration is not None
            or candidate_scope_binding is not None
            or candidate_scope is not None
            or await self._collaboration.handles("profile", profile_id)
        ):
            return await self._collaboration.create_collet(
                profile_id,
                content,
                collaboration,
                candidate_scope_binding=candidate_scope_binding,
                candidate_scope=candidate_scope,
            )
        context = current_actor_context()
        operation_id = uuid4().hex
        logger.info(
            "CONTEXT_COLLAB， product_collet.create.start operation_id=%s profile_id=%d content_bytes=%d actor=%r/%r",
            operation_id,
            profile_id,
            _payload_size(content),
            context.actor.principal_type,
            context.actor.principal_id,
        )
        step = "input-validation"
        try:
            positive_id(profile_id)
            text(content)
            step = "repository-load-profile"
            logger.info(
                "CONTEXT_COLLAB， product_collet.create.step.start operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile_id,
                step,
            )
            profile, owner = await asyncio.to_thread(
                self._repository.get_profile, profile_id
            )
            logger.info(
                "CONTEXT_COLLAB， product_collet.create.step.complete operation_id=%s profile_id=%d step=%s owner=%r/%r",
                operation_id,
                profile.id,
                step,
                owner.principal_type,
                owner.principal_id,
            )
            step = "runtime-authorization"
            logger.info(
                "CONTEXT_COLLAB， product_collet.create.step.start operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile.id,
                step,
            )
            self._authorization.check("create", context, owner)
            logger.info(
                "CONTEXT_COLLAB， product_collet.create.step.complete operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile.id,
                step,
            )
            step = "configuration-validation"
            logger.info(
                "CONTEXT_COLLAB， product_collet.create.step.start operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile.id,
                step,
            )
            specs, execution_policy = await asyncio.to_thread(
                validate_configuration,
                profile.composition,
                profile.stages,
                self._execution,
            )
            logger.info(
                "CONTEXT_COLLAB， product_collet.create.step.complete operation_id=%s profile_id=%d step=%s stage_count=%d execution_ref=%s acceptance_ref=%s",
                operation_id,
                profile.id,
                step,
                len(specs),
                execution_policy.execution_ref,
                execution_policy.acceptance_ref,
            )
            step = "multi-rollout-setup"
            logger.info(
                "CONTEXT_COLLAB， product_collet.create.step.start operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile.id,
                step,
            )
            setup = await self._multi_setup(
                profile.composition, specs, execution_policy, context
            )
            logger.info(
                "CONTEXT_COLLAB， product_collet.create.step.complete operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile.id,
                step,
            )
            kwargs = {"multi_setup": setup} if setup else {}
            step = "repository-persistence"
            logger.info(
                "CONTEXT_COLLAB， product_collet.create.step.start operation_id=%s profile_id=%d step=%s",
                operation_id,
                profile.id,
                step,
            )
            snapshot = await asyncio.to_thread(
                self._repository.create_collet,
                profile,
                content,
                context,
                operation_id,
                **kwargs,
            )
            dispatched = snapshot
            if getattr(self._repository, "dispatches_on_create", False):
                step = "runtime-dispatch"
                logger.info(
                    "CONTEXT_COLLAB， product_collet.create.step.start operation_id=%s profile_id=%d collet_id=%d rollout_id=%d step=%s",
                    operation_id,
                    profile.id,
                    snapshot.collet.id,
                    snapshot.current_rollout_id,
                    step,
                )
                await self._engine.advance(snapshot.collet.id, context)
                logger.info(
                    "CONTEXT_COLLAB， product_collet.create.step.complete operation_id=%s profile_id=%d collet_id=%d rollout_id=%d step=%s",
                    operation_id,
                    profile.id,
                    snapshot.collet.id,
                    snapshot.current_rollout_id,
                    step,
                )
                dispatched = await asyncio.to_thread(
                    self._repository.get_collet, snapshot.collet.id
                )
            logger.info(
                "CONTEXT_COLLAB， product_collet.create.complete operation_id=%s profile_id=%d collet_id=%d rollout_id=%d stage_count=%d status=%s",
                operation_id,
                profile.id,
                snapshot.collet.id,
                snapshot.current_rollout_id,
                len(snapshot.current().stages),
                dispatched.collet.status.value,
            )
            return dispatched.collet
        except Exception as exc:
            self._log_operation_failure(
                "product_collet.create", operation_id, step, exc
            )
            raise

    @staticmethod
    def _log_operation_failure(operation_name, operation_id, step, exc):
        log = (
            logger.warning
            if isinstance(exc, (Invalid, Conflict, Missing, Forbidden))
            else logger.error
        )
        log(
            "CONTEXT_COLLAB_ERROR, %s.error operation_id=%s step=%s error_type=%s error_site=%s",
            operation_name,
            operation_id,
            step,
            type(exc).__name__,
            runtime_error_site(exc),
        )

    async def _multi_setup(self, composition, specs, execution_policy, context):
        policy = multi_policy(composition)
        if policy is None:
            return None
        if self._multi_rollout is None:
            raise Invalid("MultiRollout host capabilities are not configured")
        return await asyncio.to_thread(
            self._multi_rollout.configure,
            policy,
            specs,
            execution_policy.execution_ref,
            context,
        )

    @runtime_logged
    async def query_collet_rollout(
        self, collet_id: int, all_rollout: bool = True
    ) -> list[ColletRollout]:
        if type(all_rollout) is not bool:
            raise Invalid("all_rollout must be a boolean")
        if self._platform_auto is not None and await self._platform_auto.is_pending(
            collet_id
        ):
            return RolloutList(
                [],
                1,
                None,
                False,
                execution_engine="collaboration_dsl_v1",
            )
        if self._collaboration is not None and await self._collaboration.handles(
            "collet", collet_id
        ):
            return await self._collaboration.query(collet_id, all_rollout)
        context = current_actor_context()
        positive_id(collet_id)
        if type(all_rollout) is not bool:
            raise Invalid("all_rollout must be a boolean")
        if all_rollout:
            snapshot = await asyncio.to_thread(self._repository.get_collet, collet_id)
            self._authorization.check("read", context, snapshot.owner)
            return RolloutList(
                snapshot.rollouts,
                snapshot.revision,
                snapshot.current_rollout_id,
                snapshot.stopped,
                multi_rollout_control=control_metadata(snapshot),
            )

        current = await asyncio.to_thread(
            self._repository.get_current_collet,
            collet_id,
        )
        self._authorization.check("read", context, current.owner)
        return RolloutList(
            [current.rollout],
            current.revision,
            current.current_rollout_id,
            current.stopped,
            multi_rollout_control=current.multi_rollout_control,
        )

    @runtime_logged
    async def approve_stage_review(
        self,
        stage_rollout_id: int,
        review_id: str,
    ) -> ReviewApprovalResult:
        if self._collaboration is not None and await self._collaboration.handles(
            "stage", stage_rollout_id
        ):
            result = await self._collaboration.approve(stage_rollout_id, review_id)
            return ReviewApprovalResult(**result)
        context = current_actor_context()
        positive_id(stage_rollout_id)
        text(review_id, maximum=128)
        result = await self._engine.approve_stage_review(
            stage_rollout_id, review_id, context
        )
        return ReviewApprovalResult(
            stage_rollout_id=stage_rollout_id,
            revision=result["revision"],
        )

    @runtime_logged
    async def interactive(
        self,
        collet_rollout_id: int,
        interactive_uuid: str,
        interactive_context: str,
    ) -> InteractiveResult:
        if self._collaboration is not None and await self._collaboration.handles(
            "rollout", collet_rollout_id
        ):
            result = await self._collaboration.interactive(
                collet_rollout_id, interactive_uuid, interactive_context
            )
            return InteractiveResult(A(result["type"]), result["message"])
        context = current_actor_context()
        positive_id(collet_rollout_id)
        text(interactive_uuid, maximum=128)
        text(interactive_context)
        snapshot = await asyncio.to_thread(
            self._repository.locate, collet_rollout_id, "rollout"
        )
        self._authorization.check("interactive", context, snapshot.owner)
        payload = {
            "rollout_id": collet_rollout_id,
            "content": interactive_context,
        }
        replay = await asyncio.to_thread(
            self._repository.replay, interactive_uuid, "interactive", payload, context
        )
        if replay is not None:
            logger.info(
                "CONTEXT_COLLAB， product.interactive.replayed rollout_id=%d",
                collet_rollout_id,
            )
            return InteractiveResult(A(replay["type"]), replay["message"])
        if snapshot.current_rollout_id != collet_rollout_id:
            raise Conflict("stale rollout")
        if self._activity is not None and context.actor.principal_type == "human":
            try:
                await asyncio.to_thread(
                    self._activity.record,
                    snapshot.collet.id,
                    collet_rollout_id,
                    interactive_uuid,
                    interactive_context,
                    context,
                )
            except Conflict:
                # A concurrent identical call may have committed a successor
                # between the replay read and the activity reservation.
                accepted = await asyncio.to_thread(
                    self._repository.replay,
                    interactive_uuid,
                    "interactive",
                    payload,
                    context,
                )
                if accepted is None:
                    raise
                return InteractiveResult(A(accepted["type"]), accepted["message"])
        if snapshot.multi:
            if self._multi_rollout is None:
                raise Invalid("MultiRollout controller is not installed")
            try:
                result = await self._multi_rollout.interactive(
                    snapshot, interactive_uuid, interactive_context, context
                )
            except Conflict:
                result = await asyncio.to_thread(
                    self._repository.replay,
                    interactive_uuid,
                    "interactive",
                    payload,
                    context,
                )
                if result is None:
                    raise
            return InteractiveResult(A(result["type"]), result["message"])
        revision = snapshot.revision
        logger.info(
            "CONTEXT_COLLAB， product.interactive.proposal.started collet_id=%d rollout_id=%d revision=%d",
            snapshot.collet.id,
            collet_rollout_id,
            revision,
        )
        adjustment = await self._interaction.propose(
            deepcopy(snapshot), interactive_context, context
        )
        if (
            type(adjustment) is not Adjustment
            or type(adjustment.type) is not A
            or type(adjustment.stages) is not tuple
            or type(adjustment.stage_adjustments) is not tuple
        ):
            raise Invalid("invalid interaction proposal")
        if snapshot.stopped and adjustment.type in {A.OPTIMIZE, A.RE_DO}:
            raise Conflict("rollout has been stopped")
        text(adjustment.message)
        text(adjustment.instruction, empty=True)
        if any(type(name) is not str for name in adjustment.stages):
            raise Invalid("adjusted stages must be names")
        if adjustment.stage_adjustments:
            validate_stage_adjustments(
                snapshot, adjustment.type, adjustment.stage_adjustments
            )
            if adjustment.type in {A.OPTIMIZE, A.RE_DO} and set(adjustment.stages) != {
                stage.stage
                for stage in adjustment.stage_adjustments
                if stage.type in {A.OPTIMIZE, A.RE_DO}
            }:
                raise Invalid("executable adjustment disagrees with per-stage actions")
        stage_adjustments = [asdict(stage) for stage in adjustment.stage_adjustments]
        intents, successor = [], None
        if adjustment.type in {A.OPTIMIZE, A.RE_DO}:
            affected = affected_stages(snapshot, adjustment.stages)
            # Persist history through predecessor rows, not recursive JSON copies.
            # Instructions cannot edit the frozen candidates/DAG/acceptance.
            previous_context = snapshot.current().content
            if str(collet_rollout_id) in snapshot.parents:
                previous_context = compact_previous_context(previous_context)
            iteration = {
                "schema_version": ITERATION_SCHEMA,
                "action": adjustment.type.value,
                "original_content": snapshot.collet.content,
                "stage_adjustments": stage_adjustments,
                "previous_context": previous_context,
                "feedback": interactive_context,
                "instruction": adjustment.instruction,
            }
            content = canonical(iteration)
            text(content)
            successor = (content, affected)
        elif adjustment.type is A.SHUTDOWN:
            if adjustment.stages or adjustment.instruction:
                raise Invalid("shutdown cannot edit stages")
            snapshot.stopped = True
        elif adjustment.stages or adjustment.instruction:
            raise Invalid("no-op cannot edit stages")
        if adjustment.type is not A.DO_NOTHING:
            live_stage_ids = {
                s.stage_rollout_id
                for s in snapshot.current().stages
                if s.status
                not in {
                    StatusEnum.RUN_FAILED,
                    StatusEnum.ACCEPTANCE_FAILED,
                    StatusEnum.ACCEPTANCE_SUCCEED,
                }
            }
            for record in snapshot.records:
                if (
                    record.stage_id in live_stage_ids
                    and record.attempt
                    and record.dispatch_state
                    not in {
                        "revoked",
                        "reused",
                    }
                ):
                    record.dispatch_state = "revoked"
                    record.lease_until = 0
                    if record.route:
                        intents.append(
                            {
                                "kind": "cancel",
                                "stage_id": record.stage_id,
                                "route": asdict(record.route),
                            }
                        )
        result = {"type": adjustment.type.value, "message": adjustment.message}
        if stage_adjustments:
            result["stage_adjustments"] = stage_adjustments
        if successor or (
            adjustment.type is A.DO_NOTHING
            and not snapshot.stopped
            and snapshot.current().status
            not in {
                StatusEnum.RUN_FAILED,
                StatusEnum.ACCEPTANCE_FAILED,
                StatusEnum.ACCEPTANCE_SUCCEED,
            }
        ):
            intents.append({"kind": "advance"})
        try:
            committed = await asyncio.to_thread(
                self._repository.save,
                snapshot,
                revision,
                receipt=(interactive_uuid, "interactive", payload, context, result),
                intents=tuple(intents),
                successor=successor,
            )
        except Conflict:
            # A duplicate may have committed after save's receipt read but before
            # its CAS. Re-read in a new transaction; never retry a stale proposal.
            committed = await asyncio.to_thread(
                self._repository.replay,
                interactive_uuid,
                "interactive",
                payload,
                context,
            )
            if committed is None:
                raise
        logger.info(
            "CONTEXT_COLLAB， product.interactive.committed collet_id=%d action=%s successor_created=%s",
            snapshot.collet.id,
            committed["type"],
            successor is not None,
        )
        if getattr(
            self._repository, "dispatches_on_successor", False
        ) and adjustment.type in {A.OPTIMIZE, A.RE_DO}:
            await self._engine.advance(snapshot.collet.id, context)
        return InteractiveResult(A(committed["type"]), committed["message"])

    @runtime_logged
    async def request_shutdown(
        self,
        collet_id: int,
        shutdown_uuid: str,
    ) -> ProductShutdownResult:
        positive_id(collet_id)
        text(shutdown_uuid, maximum=128)
        rollouts = await self.query_collet_rollout(collet_id, False)
        if bool(getattr(rollouts, "stopped", False)):
            return ProductShutdownResult(True, None, "Product runtime already stopped")

        current_rollout_id = getattr(rollouts, "current_rollout_id", None)
        command = "请停止当前待办执行。"
        if type(current_rollout_id) is not int:
            current_rollout_id = self._first_shutdown_rollout_id(rollouts)
            command = json.dumps({"kind": "stop"}, separators=(",", ":"))
        if type(current_rollout_id) is not int:
            raise Invalid("Product runtime rollout for shutdown was not found")

        result = await self.interactive(
            current_rollout_id,
            shutdown_uuid,
            command,
        )
        if result.type is not A.SHUTDOWN:
            raise Invalid("explicit Product shutdown request was not accepted")
        return ProductShutdownResult(True, current_rollout_id, result.message)

    @staticmethod
    def _first_shutdown_rollout_id(rollouts: object) -> int | None:
        for item in rollouts:
            rollout_id = getattr(item, "rollout_id", None)
            if type(rollout_id) is int:
                return rollout_id
            to_dict = getattr(item, "to_dict", None)
            if callable(to_dict):
                value = to_dict()
                if isinstance(value, dict):
                    rollout_id = value.get("id")
                    if type(rollout_id) is int:
                        return int(rollout_id)
        return None

    async def query_stage_rollout_details(
        self, stage_rollout_id: int, *, limit: int = 50
    ) -> StageRolloutDetails | CollaborationStageDetails:
        if self._collaboration is not None and await self._collaboration.handles(
            "stage", stage_rollout_id
        ):
            return await self._collaboration.stage_details(stage_rollout_id, limit)
        context = current_actor_context()
        positive_id(stage_rollout_id)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise Invalid("message limit must be an integer in 1..200")
        snapshot = await asyncio.to_thread(
            self._repository.locate, stage_rollout_id, "stage"
        )
        self._authorization.check("read_session", context, snapshot.owner)
        stage = next(
            s
            for r in snapshot.rollouts
            for s in r.stages
            if s.stage_rollout_id == stage_rollout_id
        )
        record = next(r for r in snapshot.records if r.stage_id == stage_rollout_id)
        if not stage.session_id:
            return StageRolloutDetails(stage_rollout_id, "", [], False, limit)
        if record.route is None or record.route.session_id != stage.session_id:
            raise Invalid("stage has no trustworthy persisted session route")
        messages = await self._messages.read(record.route, limit)
        if type(messages) is not list or len(messages) > limit:
            raise Invalid("message provider violated the bounded list contract")
        return StageRolloutDetails(
            stage_rollout_id, stage.session_id, messages, True, limit
        )

    @runtime_logged
    async def query_open_clarification(self, stage_rollout_id: int):
        positive_id(stage_rollout_id)
        if self._collaboration is not None and await self._collaboration.handles(
            "stage", stage_rollout_id
        ):
            return None
        context = current_actor_context()
        snapshot = await asyncio.to_thread(
            self._repository.locate, stage_rollout_id, "stage"
        )
        self._authorization.check("read", context, snapshot.owner)
        return await asyncio.to_thread(
            self._repository.get_open_clarification, stage_rollout_id
        )

    @runtime_logged
    async def query_clarifications(self, stage_rollout_ids: tuple[int, ...]):
        if not stage_rollout_ids:
            return ()
        if any(
            type(stage_id) is not int or stage_id <= 0 for stage_id in stage_rollout_ids
        ):
            raise Invalid("stage_rollout_ids must contain positive integers")
        unique_ids = tuple(dict.fromkeys(stage_rollout_ids))
        if self._collaboration is not None:
            handled = [
                await self._collaboration.handles("stage", stage_id)
                for stage_id in unique_ids
            ]
            if any(handled):
                return ()
        context = current_actor_context()
        snapshot = await asyncio.to_thread(
            self._repository.locate, unique_ids[0], "stage"
        )
        available = {
            stage.stage_rollout_id
            for rollout in snapshot.rollouts
            for stage in rollout.stages
        }
        if any(stage_id not in available for stage_id in unique_ids):
            raise Invalid("stage_rollout_ids must belong to one Product Collet")
        self._authorization.check("read", context, snapshot.owner)
        return await asyncio.to_thread(self._repository.list_clarifications, unique_ids)
