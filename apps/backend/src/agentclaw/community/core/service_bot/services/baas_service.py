"""BaaS Service — bot lifecycle + ws_info/http_info lookup over HttpClient.

A plain core service (not a plugin): the per-environment difference lives
entirely in the injected ``HttpClient[baas]`` transport, so there is a
single implementation here. The DI provider
(``ServiceBotModule.baas_service``) supplies ``baas_api_base`` from config
and the baas-qualified ``HttpClient``; ``baas_api_base`` does not route any
request — it only shapes the ``baas_base_url`` field returned by
``get_ws_info``.

Adapters depend on ``BaasServiceProtocol`` in ``agentclaw.community.api.baas_service``;
this concrete class conforms to it structurally (verified by
``tests/architecture/test_service_api_conformance.py``).

The dataclasses (``BotWsConnectionInfoResponse``, ``HttpConnectionInfo``,
``Storage``, ``BotDeployConfig``, ``MountPointEntry``, ``BotConfig``) and the
``BaasServiceError`` hierarchy are defined here and imported by callers.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Optional
import base64
import json
import re
import time
import uuid
from urllib.parse import quote

import httpx
from agentclaw.community.core.service_bot.services.baas_api_response import (
    BaasApiResponseError,
    read_baas_bot_api_envelope,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotDestroyInProgressError,
    BaasBotNotFoundError,
    BaasDeviceRetryError,
    BaasNoActiveDevicesError,
    BaasNoDevicesFoundError,
    BaasPublishNotFoundError,
    BaasServiceError,
    BaasTransientServiceError,
)
from agentclaw.community.core.caller_identity.credential import (
    CALLER_CREDENTIAL_REQUEST_INVALID,
    CALLER_OUTBOUND_INVALID,
    CALLER_OUTBOUND_UPDATE_FAILED,
    CALLER_TARGET_AMBIGUOUS,
    CALLER_TARGET_NOT_FOUND,
    CallerCredentialError,
    CallerToken,
)
from agentclaw.community.core.bot_management.errors import BotLookupAmbiguousError

from agentclaw.community.plugin_api.http_client import HttpClient
from agentclaw.community.plugin_api.secret_resolver import SecretResolver
from agentclaw.community.core.service_bot.services.deploy.provider_resolver import (
    DEFAULT_DEVICE_PROVIDER,
    resolve_device_provider,
)
from agentclaw.community.core.service_bot.services.deploy.engine_ext_stage import (
    with_current_teclaw_owner,
)
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.log import get_logger
from agentclaw.community.utils.runtime_list_timing import mark
from agentclaw.community.core.workspace.constants import DEFAULT_ENGINE_TYPE
from agentclaw.community.core.workspace.engine_sandbox import EngineSandboxRegistry

from agentclaw.community.core.devices.errors import (
    DEAD_DEVICE_ERROR_CODE as _DEAD_DEVICE_ERROR_CODE,
    safe_baas_error_code,
)
from agentclaw.community.core.devices.protocols import StoragePathProtocol
from agentclaw.community.core.service_bot.services.deploy.deploy_config_composer import (
    BotDeployContext,
    DeployConfigComposer,
)
# Re-exported: ``Storage`` and ``MountPointEntry`` were defined here before the
# composer seam moved them next to the strategies that build them. Importing
# them from this module still works.
from agentclaw.community.core.service_bot.services.deploy.deploy_models import (
    MountPointEntry,
    Storage,
    StorageType,
)
from agentclaw.community.core.devices.services.sandbox_overrides import (
    InvalidSandboxOverridesError,
    SandboxOverrides,
)

from agentclaw.community.kernel.device_dto import (
    HeaderOperationRule,
    OutBoundOperationRule,
    ResourceSpecification,
)

if TYPE_CHECKING:
    from agentclaw.community.core.devices.repository.record import DeviceBindingRecord
    from agentclaw.community.core.bot_startup_script.protocols import (
        StartupScriptReaderProtocol,
    )
    from agentclaw.community.plugin_api.outbound_rules import OutboundRuleProvider
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from agentclaw.community.core.repository.protocols.devices import DeviceBindingRepository
    from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
    from agentclaw.community.core.system_config.service import SystemConfigService
    from agentclaw.community.core.common_config import CommonWhiteListService

logger = get_logger()


def _is_html_response(text: str) -> bool:
    """Return True when *text* looks like an HTML document rather than a
    structured API payload (JSON / plain-text error)."""
    stripped = text.strip().lower()
    return stripped.startswith("<!doctype") or stripped.startswith("<html")


def _sanitize_baas_error_text(
    status_code: int, text: str, *, prefix: str = "BaaS API error"
) -> str:
    """Produce a short error summary for a BaaS HTTP error response.

    When the body is HTML (gateway-level rejection before reaching BaaS),
    we avoid embedding the raw HTML into the error message.
    """
    if _is_html_response(text):
        snippet = text.strip()[:200]
        return (
            f"{prefix}: {status_code} (HTML response from gateway — "
            f"BaaS may be unreachable; preview: {snippet!r})"
        )
    # Truncate very long non-HTML bodies (e.g. large JSON dumps) to keep
    # error messages readable.
    if len(text) > 500:
        text = text[:500] + "..."
    return f"{prefix}: {status_code} - {text}"


ENGINE_DIR_MOUNT_WHITELIST_BUSINESS_CODE = "nas_mount"

#: Where the per-bot startup script's output is captured (issue #926).
#:
#: The body itself goes to a ``mktemp`` file and is removed after the run. Two
#: reasons it must not be a fixed path under /home/admin: that directory is
#: NAS-mounted for many bots, so a fixed path would persist a plaintext body
#: across restarts and outlive a DELETE of the script; and an unpredictable
#: name owned by ``admin`` cannot be pre-created by anyone else.
STARTUP_SCRIPT_LOG = "/home/admin/logs/startup_script.log"

#: Separates the platform boot chain from the per-bot user stage, and the marker
#: log redaction splits on so the platform half stays readable.
_USER_STAGE_MARKER = "\n__OCB_RC=$?\n"

ENGINE_DIR_MOUNT_WHITELIST_PARAM_CODE = "engine_dir_mount_whitelist"


# 默认只读规则常量（deprecated）。
# 新链路请使用 EngineSandboxProvider.get_default_read_only_rules()。
# 保留该常量仅为渐进迁移期兼容，不应再被新的业务逻辑直接依赖。
DEFAULT_READ_ONLY_RULES = [
    {
        "path": "/home/admin/.openclaw/openclaw.json",
        "rule_type": "file",
    },
    {
        "path": "/home/admin/.openclaw/workspace/config/mcporter.json",
        "rule_type": "file",
    },
    {
        "path": "/home/admin/.openclaw/workspace/*.md",
        "rule_type": "glob",
    },
    {
        "path": "/home/admin/.mcporter/mcporter.json",
        "rule_type": "file",
    },
    {
        "path": "/home/admin/.openclaw/agents/*/agent/models.json",
        "rule_type": "glob",
    },
]



#: The encoded script body inside the emitted user stage — everything between
#: ``echo `` and `` | base64 -d``. Only this is redacted: the shell around it is
#: platform-authored and is what makes these log lines worth reading.
_ENCODED_BODY_RE = re.compile(r"echo ([A-Za-z0-9+/=]+) \| base64 -d")


def _elide_encoded_body(match: "re.Match[str]") -> str:
    """Replace an encoded body with its *decoded* size."""
    encoded = match.group(1)
    # 4 base64 chars per 3 bytes, minus padding — the caller's actual size.
    decoded_len = len(encoded) // 4 * 3 - encoded.count("=")
    return f"echo <startup script elided, {decoded_len} bytes> | base64 -d"


def _redact_payload_for_log(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Shallow copy of a create payload with the *script body* elided.

    ``after_create_cmd_hook`` is mostly the platform's own boot chain, which is
    exactly what someone reads these logs to debug — so everything the platform
    authored stays verbatim, including the ``if``/``fi``/``exit`` scaffolding
    around the user stage. Only the caller's encoded body is replaced: the
    published contract's "no secrets in a script body" is advice, not an
    enforcement mechanism, and these payloads are logged at INFO on every
    create, release and restart.

    A hook with no encoded body is returned unchanged, so this is a no-op for
    every bot without a script.

    **This covers this log only.** The same hook travels on to the device
    service, which logs ``rendered_hook[:1024]`` at INFO
    (``_device_service.py``) — and the encoded body usually starts inside that
    window, so its opening bytes are recoverable from *those* logs no matter
    what happens here. Redacting there would mean changing that service; until
    then the published contract says plainly that a body is logged in
    recoverable form, rather than implying this function makes it safe.
    """
    config = payload.get("config")
    if not isinstance(config, dict):
        return payload
    deploy = config.get("deploy_config")
    if not isinstance(deploy, dict):
        return payload

    hook = deploy.get("after_create_cmd_hook")
    if not isinstance(hook, str):
        return payload

    elided, count = _ENCODED_BODY_RE.subn(_elide_encoded_body, hook)
    if not count:
        return payload

    redacted = dict(payload)
    redacted["config"] = dict(config)
    redacted["config"]["deploy_config"] = {
        **deploy,
        "after_create_cmd_hook": elided,
    }
    return redacted


class BaasOutboundTargetError(ValueError):
    """Token target resolution failure with a stable, non-sensitive reason."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _is_no_active_devices_response(response: httpx.Response) -> bool:
    """Recognize only the trusted BaaS structured offline contract."""

    if response.status_code not in {404, 503}:
        return False
    try:
        payload = response.json()
    except (ValueError, TypeError):
        return False
    if not isinstance(payload, dict):
        return False
    detail = payload.get("detail")
    return isinstance(detail, dict) and detail.get("error") == "NO_ACTIVE_DEVICES"


def _is_no_devices_response(response: httpx.Response) -> bool:
    if response.status_code not in {404, 503}:
        return False
    try:
        payload = response.json()
    except (ValueError, TypeError):
        return False
    detail = payload.get("detail") if isinstance(payload, dict) else None
    return isinstance(detail, dict) and detail.get("error") == "NO_DEVICES_FOUND"


def _is_bot_not_found_response(response: httpx.Response) -> bool:
    """Recognize the BaaS structured "bot record is gone" 404 contract.

    The wss router answers with ``detail.error == "BOT_NOT_FOUND"``; the
    management/destroy endpoints report the same state as
    ``detail.error_code == "BOT_NOT_FOUND"`` (see ``destroy_bot``). A bot whose
    only records are non-ACTIVE (released/expired/unpublished) is an expected
    self-healing business state, not a service fault.
    """
    if response.status_code != 404:
        return False
    try:
        payload = response.json()
    except (ValueError, TypeError):
        return False
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if not isinstance(detail, dict):
        return False
    return (
        detail.get("error") == "BOT_NOT_FOUND"
        or detail.get("error_code") == "BOT_NOT_FOUND"
    )


@dataclass
class BotWsConnectionInfoResponse:
    """BAAS WebSocket connection info.

    Fields:
        ws_url: WebSocket 连接地址（仅 backend grt_chat / ws 链路使用）
        token: 认证 token
        target: 目标地址（agentclawproxy proxypass target，过渡期保留）
        expires_at: token 过期时间
        paas_device_id: PaaS device ID（= ac_entity_device_binding.device_id），
                        device 级 invoke-http 链路使用
        baas_base_url: BaaS HTTP API base URL，invoke-http 链路必需
        engine_port: VM 内 engine 服务端口（默认 20003），invoke-http
                     链路必需；relay 链路会传 18900
        tenant: 租户名称（透传自 effective_tenant），bot 级 invoke-http URL 构造必需
        bot_uuid: BaaS Bot UUID（= ac_entity_device_binding.device_id），
                  bot 级 invoke-http 链路必需；与 paas_device_id 来源相同，
                  但语义不同：bot_uuid 是逻辑 Bot 标识，paas_device_id 是
                  PaaS 设备实例标识
        a2a_base_url: 设备 A2A 面（agent-card / rpc）的权威 HTTP base，
                      浏览器直连可达；BaaS 沙箱平台未定义该地址时空串
                      （加性字段，旧 BaaS 不回此键同样落空串）
    """

    ws_url: str
    token: str
    target: str
    expires_at: str
    a2a_base_url: str = ""
    paas_device_id: str = ""
    baas_base_url: str = ""
    engine_port: int = 20003
    tenant: str = ""
    bot_uuid: str = ""
    a2a_auth: str = ""


@dataclass
class HttpConnectionInfo:
    """BaaS resolve_http_connection_info 解码后的结构。

    与 BotWsConnectionInfoResponse 等价但专用于 HTTP（不带 ws_url/expires_at），
    用于 plugin 直连 container adapter 的 file/skill/mcp/session/health 业务请求。
    plan-01 引入；BaaS 端 endpoint 见 BaaS commit 9d4622c1e。
    """

    http_url: str
    """完整 HTTP URL（如 "http://10.0.0.1:20010"），已含 scheme + host + port。"""
    token: str
    """adapter 校验用的 openclawToken。"""
    target: str = ""
    """agentclawproxy proxypass target，格式 ``{TYPE}_{device_id}@{template}:{port}``
    （如 ``TECLAW_b_01...@4:20003``）。teclaw 投递从中取 device_id 作为容器内 bot_id。"""


@dataclass
class BotDeployConfig:
    """Bot 部署配置。

    Args:
        after_create_cmd_hook: Lifecycle hook: shell script executed after PaaS device creation
        after_create_hook_wait_seconds: Wait time for after_create_cmd_hook execution in seconds
        before_destroy_cmd_hook: Lifecycle hook: shell script executed before PaaS device destruction
        before_destroy_hook_wait_seconds: Wait time for before_destroy_cmd_hook execution in seconds
        mount_points: OSS 挂载点配置列表
        teclaw_bot_config: Composed bot config artifact (BotConfigArtifact,
            serialized) for the teclaw (pull-based) container. Rides inside
            ``deploy_config`` so secbaas reads it as
            ``DeployConfig.teclaw_bot_config`` and forwards it to the external
            container (non-mount delivery). ``None`` for ARCA/baas bots, which
            deliver config via NAS mount instead. (Wire field name confirmed
            with the BaaS owner 2026-06-08: ``teclaw_bot_config``, not
            ``config_artifact`` — the internal value is still ``config_artifact``.)
        user_id: 创建者 user_id (= owner_id),BaaS 侧按 user_id+tc_bot_id 唯一确定 workspace 目录
        tc_bot_id: TeamClaw bot_id (= bolt_id),BaaS 侧按 user_id+tc_bot_id 唯一确定 workspace 目录
    """
    after_create_cmd_hook: str | None = None
    after_create_hook_wait_seconds: int = 300
    before_destroy_cmd_hook: str | None = None
    before_destroy_hook_wait_seconds: int = 300
    mount_points: List["MountPointEntry"] | None = None
    ttl_in_minutes: int = 1440
    outbound_operation_rule: OutBoundOperationRule | None = None
    storage: Storage | None = None
    teclaw_bot_config: Dict[str, Any] | None = None
    user_id: str | None = None
    tc_bot_id: str | None = None
    envs: Dict[str, Any] | None = None
    engine_type: str | None = None
    resource_spec: ResourceSpecification | None = None
    docker_image: str | None = None
    # Existing BaaS ARCA metadata channel. Used only by singlebox to carry the
    # runtime identity; ``None`` keeps the wire field absent everywhere else.
    arca_metadata: Dict[str, str] | None = None

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典格式。"""
        result = {
            "after_create_cmd_hook": self.after_create_cmd_hook,
            "after_create_hook_wait_seconds": self.after_create_hook_wait_seconds,
            "before_destroy_cmd_hook": self.before_destroy_cmd_hook,
            "before_destroy_hook_wait_seconds": self.before_destroy_hook_wait_seconds,
        }
        if self.mount_points:
            result["mount_points"] = [mp.to_dict() for mp in self.mount_points]
        if self.ttl_in_minutes is not None:
            result["ttl_in_minutes"] = self.ttl_in_minutes
        if self.outbound_operation_rule is not None:
            # OutBoundOperationRule 转 dict
            result["outbound_operation_rule"] = {
                "header_operation_rules": [
                    {
                        "domains": rule.domains,
                        "action": rule.action,
                        "header_name": rule.header_name,
                        "value": rule.value,
                        "placeholder": getattr(rule, 'placeholder', None),
                    }
                    for rule in self.outbound_operation_rule.header_operation_rules
                ]
            }
        if self.storage is not None:
            result["storage"] = self.storage.to_dict()
        if self.teclaw_bot_config is not None:
            # Teclaw container delivery: the composed artifact rides inside
            # deploy_config so secbaas reads it as DeployConfig.teclaw_bot_config
            # (a top-level create_bot field would be dropped by extra="ignore").
            result["teclaw_bot_config"] = self.teclaw_bot_config
        if self.user_id is not None:
            result["user_id"] = self.user_id
        if self.tc_bot_id is not None:
            result["tc_bot_id"] = self.tc_bot_id
        if self.envs is not None:
            result["envs"] = self.envs
        if self.resource_spec is not None:
            spec_dict = {
                "cpu": self.resource_spec.cpu,
                "memory": self.resource_spec.memory,
            }
            if self.resource_spec.disk is not None:
                spec_dict["disk"] = self.resource_spec.disk
            result["resource_spec"] = spec_dict
        if self.docker_image is not None:
            result["docker_image"] = self.docker_image
        if self.engine_type is not None:
            result["engine_type"] = self.engine_type
        if self.arca_metadata is not None:
            result["arca_metadata"] = self.arca_metadata
        return result


@dataclass
class BotConfig:
    """Bot 配置。

    Args:
        entity_id: 实体 ID
        entity_type: 实体类型
        deploy_config: 部署配置
    """
    entity_id: str = ""
    entity_type: str = "staff"
    auto_approve_publish: bool = False
    deploy_config: Optional[BotDeployConfig] = None
    publish_stage: Optional[str] = None
    trigger_source: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典格式。"""
        result = {
            "entity_id": self.entity_id,
            "entity_type": self.entity_type,
            "auto_approve_publish": self.auto_approve_publish,
        }
        if self.publish_stage is not None:
            result["publish_stage"] = self.publish_stage
        if self.trigger_source is not None:
            result["trigger_source"] = self.trigger_source
        if self.deploy_config:
            result["deploy_config"] = self.deploy_config.to_dict()
        return result


class BaasService:  # pragma: no cover
    """BaaS 服务 - 与 BaaS 层 API 交互。

    负责 BaaS 层相关的 API 调用，如创建 Bot 等。所有依赖由
    ``ServiceBotModule.baas_service`` 注入；环境差异（本地 vs 线上）由注入的
    ``HttpClient[baas]`` 承载，本类只有一个实现。

    Coverage: ``# pragma: no cover`` — the BaaS HTTP / sandbox-config body is
    real-integration code (binding resolution, payload builders, ARCA
    sandbox shaping) exercised by acceptance / 联调, not CI LOCAL line
    coverage. Carried over verbatim from the pre-demote ``ProdBaasService``
    (``@plugin_impl(Mode.PROD)``), which CI never instantiated. The contract
    is still enforced structurally by
    ``tests/architecture/test_service_api_conformance.py``, and the
    behavior-level unit / injection tests still run (respx-mocked) for
    regression — they just don't count toward CI line coverage.
    """

    def __init__(
        self,
        baas_api_base: str,
        tenant: str,
        template_uuid: str,
        bot_repo: "BotRepository",
        bot_publish_repo: "BotPublishRepositoryProtocol",
        system_config_service: "SystemConfigService",
        storage_path: StoragePathProtocol,
        device_binding_repo: "DeviceBindingRepository",
        default_ttl_minutes: int,
        sandbox_registry: EngineSandboxRegistry,
        http_client: HttpClient,
        general_http_client: HttpClient,
        secret_resolver: SecretResolver,
        common_whitelist_service: "CommonWhiteListService",
        outbound_rule_provider: "OutboundRuleProvider",
        startup_script_reader: "StartupScriptReaderProtocol",
        deploy_composer: DeployConfigComposer,
        personal_bot_template_uuid: Optional[str] = None,
        theta_master_key_secret: str = "",
        runtime_identity_metadata: bool = False,
    ):
        """初始化 BaasService。

        所有依赖均由 ``ServiceBotModule.baas_service`` 注入 — 不再支持
        手动构造时省略参数（DI 已保证一定提供）。

        ``http_client`` is the baas-qualified :class:`HttpClient` (``base_url=<baas gateway>``);
        control-plane calls (lifecycle API against the BaaS gateway) pass **relative paths**
        (e.g. ``/api/v1/bots``); the base_url from the client is prepended automatically.

        ``general_http_client`` is the general-qualified :class:`HttpClient`
        (``base_url=""``); used by ``invoke_http`` to pass the full runtime
        container URL returned by BaaS (host varies per call). It is required —
        callers must inject a distinct general-qualified client; falling back to
        ``http_client`` (baas-qualified, ``base_url=<baas gateway>``) would mix
        two clients with incompatible ``base_url`` semantics when ``invoke_http``
        passes a full absolute URL.

        ``baas_api_base`` is now only used for the ``baas_base_url`` field in
        :class:`BotWsConnectionInfoResponse` — it no longer prefixes request paths.

        ``personal_bot_template_uuid``: poolab personal-bot template UUID;
        used by :meth:`_build_personal_bot_payload`. None 时该方法会主动 raise，
        caller 通过 ``template_uuid`` 参数显式传也可。

        ``deploy_composer``: the runtime-specific half of the create-bot
        payload — ``after_create_cmd_hook``, ``mount_points`` and ``storage``.
        ``ManagedDeployConfigComposer`` composes what the managed bot image
        expects; a deployment running a different image (the open-source engine
        on ACK/ECI) selects its own. Everything else about the payload is
        deployment-independent and stays here.

        ``secret_resolver``: Mist secret 解析插件 (Rule 20)。DI 装配时由
        ``ServiceBotModule.baas_service`` 注入: prod → ProdSecretResolver (走
        layotto/Mist); singlebox / pytest → LocalSecretResolver (返 None
        → token 退化为空字符串,BaaS LocalPaasService 无视 outbound rule)。
        None (仅旧测试构造时省略) → 走 layotto 老路径,仅 prod 可用。
        """
        self._baas_api_base = baas_api_base
        self._http = http_client
        self._general_http = general_http_client
        self._tenant = tenant
        self._template_uuid = template_uuid
        self._personal_bot_template_uuid = personal_bot_template_uuid
        self._device_binding_repo = device_binding_repo
        self._bot_repo = bot_repo
        self._bot_publish_repo = bot_publish_repo
        self._system_config_service = system_config_service
        self._storage_path = storage_path
        self._default_ttl_minutes = default_ttl_minutes
        self._sandbox_registry = sandbox_registry
        self._secret_resolver = secret_resolver
        self._common_whitelist_service = common_whitelist_service
        self._outbound_rule_provider = outbound_rule_provider
        self._theta_master_key_secret = theta_master_key_secret
        # Singlebox-only: carry bot identity through the existing BaaS ARCA
        # metadata channel. Disabled for every default deployment.
        self._runtime_identity_metadata = runtime_identity_metadata
        # Which container this deployment runs: the boot chain, the mounts and
        # the storage volume of every bot it creates. Selected once in the
        # composition root from ``baas.deploy_runtime``.
        self._deploy_composer = deploy_composer
        # Per-bot startup script (issue #926). Resolved here rather than passed
        # down by each caller: _build_create_bot_payload is reached from create,
        # from service-bot release, and from upgrade_bot (restart), and a script
        # can only be written *after* a bot exists — so restart is the path that
        # actually delivers it. Threading a parameter through every caller is
        # how that path gets missed.
        #
        # Required, not optional. An optional reader means any composition that
        # forgets to wire it still constructs, and then every start silently
        # skips a stored script — the same invisible-unprovisioned failure this
        # feature guards against elsewhere. Required, that mistake is a
        # TypeError naming the argument at construction.
        self._startup_script_reader = startup_script_reader

    def post_bots_api(
        self,
        path: str,
        payload: Dict[str, Any],
        action: str,
    ) -> Dict[str, Any]:
        """发送 POST 请求到 BaaS Bot API，处理响应和错误码。

        公开接口，供 DesktopBotService 等外部调用方自行构建 payload 后使用。

        Args:
            path: API 相对路径（base_url 由注入的 HttpClient 提供）
            payload: 请求体
            action: 操作名称，用于日志

        Returns:
            BaaS 层返回的 data 字段

        Raises:
            BaasServiceError: API 返回非零 code，或响应 JSON/结构无效
        """
        try:
            result = self._post_bots_api(path=path, payload=payload, action=action)
        except BaasApiResponseError as exc:
            raise BaasServiceError("BaaS API returned an invalid response") from exc
        if not isinstance(result, dict):
            raise BaasServiceError("BaaS API returned invalid response data")
        return result

    def _get_bots_api(
        self,
        path: str,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        log_response: bool = True,
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        """发送 GET 请求到 BaaS Bot API，处理响应和错误码（内部实现）。

        ``params`` 为额外 query 参数，与 ``{"tenant": ...}`` 合并；不传时
        行为与原先一致（只带 tenant）。
        """
        merged_params: Dict[str, Any] = {"tenant": self._tenant}
        if params:
            merged_params.update(params)
        response = self._http.get(
            path,
            params=merged_params,
            timeout=timeout,
        )
        response.raise_for_status()

        response_data = response.json()

        if log_response:
            logger.info(f"[BaasService.{action}] BaaS raw response: %s", response_data)

        if response_data.get("code") != 0:
            message = response_data.get("message", "Unknown error") if log_response else "request failed"
            raise BaasServiceError(f"BaaS API error: {message}")

        result = response_data.get("data", {})
        if log_response:
            logger.info(f"[BaasService.{action}] Success: {result}")

        return result

    def _post_bots_api(
        self,
        path: str,
        payload: Dict[str, Any],
        action: str,
        tenant: Optional[str] = None,
    ) -> Dict[str, Any]:
        """发送 POST 请求到 BaaS Bot API，处理响应和错误码（内部实现）。

        ``path`` 应为前导斜杠的相对路径（如 ``/api/v1/bots``）；base_url 由
        ``self._http``（baas-qualified HttpClient）自动拼接。``tenant`` 留空时使用
        ``self._tenant``（多实例重启等场景可显式覆盖）。
        """
        response = self._http.post(
            path,
            params={"tenant": tenant or self._tenant},
            json=payload,
            timeout=30.0,
        )
        response.raise_for_status()

        response_data = read_baas_bot_api_envelope(response.json, action=action)
        result = response_data.get("data", {})
        logger.info("[BaasService.%s] Success: %s", action, result)
        return result

    @staticmethod
    def _normalize_migration_path_for_mount(
            migration_path: str,
            mount_home_dir_storage: bool,
    ) -> str:
        if mount_home_dir_storage:
            return migration_path.replace("/home/admin", "/opt", 1)
        if migration_path.startswith("/opt"):
            return migration_path.replace("/opt", "/home/admin", 1)
        return migration_path

    def _resolve_service_bot_resource_spec(
        self, ext: dict | None
    ) -> ResourceSpecification | None:
        """从 ac_bots.ext 的 service_bot_config 解析沙箱规格。

        cpu/memory 必须同时成功转 int 才生效；任一缺失/为空/转换失败 → None（整组不传）。
        disk 可选，单独缺失/非法不影响 cpu/memory。
        """
        if not ext or not isinstance(ext, dict):
            return None
        sbc = ext.get("service_bot_config")
        if not isinstance(sbc, dict):
            return None
        try:
            cpu = int(sbc["cpu"])
            memory = int(sbc["memory"])
        except (KeyError, ValueError, TypeError):
            return None
        kwargs: dict = {"cpu": cpu, "memory": memory}
        disk = sbc.get("disk")
        if disk is not None:
            try:
                kwargs["disk"] = int(disk)
            except (ValueError, TypeError):
                pass
        return ResourceSpecification(**kwargs)

    def get_device_template(self, template_uuid: str) -> Dict[str, Any]:
        """Query the existing tenant-scoped template API without logging credentials."""
        from urllib.parse import quote

        return self._get_bots_api(
            path=f"/api/v1/device-templates/{quote(template_uuid, safe='')}",
            action="get_device_template",
            log_response=False,
        )

    def _build_create_bot_payload(
        self,
        bot: Dict[str, Any],
        owner_id: str,
        request_id: str,
        device_count: int,
        migration_path: str,
        agent_pass_token: str = "",
        mount_path: Optional[str] = None,
        machine_id: Optional[str] = None,
        template_uuid: Optional[str] = None,
        stage: str | None = None,
        version: str = "1",
        auto_approve_publish: bool = True,
        extra_envs: Optional[Dict[str, Any]] = None,
        template_config: Optional[Dict[str, Any]] = None,
        mount_home_dir_storage: bool | None = None,
        ext_info: Optional[Dict[str, Any]] = None,
        startup_script: str | None = None,
        storage_type: StorageType | None = None,
        in_place: bool = False,
    ) -> Dict[str, Any]:
        """构建创建 Bot 的请求体。

        包含：
        - 构建 sandbox 成功后执行的命令
        - 构建实例销毁前置hook命令
        - 构建部署配置
        - 构建配置
        - 构建请求体

        Args:
            bot: Bot 信息字典，包含: bot_id, bot_name, entity_id, entity_type, bot_desc, active_engine
            owner_id: 创建者 ID
            request_id: 请求 ID
            device_count: 设备数量
            migration_path: Bot 实例迁移后的目录路径
            mount_path: 用户自定义 NAS 挂载路径（可选）
            machine_id: 目标设备节点 ID（可选，指定部署机器）
            agent_pass_token: Agent 授权码，用于重启后写入沙箱 credentials
            stage: 发布阶段；None 时不向启动脚本传 --stage
            version: 发布版本
            auto_approve_publish: 是否由 BaaS 创建后自动审批发布单
            extra_envs: 追加写入容器的环境变量
            template_config: 上层选择 template 时携带的沙箱覆写配置
            mount_home_dir_storage: 是否使用 home 目录 NAS；None 时由底层挂载逻辑按白名单解析
            ext_info: Optional[Dict[str, Any]] = None,

        Returns:
            请求体字典
        """
        # 从 bot 对象提取信息
        bot_id = bot.get("bot_id", "")
        name = bot.get("bot_name", bot.get("bot_id", ""))
        entity_id = bot.get("entity_id", "")
        entity_type = bot.get("entity_type", "staff")
        description = bot.get("bot_desc")
        engine = bot.get("active_engine", DEFAULT_ENGINE_TYPE)
        bot_type = bot.get("bot_type", "personal")

        # 根据白名单选择挂载本地 session 目录或 home 目录到远端 NAS。
        # 整条 payload 链路只查询一次白名单，start_cmd 与 storage 共用同一结果；
        # 未命中或读取异常时默认沿用 session 目录，保证灰度切换安全。
        # Resolved once, before anything reads it: the migration path is
        # rewritten according to it, and the composer is handed the decision
        # rather than the whitelist. The mount and storage builders used to
        # each re-ask on a ``None``, so one payload could make three reads.
        #
        # A caller that states the answer keeps it. That is a change only in
        # theory: this used to re-resolve whenever ``migration_path`` was set,
        # overriding the caller — but every caller that passes the flag
        # (bot_service restart, baas_device_service allocate) passes an empty
        # migration path, so the override never fired.
        if mount_home_dir_storage is None:
            mount_home_dir_storage = self._should_mount_home_dir_storage(
                owner_id=owner_id,
                bot_id=bot_id,
            )

        if migration_path:
            migration_path = self._normalize_migration_path_for_mount(
                migration_path=migration_path,
                mount_home_dir_storage=mount_home_dir_storage,
            )

        # Per-bot startup script. No production caller passes one — create,
        # release, restart and both device services all take the ``None`` branch
        # — so resolving here is what makes every one of those paths deliver the
        # script. The parameter exists for tests that pin an exact body; keep it
        # honest by not reading it as evidence of a live caller.
        if startup_script is None:
            startup_script = self._resolve_startup_script(
                entity_id=entity_id, bot_id=bot_id
            )

        # 一次成形，三个 composer 方法共用：同一个容器的同一份描述。
        deploy_ctx = BotDeployContext(
            in_place=in_place,
            bot_id=bot_id,
            owner_id=owner_id,
            entity_id=entity_id,
            entity_type=entity_type,
            bot_type=bot_type,
            engine=engine,
            migration_path=migration_path,
            mount_home_dir_storage=mount_home_dir_storage,
            stage=stage,
            version=version,
            default_tag=(ext_info or {}).get("default_tag"),
            mount_path=mount_path,
            ext_info=ext_info,
            storage_type=storage_type,
            env=bot.get("env") or "",
        )

        deploy_ctx = self._deploy_composer.prepare_context(deploy_ctx)

        # 构建 sandbox 成功后执行的命令
        start_up_cmd = self._compose_start_command(
            deploy_ctx, startup_script=startup_script
        )

        # 构建实例销毁前置hook命令
        destroy_cmd = self._get_destroy_cmd()

        # 挂载点与 storage 由 deploy composer 按本部署的容器形态决定。
        mount_points = self._deploy_composer.build_mount_points(deploy_ctx)

        # ``None`` ⇒ 该部署不挂 storage，BotDeployConfig.to_dict 直接不带该字段。
        storage = self._deploy_composer.build_storage(deploy_ctx)
        logger.info(
            "[BaasService] event=payload_prepared bot_id=%s entity_id=%s request_id=%s template_uuid=%s storage_type=%s storage_id=%s mount_path=%s",
            bot_id, entity_id, request_id,
            template_uuid if template_uuid is not None else self._template_uuid,
            storage.type if storage is not None else "none",
            storage.storage_id if storage is not None else None,
            storage.path if storage is not None else None,
        )
        # 引擎专属模板字段在 strategy 内集中消费；下游只接收通用 dict。
        from agentclaw.community.core.bot_management.engines import resolve_provisioning

        provisioning_ctx, provisioning_strategy = resolve_provisioning(
            bot_id=bot_id,
            owner_id=owner_id,
            bot_type=bot_type,
            active_engine=engine,
            template_type=bot.get("template_type"),
            template_config=template_config,
        )
        extra_properties = provisioning_strategy.build_extra_properties(
            provisioning_ctx,
            secret_resolver=self._secret_resolver,
            theta_master_key_secret=self._theta_master_key_secret,
        )

        # 构建出站操作规则
        outbound_operation_rule = self._build_outbound_operation_rule(
            bot_id,
            owner_id,
            agent_pass_token,
            engine_type=engine,
            extra_properties=extra_properties,
        )

        # 从 ac_bots.ext.service_bot_config 解析沙箱规格（cpu/memory 缺一则整组不传）
        resource_spec = self._resolve_service_bot_resource_spec(bot.get("ext"))
        if resource_spec is not None:
            logger.info(
                f"[BaasService._build_create_bot_payload] resource_spec applied: "
                f"bot_id={bot_id}, cpu={resource_spec.cpu}, "
                f"memory={resource_spec.memory}, disk={resource_spec.disk}"
            )
        else:
            logger.info(
                f"[BaasService._build_create_bot_payload] no resource_spec: bot_id={bot_id}"
            )

        envs, resource_spec, docker_image = self._resolve_deploy_envs_spec_image(
            engine=engine,
            extra_envs=extra_envs,
            template_config=template_config,
            resource_spec=resource_spec,
        )

        local_runtime_identity = (
            {"entity_id": entity_id, "entity_type": entity_type}
            if self._runtime_identity_metadata
            else None
        )

        # 构建部署配置
        # user_id / tc_bot_id: BaaS 侧按 user_id+tc_bot_id 唯一确定 workspace 目录
        # (与 desktop_bot_service._build_create_bot_payload 同款姿势)
        deploy_config = BotDeployConfig(
            after_create_cmd_hook=start_up_cmd,
            # NOTE: this does not bound the hook. BaaS threads it into
            # dispatch_start_hook as ``hook_timeout`` and then ignores it
            # (``# noqa: ARG001 - kept for API compatibility``); the wrapper is
            # nohup'd and runs unbounded. The per-bot startup script stage is
            # currently unbounded too (its ``timeout`` wrapper was removed), so
            # nothing caps a start that runs a long script — the publish poller
            # gives up at _CREATE_PUBLISH_TIMEOUT_SECONDS while the start keeps
            # running.
            after_create_hook_wait_seconds=10,
            before_destroy_cmd_hook=destroy_cmd,
            before_destroy_hook_wait_seconds=10,
            mount_points=mount_points,
            ttl_in_minutes=self._default_ttl_minutes,
            outbound_operation_rule=outbound_operation_rule,
            storage=storage,
            user_id=owner_id or None,
            tc_bot_id=bot_id or None,
            envs=envs,
            resource_spec=resource_spec,
            docker_image=docker_image,
            arca_metadata=local_runtime_identity,
        )

        # 构建配置
        config = BotConfig(
            entity_id=entity_id,
            entity_type=entity_type,
            auto_approve_publish=auto_approve_publish,
            deploy_config=deploy_config,
            publish_stage=stage,
            trigger_source=(ext_info or {}).get("trigger_source"),
        )

        # 构建请求体
        payload = {
            "name": name,
            "template_uuid": template_uuid if template_uuid is not None else self._template_uuid,
            "device_count": device_count,
            "operator": owner_id,
            "request_id": request_id,
        }

        if machine_id:
            payload["machine_id"] = machine_id

        if description:
            payload["description"] = description

        # 添加 config
        payload["config"] = config.to_dict()

        return payload

    def _resolve_deploy_envs_spec_image(
        self,
        *,
        engine: str,
        extra_envs: Optional[Dict[str, Any]],
        template_config: Optional[Dict[str, Any]],
        resource_spec: Any,
    ) -> tuple[Dict[str, Any], Any, Optional[str]]:
        """Resolve the deploy config's ``(envs, resource_spec, docker_image)``.

        Base envs carry the engine; ``extra_envs`` and any validated
        ``template_config`` sandbox overrides (image/spec/envs) layer on top. Old
        Arca used ``template_config`` to override the template's default image,
        spec, and envs; the BaaS Docker template's image-override field is
        ``docker_image``. Returns the possibly-overridden triple.
        """
        envs = {"AGENTCLAW_ENGINE": engine}
        if extra_envs:
            envs.update(extra_envs)
        layout_keys = {
            "AGENTCLAW_SKILLS_LAYOUT",
            "AGENTCLAW_SKILLS_LAYOUT_CONTRACT_VERSION",
            "AGENTCLAW_SKILLS_LAYOUT_PHASE",
        }
        layout_envs = {
            key: value
            for key, value in envs.items()
            if key in layout_keys
        }

        docker_image = None
        overrides = SandboxOverrides.from_template_config(template_config)
        if not overrides.is_empty():
            try:
                overrides.validate()
            except InvalidSandboxOverridesError as e:
                raise BaasServiceError(f"沙箱覆写参数校验失败: {e}") from e

            envs = overrides.merged_envs(envs)
            # Layout selection is a persisted platform decision.  Template
            # envs may extend the sandbox but cannot rewrite that authority.
            for key in layout_keys:
                envs.pop(key, None)
            envs.update(layout_envs)
            if overrides.resource_spec is not None:
                resource_spec = overrides.resource_spec
            if overrides.image is not None:
                docker_image = overrides.image

        return envs, resource_spec, docker_image

    def create_bot(
        self,
        bot: Dict[str, Any],
        owner_id: str,
        request_id: str,
        device_count: int = 1,
        migration_path: Optional[str] = None,
        agent_pass_token: str = "",
        mount_path: Optional[str] = None,
        machine_id: Optional[str] = None,
        template_uuid: Optional[str] = None,
        stage: str = PublishStage.ONLINE.value,
        version: str = "1",
        auto_approve_publish: bool = True,
        ext_info: Optional[Dict[str, Any]] = None,
        extra_envs: Optional[Dict[str, Any]] = None,
        template_config: Optional[Dict[str, Any]] = None,
        in_place: bool = False,
    ) -> Dict[str, Any]:
        """调用 BaaS 层 API 创建 Bot。

        参考: /Users/pingwu/teamclaw/secbaas/docs/API.md

        Args:
            bot: Bot 信息字典，包含: bot_name, entity_id, entity_type, bot_desc, active_engine
            owner_id: 创建者 ID
            request_id: 请求 ID（32-64字符，字母/数字/连字符/下划线）
            device_count: 设备数量
            migration_path: Bot 实例迁移后的目录路径
            mount_path: 用户自定义 NAS 挂载路径（可选）
            machine_id: 目标设备节点 ID（可选，指定部署机器）
            template_uuid: 模板 UUID（可选，不传则使用默认模板）
            agent_pass_token: Agent 授权码，用于重启后写入沙箱 credentials
            stage: str = PublishStage.ONLINE.value,
            version: str = "1",发布版本
            auto_approve_publish: 是否由 BaaS 创建后自动审批发布单
            ext_info: Bot 额外信息
            template_config: 沙箱覆写配置（镜像/规格/envs）

        Returns:
            BaaS 层返回的 Bot 信息，包含：
            - bot_uuid: Bot UUID
            - publish_id: 发布工作流 ID

        Raises:
            BaasServiceError: 创建失败
        """
        # migration_path 兼容性处理（2026-06-05 singlebox 改造）：
        # - 服务 bot caller（bot_build_service.release / upgrade）将 migration_path 声明为
        #   必填位置参数，且来源是 build() 生成的非空 NAS 路径 /home/admin/nfs/bot-data/{ver}/...，
        #   永远非空，不受本块影响。
        # - singlebox 个人 bot caller（local_device_service._do_allocate）不传此参数，
        #   默认 None,本地无"上一版本数据迁移"概念。
        # 处理策略:
        #   * None  → 转为空字符串透传，由容器内 start_service.sh 兼容空 --source_dir 跳过迁移
        #     （兼容由 BaaS 同学在容器侧脚本里做）
        #   * ""    → 视为调用方 bug（显式传空字符串），主动 raise 报错
        if migration_path is None:
            migration_path = ""
        elif not migration_path:
            # 只可能是显式传了非 None 但 falsy 的值（如空字符串以外的奇怪类型）
            raise BaasServiceError(
                "migration_path is empty; pass None to skip or a real path string"
            )

        name = bot.get("bot_name", bot.get("bot_id", ""))
        logger.info(
            f"[BaasService.create_bot] "
            f"Creating bot in BaaS: name={name}, owner_id={owner_id}, request_id={request_id}"
        )

        # 构建请求体
        payload = self._build_create_bot_payload(
            bot=bot,
            owner_id=owner_id,
            request_id=request_id,
            device_count=device_count,
            migration_path=migration_path,
            agent_pass_token=agent_pass_token,
            mount_path=mount_path,
            machine_id=machine_id,
            template_uuid=template_uuid,
            stage=stage,
            version=version,
            auto_approve_publish=auto_approve_publish,
            ext_info=ext_info,
            extra_envs=extra_envs,
            template_config=template_config,
            in_place=in_place,
        )

        logger.info(
            f"[BaasService.create_bot] "
            f"Upgrading bot in BaaS: operator={owner_id}, request_id={request_id}, "
            f"payload={_redact_payload_for_log(payload)}"
        )

        try:
            return self._post_bots_api(
                path="/api/v1/bots",
                payload=payload,
                action="create_bot",
            )

        except httpx.HTTPStatusError as e:
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except BaasServiceError:
            raise
        except Exception as e:
            logger.error(
                f"[BaasService.create_bot] "
                f"Failed to create bot in BaaS: {e}"
            )
            raise BaasServiceError(f"Failed to create bot in BaaS: {e}")

    def create_teclaw_bot(
        self,
        bot: Dict[str, Any],
        owner_id: str,
        request_id: str,
        config_artifact: Dict[str, Any],
        *,
        template_uuid: str,
        device_count: int = 1,
        ttl_in_minutes: Optional[int] = None,
        stage: str | None = None,
    ) -> Dict[str, Any]:
        """Provision a **teclaw** (pull-based, non-mount) container via BaaS.

        Unlike :meth:`create_bot` (ARCA: requires ``migration_path`` + NAS mount
        points + boot hooks), teclaw delivers config through
        ``deploy_config.teclaw_bot_config`` — BaaS forwards the composed
        ``BotConfigArtifact`` to the external container (non-mount) and the
        container boots from it (owner-side contract). No NAS, no migration_path.

        Args:
            bot: Source Bot info (including current ``owner_id`` and immutable
                ``entity_id``); legacy callers may omit ``owner_id``.
            owner_id: Creator user id (operator).
            request_id: Request id (32-64 chars).
            config_artifact: Composed ``BotConfigArtifact`` (serialized) to hand
                to the container via ``deploy_config.teclaw_bot_config`` (the
                wire field; the param keeps the internal name).
            template_uuid: The **teclaw** template uuid (the container type is
                decided by secbaas from this template's config). Required — there
                is no ARCA-style default fallback for teclaw.
            device_count: Number of devices to provision.
            ttl_in_minutes: Optional device lifetime; defaults to the configured
                ARCA default ttl.
        Returns:
            BaaS response containing ``bot_uuid`` and ``publish_id``.

        Raises:
            BaasServiceError: Creation failed.
        """
        logger.info(
            "[BaasService.create_teclaw_bot] Creating teclaw bot in BaaS: "
            "name=%s, owner_id=%s, template_uuid=%s, request_id=%s",
            bot.get("bot_name", bot.get("bot_id", "")),
            owner_id,
            template_uuid,
            request_id,
        )
        payload = self._build_teclaw_payload(
            bot,
            owner_id,
            request_id,
            config_artifact,
            template_uuid=template_uuid,
            device_count=device_count,
            ttl_in_minutes=ttl_in_minutes,
            stage=stage,
        )
        return self._post_teclaw(
            path="/api/v1/bots",
            payload=payload,
            action="create_teclaw_bot",
        )

    def update_teclaw_bot(
        self,
        bot_uuid: str,
        bot: Dict[str, Any],
        owner_id: str,
        request_id: str,
        config_artifact: Dict[str, Any],
        *,
        template_uuid: str,
        device_count: int = 1,
        ttl_in_minutes: Optional[int] = None,
        stage: str | None = None,
    ) -> Dict[str, Any]:
        """Re-deliver a new frozen artifact to an existing **teclaw** container.

        The teclaw analogue of :meth:`upgrade_bot` (ARCA, ``migration_path``):
        POSTs ``/api/v1/bots/{bot_uuid}/update`` with the composed artifact in
        ``deploy_config.teclaw_bot_config`` (non-mount). Used by the publish
        re-publish / restart path. Returns ``{bot_uuid, publish_id}``.
        """
        logger.info(
            "[BaasService.update_teclaw_bot] Updating teclaw bot in BaaS: "
            "bot_uuid=%s, owner_id=%s, request_id=%s",
            bot_uuid,
            owner_id,
            request_id,
        )
        payload = self._build_teclaw_payload(
            bot,
            owner_id,
            request_id,
            config_artifact,
            template_uuid=template_uuid,
            device_count=device_count,
            ttl_in_minutes=ttl_in_minutes,
            stage=stage,
        )
        return self._post_teclaw(
            path=f"/api/v1/bots/{bot_uuid}/update",
            payload=payload,
            action="update_teclaw_bot",
        )

    def _build_teclaw_payload(
        self,
        bot: Dict[str, Any],
        owner_id: str,
        request_id: str,
        config_artifact: Dict[str, Any],
        *,
        template_uuid: str,
        device_count: int,
        ttl_in_minutes: Optional[int],
        stage: str | None = None,
    ) -> Dict[str, Any]:
        """Shape the create/update body for a teclaw (non-mount) container.

        Only the artifact rides in ``deploy_config`` — no mount_points /
        migration_path / boot hooks (those are ARCA-specific).
        Authorization follows the source Bot's current Owner, while the separate
        owner_id argument retains its existing operator/audit meaning.
        """
        deploy_config = BotDeployConfig(
            ttl_in_minutes=ttl_in_minutes or self._default_ttl_minutes,
            teclaw_bot_config=with_current_teclaw_owner(
                config_artifact, owner_id=bot.get("owner_id") or "",
            ),
        )
        config = BotConfig(
            entity_id=bot.get("entity_id", ""),
            entity_type=bot.get("entity_type", "staff"),
            # All-auto approval (#197): the teclaw create/update payloads used to
            # omit this (BotConfig default False), making the client-side approve
            # load-bearing. Under all-auto, BaaS approves server-side and every
            # client approve call is removed, so this must be True for both the
            # teclaw create and update paths (both build through here).
            auto_approve_publish=True,
            deploy_config=deploy_config,
            publish_stage=stage,
        )
        payload: Dict[str, Any] = {
            "name": bot.get("bot_name", bot.get("bot_id", "")),
            "template_uuid": template_uuid,
            "device_count": device_count,
            "operator": owner_id,
            "request_id": request_id,
            "config": config.to_dict(),
        }
        description = bot.get("bot_desc")
        if description:
            payload["description"] = description
        return payload

    def _post_teclaw(
        self, *, path: str, payload: Dict[str, Any], action: str
    ) -> Dict[str, Any]:
        """POST a teclaw create/update payload, normalizing errors to
        :class:`BaasServiceError`."""
        try:
            return self._post_bots_api(path=path, payload=payload, action=action)
        except httpx.HTTPStatusError as e:
            error = BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
            # Preserve the HTTP payload for structured extraction downstream:
            # BotBuildService._extract_baas_error_info reads ``.response.json()``
            # to classify errors like the 404 ``{"detail": {"error_code":
            # "BOT_NOT_FOUND"}}``. Dropping it here made the teclaw path unable
            # to take the gone-bot fallback (first-release / restart-recreate)
            # that the ARCA path (which re-raises the HTTPStatusError) has.
            error.response = e.response
            raise error from e
        except BaasServiceError:
            raise
        except Exception as e:
            logger.error("[BaasService.%s] failed: %s", action, e)
            raise BaasServiceError(f"{action} failed: {e}")

    def destroy_bot(
        self,
        bot_uuid: str,
        operator: str,
        request_id: str,
    ) -> Dict[str, Any]:
        """调用 BaaS 层 API 销毁 Bot。

        参考: /Users/pingwu/teamclaw/secbaas/docs/API.md

        Args:
            bot_uuid: Bot UUID
            operator: 操作者用户 ID
            request_id: 请求 ID（32-64字符，字母/数字/连字符/下划线）

        Returns:
            BaaS 层返回的信息，包含：
            - bot_uuid: Bot UUID
            - publish_id: 销毁工作流 ID
            - request_id: 请求 ID

        Raises:
            BaasServiceError: 销毁失败
            BaasBotDestroyInProgressError: 目标 Bot 的销毁已在进行中（重复/并发
                销毁命中 BaaS DESTROYING 状态保护；预期幂等拒绝，非新失败）
        """
        logger.info(
            f"[BaasService.destroy_bot] "
            f"Destroying bot in BaaS: bot_uuid={bot_uuid}, operator={operator}, request_id={request_id}"
        )

        payload = {
            "operator": operator,
            "request_id": request_id,
            # All-auto approval (#197): destroy previously relied on a client-side
            # approve after the call; under all-auto BaaS approves the DESTROY
            # workflow server-side and the client approve is removed.
            "auto_approve_publish": True,
        }

        logger.info(
            f"[BaasService.destroy_bot] "
            f"Upgrading bot in BaaS: bot_uuid={bot_uuid}, operator={operator}, request_id={request_id}, payload={payload}"
        )

        try:
            result = self._post_bots_api(
                path=f"/api/v1/bots/{bot_uuid}/destroy",
                payload=payload,
                action="destroy_bot",
            )
            logger.info(
                f"[BaasService.destroy_bot] "
                f"Bot destroy initiated: bot_uuid={bot_uuid}, publish_id={result.get('publish_id')}"
            )
            return result

        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                try:
                    payload = e.response.json()
                except ValueError:
                    payload = None
                detail = payload.get("detail") if isinstance(payload, dict) else None
                if isinstance(detail, dict) and detail.get("error_code") == "BOT_NOT_FOUND":
                    logger.info("[BaasService.destroy_bot] Target already absent: bot_uuid=%s", bot_uuid)
                    raise BaasBotNotFoundError("BaaS target Bot does not exist") from e
            if e.response.status_code == 400:
                # Expected idempotent rejection: the BaaS "Bot is already being
                # destroyed" guard fires whenever a duplicate/concurrent destroy
                # hits a Bot already in DESTROYING state (adjudicated as proper
                # behavior, not a service defect — see Dima 2026112400120909773).
                # The in-flight destroy owns the goal, so this is neither a fresh
                # failure nor CDO ONLINE_ERROR noise. Cross-repo contract: this
                # message string matches the guard in the BaaS repo
                # (apps/baas `raise ValueError("Bot is already being destroyed")`);
                # if the BaaS wording changes, this classification must follow,
                # otherwise it degrades back to the generic error path (safe: the
                # pre-fix behavior).
                try:
                    payload = e.response.json()
                except ValueError:
                    payload = None
                detail = payload.get("detail") if isinstance(payload, dict) else None
                if (
                    isinstance(detail, dict)
                    and detail.get("error_code") == "INVALID_REQUEST"
                    and "Bot is already being destroyed" in str(detail.get("message", ""))
                ):
                    logger.info(
                        "[BaasService.destroy_bot] Destroy already in progress "
                        "(duplicate or concurrent destroy suppressed): bot_uuid=%s",
                        bot_uuid,
                    )
                    raise BaasBotDestroyInProgressError(
                        "BaaS destroy already in progress for target Bot"
                    ) from e
            logger.error(
                f"[BaasService.destroy_bot] "
                f"{_sanitize_baas_error_text(e.response.status_code, e.response.text, prefix='HTTP error')}"
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            ) from e
        except BaasServiceError:
            raise
        except Exception as e:
            logger.error(
                f"[BaasService.destroy_bot] "
                f"Failed to destroy bot in BaaS: {e}"
            )
            raise BaasServiceError(f"Failed to destroy bot in BaaS: {e}")

    def is_physical_device_destroyed(self, *, provider_device_id: str) -> bool:
        """Read the pinned PaaS resource, including its template/tenant suffix.

        Only typed DEVICE_NOT_FOUND from the physical provider proves absence.
        A present (even stopped) resource or logical Bot deletion is not proof.
        Authentication, routing, transport and untyped 404 failures propagate.
        """
        if not provider_device_id:
            raise BaasServiceError("Physical device identity is required")
        try:
            self._get_bots_api(
                path=f"/api/v1/paas/devices/{quote(provider_device_id, safe='')}/info",
                action="physical_device_info", log_response=False,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                try:
                    body = exc.response.json()
                except ValueError:
                    body = None
                detail = body.get("detail") if isinstance(body, dict) else None
                if isinstance(detail, dict) and detail.get("error_code") == "DEVICE_NOT_FOUND":
                    return True
            raise
        return False

    def read_arca_probe_status(
        self, sandbox_id: str, *, timeout: float, info_only: bool = False,
    ) -> Literal["unreachable", "starting", "ready", "auth", "route_or_tenant", "unknown"]:
        """Resolve an exact physical target through the PaaS device-info contract."""
        path = f"/api/v1/paas/devices/{quote(sandbox_id, safe='@')}"
        try:
            response = self._http.get(f"{path}/info", timeout=timeout)
            if response.status_code in {401, 403, 407}:
                return "auth"
            body = response.json()
        except (httpx.HTTPError, ValueError):
            return "unknown"
        if not isinstance(body, dict):
            return "unknown"
        if response.status_code == 200 and body.get("code") == 0:
            data = body.get("data")
            if (
                not isinstance(data, dict)
                or str(data.get("platform", "")).lower() != "arca"
                or data.get("sandbox_id") != sandbox_id.split("@", 1)[0]
            ):
                return "route_or_tenant"
            status = str(data.get("status", "")).upper().rsplit(".", 1)[-1]
            if status in {"CREATING", "INITIALIZING", "PENDING", "STARTING"}:
                return "starting"
            if status in {"DESTROYED", "EXPIRED", "FAILED", "STOPPED"}:
                return "unreachable"
            if not info_only and status in {"ACTIVE", "RUNNING", "READY"}:
                return self._probe_arca_loopback(path, sandbox_id, timeout=timeout)
            return "unknown"
        return self._classify_arca_probe_error(
            response.status_code, body, sandbox_id, operation="get_device_info",
        )

    @staticmethod
    def _classify_arca_probe_error(
        status_code: int, body: object, sandbox_id: str, *, operation: str,
    ) -> Literal["unreachable", "route_or_tenant", "unknown"]:
        detail = body.get("detail") if isinstance(body, dict) else None
        if not isinstance(detail, dict):
            return "unknown"
        context = detail.get("context")
        code = detail.get("error_code")
        if code in {"TEMPLATE_NOT_FOUND", "CONFIG_INVALID"}:
            return "route_or_tenant"
        confirmed_loss = (status_code, code) == (502, _DEAD_DEVICE_ERROR_CODE) or (
            operation == "get_device_info" and (status_code, code) == (404, "DEVICE_NOT_FOUND")
        )
        if (
            confirmed_loss
            and isinstance(context, dict)
            and context.get("operation") == operation
            and context.get("platform_type") == "ARCA"
            and context.get("paas_device_id") == sandbox_id
        ):
            return "unreachable"
        return "unknown"

    def _probe_arca_loopback(
        self, path: str, sandbox_id: str, *, timeout: float,
    ) -> Literal["unreachable", "starting", "ready", "auth", "route_or_tenant", "unknown"]:
        # Keep the command fixed and read-only. The HTTP request has its own
        # timeout, and curl has an independent timeout inside the sandbox.
        cmd = (
            "curl --silent --show-error --max-time 2 --max-filesize 8192 "
            "--write-out '\\n%{http_code}' http://127.0.0.1:20003/readiness"
        )
        try:
            response = self._http.post(f"{path}/commands", json={"cmd": cmd}, timeout=timeout)
            if response.status_code in {401, 403, 407}:
                return "auth"
            body = response.json()
            if response.status_code != 200:
                return self._classify_arca_probe_error(
                    response.status_code, body, sandbox_id, operation="execute_command",
                )
            if not isinstance(body, dict) or body.get("code") != 0:
                return "unknown"
            result = body.get("data")
            if not isinstance(result, dict):
                return "unknown"
            exit_code = result.get("exit_code")
            if exit_code in (7, 28):
                return "unreachable"
            if exit_code != 0 or not isinstance(result.get("stdout"), str):
                return "unknown"
            readiness, _, status = result["stdout"].rstrip().rpartition("\n")
            if status in {"401", "403", "407"}:
                return "auth"
            if status in {"408", "502", "503", "504"}:
                return "unreachable"
            if status != "200":
                return "unknown"
            try:
                state = json.loads(readiness)
            except ValueError:
                return "unreachable"
            if isinstance(state, dict):
                if state.get("state") == "ready":
                    return "ready"
                if state.get("state") == "starting":
                    return "starting"
                if state.get("state") in ("failed", "engine_unavailable"):
                    return "unknown"
            return "unreachable"
        except (httpx.HTTPError, ValueError):
            return "unknown"

    def get_bot(
        self,
        bot_uuid: str,
        health_check: bool = False,
        engine_type: str = "",
        *,
        log_response: bool = True,
    ) -> Dict[str, Any]:
        """查询 BaaS 层 bot 详情 / 状态。

        Args:
            bot_uuid: bot 唯一标识
            health_check: True 时 BaaS 经 PaaS 层实时探活，刷新 devices 的
                status/health；False（默认）返回 DB 态，行为与原先一致。
            engine_type: 当前 bot 引擎类型；非空时作为 query 透传，留空则不传。
            log_response: False omits provider bodies and unsafe error details from logs.

        Returns:
            BaaS 层返回的 data 字段（含 ``devices[]``、``bot_uuid``、``status`` 等）。
        """
        if not bot_uuid:
            raise BaasServiceError("bot_uuid is required for get_bot")

        logger.info(
            f"[BaasService.get_bot] Getting bot in BaaS: bot_uuid={bot_uuid}, "
            f"tenant={self._tenant}, health_check={health_check}, engine_type={engine_type}"
        )

        params: Optional[Dict[str, Any]] = None
        extra: Dict[str, Any] = {}
        if health_check:
            extra["health_check"] = "true"
        if engine_type:
            extra["engine_type"] = engine_type
        if extra:
            params = extra

        try:
            return self._get_bots_api(
                path=f"/api/v1/bots/{bot_uuid}",
                action="get_bot",
                params=params,
                log_response=log_response,
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                logger.warning(
                    f"[BaasService.get_bot] Bot not found, fallback to RELEASED: bot_uuid={bot_uuid}, tenant={self._tenant}"
                )
                return {"status": "RELEASED"}

            if not log_response:
                # COSEC: provider error bodies may contain reusable credentials.
                logger.warning(
                    "event=baas.get_bot.failed bot_uuid=%s status=%s error_type=%s",
                    bot_uuid, e.response.status_code, type(e).__name__,
                )
                raise BaasServiceError("BaaS bot health query failed") from None
            if e.response.status_code >= 500:
                # A gateway / BaaS 5xx — including a transient HTML-from-gateway
                # 502 burst — is an upstream outage, not a permanent BaaS
                # decision. Match ``get_ws_info`` / ``get_http_info`` (PR #5857):
                # classify as a retryable ``BaasTransientServiceError`` and log
                # at WARNING with no raw body, so a self-healing gateway blip is
                # not surfaced as an ERROR-level alert. The 4xx
                # path below keeps the honoured sanitized body.
                logger.warning(
                    "[BaasService.get_bot] BaaS transient error: "
                    "bot_uuid=%s tenant=%s status=%s is_html=%s",
                    bot_uuid,
                    self._tenant,
                    e.response.status_code,
                    _is_html_response(e.response.text),
                )
                raise BaasTransientServiceError(
                    f"BaaS bot query transient error: {e.response.status_code}"
                ) from e
            logger.error(
                f"[BaasService.get_bot] {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except httpx.RequestError as e:
            # Transport failure (connect/read timeout/DNS). Same transient
            # contract as ``get_http_info`` -> ``BaasTransientServiceError``.
            if not log_response:
                logger.warning(
                    "event=baas.get_bot.failed bot_uuid=%s error_type=%s",
                    bot_uuid, type(e).__name__,
                )
                raise BaasServiceError("BaaS bot health query failed") from None
            logger.warning(
                "[BaasService.get_bot] transport failure: bot_uuid=%s "
                "tenant=%s error_type=%s",
                bot_uuid,
                self._tenant,
                type(e).__name__,
            )
            raise BaasTransientServiceError(
                f"Failed to get bot in BaaS: {type(e).__name__}"
            ) from e
        except BaasServiceError:
            raise
        except Exception as e:
            if not log_response:
                logger.warning(
                    "event=baas.get_bot.failed bot_uuid=%s error_type=%s",
                    bot_uuid, type(e).__name__,
                )
                raise BaasServiceError("BaaS bot health query failed") from None
            logger.error(
                f"[BaasService.get_bot] Failed to get bot in BaaS: {e}"
            )
            raise BaasServiceError(f"Failed to get bot in BaaS: {e}")

    def stop_bot(
        self,
        bot_uuid: str,
        operator: str,
        request_id: str,
        auto_approve_publish: bool = True,
    ) -> Dict[str, Any]:
        """调用 BaaS 层 API 销毁 Bot。

        参考: /Users/pingwu/teamclaw/secbaas/docs/API.md

        Args:
            bot_uuid: Bot UUID
            operator: 操作者用户 ID
            request_id: 请求 ID（32-64字符，字母/数字/连字符/下划线）
            auto_approve_publish: bool = True,

        Returns:
            BaaS 层返回的信息，包含：
            - bot_uuid: Bot UUID
            - publish_id: 销毁工作流 ID
            - request_id: 请求 ID

        Raises:
            BaasServiceError: 销毁失败
        """
        logger.info(
            f"[BaasService.stop_bot] "
            f"Stopping bot in BaaS: bot_uuid={bot_uuid}, operator={operator}, "
            f"request_id={request_id}, tenant={self._tenant}, "
            f"auto_approve_publish={auto_approve_publish}"
        )

        payload = {
            "operator": operator,
            "request_id": request_id,
            "auto_approve_publish": auto_approve_publish,
        }

        logger.info(
            f"[BaasService.stop_bot] "
            f"Upgrading bot in BaaS: bot_uuid={bot_uuid}, operator={operator}, request_id={request_id}, payload={payload}"
        )

        try:
            result = self._post_bots_api(
                path=f"/api/v1/bots/{bot_uuid}/stop",
                payload=payload,
                action="stop_bot",
            )
            logger.info(
                f"[BaasService.stop_bot] "
                f"Bot destroy initiated: bot_uuid={bot_uuid}, publish_id={result.get('publish_id')}"
            )
            return result

        except httpx.HTTPStatusError as e:
            logger.error(
                f"[BaasService.stop_bot] {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except BaasServiceError:
            raise
        except Exception as e:
            logger.error(
                f"[BaasService.stop_bot] "
                f"Failed to destroy bot in BaaS: {e}"
            )
            raise BaasServiceError(f"Failed to stop bot in BaaS: {e}")

    def scale_bot(
        self,
        bot_uuid: str,
        owner_id: str,
        request_id: str,
        target_count: int,
        auto_approve_publish: bool = False,
        config: BotConfig | Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """调用 BaaS 层 API 扩缩容 Bot。

        调用 POST /api/v1/bots/{bot_uuid}/scale

        Args:
            bot_uuid: Bot UUID
            owner_id: 操作者用户 ID
            request_id: 请求 ID
            target_count: 目标设备数量

        Returns:
            BaaS 层返回的信息，通常包含：
            - bot_uuid
            - target_count
            - publish_id
            - request_id

        Raises:
            BaasServiceError: 扩缩容失败
        """
        if not bot_uuid:
            raise BaasServiceError("bot_uuid is required for scaling bot")
        if not owner_id:
            raise BaasServiceError("owner_id is required for scaling bot")
        if not request_id:
            raise BaasServiceError("request_id is required for scaling bot")
        if target_count < 1:
            raise BaasServiceError("target_count must be greater than 0")

        started = time.monotonic()
        path = f"/api/v1/bots/{bot_uuid}/scale"
        payload = {
            "target_count": target_count,
            "operator": owner_id,
            "request_id": request_id,
            "auto_approve_publish": auto_approve_publish,
        }
        config_patch: Dict[str, Any] | None = None
        if config is not None:
            # Scale config is a patch. Accept a sparse wire dict so callers can
            # override only docker_image without materializing BotDeployConfig
            # defaults (TTL/hooks), which would overwrite the frozen publish
            # configuration in BaaS. Existing BotConfig callers keep the legacy
            # full serialization behavior.
            config_patch = (
                config.to_dict() if isinstance(config, BotConfig) else dict(config)
            )
            payload["config"] = config_patch

        redacted_config = (
            self._mask_scale_credentials(config_patch)
            if config_patch is not None
            else None
        )
        log_fields = {
            "system": "secbaas",
            "direction": "outbound",
            "operation": "scale_bot",
            "method": "POST",
            "path": path,
            "tenant": self._tenant,
            "bot_uuid": bot_uuid,
            "operator": owner_id,
            "request_id": request_id,
            "target_count": target_count,
            "auto_approve_publish": auto_approve_publish,
            "has_config_patch": config_patch is not None,
        }
        logger.info(
            "baas.scale_bot.request fields=%s config_patch=%s",
            log_fields,
            redacted_config,
        )

        try:
            response = self._http.post(
                path,
                params={"tenant": self._tenant},
                json=payload,
                timeout=30.0,
            )
            response.raise_for_status()
            try:
                response_data = response.json()
            except ValueError as exc:
                raise BaasApiResponseError("BaaS API returned invalid JSON") from exc
            if not isinstance(response_data, dict):
                raise BaasApiResponseError(
                    "BaaS API returned an invalid response envelope"
                )
            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )
            result = response_data.get("data", {})
        except httpx.HTTPStatusError as e:
            elapsed_ms = round((time.monotonic() - started) * 1000, 3)
            logger.error(
                "baas.scale_bot.failed fields=%s status=%s error_type=%s elapsed_ms=%.3f",
                log_fields,
                e.response.status_code if e.response is not None else None,
                type(e).__name__,
                elapsed_ms,
            )
            raise
        except Exception as e:
            elapsed_ms = round((time.monotonic() - started) * 1000, 3)
            logger.error(
                "baas.scale_bot.failed fields=%s status=%s error_type=%s elapsed_ms=%.3f",
                log_fields,
                None,
                type(e).__name__,
                elapsed_ms,
            )
            raise

        elapsed_ms = round((time.monotonic() - started) * 1000, 3)
        response_summary = self._summarize_scale_response(result)
        baas_publish_id = response_summary.get("publish_id")
        logger.info(
            "baas.scale_bot.succeeded fields=%s status=200 baas_publish_id=%s "
            "response_summary=%s elapsed_ms=%.3f",
            log_fields,
            baas_publish_id,
            response_summary,
            elapsed_ms,
        )
        return result

    @staticmethod
    def _summarize_scale_response(result: Any) -> Dict[str, Any]:
        """Project only explicit non-sensitive summary fields from BaaS /scale data.

        Never dumps nested ``bot`` / ``extra_config`` / ``outbound_rules`` /
        ``header_rules`` objects returned by SecBaaS into logs.
        """
        if not isinstance(result, dict):
            return {}
        summary: Dict[str, Any] = {}
        for field in (
            "bot_uuid",
            "publish_id",
            "target_count",
            "request_id",
            "status",
        ):
            if field in result and result[field] is not None:
                summary[field] = result[field]
        devices = result.get("devices")
        if isinstance(devices, list):
            summary["device_count"] = len(devices)
        elif isinstance(result.get("device_count"), int) and not isinstance(
            result.get("device_count"), bool
        ):
            summary["device_count"] = result["device_count"]
        return summary

    @classmethod
    def _mask_scale_credentials(cls, value: Any) -> Any:
        """Mask explicit credentials, outbound/header rules, and auth values for scale_bot logs.

        Avoids bare ``key`` or ``session`` substrings so diagnostic identifiers
        such as ``sessionKey``, ``session_key``, ``session_id``, and
        ``config_key`` stay readable in logs.
        """
        credential_key_parts = (
            "authorization",
            "cookie",
            "password",
            "passwd",
            "secret",
            "credential",
            "token",
            "api_key",
            "apikey",
            "access_key",
            "accesskey",
            "private_key",
            "privatekey",
            "session_token",
            "session_cookie",
            "outbound_rules",
            "header_rules",
        )
        sensitive_header_parts = (
            "authorization",
            "proxy-authorization",
            "cookie",
            "set-cookie",
            "token",
            "api-key",
            "api_key",
            "apikey",
            "secret",
            "credential",
            "auth",
        )
        if isinstance(value, dict):
            header_field_value = next(
                (
                    value[name_key]
                    for name_key in ("header_name", "name", "key")
                    if isinstance(value.get(name_key), str)
                ),
                None,
            )
            redact_pair_value = header_field_value is not None and any(
                part in header_field_value.lower() for part in sensitive_header_parts
            )
            masked: Dict[Any, Any] = {}
            for k, v in value.items():
                key_lower = str(k).lower()
                if (
                    (key_lower == "value" and redact_pair_value)
                    or any(part in key_lower for part in credential_key_parts)
                ):
                    masked[k] = "[REDACTED]"
                else:
                    masked[k] = cls._mask_scale_credentials(v)
            return masked
        if isinstance(value, list):
            return [cls._mask_scale_credentials(item) for item in value]
        if isinstance(value, tuple):
            return tuple(cls._mask_scale_credentials(item) for item in value)
        if isinstance(value, str):
            stripped_lower = value.lstrip().lower()
            if stripped_lower.startswith(("bearer ", "basic ")):
                return "[REDACTED]"
        return value

    def _build_personal_bot_payload(
        self,
        *,
        bot_id: str,
        bot_name: str,
        bot_desc: str | None,
        entity_id: str,
        entity_type: str,
        owner_id: str,
        request_id: str,
        envs: Dict[str, str] | None = None,
        image_id: str | None = None,
        tenant_id: str | None = None,
        template_uuid: str | None = None,
    ) -> Dict[str, Any]:
        """构建 personal bot（poolab template）创建请求体。

        与 ``_build_create_bot_payload``（service bot / desktop bot）不同：
        poolab template 的 DeployConfig 使用 ``poolab_`` 前缀字段，
        由 BaaS 端 ``PoolabCreateConfig`` 定义并通过白名单
        ``_POOLAB_ALLOWED_OVERRIDE_FIELDS`` 过滤。

        Args:
            bot_id: ocb bot_id
            bot_name: bot 名称
            bot_desc: bot 描述（可选）
            entity_id: 实体 ID（用户/团队）
            entity_type: 实体类型
            owner_id: 创建者 ID（一般 == entity_id）
            request_id: BaaS 幂等 ID（32-64 字符）
            envs: 容器环境变量（透传 BotService 计算的 extra_envs）
            image_id: 容器镜像 ID（不传则使用 template 默认 image）
            tenant_id: poolab 租户 ID（可选）
            template_uuid: 显式指定 template uuid；不传则使用注入的
                ``personal_bot_template_uuid`` 配置

        Returns:
            BaaS POST /api/v1/bots 的请求体

        Raises:
            BaasServiceError: 未配置 ``personal_bot_template_uuid`` 且未显式传入
        """
        effective_template_uuid = template_uuid or self._personal_bot_template_uuid
        if not effective_template_uuid:
            raise BaasServiceError(
                "personal_bot_template_uuid not configured; "
                "set baas.personal_bot_template_uuid in config"
            )

        deploy_config: Dict[str, Any] = {"poolab_user_id": owner_id}
        if envs:
            deploy_config["poolab_envs"] = dict(envs)
        if image_id:
            deploy_config["poolab_image_id"] = image_id
        if tenant_id:
            deploy_config["poolab_tenant_id"] = tenant_id

        config: Dict[str, Any] = {
            "entity_id": entity_id,
            "entity_type": entity_type,
            "deploy_config": deploy_config,
        }

        payload: Dict[str, Any] = {
            "name": bot_name or bot_id,
            "template_uuid": effective_template_uuid,
            "device_count": 1,
            "operator": owner_id,
            "request_id": request_id,
            "config": config,
        }
        if bot_desc:
            payload["description"] = bot_desc

        logger.info(
            "[BaasService._build_personal_bot_payload] "
            "bot_id=%s owner_id=%s template_uuid=%s envs_keys=%s image_id=%s tenant_id=%s",
            bot_id, owner_id, effective_template_uuid,
            list(envs.keys()) if envs else [],
            image_id, tenant_id,
        )
        return payload

    def exec_command_on_bot(
        self,
        *,
        bot_uuid: str,
        cmd: str,
        env: dict[str, str] | None = None,
        timeout_seconds: int = 30,
    ) -> dict[str, Any]:
        """Execute a shell command inside a BaaS bot container.

        Calls ``POST /api/v1/bots/{tenant}/{bot_uuid}/execute-command``
        (secbaas bot-level endpoint — secbaas picks the device automatically).

        Args:
            bot_uuid: BaaS bot UUID.
            cmd: Shell command to execute.
            env: Optional environment variables dict.
            timeout_seconds: Command execution timeout (default 30s).

        Returns:
            ``{"exit_code": int, "stdout": str, "stderr": str,
              "execution_time_ms": int}``

        Raises:
            BaasServiceError: on HTTP or API-level error.
        """
        logger.info(
            "[BaasService.exec_command_on_bot] bot_uuid=%s cmd=%.120s timeout=%s",
            bot_uuid, cmd, timeout_seconds,
        )

        payload: dict[str, Any] = {
            "cmd": cmd,
            "timeout_seconds": timeout_seconds,
        }
        if env:
            payload["env"] = env

        try:
            response = self._http.post(
                f"/api/v1/bots/{self._tenant}/{bot_uuid}/execute-command",
                json=payload,
                timeout=float(timeout_seconds + 10),
            )
            response.raise_for_status()

            response_data = response.json()

            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS exec_command error: {response_data.get('message', 'Unknown error')}"
                )

            return response_data.get("data", {})

        except httpx.HTTPStatusError as e:
            logger.error(
                "[BaasService.exec_command_on_bot] %s",
                _sanitize_baas_error_text(e.response.status_code, e.response.text),
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except BaasServiceError:
            raise
        except Exception as e:
            logger.error("[BaasService.exec_command_on_bot] Failed: %s", e)
            raise BaasServiceError(f"Failed to execute command on bot: {e}")

    def restart_bot(
        self,
        bot_uuid: str,
        operator: str,
        request_id: str,
        agent_code: str = "",
    ) -> Dict[str, Any]:
        """调用 BaaS 层 API 重启 Bot。

        参考: /Users/pingwu/teamclaw/secbaas/docs/API.md

        Args:
            bot_uuid: Bot UUID
            operator: 操作者用户 ID
            request_id: 请求 ID（32-64字符，字母/数字/连字符/下划线）
            agent_code: Agent 授权码，用于重启后写入沙箱 credentials

        Returns:
            BaaS 层返回的信息，包含：
            - bot_uuid: Bot UUID
            - publish_id: 重启工作流 ID
            - request_id: 请求 ID

        Raises:
            BaasServiceError: 重启失败
        """
        logger.info(
            f"[BaasService.restart_bot] "
            f"Restarting bot in BaaS: bot_uuid={bot_uuid}, operator={operator}, request_id={request_id}"
        )

        payload = {
            "operator": operator,
            "request_id": request_id,
        }

        logger.info(
            f"[BaasService.restart_bot] "
            f"Upgrading bot in BaaS: bot_uuid={bot_uuid}, operator={operator}, request_id={request_id}, payload={payload}"
        )

        try:
            response = self._http.post(
                f"/api/v1/bots/{bot_uuid}/restart",
                params={"tenant": self._tenant},
                json=payload,
                timeout=30.0,
            )
            response.raise_for_status()

            response_data = response.json()

            logger.info(
                "[BaasService.restart_bot] BaaS raw response: %s",
                response_data,
            )

            # 检查响应码
            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            result = response_data.get("data", {})

            publish_id = result.get("publish_id")

            logger.info(
                f"[BaasService.restart_bot] "
                f"Bot restart initiated: bot_uuid={bot_uuid}, publish_id={publish_id}"
            )

            return result

        except httpx.HTTPStatusError as e:
            logger.error(
                f"[BaasService.restart_bot] {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except Exception as e:
            logger.error(
                f"[BaasService.restart_bot] "
                f"Failed to restart bot in BaaS: {e}"
            )
            raise BaasServiceError(f"Failed to restart bot in BaaS: {e}")

    def open_folder_bot(
        self,
        bot_uuid: str,
        folder_path: str | None = None,
    ) -> dict[str, Any]:
        """调用 BaaS 层 API 打开 Bot 工作目录。

        调用 POST /api/v1/bots/{tenant}/{bot_uuid}/open-folder

        Args:
            bot_uuid: Bot UUID
            folder_path: 要打开的目录路径，None 则由 BaaS 使用默认路径

        Returns:
            BaaS 层返回的信息

        Raises:
            BaasServiceError: 调用失败
        """
        logger.info(
            "[BaasService.open_folder_bot] bot_uuid=%s folder_path=%s",
            bot_uuid, folder_path,
        )

        payload: dict[str, Any] = {}
        if folder_path is not None:
            payload["folder_path"] = folder_path

        try:
            response = self._http.post(
                f"/api/v1/bots/{self._tenant}/{bot_uuid}/open-folder",
                json=payload,
                timeout=30.0,
            )
            response.raise_for_status()

            response_data = response.json()

            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            return response_data.get("data", {})

        except httpx.HTTPStatusError as e:
            logger.error(
                "[BaasService.open_folder_bot] %s",
                _sanitize_baas_error_text(e.response.status_code, e.response.text),
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except BaasServiceError:
            raise
        except Exception as e:
            logger.error("[BaasService.open_folder_bot] Failed: %s", e)
            raise BaasServiceError(f"Failed to open folder in BaaS: {e}")

    def retry_failed_publish_devices(
        self, publish_id: int, *, operator: str, max_manual_retries: int = 3,
    ) -> Dict[str, Any]:
        """Retry failed devices of one existing tenant-scoped workflow, once."""
        path = f"/api/v1/publishes/{publish_id}/devices/retry-failed"
        request_id = uuid.uuid4().hex
        body = {"request_id": request_id, "operator": operator, "max_manual_retries": max_manual_retries}
        started = time.monotonic()
        logger.info(
            "baas.device_retry.request system=baas direction=outbound operation=retry_failed_devices "
            "method=POST path=%s publish_id=%s tenant=%s request=%s",
            path, publish_id, self._tenant, body,
        )
        status_code = None
        try:
            response = self._http.post(path, params={"tenant": self._tenant}, json=body, timeout=30.0)
            status_code = response.status_code
            if status_code >= 400:
                error_message = f"BaaS device retry HTTP {status_code}"
                if status_code in (404, 409):
                    error_body = response.json()
                    detail = error_body.get("detail") if isinstance(error_body, dict) else None
                    if isinstance(detail, dict):
                        error_message = f"{detail.get('error_code', 'DEVICE_RETRY_REFUSED')}: {detail.get('message', 'Retry refused')}"
                raise BaasDeviceRetryError(
                    error_message, status_code if status_code in (404, 409) else 502,
                )
            response.raise_for_status()
            envelope = response.json()
            if not isinstance(envelope, dict):
                raise BaasDeviceRetryError("BaaS device retry returned an invalid envelope")
            if envelope.get("code") != 0:
                raise BaasDeviceRetryError(
                    f"BaaS device retry refused: {envelope.get('message', 'Unknown error')}"
                )
            data = envelope.get("data")
            if (not isinstance(data, dict) or data.get("publish_id") != publish_id
                    or not isinstance(data.get("accepted"), list)
                    or not isinstance(data.get("skipped"), list)
                    or data.get("accepted_count") != len(data["accepted"])
                    or data.get("skipped_count") != len(data["skipped"])):
                raise BaasDeviceRetryError("BaaS device retry returned an invalid result")
            # COSEC: log only the retry contract, never arbitrary upstream keys or headers.
            result = {key: data[key] for key in (
                "publish_id", "requested", "accepted_count", "skipped_count", "max_manual_retries",
            )}
            result["accepted"] = [{key: item[key] for key in (
                "record_id", "device_uuid", "publish_manual_retry_count",
            )} for item in data["accepted"]]
            result["skipped"] = [{key: item[key] for key in (
                "record_id", "device_uuid", "error_code", "message",
            )} for item in data["skipped"]]
            logger.info(
                "baas.device_retry.success system=baas operation=retry_failed_devices "
                "publish_id=%s request_id=%s status_code=%s elapsed_ms=%.1f result=%s",
                publish_id, request_id, status_code, (time.monotonic() - started) * 1000, result,
            )
            return result
        except Exception as exc:
            error = exc if isinstance(exc, BaasDeviceRetryError) else BaasDeviceRetryError(
                "BaaS device retry request failed"
            )
            logger.warning(
                "baas.device_retry.failure system=baas operation=retry_failed_devices "
                "publish_id=%s request_id=%s status_code=%s elapsed_ms=%.1f error_type=%s error=%s",
                publish_id, request_id, status_code, (time.monotonic() - started) * 1000,
                type(exc).__name__, error,
            )
            raise error from exc

    def get_publish_progress(
        self,
        publish_id: int,
        include_devices: bool = False,
    ) -> Dict[str, Any]:
        """调用 BaaS 层 API 获取发布进度。

        参考: /Users/pingwu/teamclaw/secbaas/docs/API.md

        Args:
            publish_id: 发布工作流 ID
            include_devices: 是否包含设备详情，默认 False

        Returns:
            BaaS 层返回的发布进度信息，包含：
            - publish_id: 发布 ID
            - status: 发布状态 (INIT, PENDING, ACTIVE, APPROVING, REJECTED, FAILED, SUCCESS, REVOKED)
            - current_stage: 当前阶段
            - overall_progress: 整体进度
            - stages: 阶段列表
            - device_details: 设备详情（可选）
            - failed_devices: 失败设备列表

        Raises:
            BaasServiceError: 查询失败
        """
        logger.info(
            f"[BaasService.get_publish_progress] "
            f"Getting publish progress: publish_id={publish_id}, include_devices={include_devices}"
        )

        params = {"tenant": self._tenant}
        if include_devices:
            params["include_devices"] = "true"

        try:
            response = self._http.get(
                f"/api/v1/publishes/{publish_id}/progress",
                params=params,
                timeout=30.0,
            )
            response.raise_for_status()

            response_data = response.json()

            logger.info(
                "[BaasService.get_publish_progress] BaaS raw response: %s",
                response_data,
            )

            # 检查响应码
            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            result = response_data.get("data", {})

            status = result.get("status")
            current_stage = result.get("current_stage")
            progress_percentage = result.get("overall_progress", {}).get("progress_percentage", 0)

            logger.info(
                f"[BaasService.get_publish_progress] "
                f"Publish progress: publish_id={publish_id}, status={status}, "
                f"current_stage={current_stage}, progress={progress_percentage}%"
            )

            return result

        except httpx.HTTPStatusError as e:
            logger.error(
                f"[BaasService.get_publish_progress] {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            if e.response.status_code == 404:
                # BaaS reports an unknown publish workflow as HTTP 404
                # PUBLISH_NOT_FOUND; keep that fact observable to callers.
                raise BaasPublishNotFoundError(
                    f"BaaS publish not found: {publish_id}"
                ) from e
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except Exception as e:
            logger.error(
                f"[BaasService.get_publish_progress] "
                f"Failed to get publish progress: {e}"
            )
            raise BaasServiceError(f"Failed to get publish progress: {e}")

    def get_ws_info(
        self,
        bind_id: int,
        port: int = 20003,
        path: str = "/api/openclaw/ws",
        tenant: str = "",
        device_affinity: Optional[str] = None,
        device_uuid: Optional[str] = None,
        ws_conn_mode: Optional[str] = None,
    ) -> BotWsConnectionInfoResponse:
        """获取 WebSocket 连接信息.

        调用 GET /api/v1/bots/{device_id}/ws-info?tenant={tenant}&port={port}&path={path}

        Args:
            bind_id: 设备绑定 ID
            port: 目标端口，默认 20003
            path: WebSocket 路径，必须自带前导斜杠，默认 /api/openclaw/ws。
                BaaS 侧 ``build_proxypass_url`` 是
                ``f"{scheme}://{host}/proxypass/{target}{path}"`` 直接拼接，
                不补分隔符；缺斜杠会拼出 ``…@0:20003api/openclaw/ws``。
            tenant: 租户名称；空则回落到 self._tenant（BaasConfig.tenant，各部署配置）
            device_affinity: 设备亲和性标识，用于指定目标设备（可选）
            device_uuid: 多实例场景锁定特定实例（可选）；不传则 BaaS 自动选活跃实例
            ws_conn_mode: WebSocket 连接模式透传（可选）；不传则不覆盖

        Returns:
            BotWsConnectionInfoResponse: WebSocket 连接信息

        Raises:
            BaasServiceError: 获取失败或绑定记录不存在
        """
        # 从 DeviceBindingRepository 获取 device_id
        binding = self._device_binding_repo.get_by_id(bind_id)
        if binding is None:
            raise BaasServiceError(f"Device binding not found: bind_id={bind_id}")

        mark("baas.ws_info")
        return self.get_ws_info_by_bot_uuid(
            bot_uuid=binding.device_id,
            port=port,
            path=path,
            tenant=tenant,
            device_affinity=device_affinity,
            device_uuid=device_uuid,
            ws_conn_mode=ws_conn_mode,
        )

    def get_ws_info_by_bot_uuid(
        self,
        bot_uuid: str,
        port: int = 20003,
        path: str = "/api/openclaw/ws",
        tenant: str = "",
        device_affinity: Optional[str] = None,
        device_uuid: Optional[str] = None,
        ws_conn_mode: Optional[str] = None,
    ) -> BotWsConnectionInfoResponse:
        """获取 WebSocket 连接信息（通过 bot_uuid 直接查询）.

        调用 GET /api/v1/bots/{bot_uuid}/ws-info?tenant={tenant}&port={port}&path={path}

        Args:
            bot_uuid: Bot UUID（= device_id）
            port: 目标端口，默认 20003
            path: WebSocket 路径，必须自带前导斜杠，默认 /api/openclaw/ws
                （拼接契约见 :meth:`get_ws_info`）
            tenant: 租户名称；空则回落到 self._tenant（BaasConfig.tenant，各部署配置）
            device_affinity: 设备亲和性标识，用于指定目标设备（可选）
            device_uuid: 多实例场景锁定特定实例（可选）；不传则 BaaS 自动选活跃实例
            ws_conn_mode: WebSocket 连接模式透传（可选）；不传则不覆盖

        Returns:
            BotWsConnectionInfoResponse: WebSocket 连接信息

        Raises:
            BaasServiceError: 获取失败；结构化 404 BOT_NOT_FOUND（bot 已
                回收/过期/未发布）抛子类 BaasBotNotFoundError
        """
        effective_tenant = tenant or self._tenant
        logger.info(
            f"[BaasService.get_ws_info_by_bot_uuid] "
            f"Getting ws info: bot_uuid={bot_uuid}, tenant={effective_tenant}, "
            f"port={port}, path={path}, device_affinity={device_affinity}, device_uuid={device_uuid}"
        )

        params = {
            "tenant": effective_tenant,
            "port": port,
            "path": path,
        }
        if device_affinity:
            params["device_affinity"] = device_affinity
        if device_uuid:
            params["device_uuid"] = device_uuid
        if ws_conn_mode:
            params["ws_conn_mode"] = ws_conn_mode

        try:
            response = self._http.get(
                f"/api/v1/bots/{bot_uuid}/ws-info",
                params=params,
                timeout=30.0,
            )
            response.raise_for_status()

            response_data = response.json()

            # 检查响应码
            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            data = response_data.get("data", {})
            result = BotWsConnectionInfoResponse(
                ws_url=data["ws_url"],
                token=data["token"],
                target=data["target"],
                expires_at=data["expires_at"],
                # 加性透传：旧 BaaS 不回该键时 .get 落空串，行为同未升级。
                a2a_base_url=str(data.get("a2a_base_url") or ""),
                a2a_auth=str(data.get("a2a_auth") or ""),
                paas_device_id=bot_uuid,
                baas_base_url=self._baas_api_base,
                tenant=effective_tenant,
                bot_uuid=bot_uuid,
                engine_port=port,
            )

            logger.info(
                f"[BaasService.get_ws_info_by_bot_uuid] "
                f"Got ws info: bot_uuid={bot_uuid}, target={result.target}"
            )

            return result

        except httpx.HTTPStatusError as e:
            # WARNING, not ERROR (structured contract hits log at INFO): every
            # HTTP error here is re-raised inside the BaasServiceError
            # hierarchy and the callers (connection handler, device
            # plugin, identity) all catch and degrade gracefully. The common
            # cases — 404 BOT_NOT_FOUND (bot released/expired, →
            # BaasBotNotFoundError) and 404/503 NO_ACTIVE_DEVICES (device still
            # coming up) — are expected,
            # self-healing business states, not faults; logging them as ERROR
            # only floods the alarm/ticket pipeline. Whether a failure is truly
            # alarm-worthy is the caller's call, made where the business context
            # is known.
            #
            # The BaaS app only ever answers this endpoint with JSON
            # (200/404/503/500); a 3xx status here is injected by the fronting
            # gateway (Spanner) before the request reaches BaaS. Its ``Location``
            # says where the request is being redirected (login/SSO host vs a
            # moved route), and bot_uuid/tenant/device_affinity let us cluster
            # intermittent redirects by bot/tenant/target device — the data
            # needed to tell a partial-instance/routing fault apart from a
            # blanket auth requirement.
            if _is_no_active_devices_response(e.response):
                logger.info(
                    "[BaasService.get_ws_info_by_bot_uuid] no active device: "
                    "status=%s bot_uuid=%s tenant=%s device_affinity=%s",
                    e.response.status_code,
                    bot_uuid,
                    effective_tenant,
                    device_affinity,
                )
                raise BaasNoActiveDevicesError(
                    status_code=e.response.status_code
                ) from e

            if _is_no_devices_response(e.response):
                raise BaasNoDevicesFoundError("BaaS API error: no devices found") from e

            if _is_bot_not_found_response(e.response):
                logger.info(
                    "[BaasService.get_ws_info_by_bot_uuid] bot not found "
                    "(released/expired/unpublished): status=%s bot_uuid=%s "
                    "tenant=%s device_affinity=%s",
                    e.response.status_code,
                    bot_uuid,
                    effective_tenant,
                    device_affinity,
                )
                raise BaasBotNotFoundError(
                    f"BaaS bot not found: {bot_uuid}"
                ) from e

            location = e.response.headers.get("location")
            sanitized = _sanitize_baas_error_text(
                e.response.status_code, e.response.text
            )
            logger.warning(
                f"[BaasService.get_ws_info_by_bot_uuid] "
                f"HTTP error: bot_uuid={bot_uuid}, tenant={effective_tenant}, "
                f"device_affinity={device_affinity}, location={location!r} - "
                f"{sanitized}"
            )
            if e.response.status_code >= 500:
                raise BaasTransientServiceError(
                    f"BaaS API transient error: {e.response.status_code}"
                ) from e
            raise BaasServiceError(sanitized)
        except httpx.RequestError as e:
            logger.warning(
                "[BaasService.get_ws_info_by_bot_uuid] transport failure: "
                "bot_uuid=%s tenant=%s device_affinity=%s error_type=%s",
                bot_uuid,
                effective_tenant,
                device_affinity,
                type(e).__name__,
            )
            raise BaasTransientServiceError(
                f"BaaS transport failure: {type(e).__name__}"
            ) from e
        except Exception as e:
            logger.error(
                f"[BaasService.get_ws_info_by_bot_uuid] "
                f"Failed to get ws info: {e}"
            )
            raise BaasServiceError(f"Failed to get ws info: {e}")

    def list_bots(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        status: str | None = None,
    ) -> tuple[int, list[dict]]:
        """调用 BaaS 层 API 获取 Bot 列表。

        参考 BAAS API: GET /api/v1/bots

        Args:
            page: 页码，从 1 开始
            page_size: 每页数量
            status: 按状态过滤（可选）

        Returns:
            (total, items) 元组，items 是 Bot 信息字典列表

        Raises:
            BaasServiceError: 查询失败
        """
        params: dict[str, Any] = {
            "tenant": self._tenant,
            "page": page,
            "page_size": page_size,
        }
        if status:
            params["status"] = status

        logger.info(
            f"[BaasService.list_bots] "
            f"Listing bots: page={page}, page_size={page_size}, status={status}"
        )

        try:
            response = self._http.get(
                "/api/v1/bots",
                params=params,
                timeout=30.0,
            )
            response.raise_for_status()

            response_data = response.json()

            # 检查响应码
            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            data = response_data.get("data", {})
            total = data.get("total", 0)
            items = data.get("items", [])

            logger.info(
                f"[BaasService.list_bots] "
                f"Listed bots: total={total}, returned={len(items)}"
            )

            return total, items

        except httpx.HTTPStatusError as e:
            logger.error(
                f"[BaasService.list_bots] {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except Exception as e:
            logger.error(
                f"[BaasService.list_bots] "
                f"Failed to list bots: {e}"
            )
            raise BaasServiceError(f"Failed to list bots: {e}")

    def list_bot_publishes(self, bot_uuid: str) -> List[Dict[str, Any]]:
        """List every publish workflow associated with a bot_uuid (including
        terminal ones), newest first.

        Maps to BaaS ``GET /api/v1/bots/{bot_uuid}/publishes``. Used by the
        idempotent-recovery adopt-by-query differencing: the returned workflow ids
        are differenced against the ids the local ledger has already claimed, and an
        unclaimed one is this operation's in-doubt workflow.

        Each element carries: ``id`` (workflow id), ``bot_id``, ``publish_type``,
        ``status``, ``gmt_create``.

        A 404 (bot_uuid unknown) is deliberately mapped to ``[]`` rather than
        raised: this endpoint is bot-scoped, so a 404 means "this bot has no
        publish workflows" — which is exactly the "no candidate to adopt" signal
        adopt-by-query needs. It is load-bearing for the destroyed-bot cases: e.g.
        an upgrade whose target bot is gone snapshots an empty baseline here and
        then falls back to a first-release on the ``BOT_NOT_FOUND`` from the issue;
        raising on the 404 would break that fallback. Non-404 failures still raise.

        Raises:
            BaasServiceError: on any non-404 call failure.
        """
        try:
            data = self._get_bots_api(
                f"/api/v1/bots/{bot_uuid}/publishes",
                action="list_bot_publishes",
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                logger.info(
                    "[BaasService.list_bot_publishes] bot_uuid=%s not found (404) -> []",
                    bot_uuid,
                )
                return []
            logger.error(
                "[BaasService.list_bot_publishes] %s",
                _sanitize_baas_error_text(e.response.status_code, e.response.text),
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        # A list `data` deserializes straight through _get_bots_api's data extract.
        return data if isinstance(data, list) else []

    def _resolve_bot_locator(self, bot_id: str, locator: str) -> dict | None:
        """Resolve resource identity without treating the locator as an actor."""
        from agentclaw.community.core.bot_management.addressing import BotAddressResolver
        from agentclaw.community.core.bot_management.errors import BotAddressNotFoundError

        try:
            return dict(BotAddressResolver(self._bot_repo).resolve(
                bot_id=bot_id, legacy_owner_id=locator,
            ).bot)
        except BotAddressNotFoundError:
            return None

    def get_bind_id(
        self,
        bot_id: str,
        owner_id: str,
        bot_type: str,
        publish_status: Optional[str] = None,
    ) -> Optional[int]:
        """根据发布状态获取绑定 ID。

        Args:
            bot_id: Bot ID
            owner_id: 所有者 ID
            bot_type: Bot 类型（service 表示服务型 Bot）
            publish_status: 发布状态（PublishStatus 枚举值）

        Returns:
            绑定 ID，如果不存在返回 None

        Raises:
            BaasServiceError: 获取失败
        """
        # 延迟导入避免循环依赖
        from agentclaw.community.core.service_bot.repository.models import (
            PublishStatus,
            select_stage_bind_id,
        )

        logger.info(
            f"[BaasService.get_bind_id] bot_id={bot_id}, owner_id={owner_id}, "
            f"bot_type={bot_type}, publish_status={publish_status}"
        )

        bot = self._resolve_bot_locator(bot_id, owner_id)
        # DRAFT 状态或无状态：从 bot 数据中获取 bind_id
        if publish_status == PublishStatus.DRAFT.value or publish_status is None:
            if bot is None:
                logger.warning(f"[BaasService.get_bind_id] Bot not found: bot_id={bot_id}")
                return None
            bind_id = bot.get("bind_id") or bot.get("binding_id")
            if bind_id:
                logger.info(f"[BaasService.get_bind_id] Got bind_id from bot: {bind_id}")
            return bind_id

        # VALIDATING/SUCCESS 等状态：从发布单扩展字段获取
        from agentclaw.community.utils.env_utils import get_current_env
        env = get_current_env()
        if bot and bot.get("bot_type") == "service" and bot_id != "default":
            from agentclaw.community.core.bot_management.addressing import stable_resource_owner_id
            owner_id = stable_resource_owner_id(bot)
        # Keep historical personal/default publication lookups, including orphan lineages.
        publish_record = self._bot_publish_repo.get_by_publish_bot_id(
            publish_bot_id=bot_id,
            owner_id=owner_id,
            env=env,
            publish_status=publish_status,
        )
        if publish_record is None:
            logger.warning(f"[BaasService.get_bind_id] Publish record not found: bot_id={bot_id}")
            return None

        ext = publish_record.ext or {}
        binding_info = ext.get("binding", {})

        # 根据状态选择对应的 binding
        bind_id = select_stage_bind_id(binding_info, publish_status)

        if bind_id:
            logger.info(f"[BaasService.get_bind_id] Got bind_id from publish ext: {bind_id}")
        return bind_id

    def approve_publish(
        self,
        publish_id: int,
        operator: str,
        request_id: str,
        comment: Optional[str] = None,
    ) -> Dict[str, Any]:
        """调用 BaaS 层 API 审批发布单当前阶段。

        参考: POST /api/v1/publishes/{publish_id}/approve

        Args:
            publish_id: BaaS 层发布工作流 ID
            operator: 审批操作者用户 ID
            request_id: 请求 ID，用于幂等性控制
            comment: 可选审批备注

        Returns:
            BaaS 层返回的发布单信息，包含：
            - publish_id: 发布 ID
            - status: 发布状态
            - 其他发布单字段

        Raises:
            BaasServiceError: 审批失败
        """
        logger.info(
            f"[BaasService.approve_publish] "
            f"Approving publish: publish_id={publish_id}, operator={operator}, request_id={request_id}"
        )

        payload = {
            "operator": operator,
            "request_id": request_id,
        }
        if comment:
            payload["comment"] = comment

        try:
            response = self._http.post(
                f"/api/v1/publishes/{publish_id}/approve",
                params={"tenant": self._tenant},
                json=payload,
                timeout=30.0,
            )
            response.raise_for_status()

            response_data = response.json()

            logger.info(
                "[BaasService.approve_publish] BaaS raw response: %s",
                response_data,
            )

            # 检查响应码
            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            result = response_data.get("data", {})

            logger.info(
                f"[BaasService.approve_publish] "
                f"Publish approved: publish_id={publish_id}, status={result.get('status')}"
            )

            return result

        except httpx.HTTPStatusError as e:
            logger.error(
                f"[BaasService.approve_publish] {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )

        except Exception as e:
            logger.error(
                f"[BaasService.approve_publish] "
                f"Failed to approve publish: {e}"
            )
            raise BaasServiceError(f"Failed to approve publish: {e}")

    def _get_start_cmd(
            self,
            bot_id: str,
            owner_id: str,
            entity_id: str,
            entity_type: str,
            migration_pat: str,
            bot_type: str,
            engine: str,
            stage: str | None = PublishStage.ONLINE.value,
            version: str | None = "1",
            mount_home_dir_storage: bool = False,
            ext_info: Optional[Dict[str, Any]] = None,
            startup_script: str = "",
    ):
        return self._compose_start_command(
            BotDeployContext(
                bot_id=bot_id,
                owner_id=owner_id,
                entity_id=entity_id,
                entity_type=entity_type,
                bot_type=bot_type,
                engine=engine,
                migration_path=migration_pat,
                mount_home_dir_storage=mount_home_dir_storage,
                stage=stage,
                version=version or "1",
                default_tag=(ext_info or {}).get("default_tag"),
                ext_info=ext_info,
            ),
            startup_script=startup_script,
        )

    def _compose_start_command(
        self, ctx: BotDeployContext, *, startup_script: str
    ) -> str:
        """The composer's boot chain, plus this bot's own startup script.

        The chain belongs to whichever container the deployment runs, so the
        composer owns it. Everything here — the user stage and the exit-status
        contract around it — is the same on every deployment, which is why it
        lives once on the service instead of being rewritten by each composer.
        """
        chain = self._deploy_composer.build_start_command(ctx)

        # Per-bot startup script (issue #926)
        if not startup_script:
            return chain

        # The user stage runs LAST and cannot influence the boot's outcome.
        #
        # __OCB_RC is load-bearing, not defensive. The BaaS wrapper takes its
        # EXIT_CODE from this script's *last* command, and that code is what
        # drives the device to ACTIVE or FAILED. Ending on `... || true` would
        # therefore report SUCCESS for every start — including boots where
        # bootstrap failed. Capture the platform status first, run the user
        # stage, then re-assert it.
        return (
            f"{chain}"
            f"{_USER_STAGE_MARKER}"
            f'if [ "$__OCB_RC" -eq 0 ]; then\n'
            f"{self._get_startup_script_segment(startup_script)}\n"
            f"fi\n"
            f"exit $__OCB_RC\n"
        )

    def _resolve_startup_script(self, *, entity_id: str, bot_id: str) -> str:
        """Read the bot's stored startup script, or ``""`` when it has none.

        **A read failure propagates.** It used to be swallowed, on the reasoning
        that a new feature should not be able to break provisioning — but the
        result of swallowing is a bot that starts, reports ready, and is not
        provisioned, indistinguishable from one that never had a script. That is
        the silent-wrong-answer failure this feature guards against everywhere
        else, and the published contract says a stored script runs on **every**
        start the platform composes.

        "A failure degrades rather than blocks" is about the script's own
        execution — a bad script costs a feature, not the bot. It was never
        about quietly omitting a script that exists.

        The blast radius is narrower than it looks: this is one indexed read on
        the backend's own database, and every other step of a create or restart
        reads that same database. A failure here almost certainly means the
        operation was failing anyway, so propagating costs little and buys a
        start that is either provisioned or visibly failed.

        ``""`` still means "no script" — either the bot has no identity to look
        one up by, or the reader has none stored. Neither is an error. An
        unwired reader is no longer among these cases: it is now a constructor
        argument, so it cannot be missing here.

        ``(entity_id, bot_id)`` is the whole lookup, and it is enough: it names
        one bot for the life of the data, because ``ac_bots`` constrains
        ``uk_bot_id_entity_id_env`` and its deletion is a soft update, so the
        tuple stays occupied and no later bot can be created onto it. That is
        what lets the device-allocation callers — which hand-build a bot dict
        and call this *before* any ``ac_bots`` row exists — use the same read as
        everyone else.
        """
        if not entity_id or not bot_id:
            return ""
        return self._startup_script_reader.get_body(
            entity_id=entity_id, bot_id=bot_id
        )

    def _get_startup_script_segment(self, script: str) -> str:
        """Emit the user stage: decode, run to completion, never fail the boot.

        The stage is deliberately *unbounded* — the ``timeout -k`` wrapper it
        used to run under was removed, so a script runs for as long as it takes.
        A script that outlives the publish budget leaves the poller to give up
        on its own (_CREATE_PUBLISH_TIMEOUT_SECONDS, baas_publish_task_handlers)
        while the start keeps running; nothing else upstream bounds the hook
        (BaaS ignores ``after_create_hook_wait_seconds`` and the wrapper is
        nohup'd).

        The body is base64-encoded here rather than quoted. Two reasons, both
        load-bearing:

        1. It is never spliced into shell syntax, so no quote, ``$(...)`` or
           heredoc delimiter in a caller's script can break out of the command
           this method builds.
        2. base64's alphabet has no braces, so BaaS's ``_safe_format_hook`` —
           which regex-substitutes ``{token}`` / ``{client_id}`` across the whole
           hook before running it — cannot reach inside the body and rewrite it.

        Output goes to its own log so the script's chatter is separable from the
        platform's inside the container, even though the two share one exit
        status upstream. The stage brackets the run with timestamped
        ``started`` / ``finished`` marker lines in that same log — with no
        deadline on the run, those markers are what tells a still-running script
        apart from a finished one, and the ``finished`` line carries the
        script's exit code.
        """
        encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
        # Runs as ``admin``, like every platform step (``_get_bootstrap_cmp``
        # and friends all use ``su admin -c``). The hook itself runs as root, so
        # an unwrapped user stage would hand a caller root inside their own
        # container and leave root-owned files behind under /home/admin.
        #
        # The body goes to ``mktemp`` and is removed afterwards: a fixed path
        # under the NAS-mounted home would persist a plaintext script across
        # restarts and survive a DELETE of it.
        #
        # Single-quoting is safe here: everything interpolated is either a fixed
        # path or base64 (alphabet [A-Za-z0-9+/=]), so the body cannot contain a
        # quote that closes this string. ``$f``/``$rc`` and the ``$(date ...)``
        # in the marker lines are expanded by the su'd shell at runtime, not by
        # this f-string.
        inner = (
            "f=$(mktemp)"
            f' && echo {encoded} | base64 -d > "$f"'
            f' && echo "[startup_script] started at $(date +%Y-%m-%dT%H:%M:%S%z)"'
            f" >> {STARTUP_SCRIPT_LOG}"
            f' && bash "$f" >> {STARTUP_SCRIPT_LOG} 2>&1'
            "; rc=$?"
            f'; echo "[startup_script] finished at $(date +%Y-%m-%dT%H:%M:%S%z)'
            f' rc=$rc" >> {STARTUP_SCRIPT_LOG}'
            '; rm -f "$f"'
        )
        return f"  su admin -c '{inner}' || true"

    def _get_destroy_cmd(
            self
    ):

        # 检查是否开启销毁前调用脚本功能
        invoke_enabled = False
        if self._system_config_service:
            try:
                from agentclaw.community.utils import env_utils
                current_env = env_utils.get_current_env()
                invoke_rsync = self._system_config_service.get_config(
                    config_key="invoke_rsync_before_release",
                    category="system",
                    env=current_env,
                )
                invoke_enabled = str(invoke_rsync).lower() == "true" if invoke_rsync else False
            except Exception as e:
                logger.warning(f"[BaasService.destroy_bot] Failed to get invoke_rsync_before_release config: {e}")
                invoke_enabled = False

        if not invoke_enabled:
            return None

        return "supervisorctl stop sync"

    def _should_mount_home_dir_storage(self, *, owner_id: str, bot_id: str) -> bool:
        """判断当前 bot 是否切换到 home 目录挂载。

        白名单配置读取失败时 fail closed，保持原 session 目录挂载。
        """
        try:
            from agentclaw.community.utils.env_utils import get_current_env

            return self._common_whitelist_service.is_bot_feature_enabled(
                business_code=ENGINE_DIR_MOUNT_WHITELIST_BUSINESS_CODE,
                param_code=ENGINE_DIR_MOUNT_WHITELIST_PARAM_CODE,
                owner_id=owner_id,
                bot_id=bot_id,
                env=get_current_env(),
                default=False,
            )
        except Exception as exc:
            logger.warning(
                "[BaasService._should_mount_home_dir_storage] "
                "Failed to check whitelist, fallback to sessions dir: "
                "owner_id=%s, bot_id=%s, error=%s",
                owner_id,
                bot_id,
                exc,
            )
            return False

    def _resolve_bot_type(self, bot_id: str, owner_id: str) -> str | None:
        """根据 bot_id + owner_id 查询 bot_type（供 outbound rule 选择 secret）。"""
        bot = self._resolve_bot_locator(bot_id, owner_id)
        return (bot or {}).get("bot_type")

    def _build_outbound_operation_rule(
        self,
        bot_id: str,
        owner_id: str,
        agent_pass_token: str = "",
        agent_code: str = "",
        engine_type: str = "",
        *,
        extra_properties: dict[str, Any] | None = None,
    ) -> OutBoundOperationRule:
        """构建出站操作规则 — 委托给注入的 ``OutboundRuleProvider`` (Rule 20)。

        - corp → ProdOutboundRuleProvider (AntGroup 网关域名 + Mist secret);
        - community / singlebox / pytest → 空规则 (无出站 header 注入)。

        各 profile 的行为完全由其 provider 实现决定,core 不做任何 None 回退。
        """
        return self._outbound_rule_provider.build_rule(
            bolt_id=bot_id,
            device_id="",
            owner_id=owner_id,
            agent_pass_token=agent_pass_token,
            agent_code=agent_code,
            engine_type=engine_type,
            bot_type_resolver=self._resolve_bot_type,
            extra_properties=extra_properties,
        )

    def _build_teclaw_outbound_operation_rule(
        self,
        *,
        agent_pass_token: str = "",
    ) -> OutBoundOperationRule | None:
        """Teclaw 出站规则 — 委托给注入的 ``OutboundRuleProvider``。

        是否返回 ``None`` 由 provider 实现决定(community plugin 返 ``None``)。
        """
        return self._outbound_rule_provider.build_agentpass_rule(
            agent_pass_token=agent_pass_token,
        )

    def update_teclaw_outbound_rule_by_bot_uuid(
        self,
        bot_uuid: str,
        *,
        agent_pass_token: str = "",
    ) -> list[dict[str, Any]] | None:
        """创建/发布后按 BaaS bot_uuid 更新 Teclaw PaaS 设备出站规则。

        三态返回值 —— 调用方需要区分"无需下发"和"设备还没准备好",
        否则会把一次没写成的下发当成成功(#527 回归的形态之一):

        - ``None``: 当前 provider 不做出站改写(community/local 的空规则),
          没有任何东西要写,调用方应视为完成。
        - ``[]``: 有规则要写,但设备还没就绪 —— BaaS 尚未返回设备,或设备的
          ``provider_device_id`` 还没落库(``start_device`` 才写入)。调用方应
          稍后重试,不能当成成功。
        - 非空列表: 该 Bot 名下每台设备都写入成功。

        为避免"部分成功"这种既不能重试也不算完成的中间态,先确认所有设备都有
        ``provider_device_id``,再逐台下发。
        """
        outbound_rule = self._build_teclaw_outbound_operation_rule(
            agent_pass_token=agent_pass_token,
        )
        if outbound_rule is None:
            return None

        devices = self.list_devices_by_bot_uuid(bot_uuid)
        if not devices:
            logger.warning(
                "[BaasService.update_teclaw_outbound_rule_by_bot_uuid] No devices found: bot_uuid=%s",
                bot_uuid,
            )
            return []

        pending = [
            device.get("device_uuid", "")
            for device in devices
            if not device.get("provider_device_id")
        ]
        if pending:
            logger.warning(
                "[BaasService.update_teclaw_outbound_rule_by_bot_uuid] Devices not ready "
                "(missing provider_device_id): bot_uuid=%s, device_uuids=%s",
                bot_uuid,
                pending,
            )
            return []

        updated_devices: list[dict[str, Any]] = []
        for device in devices:
            paas_device_id = device["provider_device_id"]
            device_uuid = device.get("device_uuid", "")
            self.update_device_outbound_rule(paas_device_id, outbound_rule, mode="replace")
            updated_devices.append({
                "device_uuid": device_uuid,
                "paas_device_id": paas_device_id,
            })

        return updated_devices

    @staticmethod
    def _outbound_rule_to_dict(outbound_rule: OutBoundOperationRule) -> dict[str, Any]:
        """将 OutBoundOperationRule 转为可序列化的 dict。"""
        return {
            "header_operation_rules": [
                {
                    "domains": rule.domains,
                    "action": rule.action,
                    "header_name": rule.header_name,
                    "value": rule.value,
                    "placeholder": getattr(rule, "placeholder", None),
                    "separator": getattr(rule, "separator", None),
                }
                for rule in outbound_rule.header_operation_rules
            ]
        }

    def get_device_by_uuid(self, device_uuid: str) -> dict[str, Any]:
        """根据 device_uuid 查询 BaaS 设备信息。

        调用 GET /api/v1/devices/{device_uuid}

        Args:
            device_uuid: BaaS 设备 UUID（带 DEVICE- 前缀）

        Returns:
            设备信息字典，包含 provider_device_id 等字段

        Raises:
            BaasServiceError: 查询失败
        """
        logger.info(f"[BaasService.get_device_by_uuid] Querying device: device_uuid={device_uuid}")

        try:
            response = self._http.get(
                f"/api/v1/devices/{device_uuid}", timeout=30.0
            )
            response.raise_for_status()
            response_data = response.json()

            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            data = response_data.get("data", {})
            logger.info(
                f"[BaasService.get_device_by_uuid] Success: device_uuid={device_uuid}, "
                f"provider_device_id={data.get('provider_device_id')}"
            )
            return data

        except httpx.HTTPStatusError as e:
            logger.error(
                f"[BaasService.get_device_by_uuid] HTTP error:  {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )

    def list_devices_by_bot_uuid(
        self,
        bot_uuid: str,
        tenant: str = "",
        *,
        timeout: float = 30.0,
    ) -> list[dict[str, Any]]:
        """根据 bot_uuid 查询该逻辑 Bot 下的所有 BaaS 设备。

        调用 GET /api/v1/bots/{bot_uuid}/devices?tenant={tenant}

        Args:
            bot_uuid: BaaS Bot UUID（即 binding.device_id）
            tenant: 租户名称，默认使用 self._tenant

        Returns:
            设备信息字典列表

        Raises:
            BaasServiceError: 查询失败
        """
        effective_tenant = tenant or self._tenant
        logger.info(
            f"[BaasService.list_devices_by_bot_uuid] Querying devices: "
            f"bot_uuid={bot_uuid}, tenant={effective_tenant}"
        )

        try:
            response = self._http.get(
                f"/api/v1/bots/{bot_uuid}/devices",
                params={"tenant": effective_tenant},
                timeout=timeout,
            )
            response.raise_for_status()
            response_data = response.json()

            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            # 返回值结构：data[0]["items"]
            data = response_data.get("data", [{}])
            items = data[0].get("items", []) if data else []
            logger.info(
                f"[BaasService.list_devices_by_bot_uuid] Success: "
                f"bot_uuid={bot_uuid}, total={len(items)}"
            )
            return items

        except httpx.HTTPStatusError as e:
            if _is_bot_not_found_response(e.response):
                # The BaaS structured "bot record is gone" 404 is an expected
                # business state, not a service fault — mirror the contract
                # already used by get_ws_info_by_bot_uuid so hot-update
                # callers can treat it as a non-retryable skip.
                logger.info(
                    "[BaasService.list_devices_by_bot_uuid] bot not found "
                    "(released/expired/unpublished): status=%s bot_uuid=%s "
                    "tenant=%s",
                    e.response.status_code,
                    bot_uuid,
                    effective_tenant,
                )
                raise BaasBotNotFoundError(
                    f"BaaS bot not found: {bot_uuid}"
                ) from e
            logger.error(
                f"[BaasService.list_devices_by_bot_uuid] HTTP error:  {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except Exception as e:
            # Transport-layer errors (httpx.ConnectError/TimeoutException/...) are
            # not HTTPStatusError; normalize to BaasServiceError so callers (e.g.
            # resolve_container_provider) can fall back instead of leaking a raw
            # httpx error into the publish flow.
            logger.error(
                f"[BaasService.list_devices_by_bot_uuid] Request error: {e}"
            )
            raise BaasServiceError(
                f"Failed to list devices by bot_uuid: {e}"
            )

    def restart_devices(
        self,
        bot_uuid: str,
        device_uuids: list[str],
        *,
        operator: str,
        request_id: str,
        tenant: str = "",
    ) -> dict[str, Any]:
        """重启指定设备（多实例场景）。

        调用 POST /api/v1/bots/{bot_uuid}/update-devices
        body: {"device_uuids": [...], "operator": ..., "request_id": ...,
        "auto_approve_publish": True}

        Args:
            bot_uuid: BaaS Bot UUID
            device_uuids: 要重启的设备 UUID 列表
            operator: 操作者身份（必填，BaaS 契约要求）
            request_id: 调用方提供的确定性关联 id（#197：取代原 uuid4，
                重试同一逻辑重启时保持稳定，便于日志追踪；BaaS 侧仅作关联，非去重键）
            tenant: 租户名称，默认使用 self._tenant

        Returns:
            BaaS API 返回的 data dict，含 publish_id

        Raises:
            BaasServiceError: 重启失败
        """
        if not request_id:
            raise BaasServiceError("request_id is required for restarting devices")
        effective_tenant = tenant or self._tenant
        logger.info(
            f"[BaasService.restart_devices] Restarting devices: "
            f"bot_uuid={bot_uuid}, device_uuids={device_uuids}, "
            f"operator={operator}, request_id={request_id}, "
            f"tenant={effective_tenant}"
        )

        payload: dict[str, Any] = {
            "device_uuids": device_uuids,
            "operator": operator,
            "request_id": request_id,
            "auto_approve_publish": True,
        }

        try:
            data = self._post_bots_api(
                path=f"/api/v1/bots/{bot_uuid}/update-devices",
                payload=payload,
                action="restart_devices",
                tenant=effective_tenant,
            )
            logger.info(
                f"[BaasService.restart_devices] Success: "
                f"bot_uuid={bot_uuid}, publish_id={data.get('publish_id')}"
            )
            return data

        except httpx.HTTPStatusError as e:
            logger.error(
                f"[BaasService.restart_devices] HTTP error:  {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except BaasServiceError:
            raise
        except Exception as e:
            logger.error(
                f"[BaasService.restart_devices] Request error: {e}"
            )
            raise BaasServiceError(
                f"Failed to restart devices: {e}"
            )

    def resolve_container_provider(
        self,
        bot: Dict[str, Any],
        *,
        default_provider: str = DEFAULT_DEVICE_PROVIDER,
    ) -> str:
        """Resolve a bot's ``device_provider`` from its engine.

        A bot's container type follows its engine: a ``teclaw`` engine runs in a
        teclaw (pull-based external) container, everything else uses the default
        (``baas``). arca and baas both route to ``ArcaSnapshotProducer``, so
        non-teclaw bots are byte-for-byte unchanged.

        This is the creation-time intent (the engine is the single source of
        truth) — baas is **not** queried for the bot's container. Once draft
        creation is migrated onto baas, this can become a real container query
        against the bot's provisioned device.

        Args:
            bot: Bot info dict; its ``active_engine`` decides the container.
            default_provider: Token for non-teclaw bots.

        Returns:
            A ``device_provider`` token (``teclaw`` or ``default_provider``).
        """
        active_engine = bot.get("active_engine") if bot else None
        return resolve_device_provider(
            active_engine, default_provider=default_provider
        )

    def upgrade_bot(
        self,
        bot_uuid: str,
        bot: Dict[str, Any],
        owner_id: str,
        request_id: str,
        migration_path: Optional[str],
        device_count: int = 1,
        stage: str | None = None,
        version: str = "1",
        template_uuid: Optional[str] = None,
        auto_approve_publish: bool = True,
        mount_home_dir_storage: bool | None = None,
        ext_info: Optional[Dict[str, Any]] = None,
        extra_envs: Optional[Dict[str, Any]] = None,
        template_config: Optional[Dict[str, Any]] = None,
        in_place: bool = False,
    ) -> Dict[str, Any]:
        """调用 BaaS 层 API 升级 Bot。

        调用 POST /api/v1/bots/{bot_uuid}/update

        内部通过 _build_create_bot_payload 构建 config（与 create_bot 一致）。

        Args:
            bot_uuid: Bot UUID
            owner_id: 操作者用户 ID
            request_id: 请求 ID（32-64字符，字母/数字/连字符/下划线）
            bot: Bot 信息字典，包含: bot_id, entity_id, entity_type, bot_name, bot_desc, active_engine
            migration_path: 发布态迁移源目录；普通重启可传 None
            device_count: int = 1, 拉起设备实例数
            stage: 发布阶段；None 时不向启动脚本传 --stage
            version: str = "1", 发布版本
            template_uuid: 模板 UUID（可选，不传则使用默认模板）
            mount_home_dir_storage: 是否使用 home 目录 NAS；None 时由底层挂载逻辑按白名单解析
            extra_envs: 追加写入容器的环境变量。原地重启时由上层按 applicationCoding/
                personalCoding + 引擎门控构造（BOT_TYPE / RELAY_DEFAULT_MODEL /
                RELAY_DEFAULT_RUNTIME 等），与 create 路径同口径透传，缺省 None 时
                envs 退化为 AGENTCLAW_ENGINE 单值，service bot 升级链路零差异。
            template_config: 上层选择 template 时携带的沙箱覆写配置（镜像/规格/envs），
                与 create_bot 一致；缺省 None 时不触发 SandboxOverrides。

        Returns:
            BaaS 层返回的信息，包含：
            - bot_uuid: Bot UUID
            - publish_id: 升级工作流 ID（如果触发了 UPDATE 发布）
            - request_id: 请求 ID

        Raises:
            BaasServiceError: 升级失败
        """
        # 发布态 service upgrade 必须有迁移源；草稿重启不迁移，允许为空。
        if (
            bot.get("bot_type") == "service"
            and stage in {PublishStage.VERIFY.value, PublishStage.ONLINE.value}
            and not migration_path
        ):
            raise BaasServiceError("migration_path is required for upgrading bot")

        logger.info(
            f"[BaasService.upgrade_bot] "
            f"Upgrading bot in BaaS: bot_uuid={bot_uuid}, operator={owner_id}, request_id={request_id}"
        )

        # 构建请求体
        payload = self._build_create_bot_payload(
            bot=bot,
            owner_id=owner_id,
            request_id=request_id,
            device_count=device_count,
            migration_path=migration_path or "",
            stage=stage,
            version=version,
            template_uuid=template_uuid,
            auto_approve_publish=auto_approve_publish,
            mount_home_dir_storage=mount_home_dir_storage,
            ext_info=ext_info,
            extra_envs=extra_envs,
            template_config=template_config,
            in_place=in_place,
        )

        logger.info(
            f"[BaasService.upgrade_bot] "
            f"Upgrading bot in BaaS: bot_uuid={bot_uuid}, operator={owner_id}, "
            f"request_id={request_id}, payload={_redact_payload_for_log(payload)}"
        )

        # 调用 BaaS 层 API
        try:
            return self._post_bots_api(
                path=f"/api/v1/bots/{bot_uuid}/update",
                payload=payload,
                action="upgrade_bot",
            )

        except httpx.HTTPStatusError as e:
            logger.error(
                f"[BaasService.upgrade_bot] HTTP error: {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            raise
        except Exception as e:
            logger.error(
                f"[BaasService.upgrade_bot] "
                f"Failed to upgrade bot in BaaS: {e}"
            )
            raise

    def update_device_outbound_rule(
        self, paas_device_id: str, outbound_rule: OutBoundOperationRule,
        *, mode: Literal["append", "replace"] = "append",
    ) -> bool:
        """更新 PaaS 设备的出站 header 规则。

        默认使用 append 模式去重替换匹配规则，保留独立下发的其他 header。
        Teclaw 全局规则使用默认替换语义，不发送 mode 参数（append 仅支持 session 规则）。
        调用 PUT /api/v1/paas/devices/{paas_device_id}/outbound-rule?mode=append

        Args:
            paas_device_id: PaaS 设备 ID（即 provider_device_id）
            outbound_rule: 出站规则对象

        Returns:
            是否更新成功

        Raises:
            BaasServiceError: 更新失败
        """
        route = f"/api/v1/paas/devices/{paas_device_id}/outbound-rule"
        payload = self._outbound_rule_to_dict(outbound_rule)
        # COSEC: rule values/placeholders may contain credentials; log descriptors only.
        rules = [
            {"domains": rule.domains, "header_name": rule.header_name, "action": rule.action}
            for rule in outbound_rule.header_operation_rules
        ]
        started = time.perf_counter()
        status_code = None
        result_code = None
        logger.info(
            "baas_outbound_update_requested system=baas operation=update_device_outbound_rule "
            "method=PUT route=%s paas_device_id=%s mode=%s mode_query_present=%s rules=%s",
            route, paas_device_id, mode, mode == "append", rules,
        )
        try:
            response = self._http.put(
                route,
                **({"params": {"mode": "append"}} if mode == "append" else {}),
                json=payload,
                timeout=30.0,
            )
            status_code = response.status_code
            response.raise_for_status()
            response_data = response.json()
            result_code = response_data.get("code")

            if result_code != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            logger.info(
                "baas_outbound_update_succeeded system=baas operation=update_device_outbound_rule "
                "paas_device_id=%s mode=%s status_code=%s result_code=%s duration_ms=%s",
                paas_device_id, mode, status_code, result_code,
                int((time.perf_counter() - started) * 1000),
            )
            return True

        except Exception as exc:
            # Keep ERROR for every failure, including HTTP 502
            # DEVICE_CONNECTION_FAILED: that response also covers network loss
            # of a live sandbox, so downgrading it would hide real outages.
            # Never log the raw body or exception text — BaaS error payloads
            # can echo submitted rule values; only the sanitized structured
            # error_code is logged.
            logger.error(
                "baas_outbound_update_failed system=baas operation=update_device_outbound_rule "
                "paas_device_id=%s mode=%s status_code=%s result_code=%s "
                "error_type=%s error_code=%s duration_ms=%s",
                paas_device_id, mode, status_code, result_code, type(exc).__name__,
                safe_baas_error_code(exc),
                int((time.perf_counter() - started) * 1000),
            )
            if isinstance(exc, httpx.HTTPStatusError):
                raise BaasServiceError(
                    _sanitize_baas_error_text(
                        exc.response.status_code, exc.response.text
                    )
                ) from exc
            raise

    def append_token_outbound_rule(
        self,
        *,
        paas_device_id: str,
        header_name: str,
        action: str,
        token: str,
        plugin_code: str,
        domains: tuple[str, ...] = (),
    ) -> bool:
        """Append one plugin-owned token header without replacing existing rules."""
        # COSEC: paas_device_id is interpolated into a relative BaaS URL; reuse
        # the strict Caller validator so database/plugin values cannot alter the path.
        paas_device_id_valid = self._is_valid_paas_device_id(paas_device_id)
        if not paas_device_id_valid or not token or action != "set" or not header_name:
            logger.warning(
                "token_outbound_append_rejected_invalid_input plugin_code=%s "
                "paas_device_id_valid=%s header_name_present=%s action=%s token_present=%s",
                plugin_code,
                paas_device_id_valid,
                bool(header_name),
                action,
                bool(token),
            )
            raise ValueError("invalid token outbound rule")
        rule = OutBoundOperationRule(
            header_operation_rules=(
                HeaderOperationRule(
                    domains=list(domains),
                    action=action,
                    header_name=header_name,
                    value=token,
                ),
            )
        )
        logger.info(
            "token_outbound_append_started plugin_code=%s paas_device_id=%s "
            "header_name=%s rule_count=%s",
            plugin_code,
            paas_device_id,
            header_name,
            len(rule.header_operation_rules),
        )
        started = time.perf_counter()
        try:
            response = self._http.put(
                f"/api/v1/paas/devices/{paas_device_id}/outbound-rule?mode=append",
                json=self._outbound_rule_to_dict(rule),
                timeout=30.0,
            )
            response.raise_for_status()
            response_data = response.json()
            if response_data.get("code") != 0:
                logger.warning(
                    "token_outbound_append_rejected plugin_code=%s status_code=%s "
                    "result_code=%s elapsed_ms=%s",
                    plugin_code,
                    response.status_code,
                    response_data.get("code"),
                    int((time.perf_counter() - started) * 1000),
                )
                raise BaasServiceError("BaaS token outbound append rejected")
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "token_outbound_append_http_failed plugin_code=%s status_code=%s "
                "elapsed_ms=%s",
                plugin_code,
                exc.response.status_code,
                int((time.perf_counter() - started) * 1000),
            )
            raise BaasServiceError("BaaS token outbound append failed") from exc
        except BaasServiceError:
            raise
        except Exception as exc:
            logger.warning(
                "token_outbound_append_failed plugin_code=%s status_code=%s "
                "error_type=%s elapsed_ms=%s",
                plugin_code,
                None,
                type(exc).__name__,
                int((time.perf_counter() - started) * 1000),
            )
            raise BaasServiceError("BaaS token outbound append failed") from exc
        logger.info(
            "token_outbound_append_succeeded plugin_code=%s paas_device_id=%s "
            "header_name=%s status_code=%s elapsed_ms=%s",
            plugin_code,
            paas_device_id,
            header_name,
            response.status_code,
            int((time.perf_counter() - started) * 1000),
        )
        return True

    def append_token(
        self,
        *,
        paas_device_id: str,
        header_name: str,
        action: str,
        token: str,
        plugin_code: str,
        domains: tuple[str, ...] = (),
    ) -> bool:
        """Implement the neutral TokenOutboundAppender contract."""
        return self.append_token_outbound_rule(
            paas_device_id=paas_device_id,
            header_name=header_name,
            action=action,
            token=token,
            plugin_code=plugin_code,
            domains=domains,
        )

    def append_caller_outbound_rule(
        self,
        paas_device_id: str,
        caller_rule: OutBoundOperationRule,
        *,
        session_key: str | None = None,
    ) -> bool:
        """Append a Caller overlay and log its session context."""
        payload = self._outbound_rule_to_dict(caller_rule)
        logged_payload = {"header_operation_rules": [
            {**rule, "value": "[REDACTED]"} for rule in payload["header_operation_rules"]
        ]}
        params = {"mode": "append"}
        if session_key is not None:
            params["session_key"] = session_key
        route = f"/api/v1/paas/devices/{paas_device_id}/outbound-rule"
        started_at = time.monotonic()
        operation_id = uuid.uuid4().hex
        fields = {"system": "baas", "direction": "outbound", "operation": "caller_outbound_append",
                  "operation_id": operation_id, "method": "PUT", "route": route,
                  "params": params, "body": logged_payload}
        logger.info("caller_outbound_append_started fields=%s", fields)
        response = None
        response_data = None
        try:
            response = self._http.put(route, params=params, json=payload, timeout=30.0)
            try:
                response_data = response.json()
            except ValueError:
                response_data = {"response_type": "non_json", "length": len(response.content)}
            response.raise_for_status()
            if not isinstance(response_data, dict) or response_data.get("code") != 0:
                raise BaasServiceError("BaaS Caller outbound append rejected")
        except Exception as exc:
            error_message = str(exc)
            for rule in caller_rule.header_operation_rules:
                if rule.value:
                    error_message = error_message.replace(rule.value, "[REDACTED]")
            logger.warning(
                "caller_outbound_append_failed fields=%s status_code=%s duration_ms=%.1f "
                "error_type=%s error_message=%s response=%s",
                fields, getattr(response, "status_code", None),
                (time.monotonic() - started_at) * 1000, type(exc).__name__, error_message,
                response_data,
            )
            raise BaasServiceError("BaaS Caller outbound append failed") from None
        logger.info(
            "caller_outbound_append_succeeded fields=%s status_code=%s duration_ms=%.1f response=%s",
            fields, response.status_code, (time.monotonic() - started_at) * 1000,
            response_data,
        )
        return True

    def _active_token_replica_devices(self, bot_uuid: str) -> list[dict[str, Any]]:
        # The grouped /devices endpoint includes historical bot records. Resolve
        # the live bot row before inspecting devices, even if a stale row still
        # has a device marked ACTIVE.
        def read(path: str) -> dict[str, Any]:
            started = time.monotonic()
            fields = {"system": "baas", "operation": "token_replica_inventory",
                      "operation_id": uuid.uuid4().hex, "method": "GET", "route": path,
                      "tenant": self._tenant, "bot_uuid": bot_uuid}
            logger.info("token_replica_inventory_started fields=%s", fields)
            try:
                data = self._get_bots_api(path, "token_replica_inventory", log_response=False, timeout=3.0)
            except Exception as exc:
                logger.warning(
                    "token_replica_inventory_failed fields=%s error_type=%s duration_ms=%.1f",
                    fields, type(exc).__name__, (time.monotonic() - started) * 1000,
                )
                raise
            logger.info(
                "token_replica_inventory_succeeded fields=%s status=%s duration_ms=%.1f",
                fields, data.get("bot_status") or data.get("status"), (time.monotonic() - started) * 1000,
            )
            return data

        status = read(f"/api/v1/bots/{bot_uuid}/device-status")
        bot_id = status.get("bot_id")
        if (status.get("bot_uuid") != bot_uuid or status.get("bot_status") != "ACTIVE"
                or type(bot_id) is not int or bot_id <= 0):
            raise BaasOutboundTargetError("target_not_found")
        detail = read(f"/api/v1/bots/{bot_id}/detail-by-id")
        if (detail.get("bot_uuid") != bot_uuid or detail.get("id") != bot_id
                or detail.get("status") != "ACTIVE"):
            raise BaasOutboundTargetError("target_not_found")
        return detail.get("devices") or []

    def list_runtime_devices(
        self, binding: DeviceBindingRecord, *, device_uuid: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return all active targets of the current logical Bot record.

        Unlike legacy token-target lookup, an omitted UUID enumerates every
        current replica. An empty UUID is treated as omitted; nonempty UUID
        selection must resolve exactly once.
        """
        started = time.monotonic()
        if device_uuid == "":
            logger.info("runtime_device_uuid_normalized binding_id=%s reason=empty", binding.id)
            device_uuid = None
        fields = {"binding_id": binding.id, "provider": binding.device_provider, "device_uuid": device_uuid}
        logger.info("runtime_device_inventory_started fields=%s", fields)
        try:
            if str(binding.status).upper() != "ACTIVE":
                raise BaasOutboundTargetError("binding_unavailable")
            provider = binding.device_provider
            if provider in ("baas", "teclaw"):
                bot_uuid = binding.device_id
                # COSEC: the logical identifier enters a fixed relative URL.
                if not isinstance(bot_uuid, str) or not re.fullmatch(r"[A-Za-z0-9._~-]+", bot_uuid):
                    raise BaasOutboundTargetError("invalid_target")
                devices = [device for device in self._active_token_replica_devices(bot_uuid)
                           if device.get("status") == "ACTIVE"]
                if device_uuid is not None:
                    devices = [device for device in devices if device.get("device_uuid") == device_uuid]
            elif provider == "arca":
                props = binding.device_props if isinstance(binding.device_props, dict) else {}
                devices = [{"device_uuid": props.get("device_uuid"), "provider_device_id": props.get("sandbox_id")}]
                if device_uuid is not None:
                    devices = [device for device in devices if device.get("device_uuid") == device_uuid]
            else:
                raise BaasOutboundTargetError("unsupported_provider")
            if not devices:
                raise BaasOutboundTargetError("target_not_found")
            if device_uuid is not None and len(devices) != 1:
                raise BaasOutboundTargetError("target_ambiguous")
            targets = []
            for device in devices:
                target = device.get("provider_device_id")
                if not self._is_valid_paas_device_id(target):
                    raise BaasOutboundTargetError("invalid_target")
                if provider == "arca" and not target.startswith("ARCA-SANDBOX-"):
                    raise BaasOutboundTargetError("invalid_target")
                targets.append({"device_uuid": device.get("device_uuid"), "provider_device_id": target})
        except Exception as exc:
            logger.warning(
                "runtime_device_inventory_failed fields=%s reason=%s error_type=%s duration_ms=%.1f",
                fields, getattr(exc, "reason", "query_failed"), type(exc).__name__, (time.monotonic() - started) * 1000,
            )
            raise
        logger.info(
            "runtime_device_inventory_succeeded fields=%s targets=%s duration_ms=%.1f",
            fields, targets, (time.monotonic() - started) * 1000,
        )
        return targets

    def resolve_token_outbound_device_id(
        self, binding: DeviceBindingRecord | None, *, device_uuid: str | None = None,
    ) -> str:
        """Resolve an authorized runtime binding to its token append target.

        BaaS requires one current device; ARCA uses the stored sandbox ID
        with its numeric template suffix intact. No template lookup is made.
        Domain failures raise BaasOutboundTargetError; query failures propagate.
        """
        started_at = time.monotonic()
        binding_id = getattr(binding, "id", None)
        provider = getattr(binding, "device_provider", None)
        logger.info(
            "token_outbound_target_resolution_started binding_id=%s provider=%s "
            "reason=pending error_type=none",
            binding_id, provider,
        )
        try:
            if binding is None or str(getattr(binding, "status", "")).upper() != "ACTIVE":
                raise BaasOutboundTargetError("binding_unavailable")
            if device_uuid == "":
                raise BaasOutboundTargetError("target_not_found")
            if provider not in ("baas", "arca", "teclaw"):
                raise BaasOutboundTargetError("unsupported_provider")
            if provider in ("baas", "teclaw"):
                bot_uuid = getattr(binding, "device_id", None)
                if not bot_uuid:
                    raise BaasOutboundTargetError("target_not_found")
                # COSEC: the logical ID also enters a fixed relative URL.
                if not isinstance(bot_uuid, str) or not re.fullmatch(
                    r"[A-Za-z0-9._~-]+", bot_uuid,
                ):
                    raise BaasOutboundTargetError("invalid_target")
                if device_uuid is None:
                    devices = self.list_devices_by_bot_uuid(bot_uuid, timeout=3.0)
                else:
                    devices = self._active_token_replica_devices(bot_uuid)
                    # Only the authorized logical bot's current devices can be selected.
                    devices = [
                        device for device in devices
                        if device.get("device_uuid") == device_uuid
                        and device.get("status") == "ACTIVE"
                    ]
                if not devices:
                    raise BaasOutboundTargetError("target_not_found")
                if len(devices) != 1:
                    raise BaasOutboundTargetError("target_ambiguous")
                target = devices[0].get("provider_device_id")
            else:
                props = getattr(binding, "device_props", None)
                if device_uuid is not None and (
                    not isinstance(props, dict) or props.get("device_uuid") != device_uuid
                ):
                    raise BaasOutboundTargetError("target_not_found")
                target = props.get("sandbox_id") if isinstance(props, dict) else None
                if target is None or target == "":
                    raise BaasOutboundTargetError("target_not_found")
            if not self._is_valid_paas_device_id(target):
                raise BaasOutboundTargetError("invalid_target")
            assert isinstance(target, str)
            # COSEC: BaaS parses ARCA's @suffix as an integer template ID.
            # Reject fallback-to-template-0 inputs, without restricting BaaS IDs.
            if provider == "arca" and (
                not target.startswith("ARCA-SANDBOX-")
                or not all("0" <= char <= "9" for char in target.rpartition("@")[2])
            ):
                raise BaasOutboundTargetError("invalid_target")
        except Exception as exc:
            reason = exc.reason if isinstance(exc, BaasOutboundTargetError) else "query_failed"
            logger.warning(
                "token_outbound_target_resolution_failed binding_id=%s provider=%s "
                "reason=%s error_type=%s duration_ms=%.1f",
                binding_id, provider, reason, type(exc).__name__,
                (time.monotonic() - started_at) * 1000,
            )
            raise
        logger.info(
            "token_outbound_target_resolution_succeeded binding_id=%s provider=%s "
            "explicit_device=%s reason=resolved error_type=none duration_ms=%.1f",
            binding_id, provider, device_uuid is not None, (time.monotonic() - started_at) * 1000,
        )
        return target

    def update_caller_identity(
        self,
        *,
        bot_id: str,
        owner_user_id: str,
        caller_user_id: str,
        caller_token: CallerToken,
        stage: str,
        publish_id: int | None,
        entity_id: str | None = None,
        binding_id: int | None = None,
        is_test_exchange: bool = False,
        session_key: str | None = None,
    ) -> None:
        """Install one Caller-token overlay on the Bot's current BaaS device."""
        if (
            not caller_token.access_token
            or caller_token.subject_user_id != caller_user_id
        ):
            raise CallerCredentialError(CALLER_CREDENTIAL_REQUEST_INVALID)

        if entity_id is not None:
            bot = self._bot_repo.get_by_id_and_entity(bot_id, entity_id)
        else:
            try:
                # COSEC: do not select an arbitrary duplicate Bot when callers
                # omit entity_id; the caller credential target must be unique.
                bot = self._bot_repo.get_unique_by_id(bot_id)
            except BotLookupAmbiguousError as exc:
                logger.warning(
                    "caller_identity_update_rejected_ambiguous_bot bot_id=%s",
                    bot_id,
                )
                raise CallerCredentialError(CALLER_TARGET_AMBIGUOUS) from exc
        # COSEC: an entity-scoped lookup is not authorization; require the
        # resolved Bot owner to match the identity already resolved upstream.
        if (
            not bot
            or (not is_test_exchange and bot.get("bot_type") != "service")
            or bot.get("status") != "ACTIVE"
            or str(bot.get("owner_id") or "") != owner_user_id
        ):
            raise CallerCredentialError(CALLER_TARGET_NOT_FOUND)

        use_supplied_binding_id = self._is_valid_caller_binding_id(binding_id)
        resolved_binding_id = (
            binding_id
            if use_supplied_binding_id
            else self._resolve_caller_binding_id(
                bot=bot,
                bot_id=bot_id,
                owner_user_id=owner_user_id,
                stage=stage,
                publish_id=publish_id,
            )
        )
        binding = self._device_binding_repo.get_by_id(resolved_binding_id)
        is_teclaw = binding is not None and binding.device_provider == "teclaw"
        if is_teclaw and (session_key is None or not session_key.strip()):
            logger.warning("caller_session_key_rejected bot_id=%s binding_id=%s reason=missing_session_key", bot_id, resolved_binding_id)
            raise CallerCredentialError(CALLER_CREDENTIAL_REQUEST_INVALID)
        try:
            paas_device_id = self.resolve_token_outbound_device_id(binding)
        except BaasOutboundTargetError as exc:
            code = (
                CALLER_TARGET_AMBIGUOUS
                if exc.reason == "target_ambiguous"
                else CALLER_TARGET_NOT_FOUND
            )
            raise CallerCredentialError(code) from exc

        caller_rule = self._outbound_rule_provider.build_caller_rule(
            caller_token=caller_token.access_token,
        )
        if not self._is_valid_caller_rule(caller_rule, caller_token.access_token):
            raise CallerCredentialError(CALLER_OUTBOUND_INVALID)
        assert caller_rule is not None
        logger.info(
            "caller_outbound_update_started bot_id=%s stage=%s rule_count=%s "
            "entity_scoped=%s supplied_binding_id=%s test_exchange=%s",
            bot_id,
            stage,
            len(caller_rule.header_operation_rules),
            entity_id is not None,
            use_supplied_binding_id,
            is_test_exchange,
        )
        try:
            session_kwargs = {"session_key": session_key} if is_teclaw else {}
            updated = self.append_caller_outbound_rule(paas_device_id, caller_rule, **session_kwargs)
        except Exception as exc:
            logger.warning(
                "caller_outbound_update_failed bot_id=%s stage=%s error_type=%s "
                "entity_scoped=%s supplied_binding_id=%s test_exchange=%s",
                bot_id,
                stage,
                type(exc).__name__,
                entity_id is not None,
                use_supplied_binding_id,
                is_test_exchange,
            )
            raise CallerCredentialError(CALLER_OUTBOUND_UPDATE_FAILED) from exc
        if not updated:
            raise CallerCredentialError(CALLER_OUTBOUND_UPDATE_FAILED)
        logger.info(
            "caller_outbound_update_succeeded bot_id=%s stage=%s entity_scoped=%s "
            "supplied_binding_id=%s test_exchange=%s",
            bot_id,
            stage,
            entity_id is not None,
            use_supplied_binding_id,
            is_test_exchange,
        )

    @staticmethod
    def _is_valid_caller_binding_id(binding_id: object) -> bool:
        return (
            isinstance(binding_id, int)
            and not isinstance(binding_id, bool)
            and binding_id > 0
        )

    def _resolve_caller_binding_id(
        self,
        *,
        bot: Dict[str, Any],
        bot_id: str,
        owner_user_id: str,
        stage: str,
        publish_id: int | None,
    ) -> int:
        if stage == PublishStage.DRAFT.value:
            binding_id = bot.get("binding_id")
        elif stage in {PublishStage.VERIFY.value, PublishStage.ONLINE.value}:
            if publish_id is None:
                # Delayed to avoid the engine_runtime package's composition
                # imports forming a cycle while service_bot is initialized.
                from agentclaw.community.core.engine_runtime.stage import (
                    DeviceNotBoundError,
                    EngineStageNotLiveError,
                    resolve_stage_bind_id,
                )

                try:
                    binding_id = resolve_stage_bind_id(
                        self._bot_publish_repo,
                        self._device_binding_repo,
                        bot_pk=int(bot.get("id") or 0),
                        bot_id=bot_id,
                        stage=stage,
                        env=str(bot.get("env") or ""),
                    )
                except (DeviceNotBoundError, EngineStageNotLiveError, ValueError) as exc:
                    raise CallerCredentialError(CALLER_TARGET_NOT_FOUND) from exc
            else:
                # Retain the internal/legacy exact-version path.  The public
                # OpenAPI no longer accepts publish_id and always uses the
                # server-selected live release above.
                if (
                    not isinstance(publish_id, int)
                    or isinstance(publish_id, bool)
                    or publish_id <= 0
                ):
                    raise CallerCredentialError(CALLER_CREDENTIAL_REQUEST_INVALID)
                record = self._bot_publish_repo.get_by_id(publish_id)
                if (
                    record is None
                    or getattr(record, "source_bot_id", None) != bot_id
                    or getattr(record, "owner_id", None) != owner_user_id
                ):
                    raise CallerCredentialError(CALLER_TARGET_NOT_FOUND)
                ext = getattr(record, "ext", None)
                binding_id = (
                    (ext.get("binding") or {}).get(stage)
                    if isinstance(ext, dict)
                    else None
                )
        else:
            raise CallerCredentialError(CALLER_CREDENTIAL_REQUEST_INVALID)
        if not self._is_valid_caller_binding_id(binding_id):
            raise CallerCredentialError(CALLER_TARGET_NOT_FOUND)
        return binding_id

    @staticmethod
    def _is_valid_caller_rule(
        caller_rule: OutBoundOperationRule | None,
        access_token: str,
    ) -> bool:
        if caller_rule is None:
            return False
        return any(
            rule.header_name == "x-caller-token"
            and rule.action == "set"
            and rule.value == access_token
            for rule in caller_rule.header_operation_rules
        )

    @staticmethod
    def _is_valid_paas_device_id(value: object) -> bool:
        if not isinstance(value, str) or not value or len(value) > 256:
            return False
        device_id, separator, template_id = value.partition("@")
        if not (device_id and separator and template_id and "@" not in template_id):
            return False
        # COSEC: the BaaS client interpolates this database-sourced identifier
        # into a fixed relative URL, so reject path/control characters first.
        safe_chars = frozenset(
            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~"
        )
        return all(char in safe_chars for char in device_id + template_id)

    def get_sandbox_id_from_publish_record(
        self,
        record,
        user_id: str,
    ) -> str | None:
        """从发布记录获取 sandbox_id。

        从 record.ext.binding 中获取 bind_id，再通过 get_ws_info 获取设备信息，
        最后解析 sandbox_id。

        Args:
            record: BotPublishRecord 发布记录
            user_id: 用户 ID，用于设备亲和性路由

        Returns:
            sandbox_id，如果无法获取则返回 None
        """
        try:
            # 从 ext 扩展字段按发布状态获取 bind_id
            from agentclaw.community.core.service_bot.repository.models import select_stage_bind_id

            ext = record.ext or {}
            binding_info = ext.get("binding", {})
            bind_id = select_stage_bind_id(binding_info, record.status)

            if not bind_id:
                logger.warning(
                    f"[BaasService.get_sandbox_id_from_publish_record] "
                    f"publish_id={record.id} bind_id not found in ext"
                )
                return None

            ws_info = self.get_ws_info(bind_id=bind_id, device_affinity=user_id)
            target = ws_info.target
            # target 格式: ARCA_{sandbox_id}:{port}
            if not target or not target.startswith("ARCA_"):
                logger.warning(
                    f"[BaasService.get_sandbox_id_from_publish_record] "
                    f"publish_id={record.id} target is not Arca: {target}"
                )
                return None

            target_without_prefix = target[5:]  # 去掉 "ARCA_"
            sandbox_id = target_without_prefix.rsplit(":", 1)[0]
            logger.info(
                f"[BaasService.get_sandbox_id_from_publish_record] "
                f"Got sandbox_id={sandbox_id} for publish_id={record.id}"
            )
            return sandbox_id

        except Exception as e:
            logger.error(
                f"[BaasService.get_sandbox_id_from_publish_record] "
                f"Failed for publish_id={record.id}: {e}"
            )
            return None

    def get_http_info(
        self,
        *,
        bind_id: int,
        port: int,
        path: str = "",
        tenant: Optional[str] = None,
        device_affinity: Optional[str] = None,
        device_uuid: Optional[str] = None,
        ws_conn_mode: Optional[str] = None,
        timeout: float = 5.0,
    ) -> HttpConnectionInfo:
        """获取容器 HTTP 连接信息。

        调用 GET /api/v1/bots/{device_id}/http-info?tenant=&port=&path=&device_affinity=&device_uuid=&ws_conn_mode=
        BaaS 端 endpoint：commit 9d4622c1e 引入（plan-01 接入）。

        Args:
            bind_id: 设备绑定 ID（ac_entity_device_binding.id）
            port: 目标 HTTP 端口（adapter 通常 20010-20099）
            path: HTTP path（用于 BaaS 审计 / 日志；BaaS 不解释）
            tenant: 租户名称，默认走 self._tenant
            device_affinity: 设备亲和性标识，用于一致性哈希粘性选择
            device_uuid: 多实例 service bot 场景锁定特定实例；不传则 BaaS 自动选
                活跃实例。与 ``get_ws_info`` 的 ``device_uuid`` 参数对称 —— 文件
                读写等经 invoke_http 的链路用它把实例选择传达到 BaaS /http-info。
            timeout: HTTP 请求超时（秒）

        Returns:
            HttpConnectionInfo: HTTP 连接信息 (http_url, token)

        Raises:
            BaasServiceError: BaaS 不可达 / 404 / 5xx / 网络 / 超时 / 业务 code≠0
        """
        # 从 DeviceBindingRepository 获取 device_id
        device_binding_repo = self._device_binding_repo
        binding = device_binding_repo.get_by_id(bind_id)
        if binding is None:
            raise BaasServiceError(f"Device binding not found: bind_id={bind_id}")

        device_id = binding.device_id
        effective_tenant = tenant or self._tenant
        logger.info(
            f"[BaasService.get_http_info] "
            f"Getting http info: bind_id={bind_id}, device_id={device_id}, "
            f"tenant={effective_tenant}, port={port}, path={path}, "
            f"device_affinity={device_affinity}, device_uuid={device_uuid}"
        )

        params: dict[str, Any] = {
            "tenant": effective_tenant,
            "port": port,
            "path": path,
        }
        if device_affinity:
            params["device_affinity"] = device_affinity
        if device_uuid:
            params["device_uuid"] = device_uuid
        if ws_conn_mode:
            params["ws_conn_mode"] = ws_conn_mode

        try:
            response = self._http.get(
                f"/api/v1/bots/{device_id}/http-info",
                params=params,
                timeout=timeout,
            )
            response.raise_for_status()

            response_data = response.json()

            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            data = response_data.get("data", {})
            result = HttpConnectionInfo(
                http_url=data["http_url"],
                token=data["token"],
                target=data["target"],
            )

            logger.info(
                f"[BaasService.get_http_info] "
                f"Got http info: bind_id={bind_id}, device_id={device_id}, "
                f"http_url={result.http_url}"
            )

            return result

        except httpx.HTTPStatusError as e:
            if _is_no_active_devices_response(e.response) or _is_no_devices_response(e.response):
                logger.info(
                    "[BaasService.get_http_info] no active device: "
                    "status=%s bind_id=%s device_id=%s tenant=%s port=%s path=%s "
                    "device_affinity=%s device_uuid=%s",
                    e.response.status_code,
                    bind_id,
                    device_id,
                    effective_tenant,
                    port,
                    path,
                    device_affinity,
                    device_uuid,
                )
                raise BaasNoActiveDevicesError(status_code=e.response.status_code) from e
            if _is_bot_not_found_response(e.response):
                logger.info(
                    "[BaasService.get_http_info] bot not found "
                    "(released/expired/unpublished): status=%s bind_id=%s "
                    "device_id=%s tenant=%s port=%s path=%s "
                    "device_affinity=%s device_uuid=%s",
                    e.response.status_code,
                    bind_id,
                    device_id,
                    effective_tenant,
                    port,
                    path,
                    device_affinity,
                    device_uuid,
                )
                raise BaasBotNotFoundError(
                    f"BaaS bot not found: {device_id}"
                ) from e
            if e.response.status_code >= 500:
                raise BaasTransientServiceError(
                    f"BaaS HTTP connection resolution unavailable: {e.response.status_code}"
                ) from e
            logger.error(
                "[BaasService.get_http_info] BaaS API error: "
                "status=%s bind_id=%s device_id=%s tenant=%s port=%s path=%s",
                e.response.status_code,
                bind_id,
                device_id,
                effective_tenant,
                port,
                path,
            )
            raise BaasServiceError(
                f"BaaS API error: {e.response.status_code}"
            ) from None
        except httpx.RequestError as e:
            raise BaasTransientServiceError(
                f"Failed to get http info: {type(e).__name__}"
            ) from e
        except BaasServiceError:
            raise
        except Exception as e:
            logger.error(
                f"[BaasService.get_http_info] "
                f"Failed to get http info: {e}"
            )
            raise BaasServiceError(f"Failed to get http info: {e}")

    def invoke_http(
        self,
        *,
        bind_id: int,
        port: int,
        path: str,
        method: str = "POST",
        json: Any | None = None,
        files: Any | None = None,
        data: Any | None = None,
        params: Any | None = None,
        tenant: Optional[str] = None,
        device_affinity: Optional[str] = None,
        device_uuid: Optional[str] = None,
        auth_header: str = "openclawToken",
        timeout: float | None = None,
        http_info: Optional[HttpConnectionInfo] = None,
    ) -> httpx.Response:
        """容器内 API 统一出口：封装 get_http_info + 直传完整 http_url。

        调用方无需手动拼 invoke-http URL 或管理 token，只需传 bind_id / port / path，
        本方法负责：
          1. 调 get_http_info 获取完整 http_url + token
          2. 直接把完整 http_url 传给 self._general_http（httpx 遇到绝对 URL 会忽略 base_url）
          3. 携带 token（header 名由 ``auth_header`` 决定）发出请求

        Args:
            bind_id: 设备绑定 ID（ac_entity_device_binding.id）
            port: 目标 HTTP 端口（adapter 通常 20010-20099）
            path: 容器内 HTTP 路径（如 "/api/file/read"）
            method: HTTP 方法，默认 "POST"
            json: POST/PUT 请求体（dict，可选）
            files: multipart 上传的 files（写文件链路用，POST 时与 json 互斥）
            data: multipart 上传的表单字段（写文件链路用，配合 files）
            params: query 参数（dict，可选），透传给底层 get/post/put/delete
            tenant: 租户名称，默认走 self._tenant
            device_affinity: 设备亲和性标识，用于一致性哈希粘性选择
            device_uuid: 多实例 service bot 场景锁定特定实例；透传给
                ``get_http_info`` 作为 BaaS /http-info 的 ``device_uuid`` query 参数。
                不传则 BaaS 自动选活跃实例（单实例 bot 忽略）。
            auth_header: token 注入的 header 名。默认 ``"openclawToken"``（secbaas
                invoke-http 隧道）；走 **agentclawproxy** ``/proxypass`` 网关的链路
                （teclaw/arca，``http_url`` 形如 ``{base}/proxypass/{target}{path}``）
                需传 ``"x-proxypass-token"`` —— 该网关用此 header 鉴权，传 openclawToken
                会 401。``info.token`` 是网关对应的 token，header 名不同而已。
            timeout: 获取连接信息并调用容器 API 的总超时秒数；不传时沿用各请求默认值。
            http_info: 已解析好的连接信息。传入时跳过 get_http_info（省掉一次
                binding 查库 + 一次 BaaS 往返），直接用它的 ``http_url``/``token``
                发请求。调用方须保证它是用**同一** bind_id / port / **path** /
                tenant / device_uuid 解析出来的 —— ``http_url`` 里含 path，换个
                path 复用会打到错误的容器路由。批量同 path 请求（如逐文件
                ``/api/file/upload``）由 ``BaasInvokeTransport`` 按 path 缓存后
                在此复用。

        Returns:
            httpx.Response — 来自 self._general_http 的原始响应，供调用方自行处理

        Raises:
            BaasServiceError: get_http_info 失败（404/503/网络超时等）
        """
        if timeout is not None and timeout <= 0:
            raise ValueError("timeout must be positive")

        started_at = time.monotonic() if timeout is not None else None
        if http_info is not None:
            # Caller already resolved this (same bind_id/port/path/tenant/device_uuid)
            # and is reusing it across a batch — the whole ``timeout`` budget is the
            # container request's, since no resolution round trip is spent here.
            info = http_info
        else:
            http_info_timeout_kwargs = (
                {"timeout": min(timeout, 5.0)} if timeout is not None else {}
            )
            mark("baas.http_info")
            info = self.get_http_info(
                bind_id=bind_id,
                port=port,
                path=path,
                tenant=tenant,
                device_affinity=device_affinity,
                device_uuid=device_uuid,
                **http_info_timeout_kwargs,
            )

        request_timeout_kwargs: dict[str, float] = {}
        if timeout is not None and started_at is not None:
            request_timeout_kwargs["timeout"] = max(
                timeout - (time.monotonic() - started_at),
                0.001,
            )

        # 直接传完整 http_url 给 general_http（base_url=""）：httpx.Client 收到绝对
        # URL 时不拼 base_url；local MockSeam 按 method 记录调用，path 参数存入 calls。
        headers = {auth_header: info.token}

        m = method.upper()
        if m == "GET":
            mark("adapter.get")
            return self._general_http.get(
                info.http_url, params=params, headers=headers, **request_timeout_kwargs
            )
        elif m == "PUT":
            return self._general_http.put(
                info.http_url, json=json, params=params, headers=headers, **request_timeout_kwargs
            )
        elif m == "DELETE":
            return self._general_http.delete(
                info.http_url, params=params, headers=headers, **request_timeout_kwargs
            )
        elif files is not None:
            # 写文件等 multipart 链路：files+data 走 httpx multipart，json 必为空。
            return self._general_http.post(
                info.http_url, files=files, data=data, json=json, params=params,
                headers=headers, **request_timeout_kwargs
            )
        else:
            # POST（默认）或任何其他方法走 POST
            return self._general_http.post(
                info.http_url, json=json, params=params, headers=headers,
                **request_timeout_kwargs
            )

    def get_bot_start_progress(
        self,
        bot_uuid: str,
        tenant: str = "",
        device_affinity: Optional[str] = None,
    ) -> Dict[str, Any]:
        """查询 Bot 设备启动进度。

        调用 GET /api/v1/bots/{bot_uuid}/start-progress

        Args:
            bot_uuid: Bot UUID
            tenant: 租户名称，默认使用 self._tenant
            device_affinity: 设备亲和性标识，用于一致性哈希粘性选择

        Returns:
            BaaS 返回的启动进度信息，包含 progress 等字段

        Raises:
            BaasServiceError: 查询失败
        """
        effective_tenant = tenant or self._tenant
        logger.info(
            f"[BaasService.get_bot_start_progress] Querying start progress: "
            f"bot_uuid={bot_uuid}, tenant={effective_tenant}, "
            f"device_affinity={device_affinity!r}"
        )

        params: Dict[str, Any] = {"tenant": effective_tenant}
        if device_affinity:
            params["device_affinity"] = device_affinity

        try:
            response = self._http.get(
                f"/api/v1/bots/{bot_uuid}/start-progress",
                params=params,
                timeout=30.0,
            )
            response.raise_for_status()
            response_data = response.json()

            if response_data.get("code") != 0:
                raise BaasServiceError(
                    f"BaaS API error: {response_data.get('message', 'Unknown error')}"
                )

            data = response_data.get("data", {})
            logger.info(
                f"[BaasService.get_bot_start_progress] Success: "
                f"bot_uuid={bot_uuid}, progress={data.get('progress')}"
            )
            return data

        except httpx.HTTPStatusError as e:
            logger.error(
                f"[BaasService.get_bot_start_progress] HTTP error:  {_sanitize_baas_error_text(e.response.status_code, e.response.text)}"
            )
            raise BaasServiceError(
                _sanitize_baas_error_text(
                    e.response.status_code, e.response.text
                )
            )
        except Exception as e:
            logger.error(
                f"[BaasService.get_bot_start_progress] Request error: {e}"
            )
            raise BaasServiceError(
                f"Failed to get bot start progress: {e}"
            )


__all__ = [
    "BaasService",
    "BaasServiceError",
    "BaasNoActiveDevicesError",
    "BaasTransientServiceError",
    "BotWsConnectionInfoResponse",
    "HttpConnectionInfo",
    "Storage",
    "BotDeployConfig",
    "MountPointEntry",
    "BotConfig",
    "DEFAULT_READ_ONLY_RULES",
]
