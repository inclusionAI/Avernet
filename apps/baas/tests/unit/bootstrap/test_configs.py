"""Tests for the configs module — constant values, dataclass schemas, and helpers."""

import os
from typing import get_args, get_origin

import pytest
from pydantic_settings import BaseSettings

from secbaas.community.bootstrap._configs import (
    _CONFIG_SCHEMAS,
    BotHealthCheckerConfig,
    BotServiceConfig,
    ChatClientPoolConfig,
    ConfigKey,
    EnvVar,
    PluginConfig,
)


def _collect_settings_env_names() -> set[str]:
    """Collect lowercase field names across registered ConfigSchema models."""
    names: set[str] = set()
    visited: set[type[BaseSettings]] = set()
    stack: list[type[BaseSettings]] = list(_CONFIG_SCHEMAS.values())
    while stack:
        cls = stack.pop()
        if cls in visited:
            continue
        visited.add(cls)
        for field_name, field_info in cls.model_fields.items():
            names.add(field_name.lower())
            if isinstance(field_info.alias, str):
                names.add(field_info.alias.lower())
            pending: list[object] = [field_info.annotation]
            while pending:
                ann = pending.pop()
                origin = get_origin(ann)
                if origin is not None:
                    pending.extend(get_args(ann))
                elif isinstance(ann, type) and issubclass(ann, BaseSettings):
                    stack.append(ann)
    return names


def _clear_schema_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove host env vars matching any registered ConfigSchema field."""
    schema_env_names = _collect_settings_env_names()
    for key in list(os.environ):
        if key.lower() in schema_env_names:
            monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _isolate_schema_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent ambient host env vars from leaking into schema default tests."""
    _clear_schema_env_vars(monkeypatch)


class TestConfigKeyConstants:
    """Config key string constants are well-formed dotted paths."""

    @pytest.mark.parametrize(
        "key, expected",
        [
            (ConfigKey.PLUGIN_SECRET, "plugins.secret"),
            (ConfigKey.PLUGIN_AUTH, "plugins.auth"),
            (ConfigKey.PLUGIN_CACHE, "plugins.cache"),
            (ConfigKey.PLUGIN_DATABASE, "plugins.database"),
            (ConfigKey.BOT_SERVICE_PROXY_BASE_URL, "bot_service.proxy_base_url"),
            (ConfigKey.BOT_SERVICE_PROXY_WS_BASE_URL, "bot_service.proxy_ws_base_url"),
            (ConfigKey.BOT_SERVICE_ADAPTER_PORT, "bot_service.adapter_port"),
            (ConfigKey.BOT_SERVICE_CONNECT_TIMEOUT, "bot_service.connect_timeout"),
            (ConfigKey.BOT_SERVICE_REQUEST_TIMEOUT, "bot_service.request_timeout"),
            (
                ConfigKey.BOT_SERVICE_CALLER_TOKEN_DOMAINS,
                "bot_service.caller_token_domains",
            ),
            (
                ConfigKey.HEALTH_CHECK_TIMEOUT,
                "bot_health_checker.health_check.timeout_seconds",
            ),
            (
                ConfigKey.HEALTH_CHECK_MAX_CONCURRENT,
                "bot_health_checker.health_check.max_concurrent",
            ),
            (
                ConfigKey.TTL_EXTEND_THRESHOLD,
                "bot_health_checker.ttl.extend_when_remaining_hours",
            ),
            (ConfigKey.TTL_TARGET, "bot_health_checker.ttl.target_ttl_hours"),
            (
                ConfigKey.CHAT_CLIENT_POOL_MAX_SIZE,
                "chat_client_pool.max_size",
            ),
            (
                ConfigKey.CHAT_CLIENT_POOL_MAX_CONNS_PER_SANDBOX,
                "chat_client_pool.max_conns_per_sandbox",
            ),
            (
                ConfigKey.CHAT_CLIENT_POOL_MAX_CONCURRENT_PER_CONN,
                "chat_client_pool.max_concurrent_per_conn",
            ),
            (
                ConfigKey.CHAT_CLIENT_POOL_SESSION_KEY_TIMEOUT,
                "chat_client_pool.session_key_timeout",
            ),
            (
                ConfigKey.CHAT_CLIENT_POOL_MAX_RETRIES,
                "chat_client_pool.max_retries",
            ),
            (
                ConfigKey.CHAT_CLIENT_POOL_RETRY_BASE_BACKOFF,
                "chat_client_pool.retry_base_backoff",
            ),
            (
                ConfigKey.CHAT_CLIENT_POOL_HANDSHAKE_RETRY_BUDGET_SECONDS,
                "chat_client_pool.handshake_retry_budget_seconds",
            ),
        ],
    )
    def test_config_key_values(self, key, expected):
        assert key.value == expected

    # ── Non-enum constants ────────────────────────────────────────────────

    def test_plugin_database_env_var(self):
        assert EnvVar.ENV_PLUGIN_DATABASE == "PLUGIN_DATABASE"

    def test_env_var_is_member(self):
        assert "PLUGIN_DATABASE" in list(EnvVar)


class TestPluginConfigDataclass:
    """PluginConfig dataclass defaults and field overrides."""

    def test_defaults_all_stub(self):
        cfg = PluginConfig()
        assert cfg.secret == "stub"
        assert cfg.auth == "stub"
        # engine_adapter 默认 stub —— 缺失该键的配置(如 singlebox)靠此默认兜底,
        # 否则 bootstrap 的 providers.Selector(config.plugins.engine_adapter) 装配失败。
        assert cfg.engine_adapter == "stub"

    def test_partial_override(self):
        cfg = PluginConfig(secret="env")
        assert cfg.secret == "env"
        assert cfg.auth == "stub"

    def test_full_override(self):
        cfg = PluginConfig(
            secret="real",
            auth="buservice",
            engine_adapter="real",
        )
        assert cfg.auth == "buservice"
        assert cfg.engine_adapter == "real"

    def test_simulator_auth_option_rejected(self):
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="auth"):
            PluginConfig(auth="simulator_stub")

    def test_engine_adapter_invalid_value_rejected(self):
        # pattern=r"^(real|stub)$" —— 非法值须被 pydantic 拒绝
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            PluginConfig(engine_adapter="local")

    def test_engine_adapter_in_schema_defaults(self):
        # _schema_defaults() 在 init_container_config 第一步播种,保证 YAML 缺
        # engine_adapter 键时(如 singlebox-configs)config.plugins.engine_adapter
        # 仍解析为 "stub",bootstrap 的 providers.Selector 不会拿到 None。
        from secbaas.community.bootstrap._configs import _schema_defaults

        plugins_defaults = _schema_defaults()["plugins"]
        assert plugins_defaults["engine_adapter"] == "stub"


class TestBotServiceConfigDataclass:
    """BotServiceConfig dataclass defaults and field overrides."""

    def test_defaults(self):
        cfg = BotServiceConfig()
        assert cfg.proxy_base_url == ""
        assert cfg.proxy_ws_base_url == ""
        assert cfg.adapter_port == 8080
        assert cfg.connect_timeout == 10.0
        assert cfg.request_timeout == 30.0
        assert cfg.ws_path == "/ws"
        assert cfg.caller_token_domains == []

    def test_partial_override(self):
        cfg = BotServiceConfig(proxy_base_url="http://proxy:9090", adapter_port=20003)
        assert cfg.proxy_base_url == "http://proxy:9090"
        assert cfg.adapter_port == 20003
        assert cfg.ws_path == "/ws"

    def test_full_override(self):
        cfg = BotServiceConfig(
            proxy_base_url="http://proxy:9090",
            proxy_ws_base_url="ws://proxy:9090",
            adapter_port=20003,
            connect_timeout=5.0,
            request_timeout=15.0,
            ws_path="/custom/ws",
            caller_token_domains=["caller.example.test"],
        )
        assert cfg.adapter_port == 20003
        assert cfg.connect_timeout == 5.0
        assert cfg.ws_path == "/custom/ws"
        assert cfg.caller_token_domains == ["caller.example.test"]


class TestBotHealthCheckerConfigDataclass:
    """BotHealthCheckerConfig dataclass defaults and field overrides."""

    def test_defaults(self):
        cfg = BotHealthCheckerConfig()
        assert cfg.health_check.timeout_seconds == 10
        assert cfg.health_check.max_concurrent == 10
        assert cfg.ttl.extend_when_remaining_hours == 16
        assert cfg.ttl.target_ttl_hours == 24

    def test_partial_override(self):
        cfg = BotHealthCheckerConfig(
            health_check={"timeout_seconds": 30},
            ttl={"target_ttl_hours": 48},
        )
        assert cfg.health_check.timeout_seconds == 30
        assert cfg.health_check.max_concurrent == 10
        assert cfg.ttl.target_ttl_hours == 48

    def test_full_override(self):
        cfg = BotHealthCheckerConfig(
            health_check={"timeout_seconds": 5, "max_concurrent": 20},
            ttl={"extend_when_remaining_hours": 8, "target_ttl_hours": 12},
        )
        assert cfg.health_check.timeout_seconds == 5
        assert cfg.health_check.max_concurrent == 20
        assert cfg.ttl.extend_when_remaining_hours == 8
        assert cfg.ttl.target_ttl_hours == 12


class TestChatClientPoolConfigDataclass:
    """ChatClientPoolConfig dataclass defaults and field overrides."""

    def test_defaults(self):
        cfg = ChatClientPoolConfig()
        assert cfg.max_size == 100
        assert cfg.max_conns_per_sandbox == 2
        assert cfg.max_concurrent_per_conn == 0
        assert cfg.session_key_timeout == 30.0
        assert cfg.max_retries == 1
        assert cfg.retry_base_backoff == 0.5
        assert cfg.handshake_retry_budget_seconds == 180.0

    def test_partial_override(self):
        cfg = ChatClientPoolConfig(max_concurrent_per_conn=5, session_key_timeout=10.0)
        assert cfg.max_concurrent_per_conn == 5
        assert cfg.session_key_timeout == 10.0
        assert cfg.max_size == 100  # 默认值不变

    def test_full_override(self):
        cfg = ChatClientPoolConfig(
            max_size=50,
            max_conns_per_sandbox=3,
            max_concurrent_per_conn=10,
            session_key_timeout=15.0,
            max_retries=3,
            retry_base_backoff=1.0,
            handshake_retry_budget_seconds=0.0,
        )
        assert cfg.max_size == 50
        assert cfg.max_conns_per_sandbox == 3
        assert cfg.max_concurrent_per_conn == 10
        assert cfg.session_key_timeout == 15.0
        assert cfg.max_retries == 3
        assert cfg.retry_base_backoff == 1.0
        assert cfg.handshake_retry_budget_seconds == 0.0

    def test_handshake_retry_budget_zero_allowed(self):
        """0 合法：关闭握手重试、保留一次性建连旧行为。"""
        cfg = ChatClientPoolConfig(handshake_retry_budget_seconds=0)
        assert cfg.handshake_retry_budget_seconds == 0.0

    def test_validation_handshake_retry_budget_non_negative(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            ChatClientPoolConfig(handshake_retry_budget_seconds=-1)

    def test_validation_max_concurrent_per_conn_non_negative(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            ChatClientPoolConfig(max_concurrent_per_conn=-1)

    def test_validation_session_key_timeout_positive(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            ChatClientPoolConfig(session_key_timeout=0)

    def test_validation_max_retries_non_negative(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            ChatClientPoolConfig(max_retries=-1)

    def test_validation_retry_base_backoff_positive(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            ChatClientPoolConfig(retry_base_backoff=0)


class TestSessionFileUrlProjectorPluginConfig:
    """PluginConfig.session_file_url_projector pattern and seeding."""

    def test_default_is_stub(self):
        cfg = PluginConfig()
        assert cfg.session_file_url_projector == "stub"

    def test_aliyun_ack_accepted(self):
        cfg = PluginConfig(session_file_url_projector="aliyun_ack")
        assert cfg.session_file_url_projector == "aliyun_ack"

    def test_unknown_value_rejected(self):
        # pattern=r"^(stub|aliyun_ack)$" — 非法值须被 pydantic 拒绝
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            PluginConfig(session_file_url_projector="proxy_real")

    def test_seeded_in_schema_defaults(self):
        from secbaas.community.bootstrap._configs import _schema_defaults

        plugins_defaults = _schema_defaults()["plugins"]
        assert plugins_defaults["session_file_url_projector"] == "stub"


class TestMessageRateLimitPolicyPluginConfig:
    """PluginConfig.message_rate_limit_policy default and validation."""

    def test_default_is_config_file(self):
        cfg = PluginConfig()
        assert cfg.message_rate_limit_policy == "config_file"

    def test_unknown_value_rejected(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            PluginConfig(message_rate_limit_policy="Config File")

    def test_seeded_in_schema_defaults(self):
        from secbaas.community.bootstrap._configs import _schema_defaults

        plugins_defaults = _schema_defaults()["plugins"]
        assert plugins_defaults["message_rate_limit_policy"] == "config_file"


class TestFileTransferOssAliyunConfigSchema:
    """Cloud OSS section inherits FileTransferOssConfigSchema fields (D-07)."""

    def test_config_section(self):
        from secbaas.community.bootstrap._configs import (
            FileTransferOssAliyunConfigSchema,
        )

        assert (
            FileTransferOssAliyunConfigSchema.config_section
            == "file_transfer_oss_aliyun"
        )

    def test_defaults_match_parent_schema(self):
        from secbaas.community.bootstrap._configs import (
            FileTransferOssAliyunConfigSchema,
            FileTransferOssConfigSchema,
        )

        assert (
            FileTransferOssAliyunConfigSchema().model_dump()
            == FileTransferOssConfigSchema().model_dump()
        )

    def test_seeded_in_schema_defaults(self):
        from secbaas.community.bootstrap._configs import _schema_defaults

        aliyun_defaults = _schema_defaults()["file_transfer_oss_aliyun"]
        assert aliyun_defaults["bucket_name"] == ""
        assert aliyun_defaults["staging_root_path"] == "baas-file-transfer"
        assert aliyun_defaults["secret_name"] == ""


class TestSessionFileUrlProxyConfigSchema:
    """session_file_url_proxy section default (A4)."""

    def test_default_proxy_base_url_empty(self):
        from secbaas.community.bootstrap._configs import (
            SessionFileUrlProxyConfigSchema,
        )

        cfg = SessionFileUrlProxyConfigSchema()
        assert cfg.config_section == "session_file_url_proxy"
        assert cfg.proxy_base_url == ""

    def test_seeded_in_schema_defaults(self):
        from secbaas.community.bootstrap._configs import _schema_defaults

        proxy_defaults = _schema_defaults()["session_file_url_proxy"]
        assert proxy_defaults["proxy_base_url"] == ""

    @pytest.mark.parametrize(
        "value",
        [
            "",  # main site: projector disabled
            "https://bff.example.com",
            "https://bff.example.com/",  # trailing slash tolerated
            "http://10.0.0.1:8080",
            "https://bff.example.com:8080",
        ],
    )
    def test_proxy_base_url_valid_values_accepted(self, value):
        from secbaas.community.bootstrap._configs import (
            SessionFileUrlProxyConfigSchema,
        )

        cfg = SessionFileUrlProxyConfigSchema(proxy_base_url=value)
        assert cfg.proxy_base_url == value

    @pytest.mark.parametrize(
        "value",
        [
            "baas.aliyun.com",  # no scheme -> protocol-relative URL
            "https://host/base",  # path component is silently dropped
            " ",  # whitespace-only (truthy, pre-phase-88 accepted it)
            "ftp://bff.example.com",  # non-http scheme
            "https://",  # empty authority
        ],
    )
    def test_proxy_base_url_invalid_values_rejected(self, value):
        # pattern guard — a malformed non-empty value must fail LOUDLY at
        # config load (WR-04/88) instead of emitting broken client URLs.
        import pydantic

        from secbaas.community.bootstrap._configs import (
            SessionFileUrlProxyConfigSchema,
        )

        with pytest.raises(pydantic.ValidationError):
            SessionFileUrlProxyConfigSchema(proxy_base_url=value)


class TestDeployEnvConfig:
    """env.deploy_tenant default and section registration (D-01)."""

    def test_default_deploy_tenant_empty(self):
        from secbaas.community.bootstrap._configs import DeployEnvConfig

        cfg = DeployEnvConfig()
        assert cfg.config_section == "env"
        assert cfg.deploy_tenant == ""

    def test_seeded_in_schema_defaults(self):
        from secbaas.community.bootstrap._configs import _schema_defaults

        env_defaults = _schema_defaults()["env"]
        assert env_defaults["deploy_tenant"] == ""

    def test_new_sections_registered(self):
        from secbaas.community.bootstrap._configs import _CONFIG_SCHEMAS

        assert "file_transfer_oss_aliyun" in _CONFIG_SCHEMAS
        assert "session_file_url_proxy" in _CONFIG_SCHEMAS
        assert "env" in _CONFIG_SCHEMAS


class TestMessageRateLimitConfigSchema:
    """Community owns only the admission config, not the TBase connection schema."""

    def test_schema_registered_without_tbase_section(self):
        from secbaas.community.bootstrap._configs import (
            _CONFIG_SCHEMAS,
            _schema_defaults,
        )

        assert "message_rate_limit" in _CONFIG_SCHEMAS
        assert "message_rate_limit_tbase" not in _CONFIG_SCHEMAS
        defaults = _schema_defaults()
        assert defaults["message_rate_limit"]["enabled"] is False
        assert defaults["message_rate_limit"]["namespace"] == "default"
        assert "message_rate_limit_tbase" not in defaults


class TestSchemaDefaultsEnvIsolation:
    """Schema default unit tests stay isolated from ambient host env vars."""

    def test_strips_colliding_host_env_vars_without_changing_basesettings(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pydantic import ValidationError

        from secbaas.community.bootstrap._configs import _schema_defaults

        monkeypatch.setenv("ENGINE", "not-a-valid-scheduler-engine")
        with pytest.raises(ValidationError):
            _schema_defaults()

        monkeypatch.setenv("engine", "also-invalid")
        monkeypatch.setenv("API_KEY", "not-json")
        monkeypatch.setenv("PREFIX", "leaked-prefix")
        monkeypatch.setenv("UNRELATED_HOST_VAR", "keep-me")

        _clear_schema_env_vars(monkeypatch)

        defaults = _schema_defaults()
        assert defaults["renewal_scheduler"]["engine"] == "legacy"
        assert defaults["plugins"]["engine_adapter"] == "stub"
        assert defaults["bcn"]["api_key"]["prefix"] == ""
        assert os.environ["UNRELATED_HOST_VAR"] == "keep-me"
