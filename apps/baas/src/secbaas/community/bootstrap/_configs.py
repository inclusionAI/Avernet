"""Config key path constants and Pydantic schemas for application.yaml.

Each constant maps to a dotted config key read by the DI container
via ``container.config.xxx`` / ``providers.Configuration()``.
Pydantic models provide typed defaults with field-level validation.

Source: application.yaml -> user_config -> container.config.from_pydantic() + from_dict()
"""

from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from secbaas.community.api import (
    ConfigError,  # noqa: F401 — re-exported for historical importers
)
from secbaas.community.core.service.message_rate_limit import (
    MessageRateLimitPolicySettings,
)

if TYPE_CHECKING:
    from ._container import ApplicationContainer


class ConfigKey(StrEnum):
    """All dotted config keys consumed by the DI container."""

    # Web server port — mapped from module_config.web.port via load_container_config()
    WEB_PORT = "web_port"

    # Plugin selectors (values: "real" | "stub")
    PLUGIN_SECRET = "plugins.secret"
    PLUGIN_AUTH = "plugins.auth"
    PLUGIN_CACHE = "plugins.cache"
    PLUGIN_SANDBOX_ARCA = "plugins.sandbox.arca"
    PLUGIN_SANDBOX_DESKTOP = "plugins.sandbox.desktop"
    PLUGIN_BOT_TECLAW = "plugins.bot.teclaw"
    PLUGIN_SANDBOX_K8S = "plugins.sandbox.k8s"
    PLUGIN_SANDBOX_DOCKER = "plugins.sandbox.docker"
    # Database
    PLUGIN_DATABASE = "plugins.database"
    DATABASE_URL = "database.database_url"
    CREATE_SCHEMA = "database.create_schema"
    SEED_DATA = "database.seed_data"

    # Bot service (ClawBotService + BaasBotService)
    BOT_SERVICE_PROXY_BASE_URL = "bot_service.proxy_base_url"
    BOT_SERVICE_PROXY_WS_BASE_URL = "bot_service.proxy_ws_base_url"
    BOT_SERVICE_ADAPTER_PORT = "bot_service.adapter_port"
    BOT_SERVICE_CONNECT_TIMEOUT = "bot_service.connect_timeout"
    BOT_SERVICE_REQUEST_TIMEOUT = "bot_service.request_timeout"
    BOT_SERVICE_WS_PATH = "bot_service.ws_path"
    BOT_SERVICE_CALLER_TOKEN_DOMAINS = "bot_service.caller_token_domains"
    # Bot Health Checker
    HEALTH_CHECK_TIMEOUT = "bot_health_checker.health_check.timeout_seconds"
    HEALTH_CHECK_MAX_CONCURRENT = "bot_health_checker.health_check.max_concurrent"
    TTL_EXTEND_THRESHOLD = "bot_health_checker.ttl.extend_when_remaining_hours"
    TTL_TARGET = "bot_health_checker.ttl.target_ttl_hours"

    # Chat client pool
    CHAT_CLIENT_POOL_MAX_SIZE = "chat_client_pool.max_size"
    CHAT_CLIENT_POOL_MAX_CONNS_PER_SANDBOX = "chat_client_pool.max_conns_per_sandbox"
    CHAT_CLIENT_POOL_MAX_CONCURRENT_PER_CONN = (
        "chat_client_pool.max_concurrent_per_conn"
    )
    CHAT_CLIENT_POOL_SESSION_KEY_TIMEOUT = "chat_client_pool.session_key_timeout"
    CHAT_CLIENT_POOL_MAX_RETRIES = "chat_client_pool.max_retries"
    CHAT_CLIENT_POOL_RETRY_BASE_BACKOFF = "chat_client_pool.retry_base_backoff"
    CHAT_CLIENT_POOL_HANDSHAKE_RETRY_BUDGET_SECONDS = (
        "chat_client_pool.handshake_retry_budget_seconds"
    )
    # BotRunner task concurrency
    BOT_RUNNER_SOFTMAX = "bot_runner.softmax"
    BOT_RUNNER_PER_KEY_MAX = "bot_runner.per_key_max"
    BOT_RUNNER_QUEUE_MAX = "bot_runner.queue_max"
    BOT_RUNNER_ACQUIRE_TIMEOUT = "bot_runner.acquire_timeout"

    # BCN downlink protocol
    BCN_API_KEY_PREFIX = "bcn.api_key.prefix"

    # BCN uplink protocol
    BCN_UPLINK_BASE_URL = "bcn.uplink.base_url"
    BCN_UPLINK_PROVIDER_ID = "bcn.uplink.provider_id"

    # Gateway (JWT-authenticated message delivery)
    GATEWAY_JWT_SECRET_NAME = "gateway.jwt.secret_name"


def _read_config(cfg, key: ConfigKey):
    """Traverse ``container.config`` by dotted key, raise if unset.

    Supports both ``Configuration`` proxy objects (``getattr`` access)
    and plain ``dict`` (key access).  The latter occurs when a
    ``Configuration`` provider is passed as a keyword argument to a
    ``Singleton`` / ``Factory`` — ``dependency_injector`` resolves it
    to a raw ``dict`` before invoking the factory.
    """
    parts = key.value.split(".")
    val = cfg
    for p in parts:
        try:
            if isinstance(val, dict):
                if p not in val:
                    raise ConfigError(
                        f"Config path segment '{p}' not found in '{key.value}'"
                    ) from None
                val = val[p]
            else:
                val = getattr(val, p)
        except AttributeError:
            raise ConfigError(
                f"Config path segment '{p}' not found in '{key.value}'"
            ) from None
    # Configuration proxy values need to be called to resolve;
    # plain dict / str / int values are already resolved.
    if callable(val) and not isinstance(val, dict):
        try:
            resolved = val()
        except Exception as exc:
            raise ConfigError(
                f"Config '{key.value}' is not set or failed to resolve"
            ) from exc
    else:
        resolved = val
    if resolved is None:
        raise ConfigError(f"Config '{key.value}' is not set")
    return resolved


class EnvVar(StrEnum):
    """Environment variable names consumed at bootstrap time."""

    ENV_PLUGIN_DATABASE = "PLUGIN_DATABASE"
    DATABASE_URL = "DATABASE_URL"


# ═══════════════════════════════════════════════════════════════════════════
# Typed config schemas (Pydantic)
# ═══════════════════════════════════════════════════════════════════════════


_CFG = SettingsConfigDict(extra="allow")

_CONFIG_SCHEMAS: dict[str, type[BaseSettings]] = {}


class ConfigSchema(BaseSettings):
    """Base for DI config schemas; set ``config_section`` to auto-register."""

    model_config = _CFG
    config_section: ClassVar[str] = ""

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        section = getattr(cls, "config_section", "")
        if section:
            _CONFIG_SCHEMAS[section] = cls


class BotPluginConfig(BaseSettings):
    """Bot plugin selection — all stub by default (community-safe)."""

    model_config = _CFG
    teclaw: str = Field(default="stub", pattern=r"^(real|stub)$")


class SandboxPluginConfig(BaseSettings):
    """Sandbox plugin selection — all stub by default (community-safe).

    Enterprise deployments override individual selectors via config overlay.
    """

    model_config = _CFG
    arca: str = Field(
        default="stub", pattern=r"^(arca_sdk|stub|local_proc|local_k8s|aliyun_ack)$"
    )
    desktop: str = Field(default="stub", pattern=r"^(real|stub)$")
    k8s: str = Field(default="stub", pattern=r"^(real|stub)$")
    docker: str = Field(default="stub", pattern=r"^(real|stub)$")
    poolab: str = Field(default="stub", pattern=r"^(real|stub)$")


class CacheRedisConfig(ConfigSchema):
    """Redis cache plugin configuration. Only used when ``cache`` is ``redis``."""

    config_section = "cache_redis"
    url: str = "redis://localhost:6379/0"
    socket_timeout: float = Field(default=5.0, gt=0)
    socket_connect_timeout: float = Field(default=5.0, gt=0)


class ChangeFlowConfig(ConfigSchema):
    """ChangeFlow observer config (enterprise overlay; external-publish gateway)."""

    config_section = "changeflow"
    base_url: str = ""
    secret_name: str = ""
    max_retries: int = Field(default=3, ge=1)
    timeout_seconds: float = Field(default=10.0, gt=0)
    retry_backoff_seconds: float = Field(default=0.2, gt=0)


class PluginConfig(ConfigSchema):
    """Default plugin selection -- all stub by default."""

    config_section = "plugins"
    secret: str = Field(default="stub", pattern=r"^(real|stub|env)$")
    auth: str = Field(default="stub", pattern=r"^(buservice|oauth|stub)$")
    cache: str = Field(default="stub", pattern=r"^(redis|stub)$")
    bot_service: str = Field(default="stub", pattern=r"^(real|local|stub)$")
    changeflow: str = Field(default="stub", pattern=r"^(real|stub)$")
    engine_adapter: str = Field(default="stub", pattern=r"^(real|stub)$")
    file_transfer: str = Field(default="stub", pattern=r"^(real|stub)$")
    session_file_url_projector: str = Field(
        default="stub", pattern=r"^(stub|aliyun_ack)$"
    )
    database: str = Field(default="sqlite", pattern=r"^(sqlite|mariadb)$")
    message_rate_limiter: str = Field("noop", pattern=r"^(noop|tbase|zcache)$")
    message_rate_limit_policy: str = Field(
        default="config_file", pattern=r"^[a-z][a-z0-9_]*$"
    )
    sandbox: SandboxPluginConfig = Field(default_factory=SandboxPluginConfig)
    bot: BotPluginConfig = Field(default_factory=BotPluginConfig)


class DatabaseSectionConfig(ConfigSchema):
    """Top-level ``database`` section — connection params for the selected plugin.

    ``database_url`` is a full connection URL:
    - ``sqlite``: ``sqlite:///:memory:`` or ``sqlite:////tmp/secbaas.db``
    - ``mariadb``: ``mysql+aiomysql://user:pass@host:port/db?charset=utf8mb4``
    """

    config_section = "database"
    database_url: str = ""
    create_schema: bool = Field(default=False)
    seed_data: bool = Field(default=False)


class FileTransferPollerConfigSchema(ConfigSchema):
    """File transfer poller configuration."""

    config_section = "file_transfer_poller"
    enabled: bool = Field(default=False)
    lock_expire_seconds: int = Field(default=300, ge=1)
    cron_interval_seconds: int = Field(default=10, ge=1)
    upload_timeout_seconds: int = Field(default=3600, ge=1)
    max_concurrent_tickets: int = Field(default=5, ge=1)
    dry_run: bool = Field(default=False)


class RenewalSchedulerConfigSchema(ConfigSchema):
    """Deadline renewal scheduler engine selection.

    Controls whether the legacy DeviceTtlTimerTask or the new
    DeadlineRenewalScheduler handles ARCA TTL renewal.

    - "legacy": DeviceTtlTimerTask runs, DeadlineRenewalScheduler cron is off.
    - "deadline": DeadlineRenewalScheduler runs, DeviceTtlTimerTask cron is off.
    """

    config_section = "renewal_scheduler"
    engine: str = Field(default="legacy", pattern=r"^(legacy|deadline)$")
    # WR-02 (86-REVIEW, option 1): grace margin for the threshold_expired
    # verdict. Optional — the default 5 covers every deployment without
    # touching either YAML tree (the dual-track sync contract stays
    # unchanged); only non-negative integers are accepted (0 disables the
    # margin).
    clock_tol_minutes: int = Field(default=5, ge=0)


class FileTransferOssConfigSchema(ConfigSchema):
    """OSS storage backend configuration for file transfer."""

    config_section = "file_transfer_oss"
    endpoint: str = Field(default="")
    external_endpoint: str = Field(default="")
    bucket_name: str = Field(default="")
    staging_root_path: str = Field(default="baas-file-transfer")
    secret_name: str = Field(default="")


class FileTransferOssAliyunConfigSchema(FileTransferOssConfigSchema):
    """Cloud OSS section for the aliyun tenant (D-07).

    Fields are inherited verbatim from FileTransferOssConfigSchema — only
    the config section differs, so the two sections never collide and
    keep independent staging roots. Registering via the subclass keeps
    ConfigSchema.__init_subclass__ happy: ``_schema_defaults()`` seeds
    all five inherited keys, so a missing section still resolves through
    the DI proxy instead of erroring (Pitfall 7 protection).
    """

    config_section = "file_transfer_oss_aliyun"


class SessionFileUrlProxyConfigSchema(ConfigSchema):
    """Session file URL proxy base (D-06) — independent section (A4).

    ``proxy_base_url`` is the BaaS-domain base the aliyun projector
    rewrites client-visible URLs onto. Empty in main-site deployments
    (the Noop projector never reads it).

    WR-04 (88): a non-empty value must be a scheme+host(+optional port)
    authority. Malformed values previously passed the emptiness guard and
    emitted protocol-relative or scheme-less client URLs with no signal;
    the ``pattern`` rejects them loudly at config load instead — same
    fail-closed stance as D-06.
    """

    config_section = "session_file_url_proxy"
    proxy_base_url: str = Field(
        default="",
        pattern=r"^(|https?://[A-Za-z0-9.-]+(:\d+)?/?)$",
    )


class DeployEnvConfig(ConfigSchema):
    """Deployment environment selection for tenant-aware behavior (D-01).

    ``deploy_tenant`` resolves from the BAAS_DEPLOY_TENANT environment
    variable via the ConfigLoader placeholder. Empty means the main
    site; ``"aliyun"`` selects the aliyun tenant (cloud OSS
    section + session URL projection). Extra keys already present in
    the section (e.g. ``deploy_env_var``) pass through unchanged.
    """

    config_section = "env"
    deploy_tenant: str = Field(default="")


class BotServiceConfig(ConfigSchema):
    """Bot service connection parameters."""

    config_section = "bot_service"
    proxy_base_url: str = ""
    proxy_ws_base_url: str = ""
    adapter_port: int = Field(default=8080, ge=1, le=65535)
    connect_timeout: float = Field(default=10.0, gt=0)
    request_timeout: float = Field(default=30.0, gt=0)
    ws_path: str = "/ws"
    caller_token_domains: list[str] = Field(default_factory=list)


class HealthCheckSettings(BaseSettings):
    """Health check parameters."""

    model_config = _CFG
    timeout_seconds: int = Field(default=10, ge=1)
    max_concurrent: int = Field(default=10, ge=1)


class TtlSettings(BaseSettings):
    """TTL extension parameters."""

    model_config = _CFG
    extend_when_remaining_hours: int = Field(default=16, ge=1)
    target_ttl_hours: int = Field(default=24, ge=1)


class BotHealthCheckerConfig(ConfigSchema):
    """Health check and TTL settings."""

    config_section = "bot_health_checker"
    health_check: HealthCheckSettings = Field(default_factory=HealthCheckSettings)
    ttl: TtlSettings = Field(default_factory=TtlSettings)


class ChatClientPoolConfig(ConfigSchema):
    """Chat client pool 和连接参数。"""

    config_section = "chat_client_pool"
    max_size: int = Field(default=100, ge=1)
    max_conns_per_sandbox: int = Field(default=2, ge=1)
    max_concurrent_per_conn: int = Field(default=0, ge=0)  # 0 = 不限
    session_key_timeout: float = Field(default=30.0, gt=0)  # 秒
    max_retries: int = Field(default=1, ge=0)  # 0 = 不重试
    retry_base_backoff: float = Field(default=0.5, gt=0)  # 秒
    # 建连握手被干净关闭的重试预算（秒），ge=0：0=关闭重试保留一次性行为
    handshake_retry_budget_seconds: float = Field(default=180.0, ge=0)


class BotRunnerConfig(ConfigSchema):
    """BotRunner 任务并发池配置"""

    config_section = "bot_runner"
    softmax: int = Field(default=1000, ge=0, description="全局最大并发任务数，0=不限")
    per_key_max: int = Field(
        default=2, ge=0, description="每个 bot_id 最大并发任务数，0=不限"
    )
    queue_max: int = Field(
        default=0,
        ge=0,
        description="全局最大排队等待数，0=不限；仅 queue 策略生效",
    )
    acquire_timeout: float = Field(
        default=0,
        ge=0,
        description="acquire 等待槽位的超时秒数，0=不限；仅 queue 策略生效；设为 0 依赖 task_timeout 保证队列流转",
    )
    task_timeout: float = Field(
        default=660.0,
        ge=0,
        description="单个任务最大执行秒数，默认 660（10分钟+1分钟缓冲）；0=不限；超时自动取消并释放槽位",
    )
    default_timeout: float = Field(
        default=30.0,
        gt=0,
        description="请求默认超时秒数，metadata 未指定 timeout 时使用",
    )
    origin: str = Field(default="", description="设置请求的origin header")


class BcnUplinkConfigSchema(BaseModel):
    """BCN 上行协议客户端配置（application.yaml schema）"""

    base_url: str = ""
    provider_id: str = ""


class _BcnApiKeyConfig(BaseSettings):
    """BCN API key 配置。"""

    model_config = _CFG
    prefix: str = ""


class _BcnUplinkConfig(BaseSettings):
    """BCN 上行协议配置。"""

    model_config = _CFG
    base_url: str = ""
    provider_id: str = ""


class BcnConfig(ConfigSchema):
    """BCN 协议配置。"""

    config_section = "bcn"
    api_key: _BcnApiKeyConfig = Field(default_factory=_BcnApiKeyConfig)
    uplink: _BcnUplinkConfig = Field(default_factory=_BcnUplinkConfig)


class _GatewayJwtConfig(BaseSettings):
    """Gateway JWT config."""

    model_config = _CFG
    secret_name: str = "other_manual_secbaas_gateway_jwt_secret"


class GatewayConfig(ConfigSchema):
    """Gateway config — JWT-authenticated message delivery."""

    config_section = "gateway"
    jwt: _GatewayJwtConfig = Field(default_factory=_GatewayJwtConfig)


class CallerPrincipalSettings(BaseSettings):
    """app-caller-connection Principal 签发配置（bot_chat_log_relation.principal）。

    密钥本身不放这里——经 secret 插件按 ``secret_name`` 取（与 backend 共享的
    HMAC 密钥）。``issuer`` / ``audience`` 是对端 decode 值校验的契约值。
    """

    model_config = _CFG
    secret_name: str = "other_manual_teamclawgw_principal_signing_key"
    issuer: str = "gateway"
    audience: str = "backend"
    ttl_seconds: int = Field(default=60, ge=1)


class BotChatLogRelationConfig(ConfigSchema):
    """Bot chat log relation service 配置"""

    config_section = "bot_chat_log_relation"
    base_url: str = ""
    timeout: float = Field(default=10.0, gt=0)
    max_retries: int = Field(default=0, ge=0)  # 默认0，不重试
    principal: CallerPrincipalSettings = Field(default_factory=CallerPrincipalSettings)


class MessageRateLimitConfig(ConfigSchema):
    """OpenAPI message admission by target bot; ``default``/``overrides`` budgets."""

    config_section = "message_rate_limit"
    enabled: bool = False
    namespace: str = Field(default="default", min_length=1)
    default: MessageRateLimitPolicySettings | None = None
    overrides: dict[str, MessageRateLimitPolicySettings] = Field(default_factory=dict)


class BotRunQueueConfig(ConfigSchema):
    """BotRun 队列 Worker 配置"""

    config_section = "bot_run_queue"
    enabled: bool = False
    session_lock_expire_seconds: int = Field(default=300, ge=1)
    session_lock_renew_seconds: int = Field(default=60, ge=1)
    qpm_refresh_seconds: float = Field(default=30.0, gt=0)
    poll_interval_seconds: float = Field(default=0.1, gt=0)
    discover_limit: int = Field(default=50, ge=1)
    candidates_per_bot: int = Field(default=5, ge=1)
    max_concurrent: int = Field(default=50, ge=1)
    heartbeat_interval_seconds: float = Field(default=30.0, gt=0)


def _schema_defaults() -> dict[str, Any]:
    """Build a dict of schema defaults keyed by config section name."""
    return {s: m().model_dump() for s, m in _CONFIG_SCHEMAS.items()}


def load_container_config() -> dict:
    """Load YAML config and build DI-ready user_config dict.

    Loads application config via ``ConfigLoader`` (overlay-aware), copies
    ``user_config``, and injects ``web_port`` from ``module_config.web.port``.
    Schema defaults are injected separately via ``init_container_config()``.
    """
    from secbaas.community.config import ConfigLoader

    cfg = ConfigLoader.load()
    user_config = dict(cfg.user_config)
    if cfg.module_config.web:
        user_config[ConfigKey.WEB_PORT.value] = cfg.module_config.web.port

    return user_config


def init_container_config(container: "ApplicationContainer") -> None:
    """Populate ``container.config`` with schema defaults then YAML overrides.

    Step 1: ``from_dict`` with schema defaults to seed typed values for every
    field (so absent YAML keys resolve to non-None).
    Step 2: ``from_dict`` with YAML values to override defaults (recursive merge).

    New config sections auto-register via ``ConfigSchema.__init_subclass__``.
    """
    from dependency_injector import providers

    config: providers.Configuration = container.config
    config.from_dict(_schema_defaults())
    config.from_dict(load_container_config())
