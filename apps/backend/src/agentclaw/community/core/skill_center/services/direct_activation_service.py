"""Direct (Set-free) activation commands: one capability, one Bot.

The command-side twin of the Set service, sharing its UoW, its ownership
policy (R1 decided inside the write transaction) and its
mutate-project-compensate flow — one pattern, two scopes. Each wire keeps its
established error vocabulary: the skill commands speak the Local Skill
family, the MCP commands the SkillSet control-plane family.
"""

from __future__ import annotations

from typing import Any

from agentclaw.community.core.repository.capability_desired_state_types import DesiredStateMutation
from agentclaw.community.core.ports.activation_port import DirectSkillRemoval
from agentclaw.community.core.ports.mcp_config import McpConfigWriteIntent

from injector import inject

from agentclaw.community.core.bot_management.addressing import (
    BotAddressResolver,
    stable_resource_owner_id,
)
from agentclaw.community.core.bot_management.errors import BotAddressNotFoundError

from agentclaw.community.core.repository.protocols.bot import (
    BotCollabLogRepositoryProtocol,
    BotRepository,
)
from agentclaw.community.core.repository.protocols.capability_desired_state import (
    CapabilityDesiredStateRepositoryProtocol,
)
from agentclaw.community.core.skill_center.authorization_hook import (
    BotCapabilityAuthorizationHookProtocol,
)
from agentclaw.community.core.skill_center.bot_engine_scope import (
    bot_default_engine_types,
    bot_engine_type,
)
from agentclaw.community.core.skill_center.capability_state_contract import (
    BotCapabilityStateReaderProtocol,
)
from agentclaw.community.core.skill_center.errors import (
    LocalSkillNotFoundError,
    LocalSkillRuntimeSyncError,
    ApplyDesiredStateCommittedError,
    McpPermissionDeniedError,
    SkillSetAccessDeniedError,
    SkillSetControlPlaneNotFoundError,
    SkillSetRuntimeReconcileError,
)
from agentclaw.community.core.skill_center.mcp_apply_policy import is_manifest_mcp_install
from agentclaw.community.core.skill_center.services.mcp_admission import resolve_mcp_catalog_detail
from agentclaw.community.core.skill_center.policies.platform_default_mcp import (
    PlatformDefaultMcpPolicy,
)
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    BotRuntimeProjectorProtocol,
    ProjectionScope,
)
from agentclaw.community.core.skill_center.desktop_skill_recovery_protocol import (
    DesktopSkillRecoveryServiceProtocol,
)
from agentclaw.community.core.skill_center.services._mutation_flow import (
    MutationProjectionFlow,
    mcp_claim_scope,
    mcp_release_scope,
    skill_claim_scope,
    skill_release_scope,
)
from agentclaw.community.plugin_api.mcp_center import MCPCenterPlugin
from agentclaw.community.core.skill_center.direct_activation_service_protocol import DirectActivationServiceProtocol
from agentclaw.community.log import get_logger
from agentclaw.community.core.skill_center.skill_query_service_protocol import (
    SkillQueryServiceProtocol,
)


logger = get_logger()


class DirectActivationService(DirectActivationServiceProtocol):
    """Activate/deactivate ONE capability (skill or MCP) for a Bot, directly.

    Legal only when no Set governs it (Policy R1, enforced by the UoW under
    the transaction). The engine scope deliberately uses the *widening*
    read-side helpers: for a refusal guard, a Bot with no persisted engine
    must match more Sets, not none — the fail-safe direction.
    """

    @inject
    def __init__(
        self,
        repository: CapabilityDesiredStateRepositoryProtocol,
        bot_repo: BotRepository,
        skill_query: SkillQueryServiceProtocol,
        runtime: BotRuntimeProjectorProtocol,
        authorization: BotCapabilityAuthorizationHookProtocol,
        audit_log_repo: BotCollabLogRepositoryProtocol,
        mcp_center: MCPCenterPlugin,
        reader: BotCapabilityStateReaderProtocol,
        platform_default_mcp_policy: PlatformDefaultMcpPolicy,
        recovery: DesktopSkillRecoveryServiceProtocol,
    ) -> None:
        self._repository = repository
        self._bot_repo = bot_repo
        self._bot_address_resolver = BotAddressResolver(bot_repo)
        self._skill_query = skill_query
        self._authorization = authorization
        self._audit_log_repo = audit_log_repo
        self._mcp_center = mcp_center
        self._reader = reader
        self._platform_default_mcp_policy = platform_default_mcp_policy
        self._flow = MutationProjectionFlow(
            repository=repository,
            runtime=runtime,
            recovery=recovery,
        )

    # ── Skills ──────────────────────────────────────────────────────

    async def activate_skill(
        self, *, skill_id: str, bot_id: str, owner_id: str, actor_id: str,
        project: bool = True,
    ) -> dict[str, Any]:
        return await self._set_skill_active(
            skill_id=skill_id, bot_id=bot_id, owner_id=owner_id,
            actor_id=actor_id, active=True, project=project,
        )

    async def deactivate_skill(
        self, *, skill_id: str, bot_id: str, owner_id: str, actor_id: str,
        project: bool = True,
    ) -> dict[str, Any]:
        return await self._set_skill_active(
            skill_id=skill_id, bot_id=bot_id, owner_id=owner_id,
            actor_id=actor_id, active=False, project=project,
        )

    async def claim_apply_skill(
        self,
        *,
        skill_id: str,
        bot_id: str,
        owner_id: str,
        actor_id: str,
        apply_id: str | None,
        project: bool = True,
    ) -> dict[str, Any]:
        """An apply's Direct claim; refused when a Set supplies the runtime name."""
        skill, bot = self._resolve_skill(
            skill_id=skill_id, bot_id=bot_id, owner_id=owner_id, actor_id=actor_id
        )
        resource_owner_id = stable_resource_owner_id(bot)
        mutation_result = None

        def mutation():
            return self._repository.claim_apply_skill(
                bot_id=bot_id,
                owner_id=resource_owner_id,
                skill_id=str(skill["id"]),
                engine_type=bot_engine_type(bot),
                default_engine_types=bot_default_engine_types(bot),
            )

        def committed(result: DesiredStateMutation) -> None:
            nonlocal mutation_result
            mutation_result = result

        try:
            result = await self._flow.apply(
                bot=bot,
                bot_id=bot_id,
                engine_type=bot_engine_type(bot),
                runtime_required=project,
                mutation=mutation,
                on_committed=committed,
                scope_from_result=skill_claim_scope,
            )
            self._log_manifest_source_transitions(
                apply_id=apply_id, bot_id=bot_id, capability_type="skill",
                identity=skill_id, mutation=mutation_result,
            )
            self._audit(
                bot_id=bot_id, owner_id=str(bot["owner_id"]), actor_id=actor_id,
                action="skill_manifest_direct_claim",
            )
        except Exception:
            if mutation_result is not None and mutation_result.changed:
                raise ApplyDesiredStateCommittedError(
                    "Manifest desired state committed before follow-up failure"
                ) from None
            raise
        return {**skill, **result}

    async def remove_apply_skill(
        self,
        *,
        skill_id: str,
        bot_id: str,
        owner_id: str,
        actor_id: str,
        apply_id: str | None,
        project: bool = True,
    ) -> dict[str, Any]:
        skill, bot = self._resolve_skill(
            skill_id=skill_id, bot_id=bot_id, owner_id=owner_id, actor_id=actor_id
        )
        resource_owner_id = stable_resource_owner_id(bot)
        mutation_result = None

        def mutation():
            return self._repository.remove_apply_skill(
                bot_id=bot_id,
                owner_id=resource_owner_id,
                skill_id=str(skill["id"]),
                engine_type=bot_engine_type(bot),
                default_engine_types=bot_default_engine_types(bot),
            )

        def committed(result: DesiredStateMutation) -> None:
            nonlocal mutation_result
            mutation_result = result

        try:
            result = await self._flow.apply(
                bot=bot,
                bot_id=bot_id,
                engine_type=bot_engine_type(bot),
                runtime_required=project,
                mutation=mutation,
                on_committed=committed,
                scope_from_result=skill_release_scope,
            )
            self._log_manifest_source_transitions(
                apply_id=apply_id, bot_id=bot_id, capability_type="skill",
                identity=skill_id, mutation=mutation_result,
            )
            self._audit(
                bot_id=bot_id, owner_id=str(bot["owner_id"]), actor_id=actor_id,
                action="skill_manifest_remove",
            )
        except Exception:
            if mutation_result is not None and mutation_result.changed:
                raise ApplyDesiredStateCommittedError(
                    "Manifest desired state committed before follow-up failure"
                ) from None
            raise
        return {**skill, **result}

    async def remove_apply_skills_batch(
        self, *, skill_ids: frozenset[int], bot_id: str, owner_id: str,
        actor_id: str, apply_id: str | None,
    ) -> dict[int, DirectSkillRemoval]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        entity_id = stable_resource_owner_id(bot)
        skills = self._skill_query.resolve_skills_for_removal(
            skill_ids=skill_ids, bot_id=bot_id, bot=bot, actor_id=actor_id,
        )
        removed = self._flow.remove_deferred_skills(
            bot_id=bot_id, entity_id=entity_id,
            mutation=lambda: self._repository.remove_apply_skills_batch(
                bot_id=bot_id, owner_id=entity_id, skills=skills,
                engine_type=bot_engine_type(bot), default_engine_types=bot_default_engine_types(bot),
            ),
        )
        for skill_id, result in removed.items():
            if result.changed:
                self._log_manifest_source_transitions(
                    apply_id=apply_id, bot_id=bot_id, capability_type="skill",
                    identity=str(skill_id),
                    transitions=(("direct", "none"),),
                )
        try:
            self._audit_log_repo.insert_batch([
                self._audit_data(
                    bot_id=bot_id, owner_id=str(bot["owner_id"]), actor_id=actor_id,
                    action="skill_manifest_remove",
                )
                for result in removed.values() if not result.refused
            ])
        except Exception:
            if any(result.changed for result in removed.values()):
                raise ApplyDesiredStateCommittedError(
                    "Manifest desired state committed before follow-up failure"
                ) from None
            raise
        return {
            skill_id: removed.get(skill_id, DirectSkillRemoval(refused=True))
            for skill_id in skill_ids
        }

    async def _set_skill_active(
        self, *, skill_id: str, bot_id: str, owner_id: str, actor_id: str,
        active: bool, project: bool = True,
    ) -> dict[str, Any]:
        skill, bot = self._resolve_skill(
            skill_id=skill_id, bot_id=bot_id, owner_id=owner_id,
            actor_id=actor_id,
        )
        resource_owner_id = stable_resource_owner_id(bot)
        command = (
            self._repository.install_skill if active
            else self._repository.uninstall_skill
        )
        try:
            result = await self._flow.apply(
                bot=bot,
                bot_id=bot_id,
                engine_type=bot_engine_type(bot),
                # ``project=False`` records the desired state and skips both
                # the readiness check and the runtime projection (W8): the
                # teclaw strategy delivers the whole artifact itself, before
                # the container exists, so there is nothing to project onto.
                runtime_required=project,
                mutation=lambda: command(
                    bot_id=bot_id,
                    owner_id=resource_owner_id,
                    skill_id=str(skill["id"]),
                    engine_type=bot_engine_type(bot),
                    default_engine_types=bot_default_engine_types(bot),
                ),
                # Skills only — unless the Skill carries MCP dependencies,
                # which join the Bot's projected MCP set along with it. The
                # repository names them on the mutation result, read under the
                # row lock, exactly as ``add_skill`` does; declaring
                # ``mcp=False`` regardless would leave a dependency
                # whitelisted but never configured on the device.
                scope_from_result=(
                    skill_claim_scope if active else skill_release_scope
                ),
            )
        except SkillSetControlPlaneNotFoundError as exc:
            raise LocalSkillNotFoundError() from exc
        except SkillSetRuntimeReconcileError as exc:
            raise LocalSkillRuntimeSyncError() from exc
        self._audit(
            bot_id=bot_id, owner_id=str(bot["owner_id"]), actor_id=actor_id,
            action="skill_direct_activate" if active else "skill_direct_deactivate",
        )
        return {
            **skill,
            "active": active,
            "changed": result["changed"],
            "runtime_projection": result["runtime_projection"],
        }

    def _resolve_skill(
        self, *, skill_id: str, bot_id: str, owner_id: str, actor_id: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Resolve the asset and authorize the actor against the Bot.

        The query module owns Local, Repo and Center addressing and asset
        visibility. Reusing it here prevents Direct writes from growing a
        second source classifier or treating an Installation as permission.
        """
        try:
            bot = self._bot_address_resolver.resolve(
                bot_id=bot_id, legacy_owner_id=owner_id
            ).bot
        except BotAddressNotFoundError:
            raise LocalSkillNotFoundError()
        resource_owner_id = stable_resource_owner_id(bot)
        skill = self._skill_query.resolve_skill(
            skill_id=skill_id,
            bot_id=bot_id,
            owner_id=resource_owner_id,
            user_id=actor_id,
        )
        if not self._authorization.can_manage_bot(
            bot_id=bot_id, owner_id=str(bot["owner_id"]), actor_id=actor_id
        ):
            raise LocalSkillNotFoundError()
        return skill, bot

    # ── MCPs ────────────────────────────────────────────────────────

    async def activate_mcp(
        self, *, server_code: str, bot_id: str, owner_id: str, actor_id: str,
        project: bool = True,
    ) -> dict[str, Any]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        platform_default_codes = self._platform_default_codes(bot, server_code)
        self._require_mcp_permission(owner_id=str(bot["owner_id"]), server_code=server_code)
        result = await self._flow.apply(
            bot=bot,
            bot_id=bot_id,
            engine_type=bot_engine_type(bot),
            runtime_required=project,  # W8: see ``_set_skill_active``
            mutation=lambda: self._repository.install_mcp(
                bot_id=bot_id,
                owner_id=stable_resource_owner_id(bot),
                server_code=server_code,
                platform_default_codes=platform_default_codes,
                engine_type=bot_engine_type(bot),
                default_engine_types=bot_default_engine_types(bot),
            ),
            scope_from_result=mcp_claim_scope,
        )
        self._audit(
            bot_id=bot_id, owner_id=str(bot["owner_id"]), actor_id=actor_id,
            action="mcp_direct_activate",
        )
        return result

    async def set_mcp_override(
        self,
        *,
        server_code: str,
        config: dict | None,
        bot_id: str,
        owner_id: str,
        actor_id: str,
        project: bool = True,
    ) -> dict[str, Any]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        platform_default_codes = self._platform_codes_for_existing_direct(
            bot, server_code
        )
        self._require_mcp_permission(owner_id=str(bot["owner_id"]), server_code=server_code)
        result = await self._flow.apply(
            bot=bot,
            bot_id=bot_id,
            engine_type=bot_engine_type(bot),
            runtime_required=project,
            mutation=lambda: self._repository.set_mcp_override(
                bot_id=bot_id,
                owner_id=stable_resource_owner_id(bot),
                server_code=server_code,
                config=config,
                platform_default_codes=platform_default_codes,
                engine_type=bot_engine_type(bot),
                default_engine_types=bot_default_engine_types(bot),
            ),
            scope_from_result=mcp_claim_scope,
        )
        self._audit(
            bot_id=bot_id,
            owner_id=str(bot["owner_id"]),
            actor_id=actor_id,
            action="mcp_direct_configure",
        )
        return result

    async def claim_apply_mcp(
        self,
        *,
        server_code: str,
        config: McpConfigWriteIntent[dict[str, Any]],
        bot_id: str,
        owner_id: str,
        actor_id: str,
        apply_id: str | None,
        project: bool = True,
    ) -> dict[str, Any]:
        """An apply's Direct claim and preserve/clear/replace action; refused when a Set supplies it."""
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        manifest = is_manifest_mcp_install()
        if manifest:
            resolve_mcp_catalog_detail(self._mcp_center, server_code)
        else:
            self._require_mcp_permission(owner_id=str(bot["owner_id"]), server_code=server_code)
        mutation_result = None
        delivered_mcp_codes = frozenset()

        def projected(receipt):
            nonlocal delivered_mcp_codes
            if receipt.passport_updated is True and receipt.passport_mcp_codes is not None:
                delivered_mcp_codes = receipt.delivered_mcp_codes & receipt.passport_mcp_codes

        def mutation():
            return self._repository.claim_apply_mcp(
                bot_id=bot_id,
                owner_id=stable_resource_owner_id(bot),
                server_code=server_code,
                config=config,
                platform_default_codes=(
                    self._platform_default_mcp_policy.server_codes_for(bot)
                ),
                engine_type=bot_engine_type(bot),
                default_engine_types=bot_default_engine_types(bot),
            )

        def committed(result: DesiredStateMutation) -> None:
            nonlocal mutation_result
            mutation_result = result

        try:
            result = await self._flow.apply(
                bot=bot,
                bot_id=bot_id,
                engine_type=bot_engine_type(bot),
                runtime_required=project,
                mutation=mutation,
                on_committed=committed,
                on_projection=projected,
                scope_from_result=(lambda mutation: ProjectionScope(
                    mcp=True,
                    claimed_mcp=mutation.mcp_codes | frozenset({server_code}),
                    updated_mcp=mutation.updated_mcp_codes,
                )) if manifest else mcp_claim_scope,
                # A repeated Manifest claim retries actual delivery, even when
                # the stored installation and config were already identical.
                record_projection_when_unchanged=manifest,
                skip_projection_when_unchanged=not manifest,
            )
            self._log_manifest_source_transitions(
                apply_id=apply_id, bot_id=bot_id, capability_type="mcp",
                identity=server_code, mutation=mutation_result,
            )
            self._audit(
                bot_id=bot_id, owner_id=str(bot["owner_id"]), actor_id=actor_id,
                action="mcp_manifest_direct_claim",
            )
        except Exception:
            if mutation_result is not None and mutation_result.changed:
                raise ApplyDesiredStateCommittedError(
                    "Manifest desired state committed before follow-up failure"
                ) from None
            raise
        result["_manifest_delivered_mcp_codes"] = delivered_mcp_codes
        return result

    async def remove_apply_mcp(
        self,
        *,
        server_code: str,
        bot_id: str,
        owner_id: str,
        actor_id: str,
        apply_id: str | None,
        project: bool = True,
    ) -> dict[str, Any]:
        """An apply's removal of one Direct MCP server; a Set-supplied one is refused."""
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        mutation_result = None

        def mutation():
            return self._repository.remove_apply_mcp(
                bot_id=bot_id,
                owner_id=stable_resource_owner_id(bot),
                server_code=server_code,
                platform_default_codes=(
                    self._platform_default_mcp_policy.server_codes_for(bot)
                ),
                engine_type=bot_engine_type(bot),
                default_engine_types=bot_default_engine_types(bot),
            )

        def committed(result: DesiredStateMutation) -> None:
            nonlocal mutation_result
            mutation_result = result

        try:
            result = await self._flow.apply(
                bot=bot,
                bot_id=bot_id,
                engine_type=bot_engine_type(bot),
                runtime_required=project,
                mutation=mutation,
                on_committed=committed,
                scope_from_result=mcp_release_scope,
            )
            self._log_manifest_source_transitions(
                apply_id=apply_id, bot_id=bot_id, capability_type="mcp",
                identity=server_code, mutation=mutation_result,
            )
            self._audit(
                bot_id=bot_id, owner_id=str(bot["owner_id"]), actor_id=actor_id,
                action="mcp_manifest_remove",
            )
        except Exception:
            if mutation_result is not None and mutation_result.changed:
                raise ApplyDesiredStateCommittedError(
                    "Manifest desired state committed before follow-up failure"
                ) from None
            raise
        return result

    async def deactivate_mcp(
        self, *, server_code: str, bot_id: str, owner_id: str, actor_id: str,
        project: bool = True,
    ) -> dict[str, Any]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        platform_default_codes = self._platform_codes_for_existing_direct(
            bot, server_code
        )
        result = await self._flow.apply(
            bot=bot,
            bot_id=bot_id,
            engine_type=bot_engine_type(bot),
            runtime_required=project,  # W8: see ``_set_skill_active``
            mutation=lambda: self._repository.uninstall_mcp(
                bot_id=bot_id,
                owner_id=stable_resource_owner_id(bot),
                server_code=server_code,
                platform_default_codes=platform_default_codes,
                engine_type=bot_engine_type(bot),
                default_engine_types=bot_default_engine_types(bot),
            ),
            scope_from_result=mcp_release_scope,
        )
        self._audit(
            bot_id=bot_id, owner_id=str(bot["owner_id"]), actor_id=actor_id,
            action="mcp_direct_deactivate",
        )
        return result

    def list_installed_mcps(
        self, *, bot_id: str, owner_id: str, actor_id: str
    ) -> set[str]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        return set(
            self._reader.active_mcp_server_codes(
                bot_id=bot_id, owner_id=stable_resource_owner_id(bot), bot=bot
            )
        )

    def get_mcp_overrides(
        self, *, bot_id: str, owner_id: str, actor_id: str
    ) -> dict[str, dict]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        return self._repository.get_mcp_overrides(
            bot_id=bot_id, owner_id=stable_resource_owner_id(bot)
        )

    def set_supplied_capabilities(
        self, *, bot_id: str, owner_id: str, actor_id: str
    ) -> tuple[frozenset[str], frozenset[str]]:
        """The skill runtime names and MCP server codes the bot's Sets supply: what an apply may not claim."""
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        return self._repository.set_supplied_capabilities(
            bot_id=bot_id,
            owner_id=stable_resource_owner_id(bot),
            platform_default_codes=self._platform_default_mcp_policy.server_codes_for(bot),
            engine_type=bot_engine_type(bot),
            default_engine_types=bot_default_engine_types(bot),
        )

    def platform_default_mcp_codes(
        self, *, bot_id: str, owner_id: str, actor_id: str
    ) -> frozenset[str]:
        """``server_codes_for``, behind the same Bot resolution as the commands.

        Deliberately the policy object the commands already hold rather than a
        second construction: a caller asking "would activate_mcp refuse this?"
        must get the answer activate_mcp will actually give.
        """
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        return self._platform_default_mcp_policy.server_codes_for(bot)

    # ── Shared ──────────────────────────────────────────────────────

    @staticmethod
    def _log_manifest_source_transitions(
        *, apply_id: str | None, bot_id: str, capability_type: str,
        identity: str, mutation: DesiredStateMutation | None = None,
        transitions: tuple[tuple[str, str], ...] = (),
    ) -> None:
        """Emit only persistence-source facts; logging can never fail Apply."""
        for from_source, to_source in mutation.source_transitions if mutation is not None else transitions:
            try:
                logger.info(
                    "[manifest_apply] source_transition apply_id=%s bot_id=%s "
                    "capability_type=%s identity=%s from_source=%s to_source=%s",
                    apply_id,
                    bot_id,
                    capability_type,
                    identity,
                    from_source,
                    to_source,
                )
            except Exception:  # noqa: BLE001 - audit logging is non-authoritative
                pass

    def _platform_default_codes(self, bot: dict, server_code: str) -> frozenset[str]:
        # Keep the complete policy; the UoW filters actual scoped exclusions
        # under its existing locks before deciding whether Direct is allowed.
        return self._platform_default_mcp_policy.server_codes_for(bot)

    def _platform_codes_for_existing_direct(self, bot: dict, server_code: str) -> frozenset[str]:
        return self._platform_default_codes(bot, server_code)

    def _bot(self, *, bot_id: str, owner_id: str, actor_id: str) -> dict:
        """Resolve the exact addressed Bot; the MCP wire's error vocabulary."""
        try:
            bot = self._bot_address_resolver.resolve(
                bot_id=bot_id, legacy_owner_id=owner_id
            ).bot
        except BotAddressNotFoundError:
            raise SkillSetControlPlaneNotFoundError()
        if not self._authorization.can_manage_bot(
            bot_id=bot_id, owner_id=str(bot["owner_id"]), actor_id=actor_id
        ):
            raise SkillSetAccessDeniedError()
        return bot

    def _require_mcp_permission(self, *, owner_id: str, server_code: str) -> None:
        result = self._mcp_center.check_mcp_permission_detail(owner_id, server_code)
        # The catalogue endpoint deliberately reports fail-open during an
        # upstream outage.  Desired-state writes cannot use that advisory
        # answer: an empty access level is its documented outage sentinel, so
        # installing then must fail closed.
        if not bool(result.get("has_permission")) or not result.get("access_level"):
            raise McpPermissionDeniedError()

    def _audit(
        self, *, bot_id: str, owner_id: str, actor_id: str, action: str
    ) -> None:
        self._audit_log_repo.insert(self._audit_data(
            bot_id=bot_id, owner_id=owner_id, actor_id=actor_id, action=action,
        ))

    @staticmethod
    def _audit_data(*, bot_id: str, owner_id: str, actor_id: str, action: str) -> dict:
        return {
            "bot_id": bot_id,
            "owner_id": owner_id,
            "operator_id": actor_id,
            "detail": f'{{"action":"{action}"}}',
        }
