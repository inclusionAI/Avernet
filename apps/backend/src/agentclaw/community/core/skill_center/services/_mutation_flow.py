"""Commit Desired State, then best-effort project the Runtime.

Runtime files and device availability are observed state, not Installation
truth. Product commands therefore keep a successfully committed Desired State
and report a structured projection outcome instead of compensating it back.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Sequence

from agentclaw.community.core.bot_management.addressing import stable_resource_owner_id
from agentclaw.community.core.bot_management.readiness import is_bot_ready
from agentclaw.community.core.repository.protocols.capability_desired_state import (
    CapabilityDesiredStateRepositoryProtocol,
)
from agentclaw.community.core.ports.activation_port import DirectSkillRemoval
from agentclaw.community.core.repository.capability_desired_state_types import (
    DesiredStateMutation,
)
from agentclaw.community.core.skill_center.capability_projection_reconcile import CapabilityReleaseRecorder
from agentclaw.community.core.skill_center.capability_projection_intent import capability_projection_intent
from agentclaw.community.core.skill_center.errors import (
    SkillRuntimeNameConflictError,
)
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    BotRuntimeProjectorProtocol,
    ProjectionScope,
    RuntimeProjectionIssue,
    RuntimeProjectionResult,
    RuntimeProjectionStatus,
)
from agentclaw.community.core.skill_center.runtime_resolver import (
    RuntimeNameConflictError,
)
from agentclaw.community.core.skill_center.version_resolution_contract import (
    SkillVersionResolutionError,
)
from agentclaw.community.core.skill_center.desktop_skill_recovery_protocol import (
    DesktopSkillRecoveryServiceProtocol,
)
from agentclaw.community.core.skills_pool.mapping_intent import (
    RuntimeMappingNameConflictError,
    retired_logical_skill_mappings,
)
from agentclaw.community.core.skills_pool.models import PoolSkillMapping
from agentclaw.community.log import get_logger


logger = get_logger()

_RUNTIME_SNAPSHOT_UNAVAILABLE_ACTION = (
    "Bot 当前不可连接或仍在启动。能力集已保存；待 Bot 恢复后，请再次保存能力集完成同步。"
)
_SKILL_NAME_CONFLICT_ACTION = (
    "请检查并清理该 Bot 下重名的本地或能力集技能后重试同步。"
)
_SKILL_VERSION_RESOLUTION_ACTION = (
    "请确认相关技能存在已发布版本后重试同步。"
)
_RUNTIME_PLAN_INVALID_ACTION = (
    "请检查该 Bot 的技能或 MCP 配置数据后重试同步。"
)


def _is_deterministic_plan_error(exc: Exception) -> bool:
    """Whether an exception reflects invalid/conflicting desired state rather than an outage."""
    return isinstance(
        exc,
        (
            RuntimeNameConflictError,
            RuntimeMappingNameConflictError,
            SkillRuntimeNameConflictError,
            SkillVersionResolutionError,
            ValueError,
        ),
    )


def _classify_projection_error(
    exc: Exception, *, fallback_code: str, include_unavailable_action: bool
) -> RuntimeProjectionResult:
    """Distinguish deterministic domain/data conflicts from runtime outages."""
    if isinstance(
        exc,
        (
            RuntimeNameConflictError,
            RuntimeMappingNameConflictError,
            SkillRuntimeNameConflictError,
        ),
    ):
        return RuntimeProjectionResult(
            status=RuntimeProjectionStatus.DEGRADED,
            issues=(
                RuntimeProjectionIssue(
                    resource_type="SKILL",
                    code="SKILL_RUNTIME_NAME_CONFLICT",
                    reason="Bot 存在同名但来源不同的技能冲突，能力状态已保存但未能完成运行时同步",
                    status=RuntimeProjectionStatus.DEGRADED,
                    retryable=False,
                    suggested_action=_SKILL_NAME_CONFLICT_ACTION,
                ),
            ),
        )
    if isinstance(exc, SkillVersionResolutionError):
        return RuntimeProjectionResult(
            status=RuntimeProjectionStatus.DEGRADED,
            issues=(
                RuntimeProjectionIssue(
                    resource_type="SKILL",
                    code="SKILL_VERSION_RESOLUTION_FAILED",
                    reason="技能版本解析失败，能力状态已保存但未能完成运行时同步",
                    status=RuntimeProjectionStatus.DEGRADED,
                    retryable=False,
                    suggested_action=_SKILL_VERSION_RESOLUTION_ACTION,
                ),
            ),
        )
    if isinstance(exc, ValueError):
        return RuntimeProjectionResult(
            status=RuntimeProjectionStatus.DEGRADED,
            issues=(
                RuntimeProjectionIssue(
                    resource_type="RUNTIME",
                    code="RUNTIME_PLAN_INVALID",
                    reason="Bot 能力配置存在无效数据，能力状态已保存但未能完成运行时同步",
                    status=RuntimeProjectionStatus.DEGRADED,
                    retryable=False,
                    suggested_action=_RUNTIME_PLAN_INVALID_ACTION,
                ),
            ),
        )
    return RuntimeProjectionResult.pending(
        code=fallback_code,
        reason="Bot 运行环境当前不可连接，能力状态已保存但尚未同步",
        suggested_action=(
            _RUNTIME_SNAPSHOT_UNAVAILABLE_ACTION
            if include_unavailable_action
            else None
        ),
    )


def skill_claim_scope(result: DesiredStateMutation) -> ProjectionScope:
    """A Skill mutation that adds the Skill, and with it its MCP dependencies.

    ``mcp`` follows the dependencies rather than being hard-coded: a Skill with
    none leaves the MCP set untouched, so projecting that half would re-declare
    an unchanged allow-list and re-push an unchanged Passport manifest.

    The codes are candidates. The projector intersects them with the set it
    actually resolved, so a dependency that does not survive projection is
    never delivered.
    """
    return ProjectionScope(
        skills=True,
        mcp=bool(result.mcp_codes),
        claimed_mcp=result.mcp_codes,
    )


def skill_release_scope(result: DesiredStateMutation) -> ProjectionScope:
    """The mirror of ``skill_claim_scope`` for a Skill leaving the Bot.

    Also candidates: another Skill or the default policy may still supply the
    same code, and the projector subtracts the projected set before deleting
    any device configuration.
    """
    return ProjectionScope(
        skills=True,
        mcp=bool(result.mcp_codes),
        released_mcp=result.mcp_codes,
    )


def _set_mcp_required(result: DesiredStateMutation) -> bool:
    # Repeating a Set command still reconciles the complete runtime.
    return not result.changed or bool(result.mcp_codes) or result.mcp_scope_unknown


def set_activation_scope(result: DesiredStateMutation) -> ProjectionScope:
    """Deliver configuration for the Set's direct and Skill-derived MCP claims."""
    return ProjectionScope(
        skills=True, mcp=_set_mcp_required(result), claimed_mcp=result.mcp_codes,
    )


def set_deactivation_scope(result: DesiredStateMutation) -> ProjectionScope:
    """Withdraw callable MCP scope without deleting retained configuration."""
    return ProjectionScope(
        skills=True, mcp=_set_mcp_required(result),
    )


def mcp_claim_scope(result: DesiredStateMutation) -> ProjectionScope:
    """Project only the MCP codes the committed mutation actually claimed."""
    return ProjectionScope(
        mcp=bool(result.mcp_codes or result.updated_mcp_codes),
        claimed_mcp=result.mcp_codes,
        updated_mcp=result.updated_mcp_codes,
    )


def mcp_release_scope(result: DesiredStateMutation) -> ProjectionScope:
    """Remove retired configuration or refresh it if effective supply remains."""
    return ProjectionScope(
        mcp=bool(result.mcp_codes or result.updated_mcp_codes),
        released_mcp=result.mcp_codes | result.updated_mcp_codes,
        updated_mcp=result.updated_mcp_codes,
    )


class MutationProjectionFlow:
    """Apply one Desired State mutation and report Runtime convergence."""

    def __init__(
        self,
        *,
        repository: CapabilityDesiredStateRepositoryProtocol,
        runtime: BotRuntimeProjectorProtocol,
        recovery: DesktopSkillRecoveryServiceProtocol,
    ) -> None:
        self._repository = repository
        self._runtime = runtime
        self._recovery = recovery

    def remove_deferred_skills(
        self, *, bot_id: str, entity_id: str,
        mutation: Callable[[], dict[int, DirectSkillRemoval]],
    ) -> dict[int, DirectSkillRemoval]:
        intent = capability_projection_intent(bot_id=bot_id, entity_id=entity_id)
        if intent is None:
            raise ValueError("Batch Direct Skill removal requires deferred projection")
        results = mutation()
        if any(result.changed for result in results.values()):
            released = frozenset().union(*(result.mcp_codes for result in results.values()))
            intent.record(ProjectionScope(skills=True, mcp=bool(released), released_mcp=released))
        return results

    async def apply(
        self,
        *,
        bot: dict,
        bot_id: str,
        engine_type: str | None,
        mutation: Callable[[], DesiredStateMutation],
        runtime_required: bool = True,
        scope: ProjectionScope | None = None,
        scope_from_result: (
            Callable[[DesiredStateMutation], ProjectionScope] | None
        ) = None,
        skip_projection_when_unchanged: bool = False,
        on_committed: Callable[[DesiredStateMutation], None] | None = None,
        on_projection: Callable[[RuntimeProjectionResult], None] | None = None,
        record_projection_when_unchanged: bool = False,
        after_commit: Callable[[DesiredStateMutation], Awaitable[None]] | None = None,
        after_projection: Callable[[DesiredStateMutation], Awaitable[None]] | None = None,
    ) -> dict:
        """Run the command; return ``{**item, "changed": ..., **details}``.

        Unchanged means no Desired State delta, not proven Runtime convergence.
        Repeated Set commands may repair an earlier failed delivery, so only
        callers with no reconciliation obligation opt out of projection. An
        unchanged public Apply outcome may still require a configuration claim
        to consume legacy aliases; this flag is evaluated after that commit.

        ``runtime_required=False`` skips projection entirely — an inactive-set
        membership change has no runtime projection to apply, preserving the
        legacy inactive draft contract. ``engine_type`` remains a compatibility
        parameter for callers that previously supplied it; Runtime failure no
        longer restores a prior desired snapshot.

        ``scope`` is what this mutation changed, declared by the command that
        knows it. Exactly one of ``scope`` / ``scope_from_result`` must be
        given: there is no "forgot to say" default, because the fallback would
        be a full reconcile — the expensive answer, and never the one a
        mutation wants. A caller with genuinely nothing to narrow passes
        ``ProjectionScope.everything()`` and says so out loud.

        ``scope_from_result`` covers the commands that cannot name their scope
        up front: activate and membership commands learn which MCPs they
        claimed or released only from the mutation result, which the repository
        fills in under the row lock it already holds. Building the scope from a
        second, unlocked query instead could disagree with what was actually
        installed.
        """
        if (scope is None) == (scope_from_result is None):
            raise ValueError("exactly one of scope / scope_from_result is required")
        entity_id = stable_resource_owner_id(bot) if bot.get("entity_id") else None
        deferred = (
            capability_projection_intent(bot_id=bot_id, entity_id=entity_id)
            if entity_id is not None
            else None
        )

        def effective_scope(result: DesiredStateMutation) -> ProjectionScope:
            selected = scope_from_result(result) if scope_from_result is not None else scope
            assert selected is not None
            return selected

        async def commit() -> DesiredStateMutation:
            if entity_id is not None and (deferred is not None or runtime_required):
                result = self._repository.commit_capability_mutation(
                    bot_id=bot_id, entity_id=entity_id, mutation=mutation,
                    require_bot=deferred is not None,
                )
            else:
                result = mutation()
            if deferred is not None and (result.changed or record_projection_when_unchanged):
                deferred.record(effective_scope(result))
            if on_committed is not None:
                on_committed(result)
            if after_commit is not None:
                await after_commit(result)
            return result

        if deferred is not None:
            result = await commit()
            return {
                **result.item,
                "changed": result.changed,
                **result.details,
                "runtime_projection": RuntimeProjectionResult.skipped(
                    reason="APPLY_PROJECTION_DEFERRED"
                ).to_dict(),
            }
        if not runtime_required:
            result = await commit()
            if after_projection is not None:
                await after_projection(result)
            return {
                **result.item,
                "changed": result.changed,
                **result.details,
                "runtime_projection": RuntimeProjectionResult.skipped(
                    reason="RUNTIME_NOT_REQUIRED"
                ).to_dict(),
            }
        if not is_bot_ready(bot):
            result = await commit()
            selected_scope = effective_scope(result)
            await self._remember_release_candidates(bot_id, entity_id, selected_scope)
            runtime_result = RuntimeProjectionResult.pending(
                code="BOT_RUNTIME_NOT_READY",
                reason="Bot 运行环境尚未就绪，能力状态已保存但尚未同步",
            )
            self._ensure_skill_recovery(
                bot=bot,
                bot_id=bot_id,
                scope=selected_scope,
                result=runtime_result,
            )
            return {
                **result.item,
                "changed": result.changed,
                **result.details,
                "runtime_projection": runtime_result.to_dict(),
            }
        owner_id = str(bot["owner_id"])
        skip_pre_snapshot = (
            (scope is not None and not scope.skills)
            or scope_from_result in (mcp_claim_scope, mcp_release_scope)
        )
        previous_mappings: Sequence[PoolSkillMapping] = ()
        previous_snapshot_error: Exception | None = None
        if not skip_pre_snapshot:
            snapshot_started_at = time.perf_counter()
            try:
                previous_mappings = await self._runtime.snapshot_skill_mappings(
                    bot_id=bot_id,
                    owner_id=owner_id,
                )
            except Exception as exc:
                logger.warning(
                    "[MutationProjectionFlow] stage=snapshot_before failed "
                    "bot_id=%s engine_type=%s error_type=%s error=%s",
                    bot_id,
                    engine_type,
                    type(exc).__name__,
                    exc,
                    exc_info=True,
                )
                previous_mappings = ()
                previous_snapshot_error = exc
            else:
                self._log_timing(
                    stage="snapshot_before",
                    bot_id=bot_id,
                    engine_type=engine_type,
                    started_at=snapshot_started_at,
                    mapping_count=len(previous_mappings),
                )
        mutation_started_at = time.perf_counter()
        result = await commit()
        self._log_timing(
            stage="desired_state_mutation",
            bot_id=bot_id,
            engine_type=engine_type,
            started_at=mutation_started_at,
            changed=result.changed,
            mcp_delta_count=len(result.mcp_codes),
        )
        if skip_projection_when_unchanged and not result.changed:
            selected_scope = effective_scope(result)
            runtime_result = RuntimeProjectionResult.skipped(
                reason="DESIRED_STATE_UNCHANGED"
            )
            self._ensure_skill_recovery(
                bot=bot,
                bot_id=bot_id,
                scope=selected_scope,
                result=runtime_result,
            )
            return {
                **result.item,
                "changed": False,
                **result.details,
                "runtime_projection": runtime_result.to_dict(),
            }
        selected_scope = effective_scope(result)
        projection_started_at = time.perf_counter()
        runtime_result = await self._project_best_effort(
            bot_id=bot_id,
            entity_id=entity_id,
            owner_id=owner_id,
            engine_type=engine_type,
            previous_mappings=previous_mappings if selected_scope.skills else (),
            candidate_device_id=bot.get("device_id"),
            scope=selected_scope,
            previous_snapshot_error=(
                previous_snapshot_error if selected_scope.skills else None
            ),
        )
        if on_projection is not None:
            on_projection(runtime_result)
        self._ensure_skill_recovery(
            bot=bot,
            bot_id=bot_id,
            scope=selected_scope,
            result=runtime_result,
        )
        if after_projection is not None and runtime_result.status in (
            RuntimeProjectionStatus.CONVERGED, RuntimeProjectionStatus.SKIPPED,
        ):
            await after_projection(result)
        self._log_timing(
            stage="runtime_projection",
            bot_id=bot_id,
            engine_type=engine_type,
            started_at=projection_started_at,
            scope=selected_scope,
        )
        return {
            **result.item,
            "changed": result.changed,
            **result.details,
            "runtime_projection": runtime_result.to_dict(),
        }

    def _ensure_skill_recovery(
        self,
        *,
        bot: dict,
        bot_id: str,
        scope: ProjectionScope,
        result: RuntimeProjectionResult,
    ) -> None:
        """Persist only unresolved retryable Skill work after the desired-state commit."""
        if (
            not scope.skills
            or result.status is RuntimeProjectionStatus.CONVERGED
            or (
                result.status is RuntimeProjectionStatus.DEGRADED
                and bool(result.issues)
                and not any(issue.retryable for issue in result.issues)
            )
        ):
            return
        self._recovery.ensure(owner_id=str(bot["owner_id"]), bot_id=bot_id)

    async def _remember_release_candidates(
        self,
        bot_id: str,
        entity_id: str | None,
        scope: ProjectionScope,
        previous_mappings: Sequence[PoolSkillMapping] = (),
        candidate_device_id: str | None = None,
    ) -> None:
        candidates = previous_mappings if scope.skills else ()
        if (
            entity_id is not None
            and (candidates or scope.released_mcp)
            and isinstance(self._runtime, CapabilityReleaseRecorder)
        ):
            await self._runtime.remember_release_candidates(
                bot_id=bot_id, entity_id=entity_id, codes=scope.released_mcp, candidates=candidates,
                candidate_device_id=candidate_device_id,
            )

    async def _project_best_effort(
        self,
        *,
        bot_id: str,
        entity_id: str | None,
        owner_id: str,
        engine_type: str | None,
        previous_mappings: Sequence[PoolSkillMapping],
        candidate_device_id: str | None,
        scope: ProjectionScope,
        previous_snapshot_error: Exception | None,
    ) -> RuntimeProjectionResult:
        if previous_snapshot_error is not None and not _is_deterministic_plan_error(
            previous_snapshot_error
        ):
            await self._remember_release_candidates(bot_id, entity_id, scope)
            return _classify_projection_error(
                previous_snapshot_error,
                fallback_code="RUNTIME_SNAPSHOT_UNAVAILABLE",
                include_unavailable_action=True,
            )
        if previous_snapshot_error is not None:
            logger.info(
                "[MutationProjectionFlow] proceeding to post-commit plan resolution "
                "after deterministic pre-snapshot error bot_id=%s engine_type=%s "
                "error_type=%s",
                bot_id,
                engine_type,
                type(previous_snapshot_error).__name__,
            )
        try:
            snapshot_started_at = time.perf_counter()
            plan = self._runtime.resolve_plan(
                bot_id=bot_id,
                owner_id=owner_id,
                scope=scope,
            )
            current_mappings = plan.projection.skill_mappings
        except Exception as exc:
            logger.warning(
                "[MutationProjectionFlow] stage=resolve_plan failed "
                "bot_id=%s engine_type=%s scope_skills=%s scope_mcp=%s "
                "error_type=%s error=%s",
                bot_id,
                engine_type,
                scope.skills,
                scope.mcp,
                type(exc).__name__,
                exc,
                exc_info=True,
            )
            await self._remember_release_candidates(
                bot_id, entity_id, scope, previous_mappings, candidate_device_id,
            )
            return _classify_projection_error(
                exc,
                fallback_code="RUNTIME_SNAPSHOT_UNAVAILABLE",
                include_unavailable_action=True,
            )
        self._log_timing(
            stage="snapshot_after",
            bot_id=bot_id,
            engine_type=engine_type,
            started_at=snapshot_started_at,
            mapping_count=len(current_mappings),
            scope=scope,
        )
        try:
            retired_mappings = (
                retired_logical_skill_mappings(
                    list(previous_mappings),
                    list(current_mappings),
                )
                if scope.skills
                else []
            )
            projected = await self._runtime.apply_plan(
                plan=plan,
                retired_mappings=retired_mappings,
                scope=scope,
            )
            # Existing in-process fakes and pre-change Runtime adapters return
            # ``None`` for a successful projection. Treat that compatibility
            # shape as the old all-converged success while new adapters return
            # the structured contract.
            if projected is None:
                return RuntimeProjectionResult.converged()
            return projected
        except Exception as exc:
            logger.exception(
                "[MutationProjectionFlow] stage=apply_plan failed "
                "bot_id=%s engine_type=%s scope_skills=%s scope_mcp=%s "
                "error_type=%s error=%s",
                bot_id,
                engine_type,
                scope.skills,
                scope.mcp,
                type(exc).__name__,
                exc,
            )
            return _classify_projection_error(
                exc,
                fallback_code="RUNTIME_PROJECTION_UNAVAILABLE",
                include_unavailable_action=False,
            )

    @staticmethod
    def _log_timing(
        *,
        stage: str,
        bot_id: str,
        engine_type: str | None,
        started_at: float,
        mapping_count: int | None = None,
        changed: bool | None = None,
        mcp_delta_count: int | None = None,
        scope: ProjectionScope | None = None,
    ) -> None:
        logger.info(
            "[MutationProjectionFlow] timing stage=%s bot_id=%s engine_type=%s "
            "duration_ms=%s mapping_count=%s changed=%s mcp_delta_count=%s "
            "scope_skills=%s scope_mcp=%s",
            stage,
            bot_id,
            engine_type,
            round((time.perf_counter() - started_at) * 1000),
            mapping_count,
            changed,
            mcp_delta_count,
            scope.skills if scope is not None else None,
            scope.mcp if scope is not None else None,
        )
