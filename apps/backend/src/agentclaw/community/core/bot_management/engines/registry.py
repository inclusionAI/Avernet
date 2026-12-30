"""Composition root for engine provisioning strategies."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Protocol, TYPE_CHECKING

from .aicoding.strategy import (
    AICODING_ENGINE_TYPE,
    CLAUDE_CODE_ENGINE_TYPE,
    AicodingBaasEngineBucketResolver,
    AicodingProvisioningStrategy,
    CODING_TEMPLATE_TYPES,
)
from .aicoding.cli_defaults import AicodingCliDefaultsResolver
from .aicoding.mcp_defaults import AicodingMcpDefaultsResolver
from .aicoding.default_skill_set_selection import AicodingDefaultSkillSetSelectionResolver
from .default import DefaultProvisioningStrategy
from agentclaw.community.core.workspace.runtime_identity import is_openclaw_profile
from .provisioning import BotProvisioningContext, EngineProvisioningStrategy
from agentclaw.community.core.skill_center.policies.default_skill_set_selection import (
    DefaultSkillSetSelectionPolicy,
    DefaultSkillSetSelectionResolver,
)

from agentclaw.community.log import get_logger


if TYPE_CHECKING:
    # Neutral contract only — never import core/devices here (the engine
    # composition root must not reverse-couple into device internals).
    from agentclaw.community.plugin_api.secret_resolver import SecretResolver
    from agentclaw.community.core.common_config.common_config_service_protocol import (
        CommonConfigServiceProtocol,
    )

logger = get_logger()


class BaasEngineBucketResolver(Protocol):
    """Resolver that may map an engine context to a BaaS engine bucket.

    Return ``None`` when the resolver does not own the input.  The routing
    registry continues with the next resolver and eventually falls back to the
    normalized engine type.  ``template_config`` is optional: call sites that
    hold the bot's template snapshot pass it so the resolver can read the
    server-managed ``engine_form`` marker.
    """

    def resolve_baas_engine_bucket(
        self,
        *,
        normalized_engine_type: str,
        template_type: str | None,
        template_config: Mapping[str, Any] | None = None,
    ) -> str | None:
        """Return a bucket override, or ``None`` when not applicable."""


class BaasEngineBucketResolverRegistry:
    """Registry for engine-contributed BaaS bucket resolvers."""

    def __init__(self) -> None:
        self._resolvers: list[BaasEngineBucketResolver] = []

    def register(self, resolver: BaasEngineBucketResolver) -> None:
        self._resolvers.append(resolver)

    def resolve(
        self,
        *,
        engine_type: str | None,
        template_type: str | None,
        template_config: Mapping[str, Any] | None = None,
    ) -> str:
        normalized_engine = normalize_engine_type(engine_type)
        if template_type and is_openclaw_profile(normalized_engine, template_type):
            return template_type
        for resolver in self._resolvers:
            engine_bucket = resolver.resolve_baas_engine_bucket(
                normalized_engine_type=normalized_engine,
                template_type=template_type,
                template_config=template_config,
            )
            if engine_bucket is not None:
                return engine_bucket
        return normalized_engine


class DefaultCapabilitiesEngineBucketResolver(Protocol):
    """Resolver that may map an engine context to a default-capabilities bucket."""

    def resolve_default_capabilities_engine_bucket(
        self,
        *,
        normalized_engine_type: str,
        template_type: str | None,
        template_config: Mapping[str, Any] | None = None,
    ) -> str | None:
        """Return a bucket override, or ``None`` when not applicable."""


class DefaultCapabilitiesEngineBucketResolverRegistry:
    """Registry for engine-contributed default MCP/CLI bucket resolvers."""

    def __init__(self) -> None:
        self._resolvers: list[DefaultCapabilitiesEngineBucketResolver] = []

    def register(self, resolver: DefaultCapabilitiesEngineBucketResolver) -> None:
        self._resolvers.append(resolver)

    def resolve(
        self,
        *,
        engine_type: str | None,
        template_type: str | None,
        template_config: Mapping[str, Any] | None = None,
    ) -> str:
        normalized_engine = normalize_engine_type(engine_type)
        for resolver in self._resolvers:
            engine_bucket = resolver.resolve_default_capabilities_engine_bucket(
                normalized_engine_type=normalized_engine,
                template_type=template_type,
                template_config=template_config,
            )
            if engine_bucket is not None:
                return engine_bucket
        return normalized_engine


class DefaultItemsResolver(Protocol):
    """Bucket-specific hook for deriving effective default capability configs."""

    def resolve(
        self,
        default_items: list[dict],
        ext_info: dict | None = None,
    ) -> list[dict]:
        """Return effective default capability configs for one engine bucket."""


class DefaultItemsResolverRegistry:
    """Registry for engine-contributed default capability resolvers."""

    def __init__(self, capability_name: str) -> None:
        self._capability_name = capability_name
        self._resolvers: dict[str, DefaultItemsResolver] = {}

    def register(self, engine_bucket: str, resolver: DefaultItemsResolver) -> None:
        if engine_bucket in self._resolvers:
            raise ValueError(
                f"{self._capability_name} defaults resolver already registered: "
                f"{engine_bucket}"
            )
        self._resolvers[engine_bucket] = resolver

    def resolve(self, engine_bucket: str) -> DefaultItemsResolver | None:
        return self._resolvers.get(engine_bucket)


class CliDefaultsResolverRegistry(DefaultItemsResolverRegistry):
    """Registry for engine-contributed CLI default resolvers."""

    def __init__(self) -> None:
        super().__init__("CLI")


class McpDefaultsResolverRegistry(DefaultItemsResolverRegistry):
    """Registry for engine-contributed MCP default resolvers."""

    def __init__(self) -> None:
        super().__init__("MCP")




class DefaultSkillSetSelectionResolverRegistry:
    """Registry for engine-contributed default SkillSet selection resolvers."""

    def __init__(self) -> None:
        self._resolvers: list[DefaultSkillSetSelectionResolver] = []

    def register(self, resolver: DefaultSkillSetSelectionResolver) -> None:
        self._resolvers.append(resolver)

    def build_policy(self) -> DefaultSkillSetSelectionPolicy:
        return DefaultSkillSetSelectionPolicy(self._resolvers)


class EngineProvisioningRegistry:
    def __init__(self) -> None:
        self._strategies: dict[str, EngineProvisioningStrategy] = {}
        self._default = DefaultProvisioningStrategy()

    def register(self, strategy: EngineProvisioningStrategy) -> None:
        engine_type = strategy.engine_type
        if engine_type in self._strategies:
            # Guard against accidental double registration which would silently
            # overwrite a previously installed strategy.
            raise ValueError(
                f"engine provisioning strategy already registered: {engine_type}"
            )
        self._strategies[engine_type] = strategy

    def resolve(self, engine_type: str) -> EngineProvisioningStrategy:
        """Resolve the strategy for a known engine type.

        Unknown engine types fall back to the default no-op strategy.  Call
        sites that may not have ``active_engine`` at all (legacy / partial
        metadata) should use ``resolve_for_context`` instead of passing a
        sentinel here.
        """
        return self._strategies.get(engine_type, self._default)

    def resolve_bot_engine(self, bot: dict[str, Any]) -> str | None:
        """Resolve the effective runtime engine for a bot record."""
        active_engine = bot.get("active_engine")
        strategy = self.resolve(normalize_engine_type(active_engine, default=""))
        return strategy.resolve_bot_engine(bot)

    def resolve_for_context(
        self, ctx: BotProvisioningContext
    ) -> EngineProvisioningStrategy:
        """Resolve a strategy for legacy call sites with partial metadata.

        Prefer ``active_engine``.  If older call sites only pass
        ``template_type``, route known legacy coding templates to the coding
        strategy so historical TemplateService signatures keep working while
        keeping the rule in one place.  Template-factory templates should be
        detected from active_engine + template_config at the strategy layer; do
        not infer them here from template keys or engine_config lists.  An
        explicit (non-empty) engine always wins over a coding ``template_type``,
        so dirty data such as ``openclaw`` + ``personalCoding`` does not
        accidentally get AICoding provisioning.
        """
        if ctx.active_engine:
            return self.resolve(ctx.active_engine)
        if ctx.template_type in CODING_TEMPLATE_TYPES:
            return self.resolve(AICODING_ENGINE_TYPE)
        return self._default


_restart_common_config_provider: Callable[[], CommonConfigServiceProtocol] | None = None


def configure_restart_common_config(
    provider: Callable[[], CommonConfigServiceProtocol],
) -> None:
    """Supply the process-wide strategies' lazy dependency during DI bootstrap.

    Registration does not query configuration or replace strategy instances.
    The DI module captures its injector; core never locates a global container.
    """
    global _restart_common_config_provider
    _restart_common_config_provider = provider


def _restart_common_config() -> CommonConfigServiceProtocol:
    if _restart_common_config_provider is None:
        raise RuntimeError("Coding restart common configuration is not wired")
    return _restart_common_config_provider()


def _build_default_registry() -> EngineProvisioningRegistry:
    """Assemble the process-wide strategy registry with all known engines.

    Pure and side-effect free: it only instantiates lightweight strategy
    objects.  Built eagerly at import so the single-instance contract is
    obvious and no lazy double-checked-locking is needed.
    """
    registry = EngineProvisioningRegistry()
    registry.register(AicodingProvisioningStrategy(
        AICODING_ENGINE_TYPE, common_config_provider=_restart_common_config))
    registry.register(AicodingProvisioningStrategy(
        CLAUDE_CODE_ENGINE_TYPE, common_config_provider=_restart_common_config))
    for engine_type in ("openclaw", "teclaw", "hermes"):
        registry.register(DefaultProvisioningStrategy(engine_type))
    return registry


# Eager module-level singleton: built exactly once at import.  The registry is
# bootstrap state (a fixed set of strategies), so there is no need for lazy DCL.
_REGISTRY: EngineProvisioningRegistry = _build_default_registry()


def get_engine_provisioning_registry() -> EngineProvisioningRegistry:
    """Return the process-wide strategy registry."""
    return _REGISTRY


def resolve_bot_engine(bot: dict[str, Any]) -> str | None:
    """Resolve the effective runtime engine for a bot record."""
    return get_engine_provisioning_registry().resolve_bot_engine(bot)


def _build_default_baas_engine_bucket_resolver_registry() -> (
    BaasEngineBucketResolverRegistry
):
    """Assemble the process-wide BaaS bucket resolver registry."""
    registry = BaasEngineBucketResolverRegistry()
    registry.register(AicodingBaasEngineBucketResolver())
    return registry


_BAAS_ENGINE_BUCKET_RESOLVER_REGISTRY: BaasEngineBucketResolverRegistry = (
    _build_default_baas_engine_bucket_resolver_registry()
)


def get_baas_engine_bucket_resolver_registry() -> BaasEngineBucketResolverRegistry:
    """Return the process-wide BaaS bucket resolver registry."""
    return _BAAS_ENGINE_BUCKET_RESOLVER_REGISTRY


def normalize_engine_type(engine_type: str | None, *, default: str = "openclaw") -> str:
    """Normalize public engine spelling to the registry key form."""
    return (engine_type or default).strip().lower().replace("-", "_")


def resolve_baas_engine_bucket(
    *,
    engine_type: str | None,
    template_type: str | None,
    template_config: Mapping[str, Any] | None = None,
) -> str:
    """Resolve the engine bucket used by BaaS template/rollout routing.

    This public entrypoint delegates to the bucket resolver registry. Concrete
    engine-specific overrides are contributed by registered resolvers; unclaimed
    inputs fall back to the normalized engine type. ``template_config``, when
    the caller holds it, carries the server-managed ``engine_form`` marker so
    resolvers can route form-marked ``claude_code`` bots to their runtime
    bucket.
    """
    return get_baas_engine_bucket_resolver_registry().resolve(
        engine_type=engine_type,
        template_type=template_type,
        template_config=template_config,
    )


def _build_default_capabilities_engine_bucket_resolver_registry() -> (
    DefaultCapabilitiesEngineBucketResolverRegistry
):
    """Assemble the process-wide default MCP/CLI bucket resolver registry."""
    registry = DefaultCapabilitiesEngineBucketResolverRegistry()
    registry.register(AicodingBaasEngineBucketResolver())
    return registry


_DEFAULT_CAPABILITIES_ENGINE_BUCKET_RESOLVER_REGISTRY = (
    _build_default_capabilities_engine_bucket_resolver_registry()
)


def get_default_capabilities_engine_bucket_resolver_registry() -> (
    DefaultCapabilitiesEngineBucketResolverRegistry
):
    """Return the process-wide default-capabilities bucket resolver registry."""
    return _DEFAULT_CAPABILITIES_ENGINE_BUCKET_RESOLVER_REGISTRY


def resolve_default_capabilities_engine_bucket(
    *,
    engine_type: str | None,
    template_type: str | None,
    template_config: Mapping[str, Any] | None = None,
) -> str:
    """Resolve the engine bucket used by default MCP/CLI capability routing."""
    return get_default_capabilities_engine_bucket_resolver_registry().resolve(
        engine_type=engine_type,
        template_type=template_type,
        template_config=template_config,
    )




def _build_default_skill_set_selection_resolver_registry() -> (
    DefaultSkillSetSelectionResolverRegistry
):
    """Assemble the process-wide default SkillSet selection resolver registry."""
    registry = DefaultSkillSetSelectionResolverRegistry()
    registry.register(AicodingDefaultSkillSetSelectionResolver())
    return registry


_DEFAULT_SKILL_SET_SELECTION_RESOLVER_REGISTRY = (
    _build_default_skill_set_selection_resolver_registry()
)


def get_default_skill_set_selection_policy() -> DefaultSkillSetSelectionPolicy:
    """Return the process-wide default SkillSet selection policy."""
    return _DEFAULT_SKILL_SET_SELECTION_RESOLVER_REGISTRY.build_policy()


def _build_mcp_defaults_resolver_registry() -> McpDefaultsResolverRegistry:
    """Assemble the process-wide MCP defaults resolver registry."""
    registry = McpDefaultsResolverRegistry()
    registry.register(AICODING_ENGINE_TYPE, AicodingMcpDefaultsResolver())
    return registry


_MCP_DEFAULTS_RESOLVER_REGISTRY = _build_mcp_defaults_resolver_registry()


def get_mcp_defaults_resolver_registry() -> McpDefaultsResolverRegistry:
    """Return the process-wide MCP defaults resolver registry."""
    return _MCP_DEFAULTS_RESOLVER_REGISTRY


def _build_cli_defaults_resolver_registry() -> CliDefaultsResolverRegistry:
    """Assemble the process-wide CLI defaults resolver registry."""
    registry = CliDefaultsResolverRegistry()
    registry.register(AICODING_ENGINE_TYPE, AicodingCliDefaultsResolver())
    return registry


_CLI_DEFAULTS_RESOLVER_REGISTRY = _build_cli_defaults_resolver_registry()


def get_cli_defaults_resolver_registry() -> CliDefaultsResolverRegistry:
    """Return the process-wide CLI defaults resolver registry."""
    return _CLI_DEFAULTS_RESOLVER_REGISTRY


def resolve_provisioning(
    *,
    bot_id: str,
    owner_id: str,
    bot_type: str,
    active_engine: str | None = None,
    template_type: str | None = None,
    template_config: dict[str, Any] | None = None,
) -> tuple[BotProvisioningContext, EngineProvisioningStrategy]:
    """Build the provisioning context and resolve the engine strategy.

    Single entry point so ``BotProvisioningContext`` construction + strategy
    resolution live in one place.  Every service call site (BotService,
    BaasDeviceService, TemplateService, utils) goes through here instead of
    repeating ``BotProvisioningContext(...)`` + ``resolve_for_context(...)``.

    Returns the built context together with the resolved strategy so the caller
    can invoke the specific hook it needs (``build_extra_envs`` /
    ``extract_runtime_token`` / ``should_encrypt_template_token``).
    """
    ctx = BotProvisioningContext(
        bot_id=bot_id,
        owner_id=owner_id,
        bot_type=bot_type,
        active_engine=active_engine,
        template_type=template_type,
        template_config=template_config,
    )
    strategy = get_engine_provisioning_registry().resolve_for_context(ctx)
    return ctx, strategy


def resolve_outbound_rule_envelope(
    *,
    bot_id: str,
    owner_id: str,
    bot_query: Any,
    template_service: Any | None,
    secret_resolver: "SecretResolver | None",
    theta_master_key_secret: str = "",
) -> dict[str, Any] | None:
    """Resolve the engine-owned outbound-rule envelope for a bot at bootstrap.

    Mirrors the create-chain provisioning resolution (``resolve_provisioning``
    -> ``EngineProvisioningStrategy.build_extra_properties``) so that bootstrap
    rebuilding an outbound rule preserves a Bot's custom egress-key instead of
    falling back to the deployment default credential. Engine-specific knowledge
    (e.g. theta-key decryption or a registered runtime profile) lives in each strategy; this
    function is engine-agnostic orchestration: fetch bot -> fetch template_config
    -> dispatch to the resolved strategy -> return the generic envelope
    (e.g. ``{"outbound_api_key": ...}``). Returns ``None`` (legacy default-credential
    fallback) when there are no custom properties, a dependency is
    missing, or resolution fails.

    ``owner_id`` is the immutable entity coordinate from the device, not the
    current personnel Owner. This remains valid after responsibility handoff.
    ``bot_query`` duck-types ``BotQueryProtocol.get_by_id_and_entity`` and
    ``template_service`` duck-types ``TemplateConfigReader.get_template_config``;
    typed as ``Any`` so the neutral composition root does not reverse-import
    ``core/devices`` (see architecture review).
    """
    logger.info(
        "[engines.resolve_outbound_rule_envelope] start: "
        "bot_id=%s, owner_id=%s, has_template_service=%s, "
        "has_secret_resolver=%s, has_theta_master_key_secret=%s",
        bot_id,
        owner_id,
        template_service is not None,
        secret_resolver is not None,
        bool(theta_master_key_secret),
    )
    if template_service is None:
        logger.warning(
            "[engines.resolve_outbound_rule_envelope] fallback: "
            "bot_id=%s, owner_id=%s, reason=template_service_missing",
            bot_id,
            owner_id,
        )
        return None

    bot = bot_query.get_by_id_and_entity(bot_id, owner_id)
    if not bot:
        logger.warning(
            "[engines.resolve_outbound_rule_envelope] fallback: "
            "bot_id=%s, owner_id=%s, reason=bot_not_found",
            bot_id,
            owner_id,
        )
        return None

    active_engine = bot.get("active_engine")
    template_type = bot.get("template_type")
    try:
        template_config = template_service.get_template_config(bot_id)
    except Exception as e:
        logger.warning(
            "[engines.resolve_outbound_rule_envelope] get_template_config "
            "failed: bot_id=%s, owner_id=%s, error=%s",
            bot_id,
            owner_id,
            e,
        )
        return None

    logger.info(
        "[engines.resolve_outbound_rule_envelope] context: "
        "bot_id=%s, owner_id=%s, active_engine=%s, template_type=%s, "
        "has_template_config=%s",
        bot_id,
        owner_id,
        active_engine,
        template_type,
        isinstance(template_config, dict),
    )

    try:
        ctx, strategy = resolve_provisioning(
            bot_id=bot_id,
            owner_id=owner_id,
            bot_type=bot.get("bot_type", ""),
            active_engine=active_engine,
            template_type=template_type,
            template_config=template_config,
        )
        extra_properties = strategy.build_extra_properties(
            ctx,
            secret_resolver=secret_resolver,
            theta_master_key_secret=theta_master_key_secret,
        )
        custom_outbound_key_resolved = bool(
            isinstance(extra_properties, dict)
            and extra_properties.get("outbound_api_key")
        )
        logger.info(
            "[engines.resolve_outbound_rule_envelope] result: "
            "bot_id=%s, owner_id=%s, strategy=%s, "
            "custom_outbound_key_resolved=%s",
            bot_id,
            owner_id,
            type(strategy).__name__,
            custom_outbound_key_resolved,
        )
        if not extra_properties:
            logger.warning(
                "[engines.resolve_outbound_rule_envelope] fallback: "
                "bot_id=%s, owner_id=%s, active_engine=%s, "
                "template_type=%s, reason=strategy_returned_no_custom_key, "
                "has_secret_resolver=%s, has_theta_master_key_secret=%s",
                bot_id,
                owner_id,
                active_engine,
                template_type,
                secret_resolver is not None,
                bool(theta_master_key_secret),
            )
        return extra_properties
    except Exception as e:  # pragma: no cover - defensive: resolve_provisioning
        # and each registered strategy's build_extra_properties never raise for
        # any real bot (they fail-open internally); this only fires on a future
        # broken engine/strategy or registry corruption. Fail-safe to None.
        logger.warning(
            "[engines.resolve_outbound_rule_envelope] resolve failed: "
            "bot_id=%s, error=%s",
            bot_id,
            e,
        )
        return None



def resolve_restart_strategy(bot):
    """Resolve engine lifecycle policy through the existing provisioning composition root."""
    return resolve_provisioning(
        bot_id=str(bot.get('bot_id') or ''),
        owner_id=str(bot.get('owner_id') or bot.get('entity_id') or ''),
        bot_type=str(bot.get('bot_type') or ''),
        active_engine=bot.get('active_engine') or bot.get('engine_type'),
        template_type=bot.get('template_type'), template_config=bot.get('template_config'),
    )


def resolve_status_ext(bot: dict, *, response_ext: dict, public=False) -> dict:
    """Delegate response extension projection to the registered engine policy."""
    _, strategy = resolve_restart_strategy(bot)
    return strategy.project_status_ext(
        ext=bot.get('ext') or {}, response_ext=response_ext, public=public,
    )


def _published_restart_strategy(record):
    """Select the policy captured when the published restart was admitted."""
    engine = ((record.ext or {}).get('restart') or {}).get('engine')
    return get_engine_provisioning_registry().resolve(normalize_engine_type(engine))


def resolve_published_status_ext(record, *, progress=None, public=False) -> dict:
    return _published_restart_strategy(record).project_status_ext(
        ext=record.ext or {}, response_ext={}, published=True, progress=progress, public=public,
    )


def resolve_published_restart_result(record):
    return _published_restart_strategy(record).published_restart_result(record=record)


def observe_published_restart_status(record, *, progress, mutate_ext):
    _published_restart_strategy(record).observe_published_restart(
        record=record, progress=progress, mutate_ext=mutate_ext,
    )


async def prepare_instance_restart(*, bot: dict, device_id: str, target_runtime: Any,
                                  operation_id: str | None = None,
                                  restart_key: str | None = None) -> None:
    """Dispatch only; engine contracts own preconditions and execution mode.

    Published/caller paths hold no restart lock, so the engine-owned async
    adapter runs the returned verifier inline (coding offloads both phases).
    """
    ctx, strategy = resolve_restart_strategy(bot)
    await strategy.prepare_restart_async(
        ctx, device_id=device_id,
        target_runtime=target_runtime,
        operation_id=operation_id, restart_key=restart_key
    )


__all__ = [
    "prepare_instance_restart",
    "resolve_status_ext",
    "resolve_published_status_ext",
    "resolve_published_restart_result",
    "observe_published_restart_status",
    "AICODING_ENGINE_TYPE",
    "BaasEngineBucketResolver",
    "BaasEngineBucketResolverRegistry",
    "BotProvisioningContext",
    "DefaultCapabilitiesEngineBucketResolver",
    "DefaultCapabilitiesEngineBucketResolverRegistry",
    "DefaultSkillSetSelectionResolverRegistry",
    "EngineProvisioningRegistry",
    "configure_restart_common_config",
    "get_baas_engine_bucket_resolver_registry",
    "get_cli_defaults_resolver_registry",
    "get_default_capabilities_engine_bucket_resolver_registry",
    "get_default_skill_set_selection_policy",
    "get_mcp_defaults_resolver_registry",
    "get_engine_provisioning_registry",
    "normalize_engine_type",
    "resolve_baas_engine_bucket",
    "resolve_bot_engine",
    "resolve_default_capabilities_engine_bucket",
    "resolve_provisioning",
    "resolve_outbound_rule_envelope",
]


def assert_lifecycle_mutable(bot: dict) -> None:
    """Dispatch lifecycle veto policy without teaching callers engine state."""
    ctx, strategy = resolve_restart_strategy(bot)
    strategy.assert_lifecycle_mutable(ctx, bot)
