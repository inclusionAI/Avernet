"""Default no-op provisioning strategy."""
from __future__ import annotations

from typing import Any

from agentclaw.community.core.bot_management.errors import (
    BotCombinationUnsupportedError,
    BotTemplateInvalidError,
)
from agentclaw.community.plugin_api.secret_resolver import SecretResolver
from agentclaw.community.core.workspace.runtime_identity import is_openclaw_profile

from .provisioning import (
    BotCreateTemplateValidationMode,
    BotProvisioningContext,
    EngineProvisioningStrategy,
    PreparedBotCreate,
)


class DefaultProvisioningStrategy(EngineProvisioningStrategy):
    """No-op strategy for engines without special provisioning rules."""

    def __init__(self, engine_type: str = "default") -> None:
        self._engine_type = engine_type

    @property
    def engine_type(self) -> str:
        return self._engine_type

    def prepare_create(
        self,
        *,
        engine_type: str,
        engine_properties: dict[str, Any],
        bot_type: str,
        deployment_mode: str,
        space_kind: str,
        template_validation_mode: BotCreateTemplateValidationMode = (
            BotCreateTemplateValidationMode.LEGACY
        ),
    ) -> PreparedBotCreate:
        """Reject create-time engine properties this engine does not own.

        Except for registered OpenClaw profiles with an empty configuration,
        a ``template_config`` key (v3 public contract) or ``template`` key
        (legacy normalization) means application-coding intent; the
        combination error keeps the historical 409 mapping for both shapes
        instead of turning it into a 422.
        Gates replicate the deleted ``prepare_bot_create`` ladder exactly:
        error messages name the *requested* engine (the shared fallback
        instance's own ``engine_type`` would say "default"), and the cloud-only
        check still answers before the engine check.
        """
        if not engine_properties:
            return PreparedBotCreate()
        profile = engine_properties.get("template_type")
        if is_openclaw_profile(engine_type, profile):
            if deployment_mode != "cloud" or bot_type != "personal":
                raise BotCombinationUnsupportedError("OpenClaw profiles require a personal cloud bot")
            if engine_properties != {"template_type": profile, "template_config": {}}:
                raise BotTemplateInvalidError("OpenClaw profile configuration is server-managed")
            # ac_bots.template_type survives authorization and restart. Do not
            # materialize a client-editable template or pin an image in the Bot.
            return PreparedBotCreate(template_type=profile)
        if "template" in engine_properties or "template_config" in engine_properties:
            # Historical gate order: a local deployment reports "cloud-only"
            # before the engine gate gets to answer.
            if deployment_mode != "cloud":
                raise BotCombinationUnsupportedError(
                    "application coding is cloud-only"
                )
            # claude_code resolves to the Aicoding strategy, so any engine
            # reaching this default-managed branch fails the engine gate.
            raise BotCombinationUnsupportedError(
                f"application coding does not support engine: {engine_type}"
            )
        raise BotTemplateInvalidError(
            "engine {} does not support engine_properties: {}".format(
                engine_type, sorted(engine_properties)
            )
        )

    def resolve_bot_engine(self, bot: dict[str, object]) -> str | None:
        engine = bot.get("active_engine")
        return engine if isinstance(engine, str) else None

    def build_extra_envs(self, ctx: BotProvisioningContext) -> dict[str, str] | None:
        return None

    def build_extra_properties(
        self,
        ctx: BotProvisioningContext,
        *,
        secret_resolver: SecretResolver | None = None,
        theta_master_key_secret: str = "",
    ) -> dict[str, object] | None:
        if is_openclaw_profile(ctx.active_engine, ctx.template_type):
            return {"openclaw_profile": ctx.template_type}
        return None

    def should_encrypt_template_token(self, ctx: BotProvisioningContext) -> bool:
        return False

    def extract_runtime_token(self, ctx: BotProvisioningContext) -> str | None:
        return None

    def requires_caller_chat_instance(self, ctx: BotProvisioningContext) -> bool:
        """Teclaw isolates callers within its published service runtime."""
        return self.engine_type != "teclaw"

    def uses_adapter_chat_session_lifecycle(self, ctx: BotProvisioningContext) -> bool:
        return True

    def build_local_chat_session_key(
        self, ctx: BotProvisioningContext, *, user_id: str
    ) -> str:
        raise NotImplementedError(
            f"engine {ctx.active_engine or self.engine_type} uses adapter chat session lifecycle"
        )

    def apply_restart_extra_configs(
        self,
        ctx: BotProvisioningContext,
        extra_configs: dict[str, object] | None,
        *,
        template_service: object,
    ) -> None:
        return None

    def refresh_restart_authorization(
        self,
        ctx: BotProvisioningContext,
        bot: dict[str, object],
        extra_configs: dict[str, object] | None,
        *,
        mcp_sync: object = None,
        skill_set_factory: object = None,
        runtime_reconciler: object = None,
        template_service: object = None,
    ) -> bool:
        return False

    def on_bot_created(self, ctx: BotProvisioningContext) -> None:
        return None

    def on_template_updated(
        self, ctx: BotProvisioningContext, *, token_changed: bool
    ) -> None:
        return None
