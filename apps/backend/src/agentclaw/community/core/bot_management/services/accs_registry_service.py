"""ACCS 受管 Team 关系同步客户端（v2）— OCB → accservice 的 S2S 通道。

契约：accservice PR #116 冻结的 ``contracts/internal-team-membership.json``
（spec §14.1）。四条服务路由，全部在 ``/internal/v1`` 下；本服务**只**发这些
字段 —— 契约对 JSON body 与 query 拒绝未知字段，schemaVersion / tenantId /
environment / source / name / ownerRef 一律不出网：

- ``POST /internal/v1/teams:ensure``               建/取专属队（架构 Bot 开通）
- ``POST /internal/v1/memberships:change``          入队/退队/整组移动（204）
- ``DELETE /internal/v1/principals/{ref}/memberships`` 权威注销（独立的 cleanup 凭证）
- ``GET  /internal/v1/team-bindings``               对账读面（仅读，无幂等头）

语义约定：

- **未配置即跳过**：``base_url`` 为空（devbox、未接入环境）时所有方法直接
  返回 ``False``，不打错误日志。
- **幂等键 + 来源版本**（仅写操作）：同一已提交事实重试必须同
  ``Idempotency-Key`` 同 ``Source-Revision`` —— 键按
  ``ocb-{fact}-{factKey}-{revision}`` 从事实行可重建（跨进程无需落盘），
  revision 取触发行 ``gmt_modified`` 的 Unix 毫秒（DB 时间、单写库，无多机
  墙钟问题）。同 key 异内容会被 accs 以 ``IDEMPOTENCY_CONFLICT`` 拒绝 ——
  客户端侧严禁为绕过冲突重新造 key。
- **双凭证**：POST/GET 用 ``token``；DELETE 用独立的 ``cleanup_token``
  （OCB cleanup 仅允许 ``agent:`` 前缀主体）。
- **错误分类**：非 2xx 抛 :class:`AccsRegistryError`（含错误码解析），挂载
  点按 §14.1 的动作表处置 —— accs 故障绝不阻断 OCB 主流程。
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Dict, Mapping, Optional, Sequence
from urllib.parse import quote, urlencode

from agentclaw.community.plugin_api.http_client import (
    HttpClient,
    HttpClientRequestError,
    HttpClientStatusError,
    HttpClientTimeoutError,
)

from agentclaw.community.di.accs_registry_config import AccsRegistryConfig

from agentclaw.community.log import get_logger

logger = get_logger()

#: accs 契约给写操作的成员上限。
MAX_MEMBERS_PER_REQUEST = 500

#: 挂载点按错误码决定的动作类型（§14.1 动作表）。
RETRY_AFTER_ENSURE = "retry_after_ensure"
STOP_FOR_HUMANS = "stop_for_humans"
RECONCILE_LATER = "reconcile_later"
FIX_INPUT = "fix_input"
RETRY_TRANSIENT = "retry_transient"


class AccsRegistryError(Exception):
    """accs S2S 调用失败（非 2xx / 网络异常）。

    ``code`` 从错误体解析（TARGET_TEAM_MISSING / IDEMPOTENCY_CONFLICT / …）；
    ``action`` 是 §14.1 动作表给出的处置建议，挂载点据此分支。
    """

    def __init__(self, operation: str, status: Optional[int], detail: str):
        self.operation = operation
        self.status = status
        self.detail = detail
        self.code = _parse_error_code(detail)
        self.action = _action_for(self.code, status)
        super().__init__(f"accs {operation} failed: status={status} code={self.code} detail={detail}")


def _parse_error_code(detail: str) -> Optional[str]:
    for token in ("TARGET_TEAM_MISSING", "SOURCE_TEAM_MISSING", "TEAM_ARCHIVED",
                  "COORDINATOR_CONFLICT", "STALE_CHANGE", "IDEMPOTENCY_CONFLICT",
                  "INVALID_SCHEMA"):
        if token in (detail or ""):
            return token
    return None


def _action_for(code: Optional[str], status: Optional[int]) -> str:
    if code == "TARGET_TEAM_MISSING":
        # 仅目标队缺失可补建后原 key 重试一次；源队缺失（SOURCE_TEAM_MISSING）
        # 是事实侧异常（该队未注册/已被注销），补建目标或原样重试都无济于事。
        return RETRY_AFTER_ENSURE
    if code == "SOURCE_TEAM_MISSING":
        return RECONCILE_LATER
    if code in ("TEAM_ARCHIVED", "COORDINATOR_CONFLICT", "IDEMPOTENCY_CONFLICT"):
        # IDEMPOTENCY_CONFLICT：同 key 异内容重放被拒——严禁造新 key 绕过，
        # 必须停下让人工裁决键生成口径。
        return STOP_FOR_HUMANS
    if code == "STALE_CHANGE":
        return RECONCILE_LATER
    if code == "INVALID_SCHEMA":
        return FIX_INPUT
    if status in (401, 403):
        return STOP_FOR_HUMANS
    return RETRY_TRANSIENT


class AccsBotRegistryService:
    """OCB → ACCS 受管 Team 关系的唯一出口客户端（DI 单例）。"""

    def __init__(
        self,
        http_client: HttpClient,
        config: "AccsRegistryConfig | None" = None,
        timeout: float = 10.0,
    ):
        """Args:
            http_client: accs_registry-qualified :class:`HttpClient`
                （base_url 即 accs 服务裸域名，本服务只发相对路径）。
            config: :class:`AccsRegistryConfig` — base_url + 双服务 token。
            timeout: 每请求超时（秒）。挂载点为同步调用，超时不宜大；
                对账读面继承同一预算。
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

    # ── 幂等键 / 来源版本（写操作公共头）────────────────────────────────

    @classmethod
    def build_idempotency_key(cls, fact: str, fact_key: str, revision: int) -> str:
        """稳定幂等键：同一已提交事实重试同 key，跨进程可从事实行重建。

        契约约束：非空、无空格、printable ASCII、≤128 bytes。
        """
        key = f"ocb-{fact}-{fact_key}-{revision}"[:128]
        return key

    @classmethod
    def build_group_fact_key(cls, bot_ids: Sequence[str], route: str = "") -> str:
        """组操作（换绑）的事实键：排序成员集 + 移动路由的短摘要。

        路由（``"agent:old->agent:new"``）必须参与键：同一组连续两次换绑到
        不同目标、若 DB 时间戳秒级精度使 revision 相同，成员集摘要会撞出
        **同 key 异内容**，accs 将以 IDEMPOTENCY_CONFLICT 拒收。用法：
        ``build_idempotency_key("move", build_group_fact_key(ids, route), rev)``。
        """
        digest_input = "|".join(sorted(bot_ids)) + (f"#{route}" if route else "")
        return hashlib.sha256(digest_input.encode()).hexdigest()[:16]

    @classmethod
    def revision_from_timestamp(cls, value: Any) -> int:
        """触发行 ``gmt_modified`` → 正 u64（Unix 毫秒）。

        行时间是 DB 写入时间（单写库），同一提交事实重试时值稳定、事实
        更新则自然前进——满足 accs 的来源序号可比性。**解析失败直接拒绝**
        （抛 ValueError，由挂载点吞成欠账日志、转对账收敛）：降级进程墙钟
        会产生跨进程不可重算、且可能后退的版本，accs 会据此误判
        STALE_CHANGE，宁可本次不送、由对账补平。
        """
        if isinstance(value, datetime):
            return int(value.timestamp() * 1000)
        if isinstance(value, str) and value.strip():
            try:
                return int(
                    datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp() * 1000
                )
            except ValueError:
                pass
        raise ValueError(
            f"unparseable gmt_modified: {value!r} — refuse to send a "
            "non-rebuildable Source-Revision; defer to reconcile"
        )

    # ── 内部 ────────────────────────────────────────────────────────────

    def _headers(
        self,
        token: str,
        *,
        write: bool,
        idempotency_key: str = "",
        revision: int = 0,
    ) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if write:
            headers["Idempotency-Key"] = idempotency_key
            headers["Source-Revision"] = str(revision)
        return headers

    def _raise(self, operation: str, e: Exception) -> None:
        if isinstance(e, HttpClientStatusError):
            status = e.response.status_code if e.response is not None else None
            body = (e.response.text[:300] if e.response is not None else "") or ""
            raise AccsRegistryError(operation, status, body) from e
        raise AccsRegistryError(operation, None, type(e).__name__) from e

    def _check_configured(self, operation: str) -> bool:
        if self.is_configured:
            return True
        logger.info(
            "[AccsBotRegistryService] %s skipped: accs base_url not configured",
            operation,
        )
        return False

    def _post(self, operation: str, path: str, payload: Mapping[str, Any],
              *, idempotency_key: str, revision: int) -> None:
        try:
            response = self._http.post(
                path,
                json=dict(payload),
                headers=self._headers(
                    self._config.token, write=True,
                    idempotency_key=idempotency_key, revision=revision,
                ),
                timeout=self._timeout,
            )
            response.raise_for_status()
        except (HttpClientStatusError, HttpClientTimeoutError, HttpClientRequestError) as e:
            self._raise(operation, e)

    # ── 公有 API（未配置返回 False；成功 True；失败抛 AccsRegistryError）──

    def ensure_team(
        self,
        *,
        coordinator_ref: str,
        member_refs: Sequence[str] = (),
        idempotency_key: str,
        revision: int,
    ) -> bool:
        """建/取架构 Bot 的专属队（``teams:ensure``，200 → 契约由 accs 幂等保证）。

        memberRefs 携带该架构 Bot 的**真实 owner 引用**（human:，仅 owner，
        绝不是协作者集合）——必须在首次建队时就位：accs 对已存在的队不会
        补装初始成员，后到无法回补；active 绑定已存在时原样返回 teamId、
        不重装成员、不复活退出者与 archived 队。team 的其余 human 成员是
        accs 侧独立概念，不由 OCB 驱动。
        """
        if not self._check_configured("ensure_team"):
            return False
        payload: Dict[str, Any] = {"coordinatorRef": coordinator_ref}
        if member_refs:
            payload["memberRefs"] = list(member_refs)
        self._post("ensure_team", "/internal/v1/teams:ensure", payload,
                   idempotency_key=idempotency_key, revision=revision)
        return True

    def change_memberships(
        self,
        *,
        from_ref: Optional[str],
        to_ref: Optional[str],
        members: Sequence[Mapping[str, Any]],
        idempotency_key: str,
        revision: int,
        operation: str = "change_memberships",
    ) -> bool:
        """入队(to)/退队(from)/整组移动(both)——``memberships:change``，204。

        members: ``[{principalRef, role?}]``，1..500 互异；role 非空 trimmed
        ≤64 —— 质检子首次入队与随父移动都显式带 "quality"（重写同值幂等），
        应用主体不传 role。整组原子：任一子项失败整组不写。
        ``operation`` 只影响异常里的事实名，便于日志区分 join/leave/move。
        """
        if not self._check_configured(operation):
            return False
        if not members or len(members) > MAX_MEMBERS_PER_REQUEST:
            raise AccsRegistryError(
                operation, None,
                f"members must be 1..{MAX_MEMBERS_PER_REQUEST}, got {len(members)}",
            )
        payload: Dict[str, Any] = {"members": [dict(m) for m in members]}
        if from_ref:
            payload["from"] = from_ref
        if to_ref:
            payload["to"] = to_ref
        self._post(operation, "/internal/v1/memberships:change", payload,
                   idempotency_key=idempotency_key, revision=revision)
        return True

    # 挂载点语义薄壳（spec §14.1 命名），全部汇入 change_memberships 单路由。

    def join(
        self, *, to_ref: str, members: Sequence[Mapping[str, Any]],
        idempotency_key: str, revision: int,
    ) -> bool:
        """应用/质检 Bot 首次入目标架构师队。"""
        return self.change_memberships(
            from_ref=None, to_ref=to_ref, members=members,
            idempotency_key=idempotency_key, revision=revision, operation="join",
        )

    def leave(
        self, *, from_ref: str, members: Sequence[Mapping[str, Any]],
        idempotency_key: str, revision: int,
    ) -> bool:
        """退出某队（对账清位 / 回滚场景）。"""
        return self.change_memberships(
            from_ref=from_ref, to_ref=None, members=members,
            idempotency_key=idempotency_key, revision=revision, operation="leave",
        )

    def move(
        self, *, from_ref: str, to_ref: str, members: Sequence[Mapping[str, Any]],
        idempotency_key: str, revision: int,
    ) -> bool:
        """换绑：应用 Bot + 其质检子（随行 role:"quality"）整组原子移动。"""
        return self.change_memberships(
            from_ref=from_ref, to_ref=to_ref, members=members,
            idempotency_key=idempotency_key, revision=revision, operation="move",
        )

    def retire_principal(
        self,
        *,
        principal_ref: str,
        idempotency_key: str,
        revision: int,
    ) -> bool:
        """权威注销（``DELETE /principals/{ref}/memberships``，204）。

        归档该主体的专属队、清除其在其它队的有效关系，重复/从未入队均成功
        且登记注销屏障（防延迟创建）。principalRef 作**单段单次**编码：
        ``agent:B`` → ``agent%3AB``（quote 一次，严禁双重编码）。凭证用
        独立的 ``cleanup_token``；OCB cleanup 仅允许 ``agent:`` 前缀。
        """
        if not self._check_configured("retire_principal"):
            return False
        if not principal_ref.startswith("agent:"):
            raise AccsRegistryError(
                "retire_principal", None, f"OCB cleanup permits agent: only, got {principal_ref}"
            )
        path = f"/internal/v1/principals/{quote(principal_ref, safe='')}/memberships"
        try:
            response = self._http.delete(
                path,
                headers=self._headers(
                    self._config.cleanup_token, write=True,
                    idempotency_key=idempotency_key, revision=revision,
                ),
                timeout=self._timeout,
            )
            response.raise_for_status()
        except (HttpClientStatusError, HttpClientTimeoutError, HttpClientRequestError) as e:
            self._raise("retire_principal", e)
        return True

    def list_team_bindings(
        self,
        *,
        coordinator_ref: Optional[str] = None,
        limit: int = 50,
        cursor: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """对账读面（``GET /team-bindings``）；未配置返回 None。

        返回**整页** ``{"items": [...], "nextCursor": …}``（nextCursor缺省
        None 即末页）——只回 items 会丢游标、对账翻不了页；调用方循环
        nextCursor 至其缺省。仅返回本来源（service:ocb）受管绑定与成员，
        含 archived；空页不是删除证据。
        """
        if not self._check_configured("list_team_bindings"):
            return None
        params: Dict[str, Any] = {}
        if coordinator_ref:
            params["coordinatorRef"] = coordinator_ref
        if cursor:
            params["cursor"] = cursor
        params["limit"] = max(1, min(100, limit))
        try:
            response = self._http.get(
                f"/internal/v1/team-bindings?{urlencode(params)}",
                headers=self._headers(self._config.token, write=False),
                timeout=self._timeout,
            )
            response.raise_for_status()
        except (HttpClientStatusError, HttpClientTimeoutError, HttpClientRequestError) as e:
            self._raise("list_team_bindings", e)
        data = response.json() if isinstance(response.text, str) and response.text else {}
        if not isinstance(data, dict):
            return {"items": [], "nextCursor": None}
        return {"items": data.get("items") or [], "nextCursor": data.get("nextCursor")}
