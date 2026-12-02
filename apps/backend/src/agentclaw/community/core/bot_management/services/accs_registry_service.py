"""ACCS 生命周期同步客户端 — OCB → accservice 的 S2S 通道。

OCB 侧 Bot 生命周期事实（架构/应用/质检 Bot 的创建、删除、改绑）与协作者
授权的唯一出口组件。规格见 agentcoding 仓
``docs/specs/2026-12-01-ocb-accs-lifecycle-sync.md``（approved），accs 侧
契约是四个原子接口：

- ``POST /internal/bots:register``   架构/应用/质检 Bot 落目录 + 入 team
- ``POST /internal/bots:unregister`` tombstone（撤 access/grants、出 team）
- ``POST /internal/bots:rebind``     应用 Bot（连带质检子 Bot）原子换 team
- ``POST /internal/bots:sync-collaborators``  协作者快照全量替换

语义约定：

- **未配置即跳过**：``base_url`` 为空（devbox、未接入环境）时所有方法
  直接返回 ``False``，不打错误日志 —— 该环境本来就没有 accs 可同步。
- **幂等可重放**：四个接口都是纯 upsert/全量替换语义，accs 按 owner +
  botId 收敛，同一事实的重复推送天然幂等；无版本号/操作键 —— 这是消费者
  唯一的内部 S2S 通道，结构变更与 accs 同节奏双端同步着陆，漂移防护交给
  accs 侧严格 DTO 校验（缺字段/未知字段直接 4xx）。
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

from agentclaw.community.di.accs_registry_config import AccsRegistryConfig

from agentclaw.community.log import get_logger

logger = get_logger()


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
        path: str,
        payload: Mapping[str, Any],
    ) -> "HttpClientResponseLike":
        """发一次 S2S 请求（全族 POST）；2xx 返回响应对象，失败统一抛错。"""
        try:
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
        self._request("register_bot", "/internal/bots:register", payload)
        return True

    def unregister_bot(self, *, bot_id: str, owner_workno: str) -> bool:
        """Bot 撤出 accs（tombstone access/grants + 出 team；架构 Bot 归档 team）。

        accs 侧幂等：Bot 本就未登记时同样返回成功 —— 删除链据此可无条件重放。
        """
        if not self._check_configured("unregister_bot"):
            return False
        payload = {
            "botId": bot_id,
            "ownerRef": f"human:{owner_workno}",
        }
        self._request("unregister_bot", "/internal/bots:unregister", payload)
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

        target_architect 是**契约上的选填快照**：accs 只在目标架构师 team
        尚不存在、需要 ensure 补建时才消费它（coordinator/owner 都取自
        这里）；team 已存在时忽略。OCB 侧数据现成（rebind 校验时已持目标
        架构师 bot 行），总是携带 —— 让缺 team 的分支一次请求闭环。
        """
        if not self._check_configured("rebind_bot"):
            return False
        payload = {
            "botId": bot_id,
            "fromArchitectBotId": from_architect_bot_id,
            "toArchitectBotId": to_architect_bot_id,
            "targetArchitect": {
                "name": target_architect_name,
                "ownerRef": f"human:{target_architect_owner_workno}",
            },
            "childBotIds": list(child_bot_ids),
        }
        self._request("rebind_bot", "/internal/bots:rebind", payload)
        return True

    def sync_collaborators(
        self,
        *,
        bot_id: str,
        owner_workno: str,
        collaborators: List[Tuple[str, str]],
    ) -> bool:
        """协作者快照全量替换（全量收敛式，改 role/增/删统一一次推平）。

        Args:
            collaborators: ``(user_id, role)`` 全量列表（调用方从源真理仓储
                直接取，不在此查库 —— 推的就是"应然"）。

        role 的语义解释权在 accs：OCB 只透传协作者角色（admin/member/…），
        role → canView/canInvoke/canManage 的能力映射是 accs 的内部决定
        （与 import 工具的既有惯例对齐），OCB 侧不持有该知识 —— 新增角色
        或调整映射都不需要动 OCB。
        accs 侧语义：ownerRef 与库内 owner 不一致 → 拒绝；Bot 未登记 →
        ``not_registered``（no-op 返回 False，不算失败 —— 未入 accs 的 Bot
        本就不该有 accs 协作者）。
        """
        if not self._check_configured("sync_collaborators"):
            return False
        payload = {
            "botId": bot_id,
            "ownerRef": f"human:{owner_workno}",
            "collaborators": [
                {"principalRef": f"human:{user_id}", "role": role}
                for user_id, role in collaborators
            ],
        }
        try:
            self._request(
                "sync_collaborators", "/internal/bots:sync-collaborators", payload
            )
        except AccsRegistryError as e:
            # 未登记 Bot 的协作者推送是次序窗口（比 register 先到）而非欠账，
            # log info 让位、由 register 落目录后无需补推（全量推在下一
            # 次任何协作者变更时自然收敛）。
            if e.status == 404 and "not_registered" in (e.detail or ""):
                logger.info(
                    "[AccsBotRegistryService.sync_collaborators] bot %s not "
                    "registered in accs yet, skip collaborator push",
                    bot_id,
                )
                return False
            raise
        return True


if TYPE_CHECKING:  # pragma: no cover - 类型注解占位
    from typing import Protocol

    class HttpClientResponseLike(Protocol):
        @property
        def status_code(self) -> int: ...
