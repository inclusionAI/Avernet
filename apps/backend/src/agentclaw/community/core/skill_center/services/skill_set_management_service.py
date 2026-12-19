"""Canonical SkillSet service: ACL, UoW command, one runtime reconcile."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from injector import inject

from agentclaw.community.core.mcp.services.cli_defaults import ACLI_ENGINES
from agentclaw.community.core.bot_management.addressing import (
    BotAddressResolver,
    stable_resource_owner_id,
)
from agentclaw.community.core.bot_management.errors import BotAddressNotFoundError, BotLookupAmbiguousError

from agentclaw.community.core.skill_center.authorization_hook import (
    BotCapabilityAuthorizationHookProtocol,
)
from agentclaw.community.core.repository.protocols.bot import (
    BotCollabLogRepositoryProtocol,
    BotRepository,
)
from agentclaw.community.core.repository.protocols.capability_desired_state import (
    CapabilityDesiredStateRepositoryProtocol,
)
from agentclaw.community.core.skill_center.errors import (
    McpOwnerRequiredError,
    McpPermissionDeniedError,
    SkillSetControlPlaneNotFoundError,
    SkillSetAccessDeniedError,
)
from agentclaw.community.core.mcp.mcp_config_service_protocol import (
    MCPConfigServiceProtocol,
)
from agentclaw.community.core.skill_center.policies.platform_default_mcp import (
    PlatformDefaultMcpPolicy,
)
from agentclaw.community.plugin_api.mcp_auth import MCPAuthPlugin
from agentclaw.community.plugin_api.mcp_center import MCPCenterPlugin
from agentclaw.community.core.skill_center.legacy_skill_set_compatibility import (
    LegacySkillSetCompatibilityFactoryProtocol,
    LegacySkillSetScope,
    list_skill_set_mcp_projection,
)
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    BotRuntimeProjectorProtocol,
    ProjectionScope,
    RuntimeProjectionResult,
)
from agentclaw.community.core.skill_center.desktop_skill_recovery_protocol import (
    DesktopSkillRecoveryServiceProtocol,
)
from agentclaw.community.core.repository.capability_desired_state_types import (
    DesiredStateMutation,
)
from agentclaw.community.core.skill_center.services._mutation_flow import (
    MutationProjectionFlow,
    set_activation_scope,
    set_deactivation_scope,
)
from agentclaw.community.core.workspace.skill_layout import (
    runtime_layout_engine_for_bot,
)
from agentclaw.community.plugin_api.passport import PassportPlugin
from agentclaw.community.core.skill_center.skill_set_management_service_protocol import (
    SkillSetManagementServiceProtocol,
)
from agentclaw.community.core.skill_center.services.skill_set_resource_projection import (
    list_skill_set_resources,
)

from agentclaw.community.core.acli_clis.managed_delivery import ManagedCliDelivery
from agentclaw.community.core.acli_clis.protocols import CliMarketServiceProtocol

from ._skill_set_cli_commands import SkillSetCliCommands
from ._skill_set_membership_commands import _SkillSetMembershipCommands
from .skill_set_apply_service import SkillSetApplyService


class SkillSetManagementService(
    SkillSetApplyService, _SkillSetMembershipCommands, SkillSetCliCommands, SkillSetManagementServiceProtocol
):
    @inject
    def __init__(
        self,
        repository: CapabilityDesiredStateRepositoryProtocol,
        bot_repo: BotRepository,
        runtime: BotRuntimeProjectorProtocol,
        legacy_factory: LegacySkillSetCompatibilityFactoryProtocol,
        passport: PassportPlugin,
        authorization: BotCapabilityAuthorizationHookProtocol,
        audit_log_repo: BotCollabLogRepositoryProtocol,
        mcp_center: MCPCenterPlugin,
        mcp_auth: MCPAuthPlugin,
        mcp_config: MCPConfigServiceProtocol,
        ext_info_provider: Callable[[str], Mapping[str, Any] | None],
        recovery: DesktopSkillRecoveryServiceProtocol,
        cli_delivery: ManagedCliDelivery | None = None,
        cli_market: CliMarketServiceProtocol | None = None,
    ) -> None:
        self._repository = repository
        self._cli_delivery = cli_delivery
        self._cli_market = cli_market
        self._bot_repo = bot_repo
        self._bot_address_resolver = BotAddressResolver(bot_repo)
        self._runtime = runtime
        self._flow = MutationProjectionFlow(
            repository=repository, runtime=runtime, recovery=recovery
        )
        self._legacy_factory = legacy_factory
        self._passport = passport
        self._authorization = authorization
        self._audit_log_repo = audit_log_repo
        self._mcp_center = mcp_center
        self._mcp_auth = mcp_auth
        self._mcp_config = mcp_config
        self._platform_default_mcp_policy = PlatformDefaultMcpPolicy(ext_info_provider)

    def _bot(
        self, *, bot_id: str, owner_id: str | None, user_id: str, entity_id: str | None = None,
    ) -> dict:
        """Resolve the exact addressed Bot before applying caller policy."""
        try:
            bot = self._bot_address_resolver.resolve(
                bot_id=bot_id, legacy_owner_id=owner_id, entity_id=entity_id,
                allow_unique_bot_id=owner_id is None and entity_id is None,
            ).bot
        except BotAddressNotFoundError:
            # The SkillSet control plane speaks one error vocabulary so the HTTP
            # adapter maps a single family: an invisible Bot scope is a SkillSet
            # not-found, not a Local Skill one.
            raise SkillSetControlPlaneNotFoundError()
        # **Stays, even though the nineteen /openapi/v1 rows are Check(MEMBER).**
        #
        # This service is reached from two surfaces, and the seam covers one.
        # ``adapters/http/skill_center/skillsets.py`` is mounted at
        # ``/api/skillsets``, outside ``/openapi/v1`` entirely and governed by no
        # row in ``AUTHORIZATION`` — and four of its routes carry no
        # ``CollaboratorPermissionInterceptor`` of their own:
        #
        #     GET  /api/skillsets/{skill_set_id}          -> get_set
        #     PUT  /api/skillsets/{skill_set_id}          -> update_set
        #     GET  /api/skillsets/{skill_set_id}/skills   -> list_skills
        #     GET  /api/skillsets/{skill_set_id}/mcps     -> get_set, list_mcps
        #
        # All four take ``entity_id`` and ``bot_id`` as caller-supplied query
        # parameters, so this call is the only thing standing between an
        # authenticated stranger and another owner's SkillSet — a read on three
        # of them and a **write** on the ``PUT``.
        #
        # Deleting it to "finish" the migration was tried and was wrong; a P1
        # review finding caught it. The row still migrates, and means what it
        # says: for the ``/openapi/v1`` operations ``bot_access`` is the declared
        # authority and adjudicates first, at this same MEMBER bar. Here that
        # makes this a redundant second gate; at ``/api/skillsets`` it is the
        # only one. See ``skill_query_service._resolve_local`` for the same
        # shape, and ``test_the_control_plane_check_the_legacy_surface_relies_on
        # _still_exists``, which pins it.
        if not self._authorization.can_manage_bot(
            bot_id=bot_id,
            owner_id=str(bot["owner_id"]),
            actor_id=user_id,
        ):
            raise SkillSetAccessDeniedError()
        return bot

    def _legacy_bot(self, *, bot_id: str, owner_id: str, actor_id: str) -> dict:
        """Resolve a Legacy-wire Bot by its durable owner-qualified identity.

        ``bot_id`` is not globally unique: the historical virtual ``default``
        Bot exists once per owner.  Legacy adapters already resolve the owner
        from their entity input, so they must never fall back to a global
        lookup here.
        """
        return self._bot(bot_id=bot_id, owner_id=owner_id, user_id=actor_id)

    def list_sets(self, *, bot_id: str, owner_id: str, user_id: str) -> list[dict]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        return self._repository.list_sets(
            bot_id=bot_id,
            owner_id=stable_resource_owner_id(bot),
            engine_type=self._engine(bot),
            default_engine_types=self._default_engine_types(bot),
        )

    def create_set(
        self,
        *,
        bot_id: str,
        owner_id: str,
        user_id: str,
        name: str,
        description: str | None,
    ) -> dict:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        # A newly created empty SkillSet is active by default, matching the
        # legacy create semantics. With no members it does not change the
        # effective capability projection, so it does not enter the Pool edit
        # boundary or require a runtime action.
        item = self._repository.create_set(
            bot_id=bot_id,
            owner_id=stable_resource_owner_id(bot),
            name=name,
            description=description,
            engine_type=self._engine(bot),
        )
        self._audit(
            bot_id=bot_id,
            owner_id=str(bot["owner_id"]),
            actor_id=user_id,
            action="skill_set_create",
        )
        return item

    def get_set(self, *, bot_id: str, owner_id: str, user_id: str, set_id: str) -> dict:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        return self._repository.get_set(
            bot_id=bot_id,
            owner_id=stable_resource_owner_id(bot),
            set_id=set_id,
            engine_type=self._engine(bot),
            default_engine_types=self._default_engine_types(bot),
        )

    def resolve_legacy_set_scope(
        self,
        *,
        set_id: str,
        actor_id: str,
        owner_id_hint: str | None,
    ) -> LegacySkillSetScope | None:
        """Recover a deprecated wire's omitted Bot without weakening strict reads."""
        scope = self._repository.resolve_legacy_set_scope(set_id=set_id)
        if scope is None:
            return None
        bot = self._bot(
            bot_id=scope.bot_id,
            owner_id=scope.owner_id,
            user_id=actor_id,
        )
        if owner_id_hint is not None and owner_id_hint != scope.owner_id:
            try:
                hinted = self._bot_address_resolver.resolve(
                    bot_id=scope.bot_id, legacy_owner_id=owner_id_hint
                )
            except BotAddressNotFoundError:
                raise SkillSetControlPlaneNotFoundError() from None
            if hinted.bot_pk != bot["id"]:
                raise SkillSetControlPlaneNotFoundError()
        return LegacySkillSetScope(
            owner_id=stable_resource_owner_id(bot),
            bot_id=scope.bot_id,
        )

    def update_set(
        self,
        *,
        bot_id: str,
        owner_id: str,
        user_id: str,
        set_id: str,
        name: str | None,
        description: str | None,
    ) -> dict:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        item = self._repository.update_set(
            bot_id=bot_id,
            owner_id=stable_resource_owner_id(bot),
            set_id=set_id,
            name=name,
            description=description,
            engine_type=self._engine(bot),
            default_engine_types=self._default_engine_types(bot),
        )
        self._audit(
            bot_id=bot_id,
            owner_id=str(bot["owner_id"]),
            actor_id=user_id,
            action="skill_set_update",
        )
        return item

    async def delete_set(
        self, *, bot_id: str, owner_id: str, user_id: str, set_id: str
    ) -> None:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        cli_options = {}
        if self._cli_delivery is not None and self._engine(bot) in ACLI_ENGINES:
            has_clis = bool(self._list_clis(bot=bot, set_id=set_id))
            if has_clis:
                await self._cli_delivery.probe_draft(bot)
            cli_options["cli_online"] = has_clis
        self._repository.delete_set(
            bot_id=bot_id,
            owner_id=stable_resource_owner_id(bot),
            set_id=set_id,
            engine_type=self._engine(bot),
            default_engine_types=self._default_engine_types(bot),
            **cli_options,
        )
        self._audit(
            bot_id=bot_id,
            owner_id=str(bot["owner_id"]),
            actor_id=user_id,
            action="skill_set_delete",
        )

    def list_skills(
        self, *, bot_id: str, owner_id: str, user_id: str, set_id: str
    ) -> list[dict]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        return self._repository.list_skills(
            bot_id=bot_id,
            owner_id=stable_resource_owner_id(bot),
            set_id=set_id,
            engine_type=self._engine(bot),
            default_engine_types=self._default_engine_types(bot),
        )

    def resolve_legacy_skill_id(
        self, *, bot_id: str, owner_id: str, actor_id: str, identifier: str
    ) -> str:
        """Resolve the published batch wire to a durable ``ac_skill.id``.

        The legacy ``POST /api/skillsets/{id}/skills`` endpoint accepted a
        database ID, name, or Git path.  For a market identifier not yet
        persisted it also materialised the Repo Skill before adding the
        membership.  Preserve that adapter-only behaviour here, then hand the
        stable identity to the normal atomic membership command.  Canonical
        requests never call this method and therefore never create assets from
        a name/path.
        """
        bot = self._legacy_bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        try:
            return self._repository.resolve_legacy_skill_id(
                bot_id=bot_id, identifier=identifier
            )
        except SkillSetControlPlaneNotFoundError:
            pass

        owner_id = stable_resource_owner_id(bot)
        legacy = self._legacy_factory.create(
            entity_id=str(bot.get("entity_id") or owner_id),
            bot_id=bot_id,
            engine_type=self._engine(bot),
            entity_type=bot.get("entity_type") or "staff",
        )
        try:
            return legacy.resolve_or_create_legacy_market_skill(
                identifier=identifier, owner_id=owner_id, bot_id=bot_id
            )
        except ValueError as exc:
            raise SkillSetControlPlaneNotFoundError() from exc

    def list_mcps(
        self, *, bot_id: str, owner_id: str, user_id: str, set_id: str
    ) -> list[dict]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        target = self._target_set(bot=bot, bot_id=bot_id, set_id=set_id)
        return list_skill_set_mcp_projection(
            repository=self._repository,
            legacy_factory=self._legacy_factory,
            bot=bot,
            bot_id=bot_id,
            owner_id=stable_resource_owner_id(bot),
            target=target,
            engine_type=self._engine(bot),
            default_engine_types=self._default_engine_types(bot),
        )

    def mcp_install_owner(
        self, *, bot_id: str, entity_id: str | None, actor_id: str,
    ) -> str:
        if not actor_id:
            raise SkillSetAccessDeniedError()
        try:
            bot = self._bot(bot_id=bot_id, owner_id=None, entity_id=entity_id, user_id=actor_id)
        except BotLookupAmbiguousError as exc:
            raise SkillSetControlPlaneNotFoundError() from exc
        return str(bot["owner_id"])

    def list_mcp_permissions(
        self, *, bot_id: str, owner_id: str, user_id: str, set_id: str
    ) -> list[dict]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        target = self._target_set(bot=bot, bot_id=bot_id, set_id=set_id)
        mcps = self._list_mcp_memberships(bot=bot, bot_id=bot_id, target=target)
        return [
            {
                "server_code": item["server_code"],
                **self._mcp_center.check_mcp_permission_detail(
                    str(bot["owner_id"]), str(item["server_code"])
                ),
            }
            for item in mcps
        ]

    def request_mcp_permissions(
        self,
        *,
        bot_id: str,
        owner_id: str,
        user_id: str,
        set_id: str,
        reason: str,
    ) -> list[dict]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        if user_id != str(bot["owner_id"]):
            raise McpOwnerRequiredError()
        target = self._target_set(bot=bot, bot_id=bot_id, set_id=set_id)
        mcps = self._list_mcp_memberships(bot=bot, bot_id=bot_id, target=target)
        return [
            {
                "server_code": item["server_code"],
                **self._mcp_auth.apply_permission(
                    staff_no=str(bot["owner_id"]),
                    service_code=str(item["server_code"]),
                    tool_list=[],
                    is_public=self._is_public_mcp(str(item["server_code"])),
                    reason=reason,
                ),
            }
            for item in mcps
        ]

    def _list_mcp_memberships(
        self, *, bot: dict, bot_id: str, target: dict
    ) -> list[dict]:
        """Read persisted MCP members without expanding Default policy."""
        return self._repository.list_mcps(
            bot_id=bot_id,
            owner_id=stable_resource_owner_id(bot),
            set_id=str(target["id"]),
            engine_type=self._engine(bot),
            default_engine_types=self._default_engine_types(bot),
        )

    async def activate(
        self, *, bot_id: str, owner_id: str, user_id: str, set_id: str
    ) -> dict:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        self._require_set_mcp_permissions(bot_id=bot_id, set_id=set_id, bot=bot)
        cli_options = await self._cli_activation_options(bot, set_id, user_id)
        return await self._mutate(
            bot=bot,
            bot_id=bot_id,
            actor_id=user_id,
            action="skill_set_activate",
            scope_from_result=set_activation_scope,
            mutation=lambda: self._repository.set_skill_set_active(
                bot_id=bot_id,
                owner_id=stable_resource_owner_id(bot),
                set_id=set_id,
                active=True,
                engine_type=self._engine(bot),
                default_engine_types=self._default_engine_types(bot),
                **cli_options,
            ),
        )

    async def deactivate(
        self, *, bot_id: str, owner_id: str, user_id: str, set_id: str
    ) -> dict:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        cli_options = await self._cli_activation_options(bot, set_id, user_id)
        return await self._mutate(
            bot=bot,
            bot_id=bot_id,
            actor_id=user_id,
            action="skill_set_deactivate",
            # Keep MCP configuration on the device when withdrawing callable
            # scope; dependency-free Sets need only the Skill projection.
            scope_from_result=set_deactivation_scope,
            mutation=lambda: self._repository.set_skill_set_active(
                bot_id=bot_id,
                owner_id=stable_resource_owner_id(bot),
                set_id=set_id,
                active=False,
                engine_type=self._engine(bot),
                default_engine_types=self._default_engine_types(bot),
                **cli_options,
            ),
        )

    async def legacy_activate(
        self, *, bot_id: str, owner_id: str, actor_id: str, set_id: str
    ) -> dict:
        """Compatibility command that adds this Set without disabling peers."""
        bot = self._legacy_bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        self._require_set_mcp_permissions(bot_id=bot_id, set_id=set_id, bot=bot)
        cli_options = await self._cli_activation_options(bot, set_id, actor_id)
        return await self._mutate(
            bot=bot,
            bot_id=bot_id,
            actor_id=actor_id,
            action="skill_set_sync",
            scope_from_result=set_activation_scope,
            mutation=lambda: self._repository.set_skill_set_active(
                bot_id=bot_id,
                owner_id=stable_resource_owner_id(bot),
                set_id=set_id,
                active=True,
                engine_type=self._engine(bot),
                default_engine_types=self._default_engine_types(bot),
                **cli_options,
            ),
        )

    def list_resources(self, *, bot_id: str, owner_id: str, user_id: str) -> list[dict]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        owner_id = stable_resource_owner_id(bot)
        return list_skill_set_resources(
            repository=self._repository,
            legacy_factory=self._legacy_factory,
            passport=self._passport,
            bot=bot,
            bot_id=bot_id,
            owner_id=owner_id,
            engine_type=self._engine(bot),
            default_engine_types=self._default_engine_types(bot),
        )

    async def _mutate(
        self,
        *,
        bot: dict,
        bot_id: str,
        actor_id: str,
        action: str,
        mutation,
        runtime_required: bool = True,
        scope: ProjectionScope | None = None,
        scope_from_result: Callable[[DesiredStateMutation], ProjectionScope]
        | None = None,
        skip_projection_when_unchanged: bool = False,
        on_committed: Callable[[DesiredStateMutation], None] | None = None,
        on_projection: Callable[[RuntimeProjectionResult], None] | None = None,
        record_projection_when_unchanged: bool = False,
    ) -> dict:
        """Apply one desired-state mutation and synchronously reconcile runtime.

        ``runtime_required=False`` preserves the legacy inactive draft
        contract: an inactive-set membership change has no runtime projection
        to apply. The mutate-project-compensate orchestration itself is the
        shared :class:`MutationProjectionFlow`.

        Both scope arguments stay optional *here* only because each command
        supplies whichever one it can — every one of the eleven call sites
        below passes exactly one. The flow enforces that; neither is a
        "forgot to say" default.
        """
        async def deliver_clis(result: DesiredStateMutation) -> None:
            if self._cli_delivery is not None and result.cli_actions:
                await self._cli_delivery.committed(bot=bot, actions=result.cli_actions)

        result = await self._flow.apply(
            bot=bot,
            bot_id=bot_id,
            engine_type=self._engine(bot),
            mutation=mutation,
            runtime_required=runtime_required,
            scope=scope,
            scope_from_result=scope_from_result,
            skip_projection_when_unchanged=skip_projection_when_unchanged,
            on_committed=on_committed,
            on_projection=on_projection,
            record_projection_when_unchanged=record_projection_when_unchanged,
            after_commit=deliver_clis if self._cli_delivery is not None else None,
        )
        self._audit(
            bot_id=bot_id,
            owner_id=str(bot["owner_id"]),
            actor_id=actor_id,
            action=action,
        )
        return result

    def _audit(self, *, bot_id: str, owner_id: str, actor_id: str, action: str) -> None:
        self._audit_log_repo.insert(
            {
                "bot_id": bot_id,
                "owner_id": owner_id,
                "operator_id": actor_id,
                "detail": f'{{"action":"{action}"}}',
            }
        )

    def _require_mcp_permission(self, *, owner_id: str, server_code: str) -> None:
        result = self._mcp_center.check_mcp_permission_detail(owner_id, server_code)
        # The catalogue endpoint deliberately reports fail-open during an
        # upstream outage.  Desired-state writes cannot use that advisory
        # answer: an empty access level is its documented outage sentinel, so
        # installing then must fail closed.
        if not bool(result.get("has_permission")) or not result.get("access_level"):
            raise McpPermissionDeniedError()

    def _is_public_mcp(self, server_code: str) -> bool:
        detail = self._mcp_center.get_mcp_detail(server_code)
        return bool(detail and detail.get("accessLevel") == "PUBLIC")

    def _require_set_mcp_permissions(
        self, *, bot_id: str, set_id: str, bot: dict
    ) -> None:
        target = self._target_set(bot=bot, bot_id=bot_id, set_id=set_id)
        if target["is_default"]:
            return
        for mcp in self._list_mcp_memberships(bot=bot, bot_id=bot_id, target=target):
            self._require_mcp_permission(
                owner_id=str(bot["owner_id"]), server_code=str(mcp["server_code"])
            )

    def _platform_default_mcp_codes(self, bot: dict, bot_id: str) -> frozenset[str]:
        return self._platform_default_mcp_policy.server_codes_for(
            {**bot, "bot_id": bot_id}
        )

    @staticmethod
    def _engine(bot: dict) -> str:
        # Deliberately not ``bot_engine_scope.bot_engine_type``. That helper
        # maps a missing engine to ``None`` — "do not filter by engine" — which
        # is right for a listing and wrong here: these are writes, and an
        # unfiltered scope would reach every Set the Bot has across every
        # engine. Widening it is its own change, with its own tests.
        return str(bot["active_engine"])

    @classmethod
    def _default_engine_types(cls, bot: dict) -> tuple[str, ...]:
        """Select Default rows using runtime layout before persisted fallback."""
        return tuple(
            dict.fromkeys((runtime_layout_engine_for_bot(bot), cls._engine(bot)))
        )

    def _target_set(self, *, bot: dict, bot_id: str, set_id: str) -> dict:
        """The addressed Set's item: routes Default-Set opt-out vs membership
        edits, and decides whether the edit must reconcile runtime (an
        inactive ordinary Set is a draft; a Default is always active)."""
        return self._repository.get_set(
            bot_id=bot_id,
            owner_id=stable_resource_owner_id(bot),
            set_id=set_id,
            engine_type=self._engine(bot),
            default_engine_types=self._default_engine_types(bot),
        )
