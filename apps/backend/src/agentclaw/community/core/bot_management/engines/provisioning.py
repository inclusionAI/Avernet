"""Engine provisioning extension point.

This module keeps bot/device/template services engine-agnostic.  Public
services ask a strategy what should be provisioned; concrete engines own their
special template/env/token rules in their own strategy modules.

It also carries the create-time prevalidation contract shared by the create
flow and the strategies: :class:`PreparedBotCreate` and the neutral template
sanitation helpers.  Strategies must not import ``create_flow`` (that would
cycle), so everything both sides need lives here.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from functools import wraps
from typing import Any, Callable, Dict, Iterator, Optional

from agentclaw.community.core.bot_management.errors import BotTemplateInvalidError
from agentclaw.community.core.workspace.runtime_identity import ENGINE_FORM_KEY
from agentclaw.community.plugin_api.secret_resolver import SecretResolver

from .restart_contract import PublishedRestartServices, RestartAdmission

# Public template input must not set platform-owned identity or lifecycle data.
# ``engine_form`` is the server-managed form marker written only by creation
# normalization (legacy ``aicoding`` engine folded into ``claude_code``).
TEMPLATE_SERVER_RESERVED_FIELDS = frozenset(
    {
        "workspace_id",
        "template_uid",
        "bot_id",
        "workspace_status",
        "workspace_state",
        "start_status",
        ENGINE_FORM_KEY,
    }
)


@dataclass(frozen=True)
class PreparedBotCreate:
    """Sanitized creation attributes plus required platform capabilities.

    ``template_type`` / ``template_config`` are the Core-internal compatibility
    contract consumed by ``BotService.create_bot``; strategies translate their
    engine-owned properties into it.
    """

    template_type: Optional[str] = None
    template_config: Optional[Dict[str, Any]] = None
    requires_workspace_hosting: bool = False


class BotCreateTemplateValidationMode(StrEnum):
    """Template validation contract selected by the caller's API surface.

    ``PUBLIC`` keeps the strict ownership rules of the OpenAPI contract;
    ``LEGACY`` (the default for internal callers) accepts established internal
    template snapshots that may contain platform-managed fields such as
    ``template_uid``.
    """

    LEGACY = "legacy"
    PUBLIC = "public"


def to_internal_template_config(
    value: Dict[str, Any] | None,
    *,
    reject_server_managed_fields: bool = True,
) -> Dict[str, Any] | None:
    """Validate public ownership rules and detach caller-owned input.

    The default keeps this helper's public-input behavior. Legacy internal
    callers use the explicit opt-out because their template config is an
    established internal snapshot that may contain platform-managed fields.
    """
    if value is None:
        return None
    if reject_server_managed_fields:
        reserved = sorted(TEMPLATE_SERVER_RESERVED_FIELDS.intersection(value))
        if reserved:
            raise BotTemplateInvalidError(
                f"template_config contains server-managed fields: {reserved}"
            )
    return deepcopy(value)


class HostedWorkspaceNotEligibleError(Exception):
    """Engine signals a bot is not eligible for a hosted workspace.

    Engine-agnostic by definition (the default engine raises it on any ensure ask
    since it owns no hosted-workspace story). BotService translates it to its own
    ``BotServiceError`` so the layering stays: engines never raise service errors.
    """


class HostedWorkspaceProvisioningError(Exception):
    """Engine signals a needed hosted-workspace create yielded no id.

    Stepping into the provision path signals this distinct from a raised
    underlying API error (which propagates untouched), so BotService can keep the
    historical rollback + "returned no id" error wording.
    """


def hosted_workspace_not_eligible_error(ctx: "BotProvisioningContext") -> HostedWorkspaceNotEligibleError:
    return HostedWorkspaceNotEligibleError(
        f"Bot {ctx.bot_id} 未开启 workspace 托管能力，无法创建托管工作空间"
        f"（template_type={ctx.template_type}, active_engine={ctx.active_engine or None}）"
    )


@dataclass(frozen=True)
class BotProvisioningContext:
    """Common inputs used by engine provisioning strategies.

    ``bot_id`` / ``owner_id`` / ``bot_type`` are required ``str`` (no defaults)
    so call sites must pass them explicitly — safer than silent empty defaults.
    Pass ``""`` at legacy sites that genuinely lack the value (e.g. TemplateService
    only knows ``template_type``).

    ``active_engine`` is ``Optional[str]`` because it is not always resolvable at
    legacy call sites; ``resolve_for_context`` falls back to ``template_type`` /
    default when it is ``None``.

    ``template_type`` / ``template_config`` are legitimately ``Optional``:
    only template-backed coding engines (``aicoding`` / ``claude_code``) need
    them.  For engines without a coding template they stay ``None`` and are
    intentionally not provisioned.
    """

    bot_id: str
    owner_id: str
    bot_type: str
    active_engine: Optional[str] = None
    # ``None`` for non-template engines (openclaw / teclaw / hermes / ...).
    # Coding engines set this to ``applicationCoding`` / ``personalCoding``.
    template_type: Optional[str] = None
    # ``None`` together with ``template_type`` for non-template engines.
    # Coding engines read overrides (model / runtime / token / repos /
    # devflow) from here.
    template_config: Optional[Dict[str, Any]] = None


class EngineProvisioningStrategy(ABC):
    """Per-engine provisioning hooks used by public services.

    Concrete engines subclass this ABC instead of an ad-hoc Protocol so missing
    hooks are caught at import time and the contract is explicit (no duck-typing
    benefit here since we always own the implementations).
    """

    @property
    @abstractmethod
    def engine_type(self) -> str:
        """Stable identifier this strategy is registered under."""

    @abstractmethod
    def prepare_create(
        self,
        *,
        engine_type: str,
        engine_properties: Dict[str, Any],
        bot_type: str,
        deployment_mode: str,
        space_kind: str,
        template_validation_mode: BotCreateTemplateValidationMode = (
            BotCreateTemplateValidationMode.LEGACY
        ),
    ) -> PreparedBotCreate:
        """Validate engine-owned create input before side effects.

        ``engine_type`` is the engine the request asked for. It equals this
        instance's registration key, except for the shared default fallback
        instance, which serves *every* unregistered engine — so error messages
        must name this parameter's value, never ``self.engine_type``.

        ``engine_properties`` is the opaque bag routed by engine type; only this
        strategy may interpret its keys. Called before Passport apply and any
        persistence, so every violation must raise, never silently drop input.

        ``{"template_config": None}`` is a Core-only legacy compatibility shape (the
        public schema requires a non-empty object): the key's *presence* carries
        the application-coding intent when a legacy caller omitted the config.

        ``template_validation_mode`` carries the caller's surface: public
        inputs get full ownership validation, legacy internal snapshots stay
        accepted verbatim.
        """

    @abstractmethod
    def resolve_bot_engine(self, bot: Dict[str, Any]) -> str | None:
        """Resolve the effective runtime engine for a bot record."""

    @abstractmethod
    def build_extra_envs(self, ctx: BotProvisioningContext) -> Dict[str, str] | None:
        """Return extra env vars to inject into the runtime container."""

    @abstractmethod
    def build_extra_properties(
        self,
        ctx: BotProvisioningContext,
        *,
        secret_resolver: SecretResolver | None = None,
        theta_master_key_secret: str = "",
    ) -> dict[str, Any] | None:
        """Resolve engine-owned template fields into a generic runtime envelope."""

    @abstractmethod
    def should_encrypt_template_token(self, ctx: BotProvisioningContext) -> bool:
        """Whether ``template_config['token']`` should be encrypted before persist."""

    @abstractmethod
    def extract_runtime_token(self, ctx: BotProvisioningContext) -> str | None:
        """Return the token value that should be forwarded to container init."""

    def requires_caller_chat_instance(self, ctx: BotProvisioningContext) -> bool:
        """Whether Caller chat allocates an independent runtime before sessions."""
        return True

    @abstractmethod
    def uses_adapter_chat_session_lifecycle(self, ctx: BotProvisioningContext) -> bool:
        """Whether ExpertChat should manage chat sessions through Adapter APIs.

        ``True`` preserves the legacy OpenClaw adapter lifecycle: create, pre-check,
        and delete call ``/api/sessions`` on the device adapter. Engines that create
        sessions lazily through their relay/runtime should return ``False`` so
        ExpertChat only keeps its local session key.
        """

    @abstractmethod
    def build_local_chat_session_key(
        self, ctx: BotProvisioningContext, *, user_id: str
    ) -> str:
        """Build the local session key for relay-managed chat sessions.

        Only strategies with ``uses_adapter_chat_session_lifecycle(ctx) == False``
        should be asked to construct this key. The concrete engine strategy owns
        the wire format instead of ExpertChat branching on engine literals.
        Versioned service-bot formats are documented in
        ``apps/backend/specs/2026-08-10-expert-chat-service-bot-session-keys/spec.md``.
        """

    def prepare_recycle(self, ctx: BotProvisioningContext, **kwargs):
        """Default engines have no backup policy, probe, helper or configuration read."""
        return None

    def should_async_recycle(self, ctx: BotProvisioningContext, **kwargs) -> bool:
        """Return whether recycle needs the durable backup/release worker."""
        return False

    def assert_lifecycle_mutable(self, ctx: BotProvisioningContext, bot: dict) -> None:
        """Personal Bots honor the same in-flight recycle operation across engines."""
        if ctx.bot_type != "personal":
            return
        from .restart_contract import assert_not_recycling
        assert_not_recycling(bot)

    def assert_no_inflight_restart(
        self,
        ctx: BotProvisioningContext,
        bot: dict,
        *,
        task_queue: Any = None,
    ) -> None:
        """Engine-owned check: raise DeviceRestartDeferred if an async restart is in flight."""

    def execute_resource_release(self, ctx, bot, release, *, lifecycle):
        if ctx.bot_type not in {"personal", "service"}:
            return release()
        from agentclaw.community.core.bot_management.engines.restart_contract import assert_not_recycling
        from agentclaw.community.utils.env_utils import get_current_env
        from agentclaw.community.core.bot_management.services.bot_service import (
            BotInvalidLifecycleStateError,
        )

        assert_not_recycling(bot)
        entity = bot.get("entity_id")
        if not entity:
            return release()
        key = (get_current_env(), entity, ctx.bot_id, ctx.owner_id)
        if held_resource_lock.get() == key:
            return release()
        lock = lifecycle._try_acquire_restart_lock(*key)
        if lock is None:
            raise BotInvalidLifecycleStateError(
                bot_id=ctx.bot_id, current_status="BUSY"
            )
        reset_handle = held_resource_lock.set(key)
        try:
            assert_not_recycling(
                lifecycle._repository.get_by_id_and_owner(ctx.bot_id, ctx.owner_id)
                or bot
            )
            return release()
        finally:
            held_resource_lock.reset(reset_handle)
            lifecycle._restart_lock_repo.release(*key[:3], lock.lock_token)

    def prepare_restart(
        self, ctx: BotProvisioningContext, **kwargs
    ) -> Optional[Callable[[], None]]:
        """Engine precondition before the caller's restart lock.

        Returns an optional verifier the caller runs immediately AFTER its
        original lock acquisition. The strategy never sees or owns the lock:
        acquire/release/hand-off stay with the caller, exactly as before.
        Default is a no-op — no probing, no waiting, no verifier.
        """
        return None

    async def prepare_restart_async(self, ctx: BotProvisioningContext, **kwargs):
        """Async consumers use the same precondition; default performs no I/O."""
        return self.prepare_restart(ctx, **kwargs)

    async def execute_restart(self, ctx: BotProvisioningContext, restart, *, services=None, **kwargs):
        """Default: inline lifecycle/result. Engines may return durable acceptance.

        services supplies persistence and read collaborators; it is not passed
        through to the original synchronous lifecycle callback.
        """
        return restart(**kwargs)

    @contextmanager
    def published_restart_scope(
        self, ctx: BotProvisioningContext, *, services: PublishedRestartServices,
        publish_id: int, stage: str, binding_id: int, source_status: str,
        operation_id: str | None = None,
    ) -> Iterator[dict]:
        """Keep shared orchestration in place; engines own entry/exit policy.

        Yield an empty result to proceed, or a populated result to return before
        executing the workflow. If a policy consumes a workflow exception, it
        must populate that same result after any required persistence succeeds.
        The default performs no I/O and never suppresses exceptions.
        """
        yield {}

    def project_status_ext(
        self, *, ext: dict, response_ext: dict, published: bool = False,
        progress=None, public: bool = False,
    ) -> dict:
        """Project safe engine-owned fields into a response extension envelope.

        The caller supplies existing response fields; implementations preserve
        them and own their namespace. The default adds no fields or I/O.
        """
        return dict(response_ext)

    def published_restart_result(self, *, record):
        """Optionally answer progress before a provider workflow can be queried."""
        return None

    def observe_published_restart(self, *, record, progress, mutate_ext):
        """Persist engine-owned operation progress; default has no I/O."""

    def accept_published_restart(self, ctx, *, services, publish_id, stage) -> RestartAdmission:
        """Admit an engine-owned operation; the default changes nothing."""
        return RestartAdmission()

    async def acquire_restart_workflow(self, ctx, op, issue, *, runner):
        """Keep the runner's exact operation identity and crash/adoption contract."""
        return await runner.acquire_workflow(op, issue)

    @abstractmethod
    def apply_restart_extra_configs(
        self,
        ctx: BotProvisioningContext,
        extra_configs: Dict[str, Any] | None,
        *,
        template_service: Any,
    ) -> None:
        """Apply engine-owned values from the restart extension envelope.

        Concrete engines own their keys, validation, and side effects.
        Unsupported engines should no-op so the core restart path remains
        engine-agnostic and backward compatible.
        """

    def restart_config_error_is_fatal(self, error: Exception) -> bool:
        """Declare mandatory write refusals without changing legacy optional inputs."""
        return False

    @abstractmethod
    def refresh_restart_authorization(
        self,
        ctx: BotProvisioningContext,
        bot: Dict[str, Any],
        extra_configs: Dict[str, Any] | None,
        *,
        mcp_sync: Any = None,
        skill_set_factory: Any = None,
        runtime_reconciler: Any = None,
        template_service: Any = None,
    ) -> bool:
        """Optionally refresh engine-owned restart authorization/runtime state.

        Engines own their opt-in keys and side effects. Implementations must be
        best-effort: failures should be logged/swallowed so restart success is
        not blocked. ``template_service`` is optional and lets strategies consume
        persisted, engine-owned restart intents after async lifecycle events.
        Return value only records whether the engine opted in.
        """

    @abstractmethod
    def on_bot_created(self, ctx: BotProvisioningContext) -> None:
        """Post-create hook. Default strategies should no-op."""

    @abstractmethod
    def on_template_updated(
        self, ctx: BotProvisioningContext, *, token_changed: bool
    ) -> None:
        """Post-template-update hook. Default strategies should no-op."""
        """Post-template-update hook. Default strategies should no-op."""

    # ── Hosted workspace ─────────────────────────────────────────────
    # Concrete coding engines override these via their hosted-workspace mixin;
    # the default no-op / not-eligible keeps public services from
    # ``getattr``-probing whether a strategy supports hosting — they call
    # directly and the default engine signals "not eligible" / "no
    # provision".  Non-coding engines thus never see a hosted-workspace
    # concept beyond these neutral base hooks.

    def provision_hosted_workspace(
        self,
        ctx: "BotProvisioningContext",
        *,
        bot_name: str,
        workspace_hosting_provider: Any,
    ) -> Optional[str]:
        """Create-time hosted-workspace provisioning hook.

        Default engines own no hosted workspace, so this no-ops (returns
        ``None``); coding engines override to return a workspace id.
        """
        return None

    def ensure_hosted_workspace(
        self,
        ctx: "BotProvisioningContext",
        *,
        bot_name: str,
        template_config: Any,
        template_service: Any,
        workspace_hosting_provider: Any,
    ) -> Optional[str]:
        """Idempotent hosted-workspace provisioning used by the ensure endpoint.

        Default engines raise ``HostedWorkspaceNotEligibleError`` so the
        service layer translates it uniformly (coding engines override).
        """
        raise hosted_workspace_not_eligible_error(ctx)


held_resource_lock: ContextVar[tuple | None] = ContextVar(
    "held_resource_lock", default=None
)


def serialize_resource_release(method):
    @wraps(method)
    def guarded(self, bot_id, user_id, *args, **kwargs):
        from agentclaw.community.core.bot_management.engines.registry import (
            resolve_restart_strategy,
        )

        bot = self._repository.get_by_id_and_owner(bot_id, user_id)
        if not bot:
            return method(self, bot_id, user_id, *args, **kwargs)
        ctx, strategy = resolve_restart_strategy(bot)
        return strategy.execute_resource_release(
            ctx,
            bot,
            lambda: method(self, bot_id, user_id, *args, **kwargs),
            lifecycle=self,
        )

    return guarded
