"""ACCS 生命周期同步客户端 — OCB → accservice 的 S2S 通道。

OCB 侧 Bot 生命周期事实（架构/应用/质检 Bot 的创建、删除、改绑）与协作者
授权的唯一出口组件。规格见 agentcoding 仓
``docs/specs/2026-12-01-ocb-accs-lifecycle-sync.md``（approved），accs 侧
契约是四个原子接口：

- ``POST /internal/bots:register``   架构/应用/质检 Bot 落目录 + 入 team
- ``POST /internal/bots:unregister`` tombstone（撤 access/grants、出 team）
- ``POST /internal/bots:rebind``     应用 Bot（连带质检子 Bot）原子换 team
- ``PUT  /internal/bots/{botId}/grants`` 协作者授权全量替换

语义约定：

- **未配置即跳过**：``base_url`` 为空（devbox、未接入环境）时所有方法
  直接返回 ``False``，不打错误日志 —— 该环境本来就没有 accs 可同步。
- **幂等可重放**：register/unregister/rebind 由 accs 按 owner + botId 收敛，
  ``operationKey`` 每次新生成（accs 台账按 key 记录一次操作，不承担去重）。
- **失败上抛**：非 2xx 抛 :class:`AccsRegistryError`，由挂载点按 best-effort
  约定捕获 —— accs 故障绝不阻断 OCB 主流程（对齐 BCN 注册档位）。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Mapping, Optional, Tuple

from agentclaw.community.plugin_api.http_client import (
    HttpClient,
    HttpClientRequestError,
    HttpClientStatusError,
    HttpClientTimeoutError,
)

if TYPE_CHECKING:
    from agentclaw.community.di.config import AccsRegistryConfig

from agentclaw.community.log import get_logger

logger = get_logger()

#: 协作者 role → accs grant 能力映射（与 import 工具
#: ``prepare-bot-access-migration.py`` 的既有惯例保持一字不差，不另造语义）。
_ROLE_GRANTS: Dict[str, Tuple[bool, bool, bool]] = {
    # role: (can_view, can_invoke, can_manage)
    "admin": (True, True, True),
    "member": (True, True, False),
}
#: 未知 role 的保守回落：比 member 少 manage 之外的差异一律按 member。
_FALLBACK_ROLE_GRANTS = (True, True, False)
_SCHEMA_VERSION = 1


class AccsRegistryError(Exception):
    """accs S2S 调用失败（非 2xx / 网络异常）。调用方按 best-effort 捕获。"""

    def __init__(self, operation: str, status: Optional[int], detail: str):
        self.operation = operation
        self.status = status
        self.detail = detail
        super().__init__(f"accs {operation} failed: status={status} detail={detail}")


class AccsBotRegistryService:
    """OCB → ACCS 的受信单写入方客户端（DI 单例，装配方式同 BcnService）。"""

    def __init__(
        self,
        http_client: HttpClient,
        config: "AccsRegistryConfig | None" = None,
        timeout: float = 10.0,
    ):
        """Args:
            http_client: accs_registry-qualified :class:`HttpClient`
                （``base_url`` 即 accs 服务地址，本服务只发相对路径）。
            config: :class:`AccsRegistryConfig` — accs base_url + S2S token。
            timeout: 每请求超时（秒）。挂载点为同步调用，超时不宜大。
        """
        from agentclaw.community.di.config import AccsRegistryConfig

        self._http = http_client
        # None → 空配置：与 BcnConfig 同口径，"未配置"是合法部署形态。
        self._config = config if config is not None else AccsRegistryConfig()
        self._timeout = timeout
        logger.info(
            "[AccsBotRegistryService] Initialized (configured=%s)",
            self.is_configured,
        )

    @property
    def is_configured(self) -> bool:
        """accs 地址未配置 ⇒ 同步整层跳过（合法形态，不算失败）。"""
        return bool(self._config.base_url.strip())

    # ── 内部 ────────────────────────────────────────────────────────────

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._config.token:
            headers["Authorization"] = f"Bearer {self._config.token}"
        return headers

    def _check_configured(self, operation: str) -> bool:
        if self.is_configured:
            return True
        logger.info(
            "[AccsBotRegistryService] %s skipped: ACCSERVICE_BASE_URL not configured",
            operation,
        )
        return False

    def _request(
        self,
        operation: str,
        method: str,
        path: str,
        payload: Mapping[str, Any],
    ) -> "HttpClientResponseLike":
        """发一次 S2S 请求；2xx 返回响应对象，非 2xx / 网络异常统一抛错。"""
        try:
            if method == "PUT":
                response = self._http.put(
                    path, json=dict(payload), headers=self._headers(), timeout=self._timeout
                )
            else:
                response = self._http.post(
                    path, json=dict(payload), headers=self._headers(), timeout=self._timeout
                )
            response.raise_for_status()
            return response
        except HttpClientStatusError as e:
            status = e.response.status_code if e.response is not None else None
            body = (e.response.text[:300] if e.response is not None else "") or ""
            raise AccsRegistryError(operation, status, body) from e
        except (HttpClientTimeoutError, HttpClientRequestError) as e:
            raise AccsRegistryError(operation, None, type(e).__name__) from e

    # ── 公有 API（未配置返回 False，成功 True，失败抛 AccsRegistryError）──

    def register_bot(
        self,
        *,
        bot_id: str,
        owner_workno: str,
        name: str,
        bot_kind: str,
        architect_bot_id: Optional[str] = None,
        member_role: Optional[str] = None,
        avatar_url: Optional[str] = None,
    ) -> bool:
        """Bot 落 accs 目录（upsert access + 按 kind 建/入 team）。

        Args:
            bot_kind: "architect" | "application"。
            architect_bot_id: application 必填（accs 侧定位 team）。
            member_role: team 成员 role；application 缺省 "application"，
                质检 Bot 传 "quality"（按工厂 related 条目 bot_role）。
        """
        if not self._check_configured("register_bot"):
            return False
        payload = {
            "schemaVersion": _SCHEMA_VERSION,
            "operationKey": _new_operation_key(),
            "botId": bot_id,
            "ownerRef": f"human:{owner_workno}",
            "name": name,
            "botKind": bot_kind,
        }
        if architect_bot_id:
            payload["architectBotId"] = architect_bot_id
        if member_role:
            payload["memberRole"] = member_role
        if avatar_url:
            payload["avatarUrl"] = avatar_url
        self._request("register_bot", "POST", "/internal/bots:register", payload)
        return True

    def unregister_bot(self, *, bot_id: str, owner_workno: str) -> bool:
        """Bot 撤出 accs（tombstone access/grants + 出 team；架构 Bot 归档 team）。

        accs 侧幂等：Bot 本就未登记时同样返回成功 —— 删除链据此可无条件重放。
        """
        if not self._check_configured("unregister_bot"):
            return False
        payload = {
            "schemaVersion": _SCHEMA_VERSION,
            "operationKey": _new_operation_key(),
            "botId": bot_id,
            "ownerRef": f"human:{owner_workno}",
        }
        self._request("unregister_bot", "POST", "/internal/bots:unregister", payload)
        return True

    def rebind_bot(
        self,
        *,
        bot_id: str,
        from_architect_bot_id: str,
        to_architect_bot_id: str,
        target_architect_name: str,
        target_architect_owner_workno: str,
        child_bot_ids: Iterable[str] = (),
    ) -> bool:
        """应用 Bot（连带质检子 Bot）原子换 team；access 与 grants 不动。

        target_architect 快照让 accs 在目标 team 尚不存在时按此 ensure。
        """
        if not self._check_configured("rebind_bot"):
            return False
        payload = {
            "schemaVersion": _SCHEMA_VERSION,
            "operationKey": _new_operation_key(),
            "botId": bot_id,
            "fromArchitectBotId": from_architect_bot_id,
            "toArchitectBotId": to_architect_bot_id,
            "targetArchitect": {
                "name": target_architect_name,
                "ownerRef": f"human:{target_architect_owner_workno}",
            },
            "childBotIds": list(child_bot_ids),
        }
        self._request("rebind_bot", "POST", "/internal/bots:rebind", payload)
        return True

    def sync_grants(
        self,
        *,
        bot_id: str,
        owner_workno: str,
        collaborators: List[Tuple[str, str]],
    ) -> bool:
        """协作者授权全量替换（全量收敛式，改 role/增/删统一一次推平）。

        Args:
            collaborators: ``(user_id, role)`` 全量列表（调用方从源真理仓储
                直接取，不在此查库 —— 推的就是"应然"）。

        accs 侧语义：ownerRef 与库内 owner 不一致 → 拒绝；Bot 未登记 →
        ``not_registered``（no-op 返回 False，不算失败 —— 未入 accs 的 Bot
        本就不该有 accs 授权）。
        """
        if not self._check_configured("sync_grants"):
            return False
        grants = []
        for user_id, role in collaborators:
            can_view, can_invoke, can_manage = _ROLE_GRANTS.get(role, _FALLBACK_ROLE_GRANTS)
            if role not in _ROLE_GRANTS:
                logger.warning(
                    "[AccsBotRegistryService.sync_grants] unknown role %r for bot %s "
                    "user %s, falling back to member grants",
                    role, bot_id, user_id,
                )
            grants.append({
                "principalRef": f"human:{user_id}",
                "canView": can_view,
                "canInvoke": can_invoke,
                "canManage": can_manage,
            })
        payload = {
            "schemaVersion": _SCHEMA_VERSION,
            "ownerRef": f"human:{owner_workno}",
            "grants": grants,
        }
        path = f"/internal/bots/{bot_id}/grants"
        try:
            self._request("sync_grants", "PUT", path, payload)
        except AccsRegistryError as e:
            # 未登记 Bot 的授权推送是次序窗口（比 register 先到）而非欠账，
            # log info 让位、由 register 落目录后无需补推（全量推在下一
            # 次任何协作者变更时自然收敛）。
            if e.status == 404 and "not_registered" in (e.detail or ""):
                logger.info(
                    "[AccsBotRegistryService.sync_grants] bot %s not registered "
                    "in accs yet, skip grant push",
                    bot_id,
                )
                return False
            raise
        return True


def _new_operation_key() -> str:
    import uuid

    return f"ocb-{uuid.uuid4()}"


if TYPE_CHECKING:  # pragma: no cover - 类型注解占位
    from typing import Protocol

    class HttpClientResponseLike(Protocol):
        @property
        def status_code(self) -> int: ...
